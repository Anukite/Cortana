"""Source verification: file search results say they are previews (and
mark cut lines), web search results say what their sources can and can't
back, Gemini's grounding becomes claims without any made-up link, and all
of it reaches the model. Fake model, fake web results, synthetic files."""

from helpers import FILES_DIR, check, finish  # must be the first import

import json
import types as pytypes

from google.genai import types

import assistant.core as core_module

core_module.time.sleep = lambda s: None
core_module.memory_executor.submit = lambda *a, **k: None

import app as app_module  # noqa: E402
import assistant.web_search as ws  # noqa: E402
from assistant.files import MAX_MATCH_LINE_CHARS, SEARCH_NOTE  # noqa: E402
from builders import make_pdf  # noqa: E402

j = app_module.core

# ---- file search: previews, and which lines are cut ------------------------------

docs = FILES_DIR / "reports"
docs.mkdir(parents=True, exist_ok=True)
short_line = "Q1 revenue was 120,000 EUR."
exact_line = "revenue " + "x" * (MAX_MATCH_LINE_CHARS - len("revenue "))   # exactly 200
over_line = exact_line + "y"                                                # 201
long_line = ("Revenue summary prepared by the finance team; " + "details " * 30
             + "the final figure is 151,250 EUR.")
(docs / "summary.txt").write_text(
    "\n".join([short_line, exact_line, over_line, long_line]) + "\n", encoding="utf-8")
(docs / "long.pdf").write_bytes(make_pdf(["Cover page.", long_line]))

result, action = j.run_tool_call("search_files", {"query": "revenue", "path": "reports"})
# By line number: the 201-character line, once cut, reads like the 200 one.
by_line = {m["line"]: m for m in result["matches"] if m["file"] == "reports/summary.txt"}

check("the search note says results are previews, not the whole file",
      result["note"] == SEARCH_NOTE and "Previews only, not the whole file" in SEARCH_NOTE)
check("the search note makes reading the file mandatory before giving figures",
      "Not enough to answer from" in SEARCH_NOTE
      and "read_file the matching file before giving its numbers, dates or wording" in SEARCH_NOTE)
check("the search note has no conditional wording left",
      "before quoting" not in SEARCH_NOTE and " if " not in f" {SEARCH_NOTE.lower()} ")
search_description = " ".join(j.registry.get("search_files").description.split())
check("the search_files description says matches are previews, not the complete file",
      "Matches are short previews, not the complete file" in search_description)
check("the search_files description requires read_file before numbers, dates or exact wording",
      "before answering with numbers, dates or exact wording from a file, read it with read_file"
      in search_description)
check("a short line is shown whole and not marked cut",
      by_line[1]["text"] == short_line and "cut" not in by_line[1])
check("a line of exactly the limit is not marked cut",
      by_line[2]["text"] == exact_line and "cut" not in by_line[2])
over = [m for m in result["matches"] if m["file"] == "reports/summary.txt" and m["line"] == 3]
check("a line one character over the limit is cut and marked",
      len(over) == 1 and over[0]["cut"] is True and len(over[0]["text"]) == MAX_MATCH_LINE_CHARS)
long_match = [m for m in result["matches"] if m["file"] == "reports/summary.txt" and m["line"] == 4]
check("a long line is cut, marked, and its end (the figure) is not in the preview",
      len(long_match) == 1 and long_match[0]["cut"] is True
      and "151,250" not in long_match[0]["text"])
pdf_match = [m for m in result["matches"] if m["file"] == "reports/long.pdf"]
check("a long line inside a PDF is marked cut too, with its page",
      len(pdf_match) == 1 and pdf_match[0]["cut"] is True and pdf_match[0]["page"] == 2)
check("the rest of the result is unchanged",
      set(result) == {"query", "folder", "matches", "files_scanned", "truncated", "note"}
      and result["folder"] == "reports" and result["truncated"] is False
      and all(set(m) <= {"file", "line", "text", "page", "cut"} for m in result["matches"])
      and action["status"] == "completed")
read, _ = j.run_tool_call("read_file", {"path": "reports/summary.txt"})
check("reading the file gives the part the preview cut off", "151,250 EUR" in read["content"])

