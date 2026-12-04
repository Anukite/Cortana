# J.A.R.V.I.S. — Local AI Assistant

A small local-first assistant: Python + Flask + SQLite + HTML/CSS, using
Google Gemini for AI replies. It provides a HUD-style chat interface, live
system stats, persistent conversation history, long-term memory with an
approval center, and a few read-only tools. AI replies require a Gemini API key.

## Requirements

- Windows 10/11
- Python 3.11 or newer
- A Google Gemini API key (optional until you want AI responses)

## Run

1. Extract the project into a folder such as `C:\JARVIS`.
2. Double-click `run_windows.bat`.
3. On first run, the script creates a virtual environment, installs dependencies,
   and creates `.env` from `.env.example`.
4. Open the local address shown in the terminal: `http://127.0.0.1:5000`.
5. To enable AI, open `.env`, set `GEMINI_API_KEY` and `GEMINI_MODEL`
   (optionally `GEMINI_FALLBACK_MODEL`), save, and restart J.A.R.V.I.S.

## Configuration (`.env`)

| Variable                | Required | Purpose                                                       |
| ----------------------- | -------- | ------------------------------------------------------------- |
| `GEMINI_API_KEY`        | yes      | Your Gemini API key                                           |
| `GEMINI_MODEL`          | yes      | Model ID used for chat and memory extraction                  |
| `GEMINI_FALLBACK_MODEL` | no       | Model tried when the primary one is overloaded or unavailable |

The model IDs must be ones enabled for your API key. If a model is not
available to you, replace it with one listed in Google AI Studio.

## Features

- **Chat** with the last 12 messages as context.
- **Tools (read-only):** system stats, current time, memory search. The model
  can only call tools in the registry in `assistant/core.py`.
- **Long-term memory:** after each reply, facts you state are extracted in the
  background (categories: preference, project, decision, learning). Sensitive
  content (passwords, keys, emails, long numbers) is filtered out.
- **Memory approval center:** if a new fact looks like an update to an existing
  memory, it is not overwritten; a suggestion appears for you to approve or reject.

## Important

- Keep `.env` private. Never share your API key or commit `.env` to source control.
- The server binds to 127.0.0.1, so it is only available on this computer by default.
- This app does not control your mouse, keyboard, files, email, or other apps.
- New tools will be added individually, with explicit permissions and
  confirmation for consequential actions.

## Current structure

- `app.py` — local web server, chat, status and memory endpoints
- `assistant/core.py` — Gemini coordination, tool calling, memory extraction
- `assistant/memory.py` — SQLite conversation history, memories, suggestions
- `assistant/monitor.py` — CPU/RAM/disk stats
- `assistant/activity.py` — in-memory activity log shown in the HUD
- `templates/` — interface structure
- `static/` — interface styling
- `jarvis_memory.db` — local database (created on first run)
