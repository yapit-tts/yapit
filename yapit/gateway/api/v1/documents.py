import asyncio
import datetime as dt
import hashlib
import json
import re
import time
from collections.abc import Sequence
from datetime import datetime
from email.message import EmailMessage
from html import escape as html_escape
from html import unescape as html_unescape
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4
from xml.etree import ElementTree as ET

import httpx
import pymupdf
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse
from loguru import logger
from pydantic import BaseModel, Field, HttpUrl, StringConstraints, UrlConstraints, ValidationError
from sqlmodel import col, func, select, update
from sqlmodel.ext.asyncio.session import AsyncSession

from yapit.contracts import (
    MAX_CONCURRENT_EXTRACTIONS,
    MAX_DOCUMENT_PAGES,
    MAX_DOCUMENT_TITLE_LENGTH,
    MAX_DOCUMENT_URL_LENGTH,
    MAX_EXTRACTION_PROMPT_LENGTH,
    MAX_STORAGE_FREE,
    MAX_STORAGE_GUEST,
    MAX_STORAGE_PAID,
    RATELIMIT_EXTRACTION,
)
from yapit.gateway.auth import User, authenticate
from yapit.gateway.cache import Cache
from yapit.gateway.constants import SUPPORTED_WEB_MIME_TYPES, estimate_duration_ms
from yapit.gateway.db import create_session
from yapit.gateway.deps import (
    AiExtractorConfigDep,
    AiExtractorDep,
    AuthenticatedUser,
    CurrentDoc,
    DbSession,
    DocumentCache,
    DocumentTransformerDep,
    ExtractionCache,
    ImageStorageDep,
    OptionalUser,
    RedisClient,
    SettingsDep,
)
from yapit.gateway.document.batch import (
    BatchJobInfo,
    BatchJobStatus,
    get_batch_job,
    save_batch_job,
    submit_batch_job,
    update_batch_job,
)
from yapit.gateway.document.batch_poller import document_from_batch
from yapit.gateway.document.defuddle_client import extract_html, extract_page, fetch_link
from yapit.gateway.document.http import resolve_relative_urls
from yapit.gateway.document.orchestration import (
    check_extraction_cache,
    process_pages_to_document,
    process_with_billing,
    uninterrupted,
)
from yapit.gateway.document.pdf import PER_PAGE_TOLERANCE, estimate_document_tokens
from yapit.gateway.document.processors import epub
from yapit.gateway.document.processors import free_pdf as pdf
from yapit.gateway.document.types import (
    BatchExtractor,
    CachedDocument,
    DocumentExtractionResult,
    ExtractedPage,
    ProcessorConfig,
    cpu_executor,
)
from yapit.gateway.document.website import readable_markdown
from yapit.gateway.domain_models import Document, DocumentMetadata, UsageType, UserPreferences, UserSubscription
from yapit.gateway.exceptions import APIError, ResourceNotFoundError, UsageLimitExceededError
from yapit.gateway.metrics import log_error, log_event
from yapit.gateway.rate_limit import limiter
from yapit.gateway.reservations import create_reservation, release_reservation
from yapit.gateway.storage import ImageStorage
from yapit.gateway.usage import check_usage_limit, get_available_usage


def _hash_prompt(prompt: str) -> str:
    return hashlib.sha256(prompt.encode()).hexdigest()[:16]


router = APIRouter(prefix="/v1/documents", tags=["Documents"], dependencies=[Depends(authenticate)])
public_router = APIRouter(prefix="/v1/documents", tags=["Documents"])

_ARXIV_PATTERNS = [
    re.compile(r"(?:www\.)?arxiv\.org/(?:abs|pdf|html)/([\d.]+v?\d*)"),
    re.compile(r"(?:www\.)?alphaxiv\.org/(?:abs|pdf)/([\d.]+v?\d*)"),
    re.compile(r"ar5iv\.labs\.google\.com/abs/([\d.]+v?\d*)"),
]


def _detect_arxiv_id(url: str) -> str | None:
    """Extract arXiv paper ID from URL, or None."""
    for pattern in _ARXIV_PATTERNS:
        if match := pattern.search(url):
            return match.group(1)
    return None


def _parse_arxiv_title(xml: str) -> str | None:
    """Extract paper title from arxiv Atom API response."""
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(xml)
    entry = root.find("atom:entry", ns)
    if entry is not None:
        title_el = entry.find("atom:title", ns)
        if title_el is not None and title_el.text:
            return title_el.text.strip()
    return None


def arxiv_transport() -> httpx.AsyncBaseTransport | None:
    """What requests to the arXiv API go through; None is httpx's own transport."""
    return None


ArxivTransport = Annotated[httpx.AsyncBaseTransport | None, Depends(arxiv_transport)]


async def _fetch_arxiv_title(arxiv_id: str, transport: httpx.AsyncBaseTransport | None, retries: int = 2) -> str | None:
    """Fetch paper title from the arxiv Atom API. Returns None on failure."""
    for attempt in range(1, retries + 1):
        try:
            async with httpx.AsyncClient(timeout=3, transport=transport) as client:
                resp = await client.get(f"https://export.arxiv.org/api/query?id_list={arxiv_id}")
                resp.raise_for_status()
            return _parse_arxiv_title(resp.text)
        except Exception as e:
            logger.warning("Failed to fetch arxiv title", arxiv_id=arxiv_id, attempt=attempt, error=str(e))
            if attempt < retries:
                await asyncio.sleep(1)
    return None


async def _fetch_arxiv_html(arxiv_id: str, max_size: int) -> tuple[str, str] | None:
    """The paper's HTML version, its relative URLs resolved, and its extraction method; None where arXiv has none
    to give.
    """
    try:
        fetched = await fetch_link(f"https://arxiv.org/html/{arxiv_id}", max_size)
        markdown, _, method = await extract_page(fetched.content, fetched.site)
    except HTTPException as e:
        logger.info(f"arXiv HTML for {arxiv_id} not extracted: {e.detail}")
        return None
    if not markdown.strip():
        return None
    return resolve_relative_urls(markdown, fetched.site.url), method


_extractions: set[asyncio.Task] = set()
"""What only this process is working on: documents being extracted, and batches that are not with Gemini yet."""


class FormatInfo(BaseModel):
    free: bool
    ai: bool
    has_pages: bool
    batch: bool


class SupportedFormatsResponse(BaseModel):
    formats: dict[str, FormatInfo]
    accept: str


# For the <input accept=""> attribute — browsers need both MIME types and extensions
MIME_EXTENSIONS: dict[str, list[str]] = {
    "application/pdf": [".pdf"],
    "application/epub+zip": [".epub"],
    "text/html": [".html", ".htm"],
    "text/plain": [".txt"],
    "text/markdown": [".md", ".markdown"],
    "text/x-markdown": [".md", ".markdown"],
    "image/png": [".png"],
    "image/jpeg": [".jpg", ".jpeg"],
    "image/webp": [".webp"],
    "image/gif": [".gif"],
    "image/bmp": [".bmp"],
    "image/tiff": [".tiff", ".tif"],
}


@public_router.get("/supported-formats")
async def get_supported_formats(ai_config: AiExtractorConfigDep) -> SupportedFormatsResponse:
    formats: dict[str, FormatInfo] = {
        "application/pdf": FormatInfo(
            free=True, ai=bool(ai_config), has_pages=True, batch=bool(ai_config and ai_config.supports_batch)
        ),
        "application/epub+zip": FormatInfo(free=True, ai=False, has_pages=False, batch=False),
        "text/html": FormatInfo(free=True, ai=False, has_pages=False, batch=False),
        "text/plain": FormatInfo(free=True, ai=False, has_pages=False, batch=False),
        "text/markdown": FormatInfo(free=True, ai=False, has_pages=False, batch=False),
        "text/x-markdown": FormatInfo(free=True, ai=False, has_pages=False, batch=False),
    }
    if ai_config:
        for mime_type in ai_config.supported_mime_types:
            if mime_type not in formats:
                formats[mime_type] = FormatInfo(free=False, ai=True, has_pages=False, batch=False)

    all_mimes = sorted(formats)
    all_exts = sorted({ext for m in formats for ext in MIME_EXTENSIONS.get(m, [])})
    return SupportedFormatsResponse(formats=formats, accept=",".join(all_mimes + all_exts))


