"""Background task that polls batch jobs for completion and processes results."""

import asyncio
import time
from datetime import UTC, datetime

from google import genai
from google.genai import types
from loguru import logger
from redis.asyncio import Redis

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
    remove_from_active_set,
    save_batch_job,
)
from yapit.gateway.document.figures import substitute_image_placeholders
from yapit.gateway.document.orchestration import process_pages_to_document
from yapit.gateway.document.types import ExtractedPage, ProcessorConfig, cpu_executor
from yapit.gateway.domain_models import Document, DocumentMetadata, UsageType
from yapit.gateway.markdown.transformer import DocumentTransformer
from yapit.gateway.metrics import log_event
from yapit.gateway.reservations import release_reservation
from yapit.gateway.supervision import supervised
from yapit.gateway.usage import record_usage

POLL_INTERVAL_SECONDS = 15


async def process_batch_completion(
    results: list[BatchResult],
    job: BatchJobInfo,
    redis: Redis,
    extraction_cache: Cache,
    config: ProcessorConfig,
) -> tuple[dict[int, ExtractedPage], list[int]]:
    """Process results from a completed batch job.

    Returns:
        (pages dict, failed_page_indices list)
    """
    start_time = time.monotonic()

    pages: dict[int, ExtractedPage] = {}
    failed_pages: list[int] = []
    billing_records: list[dict] = []
    total_input_tokens = 0
    total_output_tokens = 0
    total_thoughts_tokens = 0

    try:
        for result in results:
            if result.key is None:
                logger.warning("Batch result missing key, skipping")
                continue

            page_idx = int(result.key.replace("page_", ""))

            if result.response is None:
                logger.warning(f"Batch page {page_idx} failed: {result.error}")
                failed_pages.append(page_idx)
                continue

            text = (result.response.text or "").strip()

            figure_urls = job.figure_urls_by_page.get(page_idx, [])
            if figure_urls:
                text = substitute_image_placeholders(text, figure_urls)

            pages[page_idx] = ExtractedPage(markdown=text, images=figure_urls)

            usage = result.response.usage_metadata
            if usage:
                input_tokens = usage.prompt_token_count or 0
                output_tokens = usage.candidates_token_count or 0
                thoughts_tokens = usage.thoughts_token_count or 0

                total_input_tokens += input_tokens
                total_output_tokens += output_tokens
                total_thoughts_tokens += thoughts_tokens

                token_equiv = input_tokens + (output_tokens + thoughts_tokens) * config.output_token_multiplier
                billing_records.append(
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
            await extraction_cache.store(cache_key, pages[page_idx].model_dump_json().encode())

        if billing_records:
            async with create_session() as db:
                for record in billing_records:
                    await record_usage(
                        user_id=job.user_id,
                        usage_type=UsageType.ocr_tokens,
                        amount=record["amount"],
                        db=db,
                        reference_id=job.content_hash,
                        description=record["description"],
                        details=record["details"],
                        commit=False,
                    )
                await db.commit()
    finally:
        await release_reservation(redis, job.user_id, job.content_hash)

    result_processing_ms = int((time.monotonic() - start_time) * 1000)
    submitted_at = datetime.fromisoformat(job.submitted_at)
    total_duration_ms = int((datetime.now(UTC) - submitted_at).total_seconds() * 1000)

    await log_event(
        "batch_job_complete",
        user_id=job.user_id,
        duration_ms=total_duration_ms,
        data={
            "job_name": job.job_name,
            "content_hash": job.content_hash,
            "total_pages": job.total_pages,
            "succeeded_pages": len(pages),
            "failed_pages": len(failed_pages),
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "total_thoughts_tokens": total_thoughts_tokens,
            "result_processing_ms": result_processing_ms,
        },
    )

    logger.info(
        f"Batch job {job.job_name} completed: {len(pages)} succeeded, {len(failed_pages)} failed, "
        f"total {total_duration_ms // 1000}s, tokens: {total_input_tokens}in/{total_output_tokens}out/{total_thoughts_tokens}think"
    )

    return pages, failed_pages


async def create_document_from_batch(
    job: BatchJobInfo,
    pages: dict[int, ExtractedPage],
    transformer: DocumentTransformer,
) -> Document:
    """Create a Document from batch extraction results."""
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

    async with create_session() as db:
        doc = Document.from_content(
            user_id=job.user_id,
            title=job.title,
            original_text=processed.extracted_text,
            structured_content=processed.structured_content,
            metadata=metadata,
            extraction_method="gemini",
            is_public=job.is_public,
            content_hash=job.content_hash,
        )
        db.add(doc)
        await db.commit()

    logger.info(f"Created document {doc.id} from batch job {job.job_name}")
    return doc


async def handle_batch_failure(
    job: BatchJobInfo,
    redis: Redis,
    error: str | None = None,
) -> None:
    """Handle a failed/expired batch job."""
    await release_reservation(redis, job.user_id, job.content_hash)

    job.error = error or f"Job ended with status: {job.status}"
    await save_batch_job(redis, job)
    await remove_from_active_set(redis, job.content_hash)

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
            await remove_from_active_set(self._redis, job.content_hash)

        elif job.status in (BatchJobStatus.FAILED, BatchJobStatus.EXPIRED):
            await handle_batch_failure(job, self._redis)

    async def _make_document(self, job: BatchJobInfo, batch_job: types.BatchJob) -> bool:
        """Bill the pages that came back and make the document of them. False if there is no page to make it of."""
        results = await get_batch_results(self._client, batch_job)

        pages, failed_pages = await process_batch_completion(
            results=results,
            job=job,
            redis=self._redis,
            extraction_cache=self._extraction_cache,
            config=self._config,
        )

        # Merge in cached pages that were skipped during batch submission
        pages_submitted = set(job.pages_submitted if job.pages_submitted is not None else job.pages_requested)
        cached_page_indices = set(job.pages_requested) - pages_submitted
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
                failed_pages.extend(sorted(missing))

        if not pages:
            return False
        doc = await create_document_from_batch(job, pages, self._transformer)
        job.document_id = str(doc.id)
        await save_batch_job(self._redis, job)
        return True
