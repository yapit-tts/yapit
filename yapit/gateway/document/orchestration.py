"""Document extraction orchestration: caching, page assembly, per-page billing."""

import asyncio
import re
from collections.abc import AsyncIterator, Coroutine
from itertools import pairwise

from loguru import logger

from yapit.gateway.cache import Cache
from yapit.gateway.db import create_session
from yapit.gateway.document.hyphenation import Hyphenation, without_soft_hyphens
from yapit.gateway.document.types import (
    DocumentExtractionResult,
    ExtractedPage,
    PageResult,
    ProcessedDocument,
    ProcessorConfig,
)
from yapit.gateway.domain_models import UsageType
from yapit.gateway.exceptions import ValidationError
from yapit.gateway.markdown import parse_markdown
from yapit.gateway.markdown.transformer import DocumentTransformer
from yapit.gateway.metrics import log_event
from yapit.gateway.storage import ImageStorage
from yapit.gateway.usage import record_usage


async def check_extraction_cache(
    config: ProcessorConfig,
    content_hash: str,
    requested_pages: set[int],
    extraction_cache: Cache,
    image_storage: ImageStorage,
    user_id: str,
    prompt_hash: str | None = None,
) -> tuple[dict[int, ExtractedPage], set[int]]:
    """Check which pages are already in extraction cache.

    Returns (cached_pages, uncached_pages). Invalidates cache if stored images
    were deleted (e.g. after document deletion).
    """
    if not config.extraction_cache_prefix:
        return {}, requested_pages

    cache_key_map = {config.extraction_cache_key(content_hash, idx, prompt_hash): idx for idx in requested_pages}
    cached_data = await extraction_cache.batch_retrieve(list(cache_key_map.keys()))

    cached_pages: dict[int, ExtractedPage] = {}
    for key, data in cached_data.items():
        page_idx = cache_key_map[key]
        cached_pages[page_idx] = ExtractedPage.model_validate_json(data)
        await log_event("extraction_cache_hit", processor_slug=config.slug, page_idx=page_idx, user_id=user_id)

    uncached_pages = requested_pages - set(cached_pages.keys())

    has_cached_images = any(page.images for page in cached_pages.values())
    if has_cached_images and not await image_storage.exists(content_hash):
        logger.info(f"Images missing for {content_hash}, invalidating extraction cache")
        return {}, requested_pages

    return cached_pages, uncached_pages


