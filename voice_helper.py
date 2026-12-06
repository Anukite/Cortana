"""
Cortana's local voice (Kokoro). Runs in its own Python 3.13 environment
(.voice-venv), because Kokoro's engine (onnxruntime) isn't available for
the Python the app uses. The app starts it by itself (assistant/local_voice.py);
you don't run it directly. Set it up once with setup_local_voice.ps1.

Talks with the app over its own stdin/stdout, nothing else:

  in:  one JSON line per request: {"text": "...", "voice": "af_heart"}
  out: frames of  1 byte kind + 4 bytes length (little-endian) + data
       R  ready (model loaded)          A  audio: 16-bit mono PCM, 24 kHz
       D  done with this request        E  error message (UTF-8)

Each sentence is sent as soon as it's made, so she starts talking fast.

Before saying it is ready, it makes one short sentence in Heart's voice
and throws the audio away (warm_up): the model's first use is slower than
the rest, and that happens here, in the background, instead of in her
first spoken reply. If that fails, it sends E instead of R and stops, so
it never looks ready when it can't speak.
"""

import json
import re
import struct
import sys

SAMPLE_RATE = 24000
SPEED = 1.0

# The private sentence made before reporting ready (never sent anywhere).
WARM_UP_TEXT = "Hello."
WARM_UP_VOICE = "af_heart"

# A sentence ends at . ! ? … followed by a space, or at a line break.
_SENTENCE_END = re.compile(r"(?<=[.!?…])[\"')\]]*\s+|\n+")
_CLOSED = re.compile(r"[.!?…:;,][\"')\]]*$")

# Silence after a line (a paragraph, a heading, a quote's "— Author"), on
# top of the short pause she makes after every sentence anyway.
LINE_PAUSE_SECONDS = 0.3


def speech_parts(text):
    """
    The sentences to say, each with the extra pause after it. A line
    that doesn't end in punctuation ("— Albert Camus") gets a period, so
    her voice drops at its end instead of running into the next line.
    """
    parts = []
    for line in text.split("\n"):
        sentences = [s.strip() for s in _SENTENCE_END.split(line)]
        sentences = [s for s in sentences if s]
        for i, sentence in enumerate(sentences):
            last = i == len(sentences) - 1
            if last and not _CLOSED.search(sentence):
                sentence += "."
            parts.append([sentence, 0.0])
        if parts:
            parts[-1][1] = LINE_PAUSE_SECONDS
    if parts:
        parts[-1][1] = 0.0   # nothing follows the last one
    return [tuple(part) for part in parts]


def split_sentences(text):
    return [sentence for sentence, _ in speech_parts(text)]


def to_pcm16(samples):
    import numpy as np

    clipped = np.clip(samples, -1.0, 1.0)
    return (clipped * 32767).astype("<i2").tobytes()


def send(out, kind, data=b""):
    out.write(kind + struct.pack("<I", len(data)) + data)
    out.flush()


def language(voice):
    return "en-gb" if voice.startswith("b") else "en-us"


def warm_up(kokoro):
    """
    Makes one short sentence in Heart's voice, with the same settings as
    her speech, and drops the audio: the model's slow first use happens
    now instead of in her first reply. Raises if it can't speak.
    """
    audio, rate = kokoro.create(WARM_UP_TEXT, voice=WARM_UP_VOICE, speed=SPEED,
                                lang=language(WARM_UP_VOICE))
    if rate != SAMPLE_RATE:
        raise ValueError(f"unexpected sample rate {rate}")
    if not len(audio):
        raise ValueError("the warm-up sentence gave no audio")
    # The audio is not kept or sent: it goes out of scope here.


def main():
    model_path, voices_path = sys.argv[1], sys.argv[2]

    # Only frames may go to stdout; anything printed goes to the log.
    out = sys.stdout.buffer
    sys.stdout = sys.stderr

    from kokoro_onnx import Kokoro

    kokoro = Kokoro(model_path, voices_path)
    known = set(kokoro.get_voices())
    try:
        warm_up(kokoro)
    except Exception as error:
        # Not ready: say why (the app reports it and doesn't use the voice)
        # and stop, instead of sending R.
        message = f"warm-up failed: {type(error).__name__}: {error}"
        print(message, file=sys.stderr)
        send(out, b"E", message.encode("utf-8", "replace"))
        sys.exit(1)
    send(out, b"R")

    for line in sys.stdin:
        try:
            request = json.loads(line)
            text = str(request.get("text") or "")
            voice = str(request.get("voice") or "")
            if voice not in known:
                raise ValueError(f"unknown voice {voice!r}")
            lang = language(voice)
            for sentence, pause in speech_parts(text):
                audio, rate = kokoro.create(sentence, voice=voice, speed=SPEED, lang=lang)
                if rate != SAMPLE_RATE:
                    raise ValueError(f"unexpected sample rate {rate}")
                send(out, b"A", to_pcm16(audio) + b"\x00\x00" * int(pause * SAMPLE_RATE))
        except Exception as error:  # report it and keep serving
            send(out, b"E", f"{type(error).__name__}: {error}".encode("utf-8", "replace"))
        send(out, b"D")


if __name__ == "__main__":
    main()
