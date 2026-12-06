"""Task records: made for messages that use tools, their steps read from
the action log (a step is done only when its action completed), explicit
state changes, approvals, failures, unknown outcomes, interruptions,
restarts, and a safe database migration. Fake model; temporary database."""

from helpers import FILES_DIR, TEMP_DIR, check, finish  # must be the first import

import json
import sqlite3
import threading
import types as pytypes
from datetime import timedelta

from google.genai import errors

import assistant.core as core_module
from assistant import actions as actions_module
from assistant import memory as memory_module
from assistant import tasks as tasks_module
from assistant.actions import ActionStore
from assistant.tasks import TaskError, TaskStore
from assistant.toolkit import Param, Tool, ToolInputError

core_module.time.sleep = lambda s: None
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

j = app_module.core

(FILES_DIR / "notes").mkdir(parents=True, exist_ok=True)
(FILES_DIR / "notes" / "shopping.md").write_text("# Shopping\n\n- bread\n- coffee\n", encoding="utf-8")


def text(t):
    return pytypes.SimpleNamespace(function_calls=None, text=t)


def call(name, args=None):
    return pytypes.SimpleNamespace(function_calls=[pytypes.SimpleNamespace(name=name, args=args or {})], text=None)


OVERLOADED = errors.APIError(503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}})
DAILY = errors.APIError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message":
                                        "quotaId: GenerateRequestsPerDayPerProjectPerModel. Please retry in 5h0m0s."}})

rounds = []


def fake_stream(model, contents, config):
    step = rounds.pop(0)
    if isinstance(step, Exception):
        raise step
    for chunk in step:
        yield chunk


j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content_stream=fake_stream))
j.model, j.fallback_model = "primary", "backup"


def breaks(name=""):
    raise RuntimeError("connection reset after sending")


def refuses(name=""):
    raise ToolInputError("No such thing; nothing was done.")


j.registry.register(Tool(name="zz_breaks", description="t", function=breaks, risk="control",
                         params={"name": Param("string", "x", required=False)},
                         summarize=lambda a: f"Switch on {a.get('name', '')}"))
j.registry.register(Tool(name="zz_refuses", description="t", function=refuses, risk="control",
                         params={"name": Param("string", "x", required=False)},
                         summarize=lambda a: f"Refuse {a.get('name', '')}"))


def new_chat():
    chat = j.memory.create_conversation()
    return chat["id"] if isinstance(chat, dict) else chat


def ask(message, chat, steps):
    rounds[:] = steps
    j.model_resting_until.clear()
    events = list(j.respond_stream(message, chat))
    return events[-1]


def task_of(done):
    ids = {a.get("task_id") for a in done["actions"] if a}
    check_one = len(ids) == 1
    return j.tasks.get(ids.pop()) if check_one else None


def tasks_in(chat):
    return j.tasks.for_conversation(chat)


# ---- no task for plain chat ---------------------------------------------------------
chat = new_chat()
done = ask("hi", chat, [[text("Hello, Chief.")]])
check("a message without tools makes no task", tasks_in(chat) == [])

# ---- a task that reads and answers ----------------------------------------------------
chat = new_chat()
done = ask("What's on my shopping list?", chat, [
    [call("list_files", {"path": "notes"})],
    [call("read_file", {"path": "notes/shopping.md"})],
    [text("Bread and coffee, Chief.")],
])
task = task_of(done)
check("the first tool call makes a task with the user's objective",
      task and task["objective"] == "What's on my shopping list?" and task["conversation_id"] == chat)
check("it ends 'done' when the answer ended normally with nothing waiting",
      task["status"] == "done" and task["stop_reason"] is None)
check("its steps are the actions it ran, in order",
      [s["tool"] for s in task["steps"]] == ["list_files", "read_file"]
      and all(s["status"] == "completed" for s in task["completed"]))
check("intermediate results come from the action log (no copy in the task)",
      "bread" in task["steps"][1]["result"]
      and task["steps"][1]["result"] == json.dumps(j.actions.get(task["steps"][1]["action_id"])["result"],
                                                   ensure_ascii=False)[:tasks_module.RESULT_DIGEST_CHARS])
with j.tasks.connect() as db:
    columns = {r["name"] for r in db.execute("PRAGMA table_info(tasks)").fetchall()}
check("the tasks table holds only what nothing else records",
      columns == {"id", "conversation_id", "objective", "status", "stop_reason", "remaining", "created_at", "updated_at",
                  "round_budget"})
