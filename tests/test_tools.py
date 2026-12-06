"""Tool registry, approval flow, action log, HTTP endpoints and request protection."""

from helpers import check, finish  # must be the first import

import os, sys, tempfile, types as pytypes
from datetime import timedelta
from pathlib import Path
import assistant.core as core
import assistant.builtin_tools as bt
import assistant.actions as actions_mod
from google.genai import types
core.memory_executor.submit = lambda *a, **k: None
opened = []
bt.webbrowser.open = lambda url, new=0: opened.append(url) or True


import app as appmod
j = appmod.core

# ---------- registry / validation
reg = j.registry
expected = {"get_system_stats", "get_current_time", "search_memories", "web_search", "open_url",
            "list_files", "read_file", "search_files", "write_file",
            "set_reminder", "list_reminders", "cancel_reminder", "search_media", "download_media",
            "open_app", "list_apps", "open_folder", "media_control", "set_volume",
            "set_wallpaper", "restore_wallpaper", "lock_computer", "power", "cancel_shutdown"}
check("all tools registered, open_url needs approval",
      {t.name for t in reg.all()} == expected and reg.get("open_url").needs_approval and not reg.get("search_memories").needs_approval)
decl = {d.name: d for d in reg.gemini_tools()[0].function_declarations}
check("declarations built from params", decl["open_url"].parameters.required == ["url"])
r, a = j.run_tool_call("search_memories", {})
check("missing arg -> clear error, logged invalid", "Missing required argument: query" in r["error"] and a["status"] == "invalid")
r, a = j.run_tool_call("get_current_time", {"zone": "x"})
check("unknown arg -> error lists allowed", "Unknown argument" in r["error"] and a["status"] == "invalid")
r, a = j.run_tool_call("delete_everything", {})
check("unknown tool refused + logged", "No tool named" in r["error"] and a["status"] == "invalid")
r, a = j.run_tool_call("get_current_time", {})
check("read tool runs immediately", "time" in r and a["status"] == "completed")

# ---------- approval flow
_chat = j.memory.create_conversation()
CHAT = _chat["id"] if isinstance(_chat, dict) else _chat  # actions always belong to a chat
r, a = j.run_tool_call("open_url", {"url": "https://example.com"}, CHAT)
check("write tool NOT run, pending created", r["status"] == "awaiting_approval" and a["status"] == "pending" and not opened)
done = j.approve_action(a["id"])
check("approve runs it once", done["status"] == "completed" and opened == ["https://example.com"])
try: j.approve_action(a["id"]); check("double approve blocked", False)
except ValueError as e: check("double approve blocked", "already completed" in str(e) and len(opened) == 1)
check("approval note added to history", j.memory.recent(1, conversation_id=CHAT)[0]["content"].startswith(f"[Action #{a['id']} was approved"))

r, a = j.run_tool_call("open_url", {"url": "https://example.org"}, CHAT)
j.reject_action(a["id"])
check("reject: not run, note added", len(opened) == 1 and "rejected by the user" in j.memory.recent(1, conversation_id=CHAT)[0]["content"])
try: j.approve_action(a["id"]); check("approve after reject blocked", False)
except ValueError: check("approve after reject blocked", len(opened) == 1)

r, a = j.run_tool_call("open_url", {"url": "file:///C:/Windows/system32"})
done = j.approve_action(a["id"])
check("file:// URL refused even when approved", done["status"] == "failed" and len(opened) == 1 and "http" in done["result"]["error"])

r, a = j.run_tool_call("open_url", {"url": "https://late.example"})
orig = actions_mod.APPROVAL_WINDOW; actions_mod.APPROVAL_WINDOW = timedelta(seconds=-1)
try: j.approve_action(a["id"]); check("expired approval blocked", False)
except ValueError as e: check("expired approval blocked", "expired" in str(e) and len(opened) == 1)
actions_mod.APPROVAL_WINDOW = orig

# ---------- chat loop with fake model calling open_url
def fc_response(name, args):
    call = pytypes.SimpleNamespace(name=name, args=args)
    content = types.Content(role="model", parts=[types.Part.from_function_call(name=name, args=args)])
    return pytypes.SimpleNamespace(function_calls=[call], candidates=[pytypes.SimpleNamespace(content=content)], text=None)
def text_response(t): return pytypes.SimpleNamespace(function_calls=None, text=t)
script = []; seen = []
def fake_generate(model, contents, config):
    seen.append(contents); return script.pop(0)
j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content=fake_generate, generate_content_stream=lambda **kw: iter([fake_generate(**kw)])))
j.model = "m"
script[:] = [fc_response("open_url", {"url": "https://wikipedia.org"}), text_response("I've asked to open Wikipedia; approve the card below.")]
res = j.respond("open wikipedia")
check("chat: pending action returned to UI, nothing opened",
      len(res["actions"]) == 1 and res["actions"][0]["status"] == "pending" and len(opened) == 1)
fr = seen[1][-1].parts[0].function_response.response["result"]
check("model told it's awaiting approval (not done)", fr["status"] == "awaiting_approval")
roles = [c.role for c in seen[1]]
check("history roles alternate (notes merged)", all(roles[i] != roles[i+1] for i in range(len(roles)-2)))

# ---------- HTTP endpoints + protection
c = appmod.app.test_client()
B = "http://127.0.0.1:5000"
H = {"X-Assistant-Request": "1"}
pid = res["actions"][0]["id"]
rv = c.post(f"/api/actions/{pid}/approve", base_url=B)
check("POST without header blocked (CSRF)", rv.status_code == 403 and len(opened) == 1)
rv = c.post(f"/api/actions/{pid}/approve", base_url="http://evil.example:5000", headers=H)
check("wrong Host blocked (DNS rebinding)", rv.status_code == 403 and len(opened) == 1)
rv = c.get("/api/actions", base_url=B)
check("GET /api/actions lists pending", rv.status_code == 200 and [p["id"] for p in rv.json["pending"]] == [pid])
tools_json = c.get("/api/tools", base_url=B).json
check("GET /api/tools lists tools and the files folder",
      "open_url" in [t["name"] for t in tools_json["tools"]] and tools_json["files_dir"])
rv = c.post(f"/api/actions/{pid}/approve", base_url=B, headers=H)
check("approve via API runs it", rv.status_code == 200 and rv.json["action"]["status"] == "completed" and opened[-1] == "https://wikipedia.org")
rv = c.post(f"/api/actions/{pid}/approve", base_url=B, headers=H)
check("second approve via API -> 409", rv.status_code == 409 and len(opened) == 2)
check("localhost host allowed", c.get("/api/tools", base_url="http://localhost:5000").status_code == 200)
check("memory delete without header blocked", c.delete("/api/memories/1", base_url=B).status_code == 403)

finish()
