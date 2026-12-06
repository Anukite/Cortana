
import json
import threading
import time

from flask import Flask, Response, render_template, request, jsonify, send_file

from assistant.core import (
    AssistantCore, ASSISTANT_NAME, SPEECH_SAMPLE_RATE, SPEECH_VOICES, SpeechLimitReached,
    USER_TITLE,
)
from assistant.files import MAX_ATTACHED_FILES, UPLOADS_FOLDER
from assistant.local_voice import LocalVoice, LOCAL_VOICES, LOCAL_VOICE_STYLES, LOCAL_SAMPLE_RATE
from assistant.announcer import Announcer
from assistant.reminders import ReminderError, parse_when
from assistant.toolkit import ToolInputError
from assistant.monitor import get_system_stats
from assistant.activity import ActivityLog
from assistant.computer import FOLDER_NAMES, ComputerError, DrySystem


app = Flask(__name__)

# Biggest request accepted (file uploads); Flask refuses larger ones.
app.config["MAX_CONTENT_LENGTH"] = 26 * 1024 * 1024

core = AssistantCore()
local_voice = LocalVoice()   # Kokoro on this PC (setup_local_voice.ps1)
announcer = Announcer(local_voice, title=USER_TITLE)
activity = ActivityLog()

activity.add("SYSTEM", f"{ASSISTANT_NAME} interface initialized")


MEMORY_CATEGORIES = {
    "preference",
    "project",
    "decision",
    "learning"
}

PORT = 5000

MAX_MESSAGE_LENGTH = 8000

ALLOWED_HOSTS = {
    f"127.0.0.1:{PORT}",
    f"localhost:{PORT}",
}


# -------------------------
# REQUEST PROTECTION
# -------------------------

@app.before_request
def protect_local_server():
    """
    The server only listens on this computer, but any web page open in
    your browser can still try to send requests to 127.0.0.1. Now that
    approving an action makes the assistant do things, block that:

    - Host check: stops "DNS rebinding", where an attacker's domain is
      made to point at 127.0.0.1.
    - Custom header on every changing request: browsers refuse to send
      a custom header to another site without that site's permission
      (which this server never gives), so only this app's own page
      can approve, reject, delete or chat.
    """

    if request.host not in ALLOWED_HOSTS:
        return jsonify({"error": "Unknown host."}), 403

    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("X-Assistant-Request") != "1":
            return jsonify({"error": "Request blocked."}), 403


# -------------------------
# MAIN DASHBOARD
# -------------------------

@app.get("/")
def home():
    # Gemini voices are offered only when there's an API key to use them.
    speech_voices = (
        ",".join(f"{name}:{style}" for name, style in SPEECH_VOICES.items())
        if core.can_speak() else ""
    )
    # The local voice is offered once it's set up; loading it now means
    # her first spoken reply doesn't wait for it.
    local_voices = ""
    if local_voice.available():
        local_voices = ",".join(f"{name}:{LOCAL_VOICE_STYLES[name]}" for name in LOCAL_VOICES)
        local_voice.warm_up()
    return render_template(
        "index.html",
        assistant_name=ASSISTANT_NAME,
        user_title=USER_TITLE,
        speech_voices=speech_voices,
        local_voices=local_voices,
        # Opened by the desktop app (desktop.py): a few app-only styles.
        desktop_app=request.args.get("app") == "desktop",
    )


# -------------------------
# SYSTEM STATUS
# -------------------------

@app.get("/api/status")
def status():

    return jsonify({
        "system": get_system_stats(),
        "ai_configured": core.is_configured(),
        "voice": "not_connected",
        "activity": activity.recent(8)
    })


# -------------------------
# CHAT
# -------------------------

def log_turn(message, result, source="USER"):
    """Add one chat turn to the activity log; returns the recent entries.
    source: who started it (the user, or "TASK" for a task that went on
    by itself after an approval)."""

    activity.add(source, message[:120])

    for action in result.get("actions", []):
        activity.add(
            "TOOL",
            f"#{action['id']} {action['summary'][:90]} · "
            f"{action['status'].upper()}"
        )

    activity.add(ASSISTANT_NAME.upper(), "Response generated")

    return activity.recent(8)


