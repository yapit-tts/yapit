"""An arXiv link: whichever page of the paper it names, its title from the arXiv API, and its text from the HTML
version where arXiv has one.
"""

from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from fastapi import HTTPException

from yapit.gateway.api.v1 import documents
from yapit.gateway.api.v1.documents import arxiv_transport

from .test_documents import FIXTURES_DIR, _fetched, poll_for_document

PDF = (FIXTURES_DIR / "minimal.pdf").read_bytes()
FEED = """<feed xmlns="http://www.w3.org/2005/Atom">
  <title>arXiv Query</title>
  <entry><title> Attention Is All You Need </title></entry>
</feed>"""


@pytest.fixture
def arxiv_api(app, monkeypatch):
    """The arXiv API: answers the queued responses in turn, and keeps the requests and the waits between them."""
    api = SimpleNamespace(responses=[], requests=[], waits=[])

    def answer(request: httpx.Request) -> httpx.Response:
        api.requests.append(str(request.url))
        return api.responses.pop(0)

    async def sleep(seconds: float) -> None:
        api.waits.append(seconds)

    asyncio_seen = SimpleNamespace(**{name: getattr(documents.asyncio, name) for name in documents.asyncio.__all__})
    asyncio_seen.sleep = sleep
    monkeypatch.setattr(documents, "asyncio", asyncio_seen)
    app.dependency_overrides[arxiv_transport] = lambda: httpx.MockTransport(answer)
    yield api
    del app.dependency_overrides[arxiv_transport]


def site(pages: dict[str, object]):
    """What the service that fetches links finds at each URL; an exception there is its refusal."""

    async def fetch_link(url: str, max_size: int):
        found = pages[url]
        if isinstance(found, Exception):
            raise found
        return found

    return patch("yapit.gateway.api.v1.documents.fetch_link", fetch_link)


async def prepare(client, url: str) -> dict:
    response = await client.post("/v1/documents/prepare", json={"url": url})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    "link",
    [
        "https://arxiv.org/abs/1706.03762",
        "https://www.arxiv.org/html/1706.03762",
        "https://www.alphaxiv.org/abs/1706.03762",
        "https://ar5iv.labs.google.com/abs/1706.03762",
    ],
)
async def test_every_link_to_a_paper_prepares_its_pdf_under_its_arxiv_title(client, as_test_user, arxiv_api, link):
    arxiv_api.responses = [httpx.Response(200, text=FEED)]

    with site({"https://arxiv.org/pdf/1706.03762": _fetched(PDF, "application/pdf")}):
        prepared = await prepare(client, link)

    assert prepared["metadata"]["url"] == "https://arxiv.org/pdf/1706.03762"
    assert prepared["metadata"]["title"] == "Attention Is All You Need"
    assert arxiv_api.requests == ["https://export.arxiv.org/api/query?id_list=1706.03762"]


@pytest.mark.parametrize(
    ("responses", "title", "waits"),
    [
        ([httpx.Response(503), httpx.Response(200, text=FEED)], "Attention Is All You Need", [1]),
        ([httpx.Response(503), httpx.Response(503)], "Test PDF Title", [1]),
        ([httpx.Response(200, text="<feed/>")], "Test PDF Title", []),
        ([httpx.Response(200, text=FEED.replace(" Attention Is All You Need ", ""))], "Test PDF Title", []),
    ],
    ids=["asked again", "down", "paper unknown", "entry without a title"],
)
async def test_the_pdfs_own_title_stands_in_where_arxiv_gives_none(
    client, as_test_user, arxiv_api, responses, title, waits
):
    arxiv_api.responses = responses

    with site({"https://arxiv.org/pdf/1706.03762": _fetched(PDF, "application/pdf")}):
        prepared = await prepare(client, "https://arxiv.org/abs/1706.03762")

    assert prepared["metadata"]["title"] == title
    assert arxiv_api.waits == waits


@pytest.mark.parametrize(
    ("html", "markdown", "text"),
    [
        (
            _fetched(b"<p>paper</p>", "text/html"),
            "See [Figure 1](x1.png).",
            "See [Figure 1](https://example.com/x1.png).",
        ),
        (_fetched(b"<p>paper</p>", "text/html"), " \n", None),
        (HTTPException(422, "Unable to reach URL"), "", None),
    ],
    ids=["html version", "html version with no text", "no html version"],
)
async def test_a_papers_text_comes_from_its_html_version_else_from_its_pdf(
    client, as_test_user, arxiv_api, html, markdown, text
):
    arxiv_api.responses = [httpx.Response(200, text=FEED)]

    async def extract_page(content, fetched_from):
        return markdown, None, "static"

    pages = {"https://arxiv.org/pdf/1706.03762": _fetched(PDF, "application/pdf")}
    with (
        site(pages | {"https://arxiv.org/html/1706.03762": html}),
        patch("yapit.gateway.api.v1.documents.extract_page", extract_page),
    ):
        prepared = await prepare(client, "https://arxiv.org/abs/1706.03762")
        accepted = await client.post("/v1/documents/document", json={"hash": prepared["hash"]})
        done = await poll_for_document(client, accepted.json()["extraction_id"])

    document = (await client.get(f"/v1/documents/{done.document_id}")).json()
    assert document["title"] == "Attention Is All You Need"
    if text:
        assert document["original_text"] == text
    else:
        assert "minimal" in document["original_text"].lower() or "test" in document["original_text"].lower()
