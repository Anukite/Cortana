"""The local voice (Heart): talks to its helper correctly, recovers from
problems, and is served through /api/speak. Uses a fake helper, never the
real voice model."""

from helpers import check, finish, PROJECT_ROOT, TEMP_DIR  # must be the first import

import json
import os
import struct
import subprocess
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
os.environ["LOCAL_VOICE"] = ""

# ---- the warm-up: the real voice_helper.py with a stand-in Kokoro ----
# A stand-in kokoro_onnx (and the bit of numpy the helper uses) on the
# helper's import path: it records every call in a log file and can be
# told to fail. The real model is never loaded.
STUBS = TEMP_DIR / "voice_stubs"
(STUBS / "kokoro_onnx").mkdir(parents=True, exist_ok=True)
(STUBS / "kokoro_onnx" / "__init__.py").write_text('''
import json, os, time

WARM_UP_LEVEL, SPEECH_LEVEL = 0.5, 0.25   # told apart in the audio


def note(*entry):
    with open(os.environ["FAKE_KOKORO_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps(entry) + "\\n")


class Kokoro:
    def __init__(self, model_path, voices_path):
        note("init", model_path, voices_path)
        self.calls = 0

    def get_voices(self):
        return ["af_heart", "bf_emma"]

    def create(self, text, voice, speed, lang):
        self.calls += 1
        note("create", text, voice, speed, lang)
        mode = os.environ.get("FAKE_KOKORO_WARM_UP", "ok") if self.calls == 1 else "ok"
        if mode == "fail":
            raise RuntimeError("fake engine broke")
        if mode == "slow":
            time.sleep(0.4)
        if mode == "empty":
            return [], 24000
        level = WARM_UP_LEVEL if self.calls == 1 else SPEECH_LEVEL
        return [level] * 240, (16000 if mode == "rate" else 24000)
''', encoding="utf-8")
(STUBS / "numpy.py").write_text('''
import struct


class _Samples(list):
    def __mul__(self, factor):
        return _Samples(x * factor for x in self)

    def astype(self, kind):
        return _Samples(int(x) for x in self)

    def tobytes(self):
        return struct.pack(f"<{len(self)}h", *self)


def clip(samples, low, high):
    return _Samples(min(high, max(low, x)) for x in samples)
''', encoding="utf-8")

LOG = TEMP_DIR / "fake_kokoro.log"
HELPER = [sys.executable, str(PROJECT_ROOT / "voice_helper.py"), "models/kokoro-v1.0.onnx", "models/voices-v1.0.bin"]
WARM_UP_PCM = struct.pack("<h", int(0.5 * 32767))
SPEECH_PCM = struct.pack("<h", int(0.25 * 32767))


def helper_env(mode="ok"):
    env = dict(os.environ, PYTHONPATH=str(STUBS), FAKE_KOKORO_LOG=str(LOG), FAKE_KOKORO_WARM_UP=mode)
    LOG.write_text("", encoding="utf-8")
    return env


def logged():
    return [json.loads(line) for line in LOG.read_text(encoding="utf-8").splitlines() if line.strip()]


def read_frame(process):
    header = process.stdout.read(5)
    if len(header) < 5:
        return None, b""
    (length,) = struct.unpack("<I", header[1:])
    return header[:1], process.stdout.read(length)


check("the warm-up uses Heart with her normal settings",
      voice_helper.WARM_UP_VOICE == "af_heart" == app_module.LOCAL_VOICES["Heart"]
      and voice_helper.SPEED == 1.0 and voice_helper.language(voice_helper.WARM_UP_VOICE) == "en-us")
check("the model and voices files are unchanged",
      LocalVoice()._default_command()[2:] == [str(PROJECT_ROOT / "voice_models" / "kokoro-v1.0.onnx"),
                                              str(PROJECT_ROOT / "voice_models" / "voices-v1.0.bin")])

