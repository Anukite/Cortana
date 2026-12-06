"""Safe file changes: the file's state is recorded when the approval card
is shown and checked on approval (changed, deleted, replaced or created
meanwhile: nothing is written, the newer file stays); real appends;
line endings, BOM and encoding kept; sandbox, approvals, repeat check and
unknown outcomes unchanged. Temporary files folder and database."""

from helpers import FILES_DIR, TEMP_DIR, check, finish  # must be the first import

import os
import sqlite3

import assistant.core as core_module
from assistant import files as files_module
from assistant import memory as memory_module
from assistant.actions import ActionStore

core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

j = app_module.core
root = FILES_DIR
(root / "safe").mkdir(parents=True, exist_ok=True)


def chat():
    c = j.memory.create_conversation()
    return c["id"] if isinstance(c, dict) else c


CHAT = chat()


def request(path, content, mode=None, task=None, conversation=CHAT):
    args = {"path": path, "content": content}
    if mode:
        args["mode"] = mode
    return j.run_tool_call("write_file", args, conversation, task_id=task)


def approve(action):
    return j.approve_action(action["id"])


def put(name, data):
    path = root / "safe" / name
    path.write_bytes(data)
    return path


def raw(name):
    return (root / "safe" / name).read_bytes()


def no_temp_files():
    return not any(p.name.endswith(".cortana-tmp") for p in (root / "safe").iterdir())


# ---- unchanged between request and approval: it runs ------------------------------------------
put("a.md", b"one\n")
r, a = request("safe/a.md", "two", "append")
check("a write still waits for approval, nothing changed yet", a["status"] == "pending" and raw("a.md") == b"one\n")
check("the file's state is recorded with the pending action",
      a["snapshot"]["exists"] is True and a["snapshot"]["size"] == 4 and len(a["snapshot"]["sha256"]) == 64)
done = approve(a)
check("unchanged: the append runs and keeps what was there", done["status"] == "completed" and raw("a.md") == b"one\ntwo")

r, a = request("safe/a.md", "replaced\n", "overwrite")
done = approve(a)
check("unchanged: the overwrite runs", done["status"] == "completed" and raw("a.md") == b"replaced\n" and no_temp_files())

r, a = request("safe/brand-new.md", "hello\n")
check("a new file's state: it doesn't exist", a["snapshot"] == {"exists": False})
check("create runs", approve(a)["status"] == "completed" and (root / "safe" / "brand-new.md").exists())

# ---- changed while the approval waited ----------------------------------------------------------------
put("b.md", b"original\n")
r, a = request("safe/b.md", "from cortana\n", "overwrite")
put("b.md", b"the user's newer text\n")
done = approve(a)
check("overwrite of a file changed meanwhile is refused, the newer text stays",
      done["status"] == "failed" and "changed while the approval was waiting" in done["result"]["error"]
      and raw("b.md") == b"the user's newer text\n" and no_temp_files())
check("the refusal is 'failed' (known not to have happened), not 'unknown'", done["status"] != "unknown")
check("the chat is told", j.memory.recent(1, conversation_id=CHAT)[0]["content"].startswith(
    f"[Action #{a['id']} was approved by the user but failed"))

put("c.md", b"line 1\n")
r, a = request("safe/c.md", "line 2", "append")
put("c.md", b"line 1\nadded by the user\n")
done = approve(a)
check("append to a file changed meanwhile is refused too",
      done["status"] == "failed" and raw("c.md") == b"line 1\nadded by the user\n")

put("same-size.md", b"aaaa\n")
r, a = request("safe/same-size.md", "x", "append")
put("same-size.md", b"bbbb\n")
check("a change that keeps the size is still noticed (hash)", approve(a)["status"] == "failed"
      and raw("same-size.md") == b"bbbb\n")

# ---- deleted while the approval waited ----------------------------------------------------------------------
for mode in ("append", "overwrite"):
    put(f"gone-{mode}.md", b"text\n")
    r, a = request(f"safe/gone-{mode}.md", "more", mode)
    (root / "safe" / f"gone-{mode}.md").unlink()
    done = approve(a)
    check(f"{mode}: a file deleted meanwhile is not created again",
          done["status"] == "failed" and "was deleted" in done["result"]["error"]
          and not (root / "safe" / f"gone-{mode}.md").exists())

