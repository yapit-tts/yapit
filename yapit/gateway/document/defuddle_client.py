"""The defuddle service: yapit's one fetcher of a reader's link, and its website extraction.

A link it fetches comes back as its bytes, with what the site answered; a web page among them goes back to it to be
extracted. A link it will not fetch, or a page it will not extract, comes back as a 413 or 422 whose message is
for the reader.
"""

import re
import time
from dataclasses import dataclass
from itertools import pairwise

import httpx
from fastapi import HTTPException, status
from loguru import logger
from markdown_it.tree import SyntaxTreeNode

from yapit.gateway.document.http import sniff_content_type
from yapit.gateway.document.types import SiteResponse
from yapit.gateway.markdown import parse_markdown
from yapit.gateway.metrics import log_event

# The service bounds each wait on a site and on Chromium; these bound a service that stops answering.
FETCH_TIMEOUT = httpx.Timeout(10, read=60)
EXTRACT_TIMEOUT = 30
EXTRACT_PAGE_TIMEOUT = 60
# The service words this itself (SITE_UNREACHABLE in docker/defuddle/fetcher.js); a stream it cuts short has no body.
UNREACHABLE = "Unable to reach URL - check it's correct and accessible"
BUSY = "Content extraction service is busy — please try again in a moment"


@dataclass(frozen=True)
class FetchedDocument:
    content: bytes
    content_type: str
    site: SiteResponse


_client: httpx.AsyncClient | None = None


def init_defuddle_client(base_url: str) -> None:
    global _client
    _client = httpx.AsyncClient(base_url=base_url)


async def close_defuddle_client() -> None:
    global _client
    assert _client is not None, "Call init_defuddle_client() during app startup"
    await _client.aclose()
    _client = None


async def fetch_link(url: str, max_size: int) -> FetchedDocument:
    """What is at url, fetched once by the service, its content type sniffed where the bytes say more.

    Raises HTTPException with the reader's message where the link cannot be fetched or is over max_size bytes.
    """
    assert _client is not None, "Call init_defuddle_client() during app startup"
    start = time.monotonic()

    async def log_fetch(**fields) -> None:
        await log_event("url_fetch", duration_ms=int((time.monotonic() - start) * 1000), **fields)

    async with _client.stream(
        "POST", "/fetch", json={"url": url, "max_bytes": max_size}, timeout=FETCH_TIMEOUT
    ) as resp:
        if resp.status_code in (status.HTTP_413_CONTENT_TOO_LARGE, status.HTTP_422_UNPROCESSABLE_CONTENT):
            await resp.aread()
            failure = resp.json()
            if "fetch_error" in failure:
                data = {"error": failure["fetch_error"], "detail": failure.get("detail")}
                await log_fetch(status_code=failure["status"], data={k: v for k, v in data.items() if v})
            raise HTTPException(status_code=resp.status_code, detail=failure["error"])
        resp.raise_for_status()
        content = bytearray()
        try:
            async for chunk in resp.aiter_bytes():
                content += chunk
                if len(content) > max_size:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"File too large: downloaded {len(content)} bytes exceeds maximum of {max_size} bytes",
                    )
        except httpx.RequestError as e:
            await log_fetch(status_code=0, data={"error": "request_error", "detail": str(e)})
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=UNREACHABLE)

    site = SiteResponse(
        url=resp.headers["yapit-url"],
        status=int(resp.headers["yapit-status"]),
        content_type=resp.headers.get("content-type"),
    )
    content_type = sniff_content_type(bytes(content)) or site.content_type or "application/octet-stream"
    await log_fetch(data={"content_type": content_type, "size_bytes": len(content)})
    return FetchedDocument(bytes(content), content_type, site)


async def extract_page(content: bytes, site: SiteResponse) -> tuple[str, str | None, str]:
    """Markdown, title and extraction method of a web page the service fetched, from its bytes.

    Raises HTTPException with the reader's message where the service will not extract it.
    """
    assert _client is not None, "Call init_defuddle_client() during app startup"
    headers = {"Yapit-Url": site.url, "Yapit-Status": str(site.status)}
    if site.content_type:
        headers["Content-Type"] = site.content_type
    resp = await _client.post("/extract-fetched", content=content, headers=headers, timeout=EXTRACT_PAGE_TIMEOUT)
    if resp.status_code in (status.HTTP_413_CONTENT_TOO_LARGE, status.HTTP_422_UNPROCESSABLE_CONTENT):
        raise HTTPException(status_code=resp.status_code, detail=resp.json()["error"])
    if resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=BUSY)
    resp.raise_for_status()
    data = resp.json()
    logger.info(f"Extracted {site.url} via {data['extraction_method']} ({len(data['markdown'])} chars)")
    return drop_alt_text_repeats(data["markdown"]), data["title"], data["extraction_method"]


async def extract_html(html: str, url: str | None) -> tuple[str, str | None, str]:
    """Markdown, title and extraction method of uploaded HTML; url, where given, is where it came from."""
    assert _client is not None, "Call init_defuddle_client() during app startup"
    resp = await _client.post("/extract", json={"html": html, "url": url}, timeout=EXTRACT_TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    return drop_alt_text_repeats(data["markdown"]), data["title"], data["extraction_method"]


def drop_alt_text_repeats(markdown: str) -> str:
    """The markdown without each paragraph that repeats, word for word, the alt text of the image just before it.

    defuddle writes the alt text of a figure without a caption as its caption
    (https://github.com/kepano/defuddle/issues/524).
    """
    blocks = parse_markdown(markdown).children
    lines = re.sub(r"\r\n?", "\n", markdown).split("\n")
    dropped: set[int] = set()
    for image_block, block in pairwise(blocks):
        alt = _standalone_image_alt(image_block)
        if alt and block.type == "paragraph" and _words(block) == alt and _standalone_image_alt(block) is None:
            assert block.map is not None
            start, end = block.map
            while end < len(lines) and not lines[end].strip():
                end += 1
            dropped.update(range(start, end))
    return "\n".join(line for i, line in enumerate(lines) if i not in dropped) if dropped else markdown


def _standalone_image_alt(block: SyntaxTreeNode) -> list[str] | None:
    if block.type != "paragraph":
        return None
    nodes = [n for n in block.children[0].children if n.type != "softbreak" and (n.type != "text" or n.content.strip())]
    if len(nodes) == 1 and nodes[0].type == "link":
        nodes = nodes[0].children
    return _words(nodes[0]) if len(nodes) == 1 and nodes[0].type == "image" else None


def _words(node: SyntaxTreeNode) -> list[str]:
    return _text(node).split()


def _text(node: SyntaxTreeNode) -> str:
    if node.type in ("text", "code_inline"):
        return node.content
    if node.type in ("softbreak", "hardbreak"):
        return " "
    return "".join(_text(child) for child in node.children)
