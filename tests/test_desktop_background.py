"""Desktop app in the background: the reopen signal, the shortcut's backup
choice, and the Start with Windows command. Never touches the registry or
the real Cortana's signal."""

from helpers import check, finish  # must be the first import

import ctypes
import threading
import uuid

import desktop_background as background

# ---- reopening while she's hidden ----
name = f"Local\\Cortana.Test.{uuid.uuid4().hex}"
check("nothing to ask when she isn't running", not background.ask_running_cortana_to_show(name))

shown = threading.Event()
signal = background.ShowSignal(shown.set, name=name)
check("a running Cortana is asked to show herself", background.ask_running_cortana_to_show(name))
check("and she does", shown.wait(3))

signal.close()
check("after Quit, a new start doesn't ask the old one", not background.ask_running_cortana_to_show(name))

# ---- the shortcut: the next one is used when one is taken ----
user32 = ctypes.windll.user32
MOD_CONTROL, MOD_SHIFT, MOD_ALT = 0x2, 0x4, 0x1
VK_F9, VK_F10 = 0x78, 0x79
taken = MOD_CONTROL | MOD_SHIFT | MOD_ALT
holder = threading.Event()
release = threading.Event()


def hold_shortcut():
    user32.RegisterHotKey(None, 7, taken, VK_F9)
    holder.set()
    release.wait(10)
    user32.UnregisterHotKey(None, 7)


threading.Thread(target=hold_shortcut, daemon=True).start()
holder.wait(3)
label = background.listen_for_shortcut(lambda: None, [
    ("Test+F9", taken, VK_F9),
    ("Test+F10", taken, VK_F10),
])
release.set()
check("a taken shortcut is skipped for the backup", label == "Test+F10")

check("Cortana's own shortcut comes first", background.SHORTCUTS[0][0] == "Ctrl+Alt+C")

# ---- Start with Windows ----
command = background.autostart_command(r"C:\Cortana\desktop.py")
check("starts without a console window", "pythonw.exe" in command.lower())
check("starts hidden by the clock", command.endswith('"C:\\Cortana\\desktop.py" --background'))

finish()
