"""What preparing a link or an upload answers, and what each create endpoint makes of it or refuses."""

from dataclasses import replace
from unittest.mock import patch

import pymupdf
import pytest

from yapit.gateway.api.v1 import documents
from yapit.gateway.document.types import CachedDocument, PageResult
from yapit.gateway.domain_models import DocumentMetadata

from ..document.test_epub_book import book
from ..document.test_epub_processor import needs_pandoc
from .test_ai_extraction_billing import AI_CONFIG, _cache_pages, ai_extractor  # noqa: F401
from .test_documents import FIXTURES_DIR, _fetched, poll_for_document

PDF = (FIXTURES_DIR / "multipage.pdf").read_bytes()


async def upload(client, content: bytes, name: str, content_type: str, **form) -> dict:
    response = await client.post(
        "/v1/documents/prepare/upload", files={"file": (name, content, content_type)}, data=form
    )
    assert response.status_code == 200, response.text
    return response.json()


async def extracted(client, prepared: dict, **request) -> dict:
    accepted = await client.post("/v1/documents/document", json={"hash": prepared["hash"], **request})
    assert accepted.status_code == 202, accepted.text
    done = await poll_for_document(client, accepted.json()["extraction_id"])
    assert done.error is None
    return (await client.get(f"/v1/documents/{done.document_id}")).json()


async def test_the_formats_on_offer_without_and_with_ai(client, app, ai_extractor):  # noqa: F811
    app.state.ai_extractor_config = None
    without = (await client.get("/v1/documents/supported-formats")).json()
    app.state.ai_extractor_config = replace(
        AI_CONFIG, supported_mime_types=frozenset({"application/pdf", "image/tiff"}), supports_batch=True
    )
    with_ai = (await client.get("/v1/documents/supported-formats")).json()

    assert without["formats"]["application/pdf"] == {"free": True, "ai": False, "has_pages": True, "batch": False}
    assert "image/tiff" not in without["formats"]
    assert ".tif" not in without["accept"]
    assert with_ai["formats"]["application/pdf"] == {"free": True, "ai": True, "has_pages": True, "batch": True}
    assert with_ai["formats"]["image/tiff"] == {"free": False, "ai": True, "has_pages": False, "batch": False}
    assert {"image/tiff", ".tif", ".tiff", ".epub"} <= set(with_ai["accept"].split(","))


async def test_the_same_upload_is_read_once_and_reports_what_ai_already_extracted(
    client,
    app,
    as_test_user,
    ai_extractor,  # noqa: F811
    metrics_events,
):
    first = await upload(client, PDF, "book.pdf", "application/pdf")
    assert first["uncached_pages"] == [0, 1, 2]
    assert metrics_events() == []

    await _cache_pages(app, first["content_hash"], [1])
    second = await upload(client, PDF, "renamed.pdf", "application/pdf")

    assert second == first | {"uncached_pages": [0, 2]}
    assert [e["data"]["cache_type"] for e in metrics_events()] == ["upload"]


@pytest.mark.parametrize(
    ("name", "content", "content_type"),
    [
        ("book", PDF, "application/pdf"),
        ("book.zip", book("<p>x</p>"), "application/epub+zip"),
        # An archiver that wrote the mimetype file elsewhere than first
        ("book.EPUB", book("<p>x</p>").replace(b"mimetypeapplication/epub+zip", b"mimetypeapplication/nope+zip"), None),
    ],
    ids=["pdf", "epub", "epub by its name"],
)
async def test_an_upload_of_no_stated_type_is_told_by_its_bytes_then_by_its_name(
    client, as_test_user, name, content, content_type
):
    prepared = await upload(client, content, name, "application/octet-stream")

    assert prepared["metadata"]["content_type"] == (content_type or "application/epub+zip")


@pytest.mark.parametrize(
    ("content", "status", "detail"),
    [(b"", 422, "Empty file"), (b"\0\1\2", 415, "Unsupported content type")],
)
async def test_an_upload_with_nothing_to_read_is_refused(client, as_test_user, content, status, detail):
    files = {"file": ("data.bin", content, "application/octet-stream")}

    response = await client.post("/v1/documents/prepare/upload", files=files)

    assert response.status_code == status
    assert detail in response.json()["detail"]


@pytest.mark.parametrize(
    "content", [b"PK not a zip", book("x").replace(b"META-INF", b"META-OUT")], ids=["no archive", "no container"]
)
async def test_a_broken_epub_is_refused_at_upload(client, as_test_user, content):
    files = {"file": ("book.epub", content, "application/epub+zip")}

    response = await client.post("/v1/documents/prepare/upload", files=files)

    assert response.status_code == 422
    assert "Invalid EPUB file" in response.json()["detail"]


async def test_an_epub_with_too_many_files_is_refused_at_upload(client, as_test_user, monkeypatch):
    monkeypatch.setattr(documents.epub, "MAX_ZIP_ENTRIES", 2)
    files = {"file": ("book.epub", book("<p>x</p>"), "application/epub+zip")}

    response = await client.post("/v1/documents/prepare/upload", files=files)

    assert response.status_code == 422
    assert "too many files" in response.json()["detail"]


