"""EPUB extraction using pandoc.

Pandoc, sandboxed, handles EPUB parsing, spine ordering, MathML→LaTeX, tables,
footnotes, and XHTML→markdown.
Images are read from the EPUB's ZIP.
Whatever reads a book, or text made from one, is called through `within_limits`.
"""

import asyncio
import base64
import hashlib
import html
import json
import mimetypes
import posixpath
import re
import subprocess
import zipfile
import zlib
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, unquote_to_bytes
from xml.etree import ElementTree as ET
from xml.parsers import expat

import pypandoc
from loguru import logger

from yapit.gateway.document.contained import run_contained
from yapit.gateway.document.types import ExtractedPage, PageResult, ProcessorConfig, cpu_executor
from yapit.gateway.exceptions import ValidationError
from yapit.gateway.markdown.transformer import informative_alt
from yapit.gateway.storage import ImageStorage

config = ProcessorConfig(
    slug="epub",
    supported_mime_types=frozenset({"application/epub+zip"}),
    max_pages=1000,
    max_file_size=100 * 1024 * 1024,
    is_paid=False,
    output_token_multiplier=1,
    extraction_cache_prefix=None,
)

# pypandoc.get_pandoc_path() prefers a newer pandoc on PATH to the one in its own wheel.
PANDOC = Path(pypandoc.__file__).parent / "files" / "pandoc"

# Shorter than any proxy in front of the gateway waits: the uploader's request is held meanwhile.
UPLOAD_SECONDS = 30
CONVERT_SECONDS = 120
# A second for each image of a book with MAX_ZIP_ENTRIES of them.
IMAGE_STORE_SECONDS = 600
# From markdown to the stored document.
STRUCTURE_SECONDS = 60
# For each process: a book's own, and the pandoc it runs.
MEMORY_LIMIT = 2 * 1024**3

# Threads that wait for a book's process. In cpu_executor, books at their time limit would hold up every other document.
# Two at a time: a book may hold twice MEMORY_LIMIT, so more of them could fill the server.
executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="epub")

MAX_UNCOMPRESSED_SIZE = 200 * 1024 * 1024
MAX_ZIP_ENTRIES = 500
ZIP_READ_SIZE = 64 * 1024

# An <img> declared no larger than this in both dimensions sits in a line of text (an icon, a glyph).
MAX_TEXT_SIZED_IMAGE_PX = 32

# Output format: strict markdown + extensions our parser supports (GFM tables, dollar math, strikethrough)
PANDOC_OUTPUT_FORMAT = "markdown_strict+pipe_tables+strikeout+tex_math_dollars"

# An image's token: what the markdown calls it until it is stored.
_IMAGE_TOKEN_REF = re.compile(r"\]\((book-image-\d+)\)")
_IMG_TAG_PATTERN = re.compile(r'<img\s[^>]*?src=(?:"([^"]+)"|\'([^\']+)\'|([^\s>]+))[^>]*?>')

# HTML cruft patterns pandoc passes through from EPUB XHTML
_EMPTY_ANCHOR_SPAN = re.compile(r'<span\s+id="[^"]*">\s*</span>')
_PAGEBREAK_SPAN = re.compile(r'<span[^>]*class="pagebreak"[^>]*>\s*</span>')
_EMPTY_SPAN = re.compile(r"<span>\s*</span>")
_SVG_BLOCK = re.compile(r"<svg\b[^>]*>[\s\S]*?</svg>", re.IGNORECASE)
_SMALLCAPS_SPAN = re.compile(r'<span\s+class="smallcaps">([^<]*)</span>')
_DECORATIVE_WRAPPER = re.compile(r'<span\s+class="(?:figure_dingbat|break)">([\s\S]*?)</span>')
_ARIA_HIDDEN = re.compile(r'<span\s+aria-hidden="true">[^<]*</span>')
_REMAINING_SPAN = re.compile(r"</?span[^>]*>")
_PRESENTATION_IMG = re.compile(r'<img\s[^>]*role="presentation"[^>]*/?\s*>')
_TOC_SECTION = re.compile(r"\n#{1,2}\s+(?:Contents|Table of Contents)\s*\n(?:(?!\n#).)*", re.DOTALL)
_BLANK_LINES = re.compile(r"\n{3,}")

