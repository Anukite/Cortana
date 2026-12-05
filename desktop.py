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
        base_url + "/?app=desktop",   # the page adds app-only styles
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


WINDOW_TITLE = "Cortana"
INSTANCE_LOCK = "Local\\Cortana.Assistant.Desktop.Instance"
WAIT_FOR_CLOSING_SECONDS = 15


def find_open_window(title):
    """The handle of a visible top-level window with exactly this title."""
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def check(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if buffer.value == title:
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(check, None)
    return found[0] if found else None


def become_the_only_instance(title):
    """
    One Cortana at a time. Returns True if this one should go on.

    - She's already open: bring her window to the front, return False.
    - The previous one is still closing: wait until it's fully gone (its
      server too), so this one never connects to a server about to stop.
    """
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lock = kernel32.CreateMutexW(None, False, INSTANCE_LOCK)
    if not lock:
        return True  # can't tell; just start

    WAIT_OBJECT_0, WAIT_ABANDONED = 0x0, 0x80
    if kernel32.WaitForSingleObject(lock, 0) in (WAIT_OBJECT_0, WAIT_ABANDONED):
        become_the_only_instance.lock = lock  # held until this app exits
        return True

    window = find_open_window(title)
    if window:
        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        if user32.IsIconic(window):
            user32.ShowWindow(window, SW_RESTORE)
        user32.SetForegroundWindow(window)
        return False

    # No window, but the lock is still held: it's closing. Wait for it.
    result = kernel32.WaitForSingleObject(lock, WAIT_FOR_CLOSING_SECONDS * 1000)
    if result in (WAIT_OBJECT_0, WAIT_ABANDONED):
        become_the_only_instance.lock = lock
    return True


def main():
    if sys.platform == "win32":
        if not become_the_only_instance(WINDOW_TITLE):
            return

        # Its own taskbar icon and group, instead of Python's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)

    log_to_file()

    import app as app_module

    if server_is_up(app_module.PORT):
        # e.g. run_windows.bat is running: use that server.
        print("Server already running; opening the window.")
    else:
        start_server(app_module)

    base_url = f"http://127.0.0.1:{app_module.PORT}"
    create_window(base_url, WINDOW_TITLE)

    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    webview.start(
        gui="edgechromium",
        private_mode=False,
        storage_path=str(STORAGE_DIR),
        icon=str(ICON) if ICON.is_file() else None,
    )

    # Window closed: stop right away, so the server doesn't linger for a
    # newly opened Cortana to connect to.
    print("Window closed; stopping.")
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
