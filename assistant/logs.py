"""
Cortana's log file: what she printed and every error, kept across restarts
so a problem can be looked up afterwards.

- %LOCALAPPDATA%\\Cortana\\logs\\cortana.log (the desktop app) or
  cortana-server.log (app.py run on its own), at most 1 MB each, plus 4
  older files (.1 ... .4); the oldest is dropped. Each process has its own
  file: Windows can't rotate a file another process is writing to.
- If the file can't be written or rotated (locked by another program),
  Cortana carries on; the log never breaks the app.
- Keys, tokens and passwords are blanked before anything is written.
- Successful page requests (the polling every few seconds) are left out;
  failed ones are kept.
- Chat messages and memories are never written here; only the short
  status lines the app already prints.
"""

import logging
import logging.handlers
import os
import re
import sys
import threading
import time
from pathlib import Path

LOG_FOLDER = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Cortana" / "logs"
LOG_NAME = "cortana.log"
SERVER_LOG_NAME = "cortana-server.log"
# After a failed rotation, keep writing to the same file and try again later.
ROTATION_RETRY_SECONDS = 300

# Set while this thread is writing a log line: anything printed meanwhile
# (logging's own error reports) goes to the console only, never back into
# the log, which would loop forever.
_writing = threading.local()
MAX_BYTES = 1_000_000
BACKUPS = 4

HIDDEN = "[hidden]"

# Names of settings whose values are secret (GEMINI_API_KEY, ..._TOKEN, ...).
SECRET_SETTING = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)", re.IGNORECASE)

SECRET_PATTERNS = [
    # Google API keys
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),
    # Authorization: Bearer xyz / Client-ID xyz
    re.compile(r"(?i)\b(bearer|client-id)\s+[A-Za-z0-9._~+/=\-]{8,}"),
    # key=..., api_key: "...", access_token=..., client_id=..., password=...
    re.compile(
        r"(?i)\b((?:api[_-]?)?key|access[_-]?key|[a-z_]*token|secret|password|client_id|authorization)"
        r"(\"?'?\s*[:=]\s*\"?'?)([^\s\"'&,;)]{6,})"
    ),
]


def known_secrets(environ=None):
    """The values of secret settings loaded from .env, long enough to matter."""
    environ = os.environ if environ is None else environ
    return sorted(
        (value for name, value in environ.items()
         if SECRET_SETTING.search(name) and value and len(value) >= 8),
        key=len, reverse=True,
    )


def redact(text, secrets=()):
    """The text with keys, tokens and passwords replaced by [hidden]."""
    for value in secrets:
        text = text.replace(value, HIDDEN)
    for pattern in SECRET_PATTERNS:
        if pattern.groups >= 3:
            text = pattern.sub(lambda m: m.group(1) + m.group(2) + HIDDEN, text)
        elif pattern.groups == 1:
            text = pattern.sub(lambda m: m.group(1) + " " + HIDDEN, text)
        else:
            text = pattern.sub(HIDDEN, text)
    return text


class RedactingFormatter(logging.Formatter):
    def format(self, record):
        return redact(super().format(record), known_secrets())


class QuietRequests(logging.Filter):
    """Drops the server's lines for requests that worked (the page polls
    every few seconds); keeps failed requests and real errors."""

    def filter(self, record):
        if record.name != "werkzeug" or record.levelno >= logging.WARNING:
            return True
        args = record.args if isinstance(record.args, tuple) else ()
        if len(args) >= 2:
            try:
                return int(str(args[1])) >= 400
            except ValueError:
                return True
        return True


class _PrintsToLog:
    """Stands in for stdout/stderr: each printed line becomes a log line, and
    still reaches the console when there is one (pythonw has none)."""

    def __init__(self, logger, level, console):
        self.logger, self.level, self.console = logger, level, console
        self.pending = ""
        self.lock = threading.Lock()

    def write(self, text):
        if self.console is not None:
            try:
                self.console.write(text)
            except Exception:
                pass
        if getattr(_writing, "active", False):
            return len(text)  # printed by the logging itself: console only
        with self.lock:
            self.pending += text
            *lines, self.pending = self.pending.split("\n")
        _writing.active = True
        try:
            for line in lines:
                if line.strip():
                    self.logger.log(self.level, line.rstrip())
        finally:
            _writing.active = False
        return len(text)

    def flush(self):
        if self.console is not None:
            try:
                self.console.flush()
            except Exception:
                pass

    encoding = "utf-8"

    def isatty(self):
        return False


class _SafeRotatingFile(logging.handlers.RotatingFileHandler):
    """A rotating log file that never breaks the app: if the file can't be
    rotated (another program has it open), it keeps writing to the same
    file and tries again later; if a line can't be written at all, a
    short note goes to the console (if there is one) and the line is lost."""

    rotation_failed_at = None

    def shouldRollover(self, record):
        if (self.rotation_failed_at is not None
                and time.monotonic() - self.rotation_failed_at < ROTATION_RETRY_SECONDS):
            return False
        return super().shouldRollover(record)

    def doRollover(self):
        try:
            super().doRollover()
            self.rotation_failed_at = None
        except OSError:
            self.rotation_failed_at = time.monotonic()
            if self.stream is None:
                self.stream = self._open()

    def handleError(self, record):
        if sys.__stderr__ is not None:
            try:
                sys.__stderr__.write(f"Couldn't write to the log file {self.baseFilename}\n")
            except Exception:
                pass


class _NotPrints(logging.Filter):
    def filter(self, record):
        return record.name != "cortana"


_set_up = False


def setup_logging(folder=None, capture_prints=True, name=LOG_NAME):
    """Starts the log file. Safe to call more than once. Returns its path."""
    global _set_up
    folder = Path(folder or LOG_FOLDER)
    path = folder / name
    if _set_up:
        return path
    folder.mkdir(parents=True, exist_ok=True)

    handler = _SafeRotatingFile(
        path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8", delay=True
    )
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                                            "%Y-%m-%d %H:%M:%S"))
    handler.addFilter(QuietRequests())

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    if sys.__stderr__ is not None:
        # Run from a terminal: warnings and errors still show there too
        # (printed lines already do).
        console = logging.StreamHandler(sys.__stderr__)
        console.setLevel(logging.WARNING)
        console.addFilter(_NotPrints())
        console.setFormatter(RedactingFormatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(console)
    # Werkzeug adds its own console handler only if none exists; with ours
    # on the root logger it uses that one (and the filter above).
    logging.getLogger("werkzeug").setLevel(logging.INFO)

    if capture_prints:
        console_out = sys.__stdout__ if sys.stdout is None else sys.stdout
        console_err = sys.__stderr__ if sys.stderr is None else sys.stderr
        sys.stdout = _PrintsToLog(logging.getLogger("cortana"), logging.INFO, console_out)
        sys.stderr = _PrintsToLog(logging.getLogger("cortana"), logging.WARNING, console_err)

    logging.getLogger("cortana").info("---- Cortana started ----")
    _set_up = True
    return path
