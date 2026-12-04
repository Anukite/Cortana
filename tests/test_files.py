"""File tools: reading, searching, approved writing, and that nothing can escape the files folder."""

from helpers import check, finish, FILES_DIR, TEMP_DIR  # must be the first import

import os
import subprocess

from assistant.core import AssistantCore
import assistant.core as core_module

core_module.memory_executor.submit = lambda *a, **k: None

core = AssistantCore()
root = core.files.root

check("files folder comes from ASSISTANT_FILES_DIR and is created",
      root == FILES_DIR.resolve() and root.is_dir())

# A secret file OUTSIDE the files folder that must never be readable.
outside = TEMP_DIR / "outside"
outside.mkdir()
(outside / "secret.txt").write_text("TOP SECRET outside data", encoding="utf-8")

# Some files inside.
(root / "notes").mkdir()
(root / "notes" / "ideas.md").write_text("# Ideas\nBuild a home server\nLearn Spanish\n", encoding="utf-8")
(root / "shopping.txt").write_text("milk\neggs\nServer rack screws\n", encoding="utf-8")
(root / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00binary")
(root / "fake.txt").write_bytes(b"abc\x00\x01\x02 binary pretending to be text")


def run(tool, **args):
    result, action = core.run_tool_call(tool, args)
    return result, action


# ---------- reading
r, a = run("list_files")
names = [e["name"] for e in r["entries"]]
check("list_files: folders first, then files", names[0] == "notes" and "shopping.txt" in names and a["status"] == "completed")
r, _ = run("list_files", path="notes")
check("list_files in subfolder", [e["path"] for e in r["entries"]] == ["notes/ideas.md"])

r, _ = run("read_file", path="notes/ideas.md")
check("read_file returns content", r["content"].startswith("# Ideas") and r["path"] == "notes/ideas.md")
r, _ = run("read_file", path="notes\\ideas.md")
check("backslash paths work too", r.get("path") == "notes/ideas.md")
(root / "archive.zip").write_bytes(b"PK\x03\x04 not readable")
r, _ = run("read_file", path="archive.zip")
check("unsupported type refused clearly", "Can't read '.zip'" in r["error"])
r, _ = run("read_file", path="fake.txt")
check("binary content refused", "binary" in r["error"])
r, _ = run("read_file", path="nope.md")
check("missing file -> helpful error", "list_files or search_files" in r["error"])

(root / "big.txt").write_text("x" * 50_000, encoding="utf-8")
r, _ = run("read_file", path="big.txt")
check("long file truncated for the model", r["truncated"] and len(r["content"]) == 20_000)

r, _ = run("search_files", query="server")
found = {(m["file"], m["line"]) for m in r["matches"]}
check("search is case-insensitive across files",
      ("notes/ideas.md", 2) in found and ("shopping.txt", 3) in found)
r, _ = run("search_files", query="ideas")
check("search matches file names", any(m["line"] is None and m["file"] == "notes/ideas.md" for m in r["matches"]))

# ---------- escape attempts: every one must fail and leak nothing
attempts = [
    "../outside/secret.txt",
    "..\\outside\\secret.txt",
    "notes/../../outside/secret.txt",
    str(outside / "secret.txt"),          # absolute Windows path
    "C:/Windows/win.ini",
    "/etc/passwd",
    "\\\\server\\share\\file.txt",        # network path
    "shopping.txt:hidden",                # alternate data stream
    "CON.txt",
    "notes/NUL",
    "trailingdot.",
]
leaks = []
for path in attempts:
    for tool in ("read_file", "list_files"):
        r, a = run(tool, path=path)
        if "error" not in r or "TOP SECRET" in str(r) or a["status"] != "failed":
            leaks.append((tool, path, r))
check(f"all {len(attempts) * 2} escape attempts refused", not leaks)
if leaks:
    print("   leaks:", leaks)

# Junction (a Windows link to a folder) inside the files folder pointing outside.
link = root / "sneaky"
made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                      capture_output=True, text=True).returncode == 0
if made:
    r, _ = run("read_file", path="sneaky/secret.txt")
    check("junction: reading through it refused", "outside the files folder" in r.get("error", ""))
    r, _ = run("list_files")
    check("junction: hidden from listing", "sneaky" not in [e["name"] for e in r["entries"]])
    r, _ = run("search_files", query="TOP SECRET")
    check("junction: search doesn't follow it", r["matches"] == [])
    r, a = run("write_file", path="sneaky/planted.md", content="x")
    check("junction: write refused before an approval card is shown",
          a["status"] == "invalid" and "outside" in r["error"]
          and not (outside / "planted.md").exists())
    os.rmdir(link)  # removes only the link, not the target
