"""The local voice (Heart): talks to its helper correctly, recovers from
problems, and is served through /api/speak. Uses a fake helper, never the
real voice model."""

from helpers import check, finish, PROJECT_ROOT  # must be the first import

import os
import sys

import assistant.core as core_module

core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402
import voice_helper  # noqa: E402
from assistant.local_voice import LocalVoice, LocalVoiceError  # noqa: E402

FAKE = [sys.executable, str(PROJECT_ROOT / "tests" / "fake_voice_helper.py"), str(PROJECT_ROOT)]
SENTENCE_BYTES = 4800

# ---- splitting a reply into sentences (helper side) ----
check("sentences are split", voice_helper.split_sentences("Hi there. How are you? Fine!") ==
      ["Hi there.", "How are you?", "Fine!"])
check("numbers aren't cut", voice_helper.split_sentences("Python 3.15 is out.") == ["Python 3.15 is out."])
check("line breaks split too, and are closed", voice_helper.split_sentences("One\nTwo") == ["One.", "Two."])
check("empty text gives nothing", voice_helper.split_sentences("  ") == [])

# A quote, its author on the next line, then more: she must pause after
# the author instead of running on ("— Albert Camus Loud and clear").
camus = ('"In the depth of winter, I finally learned that within me there lay an '
         'invincible summer." — Albert Camus\nLoud and clear on this end. Did it work?')
parts = voice_helper.speech_parts(camus)
pause = voice_helper.LINE_PAUSE_SECONDS
check("the author is a sentence of its own", parts[1] == ("— Albert Camus.", pause))
check("the quote itself has the normal pause", parts[0][1] == 0.0)
check("the rest follows as usual", [p[0] for p in parts[2:]] == ["Loud and clear on this end.", "Did it work?"])
check("no extra pause at the very end", parts[-1][1] == 0.0)
check("closed lines aren't changed", voice_helper.speech_parts("Here's the list:\nMilk")[0][0] == "Here's the list:")

# ---- talking to the helper ----
os.environ["LOCAL_VOICE"] = ""
voice = LocalVoice(command=FAKE)
check("a configured voice is available", voice.available())

audio = b"".join(voice.speak_stream("One. Two. Three.", "Heart"))
check("audio for every sentence", len(audio) == 3 * SENTENCE_BYTES)

again = b"".join(voice.speak_stream("Once more.", "Heart"))
check("the helper keeps running between replies", len(again) == SENTENCE_BYTES)

# Interrupted after the first sentence: the next reply must still be clean.
stream = voice.speak_stream("A. B. C. D.", "Heart")
next(stream)
stream.close()
after = b"".join(voice.speak_stream("Clean start.", "Heart"))
check("an interrupted reply doesn't spill into the next", len(after) == SENTENCE_BYTES)

try:
    b"".join(voice.speak_stream("Please FAIL now.", "Heart"))
    check("a helper error is reported", False)
except LocalVoiceError as error:
    check("a helper error is reported", "fake failure" in str(error))
check("and the next reply still works", len(b"".join(voice.speak_stream("Ok.", "Heart"))) == SENTENCE_BYTES)

try:
    b"".join(voice.speak_stream("CRASH please.", "Heart"))
    check("a crashed helper is reported", False)
except LocalVoiceError:
    check("a crashed helper is reported", True)
check("it's restarted for the next reply", len(b"".join(voice.speak_stream("Back.", "Heart"))) == SENTENCE_BYTES)

try:
    next(voice.speak_stream("Hi.", "Zira"))
    check("unknown voices are refused", False)
except LocalVoiceError:
    check("unknown voices are refused", True)

os.environ["LOCAL_VOICE"] = "off"
check("LOCAL_VOICE=off switches it off", not voice.available())
os.environ["LOCAL_VOICE"] = ""

# ---- through the app ----
client = app_module.app.test_client()
BASE = "http://127.0.0.1:5000"
HEADERS = {"X-Assistant-Request": "1"}


def speak(text, voice_name="Heart"):
    return client.post("/api/speak", json={"text": text, "voice": voice_name},
                       headers=HEADERS, base_url=BASE)


app_module.local_voice = LocalVoice(command=FAKE)
html = client.get("/", base_url=BASE).get_data(as_text=True)
check("the page offers Heart", 'data-local-voices="Heart:Warm"' in html)

response = speak("Hello. I'm here.")
check("Heart speaks through /api/speak", response.status_code == 200)
check("as 24 kHz audio", response.headers.get("X-Sample-Rate") == "24000")
check("with all of it", len(response.get_data()) == 2 * SENTENCE_BYTES)

response = speak("Please FAIL now.")
check("a failure is a clear error (the page falls back)", response.status_code == 502)

app_module.local_voice = LocalVoice(command=["missing-voice-helper.exe"])
os.environ["LOCAL_VOICE"] = "off"
html = client.get("/", base_url=BASE).get_data(as_text=True)
check("not offered when it isn't set up", 'data-local-voices=""' in html)
check("and refused politely", speak("Hello.").status_code == 503)

finish()
