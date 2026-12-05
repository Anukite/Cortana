"""
The local voice: Kokoro running on this PC (no internet, no daily limit).

Kokoro needs its own Python 3.13 environment (.voice-venv) because its
engine isn't available for the Python the app runs on. This module starts
voice_helper.py there when it's first needed and talks to it over pipes;
the helper ends by itself when the app closes. Set up with
setup_local_voice.ps1; without that, the local voice simply isn't offered.
"""

import json
import os
import struct
import subprocess
import sys
import threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Name shown in the app -> Kokoro's voice id, and a short description.
LOCAL_VOICES = {"Heart": "af_heart"}
LOCAL_VOICE_STYLES = {"Heart": "Warm"}

LOCAL_SAMPLE_RATE = 24000   # same as Gemini's voices, so the page plays both alike

VOICE_PYTHON = PROJECT_ROOT / ".voice-venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
HELPER = PROJECT_ROOT / "voice_helper.py"
MODEL = PROJECT_ROOT / "voice_models" / "kokoro-v1.0.onnx"
VOICES = PROJECT_ROOT / "voice_models" / "voices-v1.0.bin"


class LocalVoiceError(RuntimeError):
    pass


class LocalVoice:
    def __init__(self, command=None):
        # command: how to start the helper (tests give a fake one).
        self.command = command
        self.process = None
        self.lock = threading.Lock()

    def _default_command(self):
        return [str(VOICE_PYTHON), str(HELPER), str(MODEL), str(VOICES)]

    def available(self):
        """Set up (setup_local_voice.ps1) and not switched off (LOCAL_VOICE=off)."""
        if os.environ.get("LOCAL_VOICE", "").strip().lower() == "off":
            return False
        if self.command:
            return True
        return all(path.is_file() for path in (VOICE_PYTHON, HELPER, MODEL, VOICES))

    # ---- the helper process ----

    def _read_frame(self):
        header = self.process.stdout.read(5)
        if len(header) < 5:
            raise LocalVoiceError("the voice helper stopped")
        kind = header[:1]
        (length,) = struct.unpack("<I", header[1:])
        data = self.process.stdout.read(length) if length else b""
        if len(data) < length:
            raise LocalVoiceError("the voice helper stopped")
        return kind, data

    def _start(self):
        """Starts the helper and waits until its model is loaded."""
        if self.process and self.process.poll() is None:
            return
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.process = subprocess.Popen(
            self.command or self._default_command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(PROJECT_ROOT),
            creationflags=flags,
        )
        threading.Thread(target=self._pass_on_messages, args=(self.process,), daemon=True).start()
        kind, data = self._read_frame()
        if kind != b"R":
            self._stop()
            raise LocalVoiceError(f"the voice helper didn't start ({data[:200]!r})")

    def _pass_on_messages(self, process):
        """The helper's messages and errors go to the app's log."""
        for line in process.stderr:
            text = line.decode("utf-8", "replace").rstrip()
            if text:
                print(f"[voice] {text}", file=sys.stderr)

    def _stop(self):
        if self.process:
            try:
                self.process.kill()
            except Exception:
                pass
        self.process = None

    def warm_up(self):
        """Loads the voice in the background, so the first reply is quick."""
        if not self.available():
            return

        def run():
            try:
                with self.lock:
                    self._start()
            except Exception as error:
                print(f"Local voice couldn't start: {error}", file=sys.stderr)

        threading.Thread(target=run, daemon=True).start()

    # ---- speaking ----

    def speak_stream(self, text, voice):
        """
        Yields the audio (16-bit mono PCM, 24 kHz) sentence by sentence.
        One request at a time; if the listener stops early, the rest of
        that request is read and dropped so the next one starts clean.
        """
        if voice not in LOCAL_VOICES:
            raise LocalVoiceError(f"unknown local voice {voice!r}")

        with self.lock:
            try:
                self._start()
                request = json.dumps({"text": text, "voice": LOCAL_VOICES[voice]}) + "\n"
                self.process.stdin.write(request.encode("utf-8"))
                self.process.stdin.flush()
            except (OSError, LocalVoiceError) as error:
                self._stop()
                raise LocalVoiceError(f"the voice helper isn't running ({error})") from error

            finished = False
            try:
                while True:
                    kind, data = self._read_frame()
                    if kind == b"A":
                        yield data
                    elif kind == b"E":
                        error_text = data.decode("utf-8", "replace")
                        # The helper still sends D after an error.
                        while self._read_frame()[0] != b"D":
                            pass
                        finished = True
                        raise LocalVoiceError(error_text)
                    elif kind == b"D":
                        finished = True
                        return
            except LocalVoiceError:
                if not finished:
                    self._stop()
                raise
            finally:
                if not finished and self.process:
                    # Stopped early (e.g. she was interrupted): drop the rest.
                    try:
                        while self._read_frame()[0] != b"D":
                            pass
                    except Exception:
                        self._stop()