def read_attachments(data):
    """
    Files attached to a message: paths returned by /api/uploads. Each
    must be an existing file in the uploads folder. Returns (paths, error).
    """

    paths = data.get("attachments") or []

    if not isinstance(paths, list) or len(paths) > MAX_ATTACHED_FILES:
        return None, f"Attach at most {MAX_ATTACHED_FILES} files per message."

    checked = []

    for path in paths:
        try:
            if not isinstance(path, str) or not path.startswith(UPLOADS_FOLDER + "/"):
                raise ToolInputError("not an upload")
            file = core.files.resolve(path)
            if not file.is_file():
                raise ToolInputError("missing")
        except ToolInputError:
            return None, "An attached file was not found. Please attach it again."

        checked.append(core.files.relative(file))

    return checked, None


def read_message():
    """
    The message, the chat it belongs to and any attached files. Without
    a conversation_id a new chat is started.
    Returns (message, conversation_id, attachments, error).
    """

    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()

    attachments, problem = read_attachments(data)

    if problem:
        return None, None, None, (jsonify({"error": problem}), 400)

    if not message and attachments:
        message = "Please take a look at the attached file" + (
            "s." if len(attachments) > 1 else "."
        )

    if not message:
        return None, None, None, (jsonify({"error": "Please enter a message."}), 400)

    if len(message) > MAX_MESSAGE_LENGTH:
        return None, None, None, (jsonify({
            "error": f"Messages can be at most {MAX_MESSAGE_LENGTH} characters."
        }), 400)

    conversation_id = data.get("conversation_id")

    if conversation_id is None:
        return message, core.memory.create_conversation(), attachments, None

    if (
        not isinstance(conversation_id, int)
        or isinstance(conversation_id, bool)
        or not core.memory.get_conversation(conversation_id)
    ):
        return None, None, None, (jsonify({"error": "Chat not found."}), 404)

    return message, conversation_id, attachments, None


@app.post("/api/chat")
def chat():
    """The whole reply in one response (kept for scripts and tests)."""

    message, conversation_id, attachments, error = read_message()

    if error:
        return error

    try:

        result = core.respond(message, conversation_id, attachments)
        result["activity"] = log_turn(message, result)

        return jsonify(result)

    except Exception:

        app.logger.exception(f"{ASSISTANT_NAME} request failed")

        activity.add("ERROR", "Chat request failed; details are in the log file")

        return jsonify({
            "error": "The AI request failed. The details are in Cortana's log file."
        }), 500


@app.post("/api/chat/stream")
def chat_stream():
    """
    The reply as it is written: one JSON event per line (NDJSON).
    See AssistantCore.respond_stream for the event types. The last
    event is always {"type": "done", ...}.
    """

    message, conversation_id, attachments, error = read_message()

    if error:
        return error

    return ndjson_stream(
        core.respond_stream(message, conversation_id, attachments),
        conversation_id, message
    )


def ndjson_stream(source, conversation_id, log_message, log_source="USER"):
    """A reply's events, one JSON object per line, sent as they happen."""

    def events():

        try:
            for event in source:

                if event["type"] == "done":
                    event["activity"] = log_turn(log_message, event, log_source)

                yield json.dumps(event, ensure_ascii=False, default=str) + "\n"

        except Exception:
            app.logger.exception(f"{ASSISTANT_NAME} stream failed")
            activity.add("ERROR", "Chat request failed; details are in the log file")
            yield json.dumps({
                "type": "done",
                "reply": "The AI request failed. The details are in Cortana's log file.",
                "is_status": True,
                "actions": [],
                "conversation_id": conversation_id,
                "activity": activity.recent(8)
            }) + "\n"

    return Response(
        events(),
        mimetype="application/x-ndjson",
        headers={
            # Send each line right away instead of buffering the reply.
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no"
        }
    )


