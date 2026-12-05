"""The repeat check: a tool that changes something is not run twice for
the same request. Compared by recorded target (resolved app, resolved
file, conservatively normalised URL, else the exact checked arguments),
tool, task and status; never by the model's wording. "Read" tools are
never checked. Asking again in a new message is a new, deliberate action
under the usual approval rules. Fake model; temporary database; computer
control is a dry run."""

from helpers import FILES_DIR, TEMP_DIR, check, finish  # must be the first import

import sqlite3
import types as pytypes
from pathlib import Path

import assistant.core as core_module
from assistant import memory as memory_module
from assistant.actions import ActionStore
from assistant.computer import DrySystem
from assistant.toolkit import MAX_TARGET_CHARS, Param, Tool

core_module.time.sleep = lambda s: None
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

j = app_module.core
system = DrySystem([("Spotify", "SpotifyAB.Spotify"), ("Calculator", "Microsoft.WindowsCalculator"),
                    ("Visual Studio Code", "Microsoft.VSCode")])
j.computer.system = system
j.computer._apps = None

(FILES_DIR / "notes").mkdir(parents=True, exist_ok=True)
(FILES_DIR / "notes" / "list.md").write_text("- bread\n", encoding="utf-8")


def text(t):
    return pytypes.SimpleNamespace(function_calls=None, text=t)


def call(name, args=None):
    return pytypes.SimpleNamespace(function_calls=[pytypes.SimpleNamespace(name=name, args=args or {})], text=None)


rounds = []


def fake_stream(model, contents, config):
    step = rounds.pop(0)
    if isinstance(step, Exception):
        raise step
    for chunk in step:
        yield chunk


j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content_stream=fake_stream))
j.model, j.fallback_model = "primary", "backup"

broken_runs = []


def breaks(name=""):
    broken_runs.append(name)
    raise RuntimeError("connection reset after sending")


j.registry.register(Tool(name="zz_breaks", description="t", function=breaks, risk="control",
                         params={"name": Param("string", "x", required=False)},
                         summarize=lambda a: f"Switch on {a.get('name', '')}"))


def new_chat():
    chat = j.memory.create_conversation()
    return chat["id"] if isinstance(chat, dict) else chat


def ask(message, chat, steps):
    rounds[:] = steps
    j.model_resting_until.clear()
    return list(j.respond_stream(message, chat))[-1]


def actions(done):
    return [a for a in done["actions"] if a]


def launches():
    return [c for c in system.calls if c[0] == "launch"]


def run(name, args, chat, task):
    return j.run_tool_call(name, args, chat, task_id=task)


# ---- the same completed action in one request ------------------------------------------
chat = new_chat()
before = len(launches())
done = ask("Open Spotify.", chat, [
    [call("open_app", {"name": "Spotify"})],
    [call("open_app", {"name": "Spotify"})],
    [text("Spotify is open.")],
])
first, second = actions(done)
check("the first open runs", first["status"] == "completed" and len(launches()) == before + 1)
check("the same call again in the same request is refused, not run",
      second["status"] == "invalid" and second["result"]["outcome"] == "not_repeated"
      and len(launches()) == before + 1)
check("the refusal names the earlier action and its outcome",
      second["result"]["earlier_action"]["action_id"] == first["id"]
      and second["result"]["earlier_action"]["status"] == "completed"
      and "Spotify" in second["result"]["earlier_action"]["result"])
check("the resolved app is recorded with the action", first["target"] == 'open_app:{"app": "SpotifyAB.Spotify"}')

# ---- app names: case, spacing and the resolved Start menu entry --------------------------------
chat = new_chat()
task = j.tasks.create(chat, "Open spotify")
_, a = run("open_app", {"name": "Spotify"}, chat, task)
_, b = run("open_app", {"name": "  SPOTIFY "}, chat, task)
_, c = run("open_app", {"name": "spot"}, chat, task)
check("a case difference is the same app", b["status"] == "invalid" and b["result"]["outcome"] == "not_repeated")
check("a name that opens the same Start menu entry is the same app",
      c["status"] == "invalid" and c["target"] == a["target"])
