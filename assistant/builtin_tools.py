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

import os
import webbrowser
from datetime import datetime
from urllib.parse import urlparse

from assistant.monitor import get_system_stats
from assistant.toolkit import Param, Tool, ToolInputError
from assistant.web_search import make_web_search
from assistant.files import (
    FileArea, WRITE_MODES, MAX_WRITE_CHARS, default_files_dir
)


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
        summarize=lambda args: f"Open {args['url']} in your browser"
    ))

    register_file_tools(registry, core)


def register_file_tools(registry, core):

    # Imported here: assistant.core imports this module.
    from assistant.core import ASSISTANT_NAME

    folder = (
        os.getenv("ASSISTANT_FILES_DIR", "").strip()
        or default_files_dir(ASSISTANT_NAME)
    )
    area = FileArea(folder)
    core.files = area

    location = (
        "the user's files folder (the only folder you can access; "
        "paths are relative to it, e.g. 'notes/ideas.md')"
    )

    registry.register(Tool(
        name="list_files",
        description=(
            f"List the files and subfolders in {location}. Use it to see "
            "what's there before reading or writing."
        ),
        function=area.list_files,
        risk="read",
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
            "and line numbers (page numbers for PDFs)."
        ),
        function=area.search_files,
        risk="read",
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
        precheck=area.precheck_write
    ))