_PANDOC_NO_MEMORY = re.compile(r"out of memory|Cannot allocate memory|heap exhausted", re.IGNORECASE)

_PX_VALUE = re.compile(r"(\d+(?:\.\d+)?)(?:px)?")
_MARKDOWN_PUNCTUATION = re.compile(r"[!-/:-@\[-`{-~]")


def within_limits[T](seconds: float, task: Callable[..., T], *args: object) -> T:
    """Call `task` apart from the gateway, and refuse the book that needs more than `seconds` or MEMORY_LIMIT."""
    try:
        return run_contained(seconds, MEMORY_LIMIT, task, *args)
    except TimeoutError as e:
        raise ValidationError("This EPUB takes too long to convert.") from e
    except MemoryError as e:
        raise ValidationError("This EPUB takes too much memory to convert.") from e


@dataclass(frozen=True)
class BookImage:
    """An image the EPUB holds, as a file in its ZIP or as a data: URI in its text."""

    path: str
    data: bytes
    mime: str


def _dedup_images(markdown: str) -> str:
    """Remove duplicate images. Pandoc can output the same image as both
    ![](path) and <img src="path">, or as two ![](path) with different alt text.
    """
    # Remove <img> tags whose src duplicates an existing markdown image
    md_images = set(re.findall(r"!\[[^\]]*\]\(([^)]+)\)", markdown))
    if md_images:

        def remove_dup_img(match: re.Match) -> str:
            src = match.group(1) or match.group(2) or match.group(3)
            return "" if src in md_images else match.group(0)

        markdown = _IMG_TAG_PATTERN.sub(remove_dup_img, markdown)

    # Deduplicate images only in the front matter (before the first heading)
    lines = markdown.split("\n")
    seen_urls: set[str] = set()
    result = []
    in_front_matter = True
    for line in lines:
        if in_front_matter and line.startswith("#"):
            in_front_matter = False
        if in_front_matter:
            m = re.match(r"^\s*!\[[^\]]*\]\(([^)]+)\)\s*$", line)
            if m and m.group(1) in seen_urls:
                continue
            if m:
                seen_urls.add(m.group(1))
        result.append(line)
    return "\n".join(result)


def _img_attr(tag: str, name: str) -> str | None:
    """Value of attribute `name` on an <img> tag, or None when it is absent."""
    m = re.search(rf"\s{name}=(?:\"([^\"]*)\"|'([^']*)')", tag)
    if not m:
        return None
    return m.group(1) if m.group(1) is not None else m.group(2)


def _declared_px(tag: str, dimension: str) -> float | None:
    m = _PX_VALUE.fullmatch((_img_attr(tag, dimension) or "").strip())
    return float(m.group(1)) if m else None


def _text_sized_img_to_alt(match: re.Match) -> str:
    """Replace an <img> declared at text size with its alt text, escaped for markdown."""
    tag = match.group(0)
    width, height = _declared_px(tag, "width"), _declared_px(tag, "height")
    if width is None or height is None or max(width, height) > MAX_TEXT_SIZED_IMAGE_PX:
        return tag
    alt = informative_alt(html.unescape(_img_attr(tag, "alt") or ""))
    return _MARKDOWN_PUNCTUATION.sub(r"\\\g<0>", alt)


