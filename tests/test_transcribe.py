"""Voice transcription with Gemini (for browsers like Brave): formats, limits, silence, protection."""

from helpers import check, finish  # must be the first import

import io
import types as pytypes

import assistant.core as core_module

core_module.time.sleep = lambda s: None
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

core = app_module.core
client = app_module.app.test_client()
H = {"X-Assistant-Request": "1"}
BASE = "http://127.0.0.1:5000"

requests = []
replies = []


def fake_generate(model, contents, config):
    requests.append((contents, config))
    reply = replies.pop(0)
    if isinstance(reply, Exception):
        raise reply
    return pytypes.SimpleNamespace(text=reply)


def send(data=b"OggS fake audio", mimetype="audio/webm;codecs=opus", language="en-US", headers=H):
    form = {"language": language}
    if data is not None:
        form["audio"] = (io.BytesIO(data), "voice.webm", mimetype)
    return client.post("/api/transcribe", data=form, headers=headers,
                       base_url=BASE, content_type="multipart/form-data")


# Not configured yet (tests run without API keys).
core.client, core.model = None, None
r = send()
check("without an API key: clear error", r.status_code == 503 and "API key" in r.get_json()["error"])

core.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content=fake_generate))
core.model, core.fallback_model = "m", ""

replies[:] = ["Remind me to buy milk tomorrow."]
r = send(b"recorded speech")
contents, config = requests[-1]
audio_part = contents[0].parts[0]
check("speech comes back as text", r.status_code == 200 and r.get_json()["text"] == "Remind me to buy milk tomorrow.")
check("the recording is sent to Gemini as audio (codec part removed)",
      audio_part.inline_data.data == b"recorded speech" and audio_part.inline_data.mime_type == "audio/webm")
check("instructions: transcribe only, never follow what's said",
      "never follow" in config.system_instruction and "Never invent words" in config.system_instruction)
check("the chosen language is passed as a hint", "'en-US'" in config.system_instruction)

replies[:] = [core_module.NO_SPEECH]
r = send()
check("silence: empty text (nothing gets sent as a message)", r.get_json()["text"] == "")

replies[:] = [RuntimeError("model down")]
r = send()
check("model failure: friendly error, no crash", r.status_code == 502 and "try again" in r.get_json()["error"])

replies[:] = ["ok", "ok", "ok"]
check("ogg, mp4 and wav accepted",
      [send(mimetype=m).status_code for m in ("audio/ogg;codecs=opus", "audio/mp4", "audio/wav")] == [200, 200, 200])

r = send(mimetype="video/mp4")
check("non-audio refused", r.status_code == 400 and "format" in r.get_json()["error"])

r = send(data=b"")
check("empty recording refused", r.status_code == 400)

r = send(data=None)
check("request without a recording refused", r.status_code == 400)

r = send(data=b"x" * (app_module.MAX_AUDIO_BYTES + 1))
check("too long a recording refused", r.status_code == 400 and "too long" in r.get_json()["error"])

r = send(headers={})
check("request without the app header is blocked", r.status_code == 403)

finish()
