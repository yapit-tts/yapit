"""Background audio jobs: synthesize a chosen set of a document's blocks with no tab open.

A job keeps at most SLICE_SIZE of its variants in the queue, so none waits past its in-flight
marker's lifetime. Each result for a variant a job awaits makes the result consumer push the job's
user onto AUDIO_JOB_WAKE; the feeder blocks on that list and queues the job's next blocks through
request_synthesis, behind listeners (background=True). A user has at most one running job.

A job's progress is keyed by its id, so a top-up still running for a job that has since been
cancelled and replaced writes only to that job's keys.
"""

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlmodel import select

from yapit.contracts import (
    AUDIO_JOB,
    AUDIO_JOB_AWAITED,
    AUDIO_JOB_LOST,
    AUDIO_JOB_NEXT,
    AUDIO_JOB_WAITERS,
    AUDIO_JOB_WAKE,
    AUDIO_JOBS_RUNNING,
    TTS_AUDIO_CACHE,
    TTS_INFLIGHT,
    TTS_JOBS,
    TTS_SKIPPED,
    TTS_SUBSCRIBERS,
    SynthesisJob,
    get_pubsub_channel,
    get_queue_name,
)
from yapit.gateway.backoff import Backoff
from yapit.gateway.cache import Cache
from yapit.gateway.config import Settings
from yapit.gateway.db import create_session
from yapit.gateway.deps import get_model, get_voice
from yapit.gateway.domain_models import BlockVariant, Document, readable_by
from yapit.gateway.exceptions import ResourceNotFoundError
from yapit.gateway.metrics import log_error
from yapit.gateway.synthesis import (
    INFLIGHT_TTL_S,
    CachedResult,
    ErrorResult,
    QueuedResult,
    record_evicted,
    request_synthesis,
)
from yapit.queue import pop_entry

SLICE_SIZE = 16
STATE_TTL_S = 24 * 3600
# Backstop for a wake that never comes: a result lost with the gateway, or a marker that expired.
RECONCILE_INTERVAL_S = 60
MAX_WAKE_BATCH = 200


class AudioJobStatus(StrEnum):
    running = "running"
    done = "done"
    cancelled = "cancelled"
    usage_limit = "usage_limit"
    failed = "failed"


class BlockRange(BaseModel):
    first_block: int = Field(ge=0)
    last_block: int = Field(ge=0)  # inclusive
    title: str = Field(max_length=500)


class AudioJobSpec(BaseModel):
    document_id: uuid.UUID
    model: str
    voice: str
    voice_parameters: dict
    ranges: list[BlockRange]
    blocks: list[int]  # audio block indices, ascending, each once
    texts: list[str]  # the text of each of blocks, so no step of the job parses the document again


@dataclass(frozen=True)
class AudioJob:
    id: str
    spec: AudioJobSpec
    status: AudioJobStatus
    error: str | None


class AudioJobState(BaseModel):
    document_id: uuid.UUID
    model: str
    voice: str
    ranges: list[BlockRange]
    status: AudioJobStatus
    error: str | None
    total_blocks: int
    cached_blocks: int
    pending_blocks: list[int] = Field(description="The job's audio block indices whose audio is not cached yet")


class WSAudioJob(BaseModel):
    """The document's job as it stands, sent to the tabs its user has open on the document."""

    type: Literal["audio_job"] = "audio_job"
    document_id: uuid.UUID
    job: AudioJobState | None


def block_indices(ranges: list[BlockRange]) -> list[int]:
    return sorted({idx for r in ranges for idx in range(r.first_block, r.last_block + 1)})


def variant_hashes(spec: AudioJobSpec) -> list[str]:
    return [
        BlockVariant.get_hash(text=text, model_slug=spec.model, voice_slug=spec.voice, parameters=spec.voice_parameters)
        for text in spec.texts
    ]


async def prepared_mask(redis: Redis, cache: Cache, hashes: list[str]) -> list[bool]:
    """Whether each variant is prepared, in the order of hashes: its audio is cached, or it has none to cache."""
    async with redis.pipeline(transaction=False) as pipe:
        for h in hashes:
            pipe.exists(TTS_AUDIO_CACHE.format(hash=h), TTS_SKIPPED.format(hash=h))
        in_redis = await pipe.execute()
    in_cache = await cache.batch_exists([h for h, hot in zip(hashes, in_redis) if not hot])
    return [bool(hot) or h in in_cache for h, hot in zip(hashes, in_redis)]


async def job_state(redis: Redis, cache: Cache, job: AudioJob) -> AudioJobState:
    cached = await prepared_mask(redis, cache, variant_hashes(job.spec))
    return AudioJobState(
        document_id=job.spec.document_id,
        model=job.spec.model,
        voice=job.spec.voice,
        ranges=job.spec.ranges,
        status=job.status,
        error=job.error,
        total_blocks=len(job.spec.blocks),
        cached_blocks=sum(cached),
        pending_blocks=[idx for idx, hit in zip(job.spec.blocks, cached) if not hit],
    )


