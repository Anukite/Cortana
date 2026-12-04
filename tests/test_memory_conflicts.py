"""Memory conflict detection: unrelated facts must not overwrite each other."""

from helpers import check, finish  # must be the first import

import json, os, sys, tempfile
from pathlib import Path
from assistant.core import AssistantCore

j = AssistantCore()
class R:
    def __init__(s, t): s.text = t
def feed(*items):
    j.generate_with_recovery = lambda **k: R(json.dumps({"memories": [dict(category=c, content=t, importance=3) for c, t in items]}))
    return j.form_memories("x")


r = feed(("project", "The user is building a personal assistant called JARVIS."),
         ("project", "The user is learning Spanish in the evenings."),
         ("project", "The user is writing a novel about space travel."))
check("3 unrelated 'The user is...' facts all saved", r["saved"] == 3 and not r["update_suggestions"])

r = feed(("project", "The user is building a personal assistant called JARVIS using Gemini."))
check("refined JARVIS fact -> exactly 1 suggestion, against JARVIS memory",
      r["saved"] == 0 and len(r["update_suggestions"]) == 1
      and "JARVIS" in r["update_suggestions"][0]["existing_content"])

r = feed(("project", "The user is building a personal assistant called JARVIS"))
check("near-duplicate skipped", r["saved"] == 0 and not r["update_suggestions"])

r = feed(("preference", "The user prefers Python for backend work."))
r2 = feed(("preference", "The user prefers dark mode in every app."))
check("different preferences both saved", r["saved"] == 1 and r2["saved"] == 1)

r = feed(("preference", "The user prefers Python for backend and scripting work."))
check("updated Python preference -> 1 suggestion against Python memory",
      len(r["update_suggestions"]) == 1 and "Python" in r["update_suggestions"][0]["existing_content"])

finish()