def _clean_pandoc_output(markdown: str) -> str:
    """Strip EPUB-specific HTML cruft that pandoc passes through."""
    markdown = _EMPTY_ANCHOR_SPAN.sub("", markdown)
    markdown = _PAGEBREAK_SPAN.sub("", markdown)
    markdown = _EMPTY_SPAN.sub("", markdown)
    markdown = _SVG_BLOCK.sub("", markdown)
    markdown = _SMALLCAPS_SPAN.sub(lambda m: m.group(1).upper(), markdown)
    markdown = _DECORATIVE_WRAPPER.sub(lambda m: m.group(1), markdown)
    markdown = _ARIA_HIDDEN.sub("", markdown)
    markdown = _PRESENTATION_IMG.sub("", markdown)
    markdown = _IMG_TAG_PATTERN.sub(_text_sized_img_to_alt, markdown)
    markdown = _REMAINING_SPAN.sub("", markdown)
    markdown = _TOC_SECTION.sub("", markdown)
    markdown = _dedup_images(markdown)
    markdown = _BLANK_LINES.sub("\n\n", markdown)
    return markdown.strip()


# Footnote ref patterns in pandoc output (after span cleanup)
# Old-style: <sup><a href="#notes.xhtml_ntsN" id="backref">N</a></sup>
# EPUB3: <a href="#notes.xhtml_note_N" class="noteref" role="doc-noteref">N</a>
# Springer: \[<cite>[N](#CRn)</cite>\] (bracket-wrapped academic citation)
_FOOTNOTE_SUP_REF = re.compile(r'<sup><a\s+href="#([^"]+)"[^>]*>\s*(\d+)\s*</a></sup>')
_FOOTNOTE_NOTEREF = re.compile(r'<a\s+[^>]*href="#([^"]+)"[^>]*role="doc-noteref"[^>]*>\s*(\d+)\s*</a>')
# Third pattern: pandoc converts <a>[N]</a> to markdown link [\[N\]](#target) inside <sup>
_FOOTNOTE_SUP_MDLINK = re.compile(r"<sup>\[?\\\[(\d+)\\\]\]?\(#([^)]+)\)</sup>")
# Springer academic: <cite>[N](#CRn)</cite>, typically wrapped in escaped brackets \[...\]
_FOOTNOTE_CITE_MDLINK = re.compile(r"<cite>\[(\d+)\]\(#([^)]+)\)</cite>")
# Strip escaped brackets wrapping one or more resulting footnote refs (Springer \[[^1]\] → [^1])
_ESCAPED_BRACKETS_AROUND_FOOTNOTES = re.compile(r"\\\[((?:\[\^\d+\](?:,\s*)?)+)\\\]")
# Springer bibliography rendered as plain text (from <div class="Heading">): "Bibliography\n\n1\.\n\n<text>..."
# Don't eat the trailing \n\n — back-to-back bibliographies (chapter end + backmatter aggregate) need it.
_SPRINGER_BIBLIOGRAPHY = re.compile(r"\n\nBibliography\n(?:\n+\d+\\\.\n+[^\n]+)+")


def _parse_xml(text: str | bytes) -> ET.Element:
    try:
        return ET.fromstring(text)
    except ET.ParseError as e:
        if e.code == expat.errors.codes[expat.errors.XML_ERROR_NO_MEMORY]:
            raise MemoryError from e
        raise


def _get_text_content(el: ET.Element) -> str:
    """Get all text content from an XML element, stripping tags."""
    return "".join(el.itertext()).strip()


def _extract_epub3_notes(root: ET.Element, notes: dict[str, str]) -> None:
    """Extract notes from EPUB3 endnotes sections (<section type="endnotes"> with <li> items)."""
    for section in root.iter():
        etype = section.get("type", "")
        role = section.get("role", "")
        if "endnotes" not in etype and "footnotes" not in etype and role != "doc-endnotes":
            continue
        for li in section.iter("li"):
            for el in li.iter():
                note_id = el.get("id")
                if not note_id:
                    continue
                text = re.sub(r"^\d+\.?\s*", "", _get_text_content(li)).strip()
                if text:
                    notes[note_id] = text
                break