async def document_job(redis: Redis, user_id: str, document_id: uuid.UUID) -> AudioJob | None:
    """The user's job, if it is over this document."""
    job = await load_job(redis, user_id)
    return job if job is not None and job.spec.document_id == document_id else None


async def publish_job_state(redis: Redis, cache: Cache, user_id: str, document_id: uuid.UUID) -> None:
    job = await document_job(redis, user_id, document_id)
    message = WSAudioJob(document_id=document_id, job=await job_state(redis, cache, job) if job else None)
    await redis.publish(get_pubsub_channel(user_id, document_id), message.model_dump_json())


async def start_job(redis: Redis, user_id: str, spec: AudioJobSpec) -> bool:
    """Record a running job and wake the feeder to queue its first slice. False if one already runs."""
    if not await redis.sadd(AUDIO_JOBS_RUNNING, user_id):
        return False
    job_key = AUDIO_JOB.format(user_id=user_id)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.delete(job_key)
        pipe.hset(
            job_key,
            mapping={"id": uuid.uuid4().hex, "spec": spec.model_dump_json(), "status": AudioJobStatus.running.value},
        )
        pipe.expire(job_key, STATE_TTL_S)
        pipe.lpush(AUDIO_JOB_WAKE, user_id)
        await pipe.execute()
    return True


async def load_job(redis: Redis, user_id: str) -> AudioJob | None:
    fields = await redis.hgetall(AUDIO_JOB.format(user_id=user_id))
    if not fields:
        return None
    error = fields.get(b"error")
    return AudioJob(
        id=fields[b"id"].decode(),
        spec=AudioJobSpec.model_validate_json(fields[b"spec"]),
        status=AudioJobStatus(fields[b"status"].decode()),
        error=error.decode() if error else None,
    )


async def cancel_job(redis: Redis, user_id: str) -> None:
    """Stop the job queueing, and take its queued blocks off the queue where no one else waits on them."""
    job = await load_job(redis, user_id)
    if job is None or not await _finish(redis, user_id, job.id, AudioJobStatus.cancelled):
        return
    awaited_key = AUDIO_JOB_AWAITED.format(job_id=job.id)
    for variant_hash, entry in (await redis.hgetall(awaited_key)).items():
        _, queued_job_id = _parse_awaited(entry)
        await _withdraw(redis, _waiter(user_id, job.id), job.spec.model, variant_hash.decode(), queued_job_id)
    await redis.delete(awaited_key, AUDIO_JOB_LOST.format(job_id=job.id))


async def run_audio_job_feeder(redis: Redis, cache: Cache, settings: Settings) -> None:
    logger.info("Audio job feeder starting")

    backoff = Backoff()
    last_reconcile = 0.0
    while True:
        try:
            for user_id in await _collect_wakes(redis):
                await _logged(user_id, feed_job(redis, cache, settings, user_id))
            if time.monotonic() - last_reconcile >= RECONCILE_INTERVAL_S:
                await _reconcile(redis, cache, settings)
                last_reconcile = time.monotonic()
            backoff.reset()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f"Audio job feeder error: {e}")
            await log_error(f"Audio job feeder error: {e}")
            await backoff.sleep()


async def feed_job(redis: Redis, cache: Cache, settings: Settings, user_id: str) -> None:
    """Top the job up, then tell its tabs where it stands.

    Every top-up follows a result the job awaited, or a reconcile, so it is when the job's progress changed.
    """
    await top_up(redis, cache, settings, user_id)
    job = await load_job(redis, user_id)
    if job is not None:
        await publish_job_state(redis, cache, user_id, job.spec.document_id)


async def _logged(user_id: str, work: Awaitable[None]) -> None:
    """One job's failure is the next reconcile's to retry, not every other job's to wait on."""
    try:
        await work
    except Exception as e:
        logger.bind(user_id=user_id).exception(f"Audio job top-up failed: {e}")
        await log_error(f"Audio job top-up failed: {e}", user_id=user_id)


