"""Web search through Gemini's Google Search (used when no Tavily key is set)."""

from helpers import check, finish  # must be the first import

import os, sys, tempfile, types as pytypes
from pathlib import Path
import assistant.core as core
from assistant.core import AssistantCore
from google.genai import types, errors
core.memory_executor.submit = lambda *a, **k: None
core.time.sleep = lambda s: None


def grounded(text, urls):
    chunks = [types.GroundingChunk(web=types.GroundingChunkWeb(uri=u, title=t, domain=t)) for t, u in urls]
    cand = types.Candidate(content=types.Content(role="model", parts=[types.Part.from_text(text=text)]),
                           grounding_metadata=types.GroundingMetadata(grounding_chunks=chunks))
    return types.GenerateContentResponse(candidates=[cand])

j = AssistantCore()
ws = j.registry.get("web_search")
check("web_search registered as read (no approval)", ws and not ws.needs_approval)
r, a = j.run_tool_call("web_search", {"query": "latest python"})
check("not configured -> clear error", "configured" in r["error"] and a["status"] == "completed")

calls = []
script = []
def gen(model, contents, config):
    calls.append((contents, config)); s = script.pop(0)
    if isinstance(s, Exception): raise s
    return s
j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content=gen, generate_content_stream=lambda **kw: iter([gen(**kw)])))
j.model = "m"; j.fallback_model = ""

urls = [("python.org", "https://python.org/a"), ("python.org", "https://python.org/a"),
        ("evil", "javascript:alert(1)")] + [(f"s{i}.com", f"https://s{i}.com") for i in range(8)]
script[:] = [grounded("Python 3.15 is the latest release.", urls)]
r, a = j.run_tool_call("web_search", {"query": "latest python release"})
cfg = calls[-1][1]
check("search call uses only Google Search tool", len(cfg.tools) == 1 and cfg.tools[0].google_search is not None and not cfg.tools[0].function_declarations)
check("answer returned", r["answer"].startswith("Python 3.15"))
src = [s["url"] for s in r["sources"]]
check("sources deduped, non-http dropped, max 6", src[0] == "https://python.org/a" and src.count("https://python.org/a") == 1 and not any("javascript" in u for u in src) and len(src) == 6)
check("sources stored in action log intact", a["result"]["sources"] == r["sources"])

script[:] = [errors.APIError(400, {"error": {"code": 400, "message": "Search grounding not supported", "status": "INVALID_ARGUMENT"}})]
r, a = j.run_tool_call("web_search", {"query": "x"})
check("unsupported model -> helpful error, no crash", "may not support Google Search" in r["error"])

# Full chat turn: model -> web_search -> final answer
call = pytypes.SimpleNamespace(name="web_search", args={"query": "python latest version"})
fc = pytypes.SimpleNamespace(function_calls=[call], text=None,
    candidates=[pytypes.SimpleNamespace(content=types.Content(role="model", parts=[types.Part.from_function_call(name="web_search", args={"query": "python latest version"})]))])
final = pytypes.SimpleNamespace(function_calls=None, text="The latest Python is 3.15.")
script[:] = [fc, grounded("Python 3.15 is latest.", [("python.org", "https://python.org")]), final]
calls.clear()
res = j.respond("what's the newest python?")
check("chat turn: answer + completed web_search action with sources",
      res["reply"] == "The latest Python is 3.15." and res["actions"][0]["tool"] == "web_search"
      and res["actions"][0]["result"]["sources"][0]["url"] == "https://python.org")
fr = calls[2][0][-1].parts[0].function_response.response["result"]
check("model received the search answer", fr["answer"] == "Python 3.15 is latest.")
check("main chat request still has function tools (incl. web_search)",
      any(d.name == "web_search" for d in calls[0][1].tools[0].function_declarations))
script[:] = [errors.APIError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}})] * 3
r, a = j.run_tool_call("web_search", {"query": "x"})
check("429 -> quota message (not 'unsupported')", "quota" in r["error"] and "may not support" not in r["error"])

finish()
