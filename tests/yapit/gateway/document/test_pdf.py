"""Tests for PDF page analysis and the free extraction path: scanned pages, paragraph breaks."""

import re

import pymupdf
import pytest

from yapit.gateway.document.orchestration import process_pages_to_document
from yapit.gateway.document.pdf import estimate_document_tokens, extract_single_page_pdf, is_scanned_page
from yapit.gateway.document.processors import free_pdf
from yapit.gateway.markdown import parse_markdown
from yapit.gateway.markdown.models import StructuredDocument
from yapit.gateway.markdown.transformer import DocumentTransformer

A4_PT = (595, 842)
LETTER_PT = (612, 792)
A4_300DPI = (2480, 3508)


def _blank_image(width: int, height: int) -> pymupdf.Pixmap:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height))
    pix.clear_with(255)
    return pix


def _scanned_book_page(page_pt: tuple[int, int] = A4_PT) -> pymupdf.Document:
    """A page the way archive.org builds them: a full-page image plus an invisible OCR text layer."""
    doc = pymupdf.open()
    page = doc.new_page(width=page_pt[0], height=page_pt[1])
    page.insert_image(page.rect, pixmap=_blank_image(*A4_300DPI))
    page.insert_text((72, 100), "Recognized text from the scan", render_mode=3)
    return doc


def _text_page_with_figure(figure_px: tuple[int, int]) -> pymupdf.Document:
    doc = pymupdf.open()
    page = doc.new_page(width=A4_PT[0], height=A4_PT[1])
    page.insert_text((72, 100), "Body text")
    page.insert_image(pymupdf.Rect(72, 150, 372, 450), pixmap=_blank_image(*figure_px))
    return doc


def test_scanned_page_is_detected_from_image_shape():
    assert is_scanned_page(_scanned_book_page(), 0) is True


def test_a4_scan_on_letter_page_is_still_a_scan():
    assert is_scanned_page(_scanned_book_page(LETTER_PT), 0) is True


def test_page_shaped_figure_below_scan_resolution_is_not_a_scan():
    # Same aspect ratio as the page, but 400 px wide is ~50 dpi on A4
    assert is_scanned_page(_text_page_with_figure((400, 566)), 0) is False


def test_scanned_page_estimates_as_raster_even_with_ocr_text():
    content = _scanned_book_page().tobytes()
    estimate = estimate_document_tokens(content, "application/pdf", 1)
    assert estimate.raster_pages == 1
    assert estimate.text_pages == 0


@pytest.mark.asyncio
async def test_free_extraction_keeps_the_ocr_text_of_a_scanned_page():
    content = _scanned_book_page().tobytes()
    pages = [result.page async for result in free_pdf.extract(content)]
    assert pages[0] is not None
    assert "Recognized text from the scan" in pages[0].markdown


def _page_of_lines(lines: list[tuple[float, str]]) -> bytes:
    """One text object, 10 pt type on 12 pt leading; each line is (x, text)."""
    doc = pymupdf.open()
    page = doc.new_page(width=A4_PT[0], height=A4_PT[1])
    writer = pymupdf.TextWriter(page.rect)
    for i, (x, text) in enumerate(lines):
        writer.append((x, 100 + 12 * i), text, fontsize=10)
    writer.write_text(page)
    return doc.tobytes()


async def _paragraphs(content: bytes) -> list[str]:
    pages = [result.page async for result in free_pdf.extract(content)]
    assert pages[0] is not None
    return pages[0].markdown.split("\n\n")


@pytest.mark.asyncio
async def test_hanging_indent_does_not_split_a_reference():
    content = _page_of_lines(
        [
            (72, "Liu, Z. Y., Lee, K.-Y., and Hsu,"),
            (82, "W. (2019b). Free-form video inpainting."),
            (72, "Morris, C., Ren, X., and Hamil-"),
            (82, "ton, W. (2018b). Weisfeiler and Leman."),
        ]
    )
    assert len(await _paragraphs(content)) == 1