@app.post("/api/tasks/<int:task_id>/continue")
def continue_task(task_id):
    """
    Internal: the page asks for this right after an approval that let a
    task in the open chat go on by itself (the approval's answer said
    "continue_task"). Streams like /api/chat/stream. The server decides:
    the task must belong to that chat and be allowed to continue by itself
    (checked again, and claimed, when the stream starts).
    """

    data = request.get_json(silent=True) or {}
    conversation_id = data.get("conversation_id")

    if (
        not isinstance(conversation_id, int)
        or isinstance(conversation_id, bool)
        or not core.memory.get_conversation(conversation_id)
    ):
        return jsonify({"error": "Chat not found."}), 404

    if not core.tasks.continuable(task_id, conversation_id):
        return jsonify({"error": "This task can't continue by itself."}), 409

    return ndjson_stream(
        core.continue_stream(task_id, conversation_id),
        conversation_id, f"Task #{task_id} continued after approval", "TASK"
    )


@app.post("/api/tasks/<int:task_id>/ready-note")
def note_task_still_ready(task_id):
    """
    Internal: an approval let this task go on by itself, but the page
    didn't start it (approved in the Actions view, another chat open, or
    the chat busy). Saves the "can be continued, say 'continue'" note in
    the task's chat, once. Starts nothing.
    """

    data = request.get_json(silent=True) or {}
    conversation_id = data.get("conversation_id")

    if (
        not isinstance(conversation_id, int)
        or isinstance(conversation_id, bool)
        or not core.memory.get_conversation(conversation_id)
    ):
        return jsonify({"error": "Chat not found."}), 404

    noted = core.tasks.note_still_ready(task_id, conversation_id)
    return jsonify({
        "noted": noted,
        # still waiting to be picked up (not continued meanwhile elsewhere)
        "ready": core.tasks.continuable(task_id, conversation_id),
    })


# -------------------------
# FILE UPLOADS (attach a file in the chat)
# -------------------------

@app.post("/api/uploads")
def upload_file():
    """Save one attached file to the uploads folder; the chat message refers to it."""

    upload = request.files.get("file")

    if upload is None or not upload.filename:
        return jsonify({"error": "No file received."}), 400

    try:
        saved = core.files.save_upload(upload.filename, upload.read())
    except ToolInputError as error:
        return jsonify({"error": str(error)}), 400

    activity.add("FILE", f"Attached {saved['name']}"[:120])

    return jsonify(saved), 201


# -------------------------
# VOICE (transcription for browsers without their own)
# -------------------------

AUDIO_TYPES = {"audio/webm", "audio/ogg", "audio/mp4", "audio/mpeg", "audio/wav", "audio/x-wav"}
MAX_AUDIO_BYTES = 8 * 1024 * 1024   # a few minutes of compressed speech


@app.post("/api/transcribe")
def transcribe():
    """A voice recording from the page, turned into text with Gemini."""

    recording = request.files.get("audio")

    if recording is None:
        return jsonify({"error": "No recording received."}), 400

    # "audio/webm;codecs=opus" -> "audio/webm"
    mime_type = (recording.mimetype or "").split(";")[0].strip().lower()

    if mime_type not in AUDIO_TYPES:
        return jsonify({"error": "Unsupported recording format."}), 400

    audio = recording.read()

    if not audio:
        return jsonify({"error": "The recording is empty."}), 400

    if len(audio) > MAX_AUDIO_BYTES:
        return jsonify({"error": "The recording is too long. Keep voice messages under a few minutes."}), 400

    if not core.is_configured():
        return jsonify({"error": "Voice needs the Gemini API key (see .env)."}), 503

    language = (request.form.get("language") or "")[:10]

    try:
        text = core.transcribe(audio, mime_type, language)
    except Exception:
        app.logger.exception("Transcription failed")
        return jsonify({"error": "I couldn't turn that recording into text. Please try again."}), 502

    return jsonify({"text": text})


MAX_SPEECH_CHARS = 2000   # one piece of a reply; the page sends it in parts


