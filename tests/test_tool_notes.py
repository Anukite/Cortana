"""Tool results stay available on the next turns (shortened, model only)."""

from helpers import check, finish  # must be the first import

import types as pytypes

import assistant.core as core_module

core_module.time.sleep = lambda s: None
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

j = app_module.core

# --- the summary itself
notes = core_module.tool_notes([
    ("search_media", {"query": "cats", "kind": "photo"},
     {"results": [{"id": f"pixabay-photo-{n}", "title": "cat " * 80} for n in range(20)]}),
])
check("the summary names the tool and its arguments", notes.startswith('search_media({"query": "cats"'))
check("ids are kept, also of later results", "pixabay-photo-0" in notes and "pixabay-photo-5" in notes)
check("long lists are cut", "(+" in notes and "more)" in notes)
check("long texts are cut", "cat cat" in notes and ("cat " * 80) not in notes)
check("a reply's notes are limited in size", len(notes) <= core_module.TOOL_NOTES_MAX_CHARS)

many = core_module.tool_notes([("list_files", {"path": ""}, {"files": ["a" * 150] * 8})] * 6)
check("several calls share the limit", len(many) <= core_module.TOOL_NOTES_MAX_CHARS + 10
      and many.count("list_files(") == 6)
check("no tools, no notes", core_module.tool_notes([]) is None)
check("empty values are left out", core_module._shorten({"a": None, "b": "", "c": 1}) == {"c": 1})

# --- a real turn with a fake model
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

chat = j.memory.create_conversation() if hasattr(j.memory, "create_conversation") else None
chat_id = chat["id"] if isinstance(chat, dict) else chat

rounds[:] = [[call("get_current_time", {})], [text("It's late, Chief.")]]
events = list(j.respond_stream("what time is it", chat_id))
check("the reply works as before", events[-1]["reply"] == "It's late, Chief.")

stored = j.memory.recent(2, conversation_id=events[-1]["conversation_id"])
check("the reply is stored with its tool notes",
      stored[-1]["content"] == "It's late, Chief." and "get_current_time(" in stored[-1].get("tool_notes", ""))
check("the user's message has none", "tool_notes" not in stored[0])

history = j.memory.history(limit=10, conversation_id=events[-1]["conversation_id"])
check("the chat history the page shows has no tool notes",
      all("tool_notes" not in m for m in history) and all("Tool results" not in m["content"] for m in history))

rounds[:] = [[text("Still late.")]]
requests.clear()
list(j.respond_stream("and now?", events[-1]["conversation_id"]))
sent = requests[0]
model_turns = [c for c in sent if c.role == "model"]
texts = [p.text for p in model_turns[-1].parts]
check("the next turn sends the earlier tool results to the model",
      texts[0].startswith("[Tool results of this reply") and "get_current_time(" in texts[0])
check("followed by the reply itself", texts[-1] == "It's late, Chief.")
check("turns still alternate", all(a.role != b.role for a, b in zip(sent, sent[1:])))

# Only the latest few replies bring their notes.
conversation = events[-1]["conversation_id"]
for n in range(core_module.TOOL_NOTES_REPLIES + 2):
    rounds[:] = [[call("get_current_time", {})], [text(f"Answer {n}.")]]
    list(j.respond_stream(f"question {n}", conversation))
rounds[:] = [[text("Done.")]]
requests.clear()
list(j.respond_stream("last one", conversation))
sent_notes = sum(1 for c in requests[0] for p in c.parts if (p.text or "").startswith("[Tool results"))
check("only the latest replies' notes are sent", sent_notes == core_module.TOOL_NOTES_REPLIES)

check("the system prompt explains the notes", "[Tool results of this" in core_module.SYSTEM_PROMPT)

finish()
