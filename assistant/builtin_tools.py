"""
The tools the assistant can use.

To add a tool:
1. Write a function that takes keyword arguments and returns a dict
   (or anything JSON-serializable).
2. Register it below with a clear description, typed params, a risk
   level and a summarize() for the approval card.

Raise ToolInputError for problems the model can fix (bad input); any
other exception is reported to the model as a generic tool failure.
"""

import hashlib
import os
import webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, urlsplit, urlunsplit

from assistant.monitor import get_system_stats
from assistant.toolkit import Param, Tool, ToolInputError
from assistant.web_search import make_web_search
from assistant.files import (
    FileArea, WRITE_MODES, MAX_WRITE_CHARS, default_files_dir
)
from assistant.reminders import MAX_TEXT, ReminderError, parse_when
from assistant.media import KINDS, MAX_RESULTS, MediaError, MediaLibrary
from assistant.computer import (
    FOLDER_NAMES, MAX_STEPS, MEDIA_KEYS, POWER_ACTIONS, Computer, ComputerError
)


# -------------------------
# REPEAT CHECK: what a call acts on (Tool.identity)
# -------------------------
# Exact rules only, never a guess at meaning. Tools without one compare
# their checked arguments exactly.

def collapse(text):
    """Case and runs of spaces ignored (app names, as find_app does)."""
    return " ".join(str(text or "").split()).casefold()


def url_identity(arguments):
    """
    Only changes that can't change which page opens: the scheme and the
    host are lower-cased (they are case-insensitive), the default port
    is dropped and an empty path is "/". Path, query and #fragment stay
    exactly as given.
    """

    url = arguments.get("url", "")
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return {"url": url}
    scheme = parts.scheme.lower()
    if port is not None and (scheme, port) not in (("http", 80), ("https", 443)):
        host = f"{host}:{port}"
    userinfo = parts.netloc.rpartition("@")[0]
    netloc = f"{userinfo}@{host}" if userinfo else host
    return {"url": urlunsplit((scheme, netloc, parts.path or "/", parts.query, parts.fragment))}


# -------------------------
# READ TOOLS (run immediately)
# -------------------------

def get_current_time():

    now = datetime.now().astimezone()

    return {
        "date": now.strftime("%Y-%m-%d"),
        "weekday": now.strftime("%A"),
        "time": now.strftime("%H:%M:%S"),
        "timezone": str(now.tzinfo),
        "iso_datetime": now.isoformat(timespec="seconds")
    }


def make_search_memories(memory):

    def search_memories(query):

        matches = memory.search_memories(query=query, limit=5)

        return {
            "query": query,
            "matches": [
                {
                    "category": item["category"],
                    "content": item["content"],
                    "importance": item["importance"],
                    "relevance_score": item["relevance_score"]
                }
                for item in matches
            ],
            "count": len(matches)
        }

    return search_memories


# -------------------------
# WRITE TOOLS (need approval)
# -------------------------

def open_url(url):

    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ToolInputError(
            "Only full web addresses starting with http:// or https:// "
            "can be opened."
        )

    opened = webbrowser.open(url, new=2)

    if not opened:
        return {"error": "No web browser could be started."}

    return {"opened": url}


# -------------------------
# REGISTRATION
# -------------------------