def _format_size(bytes_: int) -> str:
    """Format bytes as human-readable string."""
    if bytes_ >= 1024 * 1024:
        return f"{bytes_ / (1024 * 1024):.1f}MB"
    if bytes_ >= 1024:
        return f"{bytes_ / 1024:.1f}KB"
    return f"{bytes_}B"


async def check_storage_limit(user_id: str, is_anonymous: bool, db: DbSession) -> None:
    """Check if user has storage capacity. Raises HTTPException if at limit."""
    if is_anonymous:
        limit = MAX_STORAGE_GUEST
    else:
        result = await db.exec(select(UserSubscription).where(UserSubscription.user_id == user_id))
        subscription = result.first()
        limit = MAX_STORAGE_PAID if subscription and subscription.ever_paid else MAX_STORAGE_FREE

    # Sum of original_text + structured_content for all user's documents
    usage_result = await db.exec(
        select(
            func.coalesce(func.sum(func.length(Document.original_text)), 0)
            + func.coalesce(func.sum(func.length(Document.structured_content)), 0)
        ).where(Document.user_id == user_id)
    )
    usage = usage_result.one()

    if usage >= limit:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "STORAGE_LIMIT_EXCEEDED",
                "message": f"Storage limit reached ({_format_size(usage)} / {_format_size(limit)}).",
            },
        )


DocumentSourceUrl = Annotated[HttpUrl, UrlConstraints(max_length=MAX_DOCUMENT_URL_LENGTH)]
"""A URL a document can be fetched from. Capped to what DocumentMetadata.url stores:
a URL clipped to fit would no longer resolve, so an over-long one is rejected here."""


class DocumentPrepareRequest(BaseModel):
    url: DocumentSourceUrl
    extraction_prompt: str | None = Field(None, max_length=MAX_EXTRACTION_PROMPT_LENGTH)


class DocumentPrepareResponse(BaseModel):
    """Response with document metadata for preparation.

    Args:
        hash: Cache key for the prepared document — over the URL for urls, over the content and source URL for uploads
        content_hash: SHA256 hash of actual content (for extraction progress tracking)
        endpoint: Which API endpoint the client should use to create the document
        uncached_pages: Page numbers without AI extraction cache for the supplied extraction_prompt
            (empty if AI extractor not configured/supported for this content type)
    """

    hash: str
    content_hash: str
    metadata: DocumentMetadata
    endpoint: Literal["text", "website", "document"]
    uncached_pages: set[int]


class BaseDocumentCreateRequest(BaseModel):
    """Base request for document creation.

    Args:
        title (str | None): Optional title for the document.
    """

    title: str | None = Field(None, max_length=MAX_DOCUMENT_TITLE_LENGTH)


class TextDocumentCreateRequest(BaseDocumentCreateRequest):
    """Create document from direct text input."""

    content: Annotated[str, StringConstraints(min_length=1, max_length=500_000, strip_whitespace=True)]


class BasePreparedDocumentCreateRequest(BaseDocumentCreateRequest):
    """Base request for creating a document from actual documents that need to obtain a hash from the prepare endpoint first.

    Args:
        hash (str): Unique hash of the prepared document.
    """

    hash: str


class DocumentCreateRequest(BasePreparedDocumentCreateRequest):
    """Create a document from a standard document or image file.

    Args:
        pages: List of page indices to process (0-indexed). None = all pages.
        ai_transform: Use AI-powered extraction (requires subscription). False = free extraction.
        batch_mode: Submit as batch job (50% cheaper, async). Only valid for a PDF, with ai_transform=True.
        extraction_prompt: Per-request override for the AI extraction prompt. Falls back
            to the user's stored preference, then the server default. Requires ai_transform=true.
    """

    pages: list[int] | None = Field(None, max_length=MAX_DOCUMENT_PAGES)
    ai_transform: bool = False
    batch_mode: bool = False
    extraction_prompt: str | None = Field(None, max_length=MAX_EXTRACTION_PROMPT_LENGTH)


class WebsiteDocumentCreateRequest(BasePreparedDocumentCreateRequest):
    """Create document from a live website."""


class DocumentCreateResponse(BaseModel):
    """Response after document creation."""

    id: UUID
    title: str | None
    failed_pages: list[int] = []  # Pages that failed extraction (0-indexed)


class ExtractionAcceptedResponse(BaseModel):
    """Response when extraction is accepted for background processing."""

    extraction_id: str
    total_pages: int


class BatchSubmittedResponse(BaseModel):
    """Response after batch job submission."""

    content_hash: str
    total_pages: int
    submitted_at: str
    prompt_hash: str | None = None


class ExtractionStatusResponse(BaseModel):
    """Progress of an ongoing extraction."""

    total_pages: int
    completed_pages: list[int]
    status: Literal["processing", "complete", "not_found"]
    document_id: UUID | None = None
    error: str | None = None
    failed_pages: list[int] = []


class BatchStatusResponse(BaseModel):
    """Status of a batch extraction job."""

    status: str  # PENDING, RUNNING, SUCCEEDED, FAILED, EXPIRED
    submitted_at: str
    total_pages: int
    document_id: UUID | None = None
    error: str | None = None


class ExtractionStatusRequest(BaseModel):
    extraction_id: str


class AcceptedExtraction(BaseModel):
    """What a status poll needs to know about an extraction, kept from when it was accepted."""

    content_hash: str
    total_pages: int
    pages: list[int] | None
    ai_transform: bool
    prompt_hash: str | None

    @property
    def requested_pages(self) -> list[int]:
        return self.pages or list(range(self.total_pages))


@router.post("/extraction/status", response_model=ExtractionStatusResponse)
async def get_extraction_status(
    req: ExtractionStatusRequest,
    extraction_cache: ExtractionCache,
    ai_extractor_config: AiExtractorConfigDep,
    redis: RedisClient,
) -> ExtractionStatusResponse:
    """Get progress of an ongoing document extraction.

    Checks two sources:
    1. Redis async extraction result (document_id or error when done)
    2. Per-page extraction cache (progress tracking)
    """
    raw_accepted, raw_result = await redis.mget(
        _accepted_extraction_key(req.extraction_id), _async_extraction_key(req.extraction_id)
    )
    if raw_accepted is None:
        raise ResourceNotFoundError("Extraction", req.extraction_id)
    accepted = AcceptedExtraction.model_validate_json(raw_accepted)
    requested = accepted.requested_pages

    if raw_result:
        result = json.loads(raw_result)
        if "error" in result:
            return ExtractionStatusResponse(
                total_pages=len(requested),
                completed_pages=[],
                status="complete",
                error=result["error"],
            )
        return ExtractionStatusResponse(
            total_pages=len(requested),
            completed_pages=list(range(len(requested))),
            status="complete",
            document_id=result["document_id"],
            failed_pages=result.get("failed_pages", []),
        )

    # Check per-page extraction cache for progress (only AI extraction is cached)
    config = ai_extractor_config if (accepted.ai_transform and ai_extractor_config) else None
    if not config or not config.extraction_cache_prefix:
        return ExtractionStatusResponse(total_pages=len(requested), completed_pages=[], status="processing")

    keys = [config.extraction_cache_key(accepted.content_hash, idx, accepted.prompt_hash) for idx in requested]
    cached_keys = await extraction_cache.batch_exists(keys)
    completed = [idx for idx, key in zip(requested, keys) if key in cached_keys]

    return ExtractionStatusResponse(
        total_pages=len(requested),
        completed_pages=completed,
        status="processing",
    )


class CancelExtractionRequest(BaseModel):
    extraction_id: str


class CancelExtractionResponse(BaseModel):
    status: Literal["cancelled", "not_found"]


