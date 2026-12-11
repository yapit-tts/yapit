import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from yapit.gateway.document import defuddle_client
from yapit.gateway.document.defuddle_client import FetchedDocument, extract_page, fetch_link
from yapit.gateway.document.types import SiteResponse


def serve_markdown(monkeypatch, markdown: str) -> None:
    """A stub extraction service whose every extraction, of a linked page or of uploaded HTML, gives markdown."""

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"markdown": markdown, "title": None, "extraction_method": "static"})

    client = httpx.AsyncClient(base_url="http://defuddle", transport=httpx.MockTransport(handle))
    monkeypatch.setattr(defuddle_client, "_client", client)


async def linked_page(url: str) -> str:
    return (await extract_page(b"<html></html>", SiteResponse(url=url, status=200, content_type="text/html")))[0]


async def uploaded_html(url: str) -> str:
    return (await defuddle_client.extract_html("<html></html>", url))[0]


@pytest.mark.parametrize("extract", [linked_page, uploaded_html])
@pytest.mark.parametrize(
    "image",
    [
        "![Header Image](https://cdn.example/a.jpeg)",
        "[![Header Image](https://cdn.example/a.jpeg)](https://cdn.example/a-full.jpeg)",
    ],
)
async def test_a_caption_repeating_the_alt_text_of_the_image_before_it_is_dropped(monkeypatch, extract, image):
    serve_markdown(
        monkeypatch, f"{image}\n\nHeader Image\n\nFor decades, we have all known what good code looks like.\n"
    )
    markdown = await extract("https://example.com/post")
    assert markdown == f"{image}\n\nFor decades, we have all known what good code looks like.\n"


async def test_a_caption_repeating_the_alt_text_of_an_image_is_dropped(monkeypatch):
    serve_markdown(monkeypatch, "Intro.\n\n![A *red* barn](https://cdn.example/b.png)\n\nA\nred barn\n")
    markdown = await linked_page("https://example.com/post")
    assert markdown == "Intro.\n\n![A *red* barn](https://cdn.example/b.png)\n"


