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


@pytest.mark.parametrize(
    "tex",
    [
        "$f[x](y)$",
        "$J[k](T) + ![a](b)$",
        "$$\nf[x](y)\n$$",
        "$$\nJ[k](T)\n\n= g[x](y)\n$$",
        "$a\\$[x](y)$",
    ],
)
def test_tex_holding_link_syntax_comes_through_unchanged(tex):
    markdown = f"Before [a](/l) {tex} after ![i](i.png)"
    assert resolve_relative_urls(markdown, BASE) == (
        f"Before [a](https://x.com/l) {tex} after ![i](https://x.com/p/i.png)"
    )


def test_link_holding_tex_resolves():
    assert resolve_relative_urls("[$x$](/l)", BASE) == "[$x$](https://x.com/l)"


@pytest.mark.parametrize(
    "around",
    [
        r"\$5 {link} \$6",
        "costs $5\n\n{link}\n\nand $6",
        "Set `$HOME` per {link}, then `$PATH`.",
        "```\n$ cd a\n\n$ ls\n```\n{link} $x",
    ],
)
def test_dollar_outside_tex_opens_none(around):
    out = resolve_relative_urls(around.format(link="[a](/l)"), BASE)
    assert out == around.format(link="[a](https://x.com/l)")