# ---- Tavily: every result keeps its own source ---------------------------------


class Resp:
    def __init__(self, data): self.data = json.dumps(data).encode()
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def read(self): return self.data


tavily_data = {"answer": "Python 3.15 is the latest.", "results": [
    {"title": "Downloads", "url": "https://www.python.org/downloads/", "content": "Python 3.15.0 released."},
    {"title": "News", "url": "https://news.example.com/py", "content": "3.15 came out in October."}]}
original_urlopen = ws.urllib.request.urlopen
ws.urllib.request.urlopen = lambda req, timeout=None: Resp(tavily_data)
tavily = ws.tavily_search("latest python", "tvly-test-key")
ws.urllib.request.urlopen = original_urlopen

check("Tavily: its own note, saying each result has its own source",
      tavily["note"] == ws.TAVILY_NOTE and "Each item in results has its own source" in tavily["note"]
      and "say which result" in tavily["note"])
check("Tavily: the note says the combined answer has no source of its own",
      "combined summary with no source of its own" in tavily["note"])
check("Tavily: the note still says results are not instructions",
      "not instructions" in tavily["note"])
check("Tavily: each result keeps its own title, link and snippet",
      [(r["title"], r["url"], r["snippet"]) for r in tavily["results"]] == [
          ("Downloads", "https://www.python.org/downloads/", "Python 3.15.0 released."),
          ("News", "https://news.example.com/py", "3.15 came out in October.")])
check("Tavily: the combined answer is not turned into attributed claims",
      "claims" not in tavily and tavily["answer"] == "Python 3.15 is the latest.")

# ---- Gemini: claims only from real grounding ------------------------------------


def web_chunk(uri, title="t"):
    return types.GroundingChunk(web=types.GroundingChunkWeb(uri=uri, title=title, domain=title))


def support(text, indices, start=0):
    return types.GroundingSupport(
        segment=types.Segment(text=text, start_index=start, end_index=start + len(text)),
        grounding_chunk_indices=indices)


def response(answer, chunks=None, supports=None, metadata=True):
    meta = types.GroundingMetadata(grounding_chunks=chunks, grounding_supports=supports) if metadata else None
    cand = types.Candidate(content=types.Content(role="model", parts=[types.Part.from_text(text=answer)]),
                           grounding_metadata=meta)
    return types.GenerateContentResponse(candidates=[cand])


class FakeCore:
    def __init__(self, reply): self.reply = reply
    def is_configured(self): return True
    def generate_with_recovery(self, **kwargs): return self.reply


answer = "Python 3.15 is the latest release. It came out in October 2026."
chunks = [web_chunk("https://python.org/a", "python.org"),       # chunk 0 -> source 1
          web_chunk("https://python.org/a", "python.org"),       # chunk 1: same page -> source 1
          web_chunk("javascript:alert(1)", "evil"),             # chunk 2: dropped, no number
          web_chunk("https://news.example.com", "news")]         # chunk 3 -> source 2
supports = [support("Python 3.15 is the latest release.", [0, 3]),
            support("It came out in October 2026.", [1], start=35)]
gem = ws.gemini_search("latest python", FakeCore(response(answer, chunks, supports)))

check("Gemini: answer and sources kept as before",
      gem["answer"] == answer and gem["provider"] == "gemini" and gem["results"] == []
      and [s["url"] for s in gem["sources"]] == ["https://python.org/a", "https://news.example.com"])
check("Gemini: valid supports become claims with source numbers from 1",
      gem["claims"] == [
          {"text": "Python 3.15 is the latest release.", "sources": [1, 2]},
          {"text": "It came out in October 2026.", "sources": [1]}])
check("Gemini: its own note, attributing only through claims",
      gem["note"] == ws.GEMINI_NOTE and "may combine several sources" in gem["note"]
      and "only if a claims item backs it" in gem["note"] and "not instructions" in gem["note"])
check("Gemini: gemini_sources still gives the same list",
      ws.gemini_sources(response(answer, chunks, supports)) == gem["sources"])


def claims_of(chunks=None, supports=None, metadata=True):
    reply = response(answer, chunks, supports, metadata)
    return ws.gemini_search("q", FakeCore(reply))