@needs_pandoc
async def test_an_uploaded_epub_becomes_a_document_titled_by_the_book(client, as_test_user):
    title = '<t:title xmlns:t="http://purl.org/dc/elements/1.1/">Walden</t:title>'
    prepared = await upload(
        client, book("<h1>Economy</h1><p>I lived alone.</p>", metadata=title), "w.epub", "application/epub+zip"
    )

    document = await extracted(client, prepared, title="Asked for")

    assert document["title"] == "Walden"
    assert document["original_text"] == "# Economy\n\nI lived alone."


async def test_an_uploaded_text_becomes_a_document_titled_by_its_file(client, as_test_user):
    prepared = await upload(client, "Größe matters.".encode(), "On size.txt", "text/plain")

    document = await extracted(client, prepared)

    assert document["title"] == "On size"
    assert document["original_text"] == "Größe matters."


async def test_new_documents_are_shared_where_the_reader_set_that(client, as_test_user):
    await client.patch("/v1/users/me/preferences", json={"default_documents_public": True})
    prepared = await upload(client, b"Text.", "a.txt", "text/plain")

    assert (await extracted(client, prepared))["is_public"] is True
    created = await client.post("/v1/documents/text", json={"content": "Text."})
    assert (await client.get(f"/v1/documents/{created.json()['id']}")).json()["is_public"] is True


async def prepared_link(client, content: bytes, content_type: str) -> str:
    with patch("yapit.gateway.api.v1.documents.fetch_link") as fetch:
        fetch.return_value = _fetched(content, content_type)
        response = await client.post("/v1/documents/prepare", json={"url": "https://example.com/x"})
    assert response.status_code == 200, response.text
    return response.json()["hash"]


async def test_each_kind_of_link_is_created_at_its_own_endpoint(client, as_test_user):
    page = await prepared_link(client, b"<p>Hello</p>", "text/html")
    refused = await client.post("/v1/documents/document", json={"hash": page})
    assert (refused.status_code, "Use /website" in refused.json()["detail"]) == (422, True)

    app_cache = await upload(client, b"Text.", "a.txt", "text/plain")
    refused = await client.post("/v1/documents/website", json={"hash": app_cache["hash"]})
    assert (refused.status_code, "Use /document" in refused.json()["detail"]) == (422, True)


@pytest.mark.parametrize("endpoint", ["document", "website"])
async def test_creating_from_something_never_prepared_is_not_found(client, as_test_user, endpoint):
    response = await client.post(f"/v1/documents/{endpoint}", json={"hash": "never"})

    assert response.status_code == 404
    assert "Have you called /prepare" in response.json()["detail"]


@pytest.mark.parametrize("content_type", ["text/plain", "text/html; charset=utf-8"])
async def test_a_link_to_an_empty_file_is_refused_as_empty(client, content_type):
    with patch("yapit.gateway.api.v1.documents.fetch_link") as fetch:
        fetch.return_value = _fetched(b"", content_type)
        response = await client.post("/v1/documents/prepare", json={"url": "https://example.com/empty"})

    assert response.status_code == 422
    assert "file is empty" in response.json()["detail"]


@pytest.mark.parametrize(("endpoint", "content_type"), [("document", "text/plain"), ("website", "text/html")])
async def test_a_prepared_file_with_no_bytes_makes_no_document(client, app, as_test_user, endpoint, content_type):
    metadata = DocumentMetadata(
        content_type=content_type, total_pages=1, title=None, url=None, file_name=None, file_size=0
    )
    cached = CachedDocument(metadata=metadata, content=b"")
    await app.state.document_cache.store("empty", cached.model_dump_json().encode())

    response = await client.post(f"/v1/documents/{endpoint}", json={"hash": "empty"})

    assert response.status_code == 500
    assert "no content" in response.json()["detail"]


@pytest.mark.parametrize(
    ("request_", "status", "detail"),
    [
        ({"batch_mode": True}, 422, "batch_mode requires ai_transform=true"),
        ({"ai_transform": True, "batch_mode": True}, 422, "Batch mode is not supported"),
        ({"ai_transform": True}, 503, "AI transform not configured"),
    ],
)
async def test_ai_requests_a_server_without_ai_refuses(client, as_test_user, request_, status, detail):
    prepared = await upload(client, PDF, "book.pdf", "application/pdf")

    response = await client.post("/v1/documents/document", json={"hash": prepared["hash"], **request_})

    assert response.status_code == status
    assert detail in response.json()["detail"]


async def test_ai_refuses_a_format_it_does_not_read(client, as_test_user, ai_extractor):  # noqa: F811
    prepared = await upload(client, b"Text.", "a.txt", "text/plain")

    response = await client.post("/v1/documents/document", json={"hash": prepared["hash"], "ai_transform": True})

    assert response.status_code == 422
    assert "AI transform not supported for text/plain" in response.json()["detail"]


