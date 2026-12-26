"""Drains tts:persist, batch-writes audio from Redis to SQLite.

Same drain-on-wake pattern as the billing consumer: a blocking pop waits until one
arrives, RPOP drains the rest, then one SQLite transaction for the whole batch.
"""

import asyncio
import contextlib
import time

from loguru import logger
from redis.asyncio import Redis
from redis.exceptions import RedisError

from yapit.contracts import TTS_AUDIO_CACHE, TTS_PERSIST, TTS_TIMESTAMPS_CACHE
from yapit.gateway.backoff import Backoff
from yapit.gateway.cache import Cache
from yapit.gateway.metrics import log_error, log_event
from yapit.queue import pop_entry

MAX_BATCH = 200
BLOCK_S = 5


async def run_cache_persister(redis: Redis, cache: Cache) -> None:
    logger.info("Cache persister starting")

    backoff = Backoff()
    while True:
        try:
            first = await pop_entry(redis, TTS_PERSIST, timeout=BLOCK_S)
            if first is None:
                continue

            hashes = [first.decode()]
            persisting = asyncio.create_task(_persist_batch(redis, cache, hashes))
            try:
                await asyncio.shield(persisting)
            except asyncio.CancelledError:
                try:
                    await persisting
                except Exception as e:
                    with contextlib.suppress(RedisError):
                        await redis.rpush(TTS_PERSIST, *reversed(hashes))
                    logger.exception(f"Cache persister error while stopping: {e}")
                    await log_error(f"Cache persister error while stopping: {e}")
                raise

            backoff.reset()

        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f"Cache persister error: {e}")
            await log_error(f"Cache persister error: {e}")
            await backoff.sleep()


async def _persist_batch(redis: Redis, cache: Cache, hashes: list[str]) -> None:
    """Add what else is waiting to `hashes`, then write the audio of them all to the cache."""
    while len(hashes) < MAX_BATCH:
        raw = await redis.rpop(TTS_PERSIST)
        if raw is None:
            break
        hashes.append(raw.decode())

    audio_values = await redis.mget([TTS_AUDIO_CACHE.format(hash=h) for h in hashes])
    ts_values = await redis.mget([TTS_TIMESTAMPS_CACHE.format(hash=h) for h in hashes])

    start = time.time()
    persisted = 0
    for variant_hash, audio, ts_json in zip(hashes, audio_values, ts_values):
        if audio is None:
            continue
        await cache.store(variant_hash, audio, commit=False)
        if ts_json:
            await cache.store(f"{variant_hash}:ts", ts_json, commit=False)
        persisted += 1
    await cache.commit()
    batch_ms = int((time.time() - start) * 1000)

    if persisted:
        await log_event(
            "cache_persisted",
            data={"batch_size": persisted, "batch_ms": batch_ms},
        )
