"""Free-tier PDF extraction using PyMuPDF."""

import asyncio
import re
import time
from collections.abc import AsyncIterator, Sequence
from itertools import count

import pymupdf
from loguru import logger

from yapit.contracts import MAX_DOCUMENT_PAGES
from yapit.gateway.document.hyphenation import Hyphenation, rejoin_lines, runs_across
from yapit.gateway.document.running_heads import NEIGHBOURS, Line, Page, running_lines
from yapit.gateway.document.types import ExtractedPage, PageResult, ProcessorConfig, cpu_executor

config = ProcessorConfig(
    slug="pymupdf",
    supported_mime_types=frozenset({"application/pdf"}),
    max_pages=MAX_DOCUMENT_PAGES,
    max_file_size=100 * 1024 * 1024,
    is_paid=False,
    output_token_multiplier=1,
    extraction_cache_prefix=None,
)

# Without this, dict mode decodes every image on the page into the result. Scanned
# books (one full-page image per page) then cost ~400 ms/page instead of ~2 ms, and the
# image blocks are discarded below anyway.
# A ligature comes out as its letters, "fi" for "ﬁ".
_TEXT_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES & ~pymupdf.TEXT_PRESERVE_LIGATURES

_SENTENCE_END = re.compile(r"[.!?:;\"”’)\]]$")


def _read_blocks(page: pymupdf.Page) -> list[list[dict]]:
    """The text blocks of a page, each as its lines, in dict mode with rotated text filtered.

    Uses get_text("dict") to access per-line direction vectors. Lines rotated more
    than ~60° from horizontal (|dx| < 0.5) are dropped — these are typically figure
    axis labels, rotated watermarks, or arXiv sidebar stamps.
    """
    blocks = [
        [line for line in block["lines"] if abs(line.get("dir", (1, 0))[0]) >= 0.5]
        for block in page.get_text("dict", flags=_TEXT_FLAGS)["blocks"]
        if block["type"] == 0
    ]
    return [lines for lines in blocks if lines]


def _without_running_lines(doc: pymupdf.Document, pages: dict[int, list[list[dict]]]) -> dict[int, list[list[dict]]]:
    running = running_lines({idx: _layout(doc[idx], blocks) for idx, blocks in pages.items()})
    kept = {}
    for idx, blocks in pages.items():
        positions = count()
        body = [[line for line in lines if next(positions) not in running[idx]] for lines in blocks]
        kept[idx] = [lines for lines in body if lines]
    return kept


def _layout(page: pymupdf.Page, blocks: list[list[dict]]) -> Page:
    lines = [Line(_line_text(line), line["bbox"][3], _type_size(line)) for lines in blocks for line in lines]
    return Page(lines, page.rect.width, page.rect.height)


def _paragraphs(blocks: list[list[dict]]) -> list[list[str]]:
    joined: list[list[dict]] = []
    for lines in blocks:
        if joined and _continues_sentence(joined[-1][-1], lines[0]):
            joined[-1].extend(lines)
        else:
            joined.append(list(lines))
    return _merge_split_paragraphs([[_CONTROL_CHARS.sub("", _line_text(line)) for line in lines] for lines in joined])


def _extract_pages(doc: pymupdf.Document, page_indices: Sequence[int]) -> list[tuple[int, str]]:
    # The pages around the ones asked for tell what a page here always prints, and how its split words are written.
    around = {n for idx in page_indices for n in range(idx - NEIGHBOURS, idx + NEIGHBOURS + 1) if 0 <= n < len(doc)}
    blocks = {idx: _read_blocks(doc[idx]) for idx in sorted(around)}
    pages = {idx: _paragraphs(body) for idx, body in _without_running_lines(doc, blocks).items()}
    hyphenation = Hyphenation(lines for paragraphs in pages.values() for lines in paragraphs)
    return [(idx, "\n\n".join(_as_markdown(lines, hyphenation) for lines in pages[idx])) for idx in page_indices]


def _merge_split_paragraphs(paragraphs: list[list[str]]) -> list[list[str]]:
    """Paragraphs with those joined that a word runs across: a column break, or a scan whose every line is a block."""
    merged: list[list[str]] = []
    for lines in paragraphs:
        if merged and runs_across(merged[-1][-1], lines[0]):
            merged[-1].extend(lines)
        else:
            merged.append(list(lines))
    return merged


