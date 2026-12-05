"""
Reminders and timers.

They're kept in the same database as chats and memories, so they survive
a restart. A clock in the background fires each one when it's due and
tells whoever listens (the app speaks it and shows it; the desktop app
also shows a Windows notification). One that came due while she was off
fires as soon as she starts, marked as missed.

A fired reminder stays as an alert until it's dismissed or snoozed.
"""

import threading
from datetime import datetime, timedelta, timezone

import assistant.memory as memory_module

MAX_TEXT = 200
MAX_PENDING = 50
MAX_AHEAD = timedelta(days=366)
MIN_AHEAD = timedelta(seconds=5)
LATE_AFTER = timedelta(minutes=5)   # fired later than this counts as missed
SNOOZE_MINUTES = 5
MAX_WAIT_SECONDS = 5                # the clock looks at least this often


def _utc(moment):
    return moment.astimezone(timezone.utc)


def _iso(moment):
    return _utc(moment).isoformat(timespec="seconds")


def _parse(text):
    return datetime.fromisoformat(text) if text else None


def describe_when(due, now=None):
    """'today at 14:30', 'tomorrow at 09:00', 'Mon 8 Dec at 18:00'."""
    now = (now or datetime.now(timezone.utc)).astimezone()
    local = due.astimezone()
    days = (local.date() - now.date()).days
    clock = local.strftime("%H:%M")
    if days == 0:
        return f"today at {clock}"
    if days == 1:
        return f"tomorrow at {clock}"
    return f"{local.strftime('%a')} {local.day} {local.strftime('%b')} at {clock}"


