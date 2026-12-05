"""Photo and video search (Pexels, Pixabay) and safe downloads: results
are numbered and mixed, only real JPG/PNG/WebP/MP4 files from the sites'
own servers are saved, size limits hold, and credits are written. The
sites are faked; nothing goes to the internet."""

from helpers import FILES_DIR, check, finish  # must be the first import

import io
import os
import urllib.request

import assistant.core as core_module

core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402
import assistant.media as media  # noqa: E402
from assistant.media import MediaError, MediaLibrary, detect_type  # noqa: E402
from assistant.toolkit import ToolInputError  # noqa: E402

JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 60
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 60
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 60
MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 60
EXE = b"MZ\x90\x00" + b"\x00" * 60


def raises(function, *args, text=""):
    try:
        function(*args)
        return False
    except MediaError as error:
        return text in str(error)


# ---- what a file really is ----
check("jpg is recognised", detect_type(JPG) == "jpg")
check("png is recognised", detect_type(PNG) == "png")
check("webp is recognised", detect_type(WEBP) == "webp")
check("mp4 is recognised", detect_type(MP4) == "mp4")
check("a program is not", detect_type(EXE) is None)
check("a QuickTime/HEIC box is not mp4", detect_type(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 8) is None)
check("a script is not", detect_type(b"@echo off\r\ndel *") is None)

check("only https on the sites' servers",
      media.allowed_url("https://images.pexels.com/photos/1/a.jpeg")
      and media.allowed_url("https://cdn.pixabay.com/photo/a.jpg")
      and not media.allowed_url("http://images.pexels.com/photos/1/a.jpeg")
      and not media.allowed_url("https://images.pexels.com.evil.example/a.jpg")
      and not media.allowed_url("https://pinterest.com/a.jpg"))
redirects = media._OnlyAllowedRedirects()
try:
    redirects.redirect_request(urllib.request.Request("https://cdn.pixabay.com/a.jpg"), None, 302, "Found",
                               {}, "https://downloads.example.com/setup.exe")
    check("a redirect to another site is stopped", False)
except MediaError:
    check("a redirect to another site is stopped", True)
check("file names are safe", media.safe_name('Sunset over "Lake" / ..\\x') == "sunset-over-lake-x")

# ---- fake sites ----
os.environ["PEXELS_API_KEY"] = "test-pexels"
os.environ["PIXABAY_API_KEY"] = "test-pixabay"
calls = []


def pexels_photo(number):
    return {"id": number, "alt": f"Lake {number}", "photographer": "Ana", "width": 4000, "height": 3000,
            "url": f"https://www.pexels.com/photo/lake-{number}/",
            "src": {"medium": f"https://images.pexels.com/photos/{number}/m.jpeg",
                    "large2x": f"https://images.pexels.com/photos/{number}/l.jpeg"}}


def pixabay_photo(number, url=None):
    return {"id": number, "tags": "lake, water", "user": "Ben", "imageWidth": 1920, "imageHeight": 1280,
            "pageURL": f"https://pixabay.com/photos/lake-{number}/",
            "webformatURL": f"https://pixabay.com/get/{number}_640.jpg",
            "largeImageURL": url or f"https://pixabay.com/get/{number}_1280.jpg"}


pixabay_links = {}


def fake_get_json(url, headers=None):
    calls.append((url, headers))
    if url.startswith("https://api.pexels.com/v1/search"):
        return {"photos": [pexels_photo(n) for n in (1, 2, 3)]}
    if url.startswith("https://api.pexels.com/v1/photos/"):
        return pexels_photo(int(url.rsplit("/", 1)[1]))
    if url.startswith("https://api.pexels.com/videos/videos/"):
        return {"id": 7, "user": {"name": "Cy"}, "width": 3840, "height": 2160, "duration": 9,
                "url": "https://www.pexels.com/video/7/", "image": "https://images.pexels.com/videos/7/p.jpg",
                "video_files": [
                    {"file_type": "video/mp4", "width": 3840, "link": "https://videos.pexels.com/4k.mp4"},
                    {"file_type": "video/mp4", "width": 1920, "link": "https://videos.pexels.com/hd.mp4"},
                    {"file_type": "video/mp4", "width": 1280, "link": "https://elsewhere.example/hd.mp4"},
                ]}
    if url.startswith("https://pixabay.com/api/?") and "id=" in url:
        number = int(url.split("id=")[1].split("&")[0])
        return {"hits": [pixabay_photo(number, pixabay_links.get(number))]}
    if url.startswith("https://pixabay.com/api/?"):
        return {"hits": [pixabay_photo(n) for n in (11, 12)]}
    raise MediaError("unexpected url " + url)