@pytest.mark.asyncio
async def test_sentence_on_a_line_nudged_right_stays_one_paragraph():
    content = _page_of_lines(
        [
            (72, "and so you believe that there is a goblin"),
            (73, "in your closet that ties your shoes together."),
        ]
    )
    assert await _paragraphs(content) == [
        "and so you believe that there is a goblin\nin your closet that ties your shoes together."
    ]


@pytest.mark.asyncio
async def test_indented_first_line_after_a_full_stop_starts_a_paragraph():
    content = _page_of_lines(
        [
            (72, "This paragraph ends here."),
            (90, "Another paragraph starts with an indent"),
            (72, "and continues on the next line."),
        ]
    )
    assert await _paragraphs(content) == [
        "This paragraph ends here.",
        "Another paragraph starts with an indent\nand continues on the next line.",
    ]


async def _spoken(content: bytes) -> list[str]:
    markdown = "\n\n".join(await _paragraphs(content))
    return DocumentTransformer(max_block_chars=250).transform(parse_markdown(markdown)).get_audio_blocks()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "After one year, that $100 would grow to $101 in the bank.",
        "Compute 2 * 3 * 4 with `tick` marks and a \\* backslash.",
        "The _init_ hook and ~~two tildes~~ are plain text.",
        "Evaluate f[x](y) at every point.",
        "[12]: a reference, not a link definition.",
        "Tokens such as <EOS> and <pad> are read.",
        "# is the number sign",
        "The __init__ method runs first.",
        "1986. A year to remember in the annals.",
        "- 5 degrees was the reading",
        "The entity &amp; and &copy; are printed so.",
    ],
)
async def test_every_character_of_a_line_is_spoken(text: str):
    assert await _spoken(_page_of_lines([(72, text)])) == [text]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", ["=", "---"])
async def test_a_line_of_formula_debris_makes_no_heading(rule: str):
    markdown = "\n\n".join(await _paragraphs(_page_of_lines([(72, "Rate of change"), (72, rule), (72, "of x")])))
    blocks = DocumentTransformer(max_block_chars=250).transform(parse_markdown(markdown)).blocks
    assert [block.type for block in blocks] == ["paragraph"]


@pytest.mark.asyncio
async def test_an_indented_listing_stays_code_as_printed():
    markdown = "\n\n".join(await _paragraphs(_page_of_lines([(72, "    x = a * b * c  # <int>")])))
    blocks = DocumentTransformer(max_block_chars=250).transform(parse_markdown(markdown)).blocks
    assert [(block.type, getattr(block, "content", None)) for block in blocks] == [("code", "x = a * b * c  # <int>")]


@pytest.mark.asyncio
async def test_a_word_split_between_paragraphs_is_spoken_whole():
    """An OCR layer makes every printed line a block of its own."""
    doc = pymupdf.open()
    page = doc.new_page(width=A4_PT[0], height=A4_PT[1])
    for i, text in enumerate(["to unpack their privi-", "lege, as others do.", "Their privilege is theirs."]):
        page.insert_text((72, 100 + 40 * i), text)
    assert await _spoken(doc.tobytes()) == ["to unpack their privilege, as others do.", "Their privilege is theirs."]


@pytest.mark.asyncio
async def test_a_listing_keeps_its_line_end_hyphens():
    markdown = "\n\n".join(await _paragraphs(_page_of_lines([(72, "    total = first-"), (72, "    second")])))
    assert markdown == "    total = first-\n    second"


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", ["--- | ---", "- - -", ":--|--:"])
async def test_dashes_between_lines_silence_nothing(rule: str):
    assert await _spoken(_page_of_lines([(72, "A | B"), (72, rule), (72, "1 | 2")])) == [f"A | B {rule} 1 | 2"]


@pytest.mark.asyncio
async def test_a_printed_list_stays_a_list():
    assert await _spoken(_page_of_lines([(72, "1. First"), (72, "2. Second")])) == ["First", "Second"]


@pytest.mark.asyncio
async def test_a_ligature_is_spoken_as_its_letters():
    assert await _spoken(_page_of_lines([(72, "the e\ufb03cient \ufb01nal \ufb02ow")])) == ["the efficient final flow"]