@router.post("/extraction/cancel", response_model=CancelExtractionResponse)
async def cancel_extraction(
    req: CancelExtractionRequest,
    redis: RedisClient,
) -> CancelExtractionResponse:
    """Cancel an ongoing document extraction.

    Sets a Redis flag that gemini.py checks before processing each page.
    Pages already in-flight will complete, but pending pages will be skipped.
    """
    cancel_key = f"extraction:cancel:{req.extraction_id}"
    await redis.set(cancel_key, "1", ex=300)
    logger.info(f"Extraction cancel requested for {req.extraction_id}")
    return CancelExtractionResponse(status="cancelled")


@router.get("/batch/{content_hash}/status", response_model=BatchStatusResponse)
async def get_batch_status(
    content_hash: str,
    redis: RedisClient,
    user: AuthenticatedUser,
) -> BatchStatusResponse:
    """Get status of a batch extraction job."""
    job = await get_batch_job(redis, user.id, content_hash)
    if not job:
        raise ResourceNotFoundError("BatchJob", content_hash)

    return BatchStatusResponse(
        status=job.status.value,
        submitted_at=job.submitted_at,
        total_pages=job.total_pages,
        document_id=UUID(job.document_id) if job.document_id else None,
        error=job.error,
    )


@router.post("/prepare", response_model=DocumentPrepareResponse)
@limiter.limit("10/minute")
async def prepare_document(
    request: Request,
    body: DocumentPrepareRequest,
    file_cache: DocumentCache,
    extraction_cache: ExtractionCache,
    settings: SettingsDep,
    ai_extractor_config: AiExtractorConfigDep,
    arxiv: ArxivTransport,
) -> DocumentPrepareResponse:
    """Prepare a document from URL for creation."""
    url = str(body.url)
    prompt_hash = _hash_prompt(body.extraction_prompt) if body.extraction_prompt else None

    arxiv_id = _detect_arxiv_id(url)
    if arxiv_id:
        url = f"https://arxiv.org/pdf/{arxiv_id}"

    url_hash = hashlib.sha256(url.encode()).hexdigest()

    cached_data = await file_cache.retrieve_data(url_hash, max_age_s=settings.link_max_age_s)
    if cached_data:
        cached_doc = CachedDocument.model_validate_json(cached_data)
        await log_event(
            "document_cache_hit",
            data={"cache_type": "url", "content_type": cached_doc.metadata.content_type},
        )
        endpoint = _get_endpoint_type_from_content_type(cached_doc.metadata.content_type)
        # Compute content_hash for extraction cache lookup
        content_hash = hashlib.sha256(cached_doc.content).hexdigest() if cached_doc.content else url_hash
        uncached_pages = await _get_uncached_pages(
            content_hash,
            cached_doc.metadata.total_pages,
            cached_doc.metadata.content_type,
            extraction_cache,
            ai_extractor_config,
            prompt_hash,
        )
        return DocumentPrepareResponse(
            hash=url_hash,
            content_hash=content_hash,
            metadata=cached_doc.metadata,
            endpoint=endpoint,
            uncached_pages=uncached_pages,
        )

    fetched = await fetch_link(url, settings.document_max_download_size)
    content, content_type = fetched.content, fetched.content_type
    if not content:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="The linked file is empty")

    page_count, title = await asyncio.to_thread(_extract_document_info, content, content_type)
    if arxiv_id:
        title = await _fetch_arxiv_title(arxiv_id, arxiv) or title
    metadata = DocumentMetadata(
        content_type=content_type,
        total_pages=page_count,
        title=title,
        url=url,
        file_name=Path(HttpUrl(url).path or "/").name or None,
        file_size=len(content),
    )

    endpoint = _get_endpoint_type_from_content_type(content_type)
    cached_doc = CachedDocument(content=content, metadata=metadata, site_response=fetched.site)
    await file_cache.store(url_hash, cached_doc.model_dump_json().encode())

    content_hash = hashlib.sha256(content).hexdigest()
    uncached_pages = await _get_uncached_pages(
        content_hash, metadata.total_pages, content_type, extraction_cache, ai_extractor_config, prompt_hash
    )
    return DocumentPrepareResponse(
        hash=url_hash, content_hash=content_hash, metadata=metadata, endpoint=endpoint, uncached_pages=uncached_pages
    )


@router.post("/prepare/upload", response_model=DocumentPrepareResponse)
@limiter.limit("10/minute")
async def prepare_document_upload(
    request: Request,
    file: UploadFile,
    file_cache: DocumentCache,
    extraction_cache: ExtractionCache,
    ai_extractor_config: AiExtractorConfigDep,
    extraction_prompt: Annotated[str | None, Form(max_length=MAX_EXTRACTION_PROMPT_LENGTH)] = None,
    source_url: Annotated[DocumentSourceUrl | None, Form()] = None,
) -> DocumentPrepareResponse:
    """Prepare a document from file upload."""
    t0 = time.monotonic()
    content = await file.read()
    if not content:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Empty file")

    prompt_hash = _hash_prompt(extraction_prompt) if extraction_prompt else None
    source = str(source_url) if source_url else None
    content_hash = hashlib.sha256(content).hexdigest()
    # The same bytes from two sources are two documents.
    cache_key = f"upload:{hashlib.sha256(f'{content_hash}:{source}'.encode()).hexdigest()}"
    cached_data = await file_cache.retrieve_data(cache_key)
    if cached_data:
        cached_doc = CachedDocument.model_validate_json(cached_data)
        await log_event(
            "document_cache_hit",
            data={"cache_type": "upload", "content_type": cached_doc.metadata.content_type},
        )
        uncached_pages = await _get_uncached_pages(
            content_hash,
            cached_doc.metadata.total_pages,
            cached_doc.metadata.content_type,
            extraction_cache,
            ai_extractor_config,
            prompt_hash,
        )
        logger.info(f"prepare/upload cache hit in {time.monotonic() - t0:.2f}s")
        return DocumentPrepareResponse(
            hash=cache_key,
            content_hash=content_hash,
            metadata=cached_doc.metadata,
            endpoint=_get_endpoint_type_from_content_type(cached_doc.metadata.content_type),
            uncached_pages=uncached_pages,
        )

    content_type = (file.content_type or "application/octet-stream").lower()
    if content_type in ("application/octet-stream", "application/zip"):
        from yapit.gateway.document.http import sniff_content_type

        content_type = sniff_content_type(content) or content_type
    if content_type == "application/octet-stream" and file.filename and file.filename.lower().endswith(".epub"):
        logger.warning("EPUB detected by extension only (sniffing failed), filename={name}", name=file.filename)
        content_type = "application/epub+zip"

    total_pages, title = await asyncio.to_thread(_extract_document_info, content, content_type)
    metadata = DocumentMetadata(
        content_type=content_type,
        total_pages=total_pages,
        title=title,
        url=source,
        file_name=file.filename,
        file_size=len(content),
    )

    cached_doc = CachedDocument(metadata=metadata, content=content, content_from_client=True)
    await file_cache.store(cache_key, cached_doc.model_dump_json().encode())

    uncached_pages = await _get_uncached_pages(
        content_hash, metadata.total_pages, content_type, extraction_cache, ai_extractor_config, prompt_hash
    )
    logger.info(f"prepare/upload in {time.monotonic() - t0:.2f}s")
    endpoint = _get_endpoint_type_from_content_type(content_type)
    return DocumentPrepareResponse(
        hash=cache_key, content_hash=content_hash, metadata=metadata, endpoint=endpoint, uncached_pages=uncached_pages
    )


