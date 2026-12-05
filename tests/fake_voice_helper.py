"""A stand-in for voice_helper.py in tests: same frames, no Kokoro.

Each sentence becomes 0.1 s of a quiet tone (4800 bytes). Text with
"FAIL" gets an error frame; text with "CRASH" makes it exit mid-reply.
"""

import json
import struct
import sys

sys.path.insert(0, sys.argv[1])  # project root, for split_sentences
from voice_helper import split_sentences  # noqa: E402

out = sys.stdout.buffer


def send(kind, data=b""):
    out.write(kind + struct.pack("<I", len(data)) + data)
    out.flush()


send(b"R")
for line in sys.stdin:
    request = json.loads(line)
    text = request["text"]
    if "CRASH" in text:
        send(b"A", b"\x01\x00" * 2400)
        sys.exit(3)
    if "FAIL" in text or request["voice"] != "af_heart":
        send(b"E", b"ValueError: fake failure")
    else:
        for _ in split_sentences(text):
            send(b"A", b"\x01\x00" * 2400)
    send(b"D")
