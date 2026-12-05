"""Desktop app: the microphone is only ever allowed for the local page itself."""

from helpers import check, finish  # must be the first import

import desktop

BASE = "http://127.0.0.1:5000"

check("the local page may use the microphone", desktop.is_own_page(BASE + "/", BASE))
check("also without a trailing slash", desktop.is_own_page(BASE, BASE))
check("another port on this PC may not", not desktop.is_own_page("http://127.0.0.1:50000/", BASE))
check("another site may not", not desktop.is_own_page("https://example.com/", BASE))
check("a look-alike host may not", not desktop.is_own_page("http://127.0.0.1:5000.evil.com/", BASE))
check("the window's icon exists", desktop.ICON.is_file())

finish()