class FakeResponse(io.BytesIO):
    def __init__(self, body, url, length=None):
        super().__init__(body)
        self.url = url
        self.headers = {"Content-Length": str(len(body) if length is None else length)}

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FakeOpener:
    def __init__(self):
        self.files, self.opened = {}, []

    def open(self, request, timeout=None):
        url = request.full_url
        self.opened.append(url)
        body, final_url, length = self.files[url]
        return FakeResponse(body, final_url or url, length)


opener = FakeOpener()
library = MediaLibrary(FILES_DIR, get_json=fake_get_json, opener=opener)
library._defender_checked = False  # don't ask Windows in tests

# ---- searching ----
found = library.search("  mountain   lake ", count=4)
ids = [r["media_id"] for r in found["results"]]
check("both sites are searched, taking turns",
      ids == ["pexels-photo-1", "pixabay-photo-11", "pexels-photo-2", "pixabay-photo-12"])
check("results are numbered", [r["number"] for r in found["results"]] == [1, 2, 3, 4])
check("the query is tidied", found["query"] == "mountain lake")
check("Pexels gets the key as a header", any(h == {"Authorization": "test-pexels"} for _, h in calls))
check("Pixabay uses safe search", any("safesearch=true" in u for u, _ in calls if "pixabay" in u))
check("results carry preview, page and author",
      found["results"][0]["preview"].startswith("https://images.pexels.com/")
      and found["results"][0]["author"] == "Ana"
      and found["results"][1]["page"].startswith("https://pixabay.com/"))
check("count is capped", len(library.search("lake", count=50)["results"]) <= media.MAX_RESULTS)
check("an empty search is refused", raises(library.search, "  "))

os.environ["PIXABAY_API_KEY"] = ""
check("one key is enough", {r["site"] for r in library.search("lake")["results"]} == {"Pexels"})
os.environ["PEXELS_API_KEY"] = ""
check("no keys says how to set it up", raises(library.search, "lake", text="PEXELS_API_KEY"))
os.environ["PEXELS_API_KEY"] = "test-pexels"
os.environ["PIXABAY_API_KEY"] = "test-pixabay"

# ---- downloading ----
check("unknown ids are refused", raises(library.download, "pinterest-photo-1")
      and raises(library.download, "pexels-photo-../../x") and raises(library.download, "C:\\evil.exe"))

opener.files["https://images.pexels.com/photos/1/l.jpeg"] = (JPG, None, None)
saved = library.download("pexels-photo-1")
target = FILES_DIR / saved["saved"]
check("a photo is saved in downloads", saved["saved"] == "downloads/pexels-photo-1-lake-1.jpg"
      and target.read_bytes() == JPG)
check("the credit is reported", saved["credit"] == "Photo by Ana on Pexels")
credits = (FILES_DIR / "downloads" / "CREDITS.md").read_text(encoding="utf-8")
check("and written to CREDITS.md", "pexels-photo-1-lake-1.jpg" in credits and "Ana on Pexels" in credits)
check("no partial files are left", not list((FILES_DIR / "downloads").glob("*.part")))
again = library.download("pexels-photo-1")
check("a second copy gets its own name", again["saved"] == "downloads/pexels-photo-1-lake-1-2.jpg")
if os.name == "nt":
    check("marked as from the internet", "ZoneId=3" in open(f"{target}:Zone.Identifier").read())

# A program pretending to be a photo.
opener.files["https://images.pexels.com/photos/2/l.jpeg"] = (EXE, None, None)
check("a renamed program is refused", raises(library.download, "pexels-photo-2", text="not saved"))
check("and nothing is kept", not list((FILES_DIR / "downloads").glob("pexels-photo-2*")))

# Download links that leave the sites.
pixabay_links[13] = "https://downloads.example.com/lake.jpg"
check("a link to another site is refused", raises(library.download, "pixabay-photo-13", text="No safe download"))
check("and never opened", not any("example.com" in u for u in opener.opened))
pixabay_links[14] = "https://pixabay.com/get/14.jpg"
opener.files["https://pixabay.com/get/14.jpg"] = (JPG, "https://evil.example/14.jpg", None)
check("ending up on another site is refused", raises(library.download, "pixabay-photo-14", text="another website"))

# Size limits.
pixabay_links[15] = "https://pixabay.com/get/15.jpg"
opener.files["https://pixabay.com/get/15.jpg"] = (JPG, None, media.MAX_PHOTO_BYTES + 1)
check("a file announced as too big is refused", raises(library.download, "pixabay-photo-15", text="too big"))
media.MAX_PHOTO_BYTES = 100
pixabay_links[16] = "https://pixabay.com/get/16.jpg"
opener.files["https://pixabay.com/get/16.jpg"] = (JPG + b"\x00" * 200, None, 0)
check("a file that turns out too big is refused", raises(library.download, "pixabay-photo-16", text="too big"))
check("and its partial file is removed", not list((FILES_DIR / "downloads").glob("*.part")))
media.MAX_PHOTO_BYTES = 40 * 1024 * 1024