_, d = run("open_app", {"name": "Calculator"}, chat, task)
check("a different app is not a repeat", d["status"] == "completed")
_, e = run("open_app", {"name": "Notepad"}, chat, task)
_, f = run("open_app", {"name": "notepad"}, chat, task)
check("an app that doesn't resolve fails, and a failed action doesn't block",
      e["status"] == "failed" and f["status"] == "failed")

# ---- file paths ------------------------------------------------------------------------------------
chat = new_chat()
task = j.tasks.create(chat, "Write a note")
_, w1 = run("write_file", {"path": "notes/new.md", "content": "hello"}, chat, task)
_, w2 = run("write_file", {"path": "NOTES\\./new", "content": "hello"}, chat, task)
check("writes still need approval", w1["status"] == "pending")
check("the same file by another spelling (case, \\, ./, missing .md) is the same write",
      w2["status"] == "invalid" and "waiting for the user's approval" in w2["result"]["error"]
      and w2["target"] == w1["target"])
_, w3 = run("write_file", {"path": "notes/new.md", "content": "hello!"}, chat, task)
_, w4 = run("write_file", {"path": "notes/new.md", "content": "hello", "mode": "overwrite"}, chat, task)
_, w5 = run("write_file", {"path": "notes/new two.md", "content": "hello"}, chat, task)
check("different text, mode or file are different writes",
      [w["status"] for w in (w3, w4, w5)] == ["pending", "pending", "pending"])
j.approve_action(w1["id"])
check("approved and completed", j.actions.get(w1["id"])["status"] == "completed")
_, w6 = run("write_file", {"path": "notes/New.md", "content": "hello"}, chat, task)
check("after it completed, the same write in the same task is refused",
      w6["status"] == "invalid" and "already did this as action" in w6["result"]["error"])
_, long_write = run("write_file", {"path": "notes/long.md", "content": "x" * 5000}, chat, task)
check("long text is compared by hash, the stored key stays short",
      len(long_write["target"]) < MAX_TARGET_CHARS + 40 and "x" * 50 not in long_write["target"])

# ---- URLs: conservative ---------------------------------------------------------------------------
url_tool = j.registry.get("open_url")
same = [url_tool.target({"url": u}) for u in
        ("https://Example.COM", "HTTPS://example.com/", "https://example.com:443/")]
check("scheme/host case, default port and empty path are the same page", len(set(same)) == 1)
different = [url_tool.target({"url": u}) for u in
             ("https://example.com/A", "https://example.com/a", "https://example.com/?q=1",
              "https://example.com/#top", "http://example.com/", "https://example.com:8443/")]
check("path case, query, fragment, scheme and other ports stay different",
      len(set(different)) == len(different) and same[0] not in different)

# ---- wallpaper: the downloaded photo it points at ----------------------------------------------------
downloads = j.media.downloads_folder()
downloads.mkdir(parents=True, exist_ok=True)
(downloads / "pixabay-photo-1-lake.jpg").write_bytes(b"\xff\xd8\xff")
wall = j.registry.get("set_wallpaper")
check("the same downloaded photo by another spelling is the same wallpaper",
      wall.target({"name": "downloads/pixabay-photo-1-lake.jpg"}) == wall.target({"name": "pixabay-photo-1-lake.jpg"}))

# ---- unknown outcomes ------------------------------------------------------------------------------------
chat = new_chat()
done = ask("Switch on the lamp.", chat, [
    [call("zz_breaks", {"name": "lamp"})],
    [call("zz_breaks", {"name": "lamp"})],
    [text("I couldn't confirm it.")],
])
u1, u2 = actions(done)
check("an unknown outcome is never repeated in the same request",
      u1["status"] == "unknown" and u2["status"] == "invalid" and broken_runs == ["lamp"])
done = ask("Switch on the lamp again.", chat, [
    [call("zz_breaks", {"name": "lamp"})],
    [text("Approve it below.")],
])
u3 = actions(done)[0]
check("asked again in a new message: it needs approval instead of running by itself",
      u3["status"] == "pending" and broken_runs == ["lamp"])
task_record = j.tasks.get(u3["task_id"])
check("that request is waiting for approval", task_record["status"] == "waiting_approval")