def register_builtin_tools(registry, core):

    registry.register(Tool(
        name="get_system_stats",
        description=(
            "Get the user's computer's current CPU, RAM and disk usage, "
            "host name and operating system."
        ),
        function=get_system_stats,
        risk="read",
        summarize=lambda args: "Read system stats"
    ))

    registry.register(Tool(
        name="get_current_time",
        description="Get the current local date, weekday, time and timezone.",
        function=get_current_time,
        risk="read",
        summarize=lambda args: "Read the current time"
    ))

    registry.register(Tool(
        name="search_memories",
        description=(
            "Search the user's stored long-term memories (preferences, "
            "projects, decisions, learning) by keywords or topic."
        ),
        function=make_search_memories(core.memory),
        risk="read",
        params={
            "query": Param(
                "string",
                "Words or topic to search for, e.g. 'python' or 'home server project'.",
                max_length=200
            )
        },
        summarize=lambda args: f"Search memories for \"{args['query']}\""
    ))

    registry.register(Tool(
        name="web_search",
        description=(
            "Search the web with Google for current or factual information: "
            "news, recent events, prices, release dates, documentation, "
            "facts you are unsure about, or anything after your training "
            "data. Returns a summary answer and source links."
        ),
        function=make_web_search(core),
        risk="read",
        external_content=True,
        params={
            "query": Param(
                "string",
                (
                    "A specific search query, e.g. 'latest Python release "
                    "version'. Never include the user's personal details."
                ),
                max_length=300
            )
        },
        summarize=lambda args: f"Search the web for \"{args['query']}\""
    ))

    registry.register(Tool(
        name="open_url",
        description=(
            "Open a web page in the user's default browser. Use when the "
            "user asks to open, show or go to a website. Requires the "
            "user's approval before it runs."
        ),
        function=open_url,
        risk="write",
        params={
            "url": Param(
                "string",
                "Full address including https://, e.g. https://www.wikipedia.org",
                max_length=2000
            )
        },
        summarize=lambda args: f"Open {args['url']} in your browser",
        identity=url_identity,
    ))

    register_file_tools(registry, core)
    register_reminder_tools(registry, core.reminders)
    register_media_tools(registry, core)
    register_computer_tools(registry, core)


def register_file_tools(registry, core):

    # Imported here: assistant.core imports this module.
    from assistant.core import ASSISTANT_NAME

    folder = (
        os.getenv("ASSISTANT_FILES_DIR", "").strip()
        or default_files_dir(ASSISTANT_NAME)
    )
    area = FileArea(folder)
    core.files = area

    # The prompt's FILE RULES explain the folder; no need to repeat it in
    # every description.
    location = "the user's files folder"

    registry.register(Tool(
        name="list_files",
        description=(
            f"List the files and subfolders in {location}. Use it to see "
            "what's there before reading or writing."
        ),
        function=area.list_files,
        risk="read",
        external_content=True,
        params={
            "path": Param(
                "string",
                "Subfolder to list. Leave empty for the top of the files folder.",
                required=False,
                max_length=300
            )
        },
        summarize=lambda args: f"List files in {args.get('path') or 'your files folder'}"
    ))

    registry.register(Tool(
        name="read_file",
        description=(
            f"Read a file from {location}: text files (.txt, .md, .csv, "
            ".json, code, ...), PDFs and Word documents (.docx). PDF text "
            "has a '--- Page N ---' line before each page. Returns up to "
            "20,000 characters; for longer files the result gives "
            "next_start to read the next part. Images (.png, .jpg, .webp, "
            ".heic) and scanned PDFs are attached for you to look at."
        ),
        function=area.read_file,
        risk="read",
        external_content=True,
        params={
            "path": Param("string", "File path, e.g. 'notes/ideas.md'.", max_length=300),
            "start": Param(
                "integer",
                "Character position to start reading from (the next_start "
                "of a previous read). Leave out to read from the beginning.",
                required=False,
                minimum=0,
                maximum=5_000_000
            )
        },
        summarize=lambda args: f"Read {args['path']}"
    ))

    registry.register(Tool(
        name="search_files",
        description=(
            f"Search inside the files in {location} (text files, PDFs and "
            "Word documents) for a word or phrase (case-insensitive). Also "
            "matches file names. Returns matching lines with file names "
            "and line numbers (page numbers for PDFs). Matches are short "
            "previews, not the complete file: before answering with "
            "numbers, dates or exact wording from a file, read it with "
            "read_file."
        ),
        function=area.search_files,
        risk="read",
        external_content=True,
        params={
            "query": Param("string", "Word or phrase to find.", max_length=200),
            "path": Param(
                "string",
                "Subfolder or single file to search in. Leave empty to search everything.",
                required=False,
                max_length=300
            )
        },
        summarize=lambda args: f"Search your files for \"{args['query']}\""
    ))

    def write_identity(arguments):
        """The file it writes, as the files folder resolves the path
        (case ignored: Windows file names are case-insensitive), the mode
        and the exact text."""
        path = arguments.get("path", "")
        try:
            path = area.relative(area.resolve(area.note_path(path)))
        except ToolInputError:
            pass
        return {
            "file": path.replace("\\", "/").casefold(),
            "mode": arguments.get("mode") or "create",
            "content_sha256": hashlib.sha256(
                arguments.get("content", "").encode("utf-8")
            ).hexdigest(),
        }

    registry.register(Tool(
        name="write_file",
        description=(
            f"Create or change a note in {location}. Only .md, .txt, .csv "
            "and .json files (.md is added if no extension is given). "
            "Requires the user's approval before it runs. Nothing can be "
            "deleted. Read an existing file before overwriting it."
        ),
        function=area.write_file,
        risk="write",
        params={
            "path": Param(
                "string",
                "File path, e.g. 'notes/shopping.md'. Missing subfolders are created.",
                max_length=300
            ),
            "content": Param(
                "string",
                "The exact text to write.",
                max_length=MAX_WRITE_CHARS,
                strip=False
            ),
            "mode": Param(
                "string",
                (
                    "'create' for a new file (fails if it exists), 'append' "
                    "to add to the end, 'overwrite' to replace the whole file."
                ),
                required=False,
                choices=WRITE_MODES
            )
        },
        summarize=area.describe_write,
        precheck=area.precheck_write,
        identity=write_identity,
        snapshot=area.snapshot_write,
    ))


