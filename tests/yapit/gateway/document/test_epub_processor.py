"""Tests for EPUB extraction processor."""

import asyncio
import base64
import io
import os
import threading
import tracemalloc
import zipfile
import zlib
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi import HTTPException

from yapit.gateway.api.v1.documents import _extract_document_info
from yapit.gateway.document.processors import epub
from yapit.gateway.document.processors.epub import (
    _clean_pandoc_output,
    extract,
    extract_document_info,
    extract_footnotes_from_zip,
    within_limits,
)
from yapit.gateway.exceptions import ValidationError
from yapit.gateway.storage import LocalImageStorage

FIXTURES_DIR = Path("tests/fixtures/documents")


class TestExtractDocumentInfo:
    def test_extracts_title_from_opf(self):
        content = (FIXTURES_DIR / "test.epub").read_bytes()
        pages, title = extract_document_info(content)
        assert title == "Test EPUB Document"
        assert pages == 1

    def test_invalid_epub_raises(self):
        with pytest.raises(zipfile.BadZipFile):
            extract_document_info(b"not an epub")

    def test_empty_zip_raises(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w"):
            pass
        with pytest.raises(KeyError):
            extract_document_info(buf.getvalue())

    def test_valid_epub_without_title(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "META-INF/container.xml",
                '<?xml version="1.0"?>'
                '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
                '<rootfiles><rootfile full-path="content.opf"/></rootfiles></container>',
            )
            zf.writestr(
                "content.opf",
                '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf"><metadata/></package>',
            )
        pages, title = extract_document_info(buf.getvalue())
        assert pages == 1
        assert title is None


class TestCleanPandocOutput:
    def test_strips_empty_anchor_spans(self):
        md = 'Hello\n\n<span id="ch01.xhtml"></span>\n\nWorld'
        assert "<span" not in _clean_pandoc_output(md)
        assert "Hello" in _clean_pandoc_output(md)
        assert "World" in _clean_pandoc_output(md)

    def test_strips_pagebreak_spans(self):
        md = '<span id="p1" class="pagebreak" title="1"></span>Text here'
        assert _clean_pandoc_output(md) == "Text here"

    def test_strips_pagebreak_spans_with_aria(self):
        md = '<span id="p1" class="pagebreak" aria-label=" Page 1. " role="doc-pagebreak"></span>Text'
        assert _clean_pandoc_output(md) == "Text"

    def test_converts_smallcaps_to_uppercase(self):
        md = 'at 5:45 <span class="smallcaps">a.m.</span>, January 17'
        assert _clean_pandoc_output(md) == "at 5:45 A.M., January 17"

    def test_strips_decorative_wrappers_keeps_content(self):
        md = '<span class="figure_dingbat">![dingbat](img.jpg)</span>'
        assert _clean_pandoc_output(md) == "![dingbat](img.jpg)"

    def test_strips_aria_hidden_with_content(self):
        md = 'before<span aria-hidden="true">hidden</span>after'
        assert _clean_pandoc_output(md) == "beforeafter"

    def test_unwraps_remaining_spans(self):
        md = '<span class="sup">3</span> and <span class="abbr" title="AI">AI</span>'
        assert _clean_pandoc_output(md) == "3 and AI"

    def test_strips_svg_blocks(self):
        md = '![](cover.jpg)\n\n<svg xmlns="http://www.w3.org/2000/svg" viewbox="0 0 100 100"><image href="cover.jpg"></image></svg>\n\nText'
        result = _clean_pandoc_output(md)
        assert "<svg" not in result
        assert "![](cover.jpg)" in result
        assert "Text" in result

    def test_drops_text_sized_images_with_placeholder_alt(self):
        """tex4ht's YouTube link badge: both icons go, the link text stays."""
        md = (
            '[<img src="images/youtube-logo.png" width="15" height="10" alt="PIC" /> Deep Learning has '
            '“fractured" representations <img src="images/lettermark_yellow.png" width="13" height="8" alt="PIC" />]'
            "(https://www.youtube.com/watch?v=o1q6Hhz0MAg)"
        )
        assert _clean_pandoc_output(md) == (
            '[ Deep Learning has “fractured" representations ](https://www.youtube.com/watch?v=o1q6Hhz0MAg)'
        )

    @pytest.mark.parametrize("size", ['width="12" height="12"', 'width="32" height="32"', 'width="12px" height="9px"'])
    def test_text_sized_image_becomes_its_alt_text(self, size):
        assert _clean_pandoc_output(f'Supported: <img src="check.png" {size} alt="✓" />') == "Supported: ✓"

    def test_text_sized_image_alt_is_escaped_for_markdown(self):
        md = '<img src="op.png" width="20" height="14" alt="a*b &amp; [c]" />'
        assert _clean_pandoc_output(md) == r"a\*b \& \[c\]"

    @pytest.mark.parametrize(
        "size", ['width="33" height="10"', 'width="318" height="75"', 'width="15"', 'width="1em" height="1em"', ""]
    )
    def test_keeps_images_not_declared_text_sized(self, size):
        tag = f'<img src="fig.png" {size} alt="PIC" />'
        assert _clean_pandoc_output(f"Text {tag}") == f"Text {tag}"

    def test_collapses_blank_lines(self):
        md = "Para one\n\n\n\n\nPara two"
        assert _clean_pandoc_output(md) == "Para one\n\nPara two"

    def test_combined_cleanup(self):
        md = (
            '<span id="ch01.xhtml"></span>\n\n'
            '<span class="pagebreak" title="1"></span>'
            "# Chapter One\n\n"
            'Text with <span class="smallcaps">a.m.</span> time.\n\n'
            '<span class="figure_dingbat"><img src="dingbat.jpg" role="presentation" /></span>'
        )
        result = _clean_pandoc_output(md)
        assert "<span" not in result
        assert "# Chapter One" in result
        assert "A.M." in result


def make_epub(
    body: str = "",
    files: dict[str, bytes] | None = None,
    links: dict[str, str] | None = None,
    head: str = "",
    metadata: str = "",
    manifest: str = "",
    spine: str = "",
    chapter: str = "ch.xhtml",
) -> bytes:
    """An EPUB of one chapter, at OEBPS/`chapter`, with `files` and symbolic `links` in the ZIP."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>',
        )
        zf.writestr(
            "OEBPS/content.opf",
            f'<package xmlns="http://www.idpf.org/2007/opf"><metadata>{metadata}</metadata>'
            f'<manifest><item id="ch" href="{chapter}" media-type="application/xhtml+xml"/>{manifest}</manifest>'
            f'<spine>{spine}<itemref idref="ch"/></spine></package>',
        )
        zf.writestr(
            f"OEBPS/{chapter}",
            f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:xlink="http://www.w3.org/1999/xlink">'
            f"<head>{head}</head><body><h1>Chapter</h1>{body}</body></html>",
        )
        for name, data in (files or {}).items():
            zf.writestr(name, data)
        for name, target in (links or {}).items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o120777 << 16
            zf.writestr(info, target)
    return buf.getvalue()


async def convert(content: bytes, tmp_path: Path) -> tuple[str, dict[str, bytes]]:
    """The document's markdown, and the stored images by URL."""
    [result] = [r async for r in extract(content, None, LocalImageStorage(tmp_path / "stored"), "book")]
    assert result.page is not None
    images = {url: (tmp_path / "stored" / url.removeprefix("/images/")).read_bytes() for url in result.page.images}
    return result.page.markdown, images


OUTSIDE = b"outside the book"


@pytest.fixture
def server():
    """A web server on this machine that records what it is asked for."""
    requests: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            self.wfile.write(OUTSIDE)

        def log_message(self, format, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        yield f"http://127.0.0.1:{httpd.server_port}", requests
        httpd.shutdown()
        thread.join()


UP = "../" * 20

# {png} and {txt} are files on this machine outside the book, {url} a server on it.
OUTSIDE_REFERENCES = {
    "absolute path": {"body": '<p><img src="{png}" alt="Alt"/></p>'},
    "absolute path, percent-encoded": {"body": '<p><img src="{png_encoded}" alt="Alt"/></p>'},
    "file that is no image": {"body": '<p><img src="{txt}" alt="Alt"/></p>'},
    "file URL": {"body": '<p><img src="file://{png}" alt="Alt"/></p>'},
    "parent directories": {"body": '<p><img src="{up}{png}" alt="Alt"/></p>'},
    "image in a table": {"body": '<table><tr><td><img src="{png}" alt="Alt"/><p>b</p></td></tr></table>'},
    "image in a picture": {"body": '<picture><source srcset="{png}"/><img src="{png}" alt="Alt"/></picture>'},
    "cover in the manifest": {
        "manifest": '<item id="cv" href="{png}" media-type="image/png" properties="cover-image"/>'
    },
    "cover in the metadata": {"metadata": '<meta name="cover" content="{png}"/>'},
    "cover at an address": {
        "manifest": '<item id="cv" href="{url}/i.png" media-type="image/png" properties="cover-image"/>'
    },
    "image in the spine": {
        "manifest": '<item id="im" href="{png}" media-type="image/png"/>',
        "spine": '<itemref idref="im"/>',
    },
    "address": {"body": '<p><img src="{url}/i.png" alt="Alt"/></p>'},
    "stylesheets": {
        "head": '<link rel="stylesheet" href="{txt}"/><link rel="stylesheet" href="{url}/s.css"/>'
        '<style>@import url("{url}/i.css"); p {{ background: url("{png}") }}</style>',
        "body": '<p style="background: url({png})">Text</p>',
    },
    "SVG in the text": {
        "body": '<svg xmlns="http://www.w3.org/2000/svg"><image xlink:href="{png}"/><image href="{url}/i.png"/></svg>'
    },
    "embedded documents": {
        "body": '<iframe src="{txt}"></iframe><iframe src="{url}/f"></iframe><object data="{png}"></object>'
    },
}


class TestBookIsReadAlone:
    @pytest.mark.parametrize("reference", OUTSIDE_REFERENCES)
    @pytest.mark.asyncio
    async def test_reference_out_of_the_book_reaches_nothing(self, reference, tmp_path, server):
        url, requests = server
        png, txt = tmp_path / "outside.png", tmp_path / "outside.txt"
        png.write_bytes(OUTSIDE)
        txt.write_bytes(OUTSIDE)
        places = {"png": png, "png_encoded": str(png).replace("/", "%2F"), "txt": txt, "up": UP, "url": url}
        book = {part: xml.format(**places) for part, xml in OUTSIDE_REFERENCES[reference].items()}

        markdown, images = await convert(make_epub(**book), tmp_path)

        assert markdown.startswith("# Chapter")
        assert "![" not in markdown
        assert "<img" not in markdown
        assert OUTSIDE.decode() not in markdown
        assert images == {}
        assert requests == []

    @pytest.mark.asyncio
    async def test_link_inside_the_zip_is_not_followed(self, tmp_path):
        outside = tmp_path / "outside.png"
        outside.write_bytes(OUTSIDE)
        content = make_epub('<p><img src="link.png" alt="Alt"/></p>', links={"OEBPS/link.png": str(outside)})
        _markdown, images = await convert(content, tmp_path)
        assert list(images.values()) == [str(outside).encode()]

    @pytest.mark.parametrize("src", ["missing.png", "notes.txt", "damaged.png", "data:image/png;base64,A"])
    @pytest.mark.asyncio
    async def test_image_the_book_cannot_show_becomes_its_alt_text(self, src, tmp_path):
        content = make_epub(
            f'<p>See <img src="{src}" alt="a *chart*"/>.</p>',
            files={"OEBPS/notes.txt": b"notes", "OEBPS/damaged.png": b"DAMAGED"},
        ).replace(b"DAMAGED", b"damaged")
        assert await convert(content, tmp_path) == ("# Chapter\n\nSee a \\*chart\\*.", {})


class TestImages:
    @pytest.mark.parametrize(
        "src, name",
        [
            ("images/a.png", "OEBPS/images/a.png"),
            ("../images/a.png", "images/a.png"),
            ("a%20b.png", "OEBPS/a b.png"),
            ("fig(1).png", "OEBPS/fig(1).png"),
            ("drawing.svg", "OEBPS/drawing.svg"),
        ],
    )
    @pytest.mark.asyncio
    async def test_image_in_the_zip_shows(self, src, name, tmp_path):
        content = make_epub(f'<p><img src="{src}" alt="Alt"/></p>', files={name: b"the image"})
        url = f"/images/book/0{Path(name).suffix}"
        assert await convert(content, tmp_path) == (f"# Chapter\n\n![Alt]({url})", {url: b"the image"})

    @pytest.mark.parametrize(
        "attributes, alt",
        [
            ('alt="see [1]"', r"see \[1\]"),
            ('alt="Alt" title="a &quot;title&quot;"', "Alt"),
            ('alt="Alt" width="300"', "Alt"),
        ],
    )
    @pytest.mark.asyncio
    async def test_image_shows_whatever_its_attributes(self, attributes, alt, tmp_path):
        content = make_epub(f'<p><img src="a.png" {attributes}/></p>', files={"OEBPS/a.png": b"the image"})
        markdown, _images = await convert(content, tmp_path)
        assert markdown == f"# Chapter\n\n![{alt}](/images/book/0.png)"

    @pytest.mark.asyncio
    async def test_image_path_starts_from_its_chapter(self, tmp_path):
        content = make_epub(
            '<p><img src="../images/a.png" alt="Alt"/></p>',
            files={"OEBPS/images/a.png": b"the image"},
            chapter="text/ch.xhtml",
        )
        assert await convert(content, tmp_path) == (
            "# Chapter\n\n![Alt](/images/book/0.png)",
            {"/images/book/0.png": b"the image"},
        )

    @pytest.mark.asyncio
    async def test_cover_in_the_zip_shows(self, tmp_path):
        content = make_epub(
            manifest='<item id="cv" href="cover.png" media-type="image/png" properties="cover-image"/>',
            files={"OEBPS/cover.png": b"the cover"},
        )
        assert await convert(content, tmp_path) == (
            "![](/images/book/0.png)\n\n# Chapter",
            {"/images/book/0.png": b"the cover"},
        )

    @pytest.mark.asyncio
    async def test_image_written_into_the_text_shows(self, tmp_path):
        src = f"data:image/png;base64,{base64.b64encode(b'the image').decode()}"
        markdown, images = await convert(make_epub(f'<p><img src="{src}" alt="Alt"/></p>'), tmp_path)
        assert (markdown, images) == ("# Chapter\n\n![Alt](/images/book/0.png)", {"/images/book/0.png": b"the image"})

    @pytest.mark.asyncio
    async def test_drawing_written_into_the_text_unencoded_shows(self, tmp_path):
        content = make_epub('<p><img src="data:image/svg+xml,%3Csvg/%3E" alt="Alt"/></p>')
        assert await convert(content, tmp_path) == (
            "# Chapter\n\n![Alt](/images/book/0.svg)",
            {"/images/book/0.svg": b"<svg/>"},
        )

    @pytest.mark.asyncio
    async def test_data_that_is_no_image_leaves_its_alt_text(self, tmp_path):
        content = make_epub('<p><img src="data:text/html,secret" alt="Alt"/></p>')
        assert await convert(content, tmp_path) == ("# Chapter\n\nAlt", {})

    @pytest.mark.asyncio
    async def test_images_are_numbered_by_path_in_the_book(self, tmp_path):
        """Documents already made from the same book point at these numbers."""
        content = make_epub(
            '<p><img src="b.png" alt="B"/> <img src="a.png" alt="A"/> <img src="b.png" alt="B again"/></p>',
            files={"OEBPS/a.png": b"image a", "OEBPS/b.png": b"image b"},
        )
        markdown, images = await convert(content, tmp_path)
        assert images == {"/images/book/0.png": b"image a", "/images/book/1.png": b"image b"}
        assert markdown.endswith("![B](/images/book/1.png) ![A](/images/book/0.png) ![B again](/images/book/1.png)")

    @pytest.mark.asyncio
    async def test_markdown_shown_as_code_stays(self, tmp_path):
        content = make_epub("<p>Write <code>![Alt](/path/to/a.png)</code>.</p>")
        assert await convert(content, tmp_path) == ("# Chapter\n\nWrite `![Alt](/path/to/a.png)`.", {})

    @pytest.mark.asyncio
    async def test_html_shown_as_code_stays_beside_an_image(self, tmp_path):
        content = make_epub(
            '<p>Write <code>&lt;img src="b.png"&gt;</code>.</p><p><img src="a.png" alt="Alt"/></p>',
            files={"OEBPS/a.png": b"the image"},
        )
        markdown, _images = await convert(content, tmp_path)
        assert markdown == '# Chapter\n\nWrite `<img src="b.png">`.\n\n![Alt](/images/book/0.png)'


class TestExtract:
    @pytest.mark.asyncio
    async def test_pandoc_on_path_is_not_used(self, tmp_path, monkeypatch):
        other = tmp_path / "pandoc"
        other.write_text("#!/bin/sh\necho 'pandoc 99.0'\n")
        other.chmod(0o755)
        monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
        assert await convert(make_epub("<p>Text</p>"), tmp_path) == ("# Chapter\n\nText", {})

    @pytest.mark.asyncio
    async def test_yields_single_page_result(self):
        content = (FIXTURES_DIR / "test.epub").read_bytes()
        results = [r async for r in extract(content)]
        assert len(results) == 1
        assert results[0].page_idx == 0
        assert results[0].page is not None
        assert len(results[0].page.markdown) > 0
        assert "<span" not in results[0].page.markdown

    @pytest.mark.asyncio
    async def test_zip_that_is_no_epub_raises(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("a.txt", "text")
        with pytest.raises(RuntimeError, match="EPUB extraction failed"):
            _ = [r async for r in extract(buf.getvalue())]


def lying_epub(liar: str) -> bytes:
    """A readable book, but 64 MB more is packed into the entry `liar` than its size and checksum declare."""
    book = make_epub('<p><img src="a.png" alt="Alt"/></p>', files={"OEBPS/a.png": b"the image"})
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(book)) as honest, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in honest.namelist():
            data = honest.read(name)
            zf.writestr(name, data + b" " * (64 * 2**20 if name == liar else 0))
            zf.getinfo(name).file_size, zf.getinfo(name).CRC = len(data), zlib.crc32(data)
    return buf.getvalue()


@contextmanager
def little_memory():
    """Fails when Python takes 8 MB or more inside it."""
    tracemalloc.start()
    try:
        yield
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 8 * 2**20


class TestSizeLimits:
    @pytest.mark.parametrize("liar", ["META-INF/container.xml", "OEBPS/content.opf", "OEBPS/ch.xhtml", "OEBPS/a.png"])
    def test_entry_holding_more_than_it_declares_is_refused_unread(self, liar):
        content = lying_epub(liar)
        with little_memory(), pytest.raises(ValueError, match=f"{liar}.*holds more data than it declares"):
            extract_document_info(content)

    @pytest.mark.asyncio
    async def test_entry_holding_more_than_it_declares_is_not_converted(self):
        with pytest.raises(ValueError, match="holds more data than it declares"):
            _ = [r async for r in extract(lying_epub("OEBPS/ch.xhtml"))]

    def test_upload_refuses_an_entry_holding_more_than_it_declares(self):
        content = lying_epub("OEBPS/content.opf")
        with pytest.raises(HTTPException, match="holds more data than it declares") as refusal:
            _extract_document_info(content, "application/epub+zip")
        assert refusal.value.status_code == 422

    def test_compression_epub_does_not_allow_is_refused_unread(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_BZIP2) as zf:
            zf.writestr("OEBPS/ch.xhtml", b"a" * (64 * 2**20))
        with little_memory(), pytest.raises(ValueError, match="compressed in a way EPUB does not allow"):
            extract_document_info(buf.getvalue())

    @pytest.mark.asyncio
    async def test_book_declaring_too_much_is_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("OEBPS/ch.xhtml", b"text")
            zf.getinfo("OEBPS/ch.xhtml").file_size = 201 * 2**20
        with pytest.raises(ValueError, match="too large when uncompressed"):
            _ = [r async for r in extract(buf.getvalue())]

    @pytest.mark.asyncio
    async def test_book_whose_notes_cannot_be_read_within_its_memory_is_refused(self, monkeypatch):
        monkeypatch.setattr(epub, "MEMORY_LIMIT", 400 * 2**20)
        with pytest.raises(ValidationError, match="too much memory"):
            _ = [r async for r in extract(make_epub("<p/>" * (4 * 2**20)))]

    @pytest.mark.asyncio
    async def test_book_whose_one_attribute_outgrows_the_xml_parser_is_refused(self, monkeypatch):
        monkeypatch.setattr(epub, "MEMORY_LIMIT", 600 * 2**20)
        content = make_epub(files={"OEBPS/notes.xhtml": b'<a b="' + b"a" * (90 * 2**20) + b'"/>'})
        with pytest.raises(ValidationError, match="too much memory"):
            _ = [r async for r in extract(content)]

    @pytest.mark.asyncio
    async def test_book_pandoc_cannot_convert_within_its_memory_is_refused(self, monkeypatch, tmp_path):
        monkeypatch.setattr(epub, "MEMORY_LIMIT", 500 * 2**20)
        content = make_epub("<p>word</p>" * 300_000)
        assert within_limits(60, extract_footnotes_from_zip, content) == {}  # all that comes before pandoc
        with pytest.raises(ValidationError, match="too much memory"):
            _ = [r async for r in extract(content)]
        assert await convert(make_epub("<p>word</p>"), tmp_path) == ("# Chapter\n\nword", {})

    @pytest.mark.asyncio
    async def test_images_that_take_too_long_to_store_refuse_their_book(self, monkeypatch, tmp_path):
        class StuckStorage(LocalImageStorage):
            async def store(self, content_hash, filename, data, content_type="image/png"):
                return await asyncio.Future()

        monkeypatch.setattr(epub, "IMAGE_STORE_SECONDS", 0.01)
        content = make_epub('<p><img src="a.png"/></p>', files={"OEBPS/a.png": b"the image"})
        with pytest.raises(ValidationError, match="too many images"):
            _ = [r async for r in extract(content, None, StuckStorage(tmp_path), "book")]
