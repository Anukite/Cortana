"""Gemini requests: one retry layer, time limits for streamed answers and
for a whole round, a clear daily-limit message, progress kept when a
reply breaks off, and actions whose outcome is unknown never run twice.
Fake models only; nothing reaches Gemini."""

from helpers import check, finish  # must be the first import

import threading
import time
import types as pytypes
from datetime import timedelta

from google.genai import errors

import assistant.core as core_module
from assistant import actions as actions_module
from assistant.toolkit import Param, Tool, ToolInputError

sleeps = []
real_sleep = time.sleep
core_module.time.sleep = lambda s: sleeps.append(s)
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

j = app_module.core


def wait(seconds):
    threading.Event().wait(seconds)  # a real wait (time.sleep is faked)


def api_err(code, message="m", status="UNAVAILABLE"):
    return errors.APIError(code, {"error": {"code": code, "message": message, "status": status}})


OVERLOADED = api_err(503, "The model is overloaded.")
DAILY = api_err(429, "Quota exceeded, quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier. "
                     "Please retry in 5h0m0s.", "RESOURCE_EXHAUSTED")


def text(t):
    return pytypes.SimpleNamespace(function_calls=None, text=t)


def call(name, args=None):
    return pytypes.SimpleNamespace(function_calls=[pytypes.SimpleNamespace(name=name, args=args or {})], text=None)


class Slow:
    """A pause inside a fake stream (before the next piece)."""
    def __init__(self, seconds):
        self.seconds = seconds


# Each model request takes the next entry: a list of pieces (text, calls,
# Slow pauses, or an exception raised mid-stream), or an exception raised
# before anything is sent.
rounds, requests, configs = [], [], []
streams_closed = []


def fake_stream(model, contents, config):
    requests.append(model)
    configs.append(config)
    step = rounds.pop(0)
    if isinstance(step, Exception):
        raise step
    try:
        for piece in step:
            if isinstance(piece, Slow):
                wait(piece.seconds)
            elif isinstance(piece, Exception):
                raise piece
            else:
                yield piece
    finally:
        streams_closed.append(model)


j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content_stream=fake_stream))
j.model, j.fallback_model = "primary", "backup"


def reset():
    rounds.clear(), requests.clear(), configs.clear(), sleeps.clear(), streams_closed.clear()
    j.model_resting_until.clear()
    j.request_timeout = core_module.REQUEST_TIMEOUT_SECONDS
    j.round_timeout = core_module.ROUND_TIMEOUT_SECONDS
    j.clock = time.monotonic


def new_chat():
    chat = j.memory.create_conversation()
    return chat["id"] if isinstance(chat, dict) else chat


def ask(message, chat):
    events = list(j.respond_stream(message, chat))
    return events[-1], events


def saved(chat):
    return j.memory.recent(limit=50, conversation_id=chat)


def helpers_alive():
    return [t for t in threading.enumerate() if t.name == "gemini-stream" and t.is_alive()]


def settle(seconds=2.0):
    """Wait until every stream helper thread has finished."""
    end = time.monotonic() + seconds
    while helpers_alive() and time.monotonic() < end:
        wait(0.02)
    return not helpers_alive()


# ---- the client: the SDK never retries, limits are set -----------------
client = core_module.make_chat_client("test-key-not-real")
api = client._api_client
check("the SDK makes one attempt per request (no second retry layer)",
      api._retry.stop.max_attempt_number == 1
      and api._http_options.retry_options.attempts == 1)
built = api._build_request("post", "models/m:streamGenerateContent", {}, None)
check("each wait for data is limited to 30 seconds", built.timeout == 30.0)
check("a long healthy answer isn't cut off at 30 s by the server",
      built.headers.get("X-Server-Timeout") == "120")
check("the API key header is still sent", "x-goog-api-key" in {k.lower() for k in built.headers})

# ---- an ordinary answer ---------------------------------------------------
reset()
chat = new_chat()
rounds[:] = [[text("Hello, "), text("Chief.")]]
done, _ = ask("hi", chat)
check("an ordinary answer: one request, saved", done["reply"] == "Hello, Chief." and not done["is_status"]
      and requests == ["primary"] and len(saved(chat)) == 2)
check("the SDK is told not to resume broken streams on its own",
      configs[0].automatic_continuation is False)
check("the stream was closed and its helper finished", streams_closed == ["primary"] and settle())

