J.A.R.V.I.S. V2.0 HUD UPDATE

1. Stop the currently running app: click its terminal and press CTRL+C.
2. Extract this ZIP into your existing JARVIS_V1 folder.
3. Allow Windows to replace the existing files when prompted.
4. Open CMD in that folder.
5. Activate your existing environment:
   .venv\Scripts\activate
6. Install the added dependency:
   python -m pip install -r requirements.txt
7. Start the app:
   python app.py
8. Refresh http://127.0.0.1:5000 using CTRL+F5.

The dashboard shows actual CPU, RAM and disk usage from your PC.
The voice, memory department controls, automation and computer control are
not implemented yet; they are clearly marked as planned/not connected.
AI replies require a valid API key and model configured in the local .env.
Keep .env private. Do not share your API key.