@pytest.mark.asyncio
@pytest.mark.parametrize("hyphen", ["-", "\u00ad"])
async def test_a_sentence_and_its_split_word_run_over_a_page_break(hyphen: str):
    doc = pymupdf.open()
    lines = [
        f"The price rose by $5 and the archi{hyphen}",
        "tecture cost $6 to the city.",
        "The archi\u00adtecture stands.",
    ]
    for line in lines:
        writer = pymupdf.TextWriter(doc.new_page().rect)
        writer.append((72, 100), line)
        writer.write_text(doc[-1])
    pages = {r.page_idx: r.page async for r in free_pdf.extract(doc.tobytes()) if r.page is not None}
    processed = process_pages_to_document(pages, DocumentTransformer(max_block_chars=250))
    assert StructuredDocument.model_validate_json(processed.structured_content).get_audio_blocks() == [
        "The price rose by $5 and the architecture cost $6 to the city.",
        "The architecture stands.",
    ]


def _book_with_running_heads() -> bytes:
    doc = pymupdf.open()
    for number in range(30):
        page = doc.new_page(width=A4_PT[0], height=A4_PT[1])
        page.insert_text((72, 40), "The Vocabulary of Change")
        page.insert_text((500, 40), str(number + 145))
        page.insert_text((72, 200), f"this is where sentence {number} ends. And here a new one")
        page.insert_text((72, 214), "begins that will only end when the reader has turned to")
        page.insert_text((72, 812), "A Publisher, London")
    return doc.tobytes()


@pytest.mark.asyncio
@pytest.mark.parametrize("selected", [None, [10, 11, 12]])
async def test_a_sentence_runs_on_past_the_running_heads(selected: list[int] | None):
    results = [result async for result in free_pdf.extract(_book_with_running_heads(), selected)]
    pages = {result.page_idx: result.page for result in results if result.page is not None}
    assert list(pages) == (selected or list(range(30)))
    processed = process_pages_to_document(pages, DocumentTransformer(max_block_chars=250))
    spoken = " ".join(StructuredDocument.model_validate_json(processed.structured_content).get_audio_blocks())
    assert "when the reader has turned to this is where sentence 12 ends." in spoken
    assert "Vocabulary" not in spoken
    assert "Publisher" not in spoken
    assert re.findall(r"\b1[4-7]\d\b", spoken) == []


def test_a_page_of_small_pictures_only_is_read_as_a_picture():
    doc = pymupdf.open()
    page = doc.new_page(width=A4_PT[0], height=A4_PT[1])
    for i in range(3):
        page.insert_image(pymupdf.Rect(72, 100 + i * 110, 172, 200 + i * 110), pixmap=_blank_image(*A4_300DPI))

    assert is_scanned_page(doc, 0) is False
    estimate = estimate_document_tokens(doc.tobytes(), "application/pdf", 6)
    assert (estimate.raster_pages, estimate.total_text_chars) == (1, 0)


def test_a_scan_turned_on_its_side_is_a_scan_and_a_wide_picture_is_none():
    turned = pymupdf.open()
    turned.new_page(width=A4_PT[0], height=A4_PT[1]).insert_image(
        pymupdf.Rect(0, 0, *A4_PT), pixmap=_blank_image(3508, 2480)
    )

    assert is_scanned_page(turned, 0) is True
    assert is_scanned_page(_text_page_with_figure((4000, 1000)), 0) is False


def test_a_picture_costs_what_a_scanned_page_does():
    picture = estimate_document_tokens(b"png", "image/png", 6)
    scan = estimate_document_tokens(_scanned_book_page().tobytes(), "application/pdf", 6)

    assert (picture.num_pages, picture.total_tokens) == (1, scan.total_tokens)


def test_one_page_is_cut_out_of_a_pdf():
    doc = pymupdf.open()
    for i in range(3):
        doc.new_page().insert_text((72, 72), f"Page {i}")

    cut = pymupdf.open(stream=extract_single_page_pdf(doc.tobytes(), 1))

    assert [page.get_text().strip() for page in cut] == ["Page 1"]
