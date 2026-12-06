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
- "unknown":    it may or may not have happened (it broke off after it
                started, or Cortana stopped while it was running); never
                run again automatically
"""

import json
from datetime import datetime, timedelta, timezone

from assistant import memory as memory_module


# A pending action can only be approved within this window. An approval
# card from hours ago no longer matches what the user was talking about.
APPROVAL_WINDOW = timedelta(minutes=15)

MAX_STORED_RESULT_CHARS = 10000

# An approved action still "running" after this long was cut off (Cortana
# closed or crashed while it ran): whether it happened is unknown.
STALE_RUNNING = timedelta(minutes=10)

STALE_RUNNING_RESULT = {
    "error": (
        "Cortana stopped while this was running, so it is not known "
        "whether it happened. Check before trying it again."
    ),
    "outcome": "unknown",
}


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
        # Set by the assistant core:
        # - note_resolved(db, action): called inside the same transaction
        #   that rejects or expires an action, so its chat note is saved
        #   together with that change (exactly once, or not at all);
        # - after_expired(actions): called after approvals expired.
        self.note_resolved = None
        self.after_expired = None
        self.initialize_database()

    def connect(self):
        # Read DB_PATH at call time so tests can point it elsewhere.
        return memory_module.open_database(memory_module.DB_PATH)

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

            # When an approved action started running (to notice one that
            # was cut off). Empty for older actions.
            if "started_at" not in columns:
                db.execute(
                    "ALTER TABLE tool_actions ADD COLUMN started_at TEXT"
                )

            # Outside content (files, web pages, search results) read in
            # the same message before this action was requested, shown on
            # the approval card. Empty when there was none.
            if "sources" not in columns:
                db.execute(
                    "ALTER TABLE tool_actions ADD COLUMN sources TEXT"
                )

            # The task (assistant/tasks.py) this action was a step of.
            # Empty for older actions and for ones outside a task.
            if "task_id" not in columns:
                db.execute(
                    "ALTER TABLE tool_actions ADD COLUMN task_id INTEGER"
                )

            # What the action acts on, for the repeat check (Tool.target):
            # e.g. the resolved app or file. Empty for older actions.
            if "target" not in columns:
                db.execute(
                    "ALTER TABLE tool_actions ADD COLUMN target TEXT"
                )

            # The state of what a pending action would change (e.g. the
            # file's hash), recorded when the approval card was shown;
            # checked again on approval (Tool.snapshot). Empty otherwise.
            if "snapshot" not in columns:
                db.execute(
                    "ALTER TABLE tool_actions ADD COLUMN snapshot TEXT"
                )

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_tool_actions_task
                ON tool_actions (task_id)
            """)

    @staticmethod
    def _row(row):
        if row is None:
            return None

        item = dict(row)
        item["arguments"] = json.loads(item["arguments"])
        item["result"] = (
            json.loads(item["result"]) if item["result"] else None
        )
        item["sources"] = (
            json.loads(item["sources"]) if item.get("sources") else []
        )
        item["snapshot"] = (
            json.loads(item["snapshot"]) if item.get("snapshot") else None
        )
        return item

    def log(self, tool, risk, arguments, summary, status, result=None,
            conversation_id=None, sources=None, task_id=None, target=None,
            snapshot=None):

        now = _now().isoformat()
        finished = status not in ("pending", "running")

        with self.connect() as db:

            cursor = db.execute(
                """
                INSERT INTO tool_actions
                (tool, risk, arguments, summary, status, result,
                 created_at, resolved_at, conversation_id, sources, task_id,
                 target, snapshot)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    conversation_id,
                    _to_json(list(sources)) if sources else None,
                    task_id,
                    target,
                    _to_json(snapshot) if snapshot is not None else None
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
        stale = (_now() - STALE_RUNNING).isoformat()

        with self.connect() as db:
            # RETURNING: exactly the actions this call expired. Callers
            # running at the same time never get the same one (its status
            # is no longer 'pending' for them), so each is reported once.
            rows = db.execute(
                """
                UPDATE tool_actions
                SET status = 'expired', resolved_at = ?
                WHERE status = 'pending' AND created_at < ?
                RETURNING *
                """,
                (_now().isoformat(), cutoff)
            ).fetchall()
            expired = sorted((self._row(row) for row in rows), key=lambda a: a["id"])
            if self.note_resolved:
                for action in expired:
                    self.note_resolved(db, action)
            # Never run again: it may have happened.
            db.execute(
                """
                UPDATE tool_actions
                SET status = 'unknown', resolved_at = ?, result = ?
                WHERE status = 'running'
                  AND COALESCE(started_at, created_at) < ?
                """,
                (_now().isoformat(), _to_json(STALE_RUNNING_RESULT), stale)
            )

        if expired and self.after_expired:
            self.after_expired(expired)
        return expired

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
                SET status = 'running', started_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (_now().isoformat(), action_id)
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
            row = db.execute(
                """
                UPDATE tool_actions
                SET status = 'rejected', resolved_at = ?
                WHERE id = ? AND status = 'pending'
                RETURNING *
                """,
                (_now().isoformat(), action_id)
            ).fetchone()

            if row is not None:
                if self.note_resolved:
                    self.note_resolved(db, self._row(row))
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

    def same_action(self, conversation_id, tool, target, arguments,
                    task_id=None, unknown_ids=()):
        """
        The repeat check for a tool that changes something. Compares the
        recorded target (Tool.target; for older actions without one, the
        exact arguments), the tool, the task, the chat and the status;
        never the model's wording.

        Returns (blocking, earlier):
        - blocking: an action that did or may have done the same thing,
          so the new call must not run:
            - in the same task: completed, unknown, running or pending,
              or rejected or expired (an approval the user turned down
              or let lapse is not asked for again, also not when the
              task is continued; the user can ask for it anew);
            - anywhere in the chat: running or pending (it is happening
              or waiting for approval);
            - one of unknown_ids (this message's unknown outcomes).
        - earlier: otherwise, the newest completed or unknown one from an
          earlier task in the chat (the user asked again in a new
          message): it may run as a new action; the caller shows it.
        """

        self.expire_old()
        unknown_ids = {int(i) for i in unknown_ids}

        with self.connect() as db:
            rows = db.execute(
                """
                SELECT * FROM tool_actions
                WHERE tool = ?
                  AND (conversation_id IS ? OR (? IS NOT NULL AND task_id = ?))
                  AND status IN ('completed', 'unknown', 'running', 'pending',
                                 'rejected', 'expired')
                ORDER BY id DESC
                """,
                (tool, conversation_id, task_id, task_id)
            ).fetchall()

        earlier = None
        for row in rows:
            action = self._row(row)
            if action.get("target"):
                same = action["target"] == target
            else:
                same = action["arguments"] == arguments
            if not same:
                continue
            in_task = task_id is not None and action.get("task_id") == task_id
            if (in_task or action["status"] in ("running", "pending")
                    or action["id"] in unknown_ids):
                return action, None
            if earlier is None and action["status"] in ("completed", "unknown"):
                earlier = action

        return None, earlier

    def recent(self, limit=50):

        self.expire_old()

        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM tool_actions ORDER BY id DESC LIMIT ?",
                (limit,)
            ).fetchall()

        return [self._row(row) for row in rows]
