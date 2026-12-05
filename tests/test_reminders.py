"""Reminders and timers: times are understood, they fire on time (or as
missed), snooze/done/cancel work, the tools and the API behave, and the
announcement says the right thing. Uses a fake clock and a temporary
database; nothing is played out loud."""

from helpers import check, finish  # must be the first import

import struct
import threading
import time
from datetime import datetime, timedelta, timezone

import assistant.core as core_module

core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402
import assistant.reminders as reminders_module  # noqa: E402
from assistant.announcer import Announcer, announcement_text, wav  # noqa: E402
from assistant.reminders import ReminderError, Reminders, parse_when  # noqa: E402
from assistant.toolkit import ToolInputError  # noqa: E402

START = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
clock = {"now": START}
reminders = Reminders(now=lambda: clock["now"])


def advance(**kwargs):
    clock["now"] += timedelta(**kwargs)


def raises(function, *args, **kwargs):
    try:
        function(*args, **kwargs)
        return False
    except ReminderError:
        return True


# ---- understanding times ----
check("in_minutes counts from now", parse_when(in_minutes=20, now=START) == START + timedelta(minutes=20))
check("half a minute works (timers)", parse_when(in_minutes=0.5, now=START) == START + timedelta(seconds=30))
due = parse_when(at="2026-12-06 09:30", now=START)
check("a local date and time", due.astimezone().strftime("%Y-%m-%d %H:%M") == "2026-12-06 09:30")
local_start = START.astimezone()
earlier = (local_start - timedelta(hours=1)).strftime("%H:%M")
later = (local_start + timedelta(hours=1)).strftime("%H:%M")
check("'HH:MM' later today is today", parse_when(at=later, now=START).astimezone().date() == local_start.date())
check("'HH:MM' already past is tomorrow",
      parse_when(at=earlier, now=START).astimezone().date() == local_start.date() + timedelta(days=1))
check("both at and in_minutes is refused", raises(parse_when, at="10:00", in_minutes=5, now=START))
check("neither is refused", raises(parse_when, now=START))
check("nonsense times are refused", raises(parse_when, at="teatime", now=START))
check("zero minutes is refused", raises(parse_when, in_minutes=0, now=START))

# ---- setting them ----
oven = reminders.add("Check the oven", START + timedelta(minutes=20))
call = reminders.add("Call the bank", START + timedelta(days=1))
check("a reminder is saved", oven["status"] == "pending" and oven["text"] == "Check the oven")
check("it says when", oven["when"].startswith("today at ") and oven["wait"] == "in 20 minutes")
check("tomorrow reads as tomorrow", call["when"].startswith("tomorrow at "))
check("upcoming are in time order", [r["text"] for r in reminders.upcoming()] == ["Check the oven", "Call the bank"])
check("a past time is refused", raises(reminders.add, "Too late", START - timedelta(minutes=1)))
check("more than a year ahead is refused", raises(reminders.add, "Far", START + timedelta(days=400)))
check("an empty reminder is refused", raises(reminders.add, "   ", START + timedelta(minutes=5)))
check("a very long one is refused", raises(reminders.add, "x" * 201, START + timedelta(minutes=5)))

# ---- going off ----
check("nothing fires early", reminders.fire_due() == [])
advance(minutes=20)
fired = reminders.fire_due()
check("it fires when due", [r["text"] for r in fired] == ["Check the oven"])
check("on time isn't 'missed'", fired[0]["missed"] is False)
check("it becomes an alert", [r["id"] for r in reminders.alerts()] == [oven["id"]])
check("and isn't upcoming anymore", oven["id"] not in [r["id"] for r in reminders.upcoming()])
check("it fires only once", reminders.fire_due() == [])

snoozed = reminders.snooze(oven["id"])
check("snooze puts it back for 5 minutes", snoozed["status"] == "pending" and snoozed["wait"] == "in 5 minutes")
check("and clears the alert", reminders.alerts() == [])
advance(minutes=5)
reminders.speaks_aloud = True
fired = reminders.fire_due()
check("a snoozed one fires again", [r["id"] for r in fired] == [oven["id"]])
check("marked as spoken when the server speaks", fired[0]["spoken"] is True)
reminders.speaks_aloud = False
check("done clears it", reminders.dismiss(oven["id"])["status"] == "done" and reminders.alerts() == [])
check("done twice is refused", reminders.dismiss(oven["id"]) is None)

# Away for two days: the bank call fires late, as missed.
advance(days=2)
fired = reminders.fire_due()
check("one that came due while off fires on start", [r["text"] for r in fired] == ["Call the bank"])
check("marked as missed", fired[0]["missed"] is True)

timer = reminders.add("Timer: 5 minutes are up", clock["now"] + timedelta(minutes=5))
check("cancel works", reminders.cancel(timer["id"])["status"] == "cancelled")
check("cancelled ones never fire", (advance(minutes=6), reminders.fire_due())[1] == [])
check("cancelling a missing one says so", reminders.cancel(9999) is None)

