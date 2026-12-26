"""Books made to take more than their share: their uploader is told, and everyone else is served meanwhile."""

import asyncio
import io
import zipfile
from contextlib import asynccontextmanager
from itertools import pairwise

import pytest

from yapit.gateway.document.processors import epub

from ..document.test_epub_book import book
from ..document.test_epub_processor import needs_pandoc
from .test_document_links import upload
from .test_documents import poll_for_document

MB = 2**20


def packed(content: bytes) -> bytes:
    """The same book, compressed."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as plain, zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for info in plain.infolist():
            method = zipfile.ZIP_STORED if info.filename == "mimetype" else zipfile.ZIP_DEFLATED
            archive.writestr(info.filename, plain.read(info), method)
    return buffer.getvalue()


@asynccontextmanager
async def others_served(client):
    """Asks the gateway for something else all through the block, and fails if it went a second without answering."""
    loop = asyncio.get_running_loop()
    await client.get("/health")  # a process's first request waits for FastAPI to build the routes
    answered = [loop.time()]

    async def ask():
        while True:
            assert (await client.get("/health")).status_code == 200
            answered.append(loop.time())
            await asyncio.sleep(0.01)

    asking = asyncio.create_task(ask())
    try:
        yield
    finally:
        asking.cancel()
        await asyncio.wait([asking])
    assert max(after - before for before, after in pairwise(answered)) < 1


async def refusal(client, prepared: dict) -> str | None:
    accepted = await client.post("/v1/documents/document", json={"hash": prepared["hash"]})
    assert accepted.status_code == 202, accepted.text
    return (await poll_for_document(client, accepted.json()["extraction_id"], timeout=60)).error


async def test_a_book_that_never_finishes_converting_stalls_nobody_and_is_refused(client, as_test_user, monkeypatch):
    monkeypatch.setattr(epub, "CONVERT_SECONDS", 3)
    prepared = await upload(client, packed(book(" " * MB)), "book.epub", "application/epub+zip")

    async with others_served(client):
        error = await refusal(client, prepared)

    assert error == "This EPUB takes too long to convert."


async def test_a_book_whose_contents_list_takes_seconds_to_read_stalls_nobody(client, as_test_user):
    content = packed(book("<p>x</p>", metadata="<a/>" * (3 * MB)))

    async with others_served(client):
        await upload(client, content, "book.epub", "application/epub+zip")


@pytest.mark.parametrize(
    ("limit", "value", "detail"),
    [
        ("UPLOAD_SECONDS", 0.1, "This EPUB takes too long to convert."),
        ("MEMORY_LIMIT", 400 * MB, "This EPUB takes too much memory to convert."),
    ],
)
async def test_an_upload_past_its_limits_is_refused(client, as_test_user, monkeypatch, limit, value, detail):
    monkeypatch.setattr(epub, limit, value)
    content = packed(book("<p>x</p>", metadata="<a/>" * (3 * MB)))

    response = await client.post(
        "/v1/documents/prepare/upload", files={"file": ("book.epub", content, "application/epub+zip")}
    )

    assert (response.status_code, response.json()["detail"]) == (422, detail)


@needs_pandoc
async def test_a_book_whose_markdown_takes_too_long_to_structure_is_refused(client, as_test_user, monkeypatch):
    monkeypatch.setattr(epub, "STRUCTURE_SECONDS", 0.5)
    prepared = await upload(client, book("<p>" + "<sup>a</sup>" * 3000 + "</p>"), "book.epub", "application/epub+zip")

    assert await refusal(client, prepared) == "This EPUB takes too long to convert."
