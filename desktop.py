"""
Cortana as a desktop app: the same local server and page, opened in a
window of its own (Edge's built-in engine, WebView2) instead of a
browser tab.

    .venv\\Scripts\\python desktop.py        (or double-click run_desktop.bat)

If the server is already running (run_windows.bat), the window just
connects to it; otherwise it starts the server itself. Closing the window
hides her by the clock; Quit (her icon's menu) stops her and the server.
Ctrl+Alt+C brings her back and starts listening (desktop_background.py).
Nothing leaves this computer that didn't before: the window only ever
shows the local page.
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

import desktop_background as background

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
    app_module.start_background_jobs()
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


def create_window(base_url, title, hidden=False):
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
        hidden=hidden,
        **place,
    )
    controls._window = window
    allow_microphone_for(window, base_url)
    return window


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

    # She's running (maybe hidden by the clock): ask her to show herself.
    if background.ask_running_cortana_to_show():
        return False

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


def bring_to_front(hwnd_value):
    """Puts her window in front and gives it the keyboard. Windows doesn't
    let a program in the background take focus on its own, so for a moment
    this joins the input of the window that has it, which may hand it over."""
    user32 = ctypes.windll.user32
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    hwnd = ctypes.c_void_p(hwnd_value)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    if user32.SetForegroundWindow(hwnd) and user32.GetForegroundWindow() == hwnd_value:
        return

    front_thread = user32.GetWindowThreadProcessId(ctypes.c_void_p(user32.GetForegroundWindow()), None)
    own_thread = ctypes.windll.kernel32.GetCurrentThreadId()
    joined = front_thread and front_thread != own_thread and user32.AttachThreadInput(own_thread, front_thread, True)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if joined:
            user32.AttachThreadInput(own_thread, front_thread, False)


def page_controller(browser):
    """
    The WebView2 controller inside pywebview's WinForms control. Its
    IsVisible is what puts the page to sleep; the control keeps it private,
    and its own Visible flag doesn't reach it once the window is hidden.
    """
    from System.Reflection import BindingFlags  # pyright: ignore

    flags = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public
    kind = browser.GetType()
    while kind is not None:
        for field in kind.GetFields(flags):
            if field.FieldType.Name == "CoreWebView2Controller":
                return field.GetValue(browser)
        kind = kind.BaseType
    return None


class Background:
    """Icon by the clock, the shortcut, and closing to the icon instead of
    quitting (see desktop_background.py)."""

    def __init__(self, window, reminders=None):
        self.window = window
        self.reminders = reminders  # None if another process runs the server
        self.tray = None
        self.hwnd = None
        self.signal = None
        self.shortcut = None
        self.quitting = False

    def setup(self):
        """Runs once the window exists (webview.start calls it)."""
        if not self.window.events.before_show.wait(60):
            return
        from System import Func, Type  # pyright: ignore  (.NET, loaded by pywebview)

        self.shortcut = background.listen_for_shortcut(lambda: self.show(listen=True))
        if not self.shortcut:
            print("Other programs use all of Cortana's shortcuts; the shortcut is off.")

        def create():
            self.hwnd = self.window.native.Handle.ToInt64()
            self.tray = background.add_tray_icon(
                ICON,
                f"Cortana - {self.shortcut} to talk" if self.shortcut else "Cortana",
                self.shortcut,
                on_open=self.show, on_quit=self.quit,
                autostart_on=background.autostart_is_on(),
                on_autostart=self.set_autostart,
            )
            self.tray.BalloonTipClicked += lambda sender, args: self.show()
            # Windows shutting down or signing out: really close.
            from Microsoft.Win32 import SystemEvents  # pyright: ignore
            SystemEvents.SessionEnding += lambda sender, args: setattr(self, "quitting", True)
            return None

        try:
            self.window.native.Invoke(Func[Type](create))
        except Exception as error:
            print(f"No icon by the clock ({error}); closing the window quits.")
            return

        self.signal = background.ShowSignal(self.show)
        if self.reminders is not None:
            self.reminders.listeners.append(self.notify)

    def notify(self, fired):
        """A Windows notification for reminders that went off."""
        from System import Func, Type  # pyright: ignore
        from System.Windows.Forms import ToolTipIcon  # pyright: ignore

        title = "Reminder" if len(fired) == 1 else f"{len(fired)} reminders"
        if any(r["missed"] for r in fired):
            title += " (missed while Cortana was off)"
        text = "\n".join(r["text"] for r in fired)[:250]

        def show_it():
            if self.tray is not None:
                self.tray.ShowBalloonTip(10000, title, text, ToolTipIcon.Info)
            return None

        self.window.native.Invoke(Func[Type](show_it))
        # The page may be asleep while hidden (see set_page_visible); let it
        # pick the reminder up now, e.g. to read it aloud with its voice.
        try:
            self.window.evaluate_js("window.refreshReminders && refreshReminders()")
        except Exception as error:
            print(f"Couldn't wake the page for a reminder: {error}")

    def set_page_visible(self, visible):
        """
        Tells WebView2 whether the page can be seen. Hiding the window by
        the clock doesn't tell it on its own, so the page kept drawing its
        animations (about 13% CPU) for nobody. Hidden, the page sleeps like
        a background browser tab: animations and the particle canvas stop,
        polling slows, and everything resumes as it was when shown.
        """
        from System import Func, Type  # pyright: ignore  (.NET, loaded by pywebview)

        def apply():
            browser = getattr(self.window.native, "webview", None)
            if browser is not None:
                controller = page_controller(browser)
                if controller is not None:
                    controller.IsVisible = bool(visible)
                else:
                    print("Couldn't find the page's WebView2 controller; it keeps drawing while hidden.")
            return None

        try:
            self.window.native.Invoke(Func[Type](apply))
        except Exception as error:
            print(f"Couldn't tell the page it's {'shown' if visible else 'hidden'}: {error}")

    def hide(self):
        self.window.hide()
        self.set_page_visible(False)

    def on_closing(self):
        """Closing the window hides it by the clock (Quit is in the icon's menu)."""
        if self.quitting or self.tray is None:
            return None
        threading.Thread(target=self.hide, daemon=True).start()

        settings = load_settings()
        if not settings.get("tray_tip_shown"):
            save_settings({**settings, "tray_tip_shown": True})
            from System.Windows.Forms import ToolTipIcon  # pyright: ignore
            self.tray.ShowBalloonTip(
                6000, "Cortana is still here",
                (f"She's by the clock. Press {self.shortcut} to talk to her; "
                 if self.shortcut else "She's by the clock; ")
                + "right-click her icon to quit.",
                ToolTipIcon.Info,
            )
        return False  # don't close

    def show(self, listen=False):
        """Brings her window to the front; with listen, she starts listening."""
        self.set_page_visible(True)
        self.window.show()
        if self.hwnd:
            bring_to_front(self.hwnd)
        if listen:
            self.window.evaluate_js("window.cortanaSummoned && window.cortanaSummoned()")

    def set_autostart(self, on):
        try:
            background.set_autostart(on, PROJECT_ROOT / "desktop.py")
            print(f"Start with Windows: {'on' if on else 'off'}")
        except OSError as error:
            print(f"Couldn't change Start with Windows: {error}")

    def quit(self):
        self.quitting = True
        if self.signal:
            self.signal.close()
        if self.tray:
            self.tray.Visible = False
            self.tray.Dispose()
        threading.Thread(target=self.window.destroy, daemon=True).start()


def main():
    start_hidden = background.BACKGROUND_FLAG in sys.argv[1:]

    if sys.platform == "win32":
        if not become_the_only_instance(WINDOW_TITLE):
            return

        # Its own taskbar icon and group, instead of Python's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)

    from assistant.logs import setup_logging
    setup_logging()

    import app as app_module

    own_server = not server_is_up(app_module.PORT)
    if own_server:
        start_server(app_module)
    else:
        # e.g. run_windows.bat is running: use that server.
        print("Server already running; opening the window.")

    base_url = f"http://127.0.0.1:{app_module.PORT}"
    window = create_window(base_url, WINDOW_TITLE, hidden=start_hidden)

    extras = Background(window, reminders=app_module.core.reminders if own_server else None)
    window.events.closing += extras.on_closing

    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    webview.start(
        extras.setup if sys.platform == "win32" else None,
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
