"""Website content extraction via the defuddle service.

The defuddle service extracts markdown from URLs using a cascade:
static fetch + linkedom → bot UA retry → Playwright browser fallback.
The gateway calls it over HTTP — the cascade is handled internally.
It also answers the gateway's robots.txt checks.
A page it will not fetch comes back as a 422 whose message is for the reader.
"""

import re

import httpx
from fastapi import HTTPException, status
from loguru import logger
from markdown_it.tree import SyntaxTreeNode

from yapit.gateway.markdown import parse_markdown

_client: httpx.AsyncClient | None = None


def init_defuddle_client(base_url: str) -> None:
    global _client
    _client = httpx.AsyncClient(base_url=base_url)


async def close_defuddle_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def assert_robots_allow(url: str) -> None:
    """Raise a 422 naming robots.txt where the site's robots.txt keeps yapit from fetching url."""
    assert _client is not None, "Call init_defuddle_client() during app startup"
    resp = await _client.post("/robots", json={"url": url}, timeout=15)
    _raise_refusal(resp)
    resp.raise_for_status()


def _raise_refusal(resp: httpx.Response) -> None:
    if resp.status_code == 422:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=resp.json()["error"])


async def extract_website(
    url: str | None = None, *, html: str | None = None, timeout_ms: int = 30_000
) -> tuple[str, str | None, str]:
    """Extract markdown via the defuddle service.

    Pass url for a live fetch (cascade: static → bot → playwright),
    or html for pre-fetched/uploaded content (parsed directly, no fetch).

    Third return value is the extraction method.
    """
    assert _client is not None, "Call init_defuddle_client() during app startup"
    assert url or html, "Either url or html is required"

    label = url or "(uploaded HTML)"
    body: dict = {"timeout_ms": timeout_ms}
    if html:
        body["html"] = html
        if url:
            body["url"] = url
    else:
        body["url"] = url

    try:
        resp = await _client.post("/extract", json=body, timeout=timeout_ms / 1000 + 5)
    except Exception:
        logger.exception(f"Defuddle service unreachable for {label}")
        raise

    _raise_refusal(resp)
    if resp.status_code == 503:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Content extraction service is busy — please try again in a moment",
        )
    if not resp.is_success:
        logger.error(f"Defuddle service returned {resp.status_code} for {label}")
        resp.raise_for_status()

    data = resp.json()
    markdown = drop_alt_text_repeats(data.get("markdown", ""))
    title = data.get("title")
    method = data.get("extraction_method", "unknown")

    logger.info(f"Extracted {label} via {method} ({len(markdown)} chars)")
    return markdown, title, method


def drop_alt_text_repeats(markdown: str) -> str:
    """The markdown without each paragraph that repeats, word for word, the alt text of the image just before it.

    Since defuddle 0.19.13 a figure without a caption gets its alt text written as one
    (https://github.com/kepano/defuddle/issues/524).
    """
    blocks = parse_markdown(markdown).children
    lines = re.sub(r"\r\n?", "\n", markdown).split("\n")
    dropped: set[int] = set()
    for image_block, block in zip(blocks, blocks[1:]):
        alt = _standalone_image_alt(image_block)
        if alt and block.type == "paragraph" and _words(block) == alt and _standalone_image_alt(block) is None:
            start, end = block.map
            while end < len(lines) and not lines[end].strip():
                end += 1
            dropped.update(range(start, end))
    return "\n".join(line for i, line in enumerate(lines) if i not in dropped) if dropped else markdown


def _standalone_image_alt(block: SyntaxTreeNode) -> list[str] | None:
    if block.type != "paragraph":
        return None
    nodes = [n for n in block.children[0].children if n.type != "softbreak" and (n.type != "text" or n.content.strip())]
    if len(nodes) == 1 and nodes[0].type == "link" and len(nodes[0].children) == 1:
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
