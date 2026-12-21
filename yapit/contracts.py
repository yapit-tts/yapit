"""Contracts for Redis keys, queues, and job processing."""

import uuid
from typing import Annotated, Final

import annotated_types
from pydantic import BaseModel, ConfigDict, Field

TTS_INFLIGHT: Final[str] = "tts:inflight:{hash}"
# The job whose result finalized the variant, or "open:<job_id>" for the one job queued since to
# synthesize it again. Outlives every job for the variant that can still be queued or in flight.
TTS_FINALIZED: Final[str] = "tts:finalized:{hash}"
TTS_FINALIZED_TTL_S: Final[int] = 24 * 3600
# A variant whose synthesis came back with no audio (whitespace, markup): playback skips it, a job counts
# it as prepared, and an export leaves it out. No TTL: an export needs it for as long as the audio around it
# stays cached, and it is a few bytes.
TTS_SKIPPED: Final[str] = "tts:skipped:{hash}"
TTS_SUBSCRIBERS: Final[str] = "tts:subscribers:{hash}"
TTS_CURSOR: Final[str] = "tts:cursor:{user_id}:{document_id}"
TTS_PENDING: Final[str] = "tts:pending:{user_id}:{document_id}"

# The bitrates the cached Ogg Opus is written at: Kokoro's worker, and the gateway's transcode of OpenAI-compatible TTS
KOKORO_OPUS_BITRATE: Final[int] = 32_000
OPENAI_TTS_OPUS_BITRATE: Final[int] = 96_000

# Rate limiting
RATELIMIT_EXTRACTION: Final[str] = "ratelimit:extraction:{user_id}"
MAX_CONCURRENT_EXTRACTIONS: Final[int] = 10
RATELIMIT_TTS: Final[str] = "ratelimit:tts:{user_id}"
MAX_TTS_BLOCKS_PER_MINUTE: Final[int] = 300

# Document storage limits (bytes) - DB text only (original_text + structured_content)
MAX_STORAGE_GUEST: Final[int] = 10 * 1024 * 1024  # 10MB
MAX_STORAGE_FREE: Final[int] = 50 * 1024 * 1024  # 50MB
MAX_STORAGE_PAID: Final[int] = 500 * 1024 * 1024  # 500MB

MAX_EXTRACTION_PROMPT_LENGTH: Final[int] = 50_000

# The most pages a PDF processor extracts, and so the longest page range a document request can name
MAX_DOCUMENT_PAGES: Final[int] = 10_000

# Document metadata field widths
MAX_DOCUMENT_TITLE_LENGTH: Final[int] = 500
MAX_DOCUMENT_FILE_NAME_LENGTH: Final[int] = 255
MAX_DOCUMENT_URL_LENGTH: Final[int] = 2000

# Queue structure (sorted set + hashes for efficient eviction)
TTS_QUEUE: Final[str] = "tts:queue:{model}"  # sorted set: job_id -> timestamp
TTS_JOBS: Final[str] = "tts:jobs"  # hash: job_id -> job_json
TTS_JOB_INDEX: Final[str] = "tts:job_index"  # hash: "user_id:doc_id:block_idx" -> job_id

TTS_RESULTS: Final[str] = "tts:results"
TTS_BILLING_STREAM: Final[str] = "tts:billing:stream"
TTS_BILLING_GROUP: Final[str] = "billing-consumers"
TTS_BILLING_CONSUMER: Final[str] = "billing-consumer"
TTS_AUDIO_CACHE: Final[str] = "tts:audio:{hash}"
TTS_TIMESTAMPS_CACHE: Final[str] = "tts:timestamps:{hash}"
TTS_PERSIST: Final[str] = "tts:persist"
TTS_PROCESSING: Final[str] = "tts:processing:{worker_id}"
TTS_DLQ: Final[str] = "tts:dlq:{model}"

# Background audio jobs (yapit/gateway/audio_job.py), one per user
AUDIO_JOB: Final[str] = "tts:audio_job:{user_id}"  # hash: the user's latest job: its id, spec and status
AUDIO_JOB_AWAITED: Final[str] = "tts:audio_job:{job_id}:awaited"  # hash: variant_hash -> "position:job_id"
AUDIO_JOB_LOST: Final[str] = "tts:audio_job:{job_id}:lost"  # list: positions to queue again
AUDIO_JOB_NEXT: Final[str] = "tts:audio_job:{job_id}:next"  # int: how many of the job's blocks were taken
AUDIO_JOB_WAITERS: Final[str] = "tts:audio_job_waiters:{hash}"  # set: "user_id:job_id" of each job awaiting it
AUDIO_JOBS_RUNNING: Final[str] = "tts:audio_jobs_running"  # set: user_ids
AUDIO_JOB_WAKE: Final[str] = "tts:audio_job_wake"  # list: user_ids whose job may queue more

