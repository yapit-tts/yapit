"""What the frontend image answers to each kind of reader, asked over HTTP. `make test-serving` builds and names the images."""

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from html import unescape
from pathlib import Path

import httpx
import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network
from testcontainers.core.waiting_utils import wait_for_logs

REPO = Path(__file__).resolve().parents[2]
NGINX_CONF = "/etc/nginx/conf.d/default.conf"

SHARED = "11111111-1111-4111-8111-111111111111"
UNSHARED = "22222222-2222-4222-8222-222222222222"

BROWSER = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
MARKDOWN_AGENT = {"User-Agent": "axios/1.8.4", "Accept": "text/markdown, text/html, */*"}
CHATGPT_USER = {
    "User-Agent": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; ChatGPT-User/1.0; +https://openai.com/bot"
}
CLAUDE_USER = {"User-Agent": "Mozilla/5.0 (compatible; Claude-User/1.0; +Claude-User@anthropic.com)"}
PERPLEXITY_USER = {
    "User-Agent": "Mozilla/5.0 (compatible; Perplexity-User/1.0; +https://perplexity.ai/perplexity-user)"
}
LINK_PREVIEW = {"User-Agent": "Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)"}
SEARCH_CRAWLER = {"User-Agent": "Mozilla/5.0 (compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)"}
TRAINING_CRAWLER = {"User-Agent": "Mozilla/5.0 (compatible; ClaudeBot/1.0; +claudebot@anthropic.com)"}

# A sentence a reader of each page sees there
PUBLIC_PAGES = {
    "/": "Transform text, websites, and documents into natural-sounding speech",
    "/tips": "Paste a URL, upload a PDF, or type text directly.",
    "/about": "I spend a lot of time staring at my computer screen",
    "/whats-new": "Yapit takes on those colours, and they follow your account to every device.",
    "/subscription": "Unlimited Kokoro TTS (server)",
    "/terms": "By using Yapit (yapit.md), you agree to these terms.",
    "/privacy": "Original files are NOT stored",
    "/bot": "It follows no links and crawls nothing on its own.",
}


@contextmanager
def _serve(image: str, conf: Path | None = None) -> Iterator[httpx.Client]:
    """The image behind its own port, with the stand-in gateway beside it."""
    with Network() as network:
        gateway = (
            DockerContainer(image)
            .with_network(network)
            .with_network_aliases("gateway")
            .with_volume_mapping(str(Path(__file__).parent / "gateway.conf"), NGINX_CONF, "ro")
        )
        frontend = DockerContainer(image).with_network(network).with_exposed_ports(8080)
        if conf:
            frontend.with_volume_mapping(str(conf), NGINX_CONF, "ro")
        with gateway:
            wait_for_logs(gateway, "start worker process", timeout=30)
            with frontend:
                wait_for_logs(frontend, "start worker process", timeout=30)
                base = f"http://{frontend.get_container_host_ip()}:{frontend.get_exposed_port(8080)}"
                with httpx.Client(base_url=base) as client:
                    yield client


@pytest.fixture(scope="module")
def hosted() -> Iterator[httpx.Client]:
    with _serve(os.environ["FRONTEND_IMAGE"]) as client:
        yield client


@pytest.fixture(scope="module")
def selfhost() -> Iterator[httpx.Client]:
    with _serve(os.environ["SELFHOST_FRONTEND_IMAGE"], REPO / "frontend/nginx.selfhost.conf") as client:
        yield client


def _canonicals(html: str) -> list[str]:
    return re.findall(r'<link rel="canonical" href="([^"]+)"', html)


def _title(html: str) -> str:
    titles = re.findall(r"<title>([^<]+)</title>", html)
    assert len(titles) == 1
    return titles[0]


def _description(html: str) -> str:
    descriptions = re.findall(r'<meta name="description" content="([^"]+)"', html)
    assert len(descriptions) == 1
    return descriptions[0]


def _text(html: str) -> str:
    body = re.sub(r"<script.*?</script>", "", html[html.index("<body>") :], flags=re.DOTALL)
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", "", body)))


@pytest.mark.parametrize(("path", "sentence"), PUBLIC_PAGES.items())
def test_public_page_is_readable_without_javascript(hosted, path, sentence):
    page = hosted.get(path, headers=TRAINING_CRAWLER)
    assert page.status_code == 200
    assert sentence in _text(page.text)
    assert _canonicals(page.text) == [f"https://yapit.md{path}"]
    assert '</llms.txt>; rel="describedby"' in page.headers["Link"]
    assert "X-Robots-Tag" not in page.headers


def test_public_pages_have_titles_and_descriptions_of_their_own(hosted):
    pages = [hosted.get(path).text for path in PUBLIC_PAGES]
    assert len({_title(p) for p in pages}) == len(pages)
    assert len({_description(p) for p in pages}) == len(pages)


def test_the_readers_scheme_is_on_before_the_stylesheet_lets_the_page_paint(hosted):
    for path in ("/", "/tips", f"/listen/{SHARED}"):
        page = hosted.get(path, headers=BROWSER).text
        assert page.index("yapit-settings") < page.index('rel="stylesheet"')


def test_folded_faq_answers_are_in_the_html(hosted):
    assert "The free local voices are desktop-only since they need WebGPU." in _text(hosted.get("/tips").text)


def test_about_links_to_whats_new_which_keeps_older_entries(hosted):
    assert 'href="/whats-new"' in hosted.get("/about").text
    assert "Save a document, or only some of its sections, as one audio file" in _text(hosted.get("/whats-new").text)


def test_plans_are_named_without_a_price(hosted):
    text = _text(hosted.get("/subscription").text)
    assert all(name in text for name in ("Free", "Voice", "Basic"))
    assert "€" not in text