@router.post("/text", response_model=DocumentCreateResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit("10/minute;1000/month")
async def create_text_document(
    request: Request,
    req: TextDocumentCreateRequest,
    db: DbSession,
    transformer: DocumentTransformerDep,
    user: AuthenticatedUser,
) -> DocumentCreateResponse:
    """Create a document from direct text input."""
    await check_storage_limit(user.id, user.is_anonymous, db)
    prefs = await db.get(UserPreferences, user.id)

    processed = await asyncio.get_running_loop().run_in_executor(
        cpu_executor,
        process_pages_to_document,
        {0: ExtractedPage(markdown=req.content, images=[])},
        transformer,
    )

    doc = Document.from_content(
        user_id=user.id,
        title=req.title,
        original_text=processed.extracted_text,
        structured_content=processed.structured_content,
        audio_characters=processed.audio_characters,
        metadata=DocumentMetadata(
            content_type="text/plain",
            total_pages=1,
            title=None,
            url=None,
            file_name=None,
            file_size=len(req.content.encode("utf-8")),
        ),
        extraction_method=None,
        is_public=prefs.default_documents_public if prefs else False,
    )
    db.add(doc)
    await db.commit()
    return DocumentCreateResponse(id=doc.id, title=doc.title)


@router.post("/website", response_model=DocumentCreateResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit("5/minute;1000/month")
async def create_website_document(
    request: Request,
    req: WebsiteDocumentCreateRequest,
    db: DbSession,
    file_cache: DocumentCache,
    transformer: DocumentTransformerDep,
    user: AuthenticatedUser,
) -> DocumentCreateResponse:
    """Create a document from a live website."""
    await check_storage_limit(user.id, user.is_anonymous, db)
    prefs = await db.get(UserPreferences, user.id)
    cached_data = await file_cache.retrieve_data(req.hash)
    if not cached_data:
        raise ResourceNotFoundError(
            CachedDocument.__name__,
            req.hash,
            message=f"Document with hash {req.hash!r} not found in cache. Have you called /prepare?",
        )
    cached_doc = CachedDocument.model_validate_json(cached_data)
    if _get_endpoint_type_from_content_type(cached_doc.metadata.content_type) != "website":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="This endpoint is for websites only. Use /document for files.",
        )
    assert cached_doc.content, "both prepare endpoints refuse an empty file"

    t0 = time.monotonic()
    if site := cached_doc.site_response:
        url = site.url
        markdown, defuddle_title, defuddle_method = await extract_page(cached_doc.content, site)
    else:
        url = cached_doc.metadata.url
        html = cached_doc.content.decode("utf-8", errors="ignore")
        markdown, defuddle_title, defuddle_method = await extract_html(html, url)
    markdown = readable_markdown(markdown, url)

    processed = await asyncio.get_running_loop().run_in_executor(
        cpu_executor,
        process_pages_to_document,
        {0: ExtractedPage(markdown=markdown, images=[])},
        transformer,
    )

    duration_ms = int((time.monotonic() - t0) * 1000)
    await log_event(
        "document_extraction_complete",
        processor_slug=f"defuddle:{defuddle_method}",
        duration_ms=duration_ms,
        user_id=user.id,
        data={"content_type": "text/html", "chars": len(markdown), "images": 0, "pages": 1},
    )

    doc = Document.from_content(
        user_id=user.id,
        title=defuddle_title
        or cached_doc.metadata.title
        or req.title
        or (Path(cached_doc.metadata.file_name).stem if cached_doc.metadata.file_name else None),
        original_text=processed.extracted_text,
        structured_content=processed.structured_content,
        audio_characters=processed.audio_characters,
        metadata=cached_doc.metadata,
        extraction_method="defuddle",
        is_public=prefs.default_documents_public if prefs else False,
    )
    db.add(doc)
    await db.commit()
    return DocumentCreateResponse(id=doc.id, title=doc.title)


async def _billing_precheck(
    config: ProcessorConfig,
    content: bytes,
    content_type: str,
    content_hash: str,
    user_id: str,
    pages: list[int] | None,
    db: DbSession,
    billing_enabled: bool,
    redis: RedisClient,
) -> None:
    """Estimate tokens, check usage limit, create reservation."""
    # The estimate opens every page; skip it when no balance could pass the check.
    available, current = await get_available_usage(
        user_id, UsageType.ocr_tokens, db, billing_enabled=billing_enabled, redis=redis
    )
    if available == 0:
        raise UsageLimitExceededError(
            usage_type=UsageType.ocr_tokens,
            limit=0,
            current=current,
            requested=0,
            message="Out of OCR tokens — you have 0 available.",
        )

    estimate = await asyncio.get_running_loop().run_in_executor(
        cpu_executor, estimate_document_tokens, content, content_type, config.output_token_multiplier, pages
    )
    tolerance = PER_PAGE_TOLERANCE * estimate.num_pages
    amount_to_check = max(0, estimate.total_tokens - tolerance)

    await log_event(
        "extraction_estimate",
        processor_slug=config.slug,
        user_id=user_id,
        data={
            "content_hash": content_hash,
            "num_pages": estimate.num_pages,
            "text_pages": estimate.text_pages,
            "raster_pages": estimate.raster_pages,
            "total_text_chars": estimate.total_text_chars,
            "estimated_tokens": estimate.total_tokens,
            "tolerance": tolerance,
            "amount_checked": amount_to_check,
        },
    )

    await check_usage_limit(
        user_id,
        UsageType.ocr_tokens,
        amount_to_check,
        db,
        billing_enabled=billing_enabled,
        redis=redis,
    )
    await create_reservation(redis, user_id, content_hash, estimate.total_tokens)


async def _submit_batch_extraction(
    content: bytes,
    content_type: str,
    content_hash: str,
    total_pages: int,
    file_size: int,
    title: str | None,
    pages: list[int] | None,
    user_id: str,
    is_public: bool,
    db: DbSession,
    billing_enabled: bool,
    transformer: DocumentTransformerDep,
    ai_extractor_config: AiExtractorConfigDep,
    ai_extractor: AiExtractorDep,
    redis: RedisClient,
    extraction_cache: ExtractionCache,
    image_storage: ImageStorageDep,
    extraction_prompt: str | None = None,
) -> BatchSubmittedResponse:
    """Submit document for batch extraction.

    Checks the extraction cache first — only uncached pages are sent to the batch backend.
    If all pages are cached, creates the document immediately.
    """
    assert ai_extractor_config is not None, "batch_mode requires a config that supports it"
    assert isinstance(ai_extractor, BatchExtractor), "batch_mode requires a BatchExtractor"

    pages_requested = list(range(total_pages)) if pages is None else pages
    submitted_at = datetime.now(tz=dt.UTC).isoformat()

    prompt_hash = _hash_prompt(extraction_prompt) if extraction_prompt else None

    cached_pages, uncached_pages = await check_extraction_cache(
        ai_extractor_config, content_hash, set(pages_requested), extraction_cache, image_storage, user_id, prompt_hash
    )

    if not uncached_pages:
        # All pages cached — create document immediately, no batch job needed
        job_info = BatchJobInfo(
            user_id=user_id,
            content_hash=content_hash,
            total_pages=len(pages_requested),
            submitted_at=submitted_at,
            status=BatchJobStatus.SUCCEEDED,
            title=title,
            content_type=content_type,
            file_size=file_size,
            is_public=is_public,
            pages_requested=pages_requested,
            pages_submitted=[],
            figure_urls_by_page={},
        )
        doc = await document_from_batch(job_info, cached_pages, transformer)
        db.add(doc)
        await db.commit()
        job_info.document_id = str(doc.id)
        await save_batch_job(redis, job_info)
        return BatchSubmittedResponse(
            content_hash=content_hash,
            total_pages=len(pages_requested),
            submitted_at=submitted_at,
            prompt_hash=prompt_hash,
        )

    uncached_list = sorted(uncached_pages)
    if cached_pages:
        logger.info(
            f"Batch cache: {len(cached_pages)} cached, {len(uncached_list)} uncached "
            f"(of {len(pages_requested)} requested)"
        )

    await _billing_precheck(
        config=ai_extractor_config,
        content=content,
        content_type=content_type,
        content_hash=content_hash,
        user_id=user_id,
        pages=uncached_list,
        db=db,
        billing_enabled=billing_enabled,
        redis=redis,
    )

    job_info = BatchJobInfo(
        user_id=user_id,
        content_hash=content_hash,
        total_pages=len(pages_requested),
        submitted_at=submitted_at,
        status=BatchJobStatus.PREPARING,
        title=title,
        content_type=content_type,
        file_size=file_size,
        is_public=is_public,
        pages_requested=pages_requested,
        pages_submitted=uncached_list,
        figure_urls_by_page={},
    )
    await save_batch_job(redis, job_info)

    task = asyncio.create_task(
        _prepare_and_submit_batch(
            job=job_info,
            content=content,
            pages=uncached_list,
            ai_extractor=ai_extractor,
            redis=redis,
            extraction_prompt=extraction_prompt,
        )
    )
    _extractions.add(task)
    task.add_done_callback(_extractions.discard)

    return BatchSubmittedResponse(
        content_hash=content_hash,
        total_pages=len(pages_requested),
        submitted_at=submitted_at,
        prompt_hash=prompt_hash,
    )


async def _prepare_and_submit_batch(
    job: BatchJobInfo,
    content: bytes,
    pages: list[int],
    ai_extractor: AiExtractorDep,
    redis: RedisClient,
    extraction_prompt: str | None = None,
) -> None:
    """Background task: run YOLO detection + submit batch."""
    assert isinstance(ai_extractor, BatchExtractor)
    try:
        try:
            batch_requests, figure_urls_by_page = await ai_extractor.prepare_for_batch(
                content,
                job.content_hash,
                pages,
                prompt_override=extraction_prompt,
            )

            await submit_batch_job(
                client=ai_extractor.client,
                redis=redis,
                user_id=job.user_id,
                content_hash=job.content_hash,
                model=ai_extractor.model,
                page_requests=batch_requests,
                title=job.title,
                content_type=job.content_type,
                file_size=job.file_size,
                is_public=job.is_public,
                pages_requested=job.pages_requested,
                pages_submitted=pages,
                figure_urls_by_page=figure_urls_by_page,
                prompt_hash=_hash_prompt(extraction_prompt) if extraction_prompt else None,
            )
        except Exception as e:
            logger.exception(f"Batch preparation failed for {job.content_hash}")
            await log_error(f"Batch preparation failed: {e}", content_hash=job.content_hash, user_id=job.user_id)
            out_of_credit = await ai_extractor.provider_failed(e) == 402
            job.status = BatchJobStatus.FAILED
            job.error = AI_OUT_OF_CREDIT_MESSAGE if out_of_credit else "Batch preparation failed. Please try again."
            await update_batch_job(redis, job)
    except asyncio.CancelledError:
        logger.warning(f"Batch preparation for {job.content_hash} cut off by shutdown")
        job.status = BatchJobStatus.FAILED
        job.error = "The server restarted while preparing your document. Please try again."
        await update_batch_job(redis, job)
        raise


async def finish_extractions(deadline_s: float) -> None:
    """Wait for the extractions under way; those not done by the deadline end with an error for their reader."""
    if not _extractions:
        return
    logger.info(f"Waiting for {len(_extractions)} extractions")
    _, unfinished = await asyncio.wait(_extractions, timeout=deadline_s)
    if unfinished:
        logger.warning(f"Cutting off {len(unfinished)} extractions")
    for task in unfinished:
        task.cancel()
    await asyncio.gather(*unfinished, return_exceptions=True)


ASYNC_EXTRACTION_RESULT_TTL = 3600
# Outlives the longest extraction plus its result's TTL.
ACCEPTED_EXTRACTION_TTL = 24 * 3600
AI_OUT_OF_CREDIT_MESSAGE = (
    "AI Transform is unavailable right now. Turn it off to import the document without it, or try again later."
)


def _async_extraction_key(extraction_id: str) -> str:
    return f"async_extraction:{extraction_id}"


def _accepted_extraction_key(extraction_id: str) -> str:
    return f"accepted_extraction:{extraction_id}"


async def _run_extraction(
    extraction_id: str,
    content: bytes,
    content_type: str,
    content_hash: str,
    total_pages: int,
    file_size: int,
    ai_transform: bool,
    arxiv_id: str | None,
    title: str | None,
    pages: list[int] | None,
    user_id: str,
    is_public: bool,
    metadata: DocumentMetadata,
    transformer: DocumentTransformerDep,
    extraction_cache: ExtractionCache,
    image_storage: ImageStorageDep,
    ai_extractor_config: AiExtractorConfigDep,
    ai_extractor: AiExtractorDep,
    redis: RedisClient,
    ratelimit_key: str,
    max_download_size: int,
    extraction_prompt: str | None = None,
    cached_pages: dict[int, ExtractedPage] | None = None,
) -> None:
    """Background task: extract document, create in DB, store result in Redis."""
    ext_log = logger.bind(extraction_id=extraction_id, user_id=user_id, content_hash=content_hash)
    result_key = _async_extraction_key(extraction_id)

    cancel_key = f"extraction:cancel:{extraction_id}"

    method = "ai" if ai_transform else "arxiv" if arxiv_id else "free"
    ext_log.info(f"Extraction starting: {method}, {total_pages} pages")

    processor_slug = "unknown"
    t0 = time.monotonic()
    try:
        if arxiv_id and not ai_transform:
            arxiv_html = await _fetch_arxiv_html(arxiv_id, max_download_size)
            if arxiv_html:
                markdown, defuddle_method = arxiv_html
                extraction_result = DocumentExtractionResult(
                    pages={0: ExtractedPage(markdown=markdown, images=[])},
                    extraction_method="defuddle",
                )
                processor_slug = f"defuddle:{defuddle_method}"
            else:
                ext_log.info(f"No HTML version for {arxiv_id}, falling back to pymupdf")
                extraction_result = await process_with_billing(
                    config=pdf.config,
                    extractor=pdf.extract(content, pages),
                    user_id=user_id,
                    content_type=content_type,
                    content_hash=content_hash,
                    total_pages=total_pages,
                    extraction_cache=extraction_cache,
                    file_size=file_size,
                    pages=pages,
                )
                processor_slug = "pymupdf"
        elif content_type == "application/epub+zip" and not ai_transform:
            extraction_result = await process_with_billing(
                config=epub.config,
                extractor=epub.extract(content, pages, image_storage, content_hash),
                user_id=user_id,
                content_type=content_type,
                content_hash=content_hash,
                total_pages=total_pages,
                extraction_cache=extraction_cache,
                file_size=file_size,
                pages=pages,
            )
            processor_slug = "epub"
        elif content_type.startswith("text/") and not ai_transform:
            extraction_result = DocumentExtractionResult(
                pages={0: ExtractedPage(markdown=content.decode("utf-8", errors="ignore"), images=[])},
                extraction_method="passthrough",
            )
            processor_slug = "passthrough"
        else:
            if ai_transform:
                assert ai_extractor is not None and ai_extractor_config is not None
                config = ai_extractor_config
                requested = set(pages) if pages else set(range(total_pages))
                extractor = ai_extractor.extract(
                    content,
                    content_type,
                    content_hash,
                    sorted(requested - (cached_pages or {}).keys()),
                    user_id=user_id,
                    cancel_key=cancel_key,
                    prompt_override=extraction_prompt,
                )
            else:
                config = pdf.config
                extractor = pdf.extract(content, pages)

            prompt_hash = _hash_prompt(extraction_prompt) if extraction_prompt else None
            ext_log.info("Starting process_with_billing")
            extraction_result = await process_with_billing(
                config=config,
                extractor=extractor,
                user_id=user_id,
                content_type=content_type,
                content_hash=content_hash,
                total_pages=total_pages,
                extraction_cache=extraction_cache,
                file_size=file_size,
                pages=pages,
                prompt_hash=prompt_hash,
                cached_pages=cached_pages,
            )
            processor_slug = config.slug
            ext_log.info(
                f"Extraction done, {len(extraction_result.pages)} pages, {len(extraction_result.failed_pages)} failed"
            )

        duration_ms = int((time.monotonic() - t0) * 1000)
        total_chars = sum(len(p.markdown) for p in extraction_result.pages.values())
        total_images = sum(len(p.images) for p in extraction_result.pages.values())
        await log_event(
            "document_extraction_complete",
            processor_slug=processor_slug,
            duration_ms=duration_ms,
            user_id=user_id,
            data={
                "content_type": content_type,
                "chars": total_chars,
                "images": total_images,
                "pages": len(extraction_result.pages),
            },
        )

        if await redis.exists(cancel_key):
            ext_log.info("Extraction cancelled, skipping document creation")
            return

        if not extraction_result.pages:
            error = (
                AI_OUT_OF_CREDIT_MESSAGE
                if extraction_result.provider_out_of_credit
                else "Document extraction failed. Please try again later."
            )
            await redis.set(
                result_key,
                json.dumps({"error": error}),
                ex=ASYNC_EXTRACTION_RESULT_TTL,
            )
            return

        ext_log.info("Building structured document")
        structure = (process_pages_to_document, extraction_result.pages, transformer)
        loop = asyncio.get_running_loop()
        if processor_slug == epub.config.slug:
            processed = await loop.run_in_executor(
                epub.executor, epub.within_limits, epub.STRUCTURE_SECONDS, *structure
            )
        else:
            processed = await loop.run_in_executor(cpu_executor, *structure)

        async def store_document() -> None:
            async with create_session() as db:
                doc = Document.from_content(
                    user_id=user_id,
                    title=title,
                    original_text=processed.extracted_text,
                    structured_content=processed.structured_content,
                    audio_characters=processed.audio_characters,
                    metadata=metadata,
                    extraction_method=extraction_result.extraction_method,
                    is_public=is_public,
                    content_hash=content_hash,
                )
                db.add(doc)
                await db.commit()

            await redis.set(
                result_key,
                json.dumps(
                    {
                        "document_id": str(doc.id),
                        "title": doc.title,
                        "failed_pages": extraction_result.failed_pages,
                    }
                ),
                ex=ASYNC_EXTRACTION_RESULT_TTL,
            )

        ext_log.info("Creating document in DB")
        await uninterrupted(store_document())
    except asyncio.CancelledError:
        ext_log.warning("Extraction cut off by shutdown")
        await redis.set(
            result_key,
            json.dumps({"error": "The server restarted while extracting your document. Please try again."}),
            ex=ASYNC_EXTRACTION_RESULT_TTL,
            nx=True,
        )
        raise
    except APIError as e:
        ext_log.warning(f"Extraction rejected: {e}")
        duration_ms = int((time.monotonic() - t0) * 1000)
        await log_event(
            "document_extraction_error",
            processor_slug=processor_slug,
            duration_ms=duration_ms,
            user_id=user_id,
            data={"error": str(e), "content_type": content_type, "error_type": type(e).__name__},
        )
        await redis.set(
            result_key,
            json.dumps({"error": str(e)}),
            ex=ASYNC_EXTRACTION_RESULT_TTL,
        )
    except Exception as e:
        ext_log.exception("Async extraction failed")
        await log_error(f"Async extraction failed: {e}", content_hash=content_hash, user_id=user_id)
        duration_ms = int((time.monotonic() - t0) * 1000)
        await log_event(
            "document_extraction_error",
            processor_slug=processor_slug,
            duration_ms=duration_ms,
            user_id=user_id,
            data={"error": str(e)[:500], "content_type": content_type},
        )
        try:
            await redis.set(
                result_key,
                json.dumps({"error": "Extraction failed. Please try again."}),
                ex=ASYNC_EXTRACTION_RESULT_TTL,
            )
        except Exception:
            ext_log.exception("Failed to store extraction error")
    finally:
        # Billed per page above; release the precheck reservation.
        if ai_transform:
            await release_reservation(redis, user_id, content_hash)
        await redis.decr(ratelimit_key)


@router.post(
    "/document",
    response_model=ExtractionAcceptedResponse | BatchSubmittedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit("5/minute;1000/month")
async def create_document(
    request: Request,
    req: DocumentCreateRequest,
    db: DbSession,
    file_cache: DocumentCache,
    extraction_cache: ExtractionCache,
    image_storage: ImageStorageDep,
    settings: SettingsDep,
    transformer: DocumentTransformerDep,
    user: AuthenticatedUser,
    ai_extractor_config: AiExtractorConfigDep,
    ai_extractor: AiExtractorDep,
    redis: RedisClient,
) -> ExtractionAcceptedResponse | BatchSubmittedResponse:
    """Create a document from a file (PDF, image, etc).

    Returns 202 immediately. Extraction runs in background.
    Poll /extraction/status for document_id when complete.
    """
    await check_storage_limit(user.id, user.is_anonymous, db)
    prefs = await db.get(UserPreferences, user.id)
    cached_data = await file_cache.retrieve_data(req.hash)
    if not cached_data:
        raise ResourceNotFoundError(
            CachedDocument.__name__,
            req.hash,
            message=f"Document with hash {req.hash!r} not found in cache. Have you called /prepare or /prepare/upload?",
        )
    cached_doc = CachedDocument.model_validate_json(cached_data)

    if _get_endpoint_type_from_content_type(cached_doc.metadata.content_type) == "website":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="This endpoint is for documents only. Use /website for websites.",
        )
    _validate_page_numbers(req.pages, cached_doc.metadata.total_pages)
    assert cached_doc.content, "both prepare endpoints refuse an empty file"

    content_hash = hashlib.sha256(cached_doc.content).hexdigest()

    if req.batch_mode and not req.ai_transform:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="batch_mode requires ai_transform=true",
        )

    if req.extraction_prompt and not req.ai_transform:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="extraction_prompt requires ai_transform=true",
        )

    if req.batch_mode and (not ai_extractor_config or not ai_extractor_config.supports_batch):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Batch mode is not supported by the configured AI processor",
        )

    if req.batch_mode and cached_doc.metadata.content_type != "application/pdf":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Batch mode takes PDFs only",
        )

    extraction_prompt = req.extraction_prompt or (prefs.extraction_prompt if prefs else None)

    if req.batch_mode:
        return await _submit_batch_extraction(
            content=cached_doc.content,
            content_type=cached_doc.metadata.content_type,
            content_hash=content_hash,
            total_pages=cached_doc.metadata.total_pages,
            file_size=cached_doc.metadata.file_size or len(cached_doc.content),
            title=cached_doc.metadata.title
            or req.title
            or (Path(cached_doc.metadata.file_name).stem if cached_doc.metadata.file_name else None),
            pages=req.pages,
            user_id=user.id,
            is_public=prefs.default_documents_public if prefs else False,
            db=db,
            billing_enabled=settings.billing_enabled,
            transformer=transformer,
            ai_extractor_config=ai_extractor_config,
            ai_extractor=ai_extractor,
            redis=redis,
            extraction_cache=extraction_cache,
            image_storage=image_storage,
            extraction_prompt=extraction_prompt,
        )

    # AI extraction requires extractor configured + content type supported
    if req.ai_transform:
        if not ai_extractor or not ai_extractor_config:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="AI transform not configured on this server",
            )
        if not ai_extractor_config.is_supported(cached_doc.metadata.content_type):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"AI transform not supported for {cached_doc.metadata.content_type}",
            )

    # Rate limit (sync — returns 429 immediately)
    ratelimit_key = RATELIMIT_EXTRACTION.format(user_id=user.id)
    current = await redis.incr(ratelimit_key)
    await redis.expire(ratelimit_key, 600)
    if current > MAX_CONCURRENT_EXTRACTIONS:
        await redis.decr(ratelimit_key)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many concurrent document extractions. Please wait for current extractions to complete.",
        )

    # One cache lookup per request: it decides what the precheck estimates and
    # what the extractor is asked for.
    cached_pages: dict[int, ExtractedPage] = {}
    if req.ai_transform:
        assert ai_extractor_config is not None  # checked above
        requested = set(req.pages) if req.pages else set(range(cached_doc.metadata.total_pages))
        cached_pages, uncached = await check_extraction_cache(
            ai_extractor_config,
            content_hash,
            requested,
            extraction_cache,
            image_storage,
            user.id,
            _hash_prompt(extraction_prompt) if extraction_prompt else None,
        )
        # Billing pre-check (sync — returns 402 immediately)
        if uncached:
            await _billing_precheck(
                config=ai_extractor_config,
                content=cached_doc.content,
                content_type=cached_doc.metadata.content_type,
                content_hash=content_hash,
                user_id=user.id,
                pages=sorted(uncached),
                db=db,
                billing_enabled=settings.billing_enabled,
                redis=redis,
            )

    arxiv_id = _detect_arxiv_id(cached_doc.fetch_url) if cached_doc.fetch_url else None

    extraction_id = str(uuid4())
    await redis.set(
        _accepted_extraction_key(extraction_id),
        AcceptedExtraction(
            content_hash=content_hash,
            total_pages=cached_doc.metadata.total_pages,
            pages=sorted(set(req.pages)) if req.pages else None,
            ai_transform=req.ai_transform,
            prompt_hash=_hash_prompt(extraction_prompt) if extraction_prompt else None,
        ).model_dump_json(),
        ex=ACCEPTED_EXTRACTION_TTL,
    )

    task = asyncio.create_task(
        _run_extraction(
            extraction_id=extraction_id,
            content=cached_doc.content,
            content_type=cached_doc.metadata.content_type,
            content_hash=content_hash,
            total_pages=cached_doc.metadata.total_pages,
            file_size=cached_doc.metadata.file_size or len(cached_doc.content),
            ai_transform=req.ai_transform,
            arxiv_id=arxiv_id,
            title=cached_doc.metadata.title
            or req.title
            or (Path(cached_doc.metadata.file_name).stem if cached_doc.metadata.file_name else None),
            pages=req.pages,
            user_id=user.id,
            is_public=prefs.default_documents_public if prefs else False,
            metadata=cached_doc.metadata,
            transformer=transformer,
            extraction_cache=extraction_cache,
            image_storage=image_storage,
            ai_extractor_config=ai_extractor_config,
            ai_extractor=ai_extractor,
            redis=redis,
            ratelimit_key=ratelimit_key,
            extraction_prompt=extraction_prompt,
            cached_pages=cached_pages,
            max_download_size=settings.document_max_download_size,
        )
    )
    _extractions.add(task)
    task.add_done_callback(_extractions.discard)

    return ExtractionAcceptedResponse(
        extraction_id=extraction_id,
        total_pages=cached_doc.metadata.total_pages,
    )


