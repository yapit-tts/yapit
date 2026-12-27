"""Tests for free PDF extraction (PyMuPDF)."""

from pathlib import Path

import pymupdf
import pytest

from yapit.gateway.document.processors import free_pdf as pdf


async def collect_pages(extractor_iter):
    """Helper to collect all pages from an async iterator."""
    pages = {}
    async for result in extractor_iter:
        if result.page is not None:
            pages[result.page_idx] = result.page
    return pages


class TestPdfExtraction:
    @pytest.mark.asyncio
    async def test_extract_pdf_file(self):
        fixtures_dir = Path("tests/fixtures/documents")
        with open(fixtures_dir / "minimal.pdf", "rb") as f:
            content = f.read()

        pages = await collect_pages(pdf.extract(content=content))

        assert len(pages) == 1
        assert "Test PDF Document" in pages[0].markdown

    @pytest.mark.asyncio
    async def test_text_drawn_flat_does_not_stop_the_page(self):
        """MuPDF gives the letters of a line a size of 0 where the drawing matrix flattens them."""
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Hello")
        [contents] = page.get_contents()
        stream = doc.xref_stream(contents)
        assert b"1 0 0 1 72 770 Tm" in stream
        doc.update_stream(
            contents,
            stream.replace(b"1 0 0 1 72 770 Tm", b"1 1 1 1 72 770 Tm")
            + b"q BT 1 0 0 1 80 758 Tm /helv 11 Tf (and more words) Tj ET Q",
        )

        pages = await collect_pages(pdf.extract(content=doc.tobytes()))

        assert pages[0].markdown.endswith("and more words")
