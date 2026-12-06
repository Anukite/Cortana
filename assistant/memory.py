
import sqlite3
import re
from pathlib import Path
from datetime import datetime, timezone
from difflib import SequenceMatcher

DB_PATH = Path(__file__).resolve().parent.parent / "jarvis_memory.db"

# A write waits up to this long for another one to finish, instead of
# failing with "database is locked".
BUSY_TIMEOUT_SECONDS = 10

_wal_ready = set()


def open_database(path=None):
    """
    A connection to Cortana's database. Chat, the memory worker and the
    reminder clock use it at the same time, so it runs in WAL mode:
    reading never waits for a write, and writes wait for each other
    (up to BUSY_TIMEOUT_SECONDS) instead of failing.
    WAL keeps two extra files next to the database (-wal and -shm); copy
    all three, or close Cortana first, when backing it up.
    """
    path = DB_PATH if path is None else path
    db = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS)
    db.row_factory = sqlite3.Row
    if str(path) not in _wal_ready:
        # Stored in the file itself; only needs setting once.
        db.execute("PRAGMA journal_mode=WAL")
        _wal_ready.add(str(path))
    return db

MEMORY_CATEGORIES = {
    "preference",
    "project",
    "decision",
    "learning"
}

# Filler words ignored when comparing memories. Extracted memories almost
# always start with "The user is/has/wants...", so without this list any two
# unrelated memories share several words and look like the same fact.
STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "of", "to", "in", "on", "at",
    "for", "with", "from", "by", "about", "as", "into", "than", "then",
    "is", "are", "was", "were", "be", "been", "being", "am",
    "has", "have", "had", "do", "does", "did", "will", "would", "can",
    "could", "should", "may", "might", "must",
    "this", "that", "these", "those", "it", "its",
    "i", "me", "my", "he", "she", "they", "them", "their", "his", "her",
    "user", "users", "user's", "s",
    "very", "also", "just", "so", "not", "no", "some", "any", "all",
    "currently", "now", "called", "named", "using", "use", "uses"
}


DEFAULT_TITLE = "New chat"
MAX_TITLE_LENGTH = 60


def clean_title(title):
    """A chat title on one line, without quotes, at most 60 characters."""

    title = re.sub(r"\s+", " ", str(title or "")).strip().strip("\"'`*#").strip()

    if len(title) > MAX_TITLE_LENGTH:
        title = title[:MAX_TITLE_LENGTH - 1].rstrip() + "…"

    return title or DEFAULT_TITLE


