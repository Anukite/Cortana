"""Separate chats: upgrading old history, context per chat, titles, the chat endpoints."""

from helpers import check, finish, TEMP_DIR  # must be the first import

import sqlite3
import types as pytypes

import assistant.memory as memory_module
import assistant.core as core_module
from assistant.memory import MemoryStore, clean_title

core_module.time.sleep = lambda s: None

# --- an old database (from before chats existed) is upgraded safely
old_db = TEMP_DIR / "old.db"
with sqlite3.connect(old_db) as db:
    db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL)")
    db.executemany("INSERT INTO messages (role, content, created_at) VALUES (?, ?, ?)", [
        ("user", "old question", "2026-01-01T10:00:00+00:00"),
        ("assistant", "old answer", "2026-01-01T10:00:05+00:00"),
    ])

real_db = memory_module.DB_PATH
memory_module.DB_PATH = old_db
store = MemoryStore()
chats = store.list_conversations()
check("old messages kept in one 'Earlier chats' chat",
      len(chats) == 1 and chats[0]["title"] == "Earlier chats" and chats[0]["message_count"] == 2)
check("old messages readable in that chat",
      [m["content"] for m in store.recent(conversation_id=chats[0]["id"])] == ["old question", "old answer"])
MemoryStore()  # opening the database again changes nothing
check("upgrade runs only once", len(store.list_conversations()) == 1)
memory_module.DB_PATH = real_db

# --- titles
check("titles are cleaned", clean_title('  "Trip   to\nRome"  ') == "Trip to Rome")
check("long titles are shortened", len(clean_title("x" * 200)) == 60)
check("empty title falls back", clean_title("  ") == "New chat")

# --- context comes only from the open chat
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

j = app_module.core
seen = []


def fake_stream(model, contents, config):
    seen.append([p.text for c in contents for p in c.parts if p.text])
    yield pytypes.SimpleNamespace(function_calls=None, text=f"reply {len(seen)}")


def fake_generate(model, contents, config):
    return pytypes.SimpleNamespace(text='"Planning a Rome trip"\nextra line')


j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(
    generate_content=fake_generate, generate_content_stream=fake_stream))
j.model, j.fallback_model = "m", ""

a = j.memory.create_conversation()
b = j.memory.create_conversation()
j.respond("about rome", a)
j.respond("about python", b)
j.respond("more rome", a)
check("a chat only sees its own messages",
      seen[-1] == ["about rome", "reply 1", "more rome"])
check("messages are stored in the right chat",
      [m["content"] for m in j.memory.history(conversation_id=b)] == ["about python", "reply 2"])
check("first message gives a quick title", j.memory.get_conversation(b)["title"] == "about python")

# The background title job, run directly.
j.name_conversation_in_background(a, "about rome", "reply 1")
check("background title replaces the quick one", j.memory.get_conversation(a)["title"] == "Planning a Rome trip")

j.memory.rename_conversation(b, "My name", auto=False)
j.name_conversation_in_background(b, "about python", "reply 2")
check("automatic title never replaces the user's name", j.memory.get_conversation(b)["title"] == "My name")

# --- approval notes go back to the chat that asked
opened = []
import assistant.builtin_tools as builtin_tools  # noqa: E402
builtin_tools.webbrowser.open = lambda url, new=0: opened.append(url) or True
result, action = j.run_tool_call("open_url", {"url": "https://example.com"}, a)
j.memory.add("user", "something else", b)  # b is now the most recent chat
j.approve_action(action["id"])
check("approval note lands in the chat that asked",
      j.memory.recent(1, conversation_id=a)[0]["content"].startswith(f"[Action #{action['id']}"))

# --- endpoints
client = app_module.app.test_client()
H = {"X-Assistant-Request": "1"}
base = "http://127.0.0.1:5000"

r = client.get("/api/conversations", base_url=base)
ids = [c["id"] for c in r.get_json()["conversations"]]
# The approval note was the last message, and it went to chat a.
check("list: most recently used first", ids[:2] == [a, b])

r = client.get(f"/api/conversations/{a}", base_url=base)
d = r.get_json()
check("open chat returns its messages", r.status_code == 200 and d["messages"][0]["content"] == "about rome")

_, pending = j.run_tool_call("open_url", {"url": "https://example.org"}, a)
d = client.get(f"/api/conversations/{a}", base_url=base).get_json()
d_b = client.get(f"/api/conversations/{b}", base_url=base).get_json()
check("pending approvals shown in their own chat only",
      [p["id"] for p in d["pending"]] == [pending["id"]] and d_b["pending"] == [])

r = client.post("/api/chat", json={"message": "hi"}, headers=H, base_url=base)
new_id = r.get_json()["conversation_id"]
check("message without a chat starts a new chat", new_id not in (a, b) and j.memory.get_conversation(new_id))

r = client.post("/api/chat", json={"message": "hi", "conversation_id": a}, headers=H, base_url=base)
check("message with a chat id stays in that chat", r.get_json()["conversation_id"] == a)

r = client.post("/api/chat/stream", json={"message": "hi", "conversation_id": 99999}, headers=H, base_url=base)
check("unknown chat id rejected", r.status_code == 404)

r = client.post("/api/chat", json={"message": "hi", "conversation_id": "1"}, headers=H, base_url=base)
check("chat id must be a number", r.status_code == 404)

r = client.post("/api/chat", json={"message": "x" * 9000}, headers=H, base_url=base)
check("very long message rejected", r.status_code == 400)

r = client.put(f"/api/conversations/{a}", json={"title": "Rome"}, headers=H, base_url=base)
check("rename works", r.status_code == 200 and j.memory.get_conversation(a)["title"] == "Rome")

r = client.put(f"/api/conversations/{a}", json={"title": ""}, headers=H, base_url=base)
check("empty name rejected", r.status_code == 400)

r = client.delete(f"/api/conversations/{b}", base_url=base)
check("delete without the app header is blocked", r.status_code == 403)

r = client.delete(f"/api/conversations/{b}", headers=H, base_url=base)
check("delete removes the chat and its messages",
      r.status_code == 200 and j.memory.get_conversation(b) is None
      and j.memory.history(conversation_id=b) == [])

r = client.delete(f"/api/conversations/{b}", headers=H, base_url=base)
check("deleting twice -> not found", r.status_code == 404)

finish()
