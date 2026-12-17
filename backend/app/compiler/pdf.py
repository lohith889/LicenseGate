"""PDF to text for contracts and terms (text layer only; scanned pages are not OCR'd).

A PDF is untrusted input. Defenses: size and page caps, encrypted files refused, only the text
layer is read (nothing in the file is executed), and parsing runs in a worker thread with a
timeout so a hostile file cannot hang the API. Each page is prefixed with ``[[page N]]`` so
citations can name a page.
"""

from __future__ import annotations

import asyncio
import io
import re

from pypdf import PdfReader
from pypdf.errors import PyPdfError

MAX_PDF_BYTES = 15_000_000
MAX_PAGES = 80
PARSE_TIMEOUT_SECONDS = 30.0
MIN_TEXT_CHARS = 200
PAGE_MARK = re.compile(r"^\[\[page (\d+)\]\]$", re.M)


class PdfError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _parse(data: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise PdfError("LG_PDF_ENCRYPTED", "the PDF is encrypted; export an unprotected copy")
        count = len(reader.pages)
        if count > MAX_PAGES:
            raise PdfError("LG_PDF_TOO_LONG", f"the PDF has {count} pages (limit {MAX_PAGES}); "
                           "split it or paste the relevant sections")
        parts = []
        for number, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if text:
                parts.append(f"[[page {number}]]\n{text}")
    except PdfError:
        raise
    except (PyPdfError, ValueError, KeyError, RecursionError, OSError, TypeError,
            AttributeError, IndexError) as exc:
        raise PdfError("LG_PDF_INVALID", f"cannot read the PDF ({type(exc).__name__})") from exc
    text = "\n".join(parts)
    if len(re.sub(r"\[\[page \d+\]\]|\s", "", text)) < MIN_TEXT_CHARS:
        raise PdfError("LG_PDF_NO_TEXT", "the PDF has no readable text layer (a scan?); "
                       "OCR is not supported, paste the text instead")
    return text


async def pdf_to_text(data: bytes) -> str:
    if not data.startswith(b"%PDF-"):
        raise PdfError("LG_PDF_INVALID", "the file is not a PDF")
    if len(data) > MAX_PDF_BYTES:
        raise PdfError("LG_PDF_TOO_LARGE", f"the PDF exceeds {MAX_PDF_BYTES} bytes")
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(loop.run_in_executor(None, _parse, data),
                                      PARSE_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        raise PdfError("LG_PDF_TIMEOUT", "reading the PDF took too long") from exc


def split_pages(text: str) -> dict[int, str]:
    """Map page number to that page's text, for locating where a quote came from."""
    pages: dict[int, str] = {}
    marks = list(PAGE_MARK.finditer(text))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        pages[int(m.group(1))] = text[m.end():end].strip()
    return pages