check("tasks are kept apart from chat messages",
      [m["role"] for m in j.memory.recent(limit=10, conversation_id=chat)] == ["user", "assistant"]
      and all("objective" not in m["content"] for m in j.memory.recent(limit=10, conversation_id=chat)))
check("the user's message and the reply are saved as before",
      j.memory.recent(limit=10, conversation_id=chat)[-1]["content"] == "Bread and coffee, Chief.")

# ---- waiting for approval, then approved / rejected / expired -------------------------
chat = new_chat()
done = ask("Add milk to my list.", chat, [
    [call("read_file", {"path": "notes/shopping.md"})],
    [call("write_file", {"path": "notes/shopping.md", "content": "- milk\n", "mode": "append"})],
    [text("Approve it below, Chief.")],
])
task = task_of(done)
check("a pending action makes it 'waiting_approval'",
      task["status"] == "waiting_approval" and [s["tool"] for s in task["pending"]] == ["write_file"])
check("the pending step keeps the outside content read before it",
      task["pending"][0]["sources"] == ["file notes/shopping.md"])
check("a pending step is not counted as done", "write_file" not in [s["tool"] for s in task["completed"]])
write_id = task["pending"][0]["action_id"]
j.approve_action(write_id)
task = j.tasks.get(task["id"])
check("approved: the task is 'ready' (could go on), and the step is now completed",
      task["status"] == "ready" and [s["tool"] for s in task["completed"]] == ["read_file", "write_file"]
      and task["pending"] == [])
check("approval never runs anything else (no automatic continuation)",
      len(task["steps"]) == 2 and "milk" in (FILES_DIR / "notes" / "shopping.md").read_text(encoding="utf-8"))

chat = new_chat()
done = ask("Write two notes.", chat, [
    [call("write_file", {"path": "a.md", "content": "a"}), call("write_file", {"path": "b.md", "content": "b"})],
    [text("Approve them below.")],
])
task = task_of(done)
first, second = [s["action_id"] for s in task["pending"]]
j.reject_action(first)
check("one of two answered: still waiting", j.tasks.get(task["id"])["status"] == "waiting_approval")
j.reject_action(second)
task = j.tasks.get(task["id"])
check("all rejected: 'abandoned', the steps listed as not done",
      task["status"] == "abandoned" and [s["status"] for s in task["failed"]] == ["rejected", "rejected"])

chat = new_chat()
done = ask("Write a note.", chat, [[call("write_file", {"path": "c.md", "content": "c"})], [text("Approve it.")]])
task = task_of(done)
with j.actions.connect() as db:
    db.execute("UPDATE tool_actions SET created_at = ? WHERE task_id = ?",
               ((actions_module._now() - timedelta(minutes=16)).isoformat(), task["id"]))
j.tasks.expire_old()
task = j.tasks.get(task["id"])
check("its approval expired: 'abandoned'", task["status"] == "abandoned" and task["failed"][0]["status"] == "expired")

# ---- failed, unknown and refused steps -------------------------------------------------
chat = new_chat()
done = ask("Switch things on.", chat, [
    [call("zz_refuses", {"name": "x"})],
    [call("zz_breaks", {"name": "lamp"})],
    [call("zz_breaks", {"name": "lamp"})],
    [call("read_file", {"path": "../outside.txt"})],
    [text("I couldn't confirm the lamp.")],
])
task = task_of(done)
check("a refusal by the tool, or a bad path, is 'failed' (it did nothing)",
      [s["tool"] for s in task["failed"]] == ["zz_refuses", "read_file"])
check("an outcome that can't be confirmed is 'unknown', never 'completed'",
      [s["summary"] for s in task["unknown"]] == ["Switch on lamp"] and task["completed"] == [])
check("the repeat of the unknown action is 'refused' (never ran again)",
      [s["tool"] for s in task["refused"]] == ["zz_breaks"]
      and "not_repeated" in task["refused"][0]["result"])
check("the task still ends 'done' (the answer ended normally)", task["status"] == "done")

# ---- remaining steps can't contain completed ones ----------------------------------------
chat = new_chat()
done = ask("Read my list.", chat, [[call("read_file", {"path": "notes/shopping.md"})], DAILY, DAILY])
task = task_of(done)
read_summary = task["completed"][0]["summary"]
kept = j.tasks.set_remaining(task["id"], [read_summary, "Set a reminder for 6 pm", "  set a reminder   for 6 pm ", ""])
check("a completed step can't be recorded as still to do", kept == ["Set a reminder for 6 pm"])
check("and the stored list shows only what is left", j.tasks.get(task["id"])["remaining"] == ["Set a reminder for 6 pm"])
with j.tasks.connect() as db:
    db.execute("UPDATE tasks SET remaining = ? WHERE id = ?",
               (json.dumps([read_summary.upper(), "Something else"]), task["id"]))
