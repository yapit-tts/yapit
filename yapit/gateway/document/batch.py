"""Gemini Batch API integration for document extraction."""

import base64
import json
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, TypedDict

from google import genai
from google.genai import types
from loguru import logger
from pydantic import BaseModel, Field
from redis.asyncio import Redis

from yapit.gateway.metrics import log_event
from yapit.gateway.reservations import reservations_key


class BatchPageRequest(TypedDict):
    page_idx: int
    page_pdf_bytes: bytes
    prompt: str


BATCH_JOB_TTL_SECONDS = 48 * 60 * 60  # 48 hours


class BatchJobStatus(StrEnum):
    PREPARING = "PREPARING"  # YOLO + batch file upload in progress (pre-submission)
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"  # read from stored jobs; nothing sets it
    EXPIRED = "EXPIRED"


WITH_GEMINI = frozenset({BatchJobStatus.PENDING, BatchJobStatus.RUNNING})
UNDER_WAY = WITH_GEMINI | {BatchJobStatus.PREPARING}


class BatchJobInfo(BaseModel):
    job_name: str | None = None  # None during PREPARING (no Gemini batch yet)
    user_id: str
    content_hash: str
    total_pages: int
    submitted_at: str
    status: BatchJobStatus
    title: str | None
    content_type: str
    file_size: int
    pages_requested: list[int]  # all pages the user wants in the final document
    pages_submitted: list[int] | None = None  # pages sent to Gemini (None = all, for in-flight jobs pre-deploy)
    figure_urls_by_page: dict[int, list[str]]
    is_public: bool
    prompt_hash: str | None = None  # the reader's own extraction prompt, None for the server's
    poll_count: int = 0
    document_id: str | None = None
    error: str | None = None
    # Stored by a gateway from before batches were kept per reader
    by_file_alone: bool = Field(default=False, exclude=True)


@dataclass(frozen=True)
class _Store:
    key_prefix: str
    active_set: str


_BY_READER = _Store("batch_job:", "active_batch_jobs_by_reader")
# An older gateway polls and writes these for as long as it runs beside this one during a deploy.
_BY_FILE_ALONE = _Store("batch:", "active_batch_jobs")


def _place(job: BatchJobInfo) -> tuple[_Store, str]:
    if job.by_file_alone:
        return _BY_FILE_ALONE, job.content_hash
    return _BY_READER, _reader_and_file(job.user_id, job.content_hash)


def _reader_and_file(user_id: str, content_hash: str) -> str:
    return f"{user_id}:{content_hash}"


async def _load(redis: Redis, store: _Store, job_id: str) -> BatchJobInfo | None:
    data = await redis.get(store.key_prefix + job_id)
    if data is None:
        return None
    job = BatchJobInfo.model_validate_json(data)
    job.by_file_alone = store is _BY_FILE_ALONE
    return job


async def get_batch_job(redis: Redis, user_id: str, content_hash: str) -> BatchJobInfo | None:
    if job := await _load(redis, _BY_READER, _reader_and_file(user_id, content_hash)):
        return job
    job = await _load(redis, _BY_FILE_ALONE, content_hash)
    return job if job and job.user_id == user_id else None


async def save_batch_job(redis: Redis, job: BatchJobInfo) -> None:
    """Store the job in place of any other its reader has for the same file."""
    key = _BY_READER.key_prefix + _reader_and_file(job.user_id, job.content_hash)
    await redis.set(key, job.model_dump_json(), ex=BATCH_JOB_TTL_SECONDS)
    replaced = await _load(redis, _BY_FILE_ALONE, job.content_hash)
    if replaced and replaced.user_id == job.user_id:
        await redis.delete(_BY_FILE_ALONE.key_prefix + job.content_hash)
        await remove_from_active_set(redis, replaced)