# ---- replaced while the approval waited -----------------------------------------------------------------------
put("swap.md", b"same text\n")
r, a = request("safe/swap.md", "more", "append")
before_id = os.stat(root / "safe" / "swap.md").st_ino
staged = put("swap-new.tmp", b"same text\n")  # an editor's "save": write elsewhere, rename over it
os.replace(staged, root / "safe" / "swap.md")
if os.stat(root / "safe" / "swap.md").st_ino and os.stat(root / "safe" / "swap.md").st_ino != before_id:
    done = approve(a)
    check("a file replaced by another one (even with the same text) is refused",
          done["status"] == "failed" and "replaced" in done["result"]["error"] and raw("swap.md") == b"same text\n")
else:
    check("file numbers available to tell files apart", False)

put("folder-now.md", b"x\n")
r, a = request("safe/folder-now.md", "y", "overwrite")
(root / "safe" / "folder-now.md").unlink()
(root / "safe" / "folder-now.md").mkdir()
done = approve(a)
check("a file replaced by a folder is refused", done["status"] == "failed" and (root / "safe" / "folder-now.md").is_dir())

# ---- created while the approval waited ----------------------------------------------------------------------------
for mode in ("create", "append", "overwrite"):
    name = f"appeared-{mode}.md"
    r, a = request(f"safe/{name}", "from cortana", mode)
    put(name, b"made by the user\n")
    done = approve(a)
    check(f"{mode}: a file that appeared meanwhile is kept as it is",
          done["status"] == "failed" and raw(name) == b"made by the user\n")

# ---- appending ----------------------------------------------------------------------------------------------------------
r, a = request("safe/new-by-append.md", "first line", "append")
done = approve(a)
check("append to a file that doesn't exist creates it", done["status"] == "completed"
      and done["result"]["created"] is True and raw("new-by-append.md") == b"first line")

put("big.md", b"x" * 300_000 + b"\n")
r, a = request("safe/big.md", "end", "append")
check("appending adds only the new text at the end", approve(a)["status"] == "completed"
      and raw("big.md") == b"x" * 300_000 + b"\nend")

# ---- several changes one after the other -------------------------------------------------------------------------------
put("log.md", b"")
for line in ("one", "two", "three"):
    r, a = request("safe/log.md", line + "\n", "append")
    check(f"sequential append '{line}' runs", approve(a)["status"] == "completed")
NL = os.linesep.encode()  # an empty file has no line endings of its own yet
check("each one checked against the file as it was when it was asked for", raw("log.md") == b"one" + NL + b"two" + NL + b"three" + NL)
r, a1 = request("safe/log.md", "four\n", "append")
r, a2 = request("safe/log.md", "five\n", "append")
approve(a1)
done = approve(a2)
check("a second change asked for against the old version is refused once the first changed the file",
      done["status"] == "failed" and raw("log.md") == b"one" + NL + b"two" + NL + b"three" + NL + b"four" + NL)

# ---- line endings, BOM and encoding --------------------------------------------------------------------------------------
put("lf.md", b"a\nb\n")
approve(request("safe/lf.md", "c\nd", "append")[1])
check("LF file: the added lines use LF", raw("lf.md") == b"a\nb\nc\nd")

put("crlf.md", b"a\r\nb\r\n")
approve(request("safe/crlf.md", "c\nd\r\ne", "append")[1])
check("CRLF file: the added lines use CRLF", raw("crlf.md") == b"a\r\nb\r\nc\r\nd\r\ne")

put("no-end.md", b"a\r\nb")
approve(request("safe/no-end.md", "c", "append")[1])
check("a missing last line break is added in the file's style", raw("no-end.md") == b"a\r\nb\r\nc")

put("bom.md", b"\xef\xbb\xbfold\n")
approve(request("safe/bom.md", "new", "append")[1])
check("append to a UTF-8 BOM file adds no second BOM", raw("bom.md") == b"\xef\xbb\xbfold\nnew")
approve(request("safe/bom.md", "Ünïcödé ✓\n", "overwrite")[1])
check("overwrite keeps the BOM and the line endings, text exact",
      raw("bom.md") == b"\xef\xbb\xbf" + "Ünïcödé ✓\n".encode("utf-8"))