@app.post("/api/speak")
def speak():
    """
    A piece of a reply read aloud with a Gemini voice or the local voice
    (Heart). The audio streams back as it's made (raw 16-bit mono PCM),
    so she starts talking fast.
    """

    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "").strip()
    voice = str(data.get("voice") or "")

    if not text:
        return jsonify({"error": "Nothing to say."}), 400

    if len(text) > MAX_SPEECH_CHARS:
        return jsonify({"error": "That's too much text to read at once."}), 400

    if voice in LOCAL_VOICES:
        return speak_locally(text, voice)

    if voice not in SPEECH_VOICES:
        return jsonify({"error": "Unknown voice."}), 400

    if not core.can_speak():
        return jsonify({"error": "Gemini voices need the Gemini API key (see .env)."}), 503

    # Get the first piece before answering, so a failure becomes a clear
    # error (the page then falls back to the browser's voice).
    chunks = core.speak_stream(text, voice)
    try:
        first = next(chunks)
    except StopIteration:
        activity.add("VOICE", "Gemini voice sent no audio; used the browser's voice")
        return jsonify({"error": "No audio came back."}), 502
    except SpeechLimitReached as limit:
        retry_after = max(1, int(limit.until - time.time()))
        if not getattr(speak, "limit_noted", False):
            speak.limit_noted = True
            activity.add("VOICE", "Gemini voice daily limit reached; using the browser's voice")
        return jsonify({
            "error": "Gemini's voice limit is reached for now.",
            "retry_after": retry_after,
        }), 429
    except Exception as error:
        app.logger.exception("Speech failed")
        activity.add("VOICE", f"Gemini voice failed ({type(error).__name__}); used the browser's voice")
        return jsonify({"error": "Speech failed."}), 502

    return stream_audio(first, chunks, SPEECH_SAMPLE_RATE, "Gemini voice")


def speak_locally(text, voice):
    if not local_voice.available():
        return jsonify({"error": "The local voice isn't set up (run setup_local_voice.ps1)."}), 503

    chunks = local_voice.speak_stream(text, voice)
    try:
        first = next(chunks)
    except StopIteration:
        return jsonify({"error": "No audio came back."}), 502
    except Exception as error:
        app.logger.exception("Local voice failed")
        activity.add("VOICE", f"Local voice failed ({type(error).__name__}); used the browser's voice")
        return jsonify({"error": "Speech failed."}), 502

    return stream_audio(first, chunks, LOCAL_SAMPLE_RATE, "Local voice")


def stream_audio(first, chunks, sample_rate, label):
    def audio():
        yield first
        try:
            yield from chunks
        except Exception as error:
            app.logger.exception("Speech stopped early")
            activity.add("VOICE", f"{label} stopped early ({type(error).__name__})")
        finally:
            chunks.close()   # stopped listening: lets the voice finish cleanly

    return Response(
        audio(),
        mimetype="audio/l16",
        headers={
            "X-Sample-Rate": str(sample_rate),
            "Cache-Control": "no-store",
        },
    )


# -------------------------
# REMINDERS
# -------------------------

def reminders_due(fired):
    """The reminder clock calls this when reminders go off."""
    for reminder in fired:
        late = " (missed while she was off)" if reminder["missed"] else ""
        activity.add("REMINDER", f"{reminder['text']}{late}")
    threading.Thread(target=announcer.announce, args=(fired,), daemon=True).start()


core.reminders.listeners.append(reminders_due)


def start_background_jobs():
    """Starts the reminder clock (the app and the desktop app call this)."""
    core.reminders.speaks_aloud = announcer.will_speak()
    if core.reminders.speaks_aloud:
        local_voice.warm_up()
    core.reminders.start_clock()


@app.get("/api/reminders")
def list_reminders():
    return jsonify({
        "upcoming": core.reminders.upcoming(),
        "alerts": core.reminders.alerts(),
    })