async def update_batch_job(redis: Redis, job: BatchJobInfo) -> bool:
    """Store what became of a batch. An ended batch is polled no more and gives its reservation back.

    False, with nothing written, if the record is no longer this batch's to change: the reader submitted
    the file again, or another gateway ended the batch.
    """
    store, job_id = _place(job)
    key = store.key_prefix + job_id

    async def write(pipe: Any) -> bool:
        stored = await _load(pipe, store, job_id)
        pipe.multi()
        if stored is None or _submission(stored) != _submission(job) or not _outranks(job, stored):
            return False
        pipe.set(key, job.model_dump_json(), ex=BATCH_JOB_TTL_SECONDS)
        if job.status not in UNDER_WAY:
            pipe.srem(store.active_set, job_id)
            pipe.hdel(reservations_key(job.user_id), job.content_hash)
        return True

    # ty: the stubs do not have it
    return await redis.transaction(write, key, value_from_callable=True)  # ty: ignore[unresolved-attribute]


def _submission(job: BatchJobInfo) -> tuple[str | None, str]:
    return job.job_name, job.submitted_at


def _outranks(job: BatchJobInfo, stored: BatchJobInfo) -> bool:
    """A batch ends once, but one gateway's document stands against another's failure to read the results."""
    return stored.status in UNDER_WAY or (job.document_id is not None and stored.document_id is None)


async def add_to_active_set(redis: Redis, job: BatchJobInfo) -> None:
    store, job_id = _place(job)
    await redis.sadd(store.active_set, job_id)


async def remove_from_active_set(redis: Redis, job: BatchJobInfo) -> None:
    store, job_id = _place(job)
    await redis.srem(store.active_set, job_id)


async def list_pending_batch_jobs(redis: Redis) -> list[BatchJobInfo]:
    """List all batch jobs that need polling."""
    jobs = []
    for store in (_BY_READER, _BY_FILE_ALONE):
        for member in await redis.smembers(store.active_set):
            job = await _load(redis, store, member.decode())
            if job and job.status in WITH_GEMINI:
                jobs.append(job)
            elif job is None:
                # Stale entry — job expired via TTL but Set wasn't cleaned
                await redis.srem(store.active_set, member)
    return jobs


def _map_gemini_state_to_status(state_name: str) -> BatchJobStatus:
    mapping = {
        "JOB_STATE_PENDING": BatchJobStatus.PENDING,
        "JOB_STATE_RUNNING": BatchJobStatus.RUNNING,
        "JOB_STATE_SUCCEEDED": BatchJobStatus.SUCCEEDED,
        "JOB_STATE_FAILED": BatchJobStatus.FAILED,
        "JOB_STATE_EXPIRED": BatchJobStatus.EXPIRED,
    }
    return mapping.get(state_name, BatchJobStatus.FAILED)


def _build_jsonl_line(page_idx: int, page_pdf_bytes: bytes, prompt: str) -> str:
    pdf_base64 = base64.b64encode(page_pdf_bytes).decode("ascii")
    request_obj = {
        "key": f"page_{page_idx}",
        "request": {
            "contents": [
                {"parts": [{"inline_data": {"mime_type": "application/pdf", "data": pdf_base64}}]},
                {"parts": [{"text": prompt}]},
            ]
        },
    }
    return json.dumps(request_obj, separators=(",", ":"))


def _write_batch_jsonl(page_requests: list[BatchPageRequest], output_path: Path) -> None:
    with open(output_path, "w") as f:
        for req in page_requests:
            line = _build_jsonl_line(req["page_idx"], req["page_pdf_bytes"], req["prompt"])
            f.write(line + "\n")


