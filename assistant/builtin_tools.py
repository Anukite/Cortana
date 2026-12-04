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

import webbrowser
from datetime import datetime
from urllib.parse import urlparse

from assistant.monitor import get_system_stats
from assistant.toolkit import Param, Tool, ToolInputError
from assistant.web_search import make_web_search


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