@app.post("/api/reminders")
def add_reminder():
    data = request.get_json(silent=True) or {}
    try:
        minutes = float(data.get("in_minutes"))
    except (TypeError, ValueError):
        return jsonify({"error": "Give the number of minutes."}), 400
    try:
        reminder = core.reminders.add(data.get("text"), parse_when(in_minutes=minutes))
    except ReminderError as error:
        return jsonify({"error": str(error)}), 400
    activity.add("REMINDER", f"Set: {reminder['text']} ({reminder['when']})")
    return jsonify(reminder), 201


def reminder_change(change, reminder_id):
    reminder = change(reminder_id)
    if reminder is None:
        return jsonify({"error": "That reminder can't be changed (it may be gone already)."}), 404
    return jsonify(reminder)


@app.post("/api/reminders/<int:reminder_id>/done")
def dismiss_reminder(reminder_id):
    return reminder_change(core.reminders.dismiss, reminder_id)


@app.post("/api/reminders/<int:reminder_id>/snooze")
def snooze_reminder(reminder_id):
    return reminder_change(core.reminders.snooze, reminder_id)


@app.delete("/api/reminders/<int:reminder_id>")
def cancel_reminder(reminder_id):
    return reminder_change(core.reminders.cancel, reminder_id)


@app.errorhandler(413)
def upload_too_large(error):
    return jsonify({"error": "That file is too large to attach (max 25 MB)."}), 413


# -------------------------
# CONVERSATIONS
# -------------------------

@app.get("/api/conversations")
def list_conversations():
    return jsonify({"conversations": core.memory.list_conversations()})


@app.get("/api/conversations/<int:conversation_id>")
def get_conversation(conversation_id):
    """One chat with its messages and any actions still awaiting approval."""

    chat = core.memory.get_conversation(conversation_id)

    if not chat:
        return jsonify({"error": "Chat not found."}), 404

    return jsonify({
        "conversation": chat,
        "messages": core.memory.history(
            limit=200, conversation_id=conversation_id
        ),
        "pending": core.actions.pending(conversation_id)
    })


@app.put("/api/conversations/<int:conversation_id>")
def rename_conversation(conversation_id):

    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()

    if not title or len(title) > 60:
        return jsonify({"error": "A chat name must be 1 to 60 characters."}), 400

    if not core.memory.rename_conversation(conversation_id, title):
        return jsonify({"error": "Chat not found."}), 404

    return jsonify({"conversation": core.memory.get_conversation(conversation_id)})


@app.delete("/api/conversations/<int:conversation_id>")
def delete_conversation(conversation_id):

    if not core.memory.delete_conversation(conversation_id):
        return jsonify({"error": "Chat not found."}), 404

    activity.add("CHAT", f"Chat #{conversation_id} deleted")

    return jsonify({"success": True})


# -------------------------
# MEMORY MANAGEMENT
# -------------------------

@app.get("/api/memories")
def get_memories():

    category = request.args.get("category")

    if category and category not in MEMORY_CATEGORIES:
        return jsonify({"error": "Invalid memory category."}), 400

    try:

        limit = min(max(int(request.args.get("limit", 100)), 1), 200)

        memories = core.memory.get_memories(
            category=category,
            limit=limit
        )

        return jsonify({
            "memories": memories,
            "count": len(memories)
        })

    except ValueError:

        return jsonify({"error": "Invalid limit."}), 400

    except Exception:

        app.logger.exception("Memory retrieval failed")

        return jsonify({"error": "Could not retrieve memories."}), 500


@app.post("/api/memories")
def create_memory():

    data = request.get_json(silent=True) or {}

    category = (data.get("category") or "").strip()
    content = (data.get("content") or "").strip()

    if category not in MEMORY_CATEGORIES:
        return jsonify({"error": "Invalid memory category."}), 400

    if not content or len(content) > 500:
        return jsonify({
            "error": "Memory content must contain between 1 and 500 characters."
        }), 400

    try:

        memory_id = core.memory.save_memory(category, content)

        activity.add("MEMORY", f"Memory saved: {category}")

        return jsonify({
            "success": True,
            "id": memory_id,
            "message": "Memory saved successfully."
        }), 201

    except Exception:

        app.logger.exception("Memory creation failed")

        return jsonify({"error": "Could not save memory."}), 500