# -------------------------
# REMINDERS (personal: run immediately unless outside content was read; easy to cancel)
# -------------------------

def register_reminder_tools(registry, reminders):

    def set_reminder(text, in_minutes=None, at=None):
        try:
            due = parse_when(at=at, in_minutes=in_minutes)
            reminder = reminders.add(text, due)
        except ReminderError as error:
            raise ToolInputError(str(error)) from None
        return {
            "reminder_id": reminder["id"],
            "text": reminder["text"],
            "due": reminder["when"],
            "in": reminder["wait"],
        }

    def list_reminders():
        upcoming = reminders.upcoming()
        return {
            "reminders": [
                {"reminder_id": r["id"], "text": r["text"], "due": r["when"], "in": r["wait"]}
                for r in upcoming
            ],
            "count": len(upcoming),
        }

    def cancel_reminder(reminder_id):
        cancelled = reminders.cancel(reminder_id)
        if not cancelled:
            raise ToolInputError(
                f"There's no upcoming reminder #{reminder_id}; use list_reminders to see them."
            )
        return {"cancelled": reminder_id, "text": cancelled["text"]}

    def describe_set(args):
        when = (
            f"at {args['at']}" if args.get("at")
            else f"in {args['in_minutes']:g} minutes" if args.get("in_minutes") is not None
            else ""
        )
        return f"Remind you {when}: {args.get('text', '')}".replace("  ", " ")

    registry.register(Tool(
        name="set_reminder",
        description=(
            "Set a reminder or a timer. When it's due, the assistant says it "
            "aloud and shows it, even if its window is hidden. Use in_minutes "
            "for 'in 20 minutes' / timers (decimals are fine: 0.5 = 30 "
            "seconds), or at for a clock time. Give exactly one of them."
        ),
        function=set_reminder,
        risk="personal",
        params={
            "text": Param(
                "string",
                "What to remind the user of, short, e.g. 'Check the oven' "
                "or 'Timer: 5 minutes are up'.",
                max_length=MAX_TEXT,
            ),
            "in_minutes": Param(
                "number",
                "Minutes from now.",
                required=False, minimum=0.05, maximum=527040,
            ),
            "at": Param(
                "string",
                "Local date and time, 'YYYY-MM-DD HH:MM' (24-hour), or just "
                "'HH:MM' for the next time it's that time.",
                required=False, max_length=40,
            ),
        },
        summarize=describe_set,
    ))

    registry.register(Tool(
        name="list_reminders",
        description="List the user's upcoming reminders and timers with their ids and times.",
        function=list_reminders,
        risk="read",
        summarize=lambda args: "List your reminders",
    ))

    registry.register(Tool(
        name="cancel_reminder",
        description=(
            "Cancel an upcoming reminder or timer by its id (call "
            "list_reminders first if you don't know the id)."
        ),
        function=cancel_reminder,
        risk="personal",
        params={
            "reminder_id": Param("integer", "The reminder's id.", minimum=1),
        },
        summarize=lambda args: f"Cancel reminder #{args.get('reminder_id')}",
    ))


