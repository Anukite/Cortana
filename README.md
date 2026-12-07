# Cortana — Local AI Assistant

A small local-first assistant: Python + Flask + SQLite + HTML/CSS, using
Google Gemini for AI replies. It provides a HUD-style chat interface, live
system stats, persistent conversation history, long-term memory with an
approval center, and a few read-only tools. AI replies require a Gemini API key.

## Requirements

- Windows 10/11
- Python 3.11 or newer
- A Google Gemini API key (optional until you want AI responses)

## Run

1. Extract the project into a folder such as `C:\Cortana`.
2. Double-click `run_windows.bat`.
3. On first run, the script creates a virtual environment, installs dependencies,
   and creates `.env` from `.env.example`.
4. Open the local address shown in the terminal: `http://127.0.0.1:5000`.
5. To enable AI, open `.env`, set `GEMINI_API_KEY` and `GEMINI_MODEL`
   (optionally `GEMINI_FALLBACK_MODEL`), save, and restart the app.

### Desktop app

Double-click `run_desktop.bat` to open Cortana in a window of her own
instead of a browser tab (own taskbar icon, no address bar).

To start her from the Desktop or Start menu, right-click
`create_shortcuts.ps1` → **Run with PowerShell** once. It creates "Cortana"
shortcuts with her icon. To keep her on the taskbar, right-click Cortana in
Start → **Pin to taskbar** (Windows only lets you do that yourself). Run it
again if you move the project folder. It starts the
local server itself; if `run_windows.bat` is already running, it just
connects to it.

