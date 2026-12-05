"""Daily limit used up: straight to the other model. /api/status doesn't block. The database waits instead of locking."""

from helpers import check, finish  # must be the first import

import time
import types as pytypes

from google.genai import errors

import assistant.core as core_module
from assistant import monitor

sleeps = []
core_module.time.sleep = lambda s: sleeps.append(s)
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

j = app_module.core
j.model, j.fallback_model = "primary", "backup"


def api_err(code, message):
    return errors.APIError(code, {"error": {"code": code, "message": message, "status": "RESOURCE_EXHAUSTED"}})


DAILY = api_err(429, "You exceeded your current quota. Quota exceeded for metric: "
                     "generate_content_free_tier_requests, quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier. "
                     "Please retry in 20h13m5s.")
MINUTE = api_err(429, "Quota exceeded, quotaId: GenerateRequestsPerMinutePerProjectPerModel-FreeTier. Please retry in 21s.")

check("a daily limit is recognised", core_module.is_daily_limit(DAILY))
check("a per-minute limit isn't", not core_module.is_daily_limit(MINUTE))
check("a long wait counts as daily", core_module.is_daily_limit(api_err(429, "Please retry in 3h0m0s.")))
check("an overloaded server isn't a limit", not core_module.is_daily_limit(api_err(503, "overloaded")))

calls = []
behaviour = {}


def fake_generate(model, contents, config):
    calls.append(model)
    error = behaviour.get(model)
    if error:
        raise error
    return pytypes.SimpleNamespace(text=f"from {model}")


j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content=fake_generate))

# --- daily limit on the main model
behaviour.update(primary=DAILY)
result = j.generate_with_recovery("hi", None, "test")
check("the other model answers", result.text == "from backup")
check("the used-up model was asked only once", calls == ["primary", "backup"])
check("no waiting before switching", sleeps == [])
resting = j.model_resting_until.get("primary", 0) - time.time()
check("it rests until about when Google said", 20 * 3600 < resting < 20 * 3600 + 900)

calls.clear()
result = j.generate_with_recovery("hi again", None, "test")
check("next time the other model is asked first", calls == ["backup"] and result.text == "from backup")

# --- both used up: still tried (the reset time is only an estimate)
calls.clear()
behaviour.update(backup=DAILY)
try:
    j.generate_with_recovery("hi", None, "test")
    failed = False
except errors.APIError:
    failed = True
check("when both are used up, the error comes back fast", failed and sleeps == [] and len(calls) == 2)

# --- the limit resets
j.model_resting_until.clear()
behaviour.clear()
calls.clear()
check("after the reset, the main model is first again",
      j.generate_with_recovery("hi", None, "test").text == "from primary" and calls == ["primary"])

# --- a short burst limit still waits and retries, as before
behaviour.update(primary=MINUTE)
calls.clear()
j.generate_with_recovery("hi", None, "test")
check("a per-minute limit is retried with short waits first",
      calls == ["primary", "primary", "primary", "backup"] and sleeps == [1, 2])
check("and doesn't put the model to rest", "primary" not in j.model_resting_until)

# --- the CPU reading
monitor.cpu_percent()  # the very first reading may wait once
time.sleep(monitor.MIN_SAMPLE_SECONDS + 0.05)
started = time.perf_counter()
stats = monitor.get_system_stats()
took = time.perf_counter() - started
check("system stats don't wait for the CPU reading", took < 0.1)
check("the CPU value is a percentage", 0 <= stats["cpu_percent"] <= 100)
started = time.perf_counter()
again = monitor.cpu_percent()
check("a reading right after repeats the last one, instantly",
      again == stats["cpu_percent"] and time.perf_counter() - started < 0.01)

# --- the database: WAL mode, and writes wait instead of failing
import sqlite3
import threading
import assistant.memory as memory_module

db = j.memory.connect()
check("the database runs in WAL mode", db.execute("PRAGMA journal_mode").fetchone()[0] == "wal")
check("a write waits for another one", db.execute("PRAGMA busy_timeout").fetchone()[0] == memory_module.BUSY_TIMEOUT_SECONDS * 1000)
db.close()

# One connection holds a write for a moment; another writes meanwhile.
holding = threading.Event()


def hold_a_write():
    holder = j.memory.connect()
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("INSERT INTO conversations (title, created_at, updated_at) VALUES ('x', 'now', 'now')")
    holding.set()
    time.sleep(0.3)
    holder.commit()
    holder.close()


release = threading.Thread(target=hold_a_write)
release.start()
holding.wait(5)
try:
    other = j.memory.connect()
    other.execute("BEGIN IMMEDIATE")
    other.execute("INSERT INTO conversations (title, created_at, updated_at) VALUES ('y', 'now', 'now')")
    other.commit()
    other.close()
    locked = False
except sqlite3.OperationalError:
    locked = True
release.join()
check("a second writer waits instead of 'database is locked'", not locked)

reader = j.memory.connect()
writer = j.memory.connect()
writer.execute("BEGIN IMMEDIATE")
writer.execute("INSERT INTO conversations (title, created_at, updated_at) VALUES ('z', 'now', 'now')")
started = time.perf_counter()
reader.execute("SELECT COUNT(*) FROM conversations").fetchone()
check("reading doesn't wait for a write", time.perf_counter() - started < 0.1)
writer.commit(); writer.close(); reader.close()

finish()
