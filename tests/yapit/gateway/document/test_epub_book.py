"""A whole EPUB through extraction: its text, its pictures in storage, its notes at the end."""

import io
import mimetypes
import zipfile
from pathlib import Path

import pytest

from yapit.gateway.document.processors import epub
from yapit.gateway.storage import LocalImageStorage

from .test_epub_processor import needs_pandoc

PICTURE = Path("tests/fixtures/documents/test.png").read_bytes()


def book(chapter: str, notes: str = "", metadata: str = "", files: dict[str, bytes] | None = None) -> bytes:
    """An EPUB of one chapter and one page of notes, `files` beside them under img/."""
    files = files or {}
    xmlns = 'xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"'
    items = {
        "chapter.xhtml": f"<html {xmlns}><head><title>c</title></head><body>{chapter}</body></html>",
        "notes.xhtml": f"<html {xmlns}><head><title>n</title></head><body>{notes}</body></html>",
    }
    manifest = "".join(f'<item id="i{i}" href="{n}" media-type="application/xhtml+xml"/>' for i, n in enumerate(items))
    manifest += "".join(f'<item id="{n}" href="img/{n}" media-type="{mimetypes.guess_type(n)[0]}"/>' for n in files)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles>'
            "</container>",
        )
        archive.writestr(
            "book.opf",
            f'<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata>{metadata}</metadata>'
            f'<manifest>{manifest}</manifest><spine><itemref idref="i0"/><itemref idref="i1"/></spine></package>',
        )
        for name, text in items.items():
            archive.writestr(name, text)
        for name, data in files.items():
            archive.writestr(f"img/{name}", data)
    return buffer.getvalue()


async def extract(content: bytes, storage: LocalImageStorage | None = None):
    [result] = [r async for r in epub.extract(content, image_storage=storage, content_hash="b00c")]
    assert result.page is not None
    return result.page


@needs_pandoc
async def test_a_books_pictures_are_stored_and_shown_from_storage(tmp_path):
    chapter = (
        '<h1>One</h1><p>Before</p><p><img src="img/cat.png" alt="A cat"/></p>'
        '<p><img src="img/dog.png" alt="A dog" width="200"/></p><p><img src="img/lost.png" alt="A lost cat"/></p><p><img src="img/purr.mp3"/></p>'
    )

    page = await extract(
        book(chapter, files={"cat.png": PICTURE, "dog.png": PICTURE, "purr.mp3": b"mp3"}), LocalImageStorage(tmp_path)
    )

    assert page.images == ["/images/b00c/0.png", "/images/b00c/1.png"]
    assert "![A cat](/images/b00c/0.png)" in page.markdown
    assert "![A dog](/images/b00c/1.png)" in page.markdown
    assert "\n\nA lost cat" in page.markdown
    assert [path.read_bytes() for path in sorted((tmp_path / "b00c").iterdir())] == [PICTURE, PICTURE]


@needs_pandoc
async def test_notes_kept_on_another_page_of_the_book_follow_its_text():
    chapter = (
        '<h1>One</h1><p>First<a epub:type="noteref" role="doc-noteref" href="notes.xhtml#n1">1</a>, again'
        '<a epub:type="noteref" role="doc-noteref" href="notes.xhtml#n1">1</a>, lost'
        '<a epub:type="noteref" role="doc-noteref" href="notes.xhtml#nowhere">9</a>.</p>'
    )
    notes = (
        '<section epub:type="endnotes"><ol><li id="n1"><p>1. The first note.</p></li><li id="empty"><p> </p></li>'
        "<li><p>No id.</p></li></ol></section>"
    )

    page = await extract(book(chapter, notes))

    assert "First[^1], again[^1], lost" in page.markdown
    assert page.markdown.endswith("\n\n[^1]: The first note.\n")


async def test_a_picture_storage_does_not_hold_keeps_its_path(tmp_path):
    markdown = '![A cat](x.svg) <img src="y.svg" width="90">'

    assert await epub._store_images_and_rewrite(markdown, [], LocalImageStorage(tmp_path), "b00c") == (markdown, [])


def test_notes_without_an_id_or_without_text_are_no_notes():
    notes = (
        '<div epub:type="footnote">No id</div><div epub:type="footnote" id="blank"> 3 </div>'
        '<div epub:type="footnote" id="kept">[3] Kept.</div>'
        '<div class="CitationContent">No id</div><div class="CitationContent" id="empty"> </div>'
        '<div class="CitationContent" id="CR1"> Smith,\n   <b>2020</b><br/>. <span class="Occurrences">MathSciNet</span>\n'
        " Berlin </div>"
        '<div class="CitationContent" id="CR2"><span class="Occurrences">CrossRef</span>Jones<span class="Occurrences">MathSciNet</span></div>'
    )

    found = epub.extract_footnotes_from_zip(book("<p>Text</p>", notes))

    assert found == {"kept": "Kept.", "CR1": "Smith, 2020. Berlin", "CR2": "Jones"}


def test_an_old_style_note_without_text_and_a_broken_page_are_skipped():
    old_style = '<p><a id="a">1.</a></p><p><a id="b">2.</a> Second.</p><p><a id="c">see</a> page 3</p>'

    assert epub.extract_footnotes_from_zip(book("<p>Unclosed", old_style)) == {"b": "Second."}


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        ("A<sup>[\\[7\\]](#n7)</sup> and <sup>[\\[7\\]](#n7)</sup>.", "A[^1] and [^1].\n\n[^1]: Seven.\n"),
        ("A<sup>[\\[8\\]](#n8)</sup>.", "A<sup>[\\[8\\]](#n8)</sup>."),
    ],
    ids=["referred to twice", "note missing"],
)
def test_linked_note_numbers(markdown, expected):
    assert epub.convert_footnotes(markdown, {"n7": "Seven."}) == expected


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        ('![](a.png)\n<img src="a.png">\n<img src="b.png">', '![](a.png)\n\n<img src="b.png">'),
        ("![cover](a.png)\n![](a.png)\n# One\n![](a.png)", "![cover](a.png)\n# One\n![](a.png)"),
    ],
    ids=["as a tag and as markdown", "twice before the first heading"],
)
def test_a_picture_pandoc_wrote_twice_is_shown_once(markdown, expected):
    assert epub._clean_pandoc_output(markdown) == expected


@pytest.mark.parametrize(
    ("metadata", "title"),
    [
        ('<t:title xmlns:t="http://purl.org/dc/elements/1.1/"> Walden </t:title>', "Walden"),
        ('<t:title xmlns:t="http://purl.org/dc/terms/">Walden</t:title>', "Walden"),
        ("", None),
    ],
)
def test_a_books_title(metadata, title):
    assert epub.extract_document_info(book("<p>x</p>", metadata=metadata)) == (1, title)


def test_a_book_whose_container_names_no_package_has_no_title():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("META-INF/container.xml", "<container/>")

    assert epub.extract_document_info(buffer.getvalue()) == (1, None)


def test_a_book_that_unpacks_into_too_much_is_refused(monkeypatch):
    content = book("<p>x</p>", files={"cat.png": b"0" * 3 * 1024 * 1024})

    monkeypatch.setattr(epub, "MAX_UNCOMPRESSED_SIZE", 2 * 1024 * 1024)
    with pytest.raises(ValueError, match=r"too large when uncompressed \(3MB\). Maximum is 2MB"):
        epub._validate_epub_zip(content)

    monkeypatch.setattr(epub, "MAX_ZIP_ENTRIES", 5)
    with pytest.raises(ValueError, match=r"too many files \(6\). Maximum is 5"):
        epub._validate_epub_zip(content)
