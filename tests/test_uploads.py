"""Attaching files in the chat: safe names, allowed types, limits, and the message that refers to them."""

from helpers import check, finish  # must be the first import

import io
import types as pytypes

import assistant.core as core_module
import assistant.files as files_module
from assistant.files import safe_upload_name
from builders import make_pdf

core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

core = app_module.core
root = core.files.root
client = app_module.app.test_client()
H = {"X-Assistant-Request": "1"}
BASE = "http://127.0.0.1:5000"

PNG = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + b"rest of a png"


def upload(name, data, headers=H):
    return client.post(
        "/api/uploads",
        data={"file": (io.BytesIO(data), name)},
        headers=headers,
        base_url=BASE,
        content_type="multipart/form-data",
    )


# ---------- safe names ----------

check("folders in the name are dropped", safe_upload_name("../../evil.pdf") == "evil.pdf")
check("Windows paths are dropped", safe_upload_name("C:/Users/x/Photo.JPG") == "Photo.jpg")
check("unsafe characters replaced", safe_upload_name('a:b*c?.txt') == "a_b_c_.txt")
check("Windows device names made safe", safe_upload_name("con.txt") == "_con.txt")
check("very long names shortened", len(safe_upload_name("x" * 300 + ".png")) <= 84)

# ---------- the upload endpoint ----------

r = upload("notes.md", b"# Shopping\n- milk\n")
d = r.get_json()
check("text file saved in the uploads folder",
      r.status_code == 201 and d["path"] == "uploads/notes.md"
      and (root / "uploads" / "notes.md").read_bytes() == b"# Shopping\n- milk\n")

r = upload("notes.md", b"second version")
check("same name never overwrites: saved as a copy",
      r.get_json()["path"] == "uploads/notes (2).md"
      and (root / "uploads" / "notes.md").read_bytes() == b"# Shopping\n- milk\n")

r = upload("../../outside.md", b"sneaky")
check("path tricks stay inside uploads",
      r.get_json()["path"] == "uploads/outside.md" and not (root.parent / "outside.md").exists())

check("PDF accepted", upload("report.pdf", make_pdf(["Hello"])).status_code == 201)
check("image accepted", upload("photo.png", PNG).status_code == 201)

for name, data, reason in [
    ("run.bat", b"del everything", "can't be attached"),
    ("script.py", b"print(1)", "can't be attached"),
    ("program.exe", b"MZ binary", "can't be attached"),
    ("noext", b"data", "can't be attached"),
    ("fake.png", b"not an image", "doesn't look like"),
    ("binary.txt", b"abc\x00\x01", "binary"),
    ("empty.txt", b"", "empty"),
]:
    r = upload(name, data)
    check(f"refused: {name}", r.status_code == 400 and reason in r.get_json()["error"])

r = upload("big.txt", b"a" * (files_module.MAX_READ_BYTES + 1))
check("text over its limit refused", r.status_code == 400 and "too large" in r.get_json()["error"])

r = client.post("/api/uploads", data={}, headers=H, base_url=BASE, content_type="multipart/form-data")
check("request without a file refused", r.status_code == 400)

r = upload("notes.md", b"x", headers={})
check("upload without the app header is blocked", r.status_code == 403)

r = upload("huge.pdf", b"%PDF" + b"0" * (27 * 1024 * 1024))
check("request over 26 MB refused with a clear message",
      r.status_code == 413 and "too large" in r.get_json()["error"])

# ---------- sending a message with attachments ----------

seen = []


def fake_stream(model, contents, config):
    seen.append(contents)
    yield pytypes.SimpleNamespace(function_calls=None, text="Got it.")


core.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content_stream=fake_stream))
core.model, core.fallback_model = "m", ""


def chat(body):
    return client.post("/api/chat", json=body, headers=H, base_url=BASE)


r = chat({"message": "What's on my list?", "attachments": ["uploads/notes.md"]})
d = r.get_json()
last_user_text = seen[-1][-1].parts[-1].text
check("message tells the model which files are attached",
      r.status_code == 200 and last_user_text.startswith("What's on my list?")
      and "[Attached files: uploads/notes.md." in last_user_text and "read_file" in last_user_text)

stored = core.memory.history(conversation_id=d["conversation_id"])[0]["content"]
check("the note is stored, so later questions know about the file",
      "[Attached files: uploads/notes.md." in stored)

r = chat({"message": "", "attachments": ["uploads/notes.md", "uploads/photo.png"]})
check("files without text: a default message is used",
      r.status_code == 200 and seen[-1][-1].parts[-1].text.startswith("Please take a look at the attached files."))

for attachments, label in [
    (["uploads/missing.md"], "missing file"),
    (["notes.md"], "file outside uploads"),
    (["uploads/../../secret.txt"], "path trick"),
    ([42], "not a path"),
    ("uploads/notes.md", "not a list"),
    (["uploads/notes.md"] * 6, "too many files"),
]:
    r = chat({"message": "hi", "attachments": attachments})
    check(f"attachment refused: {label}", r.status_code == 400)

r = client.post("/api/chat/stream", json={"message": "hi", "attachments": ["uploads/nope.md"]},
                headers=H, base_url=BASE)
check("stream endpoint checks attachments too", r.status_code == 400)

check("a message without attachments has no note",
      "[Attached files" not in core_module.attachment_note([]) and core_module.attachment_note(None) == "")

finish()