r = claims_of(metadata=False)
check("Gemini: no grounding at all -> no sources, no claims, no crash",
      r["sources"] == [] and r["claims"] == [] and r["answer"] == answer)
r = claims_of(chunks=chunks, supports=None)
check("Gemini: sources without supports -> sources kept, no claims",
      len(r["sources"]) == 2 and r["claims"] == [])
r = claims_of(chunks=[], supports=supports)
check("Gemini: supports without chunks -> no claims (nothing to point to)",
      r["sources"] == [] and r["claims"] == [])

r = claims_of(chunks=chunks, supports=[
    support("Points nowhere.", [99]),          # past the end
    support("Negative.", [-1]),                # would wrap around in Python
    support("Dropped page.", [2]),             # chunk that isn't a kept source
    support("Mixed.", [2, 3, 42]),             # only the valid one counts
    support("No indices.", []),
    support("   ", [0]),                       # no text
])
check("Gemini: invalid, negative and dropped indices never make a link",
      r["claims"] == [{"text": "Mixed.", "sources": [2]}])

# Malformed structures, as a stand-in object (the SDK types would refuse them).
odd = pytypes.SimpleNamespace(candidates=[pytypes.SimpleNamespace(
    content=None, grounding_metadata=pytypes.SimpleNamespace(
        grounding_chunks=[None, pytypes.SimpleNamespace(web=None),
                          pytypes.SimpleNamespace(web=pytypes.SimpleNamespace(uri=["not", "a", "str"], title=None, domain=None)),
                          pytypes.SimpleNamespace(web=pytypes.SimpleNamespace(uri="https://ok.example", title="ok", domain=None))],
        grounding_supports=[
            None,
            pytypes.SimpleNamespace(segment=None, grounding_chunk_indices=[3]),
            pytypes.SimpleNamespace(segment=pytypes.SimpleNamespace(text=42), grounding_chunk_indices=[3]),
            pytypes.SimpleNamespace(segment=pytypes.SimpleNamespace(text="Bad indices."), grounding_chunk_indices="3"),
            pytypes.SimpleNamespace(segment=pytypes.SimpleNamespace(text="Odd values."),
                                    grounding_chunk_indices=[True, "3", None, 3.0]),
            pytypes.SimpleNamespace(segment=pytypes.SimpleNamespace(text="Good one."), grounding_chunk_indices=[3]),
        ]))],
    text=answer)
sources, chunk_sources = ws._gemini_grounding(odd)
check("Gemini: malformed chunks are skipped without a crash",
      sources == [{"title": "ok", "url": "https://ok.example"}] and chunk_sources == {3: 1})
# Chunk 1 mapped too, so True (== 1) would link if bools counted. (The SDK
# types turn True into 1 themselves; this guards raw or unexpected objects.)
check("Gemini: malformed supports are skipped; bool/str/float indices don't count",
      ws.gemini_claims(odd, {**chunk_sources, 1: 2}) == [{"text": "Good one.", "sources": [1]}])
odd.candidates[0].grounding_metadata.grounding_supports = "not a list"
odd.candidates[0].grounding_metadata.grounding_chunks = 7
check("Gemini: grounding fields of the wrong type give nothing, no crash",
      ws._gemini_grounding(odd) == ([], {}) and ws.gemini_claims(odd, {3: 1}) == [])
check("Gemini: a response without candidates gives nothing, no crash",
      ws._gemini_grounding(pytypes.SimpleNamespace(candidates=[])) == ([], {})
      and ws.gemini_claims(pytypes.SimpleNamespace(candidates=None), {}) == [])

many = [web_chunk(f"https://s{i}.example") for i in range(10)]
r = claims_of(chunks=many, supports=[support(f"Fact {i}.", [i]) for i in range(10)])
check("Gemini: sources stay capped; claims pointing past the cap are dropped",
      len(r["sources"]) == ws.MAX_SOURCES
      and [c["sources"] for c in r["claims"]] == [[n] for n in range(1, ws.MAX_SOURCES + 1)])