class DocumentListItem(BaseModel):
    """Minimal document info for list view."""

    id: UUID
    title: str | None
    created: str  # ISO format
    is_public: bool


@router.get("")
async def list_documents(
    db: DbSession,
    user: AuthenticatedUser,
    offset: int = 0,
    limit: int = Query(default=50, le=100),
) -> list[DocumentListItem]:
    """List user's documents, most recently accessed first."""
    result = await db.exec(
        select(Document)
        .where(Document.user_id == user.id)
        .order_by(func.coalesce(Document.last_played_at, Document.created).desc())
        .offset(offset)
        .limit(limit)
    )
    return [
        DocumentListItem(id=doc.id, title=doc.title, created=doc.created.isoformat(), is_public=doc.is_public)
        for doc in result.all()
    ]


class DocumentDetailResponse(BaseModel):
    id: UUID
    title: str | None
    created: str
    original_text: str
    structured_content: str | None
    metadata_dict: dict | None
    last_block_idx: int | None
    last_played_at: str | None
    is_public: bool
    is_owner: bool


async def _get_document_with_optional_auth(document_id: UUID, db: DbSession, user: User | None) -> Document:
    """Fetch document: public docs for anyone, private docs for owner only."""
    result = await db.exec(select(Document).where(Document.id == document_id))
    document = result.first()
    if not document:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    if document.is_public:
        return document
    if user and document.user_id == user.id:
        return document
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")