async def top_up(redis: Redis, cache: Cache, settings: Settings, user_id: str) -> None:
    """Queue the job's next blocks until SLICE_SIZE of its variants are in flight."""
    job = await load_job(redis, user_id)
    if job is None:
        await redis.srem(AUDIO_JOBS_RUNNING, user_id)
        return
    if job.status != AudioJobStatus.running:
        return
    spec = job.spec
    awaited_key = AUDIO_JOB_AWAITED.format(job_id=job.id)
    lost_key = AUDIO_JOB_LOST.format(job_id=job.id)
    next_key = AUDIO_JOB_NEXT.format(job_id=job.id)
    waiter = _waiter(user_id, job.id)
    await redis.expire(AUDIO_JOB.format(user_id=user_id), STATE_TTL_S)

    async with create_session() as db:
        access = (
            await db.exec(select(Document.user_id, Document.is_public).where(Document.id == spec.document_id))
        ).first()
        if access is None or not readable_by(user_id, owner_id=access[0], is_public=access[1]):
            await _finish(redis, user_id, job.id, AudioJobStatus.failed, "The document is no longer available")
            return
        try:
            model = await get_model(db, spec.model)
            voice = await get_voice(db, spec.model, spec.voice)
        except ResourceNotFoundError as e:
            await _finish(redis, user_id, job.id, AudioJobStatus.failed, str(e))
            return

        exhausted = False
        while await redis.hlen(awaited_key) < SLICE_SIZE:
            retried = await redis.lpop(lost_key)
            position = int(retried) if retried is not None else await redis.incr(next_key) - 1
            if position >= len(spec.blocks):
                exhausted = True
                break
            block_idx, text = spec.blocks[position], spec.texts[position]
            variant_hash = BlockVariant.get_hash(
                text=text, model_slug=model.slug, voice_slug=voice.slug, parameters=voice.parameters
            )
            if await redis.hexists(awaited_key, variant_hash):
                continue

            # Registered before the request, so a result that lands during it still wakes this job
            await redis.hset(awaited_key, variant_hash, f"{position}:")
            await redis.sadd(AUDIO_JOB_WAITERS.format(hash=variant_hash), waiter)
            await redis.expire(AUDIO_JOB_WAITERS.format(hash=variant_hash), STATE_TTL_S)
            result = await request_synthesis(
                db=db,
                redis=redis,
                cache=cache,
                user_id=user_id,
                text=text,
                model=model,
                voice=voice,
                billing_enabled=settings.billing_enabled,
                document_id=spec.document_id,
                block_idx=block_idx,
                track_for_websocket=False,
                background=True,
            )
            queued_job_id = result.job_id if isinstance(result, QueuedResult) else None
            if queued_job_id is not None:
                await redis.hset(awaited_key, variant_hash, f"{position}:{queued_job_id}")
                # A result of another job for the variant may have cleared the waiters during the request
                await redis.sadd(AUDIO_JOB_WAITERS.format(hash=variant_hash), waiter)
            # After the write above: a cancel that ends the job later finds the queued job id and withdraws it
            if not await _is_current(redis, user_id, job.id):
                await _withdraw(redis, waiter, spec.model, variant_hash, queued_job_id or "")
                await redis.expire(awaited_key, STATE_TTL_S)
                return
            if isinstance(result, CachedResult | ErrorResult):
                await redis.hdel(awaited_key, variant_hash)
                await redis.srem(AUDIO_JOB_WAITERS.format(hash=variant_hash), waiter)
                if isinstance(result, ErrorResult):
                    await _finish(redis, user_id, job.id, AudioJobStatus.usage_limit, result.error)
                    return

    if exhausted and await redis.hlen(awaited_key) == 0 and await redis.llen(lost_key) == 0:
        missing = len(spec.blocks) - sum(await prepared_mask(redis, cache, variant_hashes(spec)))
        if missing:
            # Settled but not prepared: its synthesis failed, or the cache let it go before the job ended
            error = f"{missing} of the blocks have no audio. Generate the audio again to make them"
            await _finish(redis, user_id, job.id, AudioJobStatus.failed, error)
        else:
            await _finish(redis, user_id, job.id, AudioJobStatus.done)


async def _collect_wakes(redis: Redis) -> set[str]:
    first = await pop_entry(redis, AUDIO_JOB_WAKE, timeout=RECONCILE_INTERVAL_S)
    if first is None:
        return set()
    more = await redis.rpop(AUDIO_JOB_WAKE, MAX_WAKE_BATCH - 1) or []
    return {first.decode(), *(raw.decode() for raw in more)}


async def _reconcile(redis: Redis, cache: Cache, settings: Settings) -> None:
    """Settle what no wake reported, then top up every running job."""
    for raw_user in await redis.smembers(AUDIO_JOBS_RUNNING):
        user_id = raw_user.decode()
        await _logged(user_id, _reconcile_job(redis, cache, settings, user_id))


