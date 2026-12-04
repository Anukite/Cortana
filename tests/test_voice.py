"""Voice: only female voices are ever used, the best one comes first, and replies are spoken sentence by sentence.

The page's own voice code is cut out of templates/index.html and run in
Node.js against realistic voice lists (Windows, Edge and Chrome names).
"""

from helpers import check, finish, PROJECT_ROOT, TEMP_DIR  # must be the first import

import json
import shutil
import subprocess

template = (PROJECT_ROOT / "templates" / "index.html").read_text(encoding="utf-8")


def cut(start, end):
    return template[template.index(start):template.index(end)]


page_code = "\n".join([
    cut("const FEMALE_VOICE", "let voiceList"),
    cut("function femaleVoices", "function currentVoice"),
    cut("function speakableText", "function setSpeakingState"),
    cut("function feedSpeech", "function stopSpeaking"),
])

VOICES = [
    # Windows (local)
    ("Microsoft David - English (United States)", "en-US", True),
    ("Microsoft Mark - English (United States)", "en-US", True),
    ("Microsoft Zira - English (United States)", "en-US", True),
    # Edge (online, natural)
    ("Microsoft Aria Online (Natural) - English (United States)", "en-US", False),
    ("Microsoft Guy Online (Natural) - English (United States)", "en-US", False),
    ("Microsoft AvaMultilingual Online (Natural) - English (United States)", "en-US", False),
    ("Microsoft AndrewMultilingual Online (Natural) - English (United States)", "en-US", False),
    ("Microsoft Ryan Online (Natural) - English (United Kingdom)", "en-GB", False),
    ("Microsoft Sonia Online (Natural) - English (United Kingdom)", "en-GB", False),
    ("Microsoft Katja Online (Natural) - German (Germany)", "de-DE", False),
    ("Microsoft Conrad Online (Natural) - German (Germany)", "de-DE", False),
    ("Microsoft Anila Online (Natural) - Albanian (Albania)", "sq-AL", False),
    ("Microsoft Ilir Online (Natural) - Albanian (Albania)", "sq-AL", False),
    # Chrome (online)
    ("Google US English", "en-US", False),
    ("Google UK English Female", "en-GB", False),
    ("Google UK English Male", "en-GB", False),
]
MALE_NAMES = ["David", "Mark", "Guy", "Andrew", "Ryan", "Conrad", "Ilir", "English Male"]

harness = f"""
const VOICES = {json.dumps([{"name": n, "lang": l, "localService": local} for n, l, local in VOICES])};
let LANG = "en-US";
const $ = () => ({{ value: LANG }});
let synth = {{ getVoices: () => VOICES }};
let speakReplies = false;
let speakThisTurn = false;
let voiceList = [1];
let speechBuffer = "";
const spoken = [];
const speakSentence = (s) => spoken.push(s.trim());

{page_code}

const out = {{}};
for (const lang of ["en-US", "de-DE", "sq-AL"]) {{
  LANG = lang;
  out[lang] = femaleVoices().map((v) => v.name);
}}

// Only Windows' own voices (what this PC has without Edge).
synth = {{ getVoices: () => VOICES.filter((v) => v.localService) }};
LANG = "en-US";
out.windowsOnly = femaleVoices().map((v) => v.name);

// No female voice at all: nothing is chosen (never a male fallback).
synth = {{ getVoices: () => VOICES.filter((v) => /David|Mark|Guy/.test(v.name)) }};
out.onlyMale = femaleVoices().map((v) => v.name);

// A typed message with "Read replies" off: nothing is spoken.
feedSpeech("Typed reply. ");
out.typedSilent = spoken.length === 0;

// A spoken message: the reply is spoken even with "Read replies" off.
speakThisTurn = true;

// Streaming: pieces arrive mid-word and mid-sentence.
for (const piece of ["Hello Chief", ". The version is 3", ".15 and it's", " ready! Next step", ":\\n- check **logs**\\nDone"]) {{
  feedSpeech(piece);
}}
out.beforeFlush = [...spoken];
flushSpeech();
out.spoken = spoken;

out.clean = speakableText("**Bold** see [the docs](https://x.org/a) or https://y.org now. `code` ```py\\nprint(1)\\n``` # Title");
console.log(JSON.stringify(out));
"""

node = shutil.which("node")

if not node:
    print("SKIP voice checks (Node.js not installed)")
    finish()

script = TEMP_DIR / "voice-test.js"
script.write_text(harness, encoding="utf-8")
run = subprocess.run([node, str(script)], capture_output=True, text=True, encoding="utf-8")

if run.returncode != 0:
    print(run.stderr[-800:])
    check("voice code runs", False)
    finish()

out = json.loads(run.stdout)

every_list = out["en-US"] + out["de-DE"] + out["sq-AL"] + out["windowsOnly"]
check("no male voice is ever offered",
      not any(male in name for name in every_list for male in MALE_NAMES))
check("all female voices are found (incl. 'Multilingual' names and Chrome's)",
      {"Microsoft Zira - English (United States)",
       "Microsoft AvaMultilingual Online (Natural) - English (United States)",
       "Google US English", "Google UK English Female",
       "Microsoft Katja Online (Natural) - German (Germany)"} <= set(out["en-US"]))
check("English: a natural female voice is the default",
      out["en-US"][0] in ("Microsoft Aria Online (Natural) - English (United States)",
                          "Microsoft AvaMultilingual Online (Natural) - English (United States)"))
check("German: Katja first", out["de-DE"][0].startswith("Microsoft Katja"))
check("Albanian: Anila first", out["sq-AL"][0].startswith("Microsoft Anila"))
check("only Windows voices: Zira", out["windowsOnly"] == ["Microsoft Zira - English (United States)"])
check("only male voices installed: none chosen", out["onlyMale"] == [])

check("typed message with 'Read replies' off: reply stays silent", out["typedSilent"])

check("sentences are spoken as soon as they're complete",
      out["beforeFlush"][:2] == ["Hello Chief.", "The version is 3.15 and it's ready!"])
check("a number like 3.15 isn't cut in half", not any(s.endswith("3.") for s in out["spoken"]))
check("the rest is spoken when the reply ends", out["spoken"][-1] == "Done")
check("speech text has no markdown, links or code",
      out["clean"] == "Bold see the docs or now. code (code shown on screen) Title")

finish()
