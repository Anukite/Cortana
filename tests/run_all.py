"""
Run every test file and print a summary.

    .venv\\Scripts\\python tests\\run_all.py

Tests never use your API keys, database or files (see tests/helpers.py).
Exit code is 0 when everything passes, 1 otherwise.
Lines a test prints starting with "SKIP " are listed under its file and
counted as skip notices (one notice may cover several checks). They never
change the exit code.
"""

import subprocess
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent


def main():

    failed_files = []
    total_passed = total_failed = total_skipped = 0

    for test_file in sorted(TESTS_DIR.glob("test_*.py")):

        result = subprocess.run(
            [sys.executable, str(test_file)],
            cwd=TESTS_DIR.parent,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace"
        )

        lines = result.stdout.splitlines()
        passed = sum(line.startswith("PASS ") for line in lines)
        failures = [line for line in lines if line.startswith("FAIL ")]
        skips = [line for line in lines if line.startswith("SKIP ")]

        total_passed += passed
        total_failed += len(failures)
        total_skipped += len(skips)

        ok = result.returncode == 0 and not failures
        if not ok:
            tag = "FAIL"
        elif passed == 0 and skips:
            tag = "SKIP"
        else:
            tag = "OK  "
        notices = f", {len(skips)} skip notice{'' if len(skips) == 1 else 's'}" if skips else ""
        print(f"{tag}  {test_file.name}: {passed} passed{notices}")

        for line in skips:
            print(f"        {line}")

        if not ok:
            failed_files.append(test_file.name)

            for line in failures:
                print(f"        {line}")

            if result.returncode != 0 and not failures:
                # Crashed before finishing: show the end of the error.
                for line in result.stderr.strip().splitlines()[-8:]:
                    print(f"        {line}")

    print(f"\n{total_passed} checks passed, {total_failed} failed, "
          f"{total_skipped} skip notice{'' if total_skipped == 1 else 's'}", end="")
    print(f", {len(failed_files)} file(s) with problems" if failed_files else "")

    sys.exit(1 if failed_files else 0)


if __name__ == "__main__":
    main()
