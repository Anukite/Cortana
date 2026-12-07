"""
Task records: what a message that used tools set out to do, and how far
it got. Kept apart from chat messages, in the same database.

A task is made when a message's first tool call happens (plain chat makes
none). It stores only what nothing else records:
- the user's objective (their message),
- its state and why it stopped,
- the steps still to do, as the model described them (later).

Everything else is read from the action log (tool_actions, linked by
task_id), never copied: which steps ran, with which arguments, their
outcome and their stored result. So a step only counts as done when the
action log says "completed" with a result; nothing the model writes can
mark a step done or make a done step look unfinished.

States (and the only allowed changes, see TRANSITIONS):
- "active":           the message is being answered right now
- "waiting_approval": the answer ended; some of its actions wait for the user
- "interrupted":      the answer broke off (round limit, error, timeout,
                      daily limit, Cortana stopped) with nothing waiting
- "ready":            every approval was answered and at least one was
                      approved: the task could go on from here
- "done":             the answer ended normally with nothing waiting
- "abandoned":        all its approvals were rejected or expired, or it
                      was left unfinished for ABANDON_AFTER
"done" and "abandoned" are final.

Continuing (only when the user asks for it, see choose_to_continue): an
unfinished task ("interrupted", "ready" or "waiting_approval") goes back
to "active" for one more message, and is finished again like any other
when that answer ends. Nothing runs because a task is continued: the
model is shown the action log and every new call passes the usual
checks (approval, repeat check). The "remaining" list is never used to
decide what to do.

Automatic continuation (after the user approved the task's last waiting
action, see claim_continuation): a "ready" task may go on by itself, but
only with the model rounds its answers have left (round_budget), and
only if some are left. Each answer reserves its rounds when it starts
(the budget is set to 0) and gives back the ones it didn't use when it
ends (finish_turn). So all the answers that follow one user message
share MAX_TOOL_ROUNDS between them, a crash leaves 0 (never more than
what was really left), and only a message from the user grants a fresh
set of rounds. One exception: a continuation with a single round left
gets MIN_CONTINUATION_ROUNDS (2), because one tool step and the reply
that reports it take two model requests. That can happen only once per
user message (a continuation that stops at a new approval uses both
rounds and leaves 0), so one user message leads to at most
MAX_TOOL_ROUNDS + 1 model requests.
"""

import json
from datetime import datetime, timedelta, timezone

from assistant import memory as memory_module


STATES = ("active", "waiting_approval", "interrupted", "ready", "done", "abandoned")

TRANSITIONS = {
    "active": {"waiting_approval", "interrupted", "done"},
    "waiting_approval": {"ready", "abandoned", "active"},
    "interrupted": {"abandoned", "active"},
    "ready": {"abandoned", "active"},
    "done": set(),
    "abandoned": set(),
}

# Unfinished tasks the user can continue.
RESUMABLE = ("interrupted", "ready", "waiting_approval")

# Why an answer stopped early (stop_reason).
STOP_REASONS = ("round_limit", "error", "timeout", "quota", "empty_reply", "stopped")

# The fewest rounds an automatic continuation is given, if it has any
# left: one tool step and the reply that reports it. A task with 0 left
# is never eligible (ELIGIBLE), so 0 is never raised.
MIN_CONTINUATION_ROUNDS = 2

# Actions that keep a task waiting: asked for, or approved and still running.
UNSETTLED = "status IN ('pending', 'running')"

# A task may continue by itself (claim_continuation) only if it is "ready",
# has rounds left, nothing in it is still waiting or running, nothing was
# turned down or ran out of time, no outcome is uncertain, and the user
# approved at least one of its actions. Anything else needs the user to say
# "continue". (round_budget is NULL in tasks from before it existed: no
# automatic continuation for those.)
ELIGIBLE = """
    tasks.status = 'ready'
    AND COALESCE(tasks.round_budget, 0) > 0
    AND NOT EXISTS (
        SELECT 1 FROM tool_actions a WHERE a.task_id = tasks.id
        AND a.status IN ('pending', 'running', 'unknown', 'rejected', 'expired'))
    AND EXISTS (
        SELECT 1 FROM tool_actions a WHERE a.task_id = tasks.id
        AND a.started_at IS NOT NULL)
"""