chat = new_chat()
j.actions.log("zz_breaks", "control", {"name": "fan"}, "Switch on fan", "unknown",
              {"outcome": "unknown"}, conversation_id=chat, task_id=j.tasks.create(chat, "Earlier"),
              target=j.registry.get("zz_breaks").target({"name": "fan"}))
shown, fan = run("zz_breaks", {"name": "fan"}, chat, j.tasks.create(chat, "Fan again"))
check("the model is shown the earlier unknown action, and it waits for approval",
      fan["status"] == "pending" and shown["earlier_same_action"]["status"] == "unknown"
      and "may or may not have happened" in shown["message"] and "fan" not in broken_runs)

# ---- running elsewhere in the chat ------------------------------------------------------------------------
chat = new_chat()
older = j.tasks.create(chat, "Earlier")
lamp_target = j.registry.get("zz_breaks").target({"name": "desk"})
running_id = j.actions.log("zz_breaks", "control", {"name": "desk"}, "Switch on desk", "running",
                           conversation_id=chat, task_id=older, target=lamp_target)
newer = j.tasks.create(chat, "Now")
_, r = run("zz_breaks", {"name": "desk"}, chat, newer)
check("an action still running anywhere in the chat is never started again",
      r["status"] == "invalid" and "still running" in r["result"]["error"] and "desk" not in broken_runs)
check("old actions without a recorded target are compared by exact arguments",
      j.actions.same_action(chat, "zz_breaks", "zz_breaks:other", {"name": "desk"})[0] is None)
with j.actions.connect() as db:
    db.execute("UPDATE tool_actions SET target = NULL WHERE id = ?", (running_id,))
check("...and still found that way",
      j.actions.same_action(chat, "zz_breaks", "zz_breaks:other", {"name": "desk"})[0]["id"] == running_id)

# ---- read-only tools ------------------------------------------------------------------------------------------
chat = new_chat()
done = ask("Read it twice.", chat, [
    [call("read_file", {"path": "notes/list.md"})],
    [call("read_file", {"path": "notes/list.md"})],
    [call("list_files", {"path": "notes"})],
    [call("list_files", {"path": "notes"})],
    [text("Done.")],
])
check("reading or listing again is never blocked",
      [a["status"] for a in actions(done)] == ["completed"] * 4 and all(a["target"] is None for a in actions(done)))
check("the line between read-only and changing tools is explicit",
      not j.registry.get("read_file").changes_state and j.registry.get("open_app").checks_repeats
      and j.registry.get("set_reminder").checks_repeats)

# ---- media keys: each press is meant -------------------------------------------------------------------------------
chat = new_chat()
task = j.tasks.create(chat, "Pause, then play")
_, m1 = run("media_control", {"action": "play_pause"}, chat, task)
_, m2 = run("media_control", {"action": "play_pause"}, chat, task)
check("media keys may be pressed again (toggles, next track)",
      m1["status"] == m2["status"] == "completed" and not j.registry.get("media_control").checks_repeats)

# ---- asked again by the user: a new, deliberate action ---------------------------------------------------------
chat = new_chat()
before = len(launches())
ask("Open Spotify.", chat, [[call("open_app", {"name": "Spotify"})], [text("Open.")]])
done = ask("I closed it, open Spotify again.", chat, [[call("open_app", {"name": "spotify"})], [text("Open again.")]])
again = actions(done)[0]
check("asked again in a new message, it runs again", again["status"] == "completed" and len(launches()) == before + 2)
model_saw = j.run_tool_call("open_app", {"name": "Spotify"}, chat, task_id=j.tasks.create(chat, "And once more"))[0]
check("the model is shown the earlier action and its outcome",
      model_saw["earlier_same_action"]["status"] == "completed"
      and model_saw["earlier_same_action"]["summary"].startswith("Open "))
check("that note goes to the model only, not into the action log",
      "earlier_same_action" not in (j.actions.get(again["id"])["result"] or {}))
done = ask("Write it again.", chat, [[call("write_file", {"path": "notes/new.md", "content": "hello", "mode": "append"})],
                                     [text("Approve it.")]])
check("a repeated write in a new message still needs approval", actions(done)[0]["status"] == "pending")
done = ask("Write it once more.", chat, [[call("write_file", {"path": "notes/new.md", "content": "hello", "mode": "append"})],
                                         [text("Approve it.")]])