process = subprocess.Popen(HELPER, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=helper_env("slow"))
try:
    kind, _ = read_frame(process)
    at_ready = logged()
    check("it says ready only after the warm-up sentence was made",
          kind == b"R" and [e[0] for e in at_ready] == ["init", "create"])
    check("the warm-up runs after the model and voices are loaded, with those files",
          at_ready[0] == ["init", "models/kokoro-v1.0.onnx", "models/voices-v1.0.bin"])
    check("the warm-up sentence is short and in Heart's voice, same speed and language as speech",
          at_ready[1] == ["create", voice_helper.WARM_UP_TEXT, "af_heart", 1.0, "en-us"]
          and len(voice_helper.WARM_UP_TEXT) <= 20)

    process.stdin.write((json.dumps({"text": "One. Two.", "voice": "af_heart"}) + "\n").encode())
    process.stdin.flush()
    frames = []
    while True:
        kind, data = read_frame(process)
        frames.append((kind, data))
        if kind in (b"D", None):
            break
    audio = b"".join(data for kind, data in frames if kind == b"A")
    check("the first real request works as before: one audio frame per sentence, then done",
          [k for k, _ in frames] == [b"A", b"A", b"D"] and len(audio) == 2 * 240 * 2)
    check("it holds only the requested speech, never the warm-up audio",
          audio == SPEECH_PCM * 480 and WARM_UP_PCM not in audio)
    after_first = logged()
    check("the request is made with the same voice settings as always",
          after_first[2:] == [["create", "One.", "af_heart", 1.0, "en-us"], ["create", "Two.", "af_heart", 1.0, "en-us"]])

    process.stdin.write((json.dumps({"text": "Cheerio.", "voice": "bf_emma"}) + "\n").encode())
    process.stdin.flush()
    while read_frame(process)[0] not in (b"D", None):
        pass
    calls = logged()
    check("later requests don't warm up again, and the model is loaded once",
          [e[0] for e in calls].count("init") == 1
          and [e for e in calls if e[1:2] == [voice_helper.WARM_UP_TEXT]] == [calls[1]]
          and calls[-1] == ["create", "Cheerio.", "bf_emma", 1.0, "en-gb"])
finally:
    process.stdin.close()
    process.wait(timeout=10)

for mode, reason in (("fail", "fake engine broke"), ("rate", "sample rate 16000"), ("empty", "no audio")):
    process = subprocess.Popen(HELPER, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env=helper_env(mode))
    try:
        out, err = process.communicate(timeout=20)  # it must end by itself: no waiting for input
    except subprocess.TimeoutExpired:
        process.kill()
        out, err = b"", b""
        check(f"({mode}) a failed warm-up ends the helper instead of waiting", False)
    kinds, position = [], 0
    while position + 5 <= len(out):
        (length,) = struct.unpack("<I", out[position + 1:position + 5])
        kinds.append((out[position:position + 1], out[position + 5:position + 5 + length]))
        position += 5 + length
    check(f"({mode}) a failed warm-up reports the error and never says ready",
          [k for k, _ in kinds] == [b"E"] and b"warm-up failed" in kinds[0][1] and reason.encode() in kinds[0][1])
    check(f"({mode}) it stops with an error code, and the reason goes to the log",
          process.returncode == 1 and b"warm-up failed" in err)
    check(f"({mode}) no audio came out", b"A" not in [k for k, _ in kinds])

# Through the app's own client (assistant/local_voice.py).
os.environ.update(PYTHONPATH=str(STUBS), FAKE_KOKORO_LOG=str(LOG), FAKE_KOKORO_WARM_UP="ok")
LOG.write_text("", encoding="utf-8")
voice = LocalVoice(command=HELPER)
voice.warm_up()
voice.warm_up()  # the page loads twice
audio = b"".join(voice.speak_stream("Hello there. Bye.", "Heart"))
calls = logged()
check("through the app: speech works after the warm-up", audio == SPEECH_PCM * 480)
check("and the helper started, loaded and warmed up only once",
      [e[0] for e in calls].count("init") == 1 and calls[1][1] == voice_helper.WARM_UP_TEXT
      and [e[1] for e in calls[2:]] == ["Hello there.", "Bye."])
voice._stop()

os.environ["FAKE_KOKORO_WARM_UP"] = "fail"
LOG.write_text("", encoding="utf-8")
voice = LocalVoice(command=HELPER)
try:
    b"".join(voice.speak_stream("Hello.", "Heart"))
    check("through the app: a failed warm-up is a clear error", False)
except LocalVoiceError as error:
    check("through the app: a failed warm-up is a clear error", "warm-up failed" in str(error)
          and "fake engine broke" in str(error))
check("and the helper isn't kept as if it were ready", voice.process is None)
app_module.local_voice = LocalVoice(command=HELPER)
response = speak("Hello.")
check("/api/speak answers 502, so the page uses the browser's voice", response.status_code == 502)
check("and sends no audio (an error message, nothing to play)",
      response.is_json and "error" in response.get_json() and WARM_UP_PCM not in response.get_data())
for name in ("PYTHONPATH", "FAKE_KOKORO_LOG", "FAKE_KOKORO_WARM_UP"):
    os.environ.pop(name, None)

finish()