@public_router.get("/{document_id}", response_model=DocumentDetailResponse)
async def get_document(document_id: UUID, db: DbSession, user: OptionalUser) -> DocumentDetailResponse:
    """Get a document. Public docs need no auth; private docs require ownership."""
    document = await _get_document_with_optional_auth(document_id, db, user)
    is_owner = user is not None and document.user_id == user.id
    return DocumentDetailResponse(
        id=document.id,
        title=document.title,
        created=document.created.isoformat(),
        original_text=document.original_text,
        structured_content=document.structured_content,
        metadata_dict=document.metadata_dict,
        last_block_idx=document.last_block_idx if is_owner else None,
        last_played_at=document.last_played_at.isoformat() if is_owner and document.last_played_at else None,
        is_public=document.is_public,
        is_owner=is_owner,
    )


class DocumentUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=500)
    is_public: bool | None = Field(default=None)


class DocumentUpdateResponse(BaseModel):
    id: UUID
    title: str | None
    is_public: bool


@router.patch("/{document_id}", response_model=DocumentUpdateResponse)
async def update_document(
    document: CurrentDoc,
    request: DocumentUpdateRequest,
    db: DbSession,
) -> DocumentUpdateResponse:
    """Update document properties."""
    if request.title is not None:
        document.title = request.title
    if request.is_public is not None:
        document.is_public = request.is_public
    await db.commit()
    await db.refresh(document)
    return DocumentUpdateResponse(id=document.id, title=document.title, is_public=document.is_public)