def describe_wait(due, now=None):
    """'in 20 minutes', 'in 1 hour 5 minutes', 'in 30 seconds'."""
    now = now or datetime.now(timezone.utc)
    seconds = max(0, round((due - now).total_seconds()))
    if seconds < 60:
        return f"in {seconds} seconds"
    minutes = round(seconds / 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    parts = []
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if minutes and not days:
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    return "in " + " ".join(parts)


class ReminderError(ValueError):
    """A reminder that can't be set (the message says why)."""


class Reminders:

    def __init__(self, now=None):
        # now: the current time (tests give a fake clock)
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.listeners = []
        # True when the server says due reminders aloud itself, so the
        # page doesn't read them a second time.
        self.speaks_aloud = False
        self._wake = threading.Event()
        self._clock = None
        self._lock = threading.Lock()
        self._create_table()

    # ---- storage ----

    def connect(self):
        # Read DB_PATH at call time so tests can point it elsewhere.
        return memory_module.open_database(memory_module.DB_PATH)

    def _create_table(self):
        with self.connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    fired_at TEXT,
                    missed INTEGER NOT NULL DEFAULT 0,
                    spoken INTEGER NOT NULL DEFAULT 0
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders (status, due_at)")

    def _row(self, row):
        if row is None:
            return None
        due = _parse(row["due_at"])
        now = self._now()
        return {
            "id": row["id"],
            "text": row["text"],
            "due_at": row["due_at"],
            "when": describe_when(due, now),
            "wait": describe_wait(due, now) if row["status"] == "pending" else None,
            "status": row["status"],
            "fired_at": row["fired_at"],
            "missed": bool(row["missed"]),
            "spoken": bool(row["spoken"]),
        }

    def get(self, reminder_id):
        with self.connect() as db:
            return self._row(db.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone())

    def add(self, text, due):
        """A new reminder. due: an aware datetime. Raises ReminderError."""
        text = " ".join(str(text or "").split())
        if not text:
            raise ReminderError("Say what the reminder is for.")
        if len(text) > MAX_TEXT:
            raise ReminderError(f"Keep the reminder under {MAX_TEXT} characters.")
        if due.tzinfo is None:
            raise ReminderError("The time needs a timezone.")
        now = self._now()
        if due < now + MIN_AHEAD:
            raise ReminderError(
                f"That time has already passed (it's now {describe_when(now, now)})."
            )
        if due > now + MAX_AHEAD:
            raise ReminderError("Reminders can be at most a year ahead.")

        with self._lock, self.connect() as db:
            pending = db.execute("SELECT COUNT(*) FROM reminders WHERE status = 'pending'").fetchone()[0]
            if pending >= MAX_PENDING:
                raise ReminderError(f"There are already {MAX_PENDING} reminders; cancel some first.")
            cursor = db.execute(
                "INSERT INTO reminders (text, due_at, created_at) VALUES (?, ?, ?)",
                (text, _iso(due), _iso(now)),
            )
            reminder_id = cursor.lastrowid
        self._wake.set()
        return self.get(reminder_id)

    def upcoming(self):
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM reminders WHERE status = 'pending' ORDER BY due_at"
            ).fetchall()
        return [self._row(row) for row in rows]

    def alerts(self):
        """Fired reminders not yet dismissed, oldest first."""
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM reminders WHERE status = 'fired' ORDER BY fired_at, id"
            ).fetchall()
        return [self._row(row) for row in rows]

    def _set_status(self, reminder_id, new_status, allowed):
        with self._lock, self.connect() as db:
            row = db.execute("SELECT status FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
            if row is None or row["status"] not in allowed:
                return None
            db.execute("UPDATE reminders SET status = ? WHERE id = ?", (new_status, reminder_id))
        return self.get(reminder_id)

    def cancel(self, reminder_id):
        """Cancels one that hasn't gone off yet (or clears an alert)."""
        return self._set_status(reminder_id, "cancelled", ("pending", "fired"))

    def dismiss(self, reminder_id):
        return self._set_status(reminder_id, "done", ("fired",))

    def snooze(self, reminder_id, minutes=SNOOZE_MINUTES):
        due = self._now() + timedelta(minutes=minutes)
        with self._lock, self.connect() as db:
            row = db.execute("SELECT status FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
            if row is None or row["status"] != "fired":
                return None
            db.execute(
                "UPDATE reminders SET status = 'pending', due_at = ?, fired_at = NULL, "
                "missed = 0, spoken = 0 WHERE id = ?",
                (_iso(due), reminder_id),
            )
        self._wake.set()
        return self.get(reminder_id)

    # ---- the clock ----

    def fire_due(self):
        """Marks every reminder that's due as fired and returns them."""
        now = self._now()
        with self._lock, self.connect() as db:
            rows = db.execute(
                "SELECT * FROM reminders WHERE status = 'pending' AND due_at <= ? ORDER BY due_at",
                (_iso(now),),
            ).fetchall()
            for row in rows:
                missed = now - _parse(row["due_at"]) > LATE_AFTER
                db.execute(
                    "UPDATE reminders SET status = 'fired', fired_at = ?, missed = ?, spoken = ? "
                    "WHERE id = ?",
                    (_iso(now), int(missed), int(self.speaks_aloud), row["id"]),
                )
        return [self.get(row["id"]) for row in rows]

    def seconds_until_next(self):
        with self.connect() as db:
            row = db.execute(
                "SELECT due_at FROM reminders WHERE status = 'pending' ORDER BY due_at LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return max(0.0, (_parse(row["due_at"]) - self._now()).total_seconds())

    def start_clock(self):
        if self._clock:
            return
        self._clock = threading.Thread(target=self._run_clock, daemon=True)
        self._clock.start()

    def _run_clock(self):
        while True:
            try:
                fired = self.fire_due()
                if fired:
                    for listener in list(self.listeners):
                        try:
                            listener(fired)
                        except Exception as error:
                            print(f"Reminder listener failed: {error}")
                wait = self.seconds_until_next()
            except Exception as error:
                print(f"Reminder clock problem: {error}")
                wait = None
            self._wake.wait(MAX_WAIT_SECONDS if wait is None else min(wait + 0.05, MAX_WAIT_SECONDS))
            self._wake.clear()


def parse_when(at=None, in_minutes=None, now=None):
    """
    The due time from the model's arguments: in_minutes from now, or at
    a local time ("2026-12-06 09:00", "2026-12-06T09:00", or "09:00" for
    the next time it's 09:00). Raises ReminderError.
    """
    now = now or datetime.now(timezone.utc)
    if (at is None) == (in_minutes is None):
        raise ReminderError("Give either in_minutes or at (not both).")
    if in_minutes is not None:
        if in_minutes <= 0:
            raise ReminderError("in_minutes must be more than 0.")
        return now + timedelta(minutes=float(in_minutes))

    text = str(at).strip().replace("/", "-")
    try:
        if len(text) <= 5 and ":" in text:
            hour, minute = (int(part) for part in text.split(":"))
            local_now = now.astimezone()
            due = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if due <= local_now:
                due += timedelta(days=1)
            return due
        due = datetime.fromisoformat(text)
    except ValueError:
        raise ReminderError(
            'Give "at" as a local date and time like "2026-12-06 09:00", or just "09:00".'
        ) from None
    if due.tzinfo is None:
        due = due.astimezone()  # local time
    return due
