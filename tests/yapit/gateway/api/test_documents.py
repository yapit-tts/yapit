import asyncio
import hashlib
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pymupdf
import pytest
from pydantic import ValidationError

from yapit.contracts import (
    MAX_DOCUMENT_FILE_NAME_LENGTH,
    MAX_DOCUMENT_TITLE_LENGTH,
    MAX_DOCUMENT_URL_LENGTH,
)
from yapit.gateway import cache as cache_module
from yapit.gateway.api.v1.documents import (
    DocumentCreateResponse,
    DocumentPrepareRequest,
    DocumentPrepareResponse,
    ExtractionAcceptedResponse,
    ExtractionStatusResponse,
    _get_endpoint_type_from_content_type,
    _get_uncached_pages,
)
from yapit.gateway.auth import authenticate_optional
from yapit.gateway.document import defuddle_client
from yapit.gateway.document.defuddle_client import FetchedDocument
from yapit.gateway.document.types import CachedDocument, ProcessorConfig, SiteResponse
from yapit.gateway.domain_models import DocumentMetadata

FIXTURES_DIR = Path("tests/fixtures/documents")


async def poll_for_document(client, extraction_id: str, timeout: float = 30.0) -> ExtractionStatusResponse:
    """Poll /extraction/status until document_id or error appears."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        r = await client.post(
            "/v1/documents/extraction/status",
            json={"extraction_id": extraction_id},
        )
        assert r.status_code == 200, r.text
        status_data = ExtractionStatusResponse.model_validate(r.json())
        if status_data.document_id or status_data.error:
            return status_data
        await asyncio.sleep(0.05)
    raise TimeoutError(f"Extraction did not complete within {timeout}s")


@pytest.mark.asyncio
async def test_create_document(client):
    text = "Sentence one. Sentence two."

    r = await client.post(
        "/v1/documents/text",
        json={"content": text},
    )
    assert r.status_code == 201

    doc = DocumentCreateResponse.model_validate(r.json())

    blocks = (await client.get(f"/v1/documents/{doc.id}/blocks")).json()
    assert len(blocks) == 1
    assert blocks[0]["text"] == text


@pytest.mark.asyncio
async def test_prepare_and_create_document_from_url(client, as_test_user, session):
    """Test complete flow: URL → prepare → create document (async extraction via PyMuPDF)."""
    mock_content = (FIXTURES_DIR / "minimal.pdf").read_bytes()
    mock_content_type = "application/pdf"

    with patch("yapit.gateway.api.v1.documents.fetch_link") as mock_download:
        mock_download.return_value = _fetched(mock_content, mock_content_type)

        # Step 1: Prepare document from URL
        prepare_response = await client.post("/v1/documents/prepare", json={"url": "https://example.com/test.pdf"})

        assert prepare_response.status_code == 200
        prepare_data = DocumentPrepareResponse.model_validate(prepare_response.json())

        assert prepare_data.metadata.content_type == "application/pdf"
        assert prepare_data.metadata.total_pages >= 1
        assert prepare_data.endpoint == "document"
        assert prepare_data.uncached_pages == set()

        # Step 2: Submit document for extraction (returns 202)
        create_response = await client.post(
            "/v1/documents/document",
            json={
                "hash": prepare_data.hash,
                "title": "Test Document",
                "ai_transform": False,
            },
        )

        assert create_response.status_code == 202
        accepted = ExtractionAcceptedResponse.model_validate(create_response.json())

        # Step 3: Poll for completion
        status_data = await poll_for_document(client, accepted.extraction_id)
        assert status_data.document_id is not None
        assert status_data.error is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pages", "requested_pages"),
    [(None, 1600), ([*range(1550), 0, 1], 1550)],
    ids=["whole document", "range over 1500 pages, repeats included"],
)
async def test_pdf_over_1500_pages_reaches_its_document(client, as_test_user, pages, requested_pages):
    """The uploader of a long PDF is handed its document once free extraction finishes."""
    pdf = pymupdf.open()
    for i in range(1600):
        pdf.new_page().insert_text((72, 72), f"Page {i + 1}.")
    files = {"file": ("long.pdf", pdf.tobytes(), "application/pdf")}

    prepared = DocumentPrepareResponse.model_validate(
        (await client.post("/v1/documents/prepare/upload", files=files)).json()
    )
    r = await client.post("/v1/documents/document", json={"hash": prepared.hash, "ai_transform": False, "pages": pages})
    assert r.status_code == 202, r.text
    accepted = ExtractionAcceptedResponse.model_validate(r.json())

    status_data = await poll_for_document(client, accepted.extraction_id, timeout=60.0)
    assert status_data.error is None
    assert status_data.document_id is not None
    assert status_data.total_pages == requested_pages


@pytest.mark.asyncio
async def test_status_of_an_unknown_extraction_is_not_found(client, as_test_user):
    r = await client.post("/v1/documents/extraction/status", json={"extraction_id": "no-such-extraction"})

    assert r.status_code == 404


@pytest.mark.asyncio
async def test_prepare_caching(client, as_test_user):
    """Test that prepare endpoint uses cache on repeated calls."""
    mock_content = b"Test content"

    with patch("yapit.gateway.api.v1.documents.fetch_link") as mock_download:
        mock_download.return_value = _fetched(mock_content, "text/plain")

        # First call - should download
        response1 = await client.post("/v1/documents/prepare", json={"url": "https://example.com/cached.txt"})
        assert response1.status_code == 200
        assert mock_download.call_count == 1

        # Second call - should use cache
        response2 = await client.post("/v1/documents/prepare", json={"url": "https://example.com/cached.txt"})
        assert response2.status_code == 200
        assert mock_download.call_count == 1  # Not called again

        # Should return same hash
        data1 = DocumentPrepareResponse.model_validate(response1.json())
        data2 = DocumentPrepareResponse.model_validate(response2.json())
        assert data1.hash == data2.hash


@pytest.fixture
def cache_clock(monkeypatch):
    """The time the caches store and read entries at, moved on by `advance(seconds)`."""
    now = [time.time()]
    monkeypatch.setattr(cache_module, "time", SimpleNamespace(time=lambda: now[0]))

    def advance(seconds: float) -> None:
        now[0] += seconds

    return advance


@pytest.mark.asyncio
async def test_a_link_pasted_again_after_its_max_age_is_fetched_again(
    client, as_test_user, cache_clock, _test_settings
):
    max_age = _test_settings.link_max_age_s
    url = {"url": "https://example.com/changes.txt"}

    with patch("yapit.gateway.api.v1.documents.fetch_link") as fetch:
        fetch.return_value = _fetched(b"first version", "text/plain")
        first = await client.post("/v1/documents/prepare", json=url)
        cache_clock(max_age - 1)
        within = await client.post("/v1/documents/prepare", json=url)
        assert fetch.call_count == 1

        fetch.return_value = _fetched(b"the second version", "text/plain")
        cache_clock(2)
        after = await client.post("/v1/documents/prepare", json=url)
        assert fetch.call_count == 2
        cache_clock(max_age - 1)
        again = await client.post("/v1/documents/prepare", json=url)
        assert fetch.call_count == 2

    sizes = [DocumentPrepareResponse.model_validate(r.json()).metadata.file_size for r in (first, within, after, again)]
    assert sizes == [len(b"first version")] * 2 + [len(b"the second version")] * 2


@pytest.mark.asyncio
async def test_a_document_is_made_from_a_link_prepared_longer_ago_than_its_max_age(
    client, as_test_user, monkeypatch, cache_clock, _test_settings
):
    stub_extraction_service(monkeypatch, "We walked to the [Prater](prater) and back.")
    prepared = await client.post("/v1/documents/prepare", json={"url": "https://example.com/walk-left-open"})

    cache_clock(_test_settings.link_max_age_s + 1)
    created = await client.post("/v1/documents/website", json={"hash": prepared.json()["hash"]})

    assert created.status_code == 201


@pytest.mark.asyncio
async def test_a_document_is_made_from_an_upload_prepared_longer_ago_than_the_link_max_age(
    client, as_test_user, cache_clock, _test_settings
):
    files = {"file": ("minimal.pdf", (FIXTURES_DIR / "minimal.pdf").read_bytes(), "application/pdf")}
    prepared = await client.post("/v1/documents/prepare/upload", files=files)

    cache_clock(_test_settings.link_max_age_s + 1)
    created = await client.post(
        "/v1/documents/document", json={"hash": prepared.json()["hash"], "title": "Kept", "ai_transform": False}
    )

    assert created.status_code == 202


@pytest.mark.asyncio
async def test_upload_and_create_document(client, as_test_user):
    """Test complete flow: file upload → prepare → create document."""
    # Step 1: Upload file
    file_content = b"Uploaded test content"
    files = {"file": ("test.txt", file_content, "text/plain")}

    upload_response = await client.post("/v1/documents/prepare/upload", files=files)

    assert upload_response.status_code == 200
    upload_data = DocumentPrepareResponse.model_validate(upload_response.json())

    assert upload_data.metadata.content_type == "text/plain"
    assert upload_data.metadata.file_name == "test.txt"
    assert upload_data.metadata.file_size == len(file_content)
    assert upload_data.endpoint == "document"


def stub_extraction_service(monkeypatch, markdown: str) -> list[httpx.Request]:
    """The extraction service, fetching a page that redirected to /2024/walk, and extracting markdown from it;
    answers the requests it was asked.
    """
    asked = []

    def extraction_service(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if request.url.path == "/fetch":
            site = {"yapit-url": "https://example.com/2024/walk", "yapit-status": "200"}
            return httpx.Response(200, headers=site | {"content-type": "text/html; charset=utf-8"}, content=WALK)
        return httpx.Response(
            200, json={"markdown": markdown, "title": "A walk in Vienna", "extraction_method": "static"}
        )

    service = httpx.AsyncClient(base_url="http://defuddle", transport=httpx.MockTransport(extraction_service))
    monkeypatch.setattr(defuddle_client, "_client", service)
    return asked


WALK = b"<!DOCTYPE html><title>A walk in Vienna</title><p>We walked to the <a href=prater>Prater</a> and back.</p>"


@pytest.mark.asyncio
async def test_a_linked_web_page_is_fetched_at_prepare_and_extracted_from_those_bytes_at_website(
    client, as_test_user, monkeypatch
):
    asked = stub_extraction_service(monkeypatch, "We walked to the [Prater](prater) and back.")

    prepared = await client.post("/v1/documents/prepare", json={"url": "https://example.com/walk"})
    data = DocumentPrepareResponse.model_validate(prepared.json())
    assert data.endpoint == "website"
    assert [r.url.path for r in asked] == ["/fetch"]

    created = await client.post("/v1/documents/website", json={"hash": data.hash})

    assert created.status_code == 201
    extraction = asked[1]
    assert (extraction.url.path, extraction.content) == ("/extract-fetched", WALK)
    assert extraction.headers["yapit-url"] == "https://example.com/2024/walk"
    assert len(asked) == 2
    doc = await client.get(f"/v1/documents/{DocumentCreateResponse.model_validate(created.json()).id}")
    assert doc.json()["title"] == "A walk in Vienna"
    assert "https://example.com/2024/prater" in doc.json()["original_text"]


@pytest.mark.asyncio
async def test_a_linked_web_page_with_nothing_to_read_is_refused_at_website(client, as_test_user, monkeypatch):
    stub_extraction_service(monkeypatch, " ")

    prepared = await client.post("/v1/documents/prepare", json={"url": "https://example.com/walk"})
    created = await client.post("/v1/documents/website", json={"hash": prepared.json()["hash"]})

    assert prepared.status_code == 200
    assert created.status_code == 422
    assert created.json()["detail"] == "Could not extract readable content from this page"


@pytest.mark.asyncio
async def test_upload_records_source_url(client, as_test_user):
    """A source URL supplied with an upload becomes the document's provenance."""
    source_url = "https://example.com/article"
    files = {"file": ("page.html", b"<html><body><p>Hi</p></body></html>", "text/html")}

    response = await client.post("/v1/documents/prepare/upload", files=files, data={"source_url": source_url})

    assert response.status_code == 200
    data = DocumentPrepareResponse.model_validate(response.json())
    assert data.metadata.url == source_url
    assert data.endpoint == "website"