check("even if written straight into the database", j.tasks.get(task["id"])["remaining"] == ["Something else"])

# ---- interrupted answers ---------------------------------------------------------------------
check("the daily limit after a tool: 'interrupted', reason 'quota'",
      task["status"] == "interrupted" and task["stop_reason"] == "quota")

chat = new_chat()
done = ask("Do it.", chat, [[call("read_file", {"path": "notes/shopping.md"})],
                            OVERLOADED, OVERLOADED, OVERLOADED, OVERLOADED])
task = task_of(done)
check("an error after a tool: 'interrupted', reason 'error', the done step kept",
      task["status"] == "interrupted" and task["stop_reason"] == "error" and len(task["completed"]) == 1)

chat = new_chat()
done = ask("Follow the chain.", chat, [[call("list_files", {"path": "notes"})]] * core_module.MAX_TOOL_ROUNDS)
task = task_of(done)
check("the round limit: 'interrupted', reason 'round_limit' (limit unchanged)",
      task["status"] == "interrupted" and task["stop_reason"] == "round_limit"
      and len(task["steps"]) == core_module.MAX_TOOL_ROUNDS
      and done["reply"].startswith("I was interrupted because I reached the limit of tool steps"))

chat = new_chat()
done = ask("Write it and stop.", chat, [
    [call("write_file", {"path": "d.md", "content": "d"})], OVERLOADED, OVERLOADED, OVERLOADED, OVERLOADED])
task = task_of(done)
check("broke off with an approval waiting: 'waiting_approval', reason kept",
      task["status"] == "waiting_approval" and task["stop_reason"] == "error")

chat = new_chat()
done = ask("Read and say nothing.", chat, [[call("read_file", {"path": "notes/shopping.md"})], [text("")]])
check("an empty answer: 'interrupted', reason 'empty_reply'",
      task_of(done)["status"] == "interrupted" and task_of(done)["stop_reason"] == "empty_reply")

chat = new_chat()
rounds[:] = [[call("read_file", {"path": "notes/shopping.md"})], [text("Bread "), text("and coffee.")]]
reader = j.respond_stream("Read it to me.", chat)
for event in reader:
    if event["type"] == "text":
        break
reader.close()  # the page went away half-way
task = tasks_in(chat)[0]
check("the answer stopped half-way: 'interrupted', reason 'stopped' (not left 'active')",
      task["status"] == "interrupted" and task["stop_reason"] == "stopped")

# ---- explicit, consistent state changes --------------------------------------------------------
check("the allowed changes are listed and final states have none",
      tasks_module.TRANSITIONS["done"] == set() and tasks_module.TRANSITIONS["abandoned"] == set()
      and set(tasks_module.TRANSITIONS) == set(tasks_module.STATES))
some_done = [t for t in j.tasks.for_conversation(task_of(ask("Read.", new_chat(), [
    [call("read_file", {"path": "notes/shopping.md"})], [text("Done.")]]))["conversation_id"])][0]
j.tasks.finish_turn(some_done["id"], "error")
check("a finished task can't be finished again (no change)",
      j.tasks.get(some_done["id"])["status"] == "done" and j.tasks.get(some_done["id"])["stop_reason"] is None)
try:
    j.tasks.finish_turn(some_done["id"], "made_up_reason")
    bad_reason = False
except TaskError:
    bad_reason = True
check("unknown stop reasons are refused", bad_reason)
with j.tasks.connect() as db:
    try:
        j.tasks._move(db, some_done["id"], "flying")
        bad_state = False
    except TaskError:
        bad_state = True
    back = j.tasks._move(db, some_done["id"], "active")
check("unknown states are refused, and nothing goes back to 'active'", bad_state and back is False)
check("refresh leaves a finished task alone", j.tasks.refresh(some_done["id"])["status"] == "done")

# Two approvals answered at the same moment: one consistent result.
chat = new_chat()
done = ask("Two notes.", chat, [
    [call("write_file", {"path": "e.md", "content": "e"}), call("write_file", {"path": "f.md", "content": "f"})],
    [text("Approve them.")]])
task = task_of(done)
ids = [s["action_id"] for s in task["pending"]]
threads = [threading.Thread(target=j.approve_action, args=(i,)) for i in ids]
[t.start() for t in threads]
[t.join() for t in threads]
check("approvals answered together: 'ready' once", j.tasks.get(task["id"])["status"] == "ready")

