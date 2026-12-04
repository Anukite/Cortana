"""The web page: renders with the assistant's name, and its JavaScript has no syntax errors."""

from helpers import check, finish, TEMP_DIR  # must be the first import

import shutil
import subprocess

import assistant.core as core_module

core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402

client = app_module.app.test_client()
response = client.get("/", base_url="http://127.0.0.1:5000")
html = response.get_data(as_text=True)

check("page loads", response.status_code == 200)
check("page uses the assistant name", f"<title>{core_module.ASSISTANT_NAME} |" in html)
check("no leftover template tags", "{{" not in html and "{%" not in html)

# A syntax error anywhere in the page script stops the whole interface
# (empty dashboard, frozen clock). Node.js can check it without a browser.
script = html[html.index("<script>") + len("<script>"):html.rindex("</script>")]
script_file = TEMP_DIR / "page.js"
script_file.write_text(script, encoding="utf-8")

node = shutil.which("node")

if node:
    result = subprocess.run([node, "--check", str(script_file)], capture_output=True, text=True)
    check("page JavaScript has no syntax errors", result.returncode == 0)
    if result.returncode != 0:
        print(result.stderr.strip()[-600:])
else:
    print("SKIP page JavaScript syntax check (Node.js not installed)")

finish()
