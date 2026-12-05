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
import json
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

    # These are Windows .NET parts, reachable only while the app runs
    # (pywebview loads them), so the editor can't see them: not an error.
    def hook():
        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionKind, CoreWebView2PermissionState  # pyright: ignore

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
        from System import Func, Type  # pyright: ignore  (.NET, see hook above)

        def run():
            hook()
            return None

        window.native.Invoke(Func[Type](run))

    window.events.loaded += on_loaded


WINDOW_SIZE = (1440, 900)
MIN_SIZE = (900, 600)
SETTINGS_FILE = STORAGE_DIR / "window.json"


def fit_window(work_area, want=WINDOW_SIZE, min_size=MIN_SIZE, share=0.92):
    """
    Where the window goes: centered in the screen's usable area (without
    the taskbar), and never bigger than most of it, so it can't open
    partly off-screen. work_area is (x, y, width, height).
    Returns (x, y, width, height, min_size).
    """
    left, top, area_width, area_height = work_area
    width = min(want[0], int(area_width * share))
    height = min(want[1], int(area_height * share))
    x = left + (area_width - width) // 2
    y = top + (area_height - height) // 2
    return x, y, width, height, (min(min_size[0], width), min(min_size[1], height))


def work_area_under_mouse():
    """The usable area of the screen the mouse is on (where you just
    clicked her icon), in the same pixels the window uses. None if unknown."""
    try:
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.windll.user32
        user32.SetProcessDPIAware()  # as the window does, so sizes match
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFO)]

        mouse = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(mouse))
        MONITOR_DEFAULTTONEAREST = 2
        monitor = user32.MonitorFromPoint(mouse, MONITOR_DEFAULTTONEAREST)
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        if not monitor or not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None

        scale = user32.GetDpiForSystem() / 96 or 1  # window sizes are unscaled
        work = info.rcWork
        return (round(work.left / scale), round(work.top / scale),
                round((work.right - work.left) / scale),
                round((work.bottom - work.top) / scale))
    except Exception as error:
        print(f"Couldn't measure the screen ({error}); using the default size.")
        return None


def load_settings():
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_settings(settings):
    try:
        STORAGE_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(settings), encoding="utf-8")
    except Exception as error:
        print(f"Couldn't save window settings: {error}")


class WindowControls:
    """What the page may ask of the window (window.pywebview.api)."""

    def __init__(self, fullscreen=False):
        self._window = None
        self._fullscreen = bool(fullscreen)

    def is_fullscreen(self):
        return self._fullscreen

    def toggle_fullscreen(self):
        """Borderless fullscreen and back. Remembered for next time."""
        self._window.toggle_fullscreen()
        self._fullscreen = not self._fullscreen
        save_settings({**load_settings(), "fullscreen": self._fullscreen})
        return self._fullscreen


def create_window(base_url, title):
    settings = load_settings()
    controls = WindowControls(settings.get("fullscreen", False))

    work_area = work_area_under_mouse() if sys.platform == "win32" else None
    if work_area:
        x, y, width, height, min_size = fit_window(work_area)
        place = dict(x=x, y=y, width=width, height=height, min_size=min_size)
    else:
        place = dict(width=WINDOW_SIZE[0], height=WINDOW_SIZE[1], min_size=MIN_SIZE)

    window = webview.create_window(
        title,
        base_url + "/?app=desktop",   # the page adds app-only styles
        js_api=controls,
        fullscreen=controls.is_fullscreen(),
        background_color="#050b13",
        text_select=True,
        **place,
    )
    controls._window = window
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
