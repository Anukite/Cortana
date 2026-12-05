"""
Free photos and videos from Pexels, Pixabay and Unsplash (photos only),
through their official APIs (free keys: PEXELS_API_KEY, PIXABAY_API_KEY
and UNSPLASH_ACCESS_KEY in .env; any one is enough).

Searching only reads. Downloading saves a file into downloads\\ in the
files folder, and every download is checked:

- It comes only from the sites' own servers (ALLOWED_HOSTS), over HTTPS.
  A link or a redirect anywhere else is refused.
- The download link is always looked up fresh from the site's API by the
  media id; it never comes from the model, a page or a message.
- The file's actual content must be a JPEG, PNG, WebP or MP4 (checked
  from its first bytes, not its name), so a renamed program such as an
  .exe is never saved.
- Size limits, and nothing downloaded is ever opened or run.
- The file is marked as coming from the internet (like a browser does),
  so Windows treats it with the usual caution; Windows Defender scans it
  when it's saved. Nothing here changes Defender's settings.
- The photographer and the original page are noted in downloads\\CREDITS.md.

There's no watermark removal: these sites don't add watermarks, and
removing someone's watermark isn't allowed.
"""

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

PEXELS_API = "https://api.pexels.com"
PIXABAY_API = "https://pixabay.com/api/"
UNSPLASH_API = "https://api.unsplash.com"

# The only places media is downloaded from (the sites' own servers).
ALLOWED_HOSTS = {"images.pexels.com", "videos.pexels.com", "pixabay.com", "cdn.pixabay.com",
                 "images.unsplash.com"}

KINDS = ("photo", "video")
MAX_RESULTS = 10
MAX_PHOTO_BYTES = 40 * 1024 * 1024
MAX_VIDEO_BYTES = 300 * 1024 * 1024
TIMEOUT = 20
DOWNLOADS_FOLDER = "downloads"

MEDIA_ID = re.compile(
    r"^(?:(pexels|pixabay)-(photo|video)-(\d{1,12})"
    r"|(unsplash)-(photo)-([A-Za-z0-9_-]{6,20}))$"
)
PROVIDERS = ("pexels", "pixabay", "unsplash")
KEY_NAMES = {"pexels": "PEXELS_API_KEY", "pixabay": "PIXABAY_API_KEY", "unsplash": "UNSPLASH_ACCESS_KEY"}
SITE_NAMES = {"pexels": "Pexels", "pixabay": "Pixabay", "unsplash": "Unsplash"}


class MediaError(ValueError):
    """A problem to explain to the user (the message says what)."""


# ---- what a file really is ----

def detect_type(head):
    """The real file type from its first bytes: 'jpg', 'png', 'webp',
    'mp4', or None for anything else (programs, scripts, archives...)."""
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[4:8] == b"ftyp" and head[8:12] in MP4_BRANDS:
        return "mp4"
    return None


# MP4 files name their flavour after "ftyp"; other formats (HEIC photos,
# QuickTime) use the same layout with other names.
MP4_BRANDS = {b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42",
              b"avc1", b"M4V ", b"dash", b"mmp4", b"MSNV"}


TYPES_FOR_KIND = {"photo": {"jpg", "png", "webp"}, "video": {"mp4"}}
KIND_FOR_EXTENSION = {".jpg": "photo", ".jpeg": "photo", ".png": "photo", ".webp": "photo", ".mp4": "video"}
SAFE_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,150}$")
# A line in downloads\CREDITS.md, as written by _credit().
CREDIT_LINE = re.compile(r"^- `([^`]+)`: by (.*?) on (\w+), (https://\S+) \(downloaded", re.MULTILINE)


def allowed_url(url):
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in ALLOWED_HOSTS


def safe_name(text, limit=50):
    words = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return words[:limit].rstrip("-") or "media"


# ---- talking to the sites ----