YOLO_QUEUE: Final[str] = "yolo:queue"  # sorted set: job_id -> timestamp
YOLO_JOBS: Final[str] = "yolo:jobs"  # hash: job_id -> job_json
YOLO_PROCESSING: Final[str] = "yolo:processing:{worker_id}"
YOLO_DLQ: Final[str] = "yolo:dlq"
YOLO_RESULT: Final[str] = "yolo:result:{job_id}"  # list for BRPOP result delivery


def get_queue_name(model: str) -> str:
    return TTS_QUEUE.format(model=model)


def parse_queue_name(queue_name: str) -> tuple[str, str | None]:
    """Parse queue_name like 'tts:queue:kokoro' into (queue_type, model_slug)."""
    parts = queue_name.split(":")
    queue_type = parts[0]
    model_slug = parts[2] if len(parts) > 2 else None
    return queue_type, model_slug


def get_pubsub_channel(user_id: str, document_id: str | uuid.UUID) -> str:
    return f"tts:done:{user_id}:{document_id}"


class SynthesisParameters(BaseModel):
    """Parameters for TTS synthesis."""

    model: str
    voice: str
    text: str
    kwargs: dict = Field(default_factory=dict)  # additional parameters for the worker

    model_config = ConfigDict(frozen=True)


class SynthesisJob(BaseModel):
    """Job pushed to queue, processed by workers."""

    job_id: uuid.UUID
    variant_hash: str
    user_id: str
    document_id: uuid.UUID
    block_idx: int
    model_slug: str
    voice_slug: str
    usage_multiplier: float  # From TTSModel, for billing without DB query on finalize

    synthesis_parameters: SynthesisParameters

    model_config = ConfigDict(frozen=True)


class SynthesisResult(BaseModel):
    audio: Annotated[bytes, annotated_types.MaxLen(10 * 1024 * 1024)]
    duration_ms: int
    word_timestamps_json: str | None = None


class WorkerResult(BaseModel):
    """Pushed to tts:results by workers. Contains everything for finalization."""

    job_id: uuid.UUID
    variant_hash: str
    user_id: str
    document_id: uuid.UUID
    block_idx: int
    model_slug: str
    voice_slug: str
    text_length: int
    usage_multiplier: float

    worker_id: str
    processing_time_ms: int
    queue_wait_ms: int

    audio_base64: str | None = None
    duration_ms: int | None = None
    word_timestamps_json: str | None = None
    error: str | None = None
    error_detail: str | None = None


def build_tts_dlq_error(job_json: str, error: str, worker_id: str = "dlq") -> "WorkerResult":
    """Build a WorkerResult error for a TTS job heading to DLQ."""
    job = SynthesisJob.model_validate_json(job_json)
    return WorkerResult(
        job_id=job.job_id,
        variant_hash=job.variant_hash,
        user_id=job.user_id,
        document_id=job.document_id,
        block_idx=job.block_idx,
        model_slug=job.model_slug,
        voice_slug=job.voice_slug,
        text_length=len(job.synthesis_parameters.text),
        usage_multiplier=job.usage_multiplier,
        worker_id=worker_id,
        processing_time_ms=0,
        queue_wait_ms=0,
        error=error,
    )


class YoloJob(BaseModel):
    """YOLO detection job pushed to queue.

    Worker receives single-page PDF bytes, renders the page, runs detection,
    crops detected figures, and returns everything in YoloResult.
    """

    job_id: uuid.UUID
    page_pdf_base64: str  # single-page PDF bytes

    model_config = ConfigDict(frozen=True)


class DetectedFigure(BaseModel):
    """A figure detected by YOLO, with cropped image data."""

    bbox: tuple[float, float, float, float]  # x1, y1, x2, y2 normalized 0-1
    confidence: float
    width_pct: float
    row_group: str | None = None
    cropped_image_base64: str  # cropped PNG bytes


class YoloResult(BaseModel):
    """YOLO detection result including rendered page dimensions and cropped figures."""

    job_id: uuid.UUID
    figures: list[DetectedFigure]
    page_width: int | None  # rendered dimensions, None on error
    page_height: int | None
    worker_id: str
    processing_time_ms: int
    queue_wait_ms: int | None = None  # None from a worker older than the field, and on a result the gateway made
    error: str | None = None