_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_INLINE_MARKUP = re.compile(r"[\\`*$]|(?<![^\W_])_|_(?![^\W_])|~(?=~)|(?<=\])[(:]|&(?=#?\w+;)")
# A heading, a heading's underline, a rule, or the row of dashes that makes a table of the lines around it.
_LINE_MARKUP = re.compile(r"^(\s*)(?=(?:#{1,6}(?:\s.*)?|=+\s*|[-|:\s]*-[-|:\s]*)$)")
_LIST_MARKER = re.compile(r"^(\s*\d{0,9})([-+.)])(?=\s|$)")
_CODE_INDENT = re.compile(r" {4}| {0,3}\t")


def _as_markdown(lines: list[str], hyphenation: Hyphenation) -> str:
    """The markdown that displays and speaks a PDF paragraph as it is printed.

    Unescaped, two dollar amounts enclose a formula, which is silent, and a line holding only
    "=" turns the paragraph above it into a heading. One line that starts like a list item
    ("1986. A year") is none, where two are a list. An indented paragraph is a program listing:
    markdown reads it as code, where an escape would be displayed.
    """
    if _CODE_INDENT.match(lines[0]) is None:
        lines = rejoin_lines(lines, hyphenation)
    is_list = _LIST_MARKER.match(lines[0]) is not None and sum(map(bool, map(_LIST_MARKER.match, lines))) > 1
    in_code = True
    result = []
    for line in lines:
        in_code = in_code and (not line.strip() or _CODE_INDENT.match(line) is not None)
        result.append(line if in_code else _escape(line, is_list))
    return "\n".join(result)


def _escape(line: str, is_list: bool) -> str:
    line = _INLINE_MARKUP.sub(r"\\\g<0>", line)
    if _LINE_MARKUP.match(line):
        line = _LINE_MARKUP.sub(r"\1\\", line)
    elif not is_list:
        line = _LIST_MARKER.sub(r"\1\\\2", line)
    return line.replace("<", "&lt;").replace(">", "&gt;")


def _continues_sentence(prev: dict, line: dict) -> bool:
    """Whether `line` carries on the sentence of `prev`, the line above it, across a block break.

    MuPDF opens a new block at any line that starts further right than the line above,
    so a hanging indent (references, index entries) or a line nudged right by justification
    breaks a sentence into two paragraphs, which TTS then reads as two. A real paragraph
    whose first line is indented ends the line above with a full stop and stays split.
    """
    size = _type_size(prev)
    if size <= 0:
        return False
    baseline_step = (line["bbox"][3] - prev["bbox"][3]) / size
    indent = line["bbox"][0] - prev["bbox"][0]
    # One line further down, starting within a few ems of the line above: anything else
    # is a new column, a displayed equation or a sub/superscript.
    if not (0.8 < baseline_step < 1.6 and 0.5 < indent < 50):
        return False
    before, after = _line_text(prev).rstrip(), _line_text(line).lstrip()
    if not before or not after or _SENTENCE_END.search(before):
        return False
    return after[0].islower() or before[-1] in ",-–"


def _type_size(line: dict) -> float:
    return max((span["size"] for span in line["spans"]), default=0)


def _line_text(line: dict) -> str:
    return "".join(span["text"] for span in line["spans"])


async def extract(content: bytes, pages: list[int] | None = None) -> AsyncIterator[PageResult]:
    """Extract text from PDF pages using PyMuPDF. Yields one PageResult per page."""

    def _extract() -> list[tuple[int, str]]:
        doc = pymupdf.open(stream=content, filetype="pdf")
        results = _extract_pages(doc, pages if pages else range(len(doc)))
        doc.close()
        return results

    t0 = time.monotonic()
    page_results = await asyncio.get_running_loop().run_in_executor(cpu_executor, _extract)
    logger.info(f"PyMuPDF extracted {len(page_results)} pages in {time.monotonic() - t0:.2f}s")

    for page_idx, text in page_results:
        yield PageResult(
            page_idx=page_idx,
            page=ExtractedPage(markdown=text, images=[]),
            input_tokens=0,
            output_tokens=0,
            thoughts_tokens=0,
            is_fallback=False,
            cancelled=False,
        )