@app.put("/api/memories/<int:memory_id>")
def update_memory(memory_id):

    data = request.get_json(silent=True) or {}
    content = (data.get("content") or "").strip()

    if not content or len(content) > 500:
        return jsonify({
            "error": "Memory content must contain between 1 and 500 characters."
        }), 400

    try:

        updated = core.memory.update_memory(memory_id, content)

        if not updated:
            return jsonify({"error": "Memory not found."}), 404

        activity.add("MEMORY", f"Memory updated: #{memory_id}")

        return jsonify({
            "success": True,
            "message": "Memory updated successfully."
        })

    except Exception:

        app.logger.exception("Memory update failed")

        return jsonify({"error": "Could not update memory."}), 500


@app.delete("/api/memories/<int:memory_id>")
def delete_memory(memory_id):

    try:

        deleted = core.memory.delete_memory(memory_id)

        if not deleted:
            return jsonify({"error": "Memory not found."}), 404

        activity.add("MEMORY", f"Memory deleted: #{memory_id}")

        return jsonify({
            "success": True,
            "message": "Memory deleted successfully."
        })

    except Exception:

        app.logger.exception("Memory deletion failed")

        return jsonify({"error": "Could not delete memory."}), 500


# -------------------------
# MEMORY APPROVAL CENTER
# -------------------------

@app.get("/api/memory-suggestions")
def get_memory_suggestions():

    try:

        suggestions = core.memory.get_pending_suggestions()

        return jsonify({
            "suggestions": suggestions,
            "count": len(suggestions)
        })

    except Exception:

        app.logger.exception("Suggestion retrieval failed")

        return jsonify({
            "error": "Could not retrieve memory suggestions."
        }), 500


@app.post("/api/memory-suggestions/<int:suggestion_id>/approve")
def approve_memory_suggestion(suggestion_id):

    try:

        result = core.memory.resolve_memory_suggestion(
            suggestion_id,
            approve=True
        )

        if not result["success"]:
            return jsonify({
                "error": result["reason"]
            }), 409

        activity.add(
            "MEMORY",
            f"Memory suggestion #{suggestion_id} approved"
        )

        return jsonify({
            "success": True,
            "message": "Memory update approved successfully."
        })

    except Exception:

        app.logger.exception("Memory approval failed")

        return jsonify({
            "error": "Could not approve memory suggestion."
        }), 500


@app.post("/api/memory-suggestions/<int:suggestion_id>/reject")
def reject_memory_suggestion(suggestion_id):

    try:

        result = core.memory.resolve_memory_suggestion(
            suggestion_id,
            approve=False
        )

        if not result["success"]:
            return jsonify({
                "error": result["reason"]
            }), 409

        activity.add(
            "MEMORY",
            f"Memory suggestion #{suggestion_id} rejected"
        )

        return jsonify({
            "success": True,
            "message": "Memory suggestion rejected."
        })

    except Exception:

        app.logger.exception("Memory rejection failed")

        return jsonify({
            "error": "Could not reject memory suggestion."
        }), 500


# -------------------------
# DOWNLOADED PHOTOS + VIDEOS (gallery in the Memory tab)
# -------------------------

@app.get("/api/media/downloads")
def list_downloads():
    return jsonify({
        "items": core.media.downloaded(),
        "folder": str(core.media.downloads_folder()),
    })


@app.get("/api/media/downloads/<name>")
def show_download(name):
    # Only photos/videos directly inside the downloads folder; send_file
    # handles range requests, so videos can be scrubbed.
    path = core.media.downloaded_path(name)
    if path is None:
        return jsonify({"error": "Not found."}), 404
    response = send_file(path, mimetype=DOWNLOAD_TYPES[path.suffix.lower()], conditional=True)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response.headers["Cache-Control"] = "no-cache"
    return response


DOWNLOAD_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                  ".webp": "image/webp", ".mp4": "video/mp4"}


# -------------------------
# COMPUTER CONTROL (the Computer Control tab)
# -------------------------

