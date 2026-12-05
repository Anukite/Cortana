"""
Cortana as a desktop app: the same local server and page, opened in a
window of its own (Edge's built-in engine, WebView2) instead of a
browser tab.

    .venv\\Scripts\\python desktop.py        (or double-click run_desktop.bat)

If the server is already running (run_windows.bat), the window just
connects to it; otherwise it starts the server itself and stops it when
the window closes. Nothing leaves this computer that didn't before: the
window only ever shows the local page.
"""

import ctypes
import os
import socket
import sys
import threading
import time
from pathlib import Path

import webview

PROJECT_ROOT = Path(__file__).resolve().parent
ICON = PROJECT_ROOT / "static" / "cortana.ico"

# Page data (voice choice, language, the boot screen) is kept here so it
# survives restarts. Separate from your browser's profile.
STORAGE_DIR = Path(os.environ.get("LOCALAPPDATA", PROJECT_ROOT)) / "Cortana" / "desktop"

APP_ID = "Cortana.Assistant.Desktop"


def server_is_up(port, timeout=0.3):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def start_server(app_module):
    """Runs the local server in the background (stops with the window)."""
    print(f"{app_module.ASSISTANT_NAME} files folder: {app_module.core.files.root}")
    thread = threading.Thread(
        target=lambda: app_module.app.run(
            host="127.0.0.1", port=app_module.PORT, debug=False, use_reloader=False
        ),
        daemon=True,
    )
    thread.start()

    deadline = time.time() + 20
    while not server_is_up(app_module.PORT):
        if time.time() > deadline:
            raise SystemExit("The local server didn't start. Run run_windows.bat to see why.")
        time.sleep(0.1)


def is_own_page(uri, base_url):
    """True only for the local page itself (not e.g. port 50000)."""
    return uri == base_url or uri.startswith(base_url + "/")


def allow_microphone_for(window, base_url):
    """Lets the page use the microphone without a prompt, but ONLY the
    local page itself. Any other site would be refused."""
    state = {"hooked": False}

    def hook():
        from Microsoft.Web.WebView2.Core import (
            CoreWebView2PermissionKind,
            CoreWebView2PermissionState,
        )

        def on_permission(sender, args):
            if args.PermissionKind != CoreWebView2PermissionKind.Microphone:
                return
            args.State = (
                CoreWebView2PermissionState.Allow
                if is_own_page(args.Uri, base_url)
                else CoreWebView2PermissionState.Deny
            )

        window.native.webview.CoreWebView2.PermissionRequested += on_permission

    def on_loaded():
        if state["hooked"]:
            return
        state["hooked"] = True
        # WebView2 may only be touched from the window's own thread.
        from System import Func, Type

        def run():
            hook()
            return None

        window.native.Invoke(Func[Type](run))

    window.events.loaded += on_loaded


def create_window(base_url, title):
    window = webview.create_window(
        title,
        base_url,
        width=1440,
        height=900,
        min_size=(900, 600),
        background_color="#050b13",
        text_select=True,
    )
    allow_microphone_for(window, base_url)
    return window


class _Tee:
    """Writes to the log file, and to the console too if there is one."""

    def __init__(self, log, console):
        self.log, self.console = log, console

    def write(self, text):
        self.log.write(text)
        if self.console is not None:
            try:
                self.console.write(text)
            except Exception:
                pass
        return len(text)

    def flush(self):
        self.log.flush()
        if self.console is not None:
            try:
                self.console.flush()
            except Exception:
                pass

    def isatty(self):
        return False


def log_to_file():
    """Server messages and errors always go to desktop.log (a fresh one
    each start), so problems can be looked up afterwards."""
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    log = open(STORAGE_DIR / "desktop.log", "w", encoding="utf-8", buffering=1)
    sys.stdout = _Tee(log, sys.stdout)
    sys.stderr = _Tee(log, sys.stderr)


def main():
    log_to_file()

    # Its own taskbar icon and group, instead of Python's.
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)

    import app as app_module

    if server_is_up(app_module.PORT):
        print("Server already running; opening the window.")
    else:
        start_server(app_module)

    base_url = f"http://127.0.0.1:{app_module.PORT}"
    create_window(base_url, app_module.ASSISTANT_NAME)

    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    webview.start(
        gui="edgechromium",
        private_mode=False,
        storage_path=str(STORAGE_DIR),
        icon=str(ICON) if ICON.is_file() else None,
    )


if __name__ == "__main__":
    main()