def _extract_old_style_notes(root: ET.Element, notes: dict[str, str]) -> None:
    """Extract notes from old-style HTML: <p><a id="NOTE_ID">N.</a> text</p>."""
    for p in root.iter("p"):
        for a in p.iter("a"):
            note_id = a.get("id")
            a_text = (a.text or "").strip()
            if note_id and re.match(r"^\d+\.$", a_text):
                text = re.sub(r"^\d+\.\s*", "", _get_text_content(p)).strip()
                if text:
                    notes[note_id] = text


def _extract_div_footnotes(root: ET.Element, notes: dict[str, str]) -> None:
    """Extract notes from individual <div type="footnote"> elements (InDesign-style EPUBs)."""
    for div in root.iter("div"):
        if "footnote" not in div.get("type", ""):
            continue
        note_id = div.get("id")
        if not note_id:
            continue
        text = re.sub(r"^\[?\d+\]?\s*", "", _get_text_content(div)).strip()
        if text:
            notes[note_id] = text


def _collect_text_excluding(el: ET.Element, exclude_class: str) -> str:
    """Depth-first text concatenation that prunes any subtree whose element has `exclude_class`."""
    parts: list[str] = []
    if el.text:
        parts.append(el.text)
    for child in el:
        if exclude_class in child.get("class", ""):
            if child.tail:
                parts.append(child.tail)
            continue
        parts.append(_collect_text_excluding(child, exclude_class))
        if child.tail:
            parts.append(child.tail)
    return "".join(parts)


def _extract_springer_citations(root: ET.Element, notes: dict[str, str]) -> None:
    """Extract notes from Springer academic EPUBs: <div class="CitationContent" id="CRn">text</div>.

    Excludes <span class="Occurrences"> badges (CrossRef/MathSciNet links) and collapses
    whitespace — the backmatter OnlinePDF.html pretty-prints entries with ~14-space indents.
    """
    for div in root.iter("div"):
        if "CitationContent" not in div.get("class", ""):
            continue
        cid = div.get("id")
        if not cid:
            continue
        text = re.sub(r"\s+", " ", _collect_text_excluding(div, "Occurrences")).strip()
        if text:
            notes[cid] = text


def extract_footnotes_from_zip(content: bytes) -> dict[str, str]:
    """Extract footnote definitions from EPUB ZIP.

    Scans all XHTML files for endnote/footnote sections and extracts
    note ID → text mappings. Handles both EPUB3 semantic markup
    (epub:type="endnotes") and old-style HTML patterns.
    """
    with zipfile.ZipFile(BytesIO(content)) as zf:
        notes: dict[str, str] = {}
        for name in zf.namelist():
            if not name.endswith((".xhtml", ".html")):
                continue
            try:
                xhtml = zf.read(name).decode("utf-8", errors="ignore")
                # Strip XML namespace declarations so ET gives us clean tag names
                xhtml = re.sub(r'\s+xmlns(?::\w+)?="[^"]*"', "", xhtml)
                xhtml = re.sub(r"\bepub:", "", xhtml)
                root = _parse_xml(xhtml)
            except (ET.ParseError, KeyError):
                continue

            _extract_epub3_notes(root, notes)
            _extract_div_footnotes(root, notes)
            _extract_springer_citations(root, notes)
            if not notes:
                _extract_old_style_notes(root, notes)

        return notes