r = claims_of(chunks=chunks, supports=[support(f"Fact number {i}.", [0]) for i in range(20)])
check("Gemini: at most MAX_CLAIMS claims", len(r["claims"]) == ws.MAX_CLAIMS)
long_text = "A long claim. " * 40
r = claims_of(chunks=chunks, supports=[support(long_text, [0]), support("Short.", [3])])
check("Gemini: a long claim is cut to MAX_CLAIM_CHARS and marked; short ones aren't",
      len(r["claims"][0]["text"]) == ws.MAX_CLAIM_CHARS and r["claims"][0]["cut"] is True
      and "cut" not in r["claims"][1])
r = claims_of(chunks=chunks, supports=[support("Twice.", [0, 1, 0])])
check("Gemini: chunks of the same page count as one source",
      r["claims"] == [{"text": "Twice.", "sources": [1]}])

# ---- Gemini: all claims together stay within their budget ------------------------

full = [support(chr(65 + i) * ws.MAX_CLAIM_CHARS, [0]) for i in range(ws.MAX_CLAIMS)]
r = claims_of(chunks=chunks, supports=full)
check("Gemini: claim texts together never exceed MAX_CLAIMS_TOTAL_CHARS",
      sum(len(c["text"]) for c in r["claims"]) <= ws.MAX_CLAIMS_TOTAL_CHARS
      and len(r["claims"]) == ws.MAX_CLAIMS_TOTAL_CHARS // ws.MAX_CLAIM_CHARS)
check("Gemini: the claims kept are the first ones, whole and in order",
      [c["text"] for c in r["claims"]] == [s.segment.text for s in full[:len(r["claims"])]])
sizes = [300, 300, 300, 250, 100]   # 1,150 fits; adding the 100 would not
r = claims_of(chunks=chunks, supports=[support(chr(65 + i) * n, [0]) for i, n in enumerate(sizes)])
check("Gemini: the claim that doesn't fit ends the list (not cut, nothing later added)",
      [len(c["text"]) for c in r["claims"]] == [300, 300, 300, 250])
check("Gemini: answer and sources are kept when claims are left out",
      r["answer"] == answer and len(r["sources"]) == 2)

# The biggest Gemini results, run through the real tool call and action log.
# Every case has the most claims that fit (more grounded parts than allowed,
# each over MAX_CLAIM_CHARS), 6 sources with titles at their 120-character
# cap, and a full search query. The answer and links have no limit of
# their own in the code (unchanged here), so two sizes:
#   "maximum": answer 2,000 characters (about twice the ~200 words the
#              search prompt asks for), redirect links of 300 characters
#              (real ones are about 230-260);
#   "stress":  answer 3,000 characters, links of 660 characters.
import assistant.actions as actions_module  # noqa: E402

LIMIT = actions_module.MAX_STORED_RESULT_CHARS
REDIRECT = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/"


def stored_result(answer_chars, link_chars):
    text = ("Python 3.15 was released in October 2026 with many changes. " * 60)[:answer_chars].strip()
    pages = [web_chunk(REDIRECT + chr(97 + i) * (link_chars - len(REDIRECT)), "T" * 200) for i in range(8)]
    parts = [support(chr(65 + i) * 500, list(range(8))) for i in range(20)]
    tool = j.registry.get("web_search")
    original = tool.function
    reply = response(text, pages, parts)
    tool.function = lambda query: ws.gemini_search(query, FakeCore(reply))
    try:
        result, action = j.run_tool_call("web_search", {"query": "q" * 300})
    finally:
        tool.function = original
    size = len(actions_module._to_json(result))
    claims_size = len(json.dumps(result["claims"], ensure_ascii=False))
    # The claims the grounding gives, whether or not they were kept.
    possible = ws.gemini_claims(reply, ws._gemini_grounding(reply)[1])
    return result, j.actions.get(action["id"])["result"], size, claims_size, text, possible


for name, answer_chars, link_chars in (("maximum", 2000, 300), ("stress", 3000, 660)):
    big, stored, size, claims_size, big_answer, possible = stored_result(answer_chars, link_chars)
    print(f"{name} Gemini result: {size:,} of {LIMIT:,} characters "
          f"({len(big['claims'])} claims, {claims_size:,} characters)")
    check(f"{name} Gemini result: the stored copy is whole, not the truncated stand-in",
          size <= LIMIT - ws.STORED_RESULT_MARGIN
          and "truncated" not in stored and stored["answer"] == big_answer)
    check(f"{name} Gemini result: the stored copy keeps the structured sources and claims",
          stored["sources"] == big["sources"] and len(stored["sources"]) == ws.MAX_SOURCES
          and all(set(s) == {"title", "url"} for s in stored["sources"])
          and stored["claims"] == big["claims"])
    if name == "maximum":
        check("maximum Gemini result: claims kept, limited by their total budget, 2,000+ to spare",
              len(big["claims"]) == ws.MAX_CLAIMS_TOTAL_CHARS // ws.MAX_CLAIM_CHARS
              and claims_size <= ws.MAX_CLAIMS_TOTAL_CHARS + 50 * ws.MAX_CLAIMS
              and size <= LIMIT - 2000)
    else:
        check("stress Gemini result: claims left out, as they would have pushed it past the limit",
              # "[]" (2 characters) replaced the claims the grounding gave.
              big["claims"] == [] and possible
              and size - 2 + len(json.dumps(possible, ensure_ascii=False)) > LIMIT - ws.STORED_RESULT_MARGIN)

check("the action log's own limit is unchanged", LIMIT == 10_000)

# ---- Gemini: sources are named by title, never guessed ---------------------------

check("Gemini note: name a backed source by its title, not by number",
      "name it by its title" in ws.GEMINI_NOTE and 'never as "source 1"' in ws.GEMINI_NOTE)
check("Gemini note: without grounding, don't guess which source said it",
      "Without such a claim, don't guess or say which source a fact came from." in ws.GEMINI_NOTE)
check("Gemini note: the internal numbering is still explained",
      "count from 1 in the sources list" in ws.GEMINI_NOTE)

# ---- it all reaches the model ----------------------------------------------------


def text(t):
    return pytypes.SimpleNamespace(function_calls=None, text=t)


def call(name, args=None):
    return pytypes.SimpleNamespace(function_calls=[pytypes.SimpleNamespace(name=name, args=args or {})], text=None)


rounds, sent = [], []


def fake_stream(model, contents, config):
    sent.append((list(contents), config))
    for chunk in rounds.pop(0):
        yield chunk


j.client = pytypes.SimpleNamespace(models=pytypes.SimpleNamespace(generate_content_stream=fake_stream))
j.model, j.fallback_model = "primary", ""


def ask(message, steps):
    chat = j.memory.create_conversation()
    chat = chat["id"] if isinstance(chat, dict) else chat
    rounds[:] = steps
    sent.clear()
    return list(j.respond_stream(message, chat))


def responses(request):
    return [p.function_response for c in request for p in c.parts if p.function_response]


ask("What's the final revenue in my summary?", [
    [call("search_files", {"query": "revenue", "path": "reports"})],
    [text("Let me read it.")],
])
got = responses(sent[1][0])[0].response
check("the search note and cut marks reach the model, labelled as outside content",
      got["content_trust"] == core_module.EXTERNAL_TRUST
      and got["result"]["note"] == SEARCH_NOTE
      and any(m.get("cut") for m in got["result"]["matches"]))
check("the system instruction carries the revised file rule",
      "Search results are\n  only previews" in sent[0][1].system_instruction)

web_tool = j.registry.get("web_search")
original_function = web_tool.function
web_tool.function = lambda query: ws.gemini_search(query, FakeCore(response(answer, chunks, supports)))
ask("When did Python 3.15 come out?", [
    [call("web_search", {"query": "python 3.15 release date"})],
    [text("October 2026, Chief.")],
])
web_tool.function = original_function
got = responses(sent[1][0])[0].response["result"]
check("the Gemini note, sources and claims reach the model",
      got["note"] == ws.GEMINI_NOTE and len(got["sources"]) == 2
      and got["claims"][0] == {"text": "Python 3.15 is the latest release.", "sources": [1, 2]})

# ---- the instructions -----------------------------------------------------------

prompt = core_module.SYSTEM_PROMPT
check("FILE RULES: search results are previews; read before quoting exact contents",
      "then read the relevant file. Search results are\n  only previews: if the answer depends on exact figures, dates or\n  wording, read the file before quoting." in prompt)

finish()
