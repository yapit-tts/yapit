"""Redis operations for the pull-based job queues.

The gateway pushes jobs, requeues stuck ones and moves them to the DLQ; TTS and
YOLO workers pull and track them. Job types and processing logic live with the
callers.
"""

import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial

import redis.asyncio as redis
from loguru import logger
from redis.exceptions import RedisError


@dataclass
class QueueConfig:
    """Configuration for a job queue."""

    queue_name: str  # sorted set: job_id -> score, lowest pulled first
    jobs_key: str  # hash: job_id -> {retry_count, job}
    processing_pattern: str | None = None  # e.g. "tts:processing:{worker_id}" (only needed for workers)
    results_key: str | None = None  # list for result queue (TTS), None for direct key storage (YOLO)
    job_index_key: str | None = None  # hash for deduplication index (TTS only)


@dataclass
class PulledJob:
    """A job pulled from the queue."""

    job_id: str
    raw_job: bytes
    retry_count: int
    queued_at: float
    score: float


async def push_job(
    client: redis.Redis,
    config: QueueConfig,
    job_id: str,
    raw_job: bytes,
    score: float,
    index_key: str | None = None,
) -> None:
    """Push a job to the queue.

    Args:
        client: Redis client
        config: Queue configuration
        job_id: Unique job identifier
        raw_job: Serialized job data (caller handles serialization)
        score: Position in the queue; workers pull the lowest score first. A timestamp, so
            a job scored in the future waits behind every job pushed before that time.
        index_key: Optional key for job index (for deduplication/eviction)
    """
    job_wrapper = json.dumps({"retry_count": 0, "job": raw_job.decode(), "queued_at": time.time()})

    await client.hset(config.jobs_key, job_id, job_wrapper)
    if index_key and config.job_index_key:
        await client.hset(config.job_index_key, index_key, job_id)
    await client.zadd(config.queue_name, {job_id: score})


async def pull_job(
    client: redis.Redis,
    config: QueueConfig,
    timeout: float = 5.0,
) -> PulledJob | None:
    """Pull a job from the queue.

    Uses BZPOPMIN for atomic pop from sorted set, then fetches job data from hash.

    Returns:
        PulledJob with job_id, raw_job bytes, retry_count, and queued_at timestamp.
        None if no job available within timeout.
    """

    async def pull(stop: str) -> PulledJob | None:
        result = await client.bzpopmin([config.queue_name, stop], timeout=timeout)
        if result is None or result[0] == stop.encode():
            return None

        _, job_id_bytes, score = result
        job_id = job_id_bytes.decode()

        wrapper_json = await client.hget(config.jobs_key, job_id)
        if wrapper_json is None:
            # Job was evicted before we could process it
            logger.debug(f"Job {job_id} evicted before processing")
            return None

        await client.hdel(config.jobs_key, job_id)

        wrapper = json.loads(wrapper_json)
        return PulledJob(
            job_id=job_id,
            raw_job=wrapper["job"].encode(),
            retry_count=wrapper["retry_count"],
            queued_at=wrapper.get("queued_at", time.time()),
            score=score,
        )

    put_back = partial(put_back_job, client, config)
    return await _take_or_put_back(client, pull, lambda stop: client.zadd(stop, {"": 0}), put_back)


async def put_back_job(client: redis.Redis, config: QueueConfig, pulled: PulledJob) -> None:
    """Leave a pulled job on its queue as it was before the pull."""
    wrapper = {
        "retry_count": pulled.retry_count,
        "job": pulled.raw_job.decode(),
        "queued_at": pulled.queued_at,
    }
    await client.hset(config.jobs_key, pulled.job_id, json.dumps(wrapper))
    await client.zadd(config.queue_name, {pulled.job_id: pulled.score})


async def pop_entry(client: redis.Redis, key: str, timeout: int) -> bytes | None:
    """Pop the entry that has been in a list the longest, waiting up to `timeout` seconds for one."""

    async def pop(stop: str) -> bytes | None:
        result = await client.brpop([key, stop], timeout=timeout)
        return None if result is None or result[0] == stop.encode() else result[1]

    async def put_back(entry: bytes) -> None:
        await client.rpush(key, entry)

    return await _take_or_put_back(client, pop, lambda stop: client.lpush(stop, ""), put_back)


async def _take_or_put_back[T](
    client: redis.Redis,
    take: Callable[[str], Awaitable[T | None]],
    end_wait: Callable[[str], Awaitable[object]],
    put_back: Callable[[T], Awaitable[object]],
) -> T | None:
    """Take something off a queue; when cancelled, leave the queue as if nothing had waited on it.

    Redis serves a blocked client until it notices that the connection is gone, so a pop abandoned
    on this side alone can still take an entry, which then nobody has.

    Args:
        take: Waits on its queue and on the stop key it is given, whichever has an entry first
        end_wait: Puts an entry under the stop key
    """
    stop = f"stop:{uuid.uuid4()}"
    taking = asyncio.ensure_future(take(stop))
    try:
        return await asyncio.shield(taking)
    except asyncio.CancelledError:
        with contextlib.suppress(RedisError):
            await end_wait(stop)
            if (taken := await taking) is not None:
                await put_back(taken)
            await client.delete(stop)
        raise


async def track_processing(
    client: redis.Redis,
    processing_key: str,
    job_id: str,
    raw_job: bytes,
    retry_count: int,
    score: float,
    queue_name: str,
    dlq_key: str,
) -> None:
    """Track a job as being processed.

    Stores processing entry with timestamp for visibility timeout scanning.
    Includes queue_name, dlq_key and the job's score so the scanner can requeue it
    where it was without parsing the job.
    """
    entry = json.dumps(
        {
            "processing_started": time.time(),
            "retry_count": retry_count,
            "score": score,
            "job": raw_job.decode(),
            "queue_name": queue_name,
            "dlq_key": dlq_key,
        }
    )
    await client.hset(processing_key, job_id, entry)


async def requeue_job(
    client: redis.Redis,
    queue_name: str,
    jobs_key: str,
    job_id: str,
    raw_job: bytes,
    retry_count: int,
    score: float,
) -> None:
    """Requeue a job with incremented retry count, at the score it was pulled with.

    Called by visibility scanner when a job times out.
    """
    new_retry_count = retry_count + 1
    job_wrapper = json.dumps({"retry_count": new_retry_count, "job": raw_job.decode(), "queued_at": time.time()})

    await client.hset(jobs_key, job_id, job_wrapper)
    await client.zadd(queue_name, {job_id: score})
    logger.info(f"Re-queued job {job_id}, retry_count={new_retry_count}")


DLQ_TTL_SECONDS = 7 * 24 * 3600  # 7 days


async def move_to_dlq(
    client: redis.Redis,
    dlq_key: str,
    job_id: str,
    raw_job: bytes,
    retry_count: int,
) -> None:
    """Move a job to the dead letter queue.

    DLQ expires 7 days after the last entry — preserves evidence for investigation
    while preventing unbounded growth from systematic failures.
    """
    entry = json.dumps(
        {
            "job_id": job_id,
            "job": raw_job.decode(),
            "retry_count": retry_count,
            "moved_at": time.time(),
        }
    )
    await client.lpush(dlq_key, entry)
    await client.expire(dlq_key, DLQ_TTL_SECONDS)
    logger.error(f"Job {job_id} moved to DLQ after {retry_count} retries")
