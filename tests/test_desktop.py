"""Desktop app: the microphone is only ever allowed for the local page itself."""

from helpers import check, finish, TEMP_DIR  # must be the first import

import desktop

BASE = "http://127.0.0.1:5000"

check("the local page may use the microphone", desktop.is_own_page(BASE + "/", BASE))
check("also without a trailing slash", desktop.is_own_page(BASE, BASE))
check("another port on this PC may not", not desktop.is_own_page("http://127.0.0.1:50000/", BASE))
check("another site may not", not desktop.is_own_page("https://example.com/", BASE))
check("a look-alike host may not", not desktop.is_own_page("http://127.0.0.1:5000.evil.com/", BASE))
check("the window's icon exists", desktop.ICON.is_file())

# Window placement: centered, and never bigger than the screen's usable area.
x, y, w, h, min_size = desktop.fit_window((0, 0, 1920, 1032))
check("a big screen gets the full-size window", (w, h) == desktop.WINDOW_SIZE)
check("it is centered", (x, y) == ((1920 - w) // 2, (1032 - h) // 2))

x, y, w, h, min_size = desktop.fit_window((0, 0, 1366, 728))
check("a small screen gets a window that fits", x >= 0 and y >= 0 and x + w <= 1366 and y + h <= 728)
check("its minimum size fits too", min_size[0] <= w and min_size[1] <= h)

x, y, w, h, _ = desktop.fit_window((1920, 1, 1920, 1040))
check("a second screen to the right is used where it is", 1920 <= x and x + w <= 3840)

# Fullscreen switch: flips, and is remembered for next time.
class FakeWindow:
    flips = 0
    def toggle_fullscreen(self):
        FakeWindow.flips += 1

desktop.SETTINGS_FILE = desktop.Path(TEMP_DIR) / "window.json"
controls = desktop.WindowControls()
controls._window = FakeWindow()
check("starts windowed", controls.is_fullscreen() is False)
check("goes fullscreen", controls.toggle_fullscreen() is True and FakeWindow.flips == 1)
check("fullscreen is remembered", desktop.load_settings().get("fullscreen") is True)
check("and back", controls.toggle_fullscreen() is False and desktop.load_settings()["fullscreen"] is False)

# Hidden by the clock: WebView2 is told, so the page stops drawing for nobody.
import sys
import types as pytypes

fake_system = pytypes.ModuleType("System")
class _Func:
    def __getitem__(self, _):
        return lambda function: function
fake_system.Func = _Func()
fake_system.Type = object
sys.modules.setdefault("System", fake_system)


class FakeController:
    IsVisible = True


class FakeBrowser:
    def __init__(self):
        self.controller = FakeController()


desktop.page_controller = lambda browser: browser.controller


class FakeNative:
    def __init__(self):
        self.webview = FakeBrowser()
    def Invoke(self, function):
        return function()


class FakeShownWindow:
    def __init__(self):
        self.native = FakeNative()
        self.calls = []
    def hide(self):
        self.calls.append("hide")
    def show(self):
        self.calls.append("show")
    def evaluate_js(self, code):
        self.calls.append(code)


window = FakeShownWindow()
extras = desktop.Background(window)
extras.hide()
check("hiding hides the window", window.calls == ["hide"])
check("and tells the page it can't be seen", window.native.webview.controller.IsVisible is False)
extras.show()
check("showing tells the page it can be seen again", window.native.webview.controller.IsVisible is True)
check("and shows the window", "show" in window.calls)

window.native.webview = None
extras.hide()  # an older WebView2 without the control: no crash
check("no browser control doesn't break hiding", window.calls[-1] == "hide")

finish()