# Videos: the best mp4 up to 1920 wide, from the site's own server.
opener.files["https://videos.pexels.com/hd.mp4"] = (MP4, None, None)
video = library.download("pexels-video-7")
check("a video picks the HD mp4 on Pexels' server",
      opener.opened[-1] == "https://videos.pexels.com/hd.mp4" and video["saved"].endswith(".mp4")
      and video["credit"] == "Video by Cy on Pexels")
opener.files["https://videos.pexels.com/hd.mp4"] = (PNG, None, None)
check("a video that isn't mp4 is refused", raises(library.download, "pexels-video-7", text="MP4"))

library._defender_checked = True
check("a warning when Defender is off", "Defender" in library.download("pexels-photo-1").get("warning", ""))
library._defender_checked = False

# ---- Unsplash (photos only) ----
os.environ["PEXELS_API_KEY"] = ""
os.environ["PIXABAY_API_KEY"] = ""
os.environ["UNSPLASH_ACCESS_KEY"] = "test-unsplash"
unsplash_calls = []


def unsplash_item(photo_id, paid=False):
    return {"id": photo_id, "alt_description": "a calm lake", "width": 6000, "height": 4000,
            "premium": paid, "plus": paid, "user": {"name": "Dee"},
            "urls": {"small": f"https://images.unsplash.com/photo-{photo_id}?w=400",
                     "full": f"https://images.unsplash.com/photo-{photo_id}?fm=jpg&q=85"},
            "links": {"html": f"https://unsplash.com/photos/{photo_id}",
                      "download_location": f"https://api.unsplash.com/photos/{photo_id}/download?ixid=x"}}


def unsplash_get_json(url, headers=None):
    unsplash_calls.append((url, headers))
    if url.startswith("https://api.unsplash.com/search/photos"):
        return {"results": [unsplash_item("Abc_12-xyz9"), unsplash_item("PaidPhoto01", paid=True)]}
    if url.startswith("https://api.unsplash.com/photos/") and "/download" in url:
        return {"url": "counted"}
    if url.startswith("https://api.unsplash.com/photos/"):
        photo_id = url.rsplit("/", 1)[1]
        return unsplash_item(photo_id, paid=photo_id == "PaidPhoto01")
    raise MediaError("unexpected url " + url)


unsplash = MediaLibrary(FILES_DIR, get_json=unsplash_get_json, opener=opener)
unsplash._defender_checked = False
found = unsplash.search("lake")
check("Unsplash is searched with its key", [r["media_id"] for r in found["results"]] == ["unsplash-photo-Abc_12-xyz9"]
      and unsplash_calls[0][1]["Authorization"] == "Client-ID test-unsplash")
check("paid Unsplash+ photos are left out", all("Paid" not in r["media_id"] for r in found["results"]))
check("Unsplash results carry preview and page",
      found["results"][0]["preview"].startswith("https://images.unsplash.com/")
      and found["results"][0]["page"] == "https://unsplash.com/photos/Abc_12-xyz9")
check("asking Unsplash for videos explains it has none", raises(unsplash.search, "lake", "video", text="only has photos"))
check("Unsplash ids are understood", MediaLibrary.parse_id("unsplash-photo-Abc_12-xyz9") == ("unsplash", "photo", "Abc_12-xyz9"))
check("but not Unsplash 'videos' or odd ids", raises(MediaLibrary.parse_id, "unsplash-video-Abc_12-xyz9")
      and raises(MediaLibrary.parse_id, "unsplash-photo-../../x"))

opener.files["https://images.unsplash.com/photo-Abc_12-xyz9?fm=jpg&q=85"] = (JPG, None, None)
saved = unsplash.download("unsplash-photo-Abc_12-xyz9")
check("an Unsplash photo is saved", saved["saved"] == "downloads/unsplash-photo-Abc_12-xyz9-a-calm-lake.jpg"
      and saved["credit"] == "Photo by Dee on Unsplash")
check("and the download is reported to Unsplash, as its rules ask",
      any("/download?" in u for u, _ in unsplash_calls))
check("a paid photo isn't downloaded", raises(unsplash.download, "unsplash-photo-PaidPhoto01", text="Unsplash+"))
os.environ["UNSPLASH_ACCESS_KEY"] = ""
check("without the key, the message names it", raises(unsplash.check_ready, "unsplash-photo-Abc_12-xyz9",
                                                     text="UNSPLASH_ACCESS_KEY"))