async def submit_batch_job(
    client: genai.Client,
    redis: Redis,
    user_id: str,
    content_hash: str,
    model: str,
    page_requests: list[BatchPageRequest],
    title: str | None,
    content_type: str,
    file_size: int,
    is_public: bool,
    pages_requested: list[int],
    pages_submitted: list[int],
    figure_urls_by_page: dict[int, list[str]],
    prompt_hash: str | None,
) -> BatchJobInfo:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
        jsonl_path = Path(f.name)

    _write_batch_jsonl(page_requests, jsonl_path)
    jsonl_size = jsonl_path.stat().st_size
    logger.info(f"Batch JSONL: {jsonl_size} bytes, {len(page_requests)} requests")

    try:
        uploaded_file = await client.aio.files.upload(
            file=str(jsonl_path),
            config=types.UploadFileConfig(
                display_name=f"yapit-batch-{content_hash[:16]}",
                mime_type="application/jsonl",
            ),
        )
        assert uploaded_file.name is not None
        logger.info(f"Batch file uploaded: {uploaded_file.name}")

        batch_job = await client.aio.batches.create(
            model=model,
            src=uploaded_file.name,
            config=types.CreateBatchJobConfigDict(display_name=f"yapit:{content_hash[:16]}"),
        )
    finally:
        jsonl_path.unlink(missing_ok=True)

    assert batch_job.name is not None
    assert batch_job.state is not None

    job_info = BatchJobInfo(
        job_name=batch_job.name,
        user_id=user_id,
        content_hash=content_hash,
        total_pages=len(pages_requested),
        submitted_at=datetime.now(UTC).isoformat(),
        status=_map_gemini_state_to_status(batch_job.state.name),
        title=title,
        content_type=content_type,
        file_size=file_size,
        is_public=is_public,
        pages_requested=pages_requested,
        pages_submitted=pages_submitted,
        figure_urls_by_page=figure_urls_by_page,
        prompt_hash=prompt_hash,
    )

    # In this order a gateway stopped in between leaves no batch that is with Gemini and polled by no one
    await add_to_active_set(redis, job_info)
    await save_batch_job(redis, job_info)

    logger.info(f"Batch job submitted: {job_info.job_name} ({len(page_requests)} pages)")
    await log_event(
        "batch_job_submitted",
        user_id=user_id,
        data={
            "job_name": job_info.job_name,
            "content_hash": content_hash,
            "total_pages": len(page_requests),
            "jsonl_size": jsonl_size,
        },
    )

    return job_info


async def poll_batch_job(
    client: genai.Client,
    redis: Redis,
    job: BatchJobInfo,
) -> tuple[BatchJobInfo, types.BatchJob]:
    """Returns (updated job info, raw Gemini BatchJob) so callers can access
    dest.file_name without re-fetching. That a batch ended is left to the caller to store, with its outcome.
    """
    old_status = job.status
    assert job.job_name is not None, "Cannot poll a job without a Gemini batch name"
    batch_job = await client.aio.batches.get(name=job.job_name)

    assert batch_job.state is not None
    job.status = _map_gemini_state_to_status(batch_job.state.name)
    job.poll_count += 1

    if job.status in WITH_GEMINI:
        await update_batch_job(redis, job)

    if job.status != old_status:
        logger.info(f"Batch job {job.job_name}: {old_status} → {job.status} (poll #{job.poll_count})")

    return job, batch_job


@dataclass
class BatchResult:
    key: str | None
    response: types.GenerateContentResponse | None
    error: str | None


async def get_batch_results(
    client: genai.Client,
    batch_job: types.BatchJob,
) -> list[BatchResult]:
    """Download and parse results from a completed file-based batch job.

    File-based jobs store results in a JSONL file (batch_job.dest.file_name),
    not in inlined_responses.
    """
    assert batch_job.dest is not None
    assert batch_job.dest.file_name is not None, "File-based batch job should have dest.file_name on completion"

    result_bytes = await client.aio.files.download(
        file=batch_job.dest.file_name,
    )
    result_text = result_bytes.decode("utf-8")

    results: list[BatchResult] = []
    for line in filter(None, result_text.split("\n")):
        entry = json.loads(line)
        key = entry.get("key")
        if "response" in entry:
            response = types.GenerateContentResponse.model_validate(entry["response"])
            results.append(BatchResult(key=key, response=response, error=None))
        else:
            error_msg = str(entry.get("error") or entry.get("status") or "Unknown error")
            results.append(BatchResult(key=key, response=None, error=error_msg))

    return results