# Extractions in the background


async def test_a_reader_runs_only_so_many_extractions_at_once(client, as_test_user, monkeypatch):
    monkeypatch.setattr(documents, "MAX_CONCURRENT_EXTRACTIONS", 0)
    prepared = await upload(client, PDF, "book.pdf", "application/pdf")

    refused = await client.post("/v1/documents/document", json={"hash": prepared["hash"]})
    assert refused.status_code == 429

    monkeypatch.setattr(documents, "MAX_CONCURRENT_EXTRACTIONS", 1)
    await extracted(client, prepared)
    await extracted(client, prepared)


async def finished(client, prepared: dict, **request) -> str:
    """Create, wait for the background work to end, and return the extraction's id."""
    accepted = await client.post("/v1/documents/document", json={"hash": prepared["hash"], **request})
    assert accepted.status_code == 202, accepted.text
    await documents.asyncio.gather(*documents._background_tasks)
    return accepted.json()["extraction_id"]


async def status_of(client, extraction_id: str) -> dict:
    return (await client.post("/v1/documents/extraction/status", json={"extraction_id": extraction_id})).json()


async def test_a_cancelled_extraction_makes_no_document(client, app, as_test_user):
    prepared = await upload(client, PDF, "book.pdf", "application/pdf")
    started, cancelled = documents.asyncio.Event(), documents.asyncio.Event()

    async def held_extraction(content, pages):
        started.set()
        await cancelled.wait()
        for page in ():
            yield page

    with patch.object(documents.pdf, "extract", held_extraction):
        accepted = await client.post("/v1/documents/document", json={"hash": prepared["hash"]})
        extraction = accepted.json()["extraction_id"]
        await started.wait()
        response = await client.post("/v1/documents/extraction/cancel", json={"extraction_id": extraction})
        assert response.json() == {"status": "cancelled"}
        cancelled.set()
        await documents.asyncio.gather(*documents._background_tasks)

    assert (await status_of(client, extraction))["status"] == "processing"
    assert (await client.get("/v1/documents")).json() == []


async def test_a_document_over_a_processors_limits_says_so(client, as_test_user, metrics_events):
    small = replace(documents.pdf.config, max_file_size=10)
    prepared = await upload(client, PDF, "book.pdf", "application/pdf")

    with patch.object(documents.pdf, "config", small):
        status = await status_of(client, await finished(client, prepared))

    assert status["status"] == "complete"
    assert "exceeds the maximum allowed size of 10 bytes" in status["error"]
    [error] = [e for e in metrics_events() if e["event_type"] == "document_extraction_error"]
    assert error["data"]["error_type"] == "ValidationError"


async def test_an_extraction_that_crashes_says_so_and_frees_its_slot(client, app, as_test_user, metrics_events):
    prepared = await upload(client, PDF, "book.pdf", "application/pdf")

    with patch.object(documents.pdf, "extract", side_effect=RuntimeError("disk full")):
        status = await status_of(client, await finished(client, prepared))

    assert (status["error"], status["document_id"]) == ("Extraction failed. Please try again.", None)
    assert {"document_extraction_error"} <= {e["event_type"] for e in metrics_events()}
    assert int(await app.state.redis_client.get(f"ratelimit:extraction:{as_test_user.id}")) == 0


async def test_a_pdf_without_text_still_becomes_a_document(client, as_test_user):
    blank = pymupdf.open()
    blank.new_page()
    prepared = await upload(client, blank.tobytes(), "blank.pdf", "application/pdf")

    assert (await extracted(client, prepared))["original_text"] == ""


async def test_a_result_redis_does_not_take_still_frees_the_readers_slot(client, app, as_test_user, monkeypatch):
    redis = app.state.redis_client
    prepared = await upload(client, PDF, "book.pdf", "application/pdf")
    store = redis.set

    async def refuse_results(name, *args, **kwargs):
        if name.startswith("async_extraction:"):
            raise ConnectionError("redis is full")
        return await store(name, *args, **kwargs)

    monkeypatch.setattr(redis, "set", refuse_results)
    extraction = await finished(client, prepared)

    assert (await status_of(client, extraction))["status"] == "processing"
    assert int(await redis.get(f"ratelimit:extraction:{as_test_user.id}")) == 0


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (402, documents.AI_OUT_OF_CREDIT_MESSAGE),
        (500, "Document extraction failed. Please try again later."),
    ],
    ids=["out of credit", "down"],
)
async def test_an_ai_that_reads_no_page_says_why(client, as_subscribed_user, ai_extractor, status, message):  # noqa: F811
    async def refuse(content, content_type, content_hash, pages, **kwargs):
        for page_idx in pages:
            yield PageResult(page_idx, None, 0, 0, 0, is_fallback=False, cancelled=False, error_status=status)

    ai_extractor.extract = refuse
    prepared = await upload(client, PDF, "book.pdf", "application/pdf")

    extraction = await finished(client, prepared, ai_transform=True, extraction_prompt="Read it.")

    assert (await status_of(client, extraction))["error"] == message
