import pytest
from markdown_it import MarkdownIt

from yapit.gateway.document.http import resolve_relative_urls

BASE = "https://x.com/p/"


def _parsed(markdown: str) -> dict:
    inline = MarkdownIt().parse(markdown)[1]
    node = next(t for t in inline.children if t.type in ("image", "link_open"))
    return {
        "url": node.attrGet("src" if node.type == "image" else "href"),
        "title": node.attrGet("title"),
    }


@pytest.mark.parametrize("bang", ["!", ""])
@pytest.mark.parametrize(
    ("url", "resolved"),
    [
        ("https://y.com/i.png", "https://y.com/i.png"),
        ("/rel/i.png", "https://x.com/rel/i.png"),
        ("i.png", "https://x.com/p/i.png"),
        ("/my file.png", "https://x.com/my%20file.png"),
        ("/wiki/Mercury_(planet)", "https://x.com/wiki/Mercury_(planet)"),
        ("/wiki/Mantle_\\(geology\\)", "https://x.com/wiki/Mantle_(geology)"),
    ],
)
@pytest.mark.parametrize(
    ("title_markdown", "title"),
    [
        ("", None),
        (' "T t"', "T t"),
        (" 'T t'", "T t"),
        (" (T t)", "T t"),
        (' "&quot;Endless Forms&quot; by X"', '"Endless Forms" by X'),
    ],
)
def test_destination_resolved_apart_from_title(bang, url, resolved, title_markdown, title):
    out = resolve_relative_urls(f"{bang}[a]({url}{title_markdown})", BASE)
    assert _parsed(out) == {"url": resolved, "title": title}


def test_same_page_anchor_keeps_title():
    out = resolve_relative_urls('[l](https://x.com/p/#s "T")', BASE)
    assert _parsed(out) == {"url": "#s", "title": "T"}