class _OnlyAllowedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_url(newurl):
            raise MediaError("The download tried to go to another website, so it was stopped.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_OnlyAllowedRedirects())


def _get_json(url, headers=None):
    request = urllib.request.Request(url, headers={"User-Agent": "Cortana-assistant", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise MediaError("The site refused the API key; check it in .env.") from None
        if error.code == 404:
            raise MediaError("That item doesn't exist (anymore).") from None
        if error.code == 429:
            raise MediaError("The site's free limit is used up for now; try again later.") from None
        raise MediaError(f"The site answered with an error ({error.code}).") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise MediaError("The site couldn't be reached.") from None


class MediaLibrary:

    def __init__(self, files_root, get_json=None, opener=None):
        self.files_root = Path(files_root)
        self._get_json = get_json or _get_json   # tests give fakes
        self._opener = opener or _opener
        self._defender_checked = None
        self._unsplash_pending = {}   # photo id -> its "was downloaded" link

    # ---- keys ----

    @staticmethod
    def _key(provider):
        return os.getenv(KEY_NAMES[provider], "").strip()

    def providers(self):
        return [p for p in PROVIDERS if self._key(p)]

    # ---- searching ----

    def search(self, query, kind="photo", count=6):
        query = " ".join(str(query or "").split())[:100]
        if not query:
            raise MediaError("Say what to search for.")
        if kind not in KINDS:
            raise MediaError("kind must be 'photo' or 'video'.")
        providers = self.providers()
        if not providers:
            raise MediaError(
                "No photo site is set up: add a free PIXABAY_API_KEY, "
                "UNSPLASH_ACCESS_KEY or PEXELS_API_KEY to .env (see README)."
            )
        if kind == "video":
            providers = [p for p in providers if p != "unsplash"]  # photos only
            if not providers:
                raise MediaError(
                    "Unsplash only has photos. Video search needs a free "
                    "PIXABAY_API_KEY or PEXELS_API_KEY in .env."
                )
        count = max(1, min(int(count), MAX_RESULTS))

        lists, problems = [], []
        for provider in providers:
            try:
                search = {"pexels": self._search_pexels, "pixabay": self._search_pixabay,
                          "unsplash": self._search_unsplash}[provider]
                lists.append(search(query, kind, count))
            except MediaError as error:
                problems.append(f"{SITE_NAMES[provider]}: {error}")

        # Take turns between the sites, up to count.
        results = []
        while len(results) < count and any(lists):
            for found in lists:
                if found and len(results) < count:
                    results.append(found.pop(0))
        for number, item in enumerate(results, 1):
            item["number"] = number

        if not results and problems:
            raise MediaError(" ".join(problems))
        answer = {"query": query, "kind": kind, "results": results, "count": len(results)}
        if problems:
            answer["note"] = " ".join(problems)
        return answer

    def _search_pexels(self, query, kind, count):
        headers = {"Authorization": self._key("pexels")}
        params = urllib.parse.urlencode({"query": query, "per_page": count})
        if kind == "photo":
            data = self._get_json(f"{PEXELS_API}/v1/search?{params}", headers)
            return [self._pexels_photo(item) for item in data.get("photos", [])]
        data = self._get_json(f"{PEXELS_API}/videos/search?{params}", headers)
        return [self._pexels_video(item) for item in data.get("videos", [])]

    @staticmethod
    def _pexels_photo(item):
        return {
            "media_id": f"pexels-photo-{item['id']}",
            "kind": "photo",
            "site": "Pexels",
            "description": item.get("alt") or "",
            "author": item.get("photographer") or "",
            "size": f"{item.get('width')}x{item.get('height')}",
            "preview": (item.get("src") or {}).get("medium", ""),
            "page": item.get("url", ""),
        }

    @staticmethod
    def _pexels_video(item):
        return {
            "media_id": f"pexels-video-{item['id']}",
            "kind": "video",
            "site": "Pexels",
            "description": "",
            "author": (item.get("user") or {}).get("name", ""),
            "size": f"{item.get('width')}x{item.get('height')}",
            "duration_seconds": item.get("duration"),
            "preview": item.get("image", ""),
            "page": item.get("url", ""),
        }

    def _pixabay_query(self, extra):
        return urllib.parse.urlencode({"key": self._key("pixabay"), "safesearch": "true", **extra})

    def _search_pixabay(self, query, kind, count):
        params = self._pixabay_query({"q": query, "per_page": max(3, count)})
        if kind == "photo":
            data = self._get_json(f"{PIXABAY_API}?{params}&image_type=photo")
            return [self._pixabay_photo(item) for item in data.get("hits", [])][:count]
        data = self._get_json(f"{PIXABAY_API}videos/?{params}")
        return [self._pixabay_video(item) for item in data.get("hits", [])][:count]

    @staticmethod
    def _pixabay_photo(item):
        return {
            "media_id": f"pixabay-photo-{item['id']}",
            "kind": "photo",
            "site": "Pixabay",
            "description": item.get("tags", ""),
            "author": item.get("user", ""),
            "size": f"{item.get('imageWidth')}x{item.get('imageHeight')}",
            "preview": item.get("webformatURL") or item.get("previewURL", ""),
            "page": item.get("pageURL", ""),
        }

    @staticmethod
    def _pixabay_video(item):
        large = (item.get("videos") or {}).get("large") or {}
        return {
            "media_id": f"pixabay-video-{item['id']}",
            "kind": "video",
            "site": "Pixabay",
            "description": item.get("tags", ""),
            "author": item.get("user", ""),
            "size": f"{large.get('width')}x{large.get('height')}",
            "duration_seconds": item.get("duration"),
            "preview": large.get("thumbnail", ""),
            "page": item.get("pageURL", ""),
        }

    def _unsplash_headers(self):
        return {"Authorization": f"Client-ID {self._key('unsplash')}", "Accept-Version": "v1"}

    def _search_unsplash(self, query, kind, count):
        params = urllib.parse.urlencode({"query": query, "per_page": count, "content_filter": "high"})
        data = self._get_json(f"{UNSPLASH_API}/search/photos?{params}", self._unsplash_headers())
        # Unsplash+ photos are paid; leave them out.
        return [self._unsplash_photo(item) for item in data.get("results", []) if not self._unsplash_paid(item)]

    @staticmethod
    def _unsplash_paid(item):
        return bool(item.get("premium") or item.get("plus"))

    @staticmethod
    def _unsplash_photo(item):
        return {
            "media_id": f"unsplash-photo-{item['id']}",
            "kind": "photo",
            "site": "Unsplash",
            "description": item.get("alt_description") or item.get("description") or "",
            "author": (item.get("user") or {}).get("name", ""),
            "size": f"{item.get('width')}x{item.get('height')}",
            "preview": (item.get("urls") or {}).get("small", ""),
            "page": (item.get("links") or {}).get("html", ""),
        }

    # ---- downloading ----

    @staticmethod
    def parse_id(media_id):
        match = MEDIA_ID.match(str(media_id or "").strip())
        if not match:
            raise MediaError("Use a media_id from search_media, like 'pixabay-photo-12345'.")
        parts = match.groups()
        return parts[:3] if parts[0] else parts[3:]

    def check_ready(self, media_id):
        """Before asking for approval: is this download possible at all?"""
        provider, _, _ = self.parse_id(media_id)
        if not self._key(provider):
            raise MediaError(f"{SITE_NAMES[provider]} isn't set up (no {KEY_NAMES[provider]} in .env).")

    def _lookup(self, provider, kind, number):
        """The item and its download link, fresh from the site's API."""
        if provider == "unsplash":
            item = self._get_json(f"{UNSPLASH_API}/photos/{number}", self._unsplash_headers())
            if self._unsplash_paid(item):
                raise MediaError("That's a paid Unsplash+ photo, so it can't be downloaded here.")
            self._unsplash_pending[number] = (item.get("links") or {}).get("download_location", "")
            return self._unsplash_photo(item), (item.get("urls") or {}).get("full")
        if provider == "pexels":
            headers = {"Authorization": self._key("pexels")}
            if kind == "photo":
                item = self._get_json(f"{PEXELS_API}/v1/photos/{number}", headers)
                src = item.get("src") or {}
                url = src.get("large2x") or src.get("original")
                return self._pexels_photo(item), url
            item = self._get_json(f"{PEXELS_API}/videos/videos/{number}", headers)
            files = [
                f for f in item.get("video_files", [])
                if f.get("file_type") == "video/mp4" and allowed_url(f.get("link", ""))
                and (f.get("width") or 0) <= 1920
            ]
            files.sort(key=lambda f: f.get("width") or 0, reverse=True)
            return self._pexels_video(item), (files[0]["link"] if files else None)

        if kind == "photo":
            data = self._get_json(f"{PIXABAY_API}?{self._pixabay_query({'id': number})}")
            hits = data.get("hits") or []
            if not hits:
                raise MediaError("That item doesn't exist (anymore).")
            return self._pixabay_photo(hits[0]), hits[0].get("largeImageURL")
        data = self._get_json(f"{PIXABAY_API}videos/?{self._pixabay_query({'id': number})}")
        hits = data.get("hits") or []
        if not hits:
            raise MediaError("That item doesn't exist (anymore).")
        videos = hits[0].get("videos") or {}
        best = next((videos[s] for s in ("large", "medium", "small") if (videos.get(s) or {}).get("url")), {})
        return self._pixabay_video(hits[0]), best.get("url")

    def download(self, media_id):
        provider, kind, number = self.parse_id(media_id)
        self.check_ready(media_id)
        info, url = self._lookup(provider, kind, number)
        if not url or not allowed_url(url):
            raise MediaError("No safe download link was offered for that item.")

        limit = MAX_PHOTO_BYTES if kind == "photo" else MAX_VIDEO_BYTES
        folder = self.files_root / DOWNLOADS_FOLDER
        folder.mkdir(parents=True, exist_ok=True)
        partial = folder / f".{provider}-{kind}-{number}.part"

        request = urllib.request.Request(url, headers={"User-Agent": "Cortana-assistant"})
        try:
            with self._opener.open(request, timeout=TIMEOUT) as response:
                if not allowed_url(response.geturl()):
                    raise MediaError("The download came from another website, so it was stopped.")
                declared = int(response.headers.get("Content-Length") or 0)
                if declared > limit:
                    raise MediaError(f"That file is too big ({declared // (1024 * 1024)} MB).")
                head = response.read(16)
                real_type = detect_type(head)
                if real_type not in TYPES_FOR_KIND[kind]:
                    raise MediaError(
                        "The download wasn't a "
                        + ("JPG, PNG or WebP image" if kind == "photo" else "MP4 video")
                        + ", so it was not saved."
                    )
                total = len(head)
                with open(partial, "wb") as file:
                    file.write(head)
                    while chunk := response.read(256 * 1024):
                        total += len(chunk)
                        if total > limit:
                            raise MediaError("That file is too big, so it was not saved.")
                        file.write(chunk)
        except MediaError:
            partial.unlink(missing_ok=True)
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            partial.unlink(missing_ok=True)
            raise MediaError(f"The download failed ({type(error).__name__}).") from None

        base = f"{provider}-{kind}-{number}-{safe_name(info['description'] or info['author'])}"
        target = folder / f"{base}.{real_type}"
        copy = 2
        while target.exists():
            target = folder / f"{base}-{copy}.{real_type}"
            copy += 1
        partial.replace(target)
        mark_from_internet(target, info["page"])
        self._credit(target, info)
        if provider == "unsplash":
            self._tell_unsplash(number)

        result = {
            "saved": f"{DOWNLOADS_FOLDER}/{target.name}",
            "type": real_type,
            "size_kb": round(total / 1024),
            "credit": f"{'Photo' if kind == 'photo' else 'Video'} by {info['author']} on {info['site']}",
            "page": info["page"],
        }
        if self.defender_is_off():
            result["warning"] = (
                "Windows Defender's real-time protection looks switched off. "
                "It's safer to turn it back on in Windows Security."
            )
        return result

    def _tell_unsplash(self, number):
        """Unsplash's rules: report each download to its API (it counts
        them for the photographer). Failing to report doesn't undo it."""
        link = self._unsplash_pending.pop(number, "")
        if link.startswith(UNSPLASH_API + "/"):
            try:
                self._get_json(link, self._unsplash_headers())
            except MediaError:
                pass

    def _credit(self, target, info):
        credits = target.parent / "CREDITS.md"
        new = not credits.exists()
        with open(credits, "a", encoding="utf-8") as file:
            if new:
                file.write("# Credits for downloaded photos and videos\n\n")
            file.write(
                f"- `{target.name}`: by {info['author']} on {info['site']}, "
                f"{info['page']} (downloaded {datetime.now():%Y-%m-%d})\n"
            )

    # ---- what's been downloaded (for the gallery) ----

    def downloads_folder(self):
        return self.files_root / DOWNLOADS_FOLDER

    def downloaded(self):
        """Saved photos and videos, newest first, with their credits."""
        folder = self.downloads_folder()
        if not folder.is_dir():
            return []
        credits = self._read_credits()
        items = []
        for path in folder.iterdir():
            kind = KIND_FOR_EXTENSION.get(path.suffix.lower())
            if not kind or not path.is_file() or not SAFE_FILE_NAME.match(path.name):
                continue
            stat = path.stat()
            items.append({
                "name": path.name,
                "kind": kind,
                "size_kb": round(stat.st_size / 1024),
                "saved": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
                "_time": stat.st_mtime,
                **credits.get(path.name, {}),
            })
        items.sort(key=lambda item: item.pop("_time"), reverse=True)
        return items

    def downloaded_path(self, name):
        """The file to show for a gallery name, or None. Only plain names
        of photos/videos directly inside the downloads folder."""
        if not SAFE_FILE_NAME.match(str(name)) or Path(name).suffix.lower() not in KIND_FOR_EXTENSION:
            return None
        folder = self.downloads_folder().resolve()
        path = (folder / name).resolve()
        if path.parent != folder or not path.is_file():
            return None
        return path

    def _read_credits(self):
        credits = {}
        try:
            text = (self.downloads_folder() / "CREDITS.md").read_text(encoding="utf-8")
        except OSError:
            return credits
        for match in CREDIT_LINE.finditer(text):
            name, author, site, page = match.groups()
            credits[name] = {"author": author, "site": site, "page": page}
        return credits

    def defender_is_off(self):
        """True only if Windows reports real-time protection as off (checked once)."""
        if self._defender_checked is None:
            self._defender_checked = False
            if sys.platform == "win32":
                try:
                    out = subprocess.run(
                        ["powershell", "-NoProfile", "-Command",
                         "(Get-MpComputerStatus).RealTimeProtectionEnabled"],
                        capture_output=True, text=True, timeout=15,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    ).stdout.strip().lower()
                    self._defender_checked = out == "false"
                except Exception:
                    pass
        return self._defender_checked


def mark_from_internet(path, page_url):
    """Adds Windows' "came from the internet" mark, as browsers do."""
    if sys.platform != "win32":
        return
    try:
        with open(f"{path}:Zone.Identifier", "w", encoding="utf-8") as stream:
            stream.write(f"[ZoneTransfer]\r\nZoneId=3\r\nReferrerUrl={page_url}\r\n")
    except OSError:
        pass
