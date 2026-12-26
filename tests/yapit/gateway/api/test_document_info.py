import pytest
from fastapi import HTTPException

from yapit.gateway.api.v1.documents import _extract_document_info


class TestExtractDocumentInfo:
    """Test _extract_document_info function."""

    def test_extract_pdf_info(self):
        """Test extracting info from PDF."""
        # Read actual test PDF
        with open("tests/fixtures/documents/minimal.pdf", "rb") as f:
            content = f.read()

        page_count, title = _extract_document_info(content, "application/pdf")

        assert page_count == 1
        assert title == "Test PDF Title"

    def test_extract_pdf_info_multipage(self):
        """Test extracting info from multi-page PDF."""
        with open("tests/fixtures/documents/multipage.pdf", "rb") as f:
            content = f.read()

        page_count, title = _extract_document_info(content, "application/pdf")

        assert page_count == 3
        assert title == "Multi-page Test PDF"

    def test_extract_html_info(self):
        """Test extracting info from HTML."""
        content = b"""<!DOCTYPE html>
        <html>
        <head>
            <title>Test HTML Title</title>
        </head>
        <body>Content</body>
        </html>"""

        page_count, title = _extract_document_info(content, "text/html")

        assert page_count == 1
        assert title == "Test HTML Title"

    def test_extract_html_no_title(self):
        """Test extracting info from HTML without title."""
        content = b"<html><body>No title here</body></html>"

        page_count, title = _extract_document_info(content, "text/html")

        assert page_count == 1
        assert title is None

    def test_extract_image_info(self):
        """Test extracting info from image."""
        # Read actual test image
        with open("tests/fixtures/documents/test.png", "rb") as f:
            content = f.read()

        page_count, title = _extract_document_info(content, "image/png")

        assert page_count == 1
        assert title is None

    def test_extract_unsupported_type(self):
        """Test handling of unsupported content types."""
        content = b"Some content"

        with pytest.raises(HTTPException, match="Unsupported content type for metadata extraction: application/json"):
            _extract_document_info(content, "application/json")


async def test_a_pdf_that_cannot_be_opened_is_refused(client):
    response = await client.post(
        "/v1/documents/prepare/upload", files={"file": ("report.pdf", b"%PDF-1.7 cut off", "application/pdf")}
    )

    assert response.status_code == 422
    assert response.json()["detail"].startswith("Invalid PDF file")
