"""PDF utilities: page extraction, image extraction, page analysis, token estimation."""

import io

import pymupdf

from yapit.gateway.document.types import DocumentEstimate, PageEstimate

CHARS_PER_TOKEN = 4
PROMPT_OVERHEAD_PER_PAGE = 5_000
RASTER_PAGE_TOKEN_EQUIV = 10_000
PER_PAGE_TOLERANCE = 2_000


def extract_single_page_pdf(content: bytes, page_idx: int) -> bytes:
    """Extract a single page from a PDF as a compact standalone PDF."""
    src = pymupdf.open(stream=content, filetype="pdf")
    doc = pymupdf.open()
    doc.insert_pdf(src, from_page=page_idx, to_page=page_idx)
    doc.subset_fonts()
    buf = io.BytesIO()
    doc.ez_save(buf)
    result = buf.getvalue()
    doc.close()
    src.close()
    return result


MIN_SCAN_DPI = 100
# Letter-size pages carrying an A4-shaped scan (and vice versa) differ by 8.5%
SCAN_ASPECT_TOLERANCE = 0.10


def is_scanned_page(doc: pymupdf.Document, page_idx: int) -> bool:
    """Detect if a page is scanned: one or two images with the page's shape at scan resolution.

    Every placement API (get_image_rects, get_image_info, get_bboxlog) decodes the image
    first — ~130 ms per page on a scanned book — so this reads only the pixel size from
    the object table. A page-shaped figure stored at scan resolution but drawn small
    counts as a scan; that misestimates one page by a few thousand tokens, within
    what the per-page tolerance absorbs.
    """
    page = doc[page_idx]
    image_list = page.get_images(full=True)

    if len(image_list) == 0:
        return False
    if len(image_list) > 2:
        return False

    page_aspect = page.rect.width / page.rect.height
    min_px = min(page.rect.width, page.rect.height) / 72 * MIN_SCAN_DPI

    for img_info in image_list:
        width, height = img_info[2], img_info[3]
        if min(width, height) < min_px:
            continue
        aspect = width / height
        # Rotated pages show the scan turned by 90°
        for candidate in (aspect, 1 / aspect):
            if abs(candidate - page_aspect) <= SCAN_ASPECT_TOLERANCE * page_aspect:
                return True

    return False


def extract_page_text(doc: pymupdf.Document, page_idx: int) -> str:
    """Extract text content from a PDF page using PyMuPDF."""
    page = doc[page_idx]
    return page.get_text()


def estimate_page_tokens(doc: pymupdf.Document, page_idx: int, output_multiplier: int) -> PageEstimate:
    """Estimate token equivalents for a single PDF page."""
    if is_scanned_page(doc, page_idx):
        return PageEstimate(token_equiv=RASTER_PAGE_TOKEN_EQUIV, text_chars=0, is_raster=True)

    text = extract_page_text(doc, page_idx)
    if not text.strip():
        return PageEstimate(token_equiv=RASTER_PAGE_TOKEN_EQUIV, text_chars=0, is_raster=True)

    text_chars = len(text)
    text_tokens = text_chars // CHARS_PER_TOKEN
    input_tokens = PROMPT_OVERHEAD_PER_PAGE + text_tokens
    estimated_output = text_tokens
    token_equiv = input_tokens + (estimated_output * output_multiplier)

    return PageEstimate(token_equiv=token_equiv, text_chars=text_chars, is_raster=False)


def estimate_document_tokens(
    content: bytes,
    content_type: str,
    output_multiplier: int,
    pages: list[int] | None = None,
) -> DocumentEstimate:
    """Estimate total token equivalents for a document."""
    if content_type.startswith("image/"):
        return DocumentEstimate(
            total_tokens=RASTER_PAGE_TOKEN_EQUIV,
            total_text_chars=0,
            num_pages=1,
            raster_pages=1,
            text_pages=0,
        )

    with pymupdf.open(stream=content, filetype="pdf") as doc:
        total_pages = len(doc)
        pages_to_check = pages if pages else list(range(total_pages))
        estimates = [estimate_page_tokens(doc, idx, output_multiplier) for idx in pages_to_check]

        return DocumentEstimate(
            total_tokens=sum(e.token_equiv for e in estimates),
            total_text_chars=sum(e.text_chars for e in estimates),
            num_pages=len(estimates),
            raster_pages=sum(1 for e in estimates if e.is_raster),
            text_pages=sum(1 for e in estimates if not e.is_raster),
        )