class MemoryStore:

    def __init__(self):
        self.initialize_database()

    def connect(self):
        return open_database(DB_PATH)

    def initialize_database(self):

        with self.connect() as db:

            db.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)

            # CONVERSATIONS: each chat has its own messages and context.
            db.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    title_is_auto INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)

            message_columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(messages)").fetchall()
            }

            if "conversation_id" not in message_columns:
                db.execute("""
                    ALTER TABLE messages
                    ADD COLUMN conversation_id INTEGER
                """)

            # What the tools returned during a reply (ids, file names...),
            # so the next turns can still use it. Never shown in the chat.
            if "tool_notes" not in message_columns:
                db.execute("""
                    ALTER TABLE messages
                    ADD COLUMN tool_notes TEXT
                """)

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_messages_conversation
                ON messages (conversation_id, id)
            """)

            # Messages saved before conversations existed become one
            # chat, so nothing is lost.
            orphans = db.execute("""
                SELECT MIN(created_at) AS first, MAX(created_at) AS last,
                       COUNT(*) AS count
                FROM messages WHERE conversation_id IS NULL
            """).fetchone()

            if orphans["count"]:
                cursor = db.execute(
                    """
                    INSERT INTO conversations
                    (title, title_is_auto, created_at, updated_at)
                    VALUES ('Earlier chats', 0, ?, ?)
                    """,
                    (orphans["first"], orphans["last"])
                )
                db.execute(
                    "UPDATE messages SET conversation_id = ? "
                    "WHERE conversation_id IS NULL",
                    (cursor.lastrowid,)
                )

            db.execute("""
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)

            columns = {
                row["name"]
                for row in db.execute(
                    "PRAGMA table_info(memories)"
                ).fetchall()
            }

            if "importance" not in columns:
                db.execute("""
                    ALTER TABLE memories
                    ADD COLUMN importance INTEGER NOT NULL DEFAULT 3
                """)

            # MEMORY APPROVAL SYSTEM
            db.execute("""
                CREATE TABLE IF NOT EXISTS memory_suggestions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    existing_memory_id INTEGER NOT NULL,
                    category TEXT NOT NULL,
                    existing_content TEXT NOT NULL,
                    proposed_content TEXT NOT NULL,
                    proposed_importance INTEGER NOT NULL DEFAULT 3,
                    similarity REAL NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    resolved_at TEXT,
                    FOREIGN KEY (existing_memory_id)
                        REFERENCES memories(id)
                        ON DELETE CASCADE
                )
            """)

    # -------------------------
    # HELPERS
    # -------------------------

    def normalize_text(self, text):

        text = text.lower()
        text = re.sub(r"[^\w\s]", " ", text)
        text = re.sub(r"\s+", " ", text)

        return text.strip()

    def content_words(self, text):
        """Meaningful words in a text, without filler words."""

        return {
            word
            for word in self.normalize_text(text).split()
            if word not in STOPWORDS
        }

    def similarity(self, first, second):

        first = self.normalize_text(first)
        second = self.normalize_text(second)

        return SequenceMatcher(
            None,
            first,
            second
        ).ratio()

    def now(self):
        return datetime.now(timezone.utc).isoformat()

    # -------------------------
    # CONVERSATIONS
    # -------------------------

    def create_conversation(self, title=DEFAULT_TITLE):

        now = self.now()

        with self.connect() as db:
            cursor = db.execute(
                """
                INSERT INTO conversations
                (title, title_is_auto, created_at, updated_at)
                VALUES (?, 1, ?, ?)
                """,
                (clean_title(title), now, now)
            )
            return cursor.lastrowid

    def get_conversation(self, conversation_id):

        with self.connect() as db:
            row = db.execute(
                """
                SELECT c.*, (
                    SELECT COUNT(*) FROM messages m
                    WHERE m.conversation_id = c.id
                ) AS message_count
                FROM conversations c WHERE c.id = ?
                """,
                (conversation_id,)
            ).fetchone()

        return dict(row) if row else None

    def list_conversations(self, limit=100):
        """Chats, most recently used first."""

        with self.connect() as db:
            rows = db.execute(
                """
                SELECT c.*, (
                    SELECT COUNT(*) FROM messages m
                    WHERE m.conversation_id = c.id
                ) AS message_count
                FROM conversations c
                ORDER BY c.updated_at DESC, c.id DESC
                LIMIT ?
                """,
                (limit,)
            ).fetchall()

        return [dict(row) for row in rows]

    def latest_conversation_id(self, create=True):
        """The most recently used chat (one is created if there is none)."""

        chats = self.list_conversations(limit=1)

        if chats:
            return chats[0]["id"]

        return self.create_conversation() if create else None

    def rename_conversation(self, conversation_id, title, auto=False):
        """
        Rename a chat. An automatic title (auto=True) never replaces a
        name the user chose. Returns True if the chat was renamed.
        """

        query = "UPDATE conversations SET title = ?, title_is_auto = ? WHERE id = ?"

        if auto:
            query += " AND title_is_auto = 1"

        with self.connect() as db:
            cursor = db.execute(
                query, (clean_title(title), 1 if auto else 0, conversation_id)
            )
            return cursor.rowcount > 0

    def delete_conversation(self, conversation_id):

        with self.connect() as db:
            db.execute(
                "DELETE FROM messages WHERE conversation_id = ?",
                (conversation_id,)
            )
            cursor = db.execute(
                "DELETE FROM conversations WHERE id = ?",
                (conversation_id,)
            )
            return cursor.rowcount > 0

    # -------------------------
    # CONVERSATION MEMORY
    # -------------------------

    def add(self, role, content, conversation_id=None, tool_notes=None, db=None):
        """Store a message in a chat (the latest one if none is given).
        tool_notes: a short summary of the reply's tool results, for the
        model only.
        db: an open connection whose transaction the message joins (it is
        then saved together with that change, or not at all)."""

        if conversation_id is None:
            conversation_id = self.latest_conversation_id()

        now = self.now()

        if db is not None:
            self._insert_message(db, role, content, now, conversation_id, tool_notes)
            return

        with self.connect() as db:
            self._insert_message(db, role, content, now, conversation_id, tool_notes)

    @staticmethod
    def _insert_message(db, role, content, now, conversation_id, tool_notes):
        db.execute(
            """
            INSERT INTO messages
            (role, content, created_at, conversation_id, tool_notes)
            VALUES (?, ?, ?, ?, ?)
            """,
            (role, content, now, conversation_id, tool_notes or None)
        )
        db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now, conversation_id)
        )

    def recent(self, limit=12, conversation_id=None):
        """The last messages of one chat (the latest one if none is given)."""

        if conversation_id is None:
            conversation_id = self.latest_conversation_id(create=False)

        with self.connect() as db:

            rows = db.execute(
                """
                SELECT role, content, tool_notes, created_at
                FROM messages
                WHERE conversation_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (conversation_id, limit)
            ).fetchall()

        messages = []
        for row in reversed(rows):
            item = {"role": row["role"], "content": row["content"]}
            if row["tool_notes"]:
                item["tool_notes"] = row["tool_notes"]
                # When those tools ran: replayed notes say it's an earlier reply.
                item["tool_notes_at"] = row["created_at"]
            messages.append(item)
        return messages

    def search_messages(self, keyword, limit=20):

        with self.connect() as db:

            rows = db.execute(
                """
                SELECT id, role, content, created_at
                FROM messages
                WHERE content LIKE ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (f"%{keyword}%", limit)
            ).fetchall()

        return [dict(row) for row in rows]

    def history(self, limit=100, offset=0, conversation_id=None):
        """Stored messages, oldest first: one chat's, or all of them."""

        where = "" if conversation_id is None else "WHERE conversation_id = ?"
        params = () if conversation_id is None else (conversation_id,)

        with self.connect() as db:

            rows = db.execute(
                f"""
                SELECT id, role, content, created_at, conversation_id
                FROM messages
                {where}
                ORDER BY id DESC
                LIMIT ? OFFSET ?
                """,
                params + (limit, offset)
            ).fetchall()

        return [dict(row) for row in reversed(rows)]

    # -------------------------
    # LONG-TERM MEMORY
    # -------------------------

    def save_memory(
        self,
        category,
        content,
        importance=3,
        similarity_threshold=0.92
    ):

        content = content.strip()

        if not content:
            raise ValueError("Memory content cannot be empty.")

        if category not in MEMORY_CATEGORIES:
            raise ValueError("Invalid memory category.")

        importance = max(1, min(5, int(importance)))
        now = self.now()

        with self.connect() as db:

            rows = db.execute(
                """
                SELECT id, content
                FROM memories
                WHERE category = ?
                """,
                (category,)
            ).fetchall()

            for row in rows:

                existing = row["content"]

                if (
                    self.normalize_text(existing)
                    == self.normalize_text(content)
                    or self.similarity(existing, content)
                    >= similarity_threshold
                ):
                    return row["id"]

            cursor = db.execute(
                """
                INSERT INTO memories
                (category, content, created_at, updated_at, importance)
                VALUES (?, ?, ?, ?, ?)
                """,
                (category, content, now, now, importance)
            )

            return cursor.lastrowid

    def get_memories(
        self,
        category=None,
        limit=100,
        min_importance=1
    ):

        with self.connect() as db:

            if category:

                rows = db.execute(
                    """
                    SELECT id, category, content,
                           created_at, updated_at, importance
                    FROM memories
                    WHERE category = ? AND importance >= ?
                    ORDER BY importance DESC, id DESC
                    LIMIT ?
                    """,
                    (category, min_importance, limit)
                ).fetchall()

            else:

                rows = db.execute(
                    """
                    SELECT id, category, content,
                           created_at, updated_at, importance
                    FROM memories
                    WHERE importance >= ?
                    ORDER BY importance DESC, id DESC
                    LIMIT ?
                    """,
                    (min_importance, limit)
                ).fetchall()

        return [dict(row) for row in rows]

    def search_memories(self, query, limit=10):

        query_words = set(
            self.normalize_text(query).split()
        )

        if not query_words:
            return []

        memories = self.get_memories(limit=500)
        results = []

        for memory in memories:

            content_words = set(
                self.normalize_text(
                    memory["category"] + " " + memory["content"]
                ).split()
            )

            overlap = len(query_words & content_words)

            similarity = self.similarity(
                query,
                memory["content"]
            )

            if overlap == 0 and similarity < 0.15:
                continue

            score = (
                overlap * 2
                + similarity
                + memory["importance"] * 0.2
            )

            memory["relevance_score"] = round(score, 3)
            results.append(memory)

        results.sort(
            key=lambda item: item["relevance_score"],
            reverse=True
        )

        return results[:limit]

    def update_memory(self, memory_id, content):

        content = content.strip()

        if not content:
            return False

        with self.connect() as db:

            cursor = db.execute(
                """
                UPDATE memories
                SET content = ?, updated_at = ?
                WHERE id = ?
                """,
                (content, self.now(), memory_id)
            )

            return cursor.rowcount > 0

    def update_importance(self, memory_id, importance):

        importance = max(1, min(5, int(importance)))

        with self.connect() as db:

            cursor = db.execute(
                """
                UPDATE memories
                SET importance = ?, updated_at = ?
                WHERE id = ?
                """,
                (importance, self.now(), memory_id)
            )

            return cursor.rowcount > 0

    def delete_memory(self, memory_id):

        with self.connect() as db:

            # Remove associated suggestions first.
            db.execute(
                """
                DELETE FROM memory_suggestions
                WHERE existing_memory_id = ?
                """,
                (memory_id,)
            )

            cursor = db.execute(
                "DELETE FROM memories WHERE id = ?",
                (memory_id,)
            )

            return cursor.rowcount > 0

    # -------------------------
    # MEMORY APPROVAL CENTER
    # -------------------------

    def create_memory_suggestion(
        self,
        memory_id,
        proposed_content,
        proposed_importance=3,
        similarity=0
    ):

        proposed_content = proposed_content.strip()

        if not proposed_content:
            raise ValueError("Proposed memory cannot be empty.")

        proposed_importance = max(
            1, min(5, int(proposed_importance))
        )

        with self.connect() as db:

            existing = db.execute(
                """
                SELECT id, category, content
                FROM memories
                WHERE id = ?
                """,
                (memory_id,)
            ).fetchone()

            if not existing:
                return None

            # Avoid duplicate pending proposals.
            duplicate = db.execute(
                """
                SELECT id
                FROM memory_suggestions
                WHERE existing_memory_id = ?
                AND proposed_content = ?
                AND status = 'pending'
                """,
                (memory_id, proposed_content)
            ).fetchone()

            if duplicate:
                return duplicate["id"]

            cursor = db.execute(
                """
                INSERT INTO memory_suggestions (
                    existing_memory_id,
                    category,
                    existing_content,
                    proposed_content,
                    proposed_importance,
                    similarity,
                    status,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    memory_id,
                    existing["category"],
                    existing["content"],
                    proposed_content,
                    proposed_importance,
                    float(similarity),
                    self.now()
                )
            )

            return cursor.lastrowid

    def get_pending_suggestions(self, limit=100):

        with self.connect() as db:

            rows = db.execute(
                """
                SELECT *
                FROM memory_suggestions
                WHERE status = 'pending'
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,)
            ).fetchall()

        return [dict(row) for row in rows]

    def resolve_memory_suggestion(self, suggestion_id, approve):

        with self.connect() as db:

            suggestion = db.execute(
                """
                SELECT *
                FROM memory_suggestions
                WHERE id = ? AND status = 'pending'
                """,
                (suggestion_id,)
            ).fetchone()

            if not suggestion:
                return {
                    "success": False,
                    "reason": "Suggestion not found or already resolved."
                }

            if approve:

                current = db.execute(
                    """
                    SELECT content
                    FROM memories
                    WHERE id = ?
                    """,
                    (suggestion["existing_memory_id"],)
                ).fetchone()

                if not current:
                    return {
                        "success": False,
                        "reason": "The original memory no longer exists."
                    }

                # Prevent overwriting a memory changed after
                # this suggestion was originally created.
                if current["content"] != suggestion["existing_content"]:
                    return {
                        "success": False,
                        "reason": "The original memory has changed. Please review it again."
                    }

                db.execute(
                    """
                    UPDATE memories
                    SET content = ?,
                        importance = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        suggestion["proposed_content"],
                        suggestion["proposed_importance"],
                        self.now(),
                        suggestion["existing_memory_id"]
                    )
                )

                new_status = "approved"

            else:
                new_status = "rejected"

            db.execute(
                """
                UPDATE memory_suggestions
                SET status = ?, resolved_at = ?
                WHERE id = ?
                """,
                (new_status, self.now(), suggestion_id)
            )

            return {
                "success": True,
                "status": new_status
            }