def test_plans_page_and_llms_txt_say_where_the_prices_are(hosted):
    prices = "https://yapit.md/api/v1/billing/plans"
    assert f"The current prices are at {prices}, as JSON, in euro cents." in _text(hosted.get("/pricing").text)
    assert f"]({prices}): " in hosted.get("/llms.txt").text


def test_pricing_is_the_subscription_page(hosted):
    assert hosted.get("/pricing").text == hosted.get("/subscription").text


def test_sitemap_lists_the_public_pages(hosted):
    locs = re.findall(r"<loc>([^<]+)</loc>", hosted.get("/sitemap.xml").text)
    assert sorted(locs) == sorted(f"https://yapit.md{path}" for path in PUBLIC_PAGES)
    assert "Sitemap: https://yapit.md/sitemap.xml" in hosted.get("/robots.txt").text


@pytest.mark.parametrize(
    ("reader", "endpoint"),
    [
        (MARKDOWN_AGENT, "md"),
        (CHATGPT_USER, "md"),
        (CLAUDE_USER, "md"),
        (PERPLEXITY_USER, "md"),
        (LINK_PREVIEW, "og-preview"),
        (LINK_PREVIEW | {"Accept": "text/markdown"}, "md"),
    ],
)
def test_reader_gets_a_shared_document_from_the_gateway(hosted, reader, endpoint):
    answer = hosted.get(f"/listen/{SHARED}", headers=reader)
    assert answer.text == f"/v1/documents/{SHARED}/{endpoint}"
    assert answer.headers["X-Robots-Tag"] == "noindex"
    assert hosted.get(f"/listen/{UNSHARED}", headers=reader).status_code == 404


@pytest.mark.parametrize("reader", [BROWSER, SEARCH_CRAWLER, TRAINING_CRAWLER])
def test_document_page_is_the_app_and_says_where_the_text_is(hosted, reader):
    page = hosted.get(f"/listen/{SHARED}", headers=reader)
    assert page.status_code == 200
    assert "needs JavaScript" in _text(page.text)
    assert "/listen/{id}/md" in _text(page.text)
    assert _canonicals(page.text) == []
    assert page.headers["X-Robots-Tag"] == "noindex"
    assert page.headers["Link"] == f'</listen/{SHARED}/md>; rel="alternate"; type="text/markdown"'
    assert page.text == hosted.get(f"/listen/{UNSHARED}", headers=reader).text


@pytest.mark.parametrize("export", ["md", "md-annotated"])
def test_markdown_exports_stay_out_of_search(hosted, export):
    markdown = hosted.get(f"/listen/{SHARED}/{export}")
    assert markdown.text == f"/v1/documents/{SHARED}/{export}"
    assert markdown.headers["X-Robots-Tag"] == "noindex"


@pytest.mark.parametrize("path", ["/account", "/example.com/article"])
def test_other_addresses_are_the_app_without_a_canonical(hosted, path):
    page = hosted.get(path)
    assert page.status_code == 200
    assert _canonicals(page.text) == []
    assert "Link" not in page.headers


def test_home_page_as_markdown_is_llms_txt(hosted):
    llms = hosted.get("/llms.txt").text
    for answer in (hosted.get("/", headers=MARKDOWN_AGENT), hosted.get("/index.md")):
        assert answer.text == llms
        assert answer.headers["Content-Type"] == "text/markdown; charset=utf-8"
    assert '</index.md>; rel="alternate"; type="text/markdown"' in hosted.get("/").headers.get_list("Link")


def test_llms_txt_follows_the_format(hosted):
    """https://llmstxt.org, v2.1: an H1, a blockquote, blocks without H1 or H2, then H2 sections that list links."""
    top, *sections = re.split(r"^## ", hosted.get("/llms.txt").text, flags=re.MULTILINE)
    assert re.match(r"# \S.*\n\n> \S.*\n", top)
    assert len(re.findall(r"^# ", top, flags=re.MULTILINE)) == 1
    assert sections
    for section in sections:
        items = re.findall(r"^- .*", section, flags=re.MULTILINE)
        assert items
        assert all(re.fullmatch(r"- \[[^\]]+\]\(https://[^)\s]+\)(: .+)?", item) for item in items)


@pytest.mark.parametrize("path", ["/", f"/listen/{SHARED}", "/index.md", "/favicon.svg"])
def test_every_answer_carries_the_security_headers(hosted, path):
    headers = hosted.get(path).headers
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains; preload"
    assert headers["Cross-Origin-Opener-Policy"] == "same-origin"


@pytest.mark.parametrize("path", [*PUBLIC_PAGES, "/account", f"/listen/{SHARED}"])
def test_selfhost_names_no_canonical(selfhost, path):
    page = selfhost.get(path)
    assert page.status_code == 200
    assert _canonicals(page.text) == []
    assert "https://yapit.md" not in page.text[: page.text.index("<body>")]


def test_selfhost_serves_its_pages_and_no_sitemap(selfhost):
    assert PUBLIC_PAGES["/tips"] in _text(selfhost.get("/tips").text)
    assert "Sitemap" not in selfhost.get("/robots.txt").text
    assert "<loc>" not in selfhost.get("/sitemap.xml").text


@pytest.mark.parametrize("path", ["/subscription", "/pricing", "/llms.txt"])
def test_selfhost_does_not_point_at_the_prices_of_yapit_md(selfhost, path):
    assert "billing/plans" not in selfhost.get(path).text
    assert "<!--" not in selfhost.get(path).text


@pytest.mark.parametrize("path", [f"/listen/{SHARED}", f"/listen/{SHARED}/md"])
def test_selfhost_documents_stay_out_of_search(selfhost, path):
    assert selfhost.get(path).headers["X-Robots-Tag"] == "noindex"
