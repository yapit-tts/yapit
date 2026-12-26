"""Drains tts:persist, batch-writes audio from Redis to SQLite.

Same drain-on-wake pattern as the billing consumer: a blocking pop waits until one
arrives, RPOP drains the rest, then one SQLite transaction for the whole batch.
"""

import asyncio
import time

from loguru import logger
from redis.asyncio import Redis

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
            hashes = await _collect_batch(redis)
            if not hashes:
                continue

            audio_keys = [TTS_AUDIO_CACHE.format(hash=h) for h in hashes]
            ts_keys = [TTS_TIMESTAMPS_CACHE.format(hash=h) for h in hashes]
            audio_values = await redis.mget(audio_keys)
            ts_values = await redis.mget(ts_keys)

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

            backoff.reset()

        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f"Cache persister error: {e}")
            await log_error(f"Cache persister error: {e}")
            await backoff.sleep()


async def _collect_batch(redis: Redis) -> list[str]:
    first = await pop_entry(redis, TTS_PERSIST, timeout=BLOCK_S)
    if first is None:
        return []

    hashes = [first.decode()]
    while len(hashes) < MAX_BATCH:
        raw = await redis.rpop(TTS_PERSIST)
        if raw is None:
            break
        hashes.append(raw.decode())
    return hashes