async def test_a_paragraph_after_an_image_saying_anything_else_is_kept(monkeypatch):
    page = (
        "![Header Image](https://cdn.example/a.jpeg)\n\n"
        "Header Image, taken in 2024\n\n"
        "[![Header Image](https://cdn.example/a.jpeg) full size](https://cdn.example/a-full.jpeg)\n\n"
        "Header Image\n\n"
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
    """A stub extraction service answering the gateway: tests set `service.answer` to its response."""
    service = SimpleNamespace(answer=None, asked=[], events=AsyncMock())

    def fetch(request: httpx.Request) -> httpx.Response:
        service.asked.append(request)
        return service.answer

    monkeypatch.setattr(
        defuddle_client, "_client", httpx.AsyncClient(base_url="http://defuddle", transport=httpx.MockTransport(fetch))
    )
    monkeypatch.setattr(defuddle_client, "log_event", service.events)
    return service


def fetched(content: bytes | httpx.AsyncByteStream, content_type: str | None = None, **site) -> httpx.Response:
    """The service's answer to a fetch: the body, under the site's label and what else the site answered."""
    headers = {
        "yapit-url": site.get("url", "https://example.com/test.pdf"),
        "yapit-status": str(site.get("status", 200)),
    }
    if content_type:
        headers["content-type"] = content_type
    if isinstance(content, bytes):
        return httpx.Response(200, headers=headers, content=content)
    return httpx.Response(200, headers=headers, stream=content)


class TestFetchLink:
    async def test_the_service_is_asked_for_the_link_within_the_cap(self, service):
        service.answer = fetched(b"%PDF-1.7 body", "application/pdf")

        document = await fetch_link("https://example.com/test.pdf", MAX_SIZE)

        assert [json.loads(r.content) for r in service.asked] == [
            {"url": "https://example.com/test.pdf", "max_bytes": MAX_SIZE}
        ]
        site = SiteResponse(url="https://example.com/test.pdf", status=200, content_type="application/pdf")
        assert document == FetchedDocument(b"%PDF-1.7 body", "application/pdf", site)
        service.events.assert_awaited_once()
        assert service.events.await_args.kwargs["data"] == {"content_type": "application/pdf", "size_bytes": 13}

    async def test_a_web_page_comes_back_as_its_bytes_with_what_the_site_answered(self, service):
        page = b"<!doctype html><title>Gone</title><div id=root></div>"
        service.answer = fetched(page, "text/html; charset=iso-8859-1", url="https://example.com/app/route", status=404)

        document = await fetch_link("https://example.com/route", MAX_SIZE)

        site = SiteResponse(
            url="https://example.com/app/route", status=404, content_type="text/html; charset=iso-8859-1"
        )
        assert document == FetchedDocument(page, "text/html; charset=iso-8859-1", site)

    @pytest.mark.parametrize("headers", [{}, {"content-type": "text/html"}])
    async def test_a_pdf_is_read_as_a_pdf_whatever_its_label(self, service, headers):
        service.answer = fetched(b"%PDF-1.7 body", headers.get("content-type"))

        assert (await fetch_link("https://example.com/paper", MAX_SIZE)).content_type == "application/pdf"

    async def test_bytes_nothing_names_are_octet_stream(self, service):
        service.answer = fetched(b"Some content")

        assert (await fetch_link("https://example.com/test", MAX_SIZE)).content_type == "application/octet-stream"

    async def test_a_body_past_the_cap_is_refused_while_it_streams(self, service):
        service.answer = fetched(_chunks(b"x" * 8192, 200), "application/pdf")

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
        service.answer = fetched(_chunks(b"x" * 1024, 1024), "application/pdf")

        assert len((await fetch_link("https://example.com/test.pdf", 1024 * 1024)).content) == 1024 * 1024

    async def test_a_download_cut_short_reads_as_a_link_that_cannot_be_reached(self, service):
        service.answer = fetched(_cut_short(), "application/pdf")

        with pytest.raises(HTTPException, match="Unable to reach URL") as refused:
            await fetch_link("https://example.com/test.pdf", MAX_SIZE)
        assert refused.value.status_code == 422
        assert service.events.await_args.kwargs["data"]["error"] == "request_error"


class TestExtractPage:
    async def test_the_page_goes_back_as_it_came_with_what_the_site_answered(self, service):
        service.answer = httpx.Response(
            200, json={"markdown": "We walked.", "title": "A walk", "extraction_method": "playwright"}
        )
        site = SiteResponse(
            url="https://example.com/app/route", status=404, content_type="text/html; charset=iso-8859-1"
        )

        assert await extract_page(b"<div id=root></div>", site) == ("We walked.", "A walk", "playwright")

        [asked] = service.asked
        assert (asked.url.path, asked.content) == ("/extract-fetched", b"<div id=root></div>")
        sent = {k: asked.headers[k] for k in ("yapit-url", "yapit-status", "content-type")}
        assert sent == {
            "yapit-url": "https://example.com/app/route",
            "yapit-status": "404",
            "content-type": "text/html; charset=iso-8859-1",
        }

    @pytest.mark.parametrize(
        ("code", "message"),
        [
            (422, "Page not found - check the URL"),
            (413, "File too large: downloaded 20971521 bytes exceeds maximum of 20971520 bytes"),
        ],
    )
    async def test_a_page_the_service_will_not_extract_reaches_the_reader_as_it_words_it(self, service, code, message):
        service.answer = httpx.Response(code, json={"error": message})

        with pytest.raises(HTTPException) as refused:
            await linked_page("https://example.com/old-post")
        assert (refused.value.status_code, refused.value.detail) == (code, message)

    async def test_chromium_at_capacity_reads_as_a_busy_service(self, service):
        service.answer = httpx.Response(503, json={"error": "Service at capacity, try again shortly"})

        with pytest.raises(HTTPException, match="busy") as refused:
            await linked_page("https://example.com/app")
        assert refused.value.status_code == 503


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
