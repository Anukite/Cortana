"""Which tools ran in this reply and which ran earlier: tool results of
the current reply reach the model as structured function responses;
earlier replies' results are replayed as notes that say they are from an
earlier reply (with its time, when known), not the current one. Fake
model; temporary database and files folder."""

from helpers import check, finish, FILES_DIR  # must be the first import

import itertools
import types as pytypes
from datetime import datetime, timezone

import assistant.core as core_module

core_module.time.sleep = lambda s: None
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

j = app_module.core
OPENING = core_module.TOOL_NOTES_OPENING

FILES_DIR.mkdir(parents=True, exist_ok=True)
(FILES_DIR / "minutes.txt").write_text("Meeting on Monday. Migration done.", encoding="utf-8")

# Every stored message gets its own time, a minute apart (UTC).
_minutes = itertools.count()
j.memory.now = lambda: datetime(2026, 12, 6, 10, next(_minutes) % 60, tzinfo=timezone.utc).isoformat()

requests = []
rounds = []


def text(t):
    return pytypes.SimpleNamespace(function_calls=None, text=t)


def call(name, args):
    return pytypes.SimpleNamespace(
        function_calls=[pytypes.SimpleNamespace(name=name, args=args)], text=None
    )


def fake_stream(model, contents, config):
    requests.append(list(contents))
    for chunk in rounds.pop(0):
        yield chunk


j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content_stream=fake_stream))
j.model, j.fallback_model = "primary", "backup"


def new_chat():
    chat = j.memory.create_conversation()
    return chat["id"] if isinstance(chat, dict) else chat


def run(chat, message, chunks):
    rounds[:] = chunks
    requests.clear()
    return list(j.respond_stream(message, chat))[-1]


def note_texts(request):
    """(role, text) of every replayed tool note in one request."""
    return [(c.role, p.text) for c in request for p in c.parts if (p.text or "").startswith(OPENING)]


def function_responses(request):
    return [p.function_response.name for c in request for p in c.parts if p.function_response]


def local(minute):
    return core_module.notes_time(datetime(2026, 12, 6, 10, minute, tzinfo=timezone.utc).isoformat())


# ---- 1. a tool run in the current reply ----------------------------------------------------
chat = new_chat()
done = run(chat, "read minutes.txt", [[call("read_file", {"path": "minutes.txt"})], [text("Monday, Chief.")]])
second_round = requests[1]
check("1: this reply's read reaches the model as a structured function response",
      function_responses(second_round) == ["read_file"])
check("1: and not as a replayed note", note_texts(second_round) == [])
check("1: the reply's actions list the read",
      [a["tool"] for a in done["actions"] if a] == ["read_file"]
      and done["actions"][0]["status"] == "completed")
stored = j.memory.recent(1, conversation_id=chat)[-1]
check("1: the reply is stored with its tool notes and their time",
      "read_file(" in stored.get("tool_notes", "") and stored.get("tool_notes_at"))
reply_time = core_module.notes_time(stored["tool_notes_at"])

# ---- 2. a tool run in an earlier reply -----------------------------------------------------
done = run(chat, "what day again?", [[text("Monday.")]])
request = requests[0]
notes = note_texts(request)
check("2: the earlier read is replayed once, in the earlier model turn",
      len(notes) == 1 and notes[0][0] == "model")
note = notes[0][1]
check("2: the note keeps its opening", note.startswith(OPENING + ", "))
check("2: the note says it is from an earlier reply, with the time that reply was saved",
      f"from an earlier reply (saved {reply_time}), not the current one" in note and reply_time)
check("2: and that those tools ran during that reply, not now", "those tools ran during that reply, not now" in note)
check("2: the note comes before that reply's own text",
      [p.text for p in request[-2].parts][-1] == "Monday, Chief.")
check("2: the current user turn has no tool results",
      request[-1].role == "user" and not any((p.text or "").startswith(OPENING) or p.function_response
                                             for p in request[-1].parts))
check("2: no function responses in a request with no tool call yet", function_responses(request) == [])

# ---- 3. no tool now, the answer is in earlier context --------------------------------------
before = len(j.actions.recent(100))
done = run(chat, "did you read it just now?", [[text("No, Chief: that's from my earlier read.")]])
check("3: nothing ran: no actions in this reply", [a for a in done["actions"] if a] == [])
check("3: and no new action records", len(j.actions.recent(100)) == before)
request = requests[0]
check("3: the earlier file content reaches the model only inside a dated earlier note",
      function_responses(request) == []
      and all("Meeting on Monday" not in (p.text or "") or (p.text or "").startswith(OPENING)
              for c in request for p in c.parts)
      and any("an earlier reply (" in t for _, t in note_texts(request)))