def convert_footnotes(markdown: str, notes: dict[str, str]) -> str:
    """Convert inline footnote refs to markdown [^N] syntax.

    Matches refs in the pandoc output to definitions extracted from the ZIP.
    Pandoc prefixes IDs with the source filename (e.g., "nts_r1.xhtml_c01_nts1"),
    so we match by suffix: for href target "prefix_c01_nts1", we look for note
    ID "c01_nts1" in the notes dict.
    """
    if not notes:
        return markdown

    # Build suffix lookup: for each note ID, any href ending with _ID or equal to ID matches
    def find_note(target_id: str) -> str | None:
        if target_id in notes:
            return target_id
        for note_id in notes:
            if target_id.endswith(f"_{note_id}"):
                return note_id
        return None

    label_counter = 0
    ref_to_label: dict[str, int] = {}
    used_notes: list[tuple[int, str]] = []

    def replace_ref(match: re.Match) -> str:
        nonlocal label_counter
        target_id = match.group(1)

        note_id = find_note(target_id)
        if note_id is None:
            return match.group(0)

        if target_id not in ref_to_label:
            label_counter += 1
            ref_to_label[target_id] = label_counter
            used_notes.append((label_counter, notes[note_id]))

        return f"[^{ref_to_label[target_id]}]"

    def replace_mdlink_ref(match: re.Match) -> str:
        """Handle markdown link pattern where groups are (number, target) not (target, number)."""
        nonlocal label_counter
        target_id = match.group(2)

        note_id = find_note(target_id)
        if note_id is None:
            return match.group(0)

        if target_id not in ref_to_label:
            label_counter += 1
            ref_to_label[target_id] = label_counter
            used_notes.append((label_counter, notes[note_id]))

        return f"[^{ref_to_label[target_id]}]"

    markdown = _FOOTNOTE_SUP_REF.sub(replace_ref, markdown)
    markdown = _FOOTNOTE_NOTEREF.sub(replace_ref, markdown)
    markdown = _FOOTNOTE_SUP_MDLINK.sub(replace_mdlink_ref, markdown)
    markdown = _FOOTNOTE_CITE_MDLINK.sub(replace_mdlink_ref, markdown)
    # Springer wraps cite refs in escaped brackets; unwrap any bracket group that now
    # contains only footnote refs (handles both single \[[^1]\] and grouped \[[^29], [^30]\]).
    markdown = _ESCAPED_BRACKETS_AROUND_FOOTNOTES.sub(r"\1", markdown)

    if not used_notes:
        return markdown

    # Remove heading-style notes sections (stop at any next heading — notes sections are flat)
    markdown = re.sub(
        r"\n#{1,2}\s+(?:Notes(?:\s+and\s+References)?|ENDNOTES|Bibliography|References)\s*\n(?:(?!\n#).)*",
        "",
        markdown,
        flags=re.DOTALL,
    )
    # Remove Springer plain-text bibliographies (<div class="Heading"> → not a markdown heading).
    markdown = _SPRINGER_BIBLIOGRAPHY.sub("\n\n", markdown)

    # Blank line between definitions — Obsidian (both live preview and reading mode)
    # mis-parses back-to-back defs when a preceding def is a very long single line.
    definitions = "\n\n".join(f"[^{label}]: {text}" for label, text in used_notes)
    return f"{markdown.rstrip()}\n\n{definitions}\n"


def _opf_path(epub: zipfile.ZipFile) -> str | None:
    """Path in the ZIP of the OPF, the package file that lists the book's contents."""
    container = _parse_xml(epub.read("META-INF/container.xml"))
    rootfile = container.find(".//{*}rootfile")
    return None if rootfile is None else rootfile.get("full-path", "")


def extract_document_info(content: bytes) -> tuple[int, str | None]:
    """Extract title from EPUB metadata via OPF.

    Raises on EPUBs past the size limits and on corrupt/invalid ones (bad ZIP, missing container.xml).
    Returns (1, None) only when the EPUB is valid but has no title element.
    """
    _validate_epub_zip(content)
    with zipfile.ZipFile(BytesIO(content)) as zf:
        opf_path = _opf_path(zf)
        if opf_path is None:
            return 1, None

        opf = _parse_xml(zf.read(opf_path))

        for ns_uri in ["http://purl.org/dc/elements/1.1/", "http://purl.org/dc/terms/"]:
            title_el = opf.find(f".//{{{ns_uri}}}title")
            if title_el is not None and title_el.text:
                return 1, title_el.text.strip()

    return 1, None