# -------------------------
# PHOTOS AND VIDEOS (Pexels, Pixabay)
# -------------------------

def register_media_tools(registry, core):

    library = MediaLibrary(core.files.root)
    core.media = library

    def search_media(query, kind="photo", count=6):
        try:
            return library.search(query, kind=kind, count=count)
        except MediaError as error:
            raise ToolInputError(str(error)) from None

    def download_media(media_id):
        try:
            return library.download(media_id)
        except MediaError as error:
            return {"error": str(error)}

    def precheck_download(media_id):
        try:
            library.check_ready(media_id)
        except MediaError as error:
            raise ToolInputError(str(error)) from None

    registry.register(Tool(
        name="search_media",
        description=(
            "Search free stock photos or videos on Pixabay, Unsplash and Pexels "
            "(free to use, no watermarks; Unsplash has photos only). "
            "Use it when the user wants a picture, wallpaper, background, "
            "photo or video clip of something."
        ),
        function=search_media,
        risk="read",
        external_content=True,
        params={
            "query": Param("string", "What to look for, in English, e.g. 'mountain lake sunrise'.", max_length=100),
            "kind": Param("string", "'photo' (default) or 'video'.", required=False, choices=KINDS),
            "count": Param("integer", f"How many results (1-{MAX_RESULTS}, default 6).",
                           required=False, minimum=1, maximum=MAX_RESULTS),
        },
        summarize=lambda args: f"Search {args.get('kind', 'photo')}s of \"{args.get('query', '')}\"",
    ))

    registry.register(Tool(
        name="download_media",
        description=(
            "Download one photo or video the user picked from search_media "
            "results into the downloads folder of their files folder. Only "
            "media_ids from search_media work; it only downloads from "
            "Pexels', Pixabay's and Unsplash's own servers, and only JPG, PNG, WebP or "
            "MP4 files. Needs the user's approval."
        ),
        function=download_media,
        risk="write",
        external_content=True,
        params={
            "media_id": Param("string", "The media_id from search_media, e.g. 'pixabay-photo-12345'.", max_length=40),
        },
        summarize=lambda args: f"Download {args.get('media_id', '')} into your downloads folder",
        precheck=precheck_download,
    ))


