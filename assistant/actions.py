"""
Action log and approval queue for tool calls.

Every tool call the model makes is recorded here, whether it ran,
failed, was rejected as invalid, or is waiting for the user's approval.

Status values:
- "completed":  ran successfully
- "failed":     ran but raised an error
- "invalid":    the model sent bad arguments or an unknown tool; never ran
- "pending":    waiting for the user to approve or reject
- "running":    approved, currently executing
- "rejected":   the user said no
- "expired":    nobody answered in time; can no longer be approved
"""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

from assistant import memory as memory_module


# A pending action can only be approved within this window. An approval
# card from hours ago no longer matches what the user was talking about.
APPROVAL_WINDOW = timedelta(minutes=15)

MAX_STORED_RESULT_CHARS = 10000


def _now():
    return datetime.now(timezone.utc)


def _to_json(value):
    text = json.dumps(value, ensure_ascii=False, default=str)

    if len(text) > MAX_STORED_RESULT_CHARS:
        text = json.dumps(
            {"truncated": text[:MAX_STORED_RESULT_CHARS]},
            ensure_ascii=False
        )

    return text


class ActionStore:

    def __init__(self):
        self.initialize_database()

    def connect(self):
        # Read DB_PATH at call time so tests can point it elsewhere.
        db = sqlite3.connect(memory_module.DB_PATH)
        db.row_factory = sqlite3.Row
        return db

    def initialize_database(self):

        with self.connect() as db:

            db.execute("""
                CREATE TABLE IF NOT EXISTS tool_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tool TEXT NOT NULL,
                    risk TEXT NOT NULL,
                    arguments TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result TEXT,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT
                )
            """)

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_tool_actions_status
                ON tool_actions (status)
            """)

            # Which chat asked for the action (so approval notes and
            # cards go back to that chat). Empty for older actions.
            columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(tool_actions)").fetchall()
            }

            if "conversation_id" not in columns:
                db.execute(
                    "ALTER TABLE tool_actions ADD COLUMN conversation_id INTEGER"
                )

    @staticmethod
    def _row(row):
        if row is None:
            return None

        item = dict(row)
        item["arguments"] = json.loads(item["arguments"])
        item["result"] = (
            json.loads(item["result"]) if item["result"] else None
        )
        return item

    def log(self, tool, risk, arguments, summary, status, result=None,
            conversation_id=None):

        now = _now().isoformat()
        finished = status not in ("pending", "running")

        with self.connect() as db:

            cursor = db.execute(
                """
                INSERT INTO tool_actions
                (tool, risk, arguments, summary, status, result,
                 created_at, resolved_at, conversation_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tool,
                    risk,
                    _to_json(arguments),
                    summary,
                    status,
                    _to_json(result) if result is not None else None,
                    now,
                    now if finished else None,
                    conversation_id
                )
            )

            return cursor.lastrowid

    def get(self, action_id):

        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM tool_actions WHERE id = ?",
                (action_id,)
            ).fetchone()

        return self._row(row)

    def expire_old(self):

        cutoff = (_now() - APPROVAL_WINDOW).isoformat()

        with self.connect() as db:
            db.execute(
                """
                UPDATE tool_actions
                SET status = 'expired', resolved_at = ?
                WHERE status = 'pending' AND created_at < ?
                """,
                (_now().isoformat(), cutoff)
            )

    def claim_for_approval(self, action_id):
        """
        Atomically move a pending action to "running" so it can only be
        executed once, even if Approve is clicked twice.

        Returns (action, None) on success or (None, reason) on failure.
        """

        self.expire_old()

        with self.connect() as db:

            cursor = db.execute(
                """
                UPDATE tool_actions
                SET status = 'running'
                WHERE id = ? AND status = 'pending'
                """,
                (action_id,)
            )

            claimed = cursor.rowcount == 1

        action = self.get(action_id)

        if action is None:
            return None, "Action not found."

        if not claimed:
            if action["status"] == "expired":
                return None, (
                    "This request expired. Ask again "
                    "if you still want it."
                )
            return None, f"This action is already {action['status']}."

        return action, None

    def reject(self, action_id):

        self.expire_old()

        with self.connect() as db:
            cursor = db.execute(
                """
                UPDATE tool_actions
                SET status = 'rejected', resolved_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (_now().isoformat(), action_id)
            )

            if cursor.rowcount == 1:
                return True, None

        action = self.get(action_id)

        if action is None:
            return False, "Action not found."

        return False, f"This action is already {action['status']}."

    def finish(self, action_id, status, result):

        with self.connect() as db:
            db.execute(
                """
                UPDATE tool_actions
                SET status = ?, result = ?, resolved_at = ?
                WHERE id = ?
                """,
                (status, _to_json(result), _now().isoformat(), action_id)
            )

    def pending(self, conversation_id=None):
        """Actions waiting for approval: all of them, or one chat's."""

        self.expire_old()

        where = "" if conversation_id is None else "AND conversation_id = ?"
        params = () if conversation_id is None else (conversation_id,)

        with self.connect() as db:
            rows = db.execute(
                f"""
                SELECT * FROM tool_actions
                WHERE status = 'pending' {where}
                ORDER BY id DESC
                """,
                params
            ).fetchall()

        return [self._row(row) for row in rows]

    def recent(self, limit=50):

        self.expire_old()

        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM tool_actions ORDER BY id DESC LIMIT ?",
                (limit,)
            ).fetchall()

        return [self._row(row) for row in rows]
