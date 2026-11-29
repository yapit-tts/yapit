import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from yapit.gateway.document import defuddle_client
from yapit.gateway.document.defuddle_client import FetchedDocument, FetchedPage, fetch_link


def serve_markdown(monkeypatch, markdown: str) -> None:
    """A stub extraction service whose every extraction, of a linked page or of uploaded HTML, gives markdown."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/fetch":
            page = {"markdown": markdown, "title": None, "extraction_method": "static"}
            page |= {"content_type": "text/html", "size_bytes": 900, "fetch_ms": 40}
            return httpx.Response(200, headers={"yapit-fetched": "page"}, json=page)
        return httpx.Response(200, json={"markdown": markdown, "title": None, "extraction_method": "html-direct"})

    client = httpx.AsyncClient(base_url="http://defuddle", transport=httpx.MockTransport(handle))
    monkeypatch.setattr(defuddle_client, "_client", client)
    monkeypatch.setattr(defuddle_client, "log_event", AsyncMock())


async def linked_page(url: str) -> str:
    page = await fetch_link(url, MAX_SIZE)
    assert isinstance(page, FetchedPage)
    return page.markdown


async def uploaded_html(url: str) -> str:
    return (await defuddle_client.extract_html("<html></html>", url))[0]


@pytest.mark.parametrize("extract", [linked_page, uploaded_html])
async def test_a_caption_repeating_the_alt_text_of_the_image_before_it_is_dropped(monkeypatch, extract):
    serve_markdown(
        monkeypatch,
        "![Header Image](https://cdn.example/a.jpeg)\n\n"
        "Header Image\n\n"
        "For decades, we have all known what good code looks like.\n",
    )
    markdown = await extract("https://example.com/post")
    assert markdown == (
        "![Header Image](https://cdn.example/a.jpeg)\n\nFor decades, we have all known what good code looks like.\n"
    )


async def test_a_caption_repeating_the_alt_text_of_an_image_is_dropped(monkeypatch):
    serve_markdown(monkeypatch, "Intro.\n\n![A *red* barn](https://cdn.example/b.png)\n\nA\nred barn\n")
    markdown = await linked_page("https://example.com/post")
    assert markdown == "Intro.\n\n![A *red* barn](https://cdn.example/b.png)\n"


async def test_a_paragraph_after_an_image_saying_anything_else_is_kept(monkeypatch):
    page = (
        "![Header Image](https://cdn.example/a.jpeg)\n\n"
        "Header Image, taken in 2024\n\n"
        "![](https://cdn.example/c.png)\n\n"
        "At 100% coverage, the leverage you get from the tests increases.\n\n"
        "Header Image\n\n"
        "![Refer to caption](https://cdn.example/left.png)\n\n"
        "![Refer to caption](https://cdn.example/right.png)\n"
    )
    serve_markdown(monkeypatch, page)
    markdown = await linked_page("https://example.com/post")
    assert markdown == page


MAX_SIZE = 100 * 1024 * 1024


@pytest.fixture
def service(monkeypatch):
    """A stub extraction service answering the gateway's fetches: tests set `service.answer` to its response."""
    service = SimpleNamespace(answer=None, asked=[], events=AsyncMock())

    def fetch(request: httpx.Request) -> httpx.Response:
        service.asked.append(json.loads(request.content))
        return service.answer

    monkeypatch.setattr(
        defuddle_client, "_client", httpx.AsyncClient(base_url="http://defuddle", transport=httpx.MockTransport(fetch))
    )
    monkeypatch.setattr(defuddle_client, "log_event", service.events)
    return service