@app.get("/api/computer")
def computer_overview():
    computer = core.computer
    apps = computer.apps(refresh=request.args.get("refresh") == "1")
    return jsonify({
        "apps": [{"name": a["name"], "hidden": a["hidden"]} for a in apps],
        "folders": list(FOLDER_NAMES),
        "can_restore_wallpaper": computer.can_restore_wallpaper(),
        "live": not isinstance(computer.system, DrySystem),
    })


@app.post("/api/computer/do")
def computer_do():
    # Buttons on the page; the click is the user's own request. (Power
    # buttons ask "are you sure?" on the page first.)
    data = request.get_json(silent=True) or {}
    computer = core.computer
    actions = {
        "media": lambda: computer.media_key(str(data.get("key", "")), data.get("steps")),
        "volume": lambda: computer.set_volume(data.get("percent", 0)),
        "open_app": lambda: computer.open_app(str(data.get("name", ""))),
        "open_folder": lambda: computer.open_folder(str(data.get("which", ""))),
        "lock": computer.lock,
        "power": lambda: computer.power(str(data.get("kind", ""))),
        "cancel_power": computer.cancel_power,
        "wallpaper": lambda: computer.set_wallpaper(str(data.get("name", ""))),
        "restore_wallpaper": computer.restore_wallpaper,
        "show_download": lambda: computer.show_download(str(data.get("name", ""))),
    }
    action = actions.get(str(data.get("action", "")))
    if action is None:
        return jsonify({"error": "Unknown action."}), 400
    try:
        result = action()
    except (ComputerError, ValueError, TypeError) as error:
        return jsonify({"error": str(error) or "Invalid request."}), 400
    if data.get("action") == "power":
        activity.add("COMPUTER", f"{data.get('kind', '').capitalize()} started from the Computer Control tab")
    return jsonify(result)


@app.post("/api/computer/apps/hidden")
def computer_hide_app():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(core.computer.set_app_hidden(str(data.get("name", "")), bool(data.get("hidden"))))
    except ComputerError as error:
        return jsonify({"error": str(error)}), 404


# -------------------------
# TOOLS + ACTION APPROVAL
# -------------------------

@app.get("/api/tools")
def list_tools():
    return jsonify({
        "tools": core.registry.catalog(),
        "files_dir": str(core.files.root)
    })


@app.get("/api/actions")
def list_actions():

    try:
        limit = min(max(int(request.args.get("limit", 50)), 1), 200)
    except ValueError:
        return jsonify({"error": "Invalid limit."}), 400

    return jsonify({
        "actions": core.actions.recent(limit),
        "pending": core.actions.pending()
    })


@app.post("/api/actions/<int:action_id>/approve")
def approve_action(action_id):

    try:
        action = core.approve_action(action_id)

    except ValueError as error:
        return jsonify({"error": str(error)}), 409

    except Exception:
        app.logger.exception("Action approval failed")
        return jsonify({"error": "Could not run the approved action."}), 500

    activity.add(
        "TOOL",
        f"#{action_id} approved · {action['status'].upper()}"
    )

    answer = {"action": action}
    # The page showing that chat may let the task go on by itself.
    task_id = core.continuable_after(action)
    if task_id is not None:
        answer["continue_task"] = task_id

    return jsonify(answer)


@app.post("/api/actions/<int:action_id>/reject")
def reject_action(action_id):

    try:
        action = core.reject_action(action_id)

    except ValueError as error:
        return jsonify({"error": str(error)}), 409

    activity.add("TOOL", f"#{action_id} rejected")

    return jsonify({"action": action})


# -------------------------
# START SERVER
# -------------------------

if __name__ == "__main__":

    from assistant.logs import SERVER_LOG_NAME, setup_logging
    print(f"Log file: {setup_logging(name=SERVER_LOG_NAME)}")
    print(f"{ASSISTANT_NAME} files folder: {core.files.root}")
    start_background_jobs()

    app.run(
        host="127.0.0.1",
        port=PORT,
        debug=False
    )