check("3: the reply without tools is stored without notes",
      "tool_notes" not in j.memory.recent(1, conversation_id=chat)[-1])

# ---- 4. information supplied by the user ---------------------------------------------------
chat4 = new_chat()
run(chat4, "Notes: Meeting on Monday. Migration done.", [[text("Got it.")]])
done = run(chat4, "when is the meeting?", [[text("Monday, from your message.")]])
request = requests[0]
check("4: the user's words reach the model as a user turn only",
      [c.role for c in request if any("Meeting on Monday" in (p.text or "") for p in c.parts)] == ["user"])
check("4: no tool notes, no EXTERNAL marks, no function responses",
      note_texts(request) == [] and function_responses(request) == []
      and not any("EXTERNAL" in (p.text or "") for c in request for p in c.parts))
check("4: and no actions", [a for a in done["actions"] if a] == [])

# ---- 5. several tools across different replies ---------------------------------------------
chat5 = new_chat()
run(chat5, "find the minutes", [[call("search_files", {"query": "Monday"})], [text("Found minutes.txt.")]])
first_time = core_module.notes_time(j.memory.recent(1, conversation_id=chat5)[-1]["tool_notes_at"])
run(chat5, "read them", [[call("read_file", {"path": "minutes.txt"})], [text("Read them.")]])
second_time = core_module.notes_time(j.memory.recent(1, conversation_id=chat5)[-1]["tool_notes_at"])
run(chat5, "summary?", [[text("Monday; migration done.")]])
notes = note_texts(requests[0])
check("5: each earlier reply's tools are replayed in its own model turn, in order",
      [role for role, _ in notes] == ["model", "model"]
      and "search_files(" in notes[0][1] and "read_file(" in notes[1][1])
check("5: each with its own reply's time",
      first_time != second_time
      and f"(saved {first_time})" in notes[0][1] and f"(saved {second_time})" in notes[1][1])
for n in range(core_module.TOOL_NOTES_REPLIES):
    run(chat5, f"time {n}?", [[call("get_current_time", {})], [text(f"Time {n}.")]])
run(chat5, "last", [[text("Done.")]])
notes = note_texts(requests[0])
check("5: only the latest replies' notes are sent, all marked earlier",
      len(notes) == core_module.TOOL_NOTES_REPLIES and all("an earlier reply" in t for _, t in notes))

# ---- 6. several tool steps in one reply, and continuing a task -----------------------------
chat6 = new_chat()
done = run(chat6, "time and files", [[call("get_current_time", {})], [call("list_files", {})], [text("Both done.")]])
third_round = requests[2]
check("6: every step of this reply reaches the model as a structured function response",
      function_responses(third_round) == ["get_current_time", "list_files"])
check("6: none of them as a replayed note", note_texts(third_round) == [])
check("6: the reply's actions list both steps",
      [a["tool"] for a in done["actions"] if a] == ["get_current_time", "list_files"])

done = run(chat6, "save a note", [[call("write_file", {"path": "prov/a.md", "content": "a"})], [text("Requested.")]])
pending = [a for a in done["actions"] if a and a["status"] == "pending"]
check("6: a write still waits for approval", len(pending) == 1)
j.approve_action(pending[0]["id"])
check("6: the approval note is stored as before",
      j.memory.recent(2, conversation_id=chat6)[0]["content"].startswith(f"[Action #{pending[0]['id']} was approved")
      or any(m["content"].startswith(f"[Action #{pending[0]['id']} was approved")
             for m in j.memory.recent(3, conversation_id=chat6)))
done = run(chat6, "continue", [[text("All saved, Chief.")]])
records = [p.text for c in requests[0] for p in c.parts if (p.text or "").startswith(core_module.TASK_RECORD_OPENING)]
check("6: continuing still shows the task record from the action log",
      len(records) == 1 and "VERIFIED" in records[0] and "write_file" in records[0])
check("6: the task record itself is unchanged (no earlier-reply label)", "an earlier reply" not in records[0])

# ---- 7. regressions and fallbacks ----------------------------------------------------------
for bad in (None, "", "yesterday", "2026-13-40T99:00", "2026-12-06T11:21:53", 12345):
    check(f"7: no time for {bad!r}", core_module.notes_time(bad) is None)
check("7: an aware time is shown in local time",
      core_module.notes_time("2026-12-06T11:21:53.27+00:00")
      == f"{datetime(2026, 12, 6, 11, 21, 53, tzinfo=timezone.utc).astimezone():%Y-%m-%d %H:%M}")
