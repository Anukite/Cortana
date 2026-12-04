"""Streaming replies: event order, tool status lines, retries, and the NDJSON endpoint."""

from helpers import check, finish  # must be the first import

import json
import types as pytypes

from google.genai import errors, types

import assistant.core as core_module

core_module.time.sleep = lambda s: None
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

j = app_module.core


def api_err(code):
    return errors.APIError(code, {"error": {"code": code, "message": "m", "status": "S"}})


def text(t):
    return pytypes.SimpleNamespace(function_calls=None, text=t)


def call(name, args):
    return pytypes.SimpleNamespace(
        function_calls=[pytypes.SimpleNamespace(name=name, args=args)], text=None
    )


# Each entry in `rounds` is one model request: a list of chunks to stream,
# or an exception. An exception INSIDE a list is raised mid-stream.
rounds = []
requests = []


def fake_stream(model, contents, config):
    requests.append(model)
    step = rounds.pop(0)
    if isinstance(step, Exception):
        raise step
    for chunk in step:
        if isinstance(chunk, Exception):
            raise chunk
        yield chunk


j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content_stream=fake_stream))
j.model, j.fallback_model = "primary", "backup"

history = lambda: len(j.memory.history(limit=1000))

# --- plain reply arrives in pieces
rounds[:] = [[text("Hello "), text("there, "), text("Chief.")]]
events = list(j.respond_stream("hi"))
kinds = [e["type"] for e in events]
check("text pieces arrive in order, done is last",
      kinds == ["text", "text", "text", "done"]
      and "".join(e["text"] for e in events[:3]) == "Hello there, Chief.")
check("done carries the full reply", events[-1]["reply"] == "Hello there, Chief." and events[-1]["is_status"] is False)
check("successful reply saved to history", history() == 2)

# --- a tool call shows a status line before the answer
rounds[:] = [[call("get_current_time", {})], [text("It's late.")]]
events = list(j.respond_stream("what time is it"))
kinds = [e["type"] for e in events]
check("tool round: status, action, then text, then done",
      kinds == ["status", "action", "text", "done"])
check("status line describes the tool", bool(events[0]["text"]))
check("done lists the tool action", len(events[-1]["actions"]) == 1
      and events[-1]["actions"][0]["tool"] == "get_current_time")

# --- retry before anything was shown
requests.clear()
rounds[:] = [api_err(503), [text("Recovered.")]]
events = list(j.respond_stream("hello again"))
check("retries an error before the first chunk", events[-1]["reply"] == "Recovered."
      and requests == ["primary", "primary"])

# --- no retry once text has started (it would repeat words)
requests.clear()
before = history()
rounds[:] = [[text("Half a sen"), api_err(503)], [text("SHOULD NOT BE USED")]]
events = list(j.respond_stream("break mid-way"))
check("error mid-stream is not retried", requests == ["primary"])
check("error mid-stream ends with a status reply",
      events[-1]["is_status"] is True and events[-1]["reply"] == core_module.REQUEST_FAILED_REPLY)
check("failed stream saves nothing", history() == before)
rounds.clear()

# --- respond() still returns the whole reply (used by /api/chat)
rounds[:] = [[text("One "), text("piece.")]]
result = j.respond("together")
check("respond() joins the stream", result["reply"] == "One piece." and "type" not in result)

# --- the NDJSON endpoint
client = app_module.app.test_client()
headers = {"X-Assistant-Request": "1"}
base = "http://127.0.0.1:5000"

rounds[:] = [[call("get_current_time", {})], [text("Streaming "), text("works.")]]
response = client.post("/api/chat/stream", json={"message": "hi"}, headers=headers, base_url=base)
lines = [json.loads(line) for line in response.get_data(as_text=True).splitlines() if line.strip()]
check("endpoint streams NDJSON", response.status_code == 200
      and response.mimetype == "application/x-ndjson")
check("endpoint events end with done + activity",
      [e["type"] for e in lines] == ["status", "action", "text", "text", "done"]
      and "activity" in lines[-1] and lines[-1]["reply"] == "Streaming works.")

response = client.post("/api/chat/stream", json={"message": "  "}, headers=headers, base_url=base)
check("empty message rejected", response.status_code == 400)

response = client.post("/api/chat/stream", json={"message": "hi"}, base_url=base)
check("request without the app header is blocked", response.status_code == 403)

finish()
