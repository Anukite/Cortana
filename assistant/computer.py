"""
Computer control: open apps and folders, media keys and volume, the
desktop wallpaper, locking the screen, sleep / restart / shut down.

What she may do is fixed here, never a free-form command:
- Apps: only the ones in the Windows Start menu (minus uninstallers,
  manuals and web links), started the way the Start menu starts them.
  Apps hidden on the Computer Control tab can't be opened by her.
- Folders: only a fixed list (her files folder, its downloads, and your
  Documents, Downloads, Pictures, Music, Videos and Desktop).
- Wallpaper: only photos from her downloads folder; the wallpaper you
  had before her first change is kept, so it can be put back.
- Sleep, restart and shut down need approval (see builtin_tools); a
  restart or shutdown waits 60 seconds and can still be cancelled.

The real Windows calls live in WindowsSystem. With COMPUTER_CONTROL=off
(the tests set it) or on another OS, DrySystem only records what would
have happened.
"""

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

# Windows virtual-key codes for the media keys.
MEDIA_KEYS = {
    "play_pause": 0xB3,
    "next": 0xB0,
    "previous": 0xB1,
    "stop": 0xB2,
    "volume_up": 0xAF,
    "volume_down": 0xAE,
    "mute": 0xAD,
}
VOLUME_STEP = 2          # each volume key press moves Windows' volume 2 points
MAX_STEPS = 25
POWER_ACTIONS = ("sleep", "restart", "shutdown")
POWER_DELAY_SECONDS = 60   # restart/shutdown: time to cancel
SLEEP_DELAY_SECONDS = 8    # so her reply can still be shown and spoken
WALLPAPER_TYPES = {".jpg", ".jpeg", ".png", ".bmp"}
APP_CACHE_SECONDS = 600

# Start menu entries that aren't apps you'd want to "open".
NOT_APPS = re.compile(
    r"\b(uninstall\w*|readme|read me|help|manual|manuals|documentation|release notes|"
    r"website|on the web|license|changelog)\b",
    re.IGNORECASE,
)

FOLDER_NAMES = ("files", "downloads", "documents", "my_downloads", "pictures", "music", "videos", "desktop")


class ComputerError(ValueError):
    """A problem to explain to the user (the message says what)."""


# -------------------------
# The real Windows calls
# -------------------------