# ---- a short overload: retried on the same model ---------------------------
reset()
chat = new_chat()
rounds[:] = [OVERLOADED, [text("Back.")]]
done, _ = ask("hi", chat)
check("a 503 is retried once after 1 s, then answers",
      done["reply"] == "Back." and requests == ["primary", "primary"] and sleeps == [1])

# ---- retries used up ---------------------------------------------------------
reset()
chat = new_chat()
rounds[:] = [OVERLOADED, OVERLOADED, OVERLOADED, OVERLOADED]
done, _ = ask("hi", chat)
check("main model 3 attempts, fallback 1, then a clear failure",
      requests == ["primary", "primary", "primary", "backup"] and sleeps == [1, 2]
      and done["reply"] == core_module.REQUEST_FAILED_REPLY and done["is_status"])
check("nothing is saved for a plain failure", saved(chat) == [])

# ---- daily limit used up on both models ------------------------------------
reset()
chat = new_chat()
rounds[:] = [DAILY, DAILY]
done, _ = ask("hi", chat)
check("both used up: each asked once, no waiting", requests == ["primary", "backup"] and sleeps == [])
check("the user is told the daily limit is used up, and when it resets",
      done["reply"].startswith(core_module.QUOTA_REPLY_START) and "reset around" in done["reply"]
      and done["is_status"])
check("that message is never fed back to the model as her words",
      core_module.is_status_reply({"role": "assistant", "content": done["reply"]}) and saved(chat) == [])
reset()
rounds[:] = [DAILY, OVERLOADED]
done, _ = ask("hi", new_chat())
check("only one model out of quota: the usual failure message",
      done["reply"] == core_module.REQUEST_FAILED_REPLY)

# ---- slow answers ---------------------------------------------------------------
reset()
j.request_timeout = 0.3
chat = new_chat()
rounds[:] = [[Slow(1.0), text("too late")], [text("From the fallback.")]]
started = time.monotonic()
done, _ = ask("hi", chat)
took = time.monotonic() - started
check("no first piece in time: the next model answers (no retry on the slow one)",
      done["reply"] == "From the fallback." and requests == ["primary", "backup"] and sleeps == [])
check("the slow attempt was given up after the request limit", 0.25 < took < 0.9)
check("the abandoned stream is closed and its helper ends", settle() and "primary" in streams_closed)
check("and it never delivered its late text", "too late" not in done["reply"])

reset()
j.request_timeout = 0.3
chat = new_chat()
rounds[:] = [[text("Part one... "), Slow(1.0), text("part two")]]
done, events = ask("hi", chat)
check("a stall after the answer started is not retried (no different second answer)",
      requests == ["primary"] and done["reply"] == core_module.TIMEOUT_REPLY and done["is_status"])
check("the user saw the first part", [e["text"] for e in events if e["type"] == "text"] == ["Part one... "])
check("the stalled stream is closed", settle() and streams_closed == ["primary"])

reset()
j.request_timeout = 0.3
j.round_timeout = 0.5
rounds[:] = [[Slow(1.0)], [Slow(1.0)]]
started = time.monotonic()
done, _ = ask("hi", new_chat())
took = time.monotonic() - started
check("both models too slow: stops at the round limit with a clear message",
      done["reply"] == core_module.TIMEOUT_REPLY and took < 0.75 and requests == ["primary", "backup"])
check("both abandoned streams are released", settle())

# The round limit also stops waits between retries (fake clock).
reset()
now = [0.0]
j.clock = lambda: now[0]
core_module.time.sleep = lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s))
j.round_timeout = 2.5
rounds[:] = [OVERLOADED, OVERLOADED, OVERLOADED]
done, _ = ask("hi", new_chat())
check("no retry pause that would pass the round limit (1 s pause, not 2 s)",
      sleeps == [1] and requests == ["primary", "primary", "backup"])


def slow_failure(seconds):
    def fail(model, contents, config):
        requests.append(model)
        now[0] += seconds
        raise OVERLOADED
        yield  # a generator, like the real stream
    return fail


reset()
j.clock = lambda: now[0]
now[0] = 0.0
j.round_timeout = 10
j.client.models.generate_content_stream = slow_failure(11)
done, _ = ask("hi", new_chat())
check("no new attempt starts after the round limit", requests == ["primary"]
      and done["reply"] == core_module.TIMEOUT_REPLY)
