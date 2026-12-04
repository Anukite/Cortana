
import json

from flask import Flask, Response, render_template, request, jsonify

from assistant.core import AssistantCore, ASSISTANT_NAME
from assistant.monitor import get_system_stats
from assistant.activity import ActivityLog


app = Flask(__name__)

core = AssistantCore()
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
    return render_template("index.html", assistant_name=ASSISTANT_NAME)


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

def log_turn(message, result):
    """Add one chat turn to the activity log; returns the recent entries."""

    activity.add("USER", message[:120])

    for action in result.get("actions", []):
        activity.add(
            "TOOL",
            f"#{action['id']} {action['summary'][:90]} · "
            f"{action['status'].upper()}"
        )

    activity.add(ASSISTANT_NAME.upper(), "Response generated")

    return activity.recent(8)


def read_message():
    """
    The message and the chat it belongs to. Without a conversation_id a
    new chat is started. Returns (message, conversation_id, error).
    """

    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()

    if not message:
        return None, None, (jsonify({"error": "Please enter a message."}), 400)

    if len(message) > MAX_MESSAGE_LENGTH:
        return None, None, (jsonify({
            "error": f"Messages can be at most {MAX_MESSAGE_LENGTH} characters."
        }), 400)

    conversation_id = data.get("conversation_id")

    if conversation_id is None:
        return message, core.memory.create_conversation(), None

    if (
        not isinstance(conversation_id, int)
        or isinstance(conversation_id, bool)
        or not core.memory.get_conversation(conversation_id)
    ):
        return None, None, (jsonify({"error": "Chat not found."}), 404)

    return message, conversation_id, None


@app.post("/api/chat")
def chat():
    """The whole reply in one response (kept for scripts and tests)."""

    message, conversation_id, error = read_message()

    if error:
        return error

    try:

        result = core.respond(message, conversation_id)
        result["activity"] = log_turn(message, result)

        return jsonify(result)

    except Exception:

        app.logger.exception(f"{ASSISTANT_NAME} request failed")

        activity.add("ERROR", "Chat request failed; see terminal")

        return jsonify({
            "error": "The AI request failed. Check the terminal and API configuration."
        }), 500


@app.post("/api/chat/stream")
def chat_stream():
    """
    The reply as it is written: one JSON event per line (NDJSON).
    See AssistantCore.respond_stream for the event types. The last
    event is always {"type": "done", ...}.
    """

    message, conversation_id, error = read_message()

    if error:
        return error

    def events():

        try:
            for event in core.respond_stream(message, conversation_id):

                if event["type"] == "done":
                    event["activity"] = log_turn(message, event)

                yield json.dumps(event, ensure_ascii=False, default=str) + "\n"

        except Exception:
            app.logger.exception(f"{ASSISTANT_NAME} stream failed")
            activity.add("ERROR", "Chat request failed; see terminal")
            yield json.dumps({
                "type": "done",
                "reply": "The AI request failed. Check the terminal and API configuration.",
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

    return jsonify({"action": action})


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

    print(f"{ASSISTANT_NAME} files folder: {core.files.root}")

    app.run(
        host="127.0.0.1",
        port=PORT,
        debug=False
    )
