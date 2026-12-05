"""
Cortana in the background (desktop app, Windows):

- an icon by the clock: click to open her; right-click for Open, Start
  with Windows and Quit. Closing her window only hides it there.
- a shortcut that works everywhere (Ctrl+Alt+C, or Win+Alt+C if another
  program has that one): brings her to the front and starts listening.
- reopening her (taskbar, Start menu) while she's hidden shows that same
  window instead of starting a second Cortana.
- Start with Windows (off unless you turn it on): she starts hidden by
  the clock when you log in, ready for the shortcut.
"""

import ctypes
import sys
import threading
from ctypes import wintypes
from pathlib import Path

_MOD_ALT, _MOD_CONTROL, _MOD_WIN, _MOD_NOREPEAT = 0x0001, 0x0002, 0x0008, 0x4000
_WM_HOTKEY = 0x0312

# Tried in order; the first one no other program uses is hers.
SHORTCUTS = [
    ("Ctrl+Alt+C", _MOD_CONTROL | _MOD_ALT, ord("C")),
    ("Win+Alt+C", _MOD_WIN | _MOD_ALT, ord("C")),
]

SHOW_SIGNAL = "Local\\Cortana.Assistant.Desktop.Show"

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "Cortana"
BACKGROUND_FLAG = "--background"


# ---- Start with Windows ----

def autostart_command(script):
    """How Windows should start her at login: hidden, without a console."""
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    if windowless.is_file():
        python = windowless
    return f'"{python}" "{script}" {BACKGROUND_FLAG}'


def autostart_is_on():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_VALUE)
            return True
    except OSError:
        return False


def set_autostart(on, script):
    """Adds or removes her from the programs Windows starts at login (for
    this user only; it's the same list as Task Manager's Startup apps)."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, autostart_command(script))
        else:
            try:
                winreg.DeleteValue(key, RUN_VALUE)
            except FileNotFoundError:
                pass


# ---- "show yourself" signal between two starts of the app ----

_kernel32 = ctypes.windll.kernel32 if sys.platform == "win32" else None


def _setup_kernel32():
    k = _kernel32
    k.CreateEventW.restype = ctypes.c_void_p
    k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenEventW.restype = ctypes.c_void_p
    k.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.SetEvent.argtypes = [ctypes.c_void_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]


if _kernel32:
    _setup_kernel32()


class ShowSignal:
    """The running Cortana listens; a second start asks it to show itself."""

    def __init__(self, on_signal, name=SHOW_SIGNAL):
        self.name = name
        self.handle = _kernel32.CreateEventW(None, False, False, name)
        self.on_signal = on_signal
        if self.handle:
            threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        INFINITE = 0xFFFFFFFF
        while self.handle:
            if _kernel32.WaitForSingleObject(self.handle, INFINITE) != 0:
                return
            if self.handle:
                try:
                    self.on_signal()
                except Exception as error:
                    print(f"Couldn't show the window: {error}", file=sys.stderr)

    def close(self):
        """Quitting: from now on a new start won't ask this one."""
        handle, self.handle = self.handle, None
        if handle:
            _kernel32.SetEvent(handle)  # wakes the listener so it ends
            _kernel32.CloseHandle(handle)


def ask_running_cortana_to_show(name=SHOW_SIGNAL):
    """True if a running Cortana got the message (this start can end)."""
    EVENT_MODIFY_STATE = 0x0002
    handle = _kernel32.OpenEventW(EVENT_MODIFY_STATE, False, name)
    if not handle:
        return False
    # This start was a click, so it may bring windows to the front; pass
    # that on, or Windows wouldn't let the running one come forward.
    ASFW_ANY = 0xFFFFFFFF
    ctypes.windll.user32.AllowSetForegroundWindow(wintypes.DWORD(ASFW_ANY))
    _kernel32.SetEvent(handle)
    _kernel32.CloseHandle(handle)
    return True


# ---- the shortcut ----

def listen_for_shortcut(on_press, shortcuts=SHORTCUTS):
    """The shortcut, pressed anywhere, calls on_press. Returns its label
    ("Ctrl+Alt+C"), or None if other programs use all of them."""
    registered = threading.Event()
    result = {"label": None}

    def run():
        user32 = ctypes.windll.user32
        for label, modifiers, key in shortcuts:
            if user32.RegisterHotKey(None, 1, modifiers | _MOD_NOREPEAT, key):
                result["label"] = label
                break
        registered.set()
        if not result["label"]:
            return
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if message.message == _WM_HOTKEY:
                threading.Thread(target=on_press, daemon=True).start()

    threading.Thread(target=run, daemon=True).start()
    registered.wait(5)
    return result["label"]


# ---- the icon by the clock ----

def add_tray_icon(icon_path, tooltip, shortcut, on_open, on_quit, autostart_on, on_autostart):
    """Creates the icon (call on the window's own thread). Returns it."""
    from System.Drawing import Icon  # pyright: ignore  (.NET, loaded by pywebview)
    from System.Windows.Forms import (  # pyright: ignore
        ContextMenuStrip, MouseButtons, NotifyIcon, ToolStripMenuItem, ToolStripSeparator,
    )

    tray = NotifyIcon()
    tray.Icon = Icon(str(icon_path))
    tray.Text = tooltip[:63]  # Windows' limit

    menu = ContextMenuStrip()
    open_item = ToolStripMenuItem(f"Open Cortana   ({shortcut})" if shortcut else "Open Cortana")
    open_item.Click += lambda sender, args: on_open()
    start_item = ToolStripMenuItem("Start with Windows")
    start_item.CheckOnClick = True
    start_item.Checked = autostart_on
    start_item.Click += lambda sender, args: on_autostart(bool(start_item.Checked))
    quit_item = ToolStripMenuItem("Quit Cortana")
    quit_item.Click += lambda sender, args: on_quit()
    menu.Items.Add(open_item)
    menu.Items.Add(start_item)
    menu.Items.Add(ToolStripSeparator())
    menu.Items.Add(quit_item)
    tray.ContextMenuStrip = menu

    def clicked(sender, args):
        if args.Button == MouseButtons.Left:
            on_open()

    tray.MouseClick += clicked
    tray.Visible = True
    return tray
