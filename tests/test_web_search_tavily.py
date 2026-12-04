"""Web search through Tavily."""

from helpers import check, finish  # must be the first import

import io, json, os, sys, tempfile, urllib.error
from pathlib import Path
os.environ["TAVILY_API_KEY"] = "tvly-test-key"
import assistant.web_search as ws
from assistant.core import AssistantCore


sent = []
reply = {}
class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): pass
def fake_urlopen(req, timeout=None):
    sent.append(req)
    if "error" in reply: raise reply["error"]
    return Resp(json.dumps(reply["data"]).encode())
ws.urllib.request.urlopen = fake_urlopen

j = AssistantCore()
reply["data"] = {"answer": "Python 3.15 is the latest.", "results": [
    {"title": "Downloads", "url": "https://www.python.org/downloads/", "content": "x" * 900},
    {"title": "", "url": "https://docs.python.org/3/", "content": "docs"},
    {"title": "bad", "url": "javascript:alert(1)", "content": "evil"}]}
r, a = j.run_tool_call("web_search", {"query": "latest python"})
req = sent[-1]; body = json.loads(req.data)
check("Tavily used when key set", r["provider"] == "tavily" and req.full_url == "https://api.tavily.com/search")
check("key sent as Bearer header, not in body", req.get_header("Authorization") == "Bearer tvly-test-key" and "api_key" not in body)
check("basic depth (1 credit), answer requested", body["search_depth"] == "basic" and body["include_answer"] == "basic")
check("answer + results returned", r["answer"].startswith("Python 3.15") and len(r["results"]) == 2)
check("snippets trimmed, empty title -> domain, js link dropped",
      len(r["results"][0]["snippet"]) == 500 and r["sources"][1]["title"] == "docs.python.org" and len(r["sources"]) == 2)
check("logged with sources for UI", a["status"] == "completed" and a["result"]["sources"] == r["sources"])

def http_err(code): return urllib.error.HTTPError("u", code, "m", {}, io.BytesIO(b"{}"))
reply["error"] = http_err(401); r, _ = j.run_tool_call("web_search", {"query": "q"})
check("401 -> key rejected message", "rejected" in r["error"])
reply["error"] = http_err(432); r, _ = j.run_tool_call("web_search", {"query": "q"})
check("432 -> limit reached message", "limit" in r["error"])
reply["error"] = urllib.error.URLError("no network"); r, _ = j.run_tool_call("web_search", {"query": "q"})
check("offline -> connection message", "could not reach Tavily" in r["error"])
reply.pop("error"); reply["data"] = {"answer": None, "results": []}
r, _ = j.run_tool_call("web_search", {"query": "zzqq"})
check("no results -> clear message", "found nothing" in r["error"])

os.environ["TAVILY_API_KEY"] = ""
r, _ = j.run_tool_call("web_search", {"query": "q"})
check("no key -> falls back to Gemini path", "Gemini" in r["error"])

finish()