# ---- the tools ----
core = app_module.core
search_tool = core.registry.get("search_media")
download_tool = core.registry.get("download_media")
check("searching needs no approval", not search_tool.needs_approval)
check("downloading needs approval", download_tool.needs_approval)
os.environ["PEXELS_API_KEY"] = ""
os.environ["PIXABAY_API_KEY"] = ""
try:
    search_tool.function(**search_tool.validate({"query": "lake"}))
    check("without keys the model is told how to set it up", False)
except ToolInputError as error:
    check("without keys the model is told how to set it up", "PEXELS_API_KEY" in str(error))
try:
    download_tool.precheck(media_id="pexels-photo-1")
    check("no approval card for a download that can't work", False)
except ToolInputError:
    check("no approval card for a download that can't work", True)
try:
    search_tool.validate({"query": "lake", "kind": "exe"})
    check("other kinds are refused", False)
except ToolInputError:
    check("other kinds are refused", True)
check("her instructions say she can't generate images",
      "can't create or generate images" in core_module.SYSTEM_PROMPT
      and "never remove or hide watermarks" in core_module.SYSTEM_PROMPT)

# ---- the page ----
html = app_module.app.test_client().get("/", base_url="http://127.0.0.1:5000").get_data(as_text=True)
check("the page shows media results", "function addMediaResults" in html
      and "addMediaResults(replyBox, d.actions)" in html)
check("previews only from the sites' image servers",
      'MEDIA_IMAGE_HOSTS = ["images.pexels.com", "cdn.pixabay.com", "pixabay.com", "images.unsplash.com"]' in html)

# ---- the gallery (Memory tab) ----
downloads = FILES_DIR / "downloads"
(downloads / "notes.txt").write_text("not media")
(downloads / "setup.exe").write_bytes(EXE)
(downloads / "sub").mkdir(exist_ok=True)
(downloads / "sub" / "hidden.jpg").write_bytes(JPG)
(FILES_DIR / "secret.jpg").write_bytes(JPG)
client = app_module.app.test_client()
BASE = "http://127.0.0.1:5000"
listing = client.get("/api/media/downloads", base_url=BASE).get_json()
names = [item["name"] for item in listing["items"]]
check("the gallery lists downloaded photos and videos",
      "pexels-photo-1-lake-1.jpg" in names and any(n.endswith(".mp4") for n in names)
      and "unsplash-photo-Abc_12-xyz9-a-calm-lake.jpg" in names)
check("but nothing else", not any(n in names for n in ("notes.txt", "setup.exe", "CREDITS.md", "hidden.jpg")))
check("and no partial downloads", not any(n.endswith(".part") for n in names))
first = next(item for item in listing["items"] if item["name"] == "unsplash-photo-Abc_12-xyz9-a-calm-lake.jpg")
check("with the credit from CREDITS.md", first["author"] == "Dee" and first["site"] == "Unsplash"
      and first["page"] == "https://unsplash.com/photos/Abc_12-xyz9" and first["kind"] == "photo")
check("and its folder", listing["folder"].endswith("downloads"))

shown = client.get("/api/media/downloads/pexels-photo-1-lake-1.jpg", base_url=BASE)
check("a photo is shown", shown.status_code == 200 and shown.data == JPG and shown.mimetype == "image/jpeg"
      and shown.headers["X-Content-Type-Options"] == "nosniff")
shown.close()
video_name = next(n for n in names if n.endswith(".mp4"))
part = client.get(f"/api/media/downloads/{video_name}", headers={"Range": "bytes=0-9"}, base_url=BASE)
check("videos can be scrubbed (range requests)", part.status_code == 206 and part.mimetype == "video/mp4"
      and len(part.data) == 10)
part.close()
for bad in ("setup.exe", "notes.txt", "CREDITS.md", "..%2Fsecret.jpg", "sub%2Fhidden.jpg", "missing.jpg",
            "%2E%2E%5Csecret.jpg"):
    response = client.get(f"/api/media/downloads/{bad}", base_url=BASE)
    check(f"won't serve {bad}", response.status_code == 404)
    response.close()
check("other websites can't read it", client.get("/api/media/downloads", base_url="http://evil.example").status_code == 403)
check("the path check refuses tricks", app_module.core.media.downloaded_path("../secret.jpg") is None
      and app_module.core.media.downloaded_path("..\\secret.jpg") is None
      and app_module.core.media.downloaded_path("pexels-photo-1-lake-1.jpg") is not None)
check("the Memory tab has the gallery", 'id="gallery-grid"' in html and 'id="media-viewer"' in html
      and "loadGallery();" in html)

finish()
