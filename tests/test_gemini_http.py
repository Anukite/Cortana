"""The real Gemini SDK and HTTP library against a fake Gemini server on
this PC (127.0.0.1): one HTTP request per attempt (the SDK never retries
on its own), the server-side time limit header, and a slow stream that is
given up really is closed. No request leaves this PC."""

from helpers import check, finish  # must be the first import

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import assistant.core as core_module

core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

j = app_module.core

seen = []          # (model, X-Server-Timeout header) per HTTP request
plan = {}          # model -> "ok" | "503" | "slow"
gone = []          # slow streams whose client hung up
SLOW_SECONDS = 3.0


def answer(text):
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}]}


class FakeGemini(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        model = self.path.split("/models/")[1].split(":")[0]
        seen.append((model, self.headers.get("X-Server-Timeout")))
        behaviour = plan.get(model, "ok")

        if behaviour == "503":
            body = json.dumps({"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}}).encode()
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.flush()
        try:
            if behaviour == "slow":
                # Say nothing for a while, then try to keep talking: by then
                # the client should have hung up.
                end = time.monotonic() + SLOW_SECONDS
                while time.monotonic() < end:
                    time.sleep(0.05)
                for _ in range(20):
                    self.wfile.write(b"data: " + json.dumps(answer("late ")).encode() + b"\r\n\r\n")
                    self.wfile.flush()
                    time.sleep(0.05)
                return
            for piece in ("Hello ", "from ", model + "."):
                self.wfile.write(b"data: " + json.dumps(answer(piece)).encode() + b"\r\n\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            gone.append(model)


server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGemini)
threading.Thread(target=server.serve_forever, daemon=True).start()
base_url = f"http://127.0.0.1:{server.server_address[1]}/"

# The real client, pointed at the fake server, with a 1 s HTTP wait limit.
j.client = core_module.make_chat_client("test-key-not-real", base_url=base_url, timeout_seconds=1.0)
j.model, j.fallback_model = "primary", "backup"
j.model_resting_until.clear()


def ask():
    events = list(j.respond_stream("hi", None))
    return events[-1]


def helpers_alive():
    return [t for t in threading.enumerate() if t.name == "gemini-stream" and t.is_alive()]


# --- an ordinary streamed answer through the real SDK
done = ask()
check("a real streamed answer arrives", done["reply"] == "Hello from primary." and not done["is_status"])
check("one HTTP request, with the 120 s server limit", seen == [("primary", "120")])

# --- overloaded: exactly one HTTP request per attempt of ours
seen.clear()
plan.update(primary="503", backup="503")
real_sleep = core_module.time.sleep
core_module.time.sleep = lambda s: None
done = ask()
core_module.time.sleep = real_sleep
check("503s: 3 requests to the main model, 1 to the fallback, nothing more (no SDK retries)",
      [m for m, _ in seen] == ["primary", "primary", "primary", "backup"])
check("and a clear failure message", done["reply"] == core_module.REQUEST_FAILED_REPLY)

# --- a slow first answer: given up in time, and the connection is closed
seen.clear()
plan.update(primary="slow", backup="ok")
j.request_timeout = 0.4
started = time.monotonic()
done = ask()
took = time.monotonic() - started
check("a silent model is given up after the request limit; the fallback answers",
      done["reply"] == "Hello from backup." and took < 1.5 and [m for m, _ in seen] == ["primary", "backup"])
end = time.monotonic() + 3
while helpers_alive() and time.monotonic() < end:
    time.sleep(0.05)
check("the helper waiting on the silent connection finishes (HTTP read limit)", not helpers_alive())
end = time.monotonic() + SLOW_SECONDS + 3
while "primary" not in gone and time.monotonic() < end:
    time.sleep(0.05)
check("the abandoned HTTP connection was really closed", "primary" in gone)

server.shutdown()
finish()