async def delete_documents_with_images(
    documents: Sequence[Document],
    db: AsyncSession,
    image_storage: ImageStorage,
) -> int:
    """Delete documents and clean up orphaned images. Returns count deleted.

    Does not commit — caller controls the transaction boundary.
    """
    if not documents:
        return 0

    content_hashes = {doc.content_hash for doc in documents if doc.content_hash}

    for doc in documents:
        await db.delete(doc)
    await db.flush()

    if content_hashes:
        result = await db.exec(
            select(Document.content_hash).where(col(Document.content_hash).in_(content_hashes)).distinct()
        )
        still_referenced = set(result.all())
        for content_hash in content_hashes - still_referenced:
            await image_storage.delete_all(content_hash)

    return len(documents)


class BulkDeleteResponse(BaseModel):
    deleted_count: int


@router.delete("/bulk", response_model=BulkDeleteResponse)
async def bulk_delete_documents(
    db: DbSession,
    image_storage: ImageStorageDep,
    user: AuthenticatedUser,
    older_than_days: int | None = Query(None, ge=1, description="Only delete documents older than X days"),
) -> BulkDeleteResponse:
    """Delete multiple documents. If older_than_days is provided, only delete documents older than that."""
    query = select(Document).where(Document.user_id == user.id)

    if older_than_days:
        cutoff = datetime.now(dt.UTC) - dt.timedelta(days=older_than_days)
        query = query.where(Document.created < cutoff)

    result = await db.exec(query)
    documents = result.all()
    deleted = await delete_documents_with_images(documents, db, image_storage)
    await db.commit()
    return BulkDeleteResponse(deleted_count=deleted)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document: CurrentDoc,
    db: DbSession,
    image_storage: ImageStorageDep,
) -> None:
    """Delete a document. Cleans up images if last doc with this content."""
    await delete_documents_with_images([document], db, image_storage)
    await db.commit()


class AudioBlock(BaseModel):
    idx: int
    text: str
    est_duration_ms: int


def _get_audio_blocks(doc: Document) -> list[AudioBlock]:
    try:
        texts = doc.audio_texts
    except ValidationError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="This document was created with an older version and is no longer compatible. Please re-upload it.",
        )
    return [AudioBlock(idx=i, text=t, est_duration_ms=estimate_duration_ms(len(t))) for i, t in enumerate(texts)]


@public_router.get("/{document_id}/blocks")
async def get_document_blocks(document_id: UUID, db: DbSession, user: OptionalUser) -> list[AudioBlock]:
    """Get audio blocks. Public docs need no auth; private docs require ownership."""
    document = await _get_document_with_optional_auth(document_id, db, user)
    return _get_audio_blocks(document)


