"""Background task that polls batch jobs for completion and processes results."""

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from google import genai
from google.genai import types
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy.dialects.postgresql import insert as pg_insert

from yapit.gateway.backoff import Backoff
from yapit.gateway.cache import Cache
from yapit.gateway.db import create_session
from yapit.gateway.document.batch import (
    BatchJobInfo,
    BatchJobStatus,
    BatchResult,
    get_batch_results,
    list_pending_batch_jobs,
    poll_batch_job,
    update_batch_job,
)
from yapit.gateway.document.figures import substitute_image_placeholders
from yapit.gateway.document.orchestration import process_pages_to_document
from yapit.gateway.document.types import ExtractedPage, ProcessorConfig, cpu_executor
from yapit.gateway.domain_models import Document, DocumentMetadata, UsageType
from yapit.gateway.markdown.transformer import DocumentTransformer
from yapit.gateway.metrics import log_event
from yapit.gateway.supervision import supervised
from yapit.gateway.usage import record_usage

POLL_INTERVAL_SECONDS = 15


# Namespace for uuid5: a batch's document id is computed from the batch's name, so two gateways
# finishing the same batch make the same document, and only the first is stored and billed.
BATCH_DOCUMENTS = uuid.UUID("6f0f3a52-8c1e-4d5b-9a44-0b7c2f1d9e63")


@dataclass
class BatchPages:
    """What came back of a batch: its pages by index, and what each costs the reader."""

    pages: dict[int, ExtractedPage] = field(default_factory=dict)
    bills: list[dict] = field(default_factory=list)
    failed_pages: int = 0


async def read_batch_pages(
    results: list[BatchResult],
    job: BatchJobInfo,
    extraction_cache: Cache,
    config: ProcessorConfig,
) -> BatchPages:
    """Read a completed batch's results, and cache its pages."""
    read = BatchPages()

    for result in results:
        if result.key is None:
            logger.warning("Batch result missing key, skipping")
            continue

        page_idx = int(result.key.replace("page_", ""))

        if result.response is None:
            logger.warning(f"Batch page {page_idx} failed: {result.error}")
            read.failed_pages += 1
            continue

        text = (result.response.text or "").strip()

        figure_urls = job.figure_urls_by_page.get(page_idx, [])
        if figure_urls:
            text = substitute_image_placeholders(text, figure_urls)

        page = ExtractedPage(markdown=text, images=figure_urls)
        read.pages[page_idx] = page

        usage = result.response.usage_metadata
        if usage:
            input_tokens = usage.prompt_token_count or 0
            output_tokens = usage.candidates_token_count or 0
            thoughts_tokens = usage.thoughts_token_count or 0

            token_equiv = input_tokens + (output_tokens + thoughts_tokens) * config.output_token_multiplier
            read.bills.append(
                {
                    "amount": token_equiv,
                    "description": f"Batch page {page_idx + 1} extraction",
                    "details": {
                        "page_idx": page_idx,
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                        "thoughts_tokens": thoughts_tokens,
                        "token_equiv": token_equiv,
                        "batch_job": job.job_name,
                    },
                }
            )

        cache_key = config.extraction_cache_key(job.content_hash, page_idx, job.prompt_hash)
        await extraction_cache.store(cache_key, page.model_dump_json().encode())

    return read


async def document_from_batch(
    job: BatchJobInfo,
    pages: dict[int, ExtractedPage],
    transformer: DocumentTransformer,
) -> Document:
    """The document a batch's pages make, not yet stored."""
    processed = await asyncio.get_running_loop().run_in_executor(
        cpu_executor, process_pages_to_document, pages, transformer
    )

    metadata = DocumentMetadata(
        content_type=job.content_type,
        total_pages=job.total_pages,
        title=job.title,
        url=None,
        file_name=None,
        file_size=job.file_size,
    )

    return Document.from_content(
        user_id=job.user_id,
        title=job.title,
        original_text=processed.extracted_text,
        structured_content=processed.structured_content,
        audio_characters=processed.audio_characters,
        metadata=metadata,
        extraction_method="gemini",
        is_public=job.is_public,
        content_hash=job.content_hash,
    )


async def store_and_bill_once(doc: Document, bills: list[dict]) -> None:
    """Store the document with its bills, or neither if a document of its id is there already.

    A second gateway storing the same document waits at the insert until the first has committed.
    """
    async with create_session() as db:
        insert = pg_insert(Document).values(doc.model_dump()).on_conflict_do_nothing(index_elements=["id"])
        inserted = await db.exec(insert.returning(Document.id))  # ty: ignore[no-matching-overload]
        if not inserted.first():
            return
        for bill in bills:
            await record_usage(
                user_id=doc.user_id,
                usage_type=UsageType.ocr_tokens,
                db=db,
                reference_id=doc.content_hash,
                commit=False,
                **bill,
            )
        await db.commit()


async def handle_batch_failure(
    job: BatchJobInfo,
    redis: Redis,
    error: str | None = None,
) -> None:
    """Handle a failed/expired batch job."""
    job.error = error or f"Job ended with status: {job.status}"
    if not await update_batch_job(redis, job):
        return

    await log_event(
        "batch_job_failed",
        user_id=job.user_id,
        data={
            "job_name": job.job_name,
            "content_hash": job.content_hash,
            "status": job.status.value,
            "error": job.error,
        },
    )

    logger.error(f"Batch job {job.job_name} failed: {job.error}")