async def process_with_billing(
    config: ProcessorConfig,
    extractor: AsyncIterator[PageResult],
    user_id: str,
    content_type: str,
    content_hash: str,
    total_pages: int,
    extraction_cache: Cache,
    file_size: int | None = None,
    pages: list[int] | None = None,
    prompt_hash: str | None = None,
    cached_pages: dict[int, ExtractedPage] | None = None,
) -> DocumentExtractionResult:
    """Orchestrate document extraction with validation, caching, and billing.

    The caller has already looked the cache up (`check_extraction_cache`), built
    `extractor` over the uncached pages only, and for paid processors checked the
    usage limit and taken a reservation; here every page that comes back is
    billed for what it actually cost.

    1. Validate content type and limits
    2. Nothing uncached → return the cached pages
    3. Extract uncached pages, caching each as it completes
    4. Bill all successful pages, also when the extraction ends early
    5. Return merged result (cached + fresh pages)
    """
    # 1. Validate
    if not config.is_supported(content_type):
        raise ValidationError(
            f"Unsupported content type: {content_type}. Supported: {', '.join(sorted(config.supported_mime_types))}"
        )
    if total_pages > config.max_pages:
        raise ValidationError(
            f"Document has {total_pages} pages, but this processor supports a maximum of {config.max_pages} pages."
        )
    if file_size and file_size > config.max_file_size:
        raise ValidationError(
            f"Document size {file_size} bytes exceeds the maximum allowed size of {config.max_file_size} bytes."
        )

    # 2. Nothing left to extract?
    cached_pages = cached_pages or {}
    requested_pages = set(pages) if pages else set(range(total_pages))
    if not requested_pages - cached_pages.keys():
        return DocumentExtractionResult(pages=cached_pages, extraction_method=config.slug)

    # 3. Extract and cache pages
    fresh_pages: dict[int, ExtractedPage] = {}
    failed_pages: list[int] = []
    provider_out_of_credit = False
    billing_records: list[dict] = []
    keeping: list[asyncio.Task[None]] = []

    async def keep(result: PageResult, page: ExtractedPage) -> None:
        if config.extraction_cache_prefix:
            cache_key = config.extraction_cache_key(content_hash, result.page_idx, prompt_hash)
            await extraction_cache.store(cache_key, page.model_dump_json().encode())
        fresh_pages[result.page_idx] = page

        if config.is_paid:
            token_equiv = (
                result.input_tokens + (result.output_tokens + result.thoughts_tokens) * config.output_token_multiplier
            )
            billing_records.append(
                {
                    "amount": token_equiv,
                    "description": f"Page {result.page_idx + 1} extraction with {config.slug}",
                    "details": {
                        "processor": config.slug,
                        "page_idx": result.page_idx,
                        "input_tokens": result.input_tokens,
                        "output_tokens": result.output_tokens,
                        "thoughts_tokens": result.thoughts_tokens,
                        "token_equiv": token_equiv,
                        "is_fallback": result.is_fallback,
                    },
                }
            )

    # 4. Bill all successful pages in one short DB session
    async def bill() -> None:
        await asyncio.gather(*keeping, return_exceptions=True)
        if not billing_records:
            return
        async with create_session() as db:
            for record in billing_records:
                await record_usage(
                    user_id=user_id,
                    usage_type=UsageType.ocr_tokens,
                    amount=record["amount"],
                    db=db,
                    reference_id=content_hash,
                    description=record["description"],
                    details=record["details"],
                    commit=False,
                )
            await db.commit()

    try:
        # Nothing is awaited between two pages: a cancellation would lose those that came in meanwhile.
        async for result in extractor:
            if result.cancelled:
                logger.info(f"Page {result.page_idx + 1} was cancelled")
            elif result.page is None:
                failed_pages.append(result.page_idx)
                provider_out_of_credit |= result.error_status == 402
            else:
                keeping.append(asyncio.create_task(keep(result, result.page)))
    finally:
        await uninterrupted(bill())
    for kept in keeping:
        kept.result()

    # 5. Merge cached + fresh, sort by page index
    all_pages = {**cached_pages, **fresh_pages}
    sorted_pages = dict(sorted(all_pages.items()))

    return DocumentExtractionResult(
        pages=sorted_pages,
        extraction_method=config.slug,
        failed_pages=failed_pages,
        provider_out_of_credit=provider_out_of_credit,
    )


async def uninterrupted(work: Coroutine[None, None, None]) -> None:
    """Await work that a cancellation of the caller lets finish before it takes effect."""
    task = asyncio.ensure_future(work)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


def process_pages_to_document(
    pages: dict[int, ExtractedPage],
    transformer: DocumentTransformer,
) -> ProcessedDocument:
    """Transform extracted pages into structured document content."""
    page_markdowns = {idx: page.markdown for idx, page in pages.items()}
    deduped_markdowns = deduplicate_footnotes(page_markdowns)
    extracted_text = stitch_pages(deduped_markdowns)

    ast = parse_markdown(extracted_text)
    structured_doc = transformer.transform(ast)

    text_blocks = structured_doc.get_audio_blocks()
    soft_max = transformer.splitter.soft_max
    oversized = [(i, len(t)) for i, t in enumerate(text_blocks) if len(t) > soft_max]
    if oversized:
        logger.warning(
            "Blocks exceed soft_max ({max}): {blocks}",
            max=soft_max,
            blocks=", ".join(f"block[{i}]={n} chars" for i, n in oversized),
        )

    return ProcessedDocument(
        extracted_text=extracted_text,
        structured_content=structured_doc.model_dump_json(),
        audio_characters=sum(map(len, text_blocks)),
    )


_SENTENCE_END = re.compile(r"""[.!?:;]["'”’)\]*_]*$""")
# A page that ends or starts on one of these is not in the middle of a paragraph:
# heading, table, quote, image, footnote definition, fence, display math, list item.
_NOT_PROSE = re.compile(r"#{1,6}\s|\||>|!\[|\[\^[^\]]+\]:|```|\$\$|[-*+]\s|\d+[.)]\s| {4}")