def _pandoc(*args: str, stdin: bytes) -> bytes:
    result = subprocess.run(
        [PANDOC, "--sandbox", *args],
        input=stdin,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode(errors="replace")
        logger.error("pandoc failed (exit {code}): {stderr}", code=result.returncode, stderr=stderr)
        if _PANDOC_NO_MEMORY.search(stderr):
            raise MemoryError
        raise RuntimeError(f"EPUB extraction failed: {stderr[:200]}")
    return result.stdout


def _decode_data_uri(uri: str) -> BookImage | None:
    header, _, payload = uri.removeprefix("data:").partition(",")
    mime, *params = header.split(";")
    if not mime.startswith("image/"):
        return None
    data = unquote_to_bytes(payload)
    if "base64" in params:
        try:
            data = base64.b64decode(data)
        except ValueError:
            return None
    return BookImage(hashlib.sha1(data).hexdigest() + (mimetypes.guess_extension(mime) or ""), data, mime)


def _read_zip_image(epub: zipfile.ZipFile, path: str) -> BookImage | None:
    mime = mimetypes.guess_type(path)[0] or ""
    if not mime.startswith("image/"):
        return None
    try:
        return BookImage(path, epub.read(path), mime)
    except (KeyError, zipfile.BadZipFile, zlib.error, RuntimeError) as e:
        logger.warning("EPUB image {path} not readable: {error}", path=path, error=e)
        return None


def _convert(content: bytes) -> tuple[str, dict[str, BookImage]]:
    """Convert an EPUB to markdown that names each image by a token, and return the images by token, in the order of their paths.

    A reference to anything the book does not hold becomes its alt text.
    """
    _validate_epub_zip(content)

    # Extract footnotes from ZIP before pandoc (pandoc drops cross-file EPUB3 notes — #5531)
    footnotes = extract_footnotes_from_zip(content)
    if footnotes:
        logger.info("Extracted {count} footnotes from EPUB ZIP", count=len(footnotes))

    ast = _pandoc("-f", "epub", "-t", "json", stdin=content)

    images: dict[str, BookImage] = {}
    tokens: dict[str, str | None] = {}

    with zipfile.ZipFile(BytesIO(content)) as epub:
        opf_path = _opf_path(epub)
        assert opf_path is not None, "pandoc converts no book without an OPF"
        opf_dir = posixpath.dirname(opf_path)

        def token(src: str) -> str | None:
            in_text = src.startswith("data:")
            key = src if in_text else posixpath.normpath(unquote(posixpath.join(opf_dir, src)))
            if key not in tokens:
                image = _decode_data_uri(src) if in_text else _read_zip_image(epub, key)
                tokens[key] = f"book-image-{len(images)}" if image else None
                if image:
                    images[f"book-image-{len(images)}"] = image
            return tokens[key]

        def resolve_image(node: dict) -> dict:
            if node.get("t") != "Image":
                return node
            attr, alt, (src, _title) = node["c"]
            target = token(src)
            if target is None:
                return {"t": "Span", "c": [["", [], []], alt]}
            return {"t": "Image", "c": [attr, alt, [target, ""]]}

        resolved = json.loads(ast, object_hook=resolve_image)

    markdown = _pandoc(
        "-f", "json", "-t", PANDOC_OUTPUT_FORMAT, "--wrap=none", stdin=json.dumps(resolved).encode()
    ).decode()
    markdown = convert_footnotes(_clean_pandoc_output(markdown), footnotes)

    def image_tag_to_markdown(match: re.Match) -> str:
        src = match.group(1) or match.group(2) or match.group(3)
        if src not in images:
            return match.group(0)
        return f"![{_img_attr(match.group(0), 'alt') or ''}]({src})"

    markdown = _IMG_TAG_PATTERN.sub(image_tag_to_markdown, markdown)
    return markdown, dict(sorted(images.items(), key=lambda item: PurePosixPath(item[1].path)))


async def _store_images(images: dict[str, BookImage], image_storage: ImageStorage, content_hash: str) -> dict[str, str]:
    """Store the book's images, given in the order of their paths, and return their URLs by token."""
    urls: dict[str, str] = {}
    # Every document made from this book shares its content hash, so an image keeps its number from one run to the next.
    for number, (token, image) in enumerate(images.items()):
        ext = PurePosixPath(image.path).suffix or ".png"
        urls[token] = await image_storage.store(content_hash, f"{number}{ext}", image.data, image.mime)
    return urls


def _holds_more_than_declared(epub: zipfile.ZipFile, info: zipfile.ZipInfo) -> bool:
    """Whether an entry unpacks to more than its declared size, by more than ZIP_READ_SIZE when its checksum is wrong."""
    held = 0
    # zipfile hides what lies past file_size, yet read() without a size unpacks all of it into memory.
    unlimited = copy(info)
    unlimited.file_size = MAX_UNCOMPRESSED_SIZE + ZIP_READ_SIZE
    try:
        with epub.open(unlimited) as entry:
            while held <= info.file_size and (chunk := entry.read(ZIP_READ_SIZE)):
                held += len(chunk)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError):
        pass  # a damaged or encrypted entry: whoever needs it meets the same error
    return held > info.file_size


