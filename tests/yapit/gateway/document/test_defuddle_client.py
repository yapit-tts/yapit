import httpx
import pytest
from fastapi import HTTPException

from yapit.gateway.document import defuddle_client

REFUSAL = "This site's robots.txt does not allow yapit to fetch this page"


@pytest.fixture
def extraction_service(monkeypatch):
    """The extraction service, refusing every URL the way it refuses one robots.txt disallows."""

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"error": REFUSAL})

    client = httpx.AsyncClient(base_url="http://defuddle", transport=httpx.MockTransport(handle))
    monkeypatch.setattr(defuddle_client, "_client", client)


@pytest.mark.asyncio
async def test_a_refused_extraction_reaches_the_api_as_its_reason(extraction_service):
    with pytest.raises(HTTPException) as exc_info:
        await defuddle_client.extract_website("https://example.com/private")
    assert exc_info.value.status_code == 422
    assert exc_info.value.detail == REFUSAL


@pytest.mark.asyncio
async def test_a_refused_robots_check_reaches_the_api_as_its_reason(extraction_service):
    with pytest.raises(HTTPException) as exc_info:
        await defuddle_client.assert_robots_allow("https://example.com/private")
    assert exc_info.value.status_code == 422
    assert exc_info.value.detail == REFUSAL


def serve_markdown(monkeypatch, markdown: str) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"markdown": markdown, "title": None, "extraction_method": "static"})

    client = httpx.AsyncClient(base_url="http://defuddle", transport=httpx.MockTransport(handle))
    monkeypatch.setattr(defuddle_client, "_client", client)


@pytest.mark.asyncio
async def test_a_caption_repeating_the_alt_text_of_a_linked_image_is_dropped(monkeypatch):
    serve_markdown(
        monkeypatch,
        "[![Header Image](https://cdn.example/a.jpeg)](https://cdn.example/a-full.jpeg)\n\n"
        "Header Image\n\n"
        "For decades, we have all known what good code looks like.\n",
    )
    markdown, _, _ = await defuddle_client.extract_website("https://example.com/post")
    assert markdown == (
        "[![Header Image](https://cdn.example/a.jpeg)](https://cdn.example/a-full.jpeg)\n\n"
        "For decades, we have all known what good code looks like.\n"
    )


@pytest.mark.asyncio
async def test_a_caption_repeating_the_alt_text_of_an_image_is_dropped(monkeypatch):
    serve_markdown(monkeypatch, "Intro.\n\n![A *red* barn](https://cdn.example/b.png)\n\nA\nred barn\n")
    markdown, _, _ = await defuddle_client.extract_website("https://example.com/post")
    assert markdown == "Intro.\n\n![A *red* barn](https://cdn.example/b.png)\n\n"


@pytest.mark.asyncio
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
    markdown, _, _ = await defuddle_client.extract_website("https://example.com/post")
    assert markdown == page