j.client.models.generate_content_stream = fake_stream
core_module.time.sleep = lambda s: sleeps.append(s)

# Answers in one piece (background title/memory work) keep the same rules.
reset()
calls_made = []


def fake_generate(model, contents, config):
    calls_made.append(model)
    raise OVERLOADED


j.client.models.generate_content = fake_generate
try:
    j.generate_with_recovery("x", None, "test")
except errors.APIError:
    pass
check("one-piece answers: same attempts", calls_made == ["primary", "primary", "primary", "backup"])

# ---- the stream is released when the reader stops early -------------------------------
reset()
rounds[:] = [[text("one "), Slow(0.3), text("two "), text("three")]]
reader = j.respond_stream("hi", new_chat())
for event in reader:
    if event["type"] == "text":
        break
reader.close()  # e.g. the page went away
check("a reply nobody reads any more is stopped and its stream closed", settle() and streams_closed == ["primary"])

# ---- test tools -------------------------------------------------------------------
ran = {"refuses": 0, "breaks": 0, "breaks_read": 0, "counter": 0, "approved_breaks": 0}


def refuses(name=""):
    ran["refuses"] += 1
    raise ToolInputError("There is nothing called that, so nothing was done.")


def breaks(name=""):
    ran["breaks"] += 1
    raise RuntimeError("connection reset after sending")


def breaks_read(name=""):
    ran["breaks_read"] += 1
    raise RuntimeError("disk error")


def counter(name=""):
    ran["counter"] += 1
    return {"done": name}


def approved_breaks(name=""):
    ran["approved_breaks"] += 1
    raise OSError("the network went away")


for name, function, risk in [
    ("zz_refuses", refuses, "control"), ("zz_breaks", breaks, "control"),
    ("zz_breaks_read", breaks_read, "read"), ("zz_counter", counter, "personal"),
    ("zz_approved_breaks", approved_breaks, "write"),
]:
    j.registry.register(Tool(name=name, description="test", function=function, risk=risk,
                             params={"name": Param("string", "x", required=False)},
                             summarize=lambda args, n=name: f"{n} {args.get('name', '')}".strip()))


def statuses(events):
    return [e["action"]["status"] for e in events if e["type"] == "action"]


# ---- failed before it did anything vs. outcome unknown ---------------------------------
reset()
rounds[:] = [[call("zz_refuses", {"name": "a"})], [call("zz_breaks_read", {"name": "b"})], [text("ok")]]
done, events = ask("hi", new_chat())
check("a refusal from the tool's own checks is 'failed' (nothing happened)",
      statuses(events)[0] == "failed")
check("a read-only tool that breaks is 'failed' (nothing could have changed)",
      statuses(events)[1] == "failed")

reset()
chat = new_chat()
rounds[:] = [[call("zz_breaks", {"name": "lamp"})], [call("zz_breaks", {"name": "lamp"})],
             [call("zz_breaks", {"name": "fan"})], [text("I couldn't confirm it.")]]
done, events = ask("turn on the lamp", chat)
check("a tool that changes something and breaks off is 'unknown', not 'failed'",
      statuses(events)[0] == "unknown")
first = [e["action"] for e in events if e["type"] == "action"][0]
check("the model is told it may have happened and not to repeat it",
      first["result"]["outcome"] == "unknown" and "not known whether it happened" in first["result"]["error"])
check("the same call again in this reply is refused, not run",
      statuses(events)[1] == "invalid" and ran["breaks"] == 2
      and "Not repeated" in [e["action"] for e in events if e["type"] == "action"][1]["result"]["error"])
check("a different call still runs", statuses(events)[2] == "unknown")

# ---- an approved action that breaks off ------------------------------------------------
reset()
chat = new_chat()
rounds[:] = [[call("zz_approved_breaks", {"name": "notes.md"})], [text("Approve it below.")]]
done, events = ask("save it", chat)
action_id = done["actions"][0]["id"]
check("it still waits for approval (approval rules unchanged)",
      done["actions"][0]["status"] == "pending" and ran["approved_breaks"] == 0)
result = j.approve_action(action_id)
check("approved, then it broke off: 'unknown'", result["status"] == "unknown" and ran["approved_breaks"] == 1)
note = [m["content"] for m in saved(chat) if m["content"].startswith(f"[Action #{action_id}")][-1]
check("the chat note says it's not known whether it happened",
      "not known whether it happened" in note)
