"""
Says due reminders out loud, from the server itself: a soft chime, then
Heart's voice. It plays through Windows directly, so it works even when
her window is hidden or the page isn't open. Without the local voice it
only chimes, and the page reads the reminder with its own voice.
"""

import math
import struct
import sys
import threading

RATE = 24000


def announcement_text(fired, title=""):
    """What she says for reminders that just went off. title: how she
    addresses the user ("sir"), or empty."""
    def sentence(text):
        text = text.strip()
        return text if text[-1:] in ".!?" else text + "."

    on_time = [r["text"] for r in fired if not r["missed"]]
    missed = [r["text"] for r in fired if r["missed"]]
    to = f", {title}" if title else ""
    away = f"{title.capitalize()}, while I was away" if title else "While I was away"
    parts = []
    if len(on_time) == 1:
        parts.append(f"Reminder{to}: " + sentence(on_time[0]))
    elif on_time:
        parts.append(f"Reminders{to}: " + " ".join(sentence(t) for t in on_time))
    if len(missed) == 1:
        parts.append(f"{away}, you had a reminder: " + sentence(missed[0]))
    elif missed:
        parts.append(f"{away}, you had {len(missed)} reminders: "
                     + " ".join(sentence(t) for t in missed))
    return "\n".join(parts)


def chime(rate=RATE):
    """Two soft rising notes, then a short pause (16-bit mono PCM)."""
    samples = []
    for frequency in (880.0, 1318.5):
        length = int(rate * 0.22)
        for i in range(length):
            t = i / rate
            fade_in = min(1.0, i / (rate * 0.01))
            envelope = fade_in * math.exp(-t * 9)
            samples.append(0.22 * envelope * math.sin(2 * math.pi * frequency * t))
    samples.extend([0.0] * int(rate * 0.3))
    return struct.pack(f"<{len(samples)}h", *(int(s * 32767) for s in samples))


def wav(pcm, rate=RATE):
    """16-bit mono PCM wrapped as a .wav file."""
    return (
        b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
        + b"data" + struct.pack("<I", len(pcm)) + pcm
    )


def play_on_windows(wav_bytes):
    import winsound
    winsound.PlaySound(wav_bytes, winsound.SND_MEMORY)


class Announcer:

    def __init__(self, local_voice, play=None, title=""):
        self.local_voice = local_voice
        self.title = title  # how she addresses the user
        self.play = play or (play_on_windows if sys.platform == "win32" else None)
        self.lock = threading.Lock()  # one announcement at a time

    def will_speak(self):
        """True if due reminders are spoken here (with Heart's voice)."""
        return self.play is not None and self.local_voice.available()

    def announce(self, fired):
        if not self.play or not fired:
            return
        with self.lock:
            audio = chime()
            if self.local_voice.available():
                try:
                    audio += b"".join(self.local_voice.speak_stream(announcement_text(fired, self.title), "Heart"))
                except Exception as error:
                    print(f"Couldn't say the reminder: {error}", file=sys.stderr)
            try:
                self.play(wav(audio))
            except Exception as error:
                print(f"Couldn't play the reminder: {error}", file=sys.stderr)