def _validate_epub_zip(content: bytes) -> None:
    """Reject decompression bombs, by the sizes the ZIP declares and by what its entries hold.

    After it, reading an entry unpacks no more than the entry declares, plus at most ZIP_READ_SIZE.
    """
    with zipfile.ZipFile(BytesIO(content)) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError(f"EPUB contains too many files ({len(infos)}). Maximum is {MAX_ZIP_ENTRIES}.")
        total_uncompressed = sum(info.file_size for info in infos)
        if total_uncompressed > MAX_UNCOMPRESSED_SIZE:
            size_mb = total_uncompressed / (1024 * 1024)
            limit_mb = MAX_UNCOMPRESSED_SIZE / (1024 * 1024)
            raise ValueError(f"EPUB is too large when uncompressed ({size_mb:.0f}MB). Maximum is {limit_mb:.0f}MB.")
        for info in infos:
            # The two methods the EPUB standard allows; zipfile unpacks the others without bound.
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError(f"EPUB file {info.filename!r} is compressed in a way EPUB does not allow.")
            if _holds_more_than_declared(zf, info):
                raise ValueError(f"EPUB file {info.filename!r} holds more data than it declares.")


async def extract(
    content: bytes,
    pages: list[int] | None = None,
    image_storage: ImageStorage | None = None,
    content_hash: str | None = None,
) -> AsyncIterator[PageResult]:
    """Extract text from EPUB via pandoc. Yields a single PageResult."""
    log = logger.bind(content_hash=content_hash)

    loop = asyncio.get_running_loop()
    markdown, images = await loop.run_in_executor(executor, within_limits, CONVERT_SECONDS, _convert, content)

    image_urls: list[str] = []
    if images and image_storage and content_hash:
        try:
            async with asyncio.timeout(IMAGE_STORE_SECONDS):
                urls = await _store_images(images, image_storage, content_hash)
        except TimeoutError as e:
            raise ValidationError("This EPUB has too many images to store in time.") from e
        image_urls = list(urls.values())
        markdown = await loop.run_in_executor(
            cpu_executor, _IMAGE_TOKEN_REF.sub, lambda m: f"]({urls.get(m.group(1), m.group(1))})", markdown
        )

    log.info("EPUB extracted: {chars} chars, {images} images", chars=len(markdown), images=len(image_urls))

    yield PageResult(
        page_idx=0,
        page=ExtractedPage(markdown=markdown, images=image_urls),
        input_tokens=0,
        output_tokens=0,
        thoughts_tokens=0,
        is_fallback=False,
        cancelled=False,
    )