class WindowsSystem:

    def list_start_apps(self):
        """[(name, app_id)] from the Start menu."""
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=30, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
        data = json.loads(out or "[]")
        if isinstance(data, dict):
            data = [data]
        return [(item.get("Name") or "", item.get("AppID") or "") for item in data]

    def launch_app(self, app_id):
        # The Start menu's own way of starting an app, for desktop and
        # Store apps alike. No shell is involved.
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])

    def open_folder(self, path, select=None):
        if select:
            # Explorer wants /select,"path" with quotes around the path
            # only (a list argument would quote the whole thing and it
            # opens Documents instead). Windows paths can't contain quotes.
            subprocess.Popen(f'explorer.exe /select,"{select}"')
        else:
            os.startfile(path)  # noqa: S606 - a folder from the fixed list

    def press_key(self, vk, times=1):
        import ctypes
        for _ in range(times):
            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)  # key up
            time.sleep(0.01)

    def get_wallpaper(self):
        import ctypes
        buffer = ctypes.create_unicode_buffer(520)
        ctypes.windll.user32.SystemParametersInfoW(0x0073, len(buffer), buffer, 0)
        return buffer.value

    def set_wallpaper(self, path):
        import ctypes
        # SPI_SETDESKWALLPAPER, saved to the profile and announced to Windows.
        if not ctypes.windll.user32.SystemParametersInfoW(20, 0, str(path), 3):
            raise ComputerError("Windows didn't accept that picture as wallpaper.")

    def lock(self):
        import ctypes
        if not ctypes.windll.user32.LockWorkStation():
            raise ComputerError("Windows didn't lock the screen.")

    def power(self, action):
        if action == "sleep":
            def sleep_now():
                import ctypes
                ctypes.windll.powrprof.SetSuspendState(False, False, False)
            threading.Timer(SLEEP_DELAY_SECONDS, sleep_now).start()
            return
        flag = "/r" if action == "restart" else "/s"
        word = "Restarting" if action == "restart" else "Shutting down"
        subprocess.run(
            ["shutdown", flag, "/t", str(POWER_DELAY_SECONDS),
             "/c", f"Cortana: {word} in {POWER_DELAY_SECONDS} seconds. Ask her to cancel, or run: shutdown /a"],
            capture_output=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def cancel_power(self):
        result = subprocess.run(
            ["shutdown", "/a"], capture_output=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.returncode == 0


class DrySystem:
    """Does nothing; records what would have happened (tests, other OS)."""

    def __init__(self, apps=None):
        self.apps = list(apps or [])
        self.calls = []
        self.wallpaper = "C:\\Windows\\Web\\Wallpaper\\Windows\\img0.jpg"
        self.power_pending = False

    def list_start_apps(self):
        return list(self.apps)

    def launch_app(self, app_id):
        self.calls.append(("launch", app_id))

    def open_folder(self, path, select=None):
        self.calls.append(("folder", str(path), select))

    def press_key(self, vk, times=1):
        self.calls.append(("key", vk, times))

    def get_wallpaper(self):
        return self.wallpaper

    def set_wallpaper(self, path):
        self.calls.append(("wallpaper", str(path)))
        self.wallpaper = str(path)

    def lock(self):
        self.calls.append(("lock",))

    def power(self, action):
        self.calls.append(("power", action))
        self.power_pending = action != "sleep"

    def cancel_power(self):
        self.calls.append(("cancel",))
        was, self.power_pending = self.power_pending, False
        return was


def default_system():
    if sys.platform == "win32" and os.getenv("COMPUTER_CONTROL", "on").lower() != "off":
        return WindowsSystem()
    return DrySystem()


# -------------------------
# Known folders
# -------------------------

def _windows_folder(csidl, fallback):
    if sys.platform == "win32":
        try:
            import ctypes
            buffer = ctypes.create_unicode_buffer(520)
            if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buffer) == 0 and buffer.value:
                return Path(buffer.value)
        except Exception:
            pass
    return Path.home() / fallback


# -------------------------
# Computer control
# -------------------------

class Computer:

    def __init__(self, files_root, media=None, settings_path=None, system=None):
        self.files_root = Path(files_root)
        self.media = media
        self.settings_path = Path(settings_path) if settings_path else None
        self.system = system or default_system()
        self._apps = None
        self._apps_time = 0
        self._lock = threading.Lock()

    # ---- settings (hidden apps, previous wallpaper) ----

    def _settings(self):
        if not self.settings_path:
            return {}
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_settings(self, settings):
        if self.settings_path:
            self.settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    def hidden_apps(self):
        return {name.lower() for name in self._settings().get("hidden_apps", [])}

    def set_app_hidden(self, name, hidden):
        app = self._find_listed(name)
        with self._lock:
            settings = self._settings()
            names = [n for n in settings.get("hidden_apps", []) if n.lower() != app["name"].lower()]
            if hidden:
                names.append(app["name"])
            settings["hidden_apps"] = sorted(names, key=str.lower)
            self._save_settings(settings)
        return {"name": app["name"], "hidden": bool(hidden)}

    # ---- apps ----

    def apps(self, refresh=False):
        """All Start menu apps: [{"name", "hidden"}], sorted by name."""
        with self._lock:
            if refresh or self._apps is None or time.time() - self._apps_time > APP_CACHE_SECONDS:
                found = {}
                for name, app_id in self.system.list_start_apps():
                    name = " ".join(str(name).split())
                    app_id = str(app_id).strip()
                    if not name or not app_id or NOT_APPS.search(name):
                        continue
                    if re.match(r"^[a-z]+://", app_id, re.IGNORECASE):
                        continue  # a web link, not an app
                    found.setdefault(name.lower(), {"name": name, "app_id": app_id})
                self._apps = sorted(found.values(), key=lambda a: a["name"].lower())
                self._apps_time = time.time()
            apps = list(self._apps)
        hidden = self.hidden_apps()
        return [{"name": a["name"], "app_id": a["app_id"], "hidden": a["name"].lower() in hidden} for a in apps]

    def _find_listed(self, name):
        wanted = " ".join(str(name or "").split()).lower()
        for app in self.apps():
            if app["name"].lower() == wanted:
                return app
        raise ComputerError(f"There's no app called '{name}' in the Start menu.")

    def find_app(self, name):
        """The best visible match for a spoken app name."""
        wanted = " ".join(str(name or "").split()).lower()
        if not wanted:
            raise ComputerError("Say which app to open.")
        visible = [a for a in self.apps() if not a["hidden"]]
        exact = [a for a in visible if a["name"].lower() == wanted]
        if exact:
            return exact[0]
        starts = [a for a in visible if a["name"].lower().startswith(wanted)]
        contains = starts or [a for a in visible if wanted in a["name"].lower()]
        if len(contains) == 1:
            return contains[0]
        if len(contains) > 1:
            names = ", ".join(a["name"] for a in contains[:8])
            raise ComputerError(f"More than one app matches '{name}': {names}. Which one?")
        close = difflib.get_close_matches(wanted, [a["name"].lower() for a in visible], n=3, cutoff=0.6)
        if close:
            names = ", ".join(a["name"] for a in visible if a["name"].lower() in close)
            raise ComputerError(f"No app called '{name}'. Did you mean: {names}?")
        if any(a["name"].lower() == wanted or wanted in a["name"].lower() for a in self.apps()):
            raise ComputerError(f"'{name}' is hidden on the Computer Control tab, so I can't open it.")
        raise ComputerError(f"There's no app called '{name}' in the Start menu.")

    def open_app(self, name):
        app = self.find_app(name)
        self.system.launch_app(app["app_id"])
        return {"opened": app["name"]}

    def search_apps(self, query="", limit=30):
        query = " ".join(str(query or "").split()).lower()
        visible = [a["name"] for a in self.apps() if not a["hidden"]]
        matches = [n for n in visible if query in n.lower()] if query else visible
        return {"apps": matches[:limit], "count": len(matches)}

    # ---- folders ----

    def folders(self):
        return {
            "files": self.files_root,
            "downloads": self.files_root / "downloads",
            "documents": _windows_folder(0x0005, "Documents"),
            "my_downloads": Path.home() / "Downloads",
            "pictures": _windows_folder(0x0027, "Pictures"),
            "music": _windows_folder(0x000D, "Music"),
            "videos": _windows_folder(0x000E, "Videos"),
            "desktop": _windows_folder(0x0010, "Desktop"),
        }

    def open_folder(self, which):
        folders = self.folders()
        if which not in folders:
            raise ComputerError("Folder must be one of: " + ", ".join(FOLDER_NAMES) + ".")
        path = folders[which]
        if which in ("files", "downloads"):
            path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            raise ComputerError(f"The {which} folder doesn't exist on this PC.")
        self.system.open_folder(path)
        return {"opened": str(path)}

    def show_download(self, name):
        path = self._download(name)
        self.system.open_folder(path.parent, select=str(path))
        return {"shown": path.name}

    # ---- media and volume ----

    def media_key(self, action, steps=None):
        if action not in MEDIA_KEYS:
            raise ComputerError("Action must be one of: " + ", ".join(MEDIA_KEYS) + ".")
        steps = max(1, min(int(steps or 5), MAX_STEPS)) if action.startswith("volume_") else 1
        self.system.press_key(MEDIA_KEYS[action], steps)
        result = {"done": action}
        if action.startswith("volume_"):
            result["changed_by_about"] = f"{steps * VOLUME_STEP}%"
        return result

    def set_volume(self, percent):
        percent = max(0, min(int(round(float(percent))), 100))
        # Windows has no "set" key: go to zero, then up in 2-point steps.
        self.system.press_key(MEDIA_KEYS["volume_down"], 50)
        ups = round(percent / VOLUME_STEP)
        if ups:
            self.system.press_key(MEDIA_KEYS["volume_up"], ups)
        return {"volume": ups * VOLUME_STEP}

    # ---- wallpaper ----

    def _download(self, name):
        name = str(name or "").strip().replace("\\", "/")
        if name.startswith("downloads/"):
            name = name[len("downloads/"):]
        path = self.media.downloaded_path(name) if self.media else None
        if path is None:
            raise ComputerError(f"There's no downloaded photo or video called '{name}'.")
        return path

    def set_wallpaper(self, name):
        path = self._download(name)
        if path.suffix.lower() not in WALLPAPER_TYPES:
            raise ComputerError("Only JPG or PNG photos can be the wallpaper.")
        self._keep_original_wallpaper()
        self.system.set_wallpaper(path)
        return {"wallpaper": path.name, "can_restore": self.can_restore_wallpaper()}

    def _keep_original_wallpaper(self):
        """Before the first change, copy the wallpaper you had: Windows
        overwrites its own cached copy whenever the wallpaper changes."""
        if not self.settings_path or self.can_restore_wallpaper():
            return
        current = Path(self.system.get_wallpaper() or "")
        if not current.name or not current.is_file():
            return  # a plain colour, or nothing to keep
        backup = self.settings_path.with_name("wallpaper_before_cortana" + (current.suffix.lower() or ".jpg"))
        try:
            shutil.copyfile(current, backup)
        except OSError:
            return
        with self._lock:
            settings = self._settings()
            settings["previous_wallpaper"] = str(backup)
            self._save_settings(settings)

    def restore_wallpaper(self):
        if not self.can_restore_wallpaper():
            raise ComputerError("There's no earlier wallpaper to put back.")
        previous = self._settings()["previous_wallpaper"]
        self.system.set_wallpaper(previous)
        with self._lock:
            settings = self._settings()
            settings.pop("previous_wallpaper", None)
            self._save_settings(settings)
        return {"restored": True}

    def can_restore_wallpaper(self):
        previous = self._settings().get("previous_wallpaper")
        return bool(previous and Path(previous).is_file())

    # ---- lock and power ----

    def lock(self):
        self.system.lock()
        return {"locked": True}

    def power(self, action):
        if action not in POWER_ACTIONS:
            raise ComputerError("Action must be sleep, restart or shutdown.")
        self.system.power(action)
        if action == "sleep":
            return {"sleep_in_seconds": SLEEP_DELAY_SECONDS}
        return {action + "_in_seconds": POWER_DELAY_SECONDS,
                "note": "It can still be cancelled with cancel_shutdown."}

    def cancel_power(self):
        if not self.system.cancel_power():
            raise ComputerError("No restart or shutdown was waiting.")
        return {"cancelled": True}
