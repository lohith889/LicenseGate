"""PDF parsing: text layer only, strict limits, page-aware citations."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.compiler import pdf as pdf_mod
from app.compiler.extractor import extract_draft
from app.compiler.fetch import FetchError, fetch_text
from app.compiler.pdf import PdfError, pdf_to_text, split_pages
from tests.doubles.pdfs import blank_pdf, encrypted_pdf, text_pdf
from tests.doubles.vendor import EchoVendor
from tests.unit.test_extractor import ScriptedLLM, cited

PAGE1 = ["Terms of Service", "Free accounts can send 100 emails per day and 3,000 emails per month.",
         "When the quota is reached the API returns a 429 error and the email is not queued."] + \
        ["Filler sentence about our friendly support team and company history."] * 6
PAGE2 = ["Data use", "Responses must not be cached or stored for longer than 24 hours.",
         "Attribution is required in your application."] + \
        ["Another filler sentence about general matters of no interest."] * 6


async def test_text_pdf_is_parsed_with_page_markers() -> None:
    text = await pdf_to_text(text_pdf([PAGE1, PAGE2]))
    pages = split_pages(text)
    assert set(pages) == {1, 2}
    assert "100 emails per day" in pages[1] and "cached or stored" in pages[2]


async def test_scanned_pdf_is_refused_with_clear_message() -> None:
    with pytest.raises(PdfError) as err:
        await pdf_to_text(blank_pdf(3))
    assert err.value.code == "LG_PDF_NO_TEXT" and "OCR is not supported" in str(err.value)


@pytest.mark.parametrize("data,code", [
    (b"not a pdf at all", "LG_PDF_INVALID"),
    (b"%PDF-1.4\ngarbage that is not a document", "LG_PDF_INVALID"),
    (b"%PDF-" + b"0" * (pdf_mod.MAX_PDF_BYTES + 1), "LG_PDF_TOO_LARGE"),
])
async def test_bad_pdfs(data: bytes, code: str) -> None:
    with pytest.raises(PdfError) as err:
        await pdf_to_text(data)
    assert err.value.code == code


async def test_encrypted_pdf_refused() -> None:
    with pytest.raises(PdfError) as err:
        await pdf_to_text(encrypted_pdf())
    assert err.value.code == "LG_PDF_ENCRYPTED"


async def test_too_many_pages_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_mod, "MAX_PAGES", 2)
    with pytest.raises(PdfError) as err:
        await pdf_to_text(text_pdf([PAGE1, PAGE2, PAGE1]))
    assert err.value.code == "LG_PDF_TOO_LONG"


async def test_slow_parse_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    import time
    monkeypatch.setattr(pdf_mod, "PARSE_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(pdf_mod, "_parse", lambda data: time.sleep(1) or "x")
    with pytest.raises(PdfError) as err:
        await pdf_to_text(b"%PDF-1.4 anything")
    assert err.value.code == "LG_PDF_TIMEOUT"


async def test_pdf_served_over_https_is_parsed_by_the_fetcher() -> None:
    vendor = EchoVendor(body=text_pdf([PAGE1]), extra_headers={"content-type": "application/pdf"})
    text = await fetch_text("https://docs.example.com/terms.pdf", transport=vendor.transport)
    assert "100 emails per day" in text


async def test_scanned_pdf_via_fetcher_gives_fetch_error() -> None:
    vendor = EchoVendor(body=blank_pdf(), extra_headers={"content-type": "application/pdf"})
    with pytest.raises(FetchError) as err:
        await fetch_text("https://docs.example.com/scan.pdf", transport=vendor.transport)
    assert err.value.code == "LG_PDF_NO_TEXT"


async def test_citations_name_the_pdf_page() -> None:
    text = await pdf_to_text(text_pdf([PAGE1, PAGE2]))
    out = {
        "daily_quota": cited(100, "Free accounts can send 100 emails per day"),
        "max_cache_ttl_seconds": cited(86400, "must not be cached or stored for longer than 24 hours"),
        "attribution_required": cited(True, "Attribution is required in your application"),
    }
    draft, _ = await extract_draft("resend", "https://api.resend.com", text, ScriptedLLM(out))
    assert draft.field_meta["billing.daily_quota"].page == 1
    assert draft.field_meta["legal_invariants.max_cache_ttl_seconds"].page == 2
    assert draft.field_meta["legal_invariants.require_attribution_header"].page == 2


def test_upload_endpoint_end_to_end(settings, admin) -> None:  # type: ignore[no-untyped-def]
    from app.main import create_app
    out: dict[str, Any] = {"daily_quota": cited(100, "Free accounts can send 100 emails per day")}
    llm = ScriptedLLM(out)
    with TestClient(create_app(settings, llm_factory=lambda: llm)) as c:
        body = text_pdf([PAGE1, PAGE2])
        r = c.post("/api/licenses/compile-pdf", params={
            "vendor_slug": "resend", "base_url": "https://api.resend.com",
            "criticality": "critical"}, content=body,
            headers={**admin, "content-type": "application/pdf"})
        assert r.status_code == 201, r.text
        view = r.json()
        assert view["policy"]["billing"]["daily_quota"] == 100
        assert view["fields"]["billing.daily_quota"]["page"] == 1
        # scanned and junk uploads are refused before any LLM call
        calls = len(llm.calls)
        bad = c.post("/api/licenses/compile-pdf", params={
            "vendor_slug": "x", "base_url": "https://x.example.com"}, content=blank_pdf(),
            headers={**admin, "content-type": "application/pdf"})
        assert bad.status_code == 422 and bad.json()["error"]["code"] == "LG_PDF_NO_TEXT"
        junk = c.post("/api/licenses/compile-pdf", params={
            "vendor_slug": "x", "base_url": "https://x.example.com"}, content=b"hello",
            headers={**admin, "content-type": "application/pdf"})
        assert junk.json()["error"]["code"] == "LG_PDF_INVALID"
        assert len(llm.calls) == calls
        assert c.post("/api/licenses/compile-pdf", content=body,
                      params={"vendor_slug": "x", "base_url": "https://x.example.com"}
                      ).status_code == 401
        assert json.dumps(view)  # serializable