def stitch_pages(pages: dict[int, str]) -> str:
    """Join pages, keyed by page index, into one document.

    A paragraph that runs over a page break is joined with a space: the page ends without
    sentence-ending punctuation and the page right after it starts with a lowercase letter.
    A word split by the break is put back together.
    Every other page starts a new paragraph.
    """
    ordered = [(idx, text.strip("\n")) for idx, text in sorted(pages.items()) if text.strip()]
    hyphenation = Hyphenation([[line for _, text in ordered for line in text.split("\n") if line.strip()]])
    parts = [text for _, text in ordered[:1]]
    for (previous_idx, previous), (idx, text) in pairwise(ordered):
        if idx != previous_idx + 1 or not _runs_on(previous, text):
            parts += ["\n\n", text]
            continue
        head, newline, last_line = parts[-1].rpartition("\n")
        whole = hyphenation.rejoin(last_line, text)
        if whole is None:
            parts += [" ", text]
        else:
            parts[-1] = head + newline + whole
            parts.append(text.lstrip()[len(text.split(maxsplit=1)[0]) :])
    return without_soft_hyphens("".join(parts))


_PAGE_NUMBER_LINE = re.compile(r"^\s*\d+\s*$", re.MULTILINE)
_INLINE_YAP_TAG = re.compile(r"</?yap-(?:show|speak)>")


def _runs_on(before: str, after: str) -> bool:
    last_paragraph = _INLINE_YAP_TAG.sub("", before.rstrip().rsplit("\n\n", 1)[-1]).rstrip()
    first_paragraph = _INLINE_YAP_TAG.sub("", after.split("\n\n", 1)[0])
    # On the free path a page can end in a figure's labels or in its number, alone or beside
    # a running foot, and start with a running head.
    is_running_head = len(first_paragraph) < 40 and _SENTENCE_END.search(first_paragraph.rstrip()) is None
    return (
        len(last_paragraph.split()) >= 4
        and _PAGE_NUMBER_LINE.search(last_paragraph) is None
        and first_paragraph[:1].islower()
        and not is_running_head
        and _SENTENCE_END.search(last_paragraph) is None
        and _NOT_PROSE.match(last_paragraph) is None
        and not last_paragraph.endswith(("```", "$$", "|", ">"))
    )


_FOOTNOTE_REF_PATTERN = re.compile(r"\[\^([^\]]+)\](?!:)")
_FOOTNOTE_DEF_PATTERN = re.compile(r"^\[\^([^\]]+)\]:", re.MULTILINE)


def deduplicate_footnotes(pages: dict[int, str]) -> dict[int, str]:
    """Deduplicate footnote labels across pages to prevent collisions."""
    if len(pages) <= 1:
        return pages

    page_def_labels: dict[int, set[str]] = {}
    for page_idx, markdown in pages.items():
        page_def_labels[page_idx] = set(_FOOTNOTE_DEF_PATTERN.findall(markdown))

    label_pages: dict[str, list[int]] = {}
    for page_idx, labels in page_def_labels.items():
        for label in labels:
            label_pages.setdefault(label, []).append(page_idx)

    colliding_labels = {label for label, pgs in label_pages.items() if len(pgs) > 1}
    if not colliding_labels:
        return pages

    result: dict[int, str] = {}
    for page_idx, markdown in pages.items():
        to_rename = page_def_labels.get(page_idx, set()) & colliding_labels
        if not to_rename:
            result[page_idx] = markdown
            continue

        renamed = markdown
        for label in to_rename:
            new_label = f"p{page_idx}-{label}"
            renamed = re.sub(
                rf"\[\^{re.escape(label)}\](?!:)",
                f"[^{new_label}]",
                renamed,
            )
            renamed = re.sub(
                rf"^\[\^{re.escape(label)}\]:",
                f"[^{new_label}]:",
                renamed,
                flags=re.MULTILINE,
            )
        result[page_idx] = renamed

    return result
