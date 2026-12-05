"""The log file: kept across restarts, limited in size, no secrets, no polling noise."""

from helpers import check, finish, TEMP_DIR  # must be the first import

import io
import logging
import os

from assistant import logs

# Made-up values shaped like real ones.
FAKE_GOOGLE = "AIza" + "x" * 35
FAKE_SETTING = "pixabay-made-up-value-12345"

check("a Google key is hidden", FAKE_GOOGLE not in logs.redact(f"error with key {FAKE_GOOGLE} here"))
check("a key in a web address is hidden",
      "abcdef123456" not in logs.redact("GET https://pixabay.com/api/?key=abcdef123456&q=cats"))
check("the rest of the address stays", "q=cats" in logs.redact("https://pixabay.com/api/?key=abcdef123456&q=cats"))
check("a bearer token is hidden", "tok_abcdefgh123" not in logs.redact("Authorization: Bearer tok_abcdefgh123"))
check("an Unsplash Client-ID is hidden", "abcdefghijk123" not in logs.redact("Client-ID abcdefghijk123"))
check("a password is hidden", "hunter2hunter2" not in logs.redact('password="hunter2hunter2"'))
check("an access_token is hidden", "zzzzzzzzzz" not in logs.redact("access_token=zzzzzzzzzz"))
check("a value from .env is hidden wherever it appears",
      FAKE_SETTING not in logs.redact(f"oops {FAKE_SETTING}!", [FAKE_SETTING]))
check("normal text is unchanged",
      logs.redact("Cortana streaming from: gemini-3.5-flash-lite") == "Cortana streaming from: gemini-3.5-flash-lite")
check("secret settings are found by name",
      logs.known_secrets({"PIXABAY_API_KEY": FAKE_SETTING, "GEMINI_MODEL": "gemini-3.5-flash-lite",
                          "SHORT_KEY": "abc"}) == [FAKE_SETTING])


quiet = logs.QuietRequests()
record = logging.LogRecord("werkzeug", logging.INFO, __file__, 1, '"%s" %s %s',
                           ("GET /api/status HTTP/1.1", "200", "-"), None)
check("successful page polls are left out", quiet.filter(record) is False)
record.args = ("GET /api/nope HTTP/1.1", "404", "-")
check("failed requests are kept", quiet.filter(record) is True)
record.args = ("POST /api/chat HTTP/1.1", "500", "-")
check("server errors are kept", quiet.filter(record) is True)
other = logging.LogRecord("cortana", logging.INFO, __file__, 1, "Saved: 1", (), None)
check("Cortana's own lines are kept", quiet.filter(other) is True)

# The real file, in a temporary folder.
os.environ["TEST_MADE_UP_TOKEN"] = FAKE_SETTING
folder = TEMP_DIR / "logs"
path = logs.setup_logging(folder, capture_prints=False)
check("the log file is in its folder", path == folder / "cortana.log")
check("setting it up twice is harmless", logs.setup_logging(folder, capture_prints=False) == path)

logging.getLogger("cortana").info(f"model failed for key={FAKE_GOOGLE} and {FAKE_SETTING}")
logging.getLogger("werkzeug").info('"%s" %s %s', "GET /api/reminders HTTP/1.1", "200", "-")
logging.getLogger("werkzeug").info('"%s" %s %s', "GET /api/broken HTTP/1.1", "500", "-")
try:
    raise ValueError("something broke")
except ValueError:
    logging.getLogger("app").exception("Chat request failed")
for handler in logging.getLogger().handlers:
    handler.flush()

text = path.read_text(encoding="utf-8")
check("lines are written", "model failed for key=" in text)
check("no Google key in the file", FAKE_GOOGLE not in text)
check("no .env secret in the file", FAKE_SETTING not in text)
check("polling lines aren't in the file", "/api/reminders" not in text)
check("failed requests are", "/api/broken" in text)
check("errors keep their traceback", "Traceback" in text and "something broke" in text)

file_handler = next(h for h in logging.getLogger().handlers if hasattr(h, "maxBytes"))
check("the file is limited in size", file_handler.maxBytes == logs.MAX_BYTES and file_handler.backupCount == logs.BACKUPS)
check("it's added to, not replaced, on each start", file_handler.mode == "a")

# Printed lines (pythonw has no console) become log lines.
console = io.StringIO()
stream = logs._PrintsToLog(logging.getLogger("cortana"), logging.INFO, console)
stream.write("first half ")
stream.write("second half\nnext line\n")
for handler in logging.getLogger().handlers:
    handler.flush()
text = path.read_text(encoding="utf-8")
check("a printed line is logged whole", "first half second half" in text and "next line" in text)
check("and still reaches the console", console.getvalue() == "first half second half\nnext line\n")
check("no console is fine too", logs._PrintsToLog(logging.getLogger("cortana"), logging.INFO, None).write("x\n") == 2)

# A log file that can't be rotated or written (locked by another program
# or process) must never break printing.
import sys
handler_count = len(logging.getLogger().handlers)
saved_out, saved_err = sys.stdout, sys.stderr
sys.stdout = logs._PrintsToLog(logging.getLogger("cortana"), logging.INFO, None)
sys.stderr = logs._PrintsToLog(logging.getLogger("cortana"), logging.WARNING, None)
rollovers = []


def locked_rollover():
    rollovers.append(1)
    raise PermissionError("[WinError 32] The process cannot access the file because it is being used by another process")


original_should, original_do = file_handler.shouldRollover, file_handler.doRollover
file_handler.rotation_failed_at = None
file_handler.shouldRollover = lambda record: file_handler.rotation_failed_at is None
logs.logging.handlers.RotatingFileHandler.doRollover, real_do = (lambda self: locked_rollover()), logs.logging.handlers.RotatingFileHandler.doRollover
try:
    print("first line while the file can't rotate")
    print("second line while the file can't rotate")
    survived = True
except RecursionError:
    survived = False
finally:
    logs.logging.handlers.RotatingFileHandler.doRollover = real_do
    file_handler.shouldRollover = original_should
    sys.stdout, sys.stderr = saved_out, saved_err
for handler in logging.getLogger().handlers:
    handler.flush()
text = path.read_text(encoding="utf-8")
check("a locked log file doesn't break printing", survived)
check("the lines still go to the same file", "first line while the file can't rotate" in text
      and "second line while the file can't rotate" in text)
check("rotation isn't retried on every line", len(rollovers) == 1)

# Writing fails completely: printing carries on.
broken = logs._SafeRotatingFile(folder / "broken.log", maxBytes=10, backupCount=1, delay=True)
broken.emit = lambda record: broken.handleError(record)
logging.getLogger().addHandler(broken)
sys.stdout = logs._PrintsToLog(logging.getLogger("cortana"), logging.INFO, None)
try:
    print("a line no file can take")
    survived = True
except RecursionError:
    survived = False
finally:
    sys.stdout = saved_out
    logging.getLogger().removeHandler(broken)
check("a log that can't be written at all doesn't break printing", survived)
check("the server has its own log file", logs.SERVER_LOG_NAME != logs.LOG_NAME)

finish()