check("while one waits for approval, the same request isn't queued twice",
      actions(done)[0]["status"] == "invalid" and "waiting for the user's approval" in actions(done)[0]["result"]["error"])

# ---- different tasks and chats don't interfere ------------------------------------------------------------------
chat_a, chat_b = new_chat(), new_chat()
_, xa = run("set_volume", {"percent": 30}, chat_a, j.tasks.create(chat_a, "Volume 30"))
_, xb = run("set_volume", {"percent": 30}, chat_b, j.tasks.create(chat_b, "Volume 30"))
check("the same action in another chat is not a repeat", xa["status"] == xb["status"] == "completed")
task = j.tasks.create(chat_a, "Volume up and down")
_, v1 = run("set_volume", {"percent": 50}, chat_a, task)
_, v2 = run("set_volume", {"percent": 20}, chat_a, task)
check("different arguments stay different", v1["status"] == v2["status"] == "completed")
_, r1 = run("set_reminder", {"text": "Oven", "in_minutes": 10}, chat_a, task)
_, r2 = run("set_reminder", {"text": "Oven", "in_minutes": 10}, chat_a, task)
_, r3 = run("set_reminder", {"text": "Oven", "in_minutes": 20}, chat_a, task)
check("the same reminder twice in one request is set once; another time is a new one",
      [r1["status"], r2["status"], r3["status"]] == ["completed", "invalid", "completed"])

# ---- approvals and permissions unchanged ----------------------------------------------------------------------------
chat = new_chat()
done = ask("Read the list, then open Spotify.", chat, [
    [call("read_file", {"path": "notes/list.md"})],
    [call("open_app", {"name": "Spotify"})],
    [text("Approve it below.")],
])
check("after outside content, a PC action still needs approval", actions(done)[1]["status"] == "pending")
pending = actions(done)[1]
j.reject_action(pending["id"])
task = pending["task_id"]
_, again = run("open_app", {"name": "Spotify"}, chat, task)
check("a rejected approval is not asked for again in the same task",
      again["status"] == "invalid" and "rejected it" in again["result"]["error"])
_, anew = run("open_app", {"name": "Spotify"}, chat, j.tasks.create(chat, "Open Spotify after all"))
check("the user can ask for it anew in a new message",
      anew["status"] == "completed")
check("power still needs approval", run("power", {"action": "sleep"}, new_chat(), None)[1]["status"] == "pending")
check("the round limit is unchanged", core_module.MAX_TOOL_ROUNDS == 6)

# ---- remaining steps: not written by the answer loop -----------------------------------------------------------------------
source = (Path(core_module.__file__)).read_text(encoding="utf-8")
check("set_remaining isn't called by the answer loop (remaining is optional notes)", "set_remaining" not in source)

# ---- migration: the new column only ------------------------------------------------------------------------------------------
old_db = TEMP_DIR / "before-target.db"
with sqlite3.connect(old_db) as db:
    db.execute("""CREATE TABLE tool_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, tool TEXT NOT NULL, risk TEXT NOT NULL,
        arguments TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL, result TEXT,
        created_at TEXT NOT NULL, resolved_at TEXT, conversation_id INTEGER)""")
    db.execute("INSERT INTO tool_actions (tool, risk, arguments, summary, status, created_at, conversation_id) "
               "VALUES ('open_app', 'control', '{\"name\": \"Spotify\"}', 'Open Spotify', 'completed', "
               "'2026-11-01T10:00:00+00:00', 1)")
real_path = memory_module.DB_PATH
memory_module.DB_PATH = old_db
try:
    ActionStore(), ActionStore()
    with sqlite3.connect(old_db) as db:
        cols = [r[1] for r in db.execute("PRAGMA table_info(tool_actions)")]
        row = db.execute("SELECT summary, status, target FROM tool_actions").fetchone()
        ok = db.execute("PRAGMA integrity_check").fetchone()[0]
    check("migration adds the target column once, rows intact",
          cols.count("target") == 1 and row == ("Open Spotify", "completed", None) and ok == "ok")
finally:
    memory_module.DB_PATH = real_path

finish()
