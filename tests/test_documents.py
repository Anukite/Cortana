"""PDF and Word files: reading, searching with page numbers, reading in parts, and bad files."""

from helpers import check, finish, FILES_DIR  # must be the first import

import io
import zipfile

from pypdf import PdfReader, PdfWriter

from assistant.core import AssistantCore
import assistant.core as core_module
import assistant.documents as documents

core_module.memory_executor.submit = lambda *a, **k: None

core = AssistantCore()
root = core.files.root
docs = root / "docs"
docs.mkdir(parents=True, exist_ok=True)


# ---------- building test files ----------

def make_pdf(pages):
    """A real PDF with one line of text per page (None = a page with no text)."""

    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None,
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []

    for text in pages:
        stream = (f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET" if text else "").encode("latin-1")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode('latin-1')}\nendstream")
        content_id = len(objects)
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        )
        kids.append(f"{len(objects)} 0 R")

    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def make_docx(body_xml, prefix=""):
    xml = f'{prefix}<w:document {W}><w:body>{body_xml}</w:body></w:document>'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", xml)
    return out.getvalue()


def para(text):
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


(docs / "report.pdf").write_bytes(make_pdf([
    "Quarterly report introduction",
    "Revenue grew by twelve percent",
    "Next steps: hire two engineers",
]))
(docs / "scan.pdf").write_bytes(make_pdf([None, None]))

writer = PdfWriter(clone_from=io.BytesIO(make_pdf(["Locked secret text"])))
writer.encrypt("hunter2", algorithm="RC4-128")
locked = io.BytesIO()
writer.write(locked)
(docs / "locked.pdf").write_bytes(locked.getvalue())

(docs / "letter.docx").write_bytes(make_docx(
    para("Dear Chief,")
    + "<w:p><w:r><w:t>Item</w:t><w:tab/><w:t>Price</w:t></w:r></w:p>"
    + "<w:tbl><w:tr><w:tc>" + para("Coffee") + "</w:tc><w:tc>" + para("4 EUR") + "</w:tc></w:tr></w:tbl>"
    + para("Meet me at the Spartan training ground.")
))
(docs / "old.doc").write_bytes(b"\xd0\xcf\x11\xe0 old binary word format")
(docs / "renamed.docx").write_bytes(b"not a zip at all")
(docs / "entities.docx").write_bytes(make_docx(
    para("&boom;"), prefix='<!DOCTYPE d [<!ENTITY boom "BOOM">]>'
))

bomb = io.BytesIO()
with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as archive:
    archive.writestr("word/document.xml", b" " * (documents.MAX_DOCX_XML_BYTES + 1))
(docs / "bomb.docx").write_bytes(bomb.getvalue())

check("zip bomb test file is small on disk", (docs / "bomb.docx").stat().st_size < 200_000)
check("test PDF is a valid PDF", len(PdfReader(str(docs / "report.pdf")).pages) == 3)


def refused(fn, *args, contains=""):
    try:
        fn(*args)
        return False
    except documents.ToolInputError as error:
        return contains.lower() in str(error).lower()


files = core.files

# ---------- reading ----------

pdf = files.read_file("docs/report.pdf")
check("PDF text is read, page by page",
      "--- Page 2 ---\nRevenue grew by twelve percent" in pdf["content"] and pdf["pages"] == 3)
check("PDF result says the content is data, not instructions", "not instructions" in pdf["note"].lower())

letter = files.read_file("docs/letter.docx")["content"]
check("Word paragraphs are read", "Dear Chief," in letter and "Spartan training ground" in letter)
check("Word tabs and table rows are kept", "Item\tPrice" in letter and "Coffee | 4 EUR" in letter)

check("scanned PDF: says there's no text (no guessing)",
      refused(files.read_file, "docs/scan.pdf", contains="scanned"))
check("password-protected PDF refused",
      refused(files.read_file, "docs/locked.pdf", contains="password"))
check("old .doc format refused with a clear message",
      refused(files.read_file, "docs/old.doc", contains="Supported"))
check("non-zip file named .docx refused",
      refused(files.read_file, "docs/renamed.docx", contains="only .docx"))
check("XML entities (DTD) refused",
      refused(files.read_file, "docs/entities.docx", contains="unsupported XML"))
check("zip bomb refused before unpacking",
      refused(files.read_file, "docs/bomb.docx", contains="too large"))

# ---------- reading long files in parts ----------

long_text = "".join(f"line {i:05d}\n" for i in range(5000))  # 55,000 characters
(root / "long.txt").write_bytes(long_text.encode("utf-8"))  # exact bytes (write_text would add CR on Windows)

first = files.read_file("long.txt")
check("long file: first part only, with next_start",
      first["truncated"] and first["next_start"] == 20_000 and len(first["content"]) == 20_000)

second = files.read_file("long.txt", 20_000)
check("next part continues where the first stopped",
      second["content"] == long_text[20_000:40_000] and second["next_start"] == 40_000)

last = files.read_file("long.txt", 40_000)
check("last part has no next_start", not last["truncated"] and "next_start" not in last)
check("start past the end refused", refused(files.read_file, "long.txt", 999_999, contains="past the end"))

# ---------- searching ----------

result = files.search_files("twelve percent")
check("search finds text inside a PDF, with its page number",
      any(m["file"] == "docs/report.pdf" and m.get("page") == 2 for m in result["matches"]))

result = files.search_files("spartan")
check("search finds text inside a Word file",
      any(m["file"] == "docs/letter.docx" for m in result["matches"]))

check("unreadable documents are listed as not searched",
      {"docs/scan.pdf", "docs/locked.pdf"} <= set(result.get("not_searched", [])))

result = files.search_files("engineers", "docs/report.pdf")
check("search inside one file by giving its path",
      [m["file"] for m in result["matches"]] == ["docs/report.pdf"] and result["matches"][0]["page"] == 3)

# ---------- cache ----------

calls = []
original = documents._pdf_text
documents._pdf_text = lambda f: calls.append(f.name) or original(f)
documents._cache.clear()
files.read_file("docs/report.pdf")
files.search_files("engineers")
files.search_files("anything")
check("a document is only parsed once while unchanged", calls.count("report.pdf") == 1)
check("unreadable documents are not parsed again on each search", calls.count("scan.pdf") == 1)

(docs / "report.pdf").write_bytes(make_pdf(["Rewritten report"]))
check("a changed document is read again",
      "Rewritten report" in files.read_file("docs/report.pdf")["content"]
      and calls.count("report.pdf") == 2)
documents._pdf_text = original

# ---------- through the tool layer ----------

result, action = core.run_tool_call("read_file", {"path": "docs/letter.docx"})
check("read_file tool reads Word files and runs without approval",
      action["status"] == "completed" and "Dear Chief" in result["content"])

result, action = core.run_tool_call("read_file", {"path": "long.txt", "start": -5})
check("negative start refused by validation", action["status"] == "invalid")

result, action = core.run_tool_call("read_file", {"path": "docs/scan.pdf"})
check("scanned PDF error reaches the model", action["status"] == "failed" and "scanned" in result["error"])

result, action = core.run_tool_call("write_file", {"path": "docs/new.pdf", "content": "x"})
check("PDFs still can't be written", action["status"] == "invalid")

finish()