try:
    j.approve_action(action_id)
    again = False
except ValueError:
    again = True
check("it can't be approved (run) a second time", again and ran["approved_breaks"] == 1)

# ---- still running: never started twice --------------------------------------------------
reset()
chat = new_chat()
rounds[:] = [[call("zz_approved_breaks", {"name": "big.md"})], [text("Approve it.")]]
done, _ = ask("save big", chat)
running_id = done["actions"][0]["id"]
j.actions.claim_for_approval(running_id)  # approved, now "running"
rounds[:] = [[call("zz_approved_breaks", {"name": "big.md"})], [text("It's already running.")]]
done, events = ask("save big again", chat)
check("the same action while it is still running is refused",
      statuses(events) == ["invalid"] and "still running" in done["actions"][0]["result"]["error"])

# Cut off while running (Cortana closed): after 10 minutes it is "unknown".
with j.actions.connect() as db:
    db.execute("UPDATE tool_actions SET started_at = ? WHERE id = ?",
               ((actions_module._now() - timedelta(minutes=11)).isoformat(), running_id))
j.actions.expire_old()
stale = j.actions.get(running_id)
check("an action cut off while running becomes 'unknown', never re-run",
      stale["status"] == "unknown" and stale["result"]["outcome"] == "unknown")
check("and can't be approved again", j.actions.claim_for_approval(running_id)[0] is None)
fresh_id = j.actions.log("zz_counter", "personal", {"name": "x"}, "fresh", "pending", conversation_id=chat)
j.actions.claim_for_approval(fresh_id)
j.actions.expire_old()
check("one that only just started is left running", j.actions.get(fresh_id)["status"] == "running")

# ---- progress is kept when the reply breaks off ----------------------------------------------
reset()
chat = new_chat()
rounds[:] = [[call("zz_counter", {"name": "reminder"})], [call("zz_approved_breaks", {"name": "list.md"})],
             OVERLOADED, OVERLOADED, OVERLOADED, OVERLOADED]
done, events = ask("set it up", chat)
check("tools ran, then Gemini failed: the user is told what already happened",
      done["is_status"] and done["reply"].startswith("I was interrupted because of an error")
      and "Already done: zz_counter reminder." in done["reply"]
      and "Still waiting for your approval: zz_approved_breaks list.md (#" in done["reply"]
      and "continue" in done["reply"])
history = saved(chat)
check("and it is saved, with the tool results, for the next message",
      [m["role"] for m in history] == ["user", "assistant"] and history[-1]["content"] == done["reply"]
      and "zz_counter" in (history[-1].get("tool_notes") or ""))
check("it isn't filtered out as a status message", not core_module.is_status_reply(history[-1]))
check("the tool wasn't run again", ran["counter"] == 1)

reset()
j.request_timeout = 0.3
chat = new_chat()
rounds[:] = [[call("zz_breaks", {"name": "heater"})], [Slow(1.0)], [Slow(1.0)]]
done, _ = ask("heater on", chat)
check("a timeout after an unknown outcome says so",
      done["reply"].startswith("I was interrupted because Gemini didn't answer in time")
      and "Not sure whether this happened" in done["reply"] and "zz_breaks heater (#" in done["reply"])
settle()

reset()
chat = new_chat()
rounds[:] = [[call("zz_counter", {"name": "y"})], DAILY, DAILY]
done, _ = ask("do it", chat)
check("a quota stop after tools ran names the reset time",
      "daily limit is used up until about" in done["reply"] and "Already done" in done["reply"])

reset()
chat = new_chat()
rounds[:] = [[call("zz_refuses", {"name": "z"})], OVERLOADED, OVERLOADED, OVERLOADED, OVERLOADED]
done, _ = ask("try", chat)
check("if nothing happened yet, nothing extra is saved",
      done["reply"] == core_module.REQUEST_FAILED_REPLY and saved(chat) == [])

# ---- the page shows the new outcome -------------------------------------------------------
html = app_module.app.test_client().get("/", base_url="http://127.0.0.1:5000").get_data(as_text=True)
check("the page labels unknown outcomes", "unknown: \"? Unknown" in html and ".status-tag.unknown" in html)

check("no stream helper is left running", settle())
core_module.time.sleep = real_sleep
finish()