@pytest.mark.asyncio
async def test_upload_rejects_non_http_source_url(client, as_test_user):
    """The source URL becomes a link the frontend opens, so only http(s) is accepted."""
    files = {"file": ("page.html", b"<html><body><p>Hi</p></body></html>", "text/html")}

    response = await client.post(
        "/v1/documents/prepare/upload", files=files, data={"source_url": "javascript:alert(1)"}
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_upload_source_url_splits_document_but_shares_extraction(client, as_test_user):
    """Same bytes from two sources are two documents, but one extraction."""
    files = {"file": ("page.html", b"<html><body><p>Hi</p></body></html>", "text/html")}

    first = await client.post("/v1/documents/prepare/upload", files=files, data={"source_url": "https://a.example/one"})
    second = await client.post(
        "/v1/documents/prepare/upload", files=files, data={"source_url": "https://b.example/two"}
    )

    a = DocumentPrepareResponse.model_validate(first.json())
    b = DocumentPrepareResponse.model_validate(second.json())
    assert a.hash != b.hash
    assert a.content_hash == b.content_hash
    assert a.metadata.url == "https://a.example/one"
    assert b.metadata.url == "https://b.example/two"


@pytest.mark.asyncio
async def test_website_from_upload_extracts_html_against_source_url(client, as_test_user):
    """Uploaded HTML is never re-fetched; its source URL only resolves relative links."""
    html = "<html><body><p>Hi</p></body></html>"
    source_url = "https://example.com/section/article"
    files = {"file": ("page.html", html.encode(), "text/html")}

    upload = await client.post("/v1/documents/prepare/upload", files=files, data={"source_url": source_url})
    assert upload.status_code == 200
    upload_data = DocumentPrepareResponse.model_validate(upload.json())

    with patch("yapit.gateway.api.v1.documents.extract_html") as mock_extract:
        mock_extract.return_value = ("Body [x](/y) end.", "Extracted title", "html-direct")
        response = await client.post("/v1/documents/website", json={"hash": upload_data.hash})

    assert response.status_code == 201
    assert mock_extract.call_args.args == (html, source_url)

    doc = await client.get(f"/v1/documents/{DocumentCreateResponse.model_validate(response.json()).id}")
    assert "https://example.com/y" in doc.json()["original_text"]


@pytest.mark.asyncio
async def test_website_from_upload_without_source_url(client, as_test_user):
    """Uploaded HTML with no source is still extracted from its bytes."""
    html = "<html><body><p>Hi</p></body></html>"
    files = {"file": ("page.html", html.encode(), "text/html")}

    upload = await client.post("/v1/documents/prepare/upload", files=files)
    upload_data = DocumentPrepareResponse.model_validate(upload.json())
    assert upload_data.metadata.url is None

    with patch("yapit.gateway.api.v1.documents.extract_html") as mock_extract:
        mock_extract.return_value = ("Body.", "Extracted title", "html-direct")
        response = await client.post("/v1/documents/website", json={"hash": upload_data.hash})

    assert response.status_code == 201
    assert mock_extract.call_args.args == (html, None)


@pytest.mark.asyncio
async def test_website_from_cache_entry_without_origin(client, as_test_user, app):
    """An entry that records neither a fetch URL nor a client origin still extracts."""
    html = b"<html><body><p>Hi</p></body></html>"
    key = hashlib.sha256(html).hexdigest()
    entry = CachedDocument(
        metadata=DocumentMetadata(
            content_type="text/html", total_pages=1, title=None, url=None, file_name="page.html", file_size=len(html)
        ),
        content=html,
    )
    await app.state.document_cache.store(key, entry.model_dump_json(exclude={"content_from_client"}).encode())

    with patch("yapit.gateway.api.v1.documents.extract_html") as mock_extract:
        mock_extract.return_value = ("Body.", "Extracted title", "html-direct")
        response = await client.post("/v1/documents/website", json={"hash": key})

    assert response.status_code == 201
    assert mock_extract.call_args.args[0] == html.decode()


@pytest.mark.asyncio
async def test_document_create_invalid_page_numbers(client, as_test_user):
    """Test validation of page numbers when creating a document."""
    mock_content = b"fake pdf"

    with (
        patch("yapit.gateway.api.v1.documents.fetch_link") as mock_download,
        patch("yapit.gateway.api.v1.documents._extract_document_info") as mock_extract,
    ):
        mock_download.return_value = _fetched(mock_content, "application/pdf")
        mock_extract.return_value = (3, "Test PDF")  # 3 pages

        # First prepare the document
        prepare_response = await client.post(
            "/v1/documents/prepare",
            json={"url": "https://example.com/test.pdf"},
        )
        assert prepare_response.status_code == 200
        prepare_data = prepare_response.json()

        # Try to create document with invalid pages
        create_response = await client.post(
            "/v1/documents/document",
            json={
                "hash": prepare_data["hash"],
                "title": "Test Document",
                "ai_transform": False,
                "pages": [1, 5, 10],  # Pages 5 and 10 don't exist (0-indexed, so valid are 0,1,2)
            },
        )

        assert create_response.status_code == 422
        assert "Invalid page numbers: [5, 10]" in create_response.json()["detail"]
        assert "Document has 3 pages" in create_response.json()["detail"]


@pytest.mark.asyncio
async def test_get_uncached_pages_salts_by_prompt_hash():
    """Prompt-salted lookups must not see entries cached for a different prompt."""
    config = ProcessorConfig(
        slug="test",
        supported_mime_types=frozenset({"application/pdf"}),
        max_pages=1000,
        max_file_size=10**9,
        is_paid=True,
        output_token_multiplier=1,
        extraction_cache_prefix="test",
    )
    content_hash = "abc"
    total_pages = 3
    default_keys = {config.extraction_cache_key(content_hash, idx): idx for idx in range(total_pages)}

    class FakeCache:
        def __init__(self, present: set[str]) -> None:
            self.present = present

        async def batch_exists(self, keys):
            return {k for k in keys if k in self.present}

    cache = FakeCache(present=set(default_keys.keys()))

    no_prompt = await _get_uncached_pages(content_hash, total_pages, "application/pdf", cache, config)
    assert no_prompt == set()

    with_prompt = await _get_uncached_pages(content_hash, total_pages, "application/pdf", cache, config, "deadbeef")
    assert with_prompt == set(range(total_pages))

    unsupported = await _get_uncached_pages(content_hash, total_pages, "image/png", cache, config)
    assert unsupported == set()

    no_config = await _get_uncached_pages(content_hash, total_pages, "application/pdf", cache, None)
    assert no_config == set()


@pytest.mark.asyncio
async def test_document_create_extraction_prompt_requires_ai(client, as_test_user):
    """A custom extraction_prompt only makes sense with ai_transform=true."""
    mock_content = b"fake pdf"

    with (
        patch("yapit.gateway.api.v1.documents.fetch_link") as mock_download,
        patch("yapit.gateway.api.v1.documents._extract_document_info") as mock_extract,
    ):
        mock_download.return_value = _fetched(mock_content, "application/pdf")
        mock_extract.return_value = (1, "Test PDF")

        prepare_response = await client.post(
            "/v1/documents/prepare",
            json={"url": "https://example.com/test.pdf"},
        )
        assert prepare_response.status_code == 200
        prepare_data = prepare_response.json()

        create_response = await client.post(
            "/v1/documents/document",
            json={
                "hash": prepare_data["hash"],
                "ai_transform": False,
                "extraction_prompt": "extract only the abstract",
            },
        )

        assert create_response.status_code == 422
        assert "extraction_prompt requires ai_transform=true" in create_response.json()["detail"]


@pytest.mark.parametrize(
    "content_type,expected",
    [
        # HTML variations - all should be "website"
        ("text/html", "website"),
        ("TEXT/HTML", "website"),
        ("text/html; charset=utf-8", "website"),
        ("text/html;charset=UTF-8", "website"),
        ("text/html; boundary=something", "website"),
        ("text/html; charset=utf-8; boundary=test", "website"),
        ('text/html; charset="utf-8; tricky"', "website"),
        # XHTML
        ("application/xhtml+xml", "website"),
        ("application/xhtml+xml; charset=utf-8", "website"),
        # Documents
        ("text/plain", "document"),
        ("text/plain; charset=utf-8", "document"),
        ("text/markdown", "document"),
        ("text/x-markdown", "document"),
        ("application/pdf", "document"),
        ("application/pdf; version=1.7", "document"),
        ("image/png", "document"),
        ("image/jpeg", "document"),
        ("application/json", "document"),
        ("application/xml", "document"),  # Generic XML is a document
        # Edge cases
        (None, "document"),
        ("", "document"),
        ("malformed/type", "document"),
        ("text/html; charset*", "document"),
    ],
)
def test_content_type_detection(content_type, expected):
    """Test that content type detection properly handles MIME type parameters."""
    assert _get_endpoint_type_from_content_type(content_type) == expected


@pytest.mark.parametrize(
    "content_type",
    [
        "text/html; charset=utf-8",
        "text/html;charset=UTF-8",
        "text/html; charset=ISO-8859-1",
    ],
)
@pytest.mark.asyncio
async def test_prepare_detects_html_with_charset_as_website(client, as_test_user, content_type):
    """Test that HTML pages with charset parameters are correctly detected as websites."""
    with patch("yapit.gateway.api.v1.documents.fetch_link") as mock_download:
        mock_download.return_value = _page(content_type)

        response = await client.post("/v1/documents/prepare", json={"url": "https://example.com/page.html"})

        assert response.status_code == 200
        data = DocumentPrepareResponse.model_validate(response.json())
        assert data.endpoint == "website"
        assert data.metadata.content_type == content_type


@pytest.mark.asyncio
async def test_prepare_website_returns_empty_uncached_pages(client, as_test_user):
    """Test that preparing a website always returns empty uncached pages."""
    with patch("yapit.gateway.api.v1.documents.fetch_link") as mock_download:
        mock_download.return_value = _page("text/html")

        response = await client.post("/v1/documents/prepare", json={"url": "https://example.com/page.html"})
        assert response.status_code == 200
        data = DocumentPrepareResponse.model_validate(response.json())
        assert data.endpoint == "website"
        assert data.uncached_pages == set()


def _page(content_type: str) -> FetchedDocument:
    return _fetched(b"<p>Test</p>", content_type)


def _fetched(content: bytes, content_type: str) -> FetchedDocument:
    site = SiteResponse(url="https://example.com/fetched", status=200, content_type=content_type)
    return FetchedDocument(content, content_type, site)


# Position update tests


@pytest.mark.asyncio
async def test_update_position(client, as_test_user):
    """Test updating document playback position."""
    # Create a document first
    r = await client.post("/v1/documents/text", json={"content": "Test content for position"})
    assert r.status_code == 201
    doc = DocumentCreateResponse.model_validate(r.json())

    # Update position without playing — should NOT set last_played_at
    r = await client.patch(f"/v1/documents/{doc.id}/position", json={"block_idx": 5})
    assert r.status_code == 200
    assert r.json() == {"ok": True}

    r = await client.get(f"/v1/documents/{doc.id}")
    assert r.status_code == 200
    assert r.json()["last_block_idx"] == 5
    assert r.json()["last_played_at"] is None

    # Update position while playing — should set last_played_at
    r = await client.patch(f"/v1/documents/{doc.id}/position", json={"block_idx": 7, "playing": True})
    assert r.status_code == 200

    r = await client.get(f"/v1/documents/{doc.id}")
    assert r.status_code == 200
    assert r.json()["last_block_idx"] == 7
    assert r.json()["last_played_at"] is not None


@pytest.mark.asyncio
async def test_update_position_not_found(client, as_test_user):
    """Test updating position for non-existent document."""
    r = await client.patch(
        "/v1/documents/00000000-0000-0000-0000-000000000000/position",
        json={"block_idx": 0},
    )
    assert r.status_code == 404


# --- Public/shared document access ---


@pytest.mark.asyncio
async def test_public_document_accessible_without_auth(client, app, as_test_user):
    """Shared documents are accessible without authentication."""
    r = await client.post("/v1/documents/text", json={"content": "Public content"})
    doc_id = r.json()["id"]
    await client.patch(f"/v1/documents/{doc_id}", json={"is_public": True})

    # Switch to anonymous
    app.dependency_overrides[authenticate_optional] = lambda: None
    r = await client.get(f"/v1/documents/{doc_id}")
    assert r.status_code == 200
    assert r.json()["original_text"] == "Public content"
    assert r.json()["is_owner"] is False
    assert r.json()["last_block_idx"] is None

    r = await client.get(f"/v1/documents/{doc_id}/blocks")
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_private_document_404_without_auth(client, app, as_test_user):
    """Private documents return 404 without authentication."""
    r = await client.post("/v1/documents/text", json={"content": "Private content"})
    doc_id = r.json()["id"]

    # Switch to anonymous
    app.dependency_overrides[authenticate_optional] = lambda: None
    r = await client.get(f"/v1/documents/{doc_id}")
    assert r.status_code == 404

    r = await client.get(f"/v1/documents/{doc_id}/blocks")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_owner_sees_full_document(client, as_test_user):
    """Owner gets is_owner=True, last_block_idx, and an offset-aware created."""
    r = await client.post("/v1/documents/text", json={"content": "My content"})
    doc_id = r.json()["id"]

    await client.patch(f"/v1/documents/{doc_id}/position", json={"block_idx": 3})

    r = await client.get(f"/v1/documents/{doc_id}")
    assert r.status_code == 200
    assert r.json()["is_owner"] is True
    assert r.json()["last_block_idx"] == 3
    # Consumers derive a local calendar date from this, so the offset has to be on the wire.
    assert datetime.fromisoformat(r.json()["created"]).tzinfo is not None


# --- Over-long metadata ---------------------------------------------------------------
# Titles, file names and URLs all exceed DocumentMetadata's column widths for real inputs
# (PDF metadata, uploaded filenames, long URLs). Before these were bounded, each raised a
# ValidationError inside the route and reached the client as an unhandled 500.


def test_over_long_title_and_file_name_are_clipped_not_rejected():
    meta = DocumentMetadata(
        content_type="application/pdf",
        total_pages=1,
        title="त" * 900,
        file_name="a" * 400 + ".pdf",
    )
    assert len(meta.title) == MAX_DOCUMENT_TITLE_LENGTH
    assert len(meta.file_name) == MAX_DOCUMENT_FILE_NAME_LENGTH


def test_metadata_url_fits_every_url_the_api_accepts():
    """A URL cannot be clipped without breaking it, so the request boundary has to reject
    anything DocumentMetadata could not store. pydantic's own HttpUrl cap is 2083.
    """
    url = "https://example.com/" + "a" * (MAX_DOCUMENT_URL_LENGTH - 20)
    assert DocumentMetadata(content_type="text/html", total_pages=1, url=url).url == url

    too_long = "https://example.com/" + "a" * MAX_DOCUMENT_URL_LENGTH
    with pytest.raises(ValidationError):
        DocumentPrepareRequest(url=too_long)


@pytest.mark.asyncio
async def test_over_long_client_title_is_rejected(client, as_test_user):
    r = await client.post("/v1/documents/text", json={"content": "x", "title": "t" * 5000})
    assert r.status_code == 422


@pytest.mark.parametrize("endpoint", ["md", "md-annotated", "og-preview"])
@pytest.mark.asyncio
async def test_document_reaches_a_stranger_only_once_shared(client, app, as_test_user, endpoint):
    text = {"content": "The body of the letter.", "title": "Letter to Ada"}
    document = (await client.post("/v1/documents/text", json=text)).json()["id"]

    async def ask_as_a_stranger():
        with patch.dict(app.dependency_overrides, {authenticate_optional: lambda: None}):
            return await client.get(f"/v1/documents/{document}/{endpoint}")

    refused = await ask_as_a_stranger()
    assert refused.status_code == 404
    assert "Ada" not in refused.text + str(refused.headers)

    await client.patch(f"/v1/documents/{document}", json={"is_public": True})
    assert (await ask_as_a_stranger()).status_code == 200