async def _reconcile_job(redis: Redis, cache: Cache, settings: Settings, user_id: str) -> None:
    """Settle the variants the job awaits, then top it up.

    One that is cached is forgotten. One whose job still waits in the queue gets its
    in-flight marker renewed, so a slow queue never outlives it. One with neither a queued job nor a
    marker was lost (with the gateway, or a worker), and goes back to the job to be queued again.
    """
    job = await load_job(redis, user_id)
    if job is not None:
        awaited_key = AUDIO_JOB_AWAITED.format(job_id=job.id)
        awaited = {raw_hash.decode(): entry for raw_hash, entry in (await redis.hgetall(awaited_key)).items()}
        prepared = await prepared_mask(redis, cache, list(awaited))
        for (variant_hash, entry), is_prepared in zip(awaited.items(), prepared):
            position, job_id = _parse_awaited(entry)
            inflight_key = TTS_INFLIGHT.format(hash=variant_hash)
            if is_prepared:
                await redis.hdel(awaited_key, variant_hash)
            elif job_id and await redis.hexists(TTS_JOBS, job_id):
                held = await redis.set(inflight_key, job_id, ex=INFLIGHT_TTL_S, nx=True)
                if not held and await redis.get(inflight_key) == job_id.encode():
                    await redis.expire(inflight_key, INFLIGHT_TTL_S)
            elif not await redis.exists(inflight_key):
                await redis.hdel(awaited_key, variant_hash)
                await redis.rpush(AUDIO_JOB_LOST.format(job_id=job.id), position)
    await feed_job(redis, cache, settings, user_id)


def _waiter(user_id: str, job_id: str) -> str:
    """A job's member of AUDIO_JOB_WAITERS."""
    return f"{user_id}:{job_id}"


def _parse_awaited(entry: bytes) -> tuple[int, str]:
    """An awaited entry is "<position in spec.blocks>:<queued job id, empty if it joined another's>"."""
    position, job_id = entry.decode().split(":", 1)
    return int(position), job_id


async def _is_current(redis: Redis, user_id: str, job_id: str) -> bool:
    """Whether the job is still running and still the user's: not ended, nor replaced by their next one."""
    async with redis.pipeline(transaction=True) as pipe:
        pipe.sismember(AUDIO_JOBS_RUNNING, user_id)
        pipe.hget(AUDIO_JOB.format(user_id=user_id), "id")
        running, current = await pipe.execute()
    return bool(running) and current == job_id.encode()


# Ends the job if it is still the user's running one, and lets its progress expire with it.
_FINISH = """
if redis.call('HGET', KEYS[1], 'id') ~= ARGV[1] or redis.call('SREM', KEYS[2], ARGV[2]) == 0 then return 0 end
redis.call('HSET', KEYS[1], 'status', ARGV[3], 'error', ARGV[4])
for i = 3, #KEYS do redis.call('EXPIRE', KEYS[i], ARGV[5]) end
redis.call('EXPIRE', KEYS[1], ARGV[5])
return 1
"""


async def _finish(redis: Redis, user_id: str, job_id: str, status: AudioJobStatus, error: str | None = None) -> bool:
    """End the job with this status. False if it had already ended, or is no longer the user's."""
    ended = await redis.eval(
        _FINISH,
        5,
        AUDIO_JOB.format(user_id=user_id),
        AUDIO_JOBS_RUNNING,
        AUDIO_JOB_AWAITED.format(job_id=job_id),
        AUDIO_JOB_LOST.format(job_id=job_id),
        AUDIO_JOB_NEXT.format(job_id=job_id),
        job_id,
        user_id,
        status.value,
        error or "",
        STATE_TTL_S,
    )
    if ended:
        logger.bind(user_id=user_id).info(f"Audio job ended: {status.value}")
    return bool(ended)


# Takes a queued job block off the queue unless a listener or another audio job waits on its variant,
# or a worker already pulled it.
_WITHDRAW = """
redis.call('SREM', KEYS[5], ARGV[2])
if ARGV[1] == '' then return 0 end
if redis.call('SCARD', KEYS[4]) > 0 or redis.call('SCARD', KEYS[5]) > 0 then return 0 end
if redis.call('ZREM', KEYS[1], ARGV[1]) == 0 then return 0 end
local wrapper = redis.call('HGET', KEYS[2], ARGV[1])
redis.call('HDEL', KEYS[2], ARGV[1])
if redis.call('GET', KEYS[3]) == ARGV[1] then redis.call('DEL', KEYS[3]) end
return wrapper
"""


async def _withdraw(redis: Redis, waiter: str, model_slug: str, variant_hash: str, job_id: str) -> None:
    wrapper = await redis.eval(
        _WITHDRAW,
        5,
        get_queue_name(model_slug),
        TTS_JOBS,
        TTS_INFLIGHT.format(hash=variant_hash),
        TTS_SUBSCRIBERS.format(hash=variant_hash),
        AUDIO_JOB_WAITERS.format(hash=variant_hash),
        job_id,
        waiter,
    )
    if wrapper:
        record_evicted(SynthesisJob.model_validate_json(json.loads(wrapper)["job"]), "audio_job_cancelled")
