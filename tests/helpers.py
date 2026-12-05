"""
Shared setup for the test scripts. Every test file imports this FIRST.

It makes sure tests never touch real things:
- API keys are blanked, so no request ever reaches Gemini or Tavily
  (tests replace the clients with fakes where they need a model).
- The database and the files folder point to a fresh temporary folder,
  so your real memories, chat history and files are never read or changed.
"""

import os
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Set before the app loads .env; load_dotenv never overrides these.
os.environ["GEMINI_API_KEY"] = ""
os.environ["TAVILY_API_KEY"] = ""
os.environ["PEXELS_API_KEY"] = ""
os.environ["PIXABAY_API_KEY"] = ""
os.environ["UNSPLASH_ACCESS_KEY"] = ""
# The real local voice (Kokoro) is never started; tests use a fake one.
os.environ["LOCAL_VOICE"] = "off"
# Nothing on this PC is controlled (no keys pressed, no apps opened,
# no shutdown); a dry stand-in records what would have happened.
os.environ["COMPUTER_CONTROL"] = "off"

TEMP_DIR = Path(tempfile.mkdtemp(prefix="assistant-test-"))
FILES_DIR = TEMP_DIR / "files"
os.environ["ASSISTANT_FILES_DIR"] = str(FILES_DIR)

import assistant.memory as _memory  # noqa: E402

_memory.DB_PATH = TEMP_DIR / "test.db"


_counts = {"passed": 0, "failed": 0}


def check(name, condition):
    if condition:
        _counts["passed"] += 1
        print(f"PASS {name}")
    else:
        _counts["failed"] += 1
        print(f"FAIL {name}")


def finish():
    passed, failed = _counts["passed"], _counts["failed"]
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