class TestFetchDocument:
    async def test_the_service_is_asked_for_the_link_within_the_cap(self, service):
        service.answer = httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.7 body")

        fetched = await fetch_link("https://example.com/test.pdf", MAX_SIZE)

        assert service.asked == [{"url": "https://example.com/test.pdf", "max_bytes": MAX_SIZE}]
        assert fetched == FetchedDocument(b"%PDF-1.7 body", "application/pdf")
        service.events.assert_awaited_once()
        assert service.events.await_args.kwargs["data"] == {"content_type": "application/pdf", "size_bytes": 13}

    async def test_a_web_page_comes_back_extracted(self, service):
        page = {
            "markdown": "We walked to the Prater.",
            "title": "A walk",
            "extraction_method": "static",
            "content_type": "text/html; charset=utf-8",
            "size_bytes": 2048,
            "fetch_ms": 120,
        }
        service.answer = httpx.Response(200, headers={"yapit-fetched": "page"}, json=page)

        assert await fetch_link("https://example.com/walk", MAX_SIZE) == FetchedPage(**page)
        recorded = service.events.await_args.kwargs
        assert recorded["data"] == {"content_type": "text/html; charset=utf-8", "size_bytes": 2048}
        assert recorded["duration_ms"] == 120

    async def test_chromium_at_capacity_reads_as_a_busy_service(self, service):
        service.answer = httpx.Response(503, json={"error": "Service at capacity, try again shortly"})

        with pytest.raises(HTTPException, match="busy") as refused:
            await fetch_link("https://example.com/app", MAX_SIZE)
        assert refused.value.status_code == 503

    @pytest.mark.parametrize("headers", [{}, {"content-type": "text/html"}])
    async def test_a_pdf_is_read_as_a_pdf_whatever_its_label(self, service, headers):
        service.answer = httpx.Response(200, headers=headers, content=b"%PDF-1.7 body")

        assert (await fetch_link("https://example.com/paper", MAX_SIZE)).content_type == "application/pdf"

    async def test_bytes_nothing_names_are_octet_stream(self, service):
        service.answer = httpx.Response(200, content=b"Some content")

        assert (await fetch_link("https://example.com/test", MAX_SIZE)).content_type == "application/octet-stream"

    async def test_a_body_past_the_cap_is_refused_while_it_streams(self, service):
        service.answer = httpx.Response(
            200, headers={"content-type": "application/pdf"}, stream=_chunks(b"x" * 8192, 200)
        )

        with pytest.raises(HTTPException, match="File too large: downloaded") as refused:
            await fetch_link("https://example.com/test.pdf", 1024 * 1024)
        assert refused.value.status_code == 413

    @pytest.mark.parametrize("code", [413, 422])
    async def test_a_refusal_reaches_the_reader_as_the_service_words_it(self, service, code):
        message = "This site's robots.txt does not allow yapit to fetch this page"
        service.answer = httpx.Response(code, json={"error": message})

        with pytest.raises(HTTPException) as refused:
            await fetch_link("https://example.com/private", MAX_SIZE)
        assert (refused.value.status_code, refused.value.detail) == (code, message)
        service.events.assert_not_awaited()

    @pytest.mark.parametrize(
        ("failure", "recorded"),
        [
            (
                {"error": "Page not found - check the URL", "fetch_error": "http_status", "status": 404},
                (404, {"error": "http_status"}),
            ),
            (
                {
                    "error": "Unable to reach URL",
                    "fetch_error": "request_error",
                    "status": 0,
                    "detail": "other side closed",
                },
                (0, {"error": "request_error", "detail": "other side closed"}),
            ),
        ],
    )
    async def test_a_site_that_failed_is_recorded_with_its_status(self, service, failure, recorded):
        service.answer = httpx.Response(422, json=failure)

        with pytest.raises(HTTPException) as refused:
            await fetch_link("https://example.com/missing.pdf", MAX_SIZE)
        assert refused.value.detail == failure["error"]
        kwargs = service.events.await_args.kwargs
        assert (kwargs["status_code"], kwargs["data"]) == recorded

    async def test_a_body_exactly_at_the_cap_comes_through(self, service):
        service.answer = httpx.Response(
            200, headers={"content-type": "application/pdf"}, stream=_chunks(b"x" * 1024, 1024)
        )

        assert len((await fetch_link("https://example.com/test.pdf", 1024 * 1024)).content) == 1024 * 1024

    async def test_a_download_cut_short_reads_as_a_link_that_cannot_be_reached(self, service):
        service.answer = httpx.Response(200, headers={"content-type": "application/pdf"}, stream=_cut_short())

        with pytest.raises(HTTPException, match="Unable to reach URL") as refused:
            await fetch_link("https://example.com/test.pdf", MAX_SIZE)
        assert refused.value.status_code == 422
        assert service.events.await_args.kwargs["data"]["error"] == "request_error"


class _chunks(httpx.AsyncByteStream):
    def __init__(self, chunk: bytes, count: int):
        self.chunk, self.count = chunk, count

    async def __aiter__(self):
        for _ in range(self.count):
            yield self.chunk


class _cut_short(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"%PDF-1.7 the first part"
        raise httpx.RemoteProtocolError("peer closed connection without sending complete message body")