undated = core_module.replayed_notes('read_file({"path": "a.md"}) -> {"content": "x"}', {"read_file"})
check("7: without a time the note still says earlier reply, not the current one",
      undated.startswith(OPENING + ", from an earlier reply, not the current one")
      and "EXTERNAL read_file(" in undated and undated.endswith(core_module.TOOL_NOTES_END))
check("7: the opening is unchanged", OPENING == "[Tool results of this reply")
check("7: the reply guard still drops a copied note with the new header",
      core_module.guard_reply(undated + "Chief, done.") == "Chief, done.")
dated = core_module.replayed_notes("x() -> 1", set(), "2026-12-06T11:21:53+00:00")
check("7: ...and with a time", core_module.guard_reply(dated + "Ok.") == "Ok.")
prompt = core_module.SYSTEM_PROMPT
check("7: the prompt says only this reply's tool calls ran now",
      "Only tools you call in this reply ran now" in prompt
      and "never claim you ran a tool now" in prompt
      and "the user's words, say so" in prompt
      and "Asked to read or check again: call the tool." in prompt)
check("7: the prompt still explains the notes and forbids writing one",
      '"[Tool results of this' in prompt and "Never write one." in prompt)
plain = j.memory.recent(2, conversation_id=chat4)
check("7: messages without tool notes are returned as before",
      all(set(m) == {"role", "content"} for m in plain))

# A stored time that can be read but not shown in local time (outside the date range).
for edge in ("0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"):
    try:
        shown, error = core_module.notes_time(edge), None
    except Exception as e:
        shown, error = None, e
    check(f"7: no time (and no error) for {edge!r}" + (f" [raised {type(error).__name__}: {error}]" if error else ""),
          error is None and shown is None)

chat7 = new_chat()
run(chat7, "read minutes.txt", [[call("read_file", {"path": "minutes.txt"})], [text("Monday.")]])
with j.memory.connect() as db:
    changed = db.execute(
        "UPDATE messages SET created_at = ? WHERE conversation_id = ? AND role = 'assistant' AND tool_notes IS NOT NULL",
        ("0001-01-01T00:00:00+01:00", chat7),
    ).rowcount
check("7: exactly one stored reply was given an unusable time", changed == 1)
try:
    done, error = run(chat7, "and now?", [[text("Still Monday.")]]), None
except Exception as e:
    done, error = None, e
check("7: a stored reply with an unusable time doesn't break the next message"
      + (f" [raised {type(error).__name__}: {error}]" if error else ""),
      error is None and "Still Monday" in (done or {}).get("reply", ""))
notes = note_texts(requests[0]) if requests else []
check("7: its notes are replayed without a time, still marked earlier",
      len(notes) == 1 and notes[0][1].startswith(OPENING + ", from an earlier reply, not the current one"))
check("7: and the user's message is saved",
      j.memory.recent(2, conversation_id=chat7)[0]["content"] == "and now?")

# ---- 8. a reply cut off after a tool ran ---------------------------------------------------
def broken():
    """A model request that fails before any piece of an answer arrives."""
    raise RuntimeError("model failed")
    yield  # noqa: unreachable; makes this a generator

chat8 = new_chat()
done = run(chat8, "read minutes.txt", [[call("read_file", {"path": "minutes.txt"})], broken(), broken()])
check("8: the model failed after the read: a progress reply says so",
      done["is_status"] and done["reply"].startswith("I was interrupted because of an error")
      and [a["status"] for a in done["actions"] if a] == ["completed"])
stored = j.memory.recent(1, conversation_id=chat8)[-1]
check("8: it is stored with the read's tool notes and their time",
      stored["content"] == done["reply"] and "read_file(" in stored.get("tool_notes", "")
      and stored.get("tool_notes_at"))
cut_time = core_module.notes_time(stored.get("tool_notes_at"))
done = run(chat8, "what did you find?", [[text("Monday, from the earlier read.")]])
request = requests[0]
notes = note_texts(request)
check("8: the next message replays its notes once, in that reply's model turn, with the time it was saved",
      len(notes) == 1 and notes[0][0] == "model" and cut_time
      and f"from an earlier reply (saved {cut_time}), not the current one" in notes[0][1]
      and "read_file(" in notes[0][1])
check("8: followed by the progress reply itself (not dropped as a status message)",
      [p.text for p in request[-2].parts][-1].startswith("I was interrupted because of an error"))
check("8: and the earlier read is not presented as a current function response",
      function_responses(request) == [])

finish()