# ---- the clock thread ----
reminders_module.MIN_AHEAD = timedelta(0)
live = Reminders()
went_off = threading.Event()
live.listeners.append(lambda items: went_off.set())
live.start_clock()
live.add("Soon", datetime.now(timezone.utc) + timedelta(seconds=0.3))
check("the clock fires it by itself, on time", went_off.wait(3))
reminders_module.MIN_AHEAD = timedelta(seconds=5)

# ---- the tools ----
core = app_module.core
set_tool = core.registry.get("set_reminder")
check("setting a reminder needs no approval", not set_tool.needs_approval)
result = set_tool.function(**set_tool.validate({"text": "Stretch", "in_minutes": 30}))
check("the tool sets it and reports when", result["text"] == "Stretch" and result["in"] == "in 30 minutes")
try:
    set_tool.function(**set_tool.validate({"text": "Old", "at": "2020-01-01 10:00"}))
    check("a past time is explained to the model", False)
except ToolInputError as error:
    check("a past time is explained to the model", "already passed" in str(error))
listed = core.registry.get("list_reminders").function()
check("list shows it with its id", any(r["reminder_id"] == result["reminder_id"] for r in listed["reminders"]))
cancel_tool = core.registry.get("cancel_reminder")
check("cancel by id", cancel_tool.function(reminder_id=result["reminder_id"])["cancelled"] == result["reminder_id"])
try:
    cancel_tool.function(reminder_id=result["reminder_id"])
    check("cancelling again is explained", False)
except ToolInputError:
    check("cancelling again is explained", True)
check("she's told the date and time", core_module.current_time_line()[:4] in
      ("Mond", "Tues", "Wedn", "Thur", "Frid", "Satu", "Sund"))

# ---- the API ----
client = app_module.app.test_client()
BASE = "http://127.0.0.1:5000"
H = {"X-Assistant-Request": "1"}
response = client.post("/api/reminders", json={"text": "Tea", "in_minutes": 3}, headers=H, base_url=BASE)
check("the page can add one", response.status_code == 201)
tea = response.get_json()
data = client.get("/api/reminders", base_url=BASE).get_json()
check("and list it", any(r["id"] == tea["id"] for r in data["upcoming"]))
check("bad minutes are refused",
      client.post("/api/reminders", json={"text": "x", "in_minutes": "soon"}, headers=H, base_url=BASE).status_code == 400)
check("other websites can't add one",
      client.post("/api/reminders", json={"text": "x", "in_minutes": 3}, base_url=BASE).status_code == 403)
check("the page can cancel one",
      client.delete(f"/api/reminders/{tea['id']}", headers=H, base_url=BASE).status_code == 200)
check("snoozing one that isn't an alert says so",
      client.post(f"/api/reminders/{tea['id']}/snooze", headers=H, base_url=BASE).status_code == 404)
html = client.get("/", base_url=BASE).get_data(as_text=True)
check("the Automation tab is live", 'id="automation-view"' in html and "PLANNED</i>" in html
      and "Automation <i>PLANNED" not in html)

# ---- saying it ----
one = [{"text": "Check the oven", "missed": False}]
check("one reminder", announcement_text(one) == "Reminder: Check the oven.")
check("missed ones say so", announcement_text([{"text": "Call the bank", "missed": True}])
      == "While I was away, you had a reminder: Call the bank.")
check("several at once", announcement_text([{"text": "A", "missed": False}, {"text": "B!", "missed": False}])
      == "Reminders: A. B!")
check("she addresses the user", announcement_text(one, "sir") == "Reminder, sir: Check the oven.")
check("also for missed ones", announcement_text([{"text": "Call the bank", "missed": True}], "sir")
      == "Sir, while I was away, you had a reminder: Call the bank.")
check("the app uses the chosen title", app_module.announcer.title == core_module.USER_TITLE == "Chief")
check("her instructions say how to address the user", 'Address the user as "Chief"' in core_module.PERSONALITY)
check("the page gets it for reminders it reads itself",
      'data-user-title="Chief"' in client.get("/", base_url=BASE).get_data(as_text=True))


class FakeVoice:
    def __init__(self, on=True):
        self.on, self.said = on, []

    def available(self):
        return self.on

    def speak_stream(self, text, voice):
        self.said.append((text, voice))
        yield b"\x01\x00" * 100


played = []
voice = FakeVoice()
announcer = Announcer(voice, play=played.append)
announcer.announce(one)
check("she says it in Heart's voice", voice.said == [("Reminder: Check the oven.", "Heart")])
sound = played[0]
check("as a proper .wav", sound[:4] == b"RIFF" and sound[8:12] == b"WAVE"
      and struct.unpack("<I", sound[24:28])[0] == 24000)
check("chime first, then her voice", len(sound) > 44 + 200 * 2 and sound.endswith(b"\x01\x00" * 100))

quiet = Announcer(FakeVoice(on=False), play=played.append)
check("without the local voice the page reads it", not quiet.will_speak() and announcer.will_speak())
check("wav length is right", struct.unpack("<I", wav(b"\x00\x00" * 10)[40:44])[0] == 20)

finish()