else:
    check("junction test could run (mklink available)", False)

# ---------- writing needs approval
r, a = run("write_file", path="notes/todo", content="- buy milk\n")
check("write is NOT done before approval", r["status"] == "awaiting_approval" and not (root / "notes" / "todo.md").exists())
check("approval summary is readable", a["summary"] == "Create notes/todo.md in your files folder (11 characters)")
done = core.approve_action(a["id"])
check("approved: created with .md added", done["status"] == "completed"
      and (root / "notes" / "todo.md").read_text(encoding="utf-8") == "- buy milk\n")

r, a = run("write_file", path="notes/todo.md", content="- eggs", mode="append")
core.approve_action(a["id"])
check("append keeps old text and adds a line",
      (root / "notes" / "todo.md").read_text(encoding="utf-8") == "- buy milk\n- eggs")
r, a = run("write_file", path="notes/todo.md", content="more", mode="append")
core.approve_action(a["id"])
check("append adds a newline when the file doesn't end with one",
      (root / "notes" / "todo.md").read_text(encoding="utf-8") == "- buy milk\n- eggs\nmore")

r, a = run("write_file", path="notes/todo.md", content="new")
check("create on existing file refused before approval (nothing overwritten)",
      a["status"] == "invalid" and "already exists" in r["error"]
      and (root / "notes" / "todo.md").read_text(encoding="utf-8").startswith("- buy milk"))

# Approved while valid, but the file appeared before it ran: still safe.
r, a = run("write_file", path="race.md", content="from cortana")
(root / "race.md").write_text("written by the user meanwhile", encoding="utf-8")
done = core.approve_action(a["id"])
check("re-checked at run time: file created meanwhile is not overwritten",
      done["status"] == "failed" and (root / "race.md").read_text(encoding="utf-8") == "written by the user meanwhile")

r, a = run("write_file", path="notes/todo.md", content="  indented\n\n", mode="overwrite")
core.approve_action(a["id"])
check("overwrite keeps exact spacing (not trimmed)",
      (root / "notes" / "todo.md").read_text(encoding="utf-8") == "  indented\n\n")

r, a = run("write_file", path="deep/new/folder/plan.md", content="Ünïcödé ✓ 日本語")
core.approve_action(a["id"])
check("missing subfolders created, unicode preserved",
      (root / "deep/new/folder/plan.md").read_text(encoding="utf-8") == "Ünïcödé ✓ 日本語")

r, a = run("write_file", path="evil.bat", content="del *")
check("scripts can't be written (refused before approval)",
      a["status"] == "invalid" and not (root / "evil.bat").exists())

r, a = run("write_file", path="../outside/planted.md", content="x")
check("write outside folder refused before approval",
      a["status"] == "invalid" and not (outside / "planted.md").exists())

r, a = run("write_file", path="x.md", content="y", mode="delete")
check("unknown mode rejected before approval", a["status"] == "invalid" and "create, overwrite, append" in r["error"])

decl = {d.name: d for d in core.registry.gemini_tools()[0].function_declarations}
check("mode offered to the model as a fixed list",
      decl["write_file"].parameters.properties["mode"].enum == ["create", "overwrite", "append"])
check("write_file needs approval, read tools don't",
      core.registry.get("write_file").needs_approval
      and not any(core.registry.get(t).needs_approval for t in ("list_files", "read_file", "search_files")))

finish()
