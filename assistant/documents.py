"""
Text from PDF and Word (.docx) files, for the file tools.

- PDF: pypdf (pure Python). Scanned PDFs are only pictures of text, so
  they have no text to extract; that is reported instead of guessed.
- Word: a .docx file is a zip of XML files, so it is read with Python's
  own zipfile and XML parser (no extra library). The old .doc format
  is not supported.

Both are guarded against oversized or malicious files: size and page
limits, zip-bomb checks, and no XML DTDs or entities.
"""

import re
import zipfile
import xml.etree.ElementTree as ElementTree
from collections import OrderedDict

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from assistant.toolkit import ToolInputError


DOCUMENT_EXTENSIONS = {".pdf", ".docx"}

# Images the model can look at, with the bytes each format starts with
# (a file must really be that kind of image, whatever its name says).
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
IMAGE_EXTENSIONS = set(IMAGE_TYPES)

PNG_SIGNATURE = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
JPEG_SIGNATURE = bytes([0xFF, 0xD8, 0xFF])


class NoTextLayer(ToolInputError):
    """A PDF with pages but no text in them (a scan): it can be looked at instead."""

    def __init__(self, message, pages):
        super().__init__(message)
        self.pages = pages


def image_matches(suffix, data):
    """True if the file's first bytes fit its image type."""

    kind = IMAGE_TYPES.get(suffix)

    if kind == "image/png":
        return data[:8] == PNG_SIGNATURE
    if kind == "image/jpeg":
        return data[:3] == JPEG_SIGNATURE
    if kind == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if kind in ("image/heic", "image/heif"):
        return data[4:8] == b"ftyp"

    return False


MAX_DOCUMENT_BYTES = 25_000_000     # the file on disk
MAX_PDF_PAGES = 500
MAX_DOCX_XML_BYTES = 30_000_000     # unzipped document.xml
MAX_EXTRACTED_CHARS = 2_000_000     # stop extracting after this much text

PAGE_MARK = "--- Page {} ---"
PAGE_LINE = re.compile(r"--- Page (\d+) ---")

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


# Extracted text is kept for recently used files, so a search followed by
# a read (or several searches) doesn't parse the same PDF again.
_cache = OrderedDict()
_CACHE_SIZE = 32


def extract_text(file):
    """
    The text of a .pdf or .docx file. Returns {"text", "pages"}; PDF
    text has a "--- Page N ---" line before each page. Raises
    ToolInputError with a message for the model when it can't be read.
    """

    stat = file.stat()

    if stat.st_size > MAX_DOCUMENT_BYTES:
        raise ToolInputError(
            f"'{file.name}' is too large to read "
            f"({stat.st_size // 1_000_000} MB, max "
            f"{MAX_DOCUMENT_BYTES // 1_000_000} MB)."
        )

    key = (str(file), stat.st_mtime_ns, stat.st_size)

    if key not in _cache:

        suffix = file.suffix.lower()

        # "Can't read this" is cached too, so a scanned or protected
        # file isn't parsed again on every search.
        try:
            if suffix == ".pdf":
                _cache[key] = _pdf_text(file)
            elif suffix == ".docx":
                _cache[key] = _docx_text(file)
            else:
                raise ToolInputError(f"'{suffix}' is not a supported document type.")
        except ToolInputError as error:
            _cache[key] = error

        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)

    _cache.move_to_end(key)
    result = _cache[key]

    if isinstance(result, NoTextLayer):
        raise NoTextLayer(str(result), result.pages)

    if isinstance(result, ToolInputError):
        raise ToolInputError(str(result))

    return result


def _pdf_text(file):

    try:
        reader = PdfReader(str(file))

        if reader.is_encrypted:
            # Many PDFs are "encrypted" with an empty password just to
            # set permissions; those open fine.
            try:
                opened = reader.decrypt("")
            except Exception:
                opened = 0
            if not opened:
                raise ToolInputError(
                    f"'{file.name}' is password-protected, so it can't be read."
                )

        page_count = len(reader.pages)

        if page_count > MAX_PDF_PAGES:
            raise ToolInputError(
                f"'{file.name}' has {page_count} pages; the limit is "
                f"{MAX_PDF_PAGES}."
            )

        chunks = []
        total = 0

        for number, page in enumerate(reader.pages, start=1):

            try:
                text = page.extract_text() or ""
            except Exception:
                text = "(this page could not be read)"

            text = _tidy(text)
            chunks.append(f"{PAGE_MARK.format(number)}\n{text}")
            total += len(text)

            if total > MAX_EXTRACTED_CHARS:
                chunks.append(f"(Stopped after page {number}: too much text.)")
                break

    except ToolInputError:
        raise
    except (PdfReadError, OSError, ValueError, KeyError, TypeError) as error:
        raise ToolInputError(
            f"'{file.name}' could not be read as a PDF ({type(error).__name__})."
        )

    text = "\n\n".join(chunks)

    if not re.sub(r"--- Page \d+ ---|\s", "", text):
        raise NoTextLayer(
            f"'{file.name}' has no text to read. It's probably a scanned "
            f"document (pictures of pages).",
            page_count
        )

    return {"text": text, "pages": page_count}


def _docx_text(file):

    try:
        with zipfile.ZipFile(file) as archive:

            try:
                info = archive.getinfo("word/document.xml")
            except KeyError:
                raise ToolInputError(
                    f"'{file.name}' is not a valid Word document."
                )

            # A tiny zip can unpack to gigabytes ("zip bomb").
            if info.file_size > MAX_DOCX_XML_BYTES:
                raise ToolInputError(f"'{file.name}' is too large to read.")

            data = archive.read(info)

    except ToolInputError:
        raise
    except (zipfile.BadZipFile, OSError, RuntimeError):
        raise ToolInputError(
            f"'{file.name}' could not be opened. Only .docx is supported, "
            f"not the old .doc format; it may also be password-protected."
        )

    # Word never needs a DTD; refusing one blocks entity-expansion tricks.
    if b"<!DOCTYPE" in data[:4096].upper() or b"<!ENTITY" in data.upper():
        raise ToolInputError(f"'{file.name}' contains unsupported XML.")

    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        raise ToolInputError(f"'{file.name}' is damaged and could not be read.")

    body = root.find(f"{_W}body")
    lines = []

    if body is not None:
        for block in body:
            if block.tag == f"{_W}p":
                lines.append(_paragraph_text(block))
            elif block.tag == f"{_W}tbl":
                lines.extend(_table_lines(block))

    text = _tidy("\n".join(lines))[:MAX_EXTRACTED_CHARS]

    if not text.strip():
        raise ToolInputError(f"'{file.name}' has no text.")

    return {"text": text, "pages": None}


def _paragraph_text(paragraph):

    pieces = []

    for element in paragraph.iter():
        if element.tag == f"{_W}t" and element.text:
            pieces.append(element.text)
        elif element.tag == f"{_W}tab":
            pieces.append("\t")
        elif element.tag in (f"{_W}br", f"{_W}cr"):
            pieces.append("\n")

    return "".join(pieces)


def _table_lines(table):
    """Each table row as one line, cells separated by ' | '."""

    lines = []

    for row in table.iter(f"{_W}tr"):
        cells = [
            " ".join(
                _paragraph_text(p) for p in cell.iter(f"{_W}p")
            ).strip()
            for cell in row.iter(f"{_W}tc")
        ]
        lines.append(" | ".join(cells))

    return lines


def _tidy(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
