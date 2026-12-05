"""The web page: renders with the assistant's name, and its JavaScript has no syntax errors."""

from helpers import check, finish, PROJECT_ROOT, TEMP_DIR  # must be the first import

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

app_html = client.get("/?app=desktop", base_url="http://127.0.0.1:5000").get_data(as_text=True)
check("the website keeps its normal scrollbar", 'class="desktop-app"' not in html)
check("the desktop app gets its app-only styles", '<html lang="en" class="desktop-app">' in app_html)
check("only the desktop app has the fullscreen button",
      'id="fullscreen-toggle"' in app_html and 'id="fullscreen-toggle"' not in html)
check("effects are loaded", "effects.css" in html and "effects.js" in html)
check("the page catches up when shown again", 'addEventListener("visibilitychange"' in html)

# A syntax error anywhere in the page script stops the whole interface
# (empty dashboard, frozen clock). Node.js can check it without a browser.
def inline_script(text):
    """The page's own script block (not the <script src=...> tags)."""
    start = text.index("<script>") + len("<script>")
    return text[start:text.index("</script>", start)]


script = inline_script(html)
script_file = TEMP_DIR / "page.js"
script_file.write_text(script, encoding="utf-8")

# Editors check the template file itself, before Flask fills it in, so
# template code inside the script shows up there as errors.
template = (PROJECT_ROOT / "templates" / "index.html").read_text(encoding="utf-8")
raw_script = inline_script(template)
check("script in the template file has no template code",
      "{{" not in raw_script and "{%" not in raw_script)

raw_file = TEMP_DIR / "page-raw.js"
raw_file.write_text(raw_script, encoding="utf-8")

node = shutil.which("node")

if node:
    for label, file in [("page JavaScript has no syntax errors", script_file),
                        ("template file's JavaScript has no syntax errors", raw_file),
                        ("effects script has no syntax errors", PROJECT_ROOT / "static" / "effects.js")]:
        result = subprocess.run([node, "--check", str(file)], capture_output=True, text=True)
        check(label, result.returncode == 0)
        if result.returncode != 0:
            print(result.stderr.strip()[-600:])
else:
    print("SKIP page JavaScript syntax check (Node.js not installed)")

finish()
