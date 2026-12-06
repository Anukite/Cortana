"""
A demo copy of the app with a FAKE model, for clicking through the
interface without using any API quota:

    .venv\\Scripts\\python tests\\demo_server.py

Then open http://127.0.0.1:5055. It uses a temporary database and files
folder (never your real ones), and "opening" a web page only prints it.

Messages the fake model understands:
- anything with "python"  -> web search with source links
- anything with "open"    -> open_url approval card
- anything with "note"    -> write_file approval card with a preview
- anything with "files"   -> lists the (temporary) files folder
- anything else           -> a plain reply

Gemini voices play a soft hum instead of speech (no quota used).
"""

from helpers import FILES_DIR  # must be the first import

import types as pytypes

from google.genai import types

import assistant.builtin_tools as builtin_tools
import assistant.core as core_module

PORT = 5055

builtin_tools.webbrowser.open = lambda url, new=0: print("WOULD OPEN", url) or True
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

app_module.ALLOWED_HOSTS.update({f"127.0.0.1:{PORT}", f"localhost:{PORT}"})
core = app_module.core

(FILES_DIR / "ideas.md").write_text("# Ideas\n- home server\n", encoding="utf-8")


def call(name, args):
    content = types.Content(
        role="model",
        parts=[types.Part.from_function_call(name=name, args=args)]
    )
    return pytypes.SimpleNamespace(
        function_calls=[pytypes.SimpleNamespace(name=name, args=args)],
        candidates=[pytypes.SimpleNamespace(content=content)],
        text=None
    )


def text(reply):
    return pytypes.SimpleNamespace(function_calls=None, text=reply)


def fake_generate(model, contents, config):

    # The web_search tool's own request (Gemini Google Search fallback).
    if config.tools and config.tools[0].google_search is not None:
        chunks = [
            types.GroundingChunk(web=types.GroundingChunkWeb(uri=url, title=title))
            for title, url in [
                ("python.org", "https://www.python.org/downloads/"),
                ("wikipedia.org", "https://en.wikipedia.org/wiki/Python_(programming_language)"),
            ]
        ]
        candidate = types.Candidate(
            content=types.Content(role="model", parts=[types.Part.from_text(text="Python 3.15 is the latest release.")]),
            grounding_metadata=types.GroundingMetadata(grounding_chunks=chunks)
        )
        return types.GenerateContentResponse(candidates=[candidate])

    # Voice transcription (Brave and other browsers without their own).
    if (config.system_instruction or "").startswith(core_module.TRANSCRIBE_PROMPT):
        return text("Show me my files")

    last = contents[-1].parts[-1]

    if last.function_response:
        name = last.function_response.name
        return text({
            "web_search": "Python 3.15 is the latest release, according to python.org.",
            "open_url": "I've asked to open that page. Approve the card below if you'd like.",
            "write_file": "Here's the note I'd save. Approve the card below and it's yours.",
            "list_files": "You've got an ideas.md in there. Want me to read it?",
            "read_file": "Got your file. (Demo mode: the fake model can't really read it.)",
        }.get(name, "Done."))

    message = (last.text or "").lower()

    # Files attached in the chat: open the first one.
    if "[attached files: " in message:
        first = last.text.split("[Attached files: ")[1].split(", ")[0].split(". Open")[0]
        return call("read_file", {"path": first})

    # A task going on by itself after its approval (the system's record).
    if message.startswith(core_module.TASK_RECORD_OPENING.lower()):
        return text("All done: the approved step is finished, so your request is complete.")

    if "python" in message:
        return call("web_search", {"query": "latest Python version"})
    if "open" in message:
        return call("open_url", {"url": "https://www.wikipedia.org"})
    if "note" in message:
        return call("write_file", {
            "path": "notes/shopping",
            "content": "# Shopping\n\n- milk\n- eggs\n- coffee (the good one)\n",
            "mode": "create"
        })
    if "files" in message:
        return call("list_files", {})

    return text("Demo mode: try 'python', 'open', 'note' or 'files'.")


def fake_stream(model, contents, config):
    """Streams a text reply a few words at a time, like the real model."""
    import time
    response = fake_generate(model, contents, config)
    if response.function_calls:
        yield response
        return
    words = response.text.split(" ")
    for i in range(0, len(words), 3):
        time.sleep(0.15)
        yield text(" ".join(words[i:i + 3]) + (" " if i + 3 < len(words) else ""))


core.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(
    generate_content=fake_generate, generate_content_stream=fake_stream))
core.model = "fake-demo-model"


def fake_speech(model, input, **kwargs):
    """Gemini voices in the demo: a soft hum, longer for longer text."""
    import math
    import struct
    import time

    seconds = min(6.0, 0.4 + len(input[0]["content"][0]["text"]) / 40)
    rate = core_module.SPEECH_SAMPLE_RATE
    samples = [int(6000 * math.sin(2 * math.pi * 220 * i / rate) * math.sin(math.pi * i / (seconds * rate)))
               for i in range(int(seconds * rate))]
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    for start in range(0, len(pcm), 9600):
        time.sleep(0.05)
        yield pytypes.SimpleNamespace(
            event_type="step.delta",
            delta=pytypes.SimpleNamespace(type="audio", data=pcm[start:start + 9600]))


core.speech_client = pytypes.SimpleNamespace(
    interactions=pytypes.SimpleNamespace(create=lambda **kw: fake_speech(**kw)))

print(f"Demo server with a fake model: http://127.0.0.1:{PORT}")
print(f"Temporary files folder: {FILES_DIR}")
app_module.app.run(host="127.0.0.1", port=PORT)