put("latin.txt", "café\n".encode("cp1252"))
done = approve(request("safe/latin.txt", "thé", "append")[1])
check("append to a file that isn't UTF-8 is refused (no mixed encodings), file unchanged",
      done["status"] == "failed" and "isn't UTF-8" in done["result"]["error"]
      and raw("latin.txt") == "café\n".encode("cp1252"))

approve(request("safe/fresh.md", "x\ny\n")[1])
check("a new file uses this system's line endings, as before",
      raw("fresh.md") == ("x" + os.linesep + "y" + os.linesep).encode())

# ---- the sandbox ------------------------------------------------------------------------------------------------------------
for bad in ("../outside.md", "C:/Windows/evil.md", "safe/../../x.md", "safe/run.bat"):
    r, a = request(bad, "x", "append")
    check(f"refused before approval: {bad}", a["status"] == "invalid" and a["snapshot"] is None)
r, a = j.run_tool_call("write_file", {"path": "safe/a.md", "content": "x", "mode": "append",
                                      "expected": {"exists": False}}, CHAT)
check("the model can't supply the expected state", a["status"] == "invalid" and "expected" in r["error"])

# ---- approval and rejection ----------------------------------------------------------------------------------------------------
put("reject.md", b"keep\n")
r, a = request("safe/reject.md", "no", "overwrite")
j.reject_action(a["id"])
check("rejected: nothing written", raw("reject.md") == b"keep\n")
try:
    approve(a)
    revived = True
except ValueError:
    revived = False
check("a rejected approval can't be approved later", not revived and raw("reject.md") == b"keep\n")
r, a = request("safe/reject.md", "yes\n", "overwrite")
approve(a)
try:
    approve(a)
    twice = True
except ValueError:
    twice = False
check("approved once, runs once", not twice and raw("reject.md") == b"yes\n")

# ---- repeat check and unknown outcomes still work ------------------------------------------------------------------------------
task = j.tasks.create(CHAT, "Add a line")
put("dup.md", b"x\n")
r, d1 = request("safe/dup.md", "y", "append", task=task)
r, d2 = request("safe/dup.md", "y", "append", task=task)
check("the same write twice in one task is refused while the first waits",
      d1["status"] == "pending" and d2["status"] == "invalid" and d2["result"]["outcome"] == "not_repeated")
put("dup.md", b"x\nchanged\n")
check("refused as stale", approve(d1)["status"] == "failed")
r, d3 = request("safe/dup.md", "y", "append", task=j.tasks.create(CHAT, "Try again"))
check("a stale refusal didn't happen, so it can be asked for again (new approval)", d3["status"] == "pending")

real_fsync = files_module.os.fsync


def broken_fsync(fd):
    raise OSError("disk went away")


files_module.os.fsync = broken_fsync
try:
    done = approve(d3)
finally:
    files_module.os.fsync = real_fsync
check("breaking off while writing is 'unknown' (it may have happened)", done["status"] == "unknown")
r, d4 = request("safe/dup.md", "y", "append", task=d3["task_id"])
check("and it is never repeated in that task", d4["status"] == "invalid" and d4["result"]["outcome"] == "not_repeated")

# ---- migration: the snapshot column only ------------------------------------------------------------------------------------------
old_db = TEMP_DIR / "before-snapshot.db"
with sqlite3.connect(old_db) as db:
    db.execute("""CREATE TABLE tool_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, tool TEXT NOT NULL, risk TEXT NOT NULL,
        arguments TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL, result TEXT,
        created_at TEXT NOT NULL, resolved_at TEXT, conversation_id INTEGER)""")
    db.execute("INSERT INTO tool_actions (tool, risk, arguments, summary, status, created_at) "
               "VALUES ('write_file', 'write', '{\"path\": \"a.md\", \"content\": \"x\"}', 'Create a.md', "
               "'pending', '2026-12-01T10:00:00+00:00')")
real_path = memory_module.DB_PATH
memory_module.DB_PATH = old_db
try:
    store = ActionStore()
    ActionStore()
    with sqlite3.connect(old_db) as db:
        cols = [r[1] for r in db.execute("PRAGMA table_info(tool_actions)")]
        ok = db.execute("PRAGMA integrity_check").fetchone()[0]
    old = store.get(1)
    check("migration adds the snapshot column once, old rows intact (no snapshot)",
          cols.count("snapshot") == 1 and ok == "ok" and old["snapshot"] is None and old["summary"] == "Create a.md")
finally:
    memory_module.DB_PATH = real_path

finish()
