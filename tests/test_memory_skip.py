"""Memory requests: skipped only for messages with nothing to remember; one request for a chat's first message."""

from helpers import check, finish  # must be the first import

import json
import types as pytypes

import assistant.core as core_module

core_module.time.sleep = lambda s: None
submitted = []
core_module.memory_executor.submit = lambda function, *args: submitted.append((function.__name__, args))

import app as app_module  # noqa: E402

j = app_module.core
might = core_module.might_hold_memory

# Every one of these could hold something worth remembering: never skipped.
FACTS = [
    "I prefer building software with Python because I understand it better than JavaScript.",
    "I'm vegetarian.",
    "im allergic to peanuts",
    "My sister's name is Anna.",
    "Call me Chief from now on.",
    "Remember that I park on level 3.",
    "Python is my favourite language.",
    "We decided to use Flask for the backend.",
    "The deadline for the Cortana project is Friday.",
    "Our team meets every Monday.",
    "Stop using emojis.",
    "Don't call me sir.",
    "Keep your answers short.",
    "Tell fewer jokes please.",
    "Use metric units in future.",
    "Your replies are too long.",
    "The app should always use dark mode.",
    "I'm working on a game in Unity, can you help?",
    "My dog Rex is sick, what should I do?",
    "I live in Vienna.",
    "I'm 25 years old.",
    "I study computer science at university.",
    "Ich wohne in Wien und arbeite als Entwickler.",
    "Je préfère le café.",
    "Spotify is the music app I use.",
    "Doni is my nickname.",
    "Learning Rust this month.",
    "Never schedule anything before 9.",
    "Usually I code at night.",
    "Hiking is my hobby.",
]
for message in FACTS:
    check(f"checked: {message}", might(message))

# Nothing in these to remember: no extra request.
NOTHING = [
    "hi", "Hello Jarvis", "hello", "How are you today", "thanks!", "ok",
    "What time is it?", "what's the latest Python version?",
    "What are your current CPU and RAM statistics?",
    "open wikipedia", "Open Spotify", "pause the music", "next song",
    "Search for cat photos", "set the volume to 30", "lock the computer",
    "Explain what you can currently do", "Cortana, what is 2+2?",
    "local disk E on this device is an SSD or HDD?", "Hello JARVIS, are you online?", "",
]
for message in NOTHING:
    check(f"skipped: {message!r}", not might(message))

# Statements that start like small talk or a command, or that leave out
# "I" and "my": these were skipped by the first version of the filter.
SNEAKY_FACTS = [
    "Next Friday the team ships version 2.", "Next week is exam week.",
    "Good news, the app launched today.", "Sure, Anna is the sister.",
    "Yes, Berlin is home.", "Check-in at the hotel is on the 12th.",
    "Go with Flask for the backend.", "Hello, Doni here.",
    "Thanks, the exam went well.", "Ok so the meeting moved to Thursday.",
    "Set a reminder, the dentist appointment is at 3.",
    "Will be away next week.", "Have to leave at 5 tomorrow.",
    "Vegetarian here.", "Sister's name is Anna.", "Back from Rome yesterday.",
    "Vienna.",
]
for message in SNEAKY_FACTS:
    check(f"checked: {message}", might(message))
check("a short answer to her question is checked", might("No, Tuesday not Monday.", after_question=True))
check("even a greeting-like answer to her question is checked", might("ok", after_question=True))

# --- after a reply: which background request runs
rounds = []


def text(t):
    return pytypes.SimpleNamespace(function_calls=None, text=t)


def fake_stream(model, contents, config):
    for chunk in rounds.pop(0):
        yield chunk


j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content_stream=fake_stream))
j.model, j.fallback_model = "primary", "backup"


def reply_to(message, chat):
    submitted.clear()
    rounds[:] = [[text("Okay, Chief.")]]
    list(j.respond_stream(message, chat))
    return [name for name, _ in submitted]


chat = j.memory.create_conversation()
chat = chat["id"] if isinstance(chat, dict) else chat
check("first message with a fact: one request for title and memories",
      reply_to("I'm vegetarian.", chat) == ["title_and_memories_in_background"])
check("next message with a fact: the memory request", reply_to("I live in Vienna.", chat) == ["process_memories_in_background"])
check("a plain question: no extra request", reply_to("what time is it?", chat) == [])

submitted.clear()
rounds[:] = [[text("Where do you live, Chief?")]]
list(j.respond_stream("hi", chat))
rounds[:] = [[text("Got it.")]]
submitted.clear()
list(j.respond_stream("Graz", chat))
check("her question, then a one-word answer: the memory request runs",
      [name for name, _ in submitted] == ["process_memories_in_background"])

chat2 = j.memory.create_conversation()
chat2 = chat2["id"] if isinstance(chat2, dict) else chat2
check("first message without a fact: the title only", reply_to("hello", chat2) == ["name_conversation_in_background"])

# --- the shared request
answers = []
j.generate_with_recovery = lambda contents, config, task_name: (
    answers.append((contents, config, task_name)) or pytypes.SimpleNamespace(text=json.dumps({
        "title": "Food preferences",
        "memories": [{"category": "preference", "content": "The user is vegetarian.", "importance": 4}],
    })))
j.title_and_memories_in_background(chat, "I'm vegetarian.", "Noted, Chief.")
chat_row = j.memory.get_conversation(chat)
check("the chat gets the title", chat_row["title"] == "Food preferences")
check("the memory is saved", any("vegetarian" in m["content"] for m in j.memory.get_memories()))
check("one request did both", len(answers) == 1)
sent = answers[0][0][0].parts[0].text
check("the reply is marked as for the title only", "ASSISTANT REPLY (for the title only)" in sent)
check("the instructions say so too", "never for memories" in answers[0][1].system_instruction)
check("the usual memory rules are part of it",
      core_module.MEMORY_PROMPT in answers[0][1].system_instruction)

# A broken answer changes nothing and doesn't crash.
j.generate_with_recovery = lambda contents, config, task_name: pytypes.SimpleNamespace(text="not json")
before = len(j.memory.get_memories())
j.title_and_memories_in_background(chat, "I'm vegetarian.", "Noted.")
check("a broken answer saves nothing", len(j.memory.get_memories()) == before
      and j.memory.get_conversation(chat)["title"] == "Food preferences")

finish()