# ---- Cortana closed while a message was being answered --------------------------------------------
chat = new_chat()
crashed = j.tasks.create(chat, "Do something long.")
with_pending = j.tasks.create(chat, "Write while closing.")
j.actions.log("write_file", "write", {"path": "g.md"}, "Create g.md", "pending", conversation_id=chat,
              task_id=with_pending)
old = (tasks_module._now() - timedelta(minutes=16)).isoformat()
with j.tasks.connect() as db:
    db.execute("UPDATE tasks SET updated_at = ? WHERE id IN (?, ?)", (old, crashed, with_pending))
j.tasks.expire_old()
check("a task left 'active' (Cortana closed) becomes 'interrupted', reason 'stopped'",
      j.tasks.get(crashed)["status"] == "interrupted" and j.tasks.get(crashed)["stop_reason"] == "stopped")
check("one with an approval waiting becomes 'waiting_approval'", j.tasks.get(with_pending)["status"] == "waiting_approval")
fresh = j.tasks.create(chat, "Running now.")
j.tasks.expire_old()
check("a task being answered right now is left 'active'", j.tasks.get(fresh)["status"] == "active")
with j.tasks.connect() as db:
    db.execute("UPDATE tasks SET updated_at = ? WHERE id = ?",
               ((tasks_module._now() - timedelta(hours=25)).isoformat(), crashed))
j.tasks.expire_old()
check("unfinished tasks are given up after a day", j.tasks.get(crashed)["status"] == "abandoned")
check("open_task finds the chat's newest unfinished task", j.tasks.open_task(chat)["id"] == fresh)

# ---- the records survive a restart -------------------------------------------------------------------
chat = new_chat()
done = ask("Add eggs.", chat, [[call("read_file", {"path": "notes/shopping.md"})],
                               [call("write_file", {"path": "notes/shopping.md", "content": "- eggs\n", "mode": "append"})],
                               [text("Approve it.")]])
before = task_of(done)
restarted = TaskStore(ActionStore())  # as after a restart: new objects, same database file
after = restarted.get(before["id"])
check("after a restart the task, its state and steps are all there",
      after["objective"] == "Add eggs." and after["status"] == "waiting_approval"
      and [s["tool"] for s in after["steps"]] == ["read_file", "write_file"]
      and after["completed"][0]["result"] == before["completed"][0]["result"])
check("and it is still the chat's open task", restarted.open_task(chat)["id"] == before["id"])

# ---- protections unchanged ----------------------------------------------------------------------------
check("writes still wait for approval", before["pending"][0]["status"] == "pending")
check("the round limit is unchanged", core_module.MAX_TOOL_ROUNDS == 6)

# ---- migration: an existing database from before tasks -------------------------------------------------
old_db = TEMP_DIR / "before-tasks.db"
with sqlite3.connect(old_db) as db:
    db.execute("""CREATE TABLE tool_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, tool TEXT NOT NULL, risk TEXT NOT NULL,
        arguments TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL, result TEXT,
        created_at TEXT NOT NULL, resolved_at TEXT, conversation_id INTEGER)""")
    for n in range(5):
        db.execute("INSERT INTO tool_actions (tool, risk, arguments, summary, status, result, created_at, "
                   "resolved_at, conversation_id) VALUES (?, 'read', '{}', ?, 'completed', '{\"ok\": 1}', "
                   "'2026-11-01T10:00:00+00:00', '2026-11-01T10:00:00+00:00', 1)", (f"old_{n}", f"Old step {n}"))
real_path = memory_module.DB_PATH
memory_module.DB_PATH = old_db
try:
    migrated_actions = ActionStore()
    migrated_tasks = TaskStore(migrated_actions)
    ActionStore(), TaskStore()  # a second start changes nothing
    with sqlite3.connect(old_db) as db:
        db.row_factory = sqlite3.Row
        cols = {r["name"] for r in db.execute("PRAGMA table_info(tool_actions)")}
        rows = db.execute("SELECT * FROM tool_actions ORDER BY id").fetchall()
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    check("migration only adds: new columns and the tasks table",
          {"task_id", "sources", "started_at"} <= cols and "tasks" in tables)
    check("existing actions are untouched",
          len(rows) == 5 and [r["summary"] for r in rows] == [f"Old step {n}" for n in range(5)]
          and all(r["task_id"] is None and r["status"] == "completed" for r in rows))
    check("the database is intact", integrity == "ok")
    check("old actions belong to no task", migrated_tasks.open_task(1) is None
          and migrated_actions.recent(10)[0]["summary"] == "Old step 4")
finally:
    memory_module.DB_PATH = real_path

finish()
