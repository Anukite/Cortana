"""Retry logic, chat history handling, memory context and background memory."""

from helpers import check, finish  # must be the first import

import json, os, sys, tempfile, types as pytypes
from pathlib import Path
import assistant.core as core
from assistant.core import AssistantCore
from google.genai import errors
import httpx2
core.time.sleep = lambda s: None


def api_err(code):
    return errors.APIError(code, {"error": {"code": code, "message": "m", "status": "S"}})

j = AssistantCore()
# --- 3. retry classification
c = j.classify_api_error
check("429/503 -> retry", c(api_err(429)) == "retry" and c(api_err(503)) == "retry")
check("401/403 -> auth", c(api_err(401)) == "auth" and c(api_err(403)) == "auth")
check("404/400 -> fatal", c(api_err(404)) == "fatal" and c(api_err(400)) == "fatal")
check("network errors -> retry", c(ConnectionError()) == "retry" and c(httpx2.ConnectTimeout("t")) == "retry")
check("'500' in unrelated error text -> fatal (old bug)", c(ValueError("bad value at line 500")) == "fatal")

# fake client
class FakeModels:
    def __init__(s): s.script = []; s.calls = []
    def generate_content(s, model, contents, config):
        s.calls.append((model, contents)); step = s.script.pop(0)
        if isinstance(step, Exception): raise step
        return step
    def generate_content_stream(s, model, contents, config):
        yield s.generate_content(model, contents, config)
fm = FakeModels()
j.client = pytypes.SimpleNamespace(models=fm)
j.model, j.fallback_model = "primary", "backup"
def resp(text): return pytypes.SimpleNamespace(text=text, function_calls=None)

fm.script = [api_err(503), api_err(503), resp("ok")]
r = j.generate_with_recovery(contents=[], config=None, task_name="t")
check("retries 503 then succeeds on same model", r.text == "ok" and [m for m,_ in fm.calls] == ["primary"]*3)
fm.calls.clear(); fm.script = [api_err(404), resp("fb")]
r = j.generate_with_recovery(contents=[], config=None, task_name="t")
check("404 skips straight to fallback model", r.text == "fb" and [m for m,_ in fm.calls] == ["primary", "backup"])
fm.calls.clear(); fm.script = [api_err(401)]
try: j.generate_with_recovery(contents=[], config=None, task_name="t"); check("401 raises", False)
except errors.APIError: check("401 raises immediately, no fallback", len(fm.calls) == 1)

# --- 1. error replies not stored
core.memory_executor.submit = lambda *a, **k: None
count = lambda: len(j.memory.history(limit=1000))
fm.script = [api_err(400), api_err(400)]
r = j.respond("hello?")
check("failed request: error shown, nothing saved", r["reply"] == core.REQUEST_FAILED_REPLY and count() == 0)
fm.script = [resp("")]
r = j.respond("hello?")
check("empty model reply: nothing saved", r["reply"] == core.EMPTY_REPLY and count() == 0)
j.memory.add("user", "old q"); j.memory.add("assistant", "I encountered a problem connecting to Gemini. 404")
fm.calls.clear(); fm.script = [resp("Hi there")]
r = j.respond("hello!")
sent = [p.text for c_ in fm.calls[0][1] for p in c_.parts]
check("success: user+reply saved as a pair", r["reply"] == "Hi there" and j.memory.recent(2) == [{"role":"user","content":"hello!"},{"role":"assistant","content":"Hi there"}])
check("current message is last in context", sent[-1] == "hello!")
check("old legacy error reply filtered from context", not any(s.startswith("I encountered") for s in sent) and "old q" in sent)
j.client = None
r = j.respond("x"); check("not configured: nothing saved", r["configured"] is False and not any(m["content"] == "x" for m in j.memory.history(1000)))

# --- 4. memory context
j.memory.save_memory("preference", "The user prefers dark mode everywhere.", importance=5)
j.memory.save_memory("learning", "The user is studying linear algebra.", importance=2)
ctx = j.get_memory_context()
check("prompt gets only important memories", "dark mode" in ctx and "linear algebra" not in ctx)
check("unimportant memory still reachable via search tool",
      any("linear algebra" in m["content"] for m in j.run_tool_call("search_memories", {"query": "linear algebra"})[0]["matches"]))

# --- 2. background reuses instance
created = []
orig = AssistantCore.__init__
AssistantCore.__init__ = lambda self: created.append(1) or orig(self)
seen = []
j.form_memories = lambda msg: seen.append(msg) or {"saved": 0, "update_suggestions": []}
j.process_memories_in_background("remember this")
AssistantCore.__init__ = orig
check("background memory reuses instance (no new AssistantCore)", seen == ["remember this"] and not created)

finish()
