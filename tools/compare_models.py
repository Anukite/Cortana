"""
Compare Gemini models for Cortana: how fast each one starts answering
with her real instructions and tool list.

    .venv\\Scripts\\python tools\\compare_models.py
    .venv\\Scripts\\python tools\\compare_models.py --models gemini-3.5-flash-lite gemini-3.8-flash --runs 5

- Uses your GEMINI_API_KEY from .env, so every run uses some of your free
  daily quota (models x prompts x runs requests; 2 x 3 x 3 = 18 by default).
- Sends only the test messages below: no chat history and no memories.
- Never runs a tool. When a model asks for one, that counts as its first
  answer and the request ends there.
- Prints medians, not a verdict: which model to use is your choice
  (GEMINI_MODEL / GEMINI_FALLBACK_MODEL in .env); the free limits differ.
"""

import argparse
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

# Nothing on this PC is touched while the tool list is built.
os.environ["COMPUTER_CONTROL"] = "off"
os.environ["LOCAL_VOICE"] = "off"

from dotenv import load_dotenv  # noqa: E402

load_dotenv(PROJECT_ROOT / ".env")

import assistant.memory as memory_module  # noqa: E402

memory_module.DB_PATH = Path(tempfile.mkdtemp(prefix="cortana-compare-")) / "empty.db"

from google import genai  # noqa: E402
from google.genai import types  # noqa: E402

from assistant.core import SYSTEM_PROMPT, AssistantCore, current_time_line  # noqa: E402

PROMPTS = {
    "chat": "Reply with one short friendly sentence confirming you're online.",
    "question": "In two sentences: why is the sky blue?",
    "tool": "What time is it right now?",
}


def run_once(client, model, contents, config):
    """Seconds to the first text or tool call, total seconds, what came first."""
    start = time.perf_counter()
    first = None
    kind = "nothing"
    usage = None
    for chunk in client.models.generate_content_stream(model=model, contents=contents, config=config):
        usage = chunk.usage_metadata or usage
        for candidate in chunk.candidates or []:
            for part in (candidate.content.parts if candidate.content else None) or []:
                if part.function_call:
                    # Never run it: the answer is known, stop here.
                    return time.perf_counter() - start, time.perf_counter() - start, "tool call", usage
                if part.text and not part.thought and first is None:
                    first, kind = time.perf_counter() - start, "text"
    return first, time.perf_counter() - start, kind, usage


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    defaults = [m for m in (os.getenv("GEMINI_MODEL", "").strip(), os.getenv("GEMINI_FALLBACK_MODEL", "").strip()) if m]
    parser.add_argument("--models", nargs="+", default=defaults, help="models to compare (default: the two in .env)")
    parser.add_argument("--runs", type=int, default=3, help="requests per model and prompt (default 3)")
    parser.add_argument("--prompts", nargs="+", default=list(PROMPTS), choices=list(PROMPTS))
    args = parser.parse_args()

    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key or not args.models:
        sys.exit("Needs GEMINI_API_KEY and at least one model (GEMINI_MODEL in .env or --models).")

    client = genai.Client(api_key=key)
    tools = AssistantCore().tools
    config = types.GenerateContentConfig(
        system_instruction=(SYSTEM_PROMPT + "\n\nLONG-TERM MEMORY CONTEXT:\nNo core memories stored."
                            + "\n\nCURRENT TIME: " + current_time_line()),
        tools=tools,
        tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="AUTO")),
    )
    total = len(args.models) * len(args.prompts) * args.runs
    print(f"{total} requests: {', '.join(args.models)} x {', '.join(args.prompts)} x {args.runs}\n")
    print(f"{'model':<28} {'prompt':<9} {'first answer':>13} {'total':>8} {'tokens in':>10} {'thinking':>9}  first came")

    for model in args.models:
        for name in args.prompts:
            contents = [types.Content(role="user", parts=[types.Part.from_text(text=PROMPTS[name])])]
            firsts, totals, kinds, tokens_in, thinking = [], [], [], [], []
            for _ in range(args.runs):
                try:
                    first, whole, kind, usage = run_once(client, model, contents, config)
                except Exception as error:
                    print(f"{model:<28} {name:<9} FAILED: {type(error).__name__}: {str(error)[:120]}")
                    continue
                if first is not None:
                    firsts.append(first)
                totals.append(whole)
                kinds.append(kind)
                tokens_in.append(getattr(usage, "prompt_token_count", None) or 0)
                thinking.append(getattr(usage, "thoughts_token_count", None) or 0)
            if not totals:
                continue
            first_text = f"{statistics.median(firsts):.2f} s" if firsts else "-"
            print(f"{model:<28} {name:<9} {first_text:>13} {statistics.median(totals):>6.2f} s "
                  f"{int(statistics.median(tokens_in)):>10} {int(statistics.median(thinking)):>9}  "
                  f"{', '.join(sorted(set(kinds)))}")
    print("\nMedians of each group. Timings depend on Google's servers and your connection; "
          "run it again at another time before deciding.")


if __name__ == "__main__":
    main()