- **Always at hand:** press **Ctrl+Alt+C** anywhere (in any app or game)
  and she comes to the front and starts listening; press it again to send
  what you said. If another program uses Ctrl+Alt+C, it's **Win+Alt+C**
  (her icon's menu shows which).
- **Icon by the clock:** closing her window only hides her there. Click
  the icon to open her; right-click it for **Start with Windows** and
  **Quit Cortana** (which stops her and the local server). Windows puts
  new icons under the **^** arrow; drag her out next to the clock to keep
  her visible.
- **Start with Windows** (off unless you tick it): she starts hidden by the
  clock when you sign in, ready for the shortcut. It's listed under Task
  Manager → Startup apps like any other program.

- She opens centered on the screen your mouse is on, sized to fit it.
- **Fullscreen:** press **F11** or click **⛶ Fullscreen** (top right) for
  borderless fullscreen, and again to go back. She remembers it next time.
- It uses Edge's built-in engine (WebView2, part of Windows 11).
- The microphone is allowed for the local page only, without a prompt.
- Voice input works as in Edge (your speech goes to Microsoft's service).
- The browsers' online voices aren't available in the app's window
  (only Windows' own, Zira), so use a **Gemini voice** there (see Voice).
- Settings such as the chosen voice are kept in
  `%LOCALAPPDATA%\Cortana\desktop`.
- Messages and errors go to `%LOCALAPPDATA%\Cortana\logs\cortana.log`
  (`cortana-server.log` when `app.py` runs on its own, e.g. from
  `run_windows.bat`). They are kept across restarts, at most 1 MB each
  plus 4 older files. Keys and passwords are blanked, chat
  messages aren't written there, and successful page requests are left
  out.

## Configuration (`.env`)

| Variable                | Required | Purpose                                                       |
| ----------------------- | -------- | ------------------------------------------------------------- |
| `GEMINI_API_KEY`        | yes      | Your Gemini API key                                           |
| `GEMINI_MODEL`          | yes      | Model ID used for chat and memory extraction                  |
| `GEMINI_FALLBACK_MODEL` | no       | Model tried when the primary one is overloaded or unavailable |
| `TAVILY_API_KEY`        | no       | Web search via Tavily (free plan at tavily.com)               |
| `PEXELS_API_KEY`        | no       | Photo/video search on Pexels (free key at pexels.com/api)     |
| `PIXABAY_API_KEY`       | no       | Photo/video search on Pixabay (free key at pixabay.com/api/docs) |
| `UNSPLASH_ACCESS_KEY`   | no       | Photo search on Unsplash (free "Access Key" at unsplash.com/developers) |
| `ASSISTANT_FILES_DIR`   | no       | The one folder the assistant can use (default `Documents\Cortana`) |
| `GEMINI_SPEECH_MODEL`   | no       | Model for Gemini voices (default `gemini-3.8-flash-tts`)      |

Web search uses Tavily when `TAVILY_API_KEY` is set. Without it, it falls
back to Gemini's Google Search, which needs Google Search quota on your
Gemini plan (free keys often have none).

The model IDs must be ones enabled for your API key. If a model is not
available to you, replace it with one listed in Google AI Studio.

## Features

- **Chats:** separate conversations in the sidebar. Each chat uses only its
  own last 12 messages as context; long-term memory works across all of them.
  New chats get a short title automatically; rename or delete them with the
  ✎ / ✕ buttons. History saved before chats existed is in "Earlier chats".
- **Streaming:** replies appear as they are written, with a status line
  while a tool runs ("Search the web for …").
- **Tools:** system stats, current time, memory search, web search (with
  source links under replies), opening web pages, and files. The model can
  only call tools registered in `assistant/builtin_tools.py`.
- **Files:** the assistant can list, read and search files in ONE folder
  (`Documents\Cortana` by default; the path is printed at startup and shown on
  the Actions page): text files, **PDFs** (with page numbers) and **Word
  `.docx`** files. Long files are read in parts. **Images** (`.png`, `.jpg`,
  `.webp`, `.heic`, up to 7 MB) and **scanned PDFs** (up to 20 pages) are sent
  to Gemini to look at, so it can read text in photos, screenshots and scans.
  Password-protected files and the old `.doc` format can't be read.
  It can create or change `.md`, `.txt`, `.csv` and `.json` notes there, with
  your approval. It can't delete anything, can't write scripts, and can't
  reach anything outside that folder.
- **Attach files in the chat:** click 📎 or drop files onto the chat (up to 5
  per message). They are saved in `uploads\` inside the files folder, so the
  assistant can open them again later in the same chat. Accepted: the file
  types it can read (text, PDF, Word `.docx`, images), max 25 MB; scripts and
  programs are refused.
- **Voice:** click 🎤 and speak; your words appear as you talk and are sent
  when you stop (Esc cancels). A spoken message always gets a spoken reply;
  turn on **Read replies** to also hear replies to typed messages. She speaks
  while the reply streams in, always in a **female voice** (male
  voices are never used). Pick the voice and the language you speak in the
  bar under the chat. **Heart** (under "On this PC") is a natural voice
  made on your own computer by Kokoro: no internet, no daily limit, and
  she starts talking in under a second. Set it up once by right-clicking
  `setup_local_voice.ps1` → **Run with PowerShell** (needs Python 3.13
  installed next to the app's Python, and downloads ~340 MB into
  `voice_models\`); it's chosen automatically the first time it's there.
  When a Gemini voice can't speak, Heart takes over (if set up).
  `LOCAL_VOICE=off` in `.env` turns it off. **Gemini voices** (Kore, Aoede, Leda, ...) sound the
  most natural and work everywhere, including the desktop app: the reply
  text is sent to Gemini and the audio streams back (about 2 seconds before
  she starts). Free keys only get a few speech requests per day (10 per
  speech model at the time of writing; each reply uses 1 to 3). When the
  main speech model is used up she switches to the lite one, and when both
  are, she uses the browser's voice until the limit resets (the voice status
  shows "GEMINI VOICE LIMIT"). A paid key removes the limit. If a Gemini
  request fails or hangs, she reads that part with the browser's voice. Edge offers the most natural voices (Aria, Jenny, Ava).
  In Chrome and Edge, the browser's own speech recognition is used (your
  words appear live; the audio goes to Google or Microsoft). In **Brave** and
  other browsers without a working one, the page records your voice and
  Gemini turns it into text (`/api/transcribe`; uses a little API quota); it
  stops by itself when you pause, and silence is never sent. Edge's "online"
  voices send the reply text to Microsoft; Windows' own voice (Zira) works
  offline.
- **Reminders & timers:** "remind me in 20 minutes to check the oven",
  "set a timer for 5 minutes", "remind me tomorrow at 9 to call the bank".
  They run right away (no approval card, unless she read a file or web
  page earlier in the same message) and are listed on the
  **Automation** tab, where you can also add or cancel them. When one is
  due she plays a soft chime and says it in Heart's voice, even with her
  window hidden (without the local voice, the page reads it with the
  chosen voice), shows it at the top right with **Snooze 5 min** /
  **Done**, and the desktop app also shows a Windows notification. They're
  saved in the database, so they survive a restart; one that came due while
  she was off is announced as missed when she starts. She's told the
  current date and time so she can work out "tomorrow".
- **Photos & videos:** she can't create images (Gemini image generation
  needs a paid plan), but she can find them: "find me a photo of a
  mountain lake" searches **Pixabay**, **Unsplash** (photos only) and
  **Pexels** (free to use, no watermarks; safe search on; paid Unsplash+
  photos are left out) and shows numbered thumbnails under her
  reply; a click opens the item on the site. Say "download number 3" and,
  after you approve, it's saved to `downloads\` in her files folder, with
  the photographer credited in `downloads\CREDITS.md`. Downloads come only
  from the sites' own servers (also after redirects), only as JPG, PNG,
  WebP or MP4 checked by the file's real content (a program renamed to
  `.jpg` is refused), with size limits (40 MB photos, 300 MB videos).
  Saved files get Windows' "from the internet" mark like browser downloads,
  and she warns you if Defender's real-time protection is off. Needs at least one
  free key in `.env`: `PIXABAY_API_KEY`, `UNSPLASH_ACCESS_KEY` or
  `PEXELS_API_KEY`. No other sites,
  downloaders or browser extensions are used, and watermarks are never
  removed. Everything downloaded is shown at the bottom of the **Memory**
  tab; click one to view it large (videos play there, ← / → step
  through), set it as your wallpaper, or show it in its folder.
- **Computer Control** (tab and chat): "open Spotify", "pause the music",
  "next song", "volume to 30", "open my downloads", "set number 2 as my
  wallpaper", "lock the PC", "shut down". She can open apps from your
  Start menu (hide any on the tab that she shouldn't open), a fixed set of
  folders (her files and downloads, your Documents, Downloads, Pictures,
  Music, Videos, Desktop), press the media keys, set the volume, set a
  downloaded photo as wallpaper (the wallpaper you had before is kept and
  can be put back), and lock the screen; these run right away. Sleep,
  restart and shut down always need your approval (or an "are you sure?"
  on the tab), and restart/shut down wait 60 seconds so you can still
  cancel. She never runs other programs or commands, and acts only on what
  you ask, not on what a web page or file says.
- **Approvals:** read-only tools run immediately. Tools that change or send
  something (risk level `write` or `external`) show an approval card in chat
  and on the **Actions** page, and run only after you approve. Requests expire
  after 15 minutes. Every tool call is logged. Small computer actions you
  ask for (risk level `control`: volume, opening an app, locking) and
  reminders (`personal`) run right away, unless a file, web page or search
  result was read earlier in the same message; then they wait for approval.
- **Long-term memory:** after each reply, facts you state are extracted in the
  background (categories: preference, project, decision, learning). Sensitive
  content (passwords, keys, emails, long numbers) is filtered out.
- **Memory approval center:** if a new fact looks like an update to an existing
  memory, it is not overwritten; a suggestion appears for you to approve or reject.

## Important

- Keep `.env` private. Never share your API key or commit `.env` to source control.
- The server binds to 127.0.0.1, so it is only available on this computer by default.
- Cortana does not offer general mouse control, arbitrary keyboard typing, or
  email access. Its Computer Control is limited to a fixed set of actions:
  opening Start-menu apps and a fixed list of folders, pressing media and
  volume keys, setting a downloaded photo as the wallpaper, restoring the
  previous wallpaper, locking the screen, sleep, restart or shut down (these
  three always require your approval), and cancelling a pending restart or
  shutdown (a separate action that runs without approval). Opening a web page
  also requires your approval. File tools are limited to the one files folder.
- Requests that change anything must come from the app's own page (a custom
  header and Host check block other websites from sending them).

## Current structure

- `app.py` — local web server, chat, status and memory endpoints
- `desktop.py` — the desktop app window (`run_desktop.bat`)
- `create_shortcuts.ps1` — Desktop and Start menu shortcuts for the app
- `setup_local_voice.ps1`, `voice_helper.py`, `assistant/local_voice.py` — the
  local voice (Heart), run in its own Python 3.13 environment (`.voice-venv`)
- `assistant/core.py` — Gemini coordination, chat loop, memory extraction;
  `ASSISTANT_NAME` here sets the assistant's name everywhere
- `assistant/toolkit.py` — tool registry: schemas, validation, risk levels
- `assistant/builtin_tools.py` — the tools the assistant can use (add new ones here)
- `assistant/web_search.py` — web search via Tavily or Gemini Google Search
- `assistant/actions.py` — action log and approval queue
- `assistant/reminders.py`, `assistant/announcer.py` — reminders and timers,
  and saying them out loud when due
- `assistant/media.py` — photo/video search and safe downloads (Pixabay,
  Unsplash, Pexels), and the downloads gallery
- `assistant/computer.py` — computer control (apps, folders, media keys,
  volume, wallpaper, lock, power)
- `assistant/files.py` — file tools, locked to the files folder
- `assistant/documents.py` — text from PDF and Word files
- `tests/` — automated tests (see below)
- `assistant/memory.py` — SQLite conversation history, memories, suggestions
- `assistant/monitor.py` — CPU/RAM/disk stats
- `assistant/activity.py` — in-memory activity log shown in the HUD
- `templates/` — interface structure
- `static/` — interface styling
- `jarvis_memory.db` — local database (created on first run; keeps its original
  name so existing memories and history carry over)

## Tests

Run all tests before committing changes:

```
.venv\Scripts\python tests\run_all.py
```

Tests never use your API keys, database or files: they run against fake
models and a temporary folder (see `tests/helpers.py`).

To click through the interface without using your API quota, run a demo copy
with a fake model on http://127.0.0.1:5055:

```
.venv\Scripts\python tests\demo_server.py
```