# "active" this long without a change: the message's answer is no longer
# running (Cortana was closed or crashed), so the task was interrupted.
STALE_ACTIVE = timedelta(minutes=15)
# Unfinished tasks are given up after this long.
ABANDON_AFTER = timedelta(hours=24)

MAX_OBJECTIVE_CHARS = 2000
MAX_REMAINING_STEPS = 12
MAX_STEP_CHARS = 300
RESULT_DIGEST_CHARS = 300


def _now():
    return datetime.now(timezone.utc)


class TaskError(ValueError):
    """A change the task record doesn't allow."""


class TaskStore:

    def __init__(self, actions=None):
        # The action log (ActionStore), to expire approvals before tasks
        # are looked at. Its table must exist: create it first.
        self.actions = actions
        # Set by the assistant core: note_ready(db, task), called inside
        # the transaction that moves a task to "ready" when it can't go on
        # by itself, so the "can be continued" note is saved with that
        # change, once.
        self.note_ready = None
        self.initialize_database()

    def connect(self):
        # Read DB_PATH at call time so tests can point it elsewhere.
        return memory_module.open_database(memory_module.DB_PATH)

    def initialize_database(self):
        """Additive only: a new table and new columns, nothing existing is
        changed."""

        with self.connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id INTEGER,
                    objective TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    stop_reason TEXT,
                    remaining TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_tasks_conversation
                ON tasks (conversation_id, status)
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
            # Model rounds the task's answers have left (see the module
            # notes). NULL in older rows: read as 0.
            if "round_budget" not in columns:
                db.execute("ALTER TABLE tasks ADD COLUMN round_budget INTEGER")

    # ---- changes ----------------------------------------------------------

    def create(self, conversation_id, objective):
        now = _now().isoformat()
        with self.connect() as db:
            cursor = db.execute(
                """
                INSERT INTO tasks (conversation_id, objective, status, round_budget,
                                   created_at, updated_at)
                VALUES (?, ?, 'active', 0, ?, ?)
                """,
                (conversation_id, str(objective)[:MAX_OBJECTIVE_CHARS], now, now)
            )
            return cursor.lastrowid

    def _move(self, db, task_id, new_status, stop_reason=None, keep_reason=False,
              round_budget=None):
        """Change the state, only along TRANSITIONS, atomically (with the
        round budget, if given). Returns True if it changed, False if the
        task wasn't in a state that may change to new_status (e.g. it
        already moved on)."""

        if new_status not in STATES:
            raise TaskError(f"Unknown task state: {new_status}")
        if stop_reason is not None and stop_reason not in STOP_REASONS:
            raise TaskError(f"Unknown stop reason: {stop_reason}")

        allowed_from = [s for s, targets in TRANSITIONS.items() if new_status in targets]
        if not allowed_from:
            return False
        marks = ",".join("?" * len(allowed_from))
        reason_sql = "" if keep_reason else ", stop_reason = ?"
        params = [new_status, _now().isoformat()]
        if not keep_reason:
            params.append(stop_reason)
        budget_sql = ""
        if round_budget is not None:
            budget_sql = ", round_budget = ?"
            params.append(max(0, int(round_budget)))
        cursor = db.execute(
            f"""
            UPDATE tasks SET status = ?, updated_at = ?{reason_sql}{budget_sql}
            WHERE id = ? AND status IN ({marks})
            """,
            (*params, task_id, *allowed_from)
        )
        return cursor.rowcount == 1

    def finish_turn(self, task_id, stop_reason=None, rounds_used=None, granted=None):
        """
        The message's answer is over. Its state follows from its actions,
        not from what the model said: anything still pending (or approved
        and still running) makes it "waiting_approval"; otherwise a
        stop_reason makes it "interrupted", and a normal end makes it
        "done". The stop_reason is kept either way. Only an "active" task
        can finish.

        granted: the rounds this answer was given; rounds_used: how many
        it started. What's left is saved, in the same change, as the
        task's round budget (0 if either is unknown).
        """

        if task_id is None:
            return None
        if stop_reason is not None and stop_reason not in STOP_REASONS:
            raise TaskError(f"Unknown stop reason: {stop_reason}")

        left = 0
        if granted is not None and rounds_used is not None:
            left = max(0, int(granted) - int(rounds_used))

        with self.connect() as db:
            waiting = self._count(db, task_id, UNSETTLED)
            if waiting:
                new_status = "waiting_approval"
            elif stop_reason:
                new_status = "interrupted"
            else:
                new_status = "done"
            self._move(db, task_id, new_status, stop_reason, round_budget=left)

        return self.get(task_id)

    def refresh(self, task_id):
        """
        After an approval was answered (approved, rejected or expired):
        a task waiting for approvals moves on once none is left pending
        or running: to "ready" (it can be continued) if at least one was
        approved or its answer broke off before it finished (a
        stop_reason), else to "abandoned" (it ended normally and the user
        turned everything down). A task that becomes "ready" but can't go
        on by itself gets the "can be continued" note, in the same change.
        """

        if task_id is None:
            return None

        with self.connect() as db:
            row = db.execute("SELECT status, stop_reason FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is not None and row["status"] == "waiting_approval":
                if not self._count(db, task_id, UNSETTLED):
                    approved = self._count(db, task_id, "started_at IS NOT NULL")
                    can_go_on = approved or row["stop_reason"] is not None
                    moved = self._move(db, task_id, "ready" if can_go_on else "abandoned", keep_reason=True)
                    if moved and can_go_on and self.note_ready and not self._eligible(db, task_id):
                        task = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
                        self.note_ready(db, dict(task))

        return self.get(task_id)

    def set_remaining(self, task_id, steps):
        """
        The steps still to do, as the model described them. A step that
        names an action that already completed is left out: a done step
        can't be recorded as unfinished.
        """

        cleaned = []
        done = {s.lower() for s in self._completed_summaries(task_id)}
        for step in steps or []:
            text = " ".join(str(step).split())[:MAX_STEP_CHARS]
            if text and text.lower() not in done:
                done.add(text.lower())  # also drops repeats
                cleaned.append(text)
        cleaned = cleaned[:MAX_REMAINING_STEPS]

        with self.connect() as db:
            db.execute(
                "UPDATE tasks SET remaining = ?, updated_at = ? WHERE id = ? AND status NOT IN ('done', 'abandoned')",
                (json.dumps(cleaned, ensure_ascii=False), _now().isoformat(), task_id)
            )
        return cleaned

    def resume(self, task_id):
        """Continue an unfinished task (the user asked): back to "active".
        False if it isn't unfinished any more (e.g. already continued).
        The user's message grants its own fresh rounds, so any budget left
        is reserved (set to 0) in the same change."""

        with self.connect() as db:
            return self._move(db, task_id, "active", keep_reason=True, round_budget=0)

    def claim_continuation(self, task_id, conversation_id):
        """
        Let a "ready" task go on by itself, after the user approved its
        last waiting action. Checks every condition (ELIGIBLE, and that it
        belongs to this chat) and moves it to "active" in one write
        transaction (BEGIN IMMEDIATE takes the write lock before reading),
        so nothing can change in between and only one caller can win: a
        second automatic continuation or the user's "continue" finds it
        "active". The rounds left are reserved (budget set to 0) and
        returned, but at least MIN_CONTINUATION_ROUNDS (1 left gives 2;
        2 or more are returned unchanged; 0 is never eligible): the
        continuation may use only those. None if the task can't continue
        by itself.
        """

        db = self.connect()
        db.isolation_level = None  # BEGIN / COMMIT written out below
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    f"SELECT round_budget FROM tasks WHERE id = ? AND conversation_id IS ? AND {ELIGIBLE}",
                    (task_id, conversation_id)
                ).fetchone()
                if row is None:
                    db.execute("ROLLBACK")
                    return None
                moved = db.execute(
                    """
                    UPDATE tasks SET status = 'active', round_budget = 0, updated_at = ?
                    WHERE id = ? AND status = 'ready'
                    """,
                    (_now().isoformat(), task_id)
                ).rowcount
                if moved != 1:  # can't happen under the lock; never claim twice
                    db.execute("ROLLBACK")
                    return None
                db.execute("COMMIT")
                return max(int(row["round_budget"]), MIN_CONTINUATION_ROUNDS)
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        finally:
            db.close()

    def note_still_ready(self, task_id, conversation_id):
        """
        The page got an approval that let this task go on by itself, but
        didn't start it (approved in the Actions view, another chat was
        open, or the chat was busy). Save the "can be continued" note in
        its chat, once, if the task is still waiting to go on by itself.
        Nothing is started and nothing about the task changes. True if a
        note was saved.
        """

        if self.note_ready is None:
            return False
        db = self.connect()
        db.isolation_level = None  # BEGIN / COMMIT written out below
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    f"SELECT * FROM tasks WHERE id = ? AND conversation_id IS ? AND {ELIGIBLE}",
                    (task_id, conversation_id)
                ).fetchone()
                noted = row is not None and bool(self.note_ready(db, dict(row), once=True))
                db.execute("COMMIT")
                return noted
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        finally:
            db.close()

    def continuable(self, task_id, conversation_id):
        """Whether claim_continuation would succeed right now (a read only,
        e.g. for the approval's answer to suggest continuing; the claim
        checks again)."""

        if task_id is None:
            return False
        with self.connect() as db:
            return self._eligible(db, task_id, conversation_id, check_chat=True)

    @staticmethod
    def _eligible(db, task_id, conversation_id=None, check_chat=False):
        chat_sql = " AND conversation_id IS ?" if check_chat else ""
        params = (task_id, conversation_id) if check_chat else (task_id,)
        return db.execute(
            f"SELECT 1 FROM tasks WHERE id = ?{chat_sql} AND {ELIGIBLE}", params
        ).fetchone() is not None

    def recover_after_restart(self):
        """At start-up no answer is running, so a task still "active" was
        cut off when Cortana closed: record it as stopped right away (not
        only after STALE_ACTIVE), so it can be continued."""

        with self.connect() as db:
            for row in db.execute("SELECT id FROM tasks WHERE status = 'active'").fetchall():
                waiting = self._count(db, row["id"], UNSETTLED)
                self._move(db, row["id"], "waiting_approval" if waiting else "interrupted", "stopped")

    def expire_old(self):
        """Tasks left behind: an "active" one whose answer stopped running
        (Cortana closed) is interrupted; unfinished ones are given up
        after ABANDON_AFTER."""

        if self.actions is not None:
            self.actions.expire_old()  # approvals nobody answered in time

        stale = (_now() - STALE_ACTIVE).isoformat()
        old = (_now() - ABANDON_AFTER).isoformat()

        with self.connect() as db:
            waiting = db.execute(
                "SELECT id FROM tasks WHERE status = 'waiting_approval'"
            ).fetchall()
        for row in waiting:
            self.refresh(row["id"])  # e.g. its last approval expired

        with self.connect() as db:
            for row in db.execute(
                "SELECT id FROM tasks WHERE status = 'active' AND updated_at < ?", (stale,)
            ).fetchall():
                waiting = self._count(db, row["id"], UNSETTLED)
                self._move(db, row["id"], "waiting_approval" if waiting else "interrupted", "stopped")
            for row in db.execute(
                """
                SELECT id FROM tasks
                WHERE status IN ('interrupted', 'ready', 'waiting_approval') AND updated_at < ?
                """, (old,)
            ).fetchall():
                self._move(db, row["id"], "abandoned", keep_reason=True)

    # ---- reading ----------------------------------------------------------

    @staticmethod
    def _count(db, task_id, condition):
        return db.execute(
            f"SELECT COUNT(*) FROM tool_actions WHERE task_id = ? AND {condition}",
            (task_id,)
        ).fetchone()[0]

    def _completed_summaries(self, task_id):
        with self.connect() as db:
            rows = db.execute(
                "SELECT summary FROM tool_actions WHERE task_id = ? AND status = 'completed'",
                (task_id,)
            ).fetchall()
        return [row["summary"] for row in rows]

    def get(self, task_id):
        """
        (Call expire_old() first for an up-to-date state; open_task does.)

        The task with its steps, read from the action log:
        - steps:     every action of the task, in order (id, tool,
                     arguments, summary, status, a short result digest,
                     sources of outside content read before it)
        - completed / pending / failed / unknown / refused: the steps by
          outcome ("failed": it did nothing; "unknown": it may have
          happened; "refused": invalid, never ran; rejected/expired
          approvals are listed under failed with their status)
        - remaining: the model's own list of what's left, minus anything
          that has completed since
        """

        with self.connect() as db:
            row = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                return None
            actions = db.execute(
                "SELECT * FROM tool_actions WHERE task_id = ? ORDER BY id", (task_id,)
            ).fetchall()

        task = dict(row)
        steps = []
        for action in actions:
            action = dict(action)
            result = action["result"]
            steps.append({
                "action_id": action["id"],
                "tool": action["tool"],
                "arguments": json.loads(action["arguments"]),
                "summary": action["summary"],
                "status": action["status"],
                "result": None if result is None else result[:RESULT_DIGEST_CHARS],
                "sources": json.loads(action["sources"]) if action.get("sources") else [],
                "approved": action.get("started_at") is not None,
            })

        def by(*statuses):
            return [s for s in steps if s["status"] in statuses]

        done_summaries = {s["summary"].lower() for s in by("completed")}
        remaining = json.loads(task["remaining"]) if task["remaining"] else []

        task.update({
            "steps": steps,
            "completed": by("completed"),
            "pending": by("pending", "running"),
            "failed": by("failed", "rejected", "expired"),
            "unknown": by("unknown"),
            "refused": by("invalid"),
            "remaining": [r for r in remaining if r.lower() not in done_summaries],
        })
        return task

    def open_task(self, conversation_id):
        """The chat's newest task that isn't finished, or None."""

        self.expire_old()
        with self.connect() as db:
            row = db.execute(
                """
                SELECT id FROM tasks
                WHERE conversation_id IS ? AND status NOT IN ('done', 'abandoned')
                ORDER BY id DESC LIMIT 1
                """,
                (conversation_id,)
            ).fetchone()
        return self.get(row["id"]) if row else None

    def unfinished(self, conversation_id):
        """This chat's tasks that can be continued, newest first (never
        another chat's)."""

        self.expire_old()
        marks = ",".join("?" * len(RESUMABLE))
        with self.connect() as db:
            rows = db.execute(
                f"""
                SELECT * FROM tasks
                WHERE conversation_id IS ? AND status IN ({marks})
                ORDER BY id DESC
                """,
                (conversation_id, *RESUMABLE)
            ).fetchall()
        return [dict(row) for row in rows]

    def choose_to_continue(self, conversation_id, number=None):
        """
        Which task "continue" means, in this chat only. Returns
        {"kind": ..., "task": ..., "tasks": [...]}:
        - "task":      continue this one: the task with that number, or
                       the only unfinished one, or the newest unfinished
                       one if it is also the chat's newest task (the one
                       that just stopped)
        - "ask":       several unfinished tasks and the newest task of the
                       chat is finished: which one is meant is unclear
        - "not_found": a number was given that is no unfinished task here
        - "none":      nothing in this chat to continue
        """

        tasks = self.unfinished(conversation_id)

        if number is not None:
            match = [t for t in tasks if t["id"] == number]
            return {"kind": "task" if match else "not_found",
                    "task": match[0] if match else None, "tasks": tasks}

        if not tasks:
            return {"kind": "none", "task": None, "tasks": []}

        with self.connect() as db:
            newest = db.execute(
                "SELECT MAX(id) FROM tasks WHERE conversation_id IS ?", (conversation_id,)
            ).fetchone()[0]

        if len(tasks) == 1 or tasks[0]["id"] == newest:
            return {"kind": "task", "task": tasks[0], "tasks": tasks}
        return {"kind": "ask", "task": None, "tasks": tasks}

    def for_conversation(self, conversation_id, limit=20):
        with self.connect() as db:
            rows = db.execute(
                "SELECT id FROM tasks WHERE conversation_id IS ? ORDER BY id DESC LIMIT ?",
                (conversation_id, limit)
            ).fetchall()
        return [self.get(row["id"]) for row in rows]
