
from flask import Flask, render_template, request, jsonify

from assistant.core import JarvisCore
from assistant.monitor import get_system_stats
from assistant.activity import ActivityLog


app = Flask(__name__)

jarvis = JarvisCore()
activity = ActivityLog()

activity.add("SYSTEM", "J.A.R.V.I.S. interface initialized")


MEMORY_CATEGORIES = {
    "preference",
    "project",
    "decision",
    "learning"
}


# -------------------------
# MAIN DASHBOARD
# -------------------------

@app.get("/")
def home():
    return render_template("index.html")


# -------------------------
# SYSTEM STATUS
# -------------------------

@app.get("/api/status")
def status():

    return jsonify({
        "system": get_system_stats(),
        "ai_configured": jarvis.is_configured(),
        "voice": "not_connected",
        "activity": activity.recent(8)
    })


# -------------------------
# CHAT
# -------------------------

@app.post("/api/chat")
def chat():

    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()

    if not message:
        return jsonify({"error": "Please enter a message."}), 400

    try:

        result = jarvis.respond(message)

        activity.add("USER", message[:120])
        activity.add("JARVIS", "Response generated")

        result["activity"] = activity.recent(8)

        return jsonify(result)

    except Exception:

        app.logger.exception("J.A.R.V.I.S. request failed")

        activity.add("ERROR", "Chat request failed; see terminal")

        return jsonify({
            "error": "The AI request failed. Check the terminal and API configuration."
        }), 500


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

        memories = jarvis.memory.get_memories(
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

        memory_id = jarvis.memory.save_memory(category, content)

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

        updated = jarvis.memory.update_memory(memory_id, content)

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

        deleted = jarvis.memory.delete_memory(memory_id)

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

        suggestions = jarvis.memory.get_pending_suggestions()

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

        result = jarvis.memory.resolve_memory_suggestion(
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

        result = jarvis.memory.resolve_memory_suggestion(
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
# START SERVER
# -------------------------

if __name__ == "__main__":

    app.run(
        host="127.0.0.1",
        port=5000,
        debug=False
    )
