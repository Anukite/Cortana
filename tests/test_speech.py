"""Gemini voices: female voices only, audio streams back, clear errors, protected endpoint."""

from helpers import check, finish  # must be the first import

import base64
import types as pytypes

import assistant.core as core_module

core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

core = app_module.core
client = app_module.app.test_client()
H = {"X-Assistant-Request": "1"}
BASE = "http://127.0.0.1:5000"

requests = []
behaviour = {"mode": "ok"}


def event(kind, data=None, delta_type="audio"):
    delta = pytypes.SimpleNamespace(type=delta_type, data=data)
    return pytypes.SimpleNamespace(event_type=kind, delta=delta)


def fake_create(**kwargs):
    requests.append(kwargs)
    if behaviour["mode"] == "fail":
        raise RuntimeError("model down")
    if behaviour["mode"] == "silent":
        return iter([event("interaction.created"), event("interaction.completed")])
    return iter([
        event("interaction.created"),
        event("step.start"),
        event("step.delta", base64.b64encode(b"\x01\x00\x02\x00").decode()),
        event("step.delta", "ignored", delta_type="text"),
        event("step.delta", b"\x03\x00"),
        event("step.stop"),
        event("interaction.completed"),
    ])


def speak(text="Hello Chief.", voice="Kore", headers=H):
    return client.post("/api/speak", json={"text": text, "voice": voice},
                       headers=headers, base_url=BASE)


# Without an API key (tests run without keys): no Gemini voices at all.
core.api_key, core.speech_client = "", None
html = client.get("/", base_url=BASE).get_data(as_text=True)
check("without an API key the page offers no Gemini voices", 'data-speech-voices=""' in html)
r = speak()
check("without an API key: clear error", r.status_code == 503 and "API key" in r.get_json()["error"])

check("only female voices are offered",
      set(core_module.SPEECH_VOICES) >= {"Kore", "Aoede", "Leda"}
      and not set(core_module.SPEECH_VOICES) & {"Puck", "Charon", "Fenrir", "Orus", "Enceladus"})

core.speech_client = pytypes.SimpleNamespace(interactions=pytypes.SimpleNamespace(create=fake_create))

html = client.get("/", base_url=BASE).get_data(as_text=True)
check("with speech available the page lists the voices", 'data-speech-voices="Kore:Firm,' in html)

r = speak("Hello Chief. All systems online.")
sent = requests[-1]
check("audio streams back as raw PCM", r.status_code == 200 and r.data == b"\x01\x00\x02\x00\x03\x00")
check("it says how to play it", r.mimetype == "audio/l16" and r.headers["X-Sample-Rate"] == "24000")
check("the chosen voice and Cortana's speaking style are used",
      sent["generation_config"] == {"speech_config": [{"voice": "Kore"}]}
      and sent["input"][0]["content"][0]["annotations"][0]["style"] == core_module.SPEECH_STYLE)
check("the text is read as given", sent["input"][0]["content"][0]["text"] == "Hello Chief. All systems online.")
check("streaming is used (she starts talking sooner)", sent["stream"] is True)

behaviour["mode"] = "fail"
r = speak()
check("model failure: error, so the page can use the browser's voice",
      r.status_code == 502 and "failed" in r.get_json()["error"])

behaviour["mode"] = "silent"
r = speak()
check("no audio back: error instead of an empty stream", r.status_code == 502)
behaviour["mode"] = "ok"

count = len(requests)
check("a male or unknown voice is refused", speak(voice="Puck").status_code == 400)
check("empty text is refused", speak(text="   ").status_code == 400)
check("too much text at once is refused",
      speak(text="x" * (app_module.MAX_SPEECH_CHARS + 1)).status_code == 400)
check("refused requests never reach Gemini", len(requests) == count)

check("request without the app header is blocked", speak(headers={}).status_code == 403)

check("nothing is stored on Google's side", all(req.get("store") is False for req in requests))
check("every request has a time limit", all(req.get("timeout") for req in requests))


# Daily limit (free keys get only a few speech requests per day).
class RateLimited(Exception):
    status_code = 429


limited = set()
real_create = fake_create


def limited_create(**kwargs):
    if kwargs["model"] in limited:
        requests.append(kwargs)
        raise RateLimited("Rate limit exceeded (limit: 10 requests per day on Free Tier). "
                          "Please retry in 2h30m0s.")
    return real_create(**kwargs)


core.speech_client.interactions.create = limited_create
core.speech_resting_until.clear()
primary, lite = core.speech_models

limited.add(primary)
r = speak()
check("main model at its limit: the lite model speaks instead",
      r.status_code == 200 and requests[-1]["model"] == lite)

count = len(requests)
r = speak()
check("a model at its limit isn't asked again", r.status_code == 200
      and [req["model"] for req in requests[count:]] == [lite])

limited.add(lite)
r = speak()
retry = r.get_json().get("retry_after", 0)
check("both at their limit: 'limit reached' with the time until reset",
      r.status_code == 429 and 2 * 3600 < retry <= 2.5 * 3600)

count = len(requests)
r = speak()
check("after that, Google isn't asked at all until the reset",
      r.status_code == 429 and len(requests) == count)

check("the limit shows in the activity log",
      any("limit" in str(item).lower() for item in app_module.activity.recent()))

check("reading the reset time from Gemini's message",
      core_module.retry_after_seconds(Exception("Please retry in 23h16m25s")) == 23 * 3600 + 16 * 60 + 25)
check("no time in the message: try again in an hour",
      core_module.retry_after_seconds(Exception("quota exceeded")) == 3600)

finish()