class PositionUpdate(BaseModel):
    block_idx: int
    playing: bool = False


@router.patch("/{document_id}/position")
async def update_position(
    document_id: UUID,
    body: PositionUpdate,
    db: DbSession,
    user: AuthenticatedUser,
) -> dict:
    """Update playback position for cross-device sync.

    A bare UPDATE: this is called on every block change, and loading the row would
    read the whole structured_content (megabytes for a book) to change one integer.
    """
    values: dict = {"last_block_idx": body.block_idx}
    if body.playing:
        values["last_played_at"] = datetime.now(tz=dt.UTC)
    result = await db.exec(
        update(Document).where(col(Document.id) == document_id, col(Document.user_id) == user.id).values(**values)
    )
    await db.commit()
    if result.rowcount == 0:
        raise ResourceNotFoundError(Document.__name__, document_id)
    return {"ok": True}


def _strip_yap_tags(markdown: str) -> str:
    """Remove TTS annotation tags, keeping display content."""
    # Remove speak tags and collapse the space they leave behind
    markdown = re.sub(
        r" ?<yap-speak>[\s\S]*?</yap-speak> ?",
        lambda m: " " if m.group()[0] == " " and m.group()[-1] == " " else "",
        markdown,
    )
    markdown = re.sub(r"<yap-show>([\s\S]*?)</yap-show>", r"\1", markdown)
    return re.sub(r"<yap-cap>([\s\S]*?)</yap-cap>", r"\1", markdown)


def _markdown_response(document: Document, annotated: bool) -> Response:
    content = document.original_text if annotated else _strip_yap_tags(document.original_text)
    title = document.title or "document"
    # ASCII-safe filename for Content-Disposition header
    ascii_filename = title.encode("ascii", errors="replace").decode().replace('"', "'")
    if annotated:
        ascii_filename += " (annotated)"
    return Response(
        content=content,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="{ascii_filename}.md"'},
    )


@public_router.get("/{document_id}/md")
async def get_document_md(document_id: UUID, db: DbSession, user: OptionalUser) -> Response:
    """Get document markdown (TTS annotations stripped). Public docs need no auth; private docs require ownership."""
    document = await _get_document_with_optional_auth(document_id, db, user)
    return _markdown_response(document, annotated=False)


@public_router.get("/{document_id}/md-annotated")
async def get_document_md_annotated(document_id: UUID, db: DbSession, user: OptionalUser) -> Response:
    """Get document markdown with TTS annotations. Public docs need no auth; private docs require ownership."""
    document = await _get_document_with_optional_auth(document_id, db, user)
    return _markdown_response(document, annotated=True)


@public_router.get("/{document_id}/og-preview", response_class=HTMLResponse)
async def get_og_preview(document_id: UUID, db: DbSession) -> HTMLResponse:
    """Return HTML with og:* meta tags for social media bots."""
    result = await db.exec(select(Document).where(Document.id == document_id, col(Document.is_public).is_(True)))
    document = result.first()
    if not document:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    title = html_escape(document.title or "Untitled")
    url = f"https://yapit.md/listen/{document_id}"

    # No meta refresh - bots don't follow redirects, and caching could cause redirect loops
    # if Safari/iOS serves a cached bot response to regular users
    html = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta property="og:type" content="website" />
    <meta property="og:title" content="{title}" />
    <meta property="og:description" content="Listen on Yapit" />
    <meta name="twitter:card" content="summary" />
    <meta name="twitter:title" content="{title}" />
    <meta name="twitter:description" content="Listen on Yapit" />
    <title>{title}</title>
</head>
<body>
    <p>Visit <a href="{url}">{title}</a> on Yapit</p>
</body>
</html>"""
    return HTMLResponse(
        content=html,
        headers={"Cache-Control": "no-store, max-age=0"},
    )


class DocumentImportResponse(BaseModel):
    """Response after importing a public document."""

    id: UUID
    title: str | None


@router.post("/{document_id}/import", response_model=DocumentImportResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit("10/minute;1000/month")
async def import_document(
    request: Request,
    document_id: UUID,
    db: DbSession,
    user: AuthenticatedUser,
) -> DocumentImportResponse:
    """Import (clone) a public document to the authenticated user's library."""
    await check_storage_limit(user.id, user.is_anonymous, db)
    result = await db.exec(select(Document).where(Document.id == document_id, col(Document.is_public).is_(True)))
    source_doc = result.first()
    if not source_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    new_doc = Document(
        user_id=user.id,
        is_public=False,
        title=source_doc.title,
        original_text=source_doc.original_text,
        extraction_method=source_doc.extraction_method,
        structured_content=source_doc.structured_content,
        audio_characters=source_doc.audio_characters,
        metadata_dict=source_doc.metadata_dict,
    )
    db.add(new_doc)
    await db.commit()
    return DocumentImportResponse(id=new_doc.id, title=new_doc.title)


def _extract_document_info(content: bytes, content_type: str) -> tuple[int, str | None]:
    """Extract page count and title from document content.

    Args:
        content: Document content as bytes
        content_type: MIME type of the document

    Returns:
        Tuple of (page_count, title)
    """
    title = None
    if content_type.lower() == "application/pdf":
        try:
            pdf = pymupdf.open(stream=content, filetype="pdf")
        except pymupdf.FileDataError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"Invalid PDF file: {e}"
            ) from e
        with pdf:
            if pdf.needs_pass:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Invalid PDF file: it is protected with a password",
                )
            total_pages = len(pdf)
            if pdf.metadata and pdf.metadata.get("title"):
                title = pdf.metadata["title"]
    elif content_type.lower() == "application/epub+zip":
        try:
            total_pages, title = epub.within_limits(epub.UPLOAD_SECONDS, epub.extract_document_info, content)
        except APIError:
            raise
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid EPUB file: {e}",
            ) from e
    elif content_type.lower().startswith("image/"):
        total_pages = 1
    elif _get_endpoint_type_from_content_type(content_type) == "website":
        total_pages = 1
        html_text = content.decode("utf-8", errors="ignore")
        title_match = re.search(r"<title[^>]*>([^<]+)</title>", html_text, re.IGNORECASE)
        if title_match:
            title = html_unescape(title_match.group(1).strip())
        else:
            logger.warning(f"Failed to extract title from HTML content:\n{html_text}")
    elif content_type.lower().startswith("text/"):
        total_pages = 1
    else:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported content type for metadata extraction: {content_type}",
        )

    return total_pages, title


def _get_endpoint_type_from_content_type(content_type: str | None) -> Literal["website", "document"]:
    """Route content to the appropriate create endpoint based on MIME type."""
    if not content_type:
        return "document"

    try:
        msg = EmailMessage()
        msg["content-type"] = content_type
        main_type = msg.get_content_type().lower()
        return "website" if main_type in SUPPORTED_WEB_MIME_TYPES else "document"
    except Exception:
        return "document"


async def _get_uncached_pages(
    content_hash: str,
    total_pages: int,
    content_type: str,
    extraction_cache: Cache,
    ai_config: ProcessorConfig | None,
    prompt_hash: str | None = None,
) -> set[int]:
    """Pages without AI extraction cache for the given prompt. Empty when AI is unavailable for this content type."""
    if not ai_config or not ai_config.is_supported(content_type) or not ai_config.extraction_cache_prefix:
        return set()
    keys = [ai_config.extraction_cache_key(content_hash, idx, prompt_hash) for idx in range(total_pages)]
    cached_keys = await extraction_cache.batch_exists(keys)
    cached_indices = {idx for idx, key in enumerate(keys) if key in cached_keys}
    return set(range(total_pages)) - cached_indices


def _validate_page_numbers(pages: list[int] | None, total_pages: int) -> None:
    if not pages:
        return
    invalid_pages = [p for p in pages if p < 0 or p >= total_pages]
    if invalid_pages:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid page numbers: {invalid_pages!r}. Document has {total_pages} pages (0-indexed).",
        )
