"""Document extraction types, protocols, and config."""

import os
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from yapit.contracts import DetectedFigure
from yapit.gateway.domain_models import DocumentMetadata

# Dedicated thread pool for CPU-bound work (PDF processing, markdown parsing).
# Separate from the default pool so heavy work doesn't starve quick to_thread calls.
cpu_executor = ThreadPoolExecutor(max_workers=os.cpu_count() or 8, thread_name_prefix="cpu-bound")


class ExtractedPage(BaseModel):
    """Single page extraction result."""

    markdown: str
    images: list[str]


class DocumentExtractionResult(BaseModel):
    """Unified extraction result from any processor."""

    pages: dict[int, ExtractedPage]
    extraction_method: str
    failed_pages: list[int] = []
    provider_out_of_credit: bool = False


class SiteResponse(BaseModel):
    """What a site answered for a link yapit fetched, besides the bytes: what a web page's extraction needs."""

    url: str
    """The URL after redirects."""
    status: int
    content_type: str | None
    """As the site labelled the bytes, their charset included."""


class CachedDocument(BaseModel):
    """Structure stored in cache for documents."""

    metadata: DocumentMetadata
    content: bytes | None = None
    content_from_client: bool = False
    site_response: SiteResponse | None = None
    extraction: DocumentExtractionResult | None = None

    model_config = ConfigDict(
        ser_json_bytes="base64",
        val_json_bytes="base64",
    )

    @property
    def fetch_url(self) -> str | None:
        """Where to fetch this document from, when yapit is the one that fetched it.

        None for anything a client uploaded: metadata.url is then provenance, and no
        fetch could reproduce the bytes anyway.
        """
        return None if self.content_from_client else self.metadata.url


@dataclass
class PageResult:
    """Result of processing a single page, yielded by extractors."""

    page_idx: int
    page: ExtractedPage | None
    input_tokens: int
    output_tokens: int
    thoughts_tokens: int
    is_fallback: bool
    cancelled: bool
    error_status: int | None = None  # HTTP status of the provider call that failed this page


@dataclass(frozen=True)
class ProcessorConfig:
    """Configuration for a document processor."""

    slug: str
    supported_mime_types: frozenset[str]
    max_pages: int
    max_file_size: int
    is_paid: bool
    output_token_multiplier: int
    extraction_cache_prefix: str | None
    supports_batch: bool = False

    def is_supported(self, mime_type: str) -> bool:
        base_type = mime_type.split(";")[0].strip()
        return base_type in self.supported_mime_types

    def extraction_cache_key(self, content_hash: str, page_idx: int, prompt_hash: str | None = None) -> str:
        if prompt_hash:
            return f"{content_hash}:{self.extraction_cache_prefix}:{prompt_hash}:{page_idx}"
        return f"{content_hash}:{self.extraction_cache_prefix}:{page_idx}"


@runtime_checkable
class Extractor(Protocol):
    """Protocol for AI document extraction backends (Gemini, OpenAI-compatible, etc.)."""

    def extract(
        self,
        content: bytes,
        content_type: str,
        content_hash: str,
        pages: list[int] | None = None,
        user_id: str | None = None,
        cancel_key: str | None = None,
        prompt_override: str | None = None,
    ) -> AsyncIterator[PageResult]: ...

    @property
    def model(self) -> str: ...


@runtime_checkable
class BatchExtractor(Extractor, Protocol):
    """Extractor that also supports async batch submission (e.g. Gemini Batch API)."""

    async def prepare_for_batch(
        self,
        content: bytes,
        content_hash: str,
        pages: list[int] | None = None,
        prompt_override: str | None = None,
    ) -> tuple[list, dict[int, list[str]]]: ...

    @property
    def client(self) -> Any: ...

    async def provider_failed(self, error: Exception) -> int | None: ...


@dataclass
class ProcessedDocument:
    """Result of processing extracted pages into a structured document."""

    extracted_text: str
    structured_content: str


@dataclass
class PreparedPage:
    """A page with YOLO detection complete, ready for LLM extraction."""

    page_idx: int
    page_bytes: bytes
    figures: list[DetectedFigure]
    figure_urls: list[str]


@dataclass
class ExtractedImage:
    data: bytes
    format: str
    width: int
    height: int


@dataclass
class PageEstimate:
    """Estimation result for a single page."""

    token_equiv: int
    text_chars: int
    is_raster: bool


@dataclass
class DocumentEstimate:
    """Estimation result for a document."""

    total_tokens: int
    total_text_chars: int
    num_pages: int
    raster_pages: int
    text_pages: int