def register_computer_tools(registry, core):

    import assistant.memory as memory_module

    computer = Computer(
        core.files.root,
        media=core.media,
        settings_path=Path(memory_module.DB_PATH).with_name("computer_settings.json"),
    )
    core.computer = computer

    def explained(function):
        """ComputerError → a message the model passes on to the user."""
        def run(**kwargs):
            try:
                return function(**kwargs)
            except ComputerError as error:
                raise ToolInputError(str(error)) from None
        return run

    def app_identity(arguments):
        """The Start menu entry the name opens (as open_app finds it);
        if it doesn't resolve to one, the name with case ignored."""
        try:
            return {"app": computer.find_app(arguments.get("name", ""))["app_id"]}
        except ComputerError:
            return {"name": collapse(arguments.get("name", ""))}

    def wallpaper_identity(arguments):
        """The downloaded photo the name points at."""
        try:
            return {"file": computer._download(arguments.get("name", "")).name.casefold()}
        except ComputerError:
            return {"name": str(arguments.get("name", "")).strip().replace("\\", "/").casefold()}

    registry.register(Tool(
        name="open_app",
        description=(
            "Open an app from the user's Start menu, e.g. 'Spotify', "
            "'Calculator', 'Visual Studio Code'. Only Start menu apps work; "
            "if the name is unclear you'll be told the closest matches."
        ),
        function=explained(computer.open_app),
        risk="control",
        params={"name": Param("string", "The app's name as the user said it.", max_length=80)},
        summarize=lambda args: f"Open {args.get('name', '')}",
        identity=app_identity,
    ))

    registry.register(Tool(
        name="list_apps",
        description="List apps in the user's Start menu that can be opened, optionally filtered by a word.",
        function=explained(computer.search_apps),
        risk="read",
        params={"query": Param("string", "A word to filter by, e.g. 'adobe'. Empty for all.",
                               required=False, max_length=60)},
        summarize=lambda args: f"List apps{' matching ' + repr(args['query']) if args.get('query') else ''}",
    ))

    registry.register(Tool(
        name="open_folder",
        description=(
            "Open a folder in File Explorer: 'files' (your files folder), "
            "'downloads' (photos/videos you downloaded), or the user's "
            "'documents', 'my_downloads' (their Windows Downloads folder), "
            "'pictures', 'music', 'videos', 'desktop'."
        ),
        function=explained(computer.open_folder),
        risk="control",
        params={"which": Param("string", "Which folder.", choices=FOLDER_NAMES)},
        summarize=lambda args: f"Open the {args.get('which', '')} folder",
    ))

    registry.register(Tool(
        name="media_control",
        description=(
            "Press a media key: play_pause, next, previous, stop (for "
            "Spotify, YouTube, any player), or volume_up / volume_down / "
            "mute. Each volume step is about 2%."
        ),
        function=explained(computer.media_key),
        risk="control",
        params={
            "action": Param("string", "Which key.", choices=tuple(MEDIA_KEYS)),
            "steps": Param("integer", f"For volume_up/volume_down: how many 2% steps (1-{MAX_STEPS}, default 5).",
                           required=False, minimum=1, maximum=MAX_STEPS),
        },
        summarize=lambda args: args.get("action", "").replace("_", " ").capitalize(),
        repeatable=True,  # each call is one more key press (play/pause toggles)
    ))

    registry.register(Tool(
        name="set_volume",
        description="Set the PC's sound volume to a percentage (0-100).",
        function=explained(computer.set_volume),
        risk="control",
        params={"percent": Param("integer", "Volume from 0 to 100.", minimum=0, maximum=100)},
        summarize=lambda args: f"Set the volume to {args.get('percent')}%",
    ))

    registry.register(Tool(
        name="set_wallpaper",
        description=(
            "Make a downloaded photo the desktop wallpaper. Use the file "
            "name download_media returned (e.g. 'downloads/pixabay-photo-1-lake.jpg'). "
            "The wallpaper from before her first change can be put back with restore_wallpaper."
        ),
        function=explained(computer.set_wallpaper),
        risk="control",
        params={"name": Param("string", "The downloaded photo's file name.", max_length=200)},
        summarize=lambda args: f"Set {args.get('name', '')} as your wallpaper",
        identity=wallpaper_identity,
    ))

    registry.register(Tool(
        name="restore_wallpaper",
        description="Put back the wallpaper the user had before set_wallpaper first changed it.",
        function=explained(computer.restore_wallpaper),
        risk="control",
        summarize=lambda args: "Restore your previous wallpaper",
    ))

    registry.register(Tool(
        name="lock_computer",
        description="Lock the PC (the Windows lock screen, like Win+L).",
        function=explained(computer.lock),
        risk="control",
        summarize=lambda args: "Lock the computer",
    ))

    registry.register(Tool(
        name="power",
        description=(
            "Put the PC to sleep, or restart or shut it down. Needs the "
            "user's approval. Restart and shutdown wait 60 seconds and can "
            "be cancelled with cancel_shutdown; sleep starts after a few seconds."
        ),
        function=explained(computer.power),
        risk="write",
        params={"action": Param("string", "sleep, restart or shutdown.", choices=POWER_ACTIONS)},
        summarize=lambda args: {"sleep": "Put the computer to sleep",
                                "restart": "Restart the computer (in 60 seconds)",
                                "shutdown": "Shut down the computer (in 60 seconds)"}.get(args.get("action"), "Power"),
    ))

    registry.register(Tool(
        name="cancel_shutdown",
        description="Cancel a restart or shutdown that is still counting down.",
        function=explained(computer.cancel_power),
        risk="control",
        gate_after_external=False,  # it only stops a pending shutdown
        summarize=lambda args: "Cancel the restart/shutdown",
    ))