class BatchPoller:
    """Background service that polls batch jobs and processes completions."""

    def __init__(
        self,
        gemini_client: genai.Client,
        redis: Redis,
        extraction_cache: Cache,
        transformer: DocumentTransformer,
        config: ProcessorConfig,
    ):
        self._client = gemini_client
        self._redis = redis
        self._extraction_cache = extraction_cache
        self._transformer = transformer
        self._config = config
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(supervised("batch-poller", self._poll_loop()))
        logger.info("Batch poller started")

    async def stop(self) -> None:
        assert self._task is not None, "Call start() first"
        self._task.cancel()
        await asyncio.wait([self._task])
        logger.info("Batch poller stopped")

    async def _poll_loop(self) -> None:
        backoff = Backoff.from_interval(POLL_INTERVAL_SECONDS)
        while True:
            try:
                await self.poll()
                backoff.reset()
                await asyncio.sleep(POLL_INTERVAL_SECONDS)
            except Exception as e:
                logger.error(f"Batch poller error: {e}")
                await backoff.sleep()

    async def poll(self) -> None:
        """Ask after every pending job once, and turn those that ended into documents."""
        for job in await list_pending_batch_jobs(self._redis):
            try:
                await self._poll_and_handle_job(job)
            except Exception as e:
                logger.error(f"Error polling batch job {job.job_name}: {e}")

    async def _poll_and_handle_job(self, job: BatchJobInfo) -> None:
        job, batch_job = await poll_batch_job(self._client, self._redis, job)

        if job.status == BatchJobStatus.SUCCEEDED:
            try:
                document_made = await self._make_document(job, batch_job)
            except Exception as e:
                logger.exception(f"Batch job {job.job_name}: its results could not be read: {e}")
                job.status = BatchJobStatus.FAILED
                await handle_batch_failure(job, self._redis, "Reading the results failed. Please try again.")
                return
            if not document_made:
                job.status = BatchJobStatus.FAILED
                await handle_batch_failure(job, self._redis, "No page could be extracted. Please try again.")
                return

        elif job.status in (BatchJobStatus.FAILED, BatchJobStatus.EXPIRED):
            await handle_batch_failure(job, self._redis)

    async def _make_document(self, job: BatchJobInfo, batch_job: types.BatchJob) -> bool:
        """Make the document of the pages that came back and bill them. False if there is no page to make it of."""
        start_time = time.monotonic()
        results = await get_batch_results(self._client, batch_job)
        read = await read_batch_pages(results, job, self._extraction_cache, self._config)

        pages = dict(read.pages)
        # Merge in cached pages that were skipped during batch submission
        cached_page_indices = set(job.pages_requested) - job.pages_submitted
        if cached_page_indices:
            cache_key_map = {
                self._config.extraction_cache_key(job.content_hash, idx, job.prompt_hash): idx
                for idx in cached_page_indices
            }
            cached_data = await self._extraction_cache.batch_retrieve(list(cache_key_map.keys()))
            for key, data in cached_data.items():
                pages[cache_key_map[key]] = ExtractedPage.model_validate_json(data)

            missing = cached_page_indices - {cache_key_map[k] for k in cached_data}
            if missing:
                logger.warning(
                    f"Batch {job.job_name}: {len(missing)} cached pages evicted from extraction cache: "
                    f"{sorted(missing)}"
                )

        if not pages:
            return False
        assert job.job_name is not None
        doc = await document_from_batch(job, pages, self._transformer)
        doc.id = uuid.uuid5(BATCH_DOCUMENTS, job.job_name)
        await store_and_bill_once(doc, read.bills)

        job.document_id = str(doc.id)
        if await update_batch_job(self._redis, job):
            await _log_completion(job, read, result_processing_ms=int((time.monotonic() - start_time) * 1000))
        return True


async def _log_completion(job: BatchJobInfo, read: BatchPages, result_processing_ms: int) -> None:
    submitted_at = datetime.fromisoformat(job.submitted_at)
    input_tokens, output_tokens, thoughts_tokens = (
        sum(bill["details"][kind] for bill in read.bills)
        for kind in ("input_tokens", "output_tokens", "thoughts_tokens")
    )
    total_duration_ms = int((datetime.now(UTC) - submitted_at).total_seconds() * 1000)

    await log_event(
        "batch_job_complete",
        user_id=job.user_id,
        duration_ms=total_duration_ms,
        data={
            "job_name": job.job_name,
            "content_hash": job.content_hash,
            "total_pages": job.total_pages,
            "succeeded_pages": len(read.pages),
            "failed_pages": read.failed_pages,
            "total_input_tokens": input_tokens,
            "total_output_tokens": output_tokens,
            "total_thoughts_tokens": thoughts_tokens,
            "result_processing_ms": result_processing_ms,
        },
    )

    logger.info(
        f"Batch job {job.job_name} completed as document {job.document_id}: "
        f"{len(read.pages)} succeeded, {read.failed_pages} failed, total {total_duration_ms // 1000}s, "
        f"tokens: {input_tokens}in/{output_tokens}out/{thoughts_tokens}think"
    )
