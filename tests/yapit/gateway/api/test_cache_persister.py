"""Finished audio on its way from Redis into the audio cache on disk."""

import asyncio

from tests.deadline import NEVER_S
from yapit.contracts import TTS_AUDIO_CACHE, TTS_PERSIST, TTS_TIMESTAMPS_CACHE
from yapit.gateway import cache_persister
from yapit.gateway.cache_persister import run_cache_persister

from .test_playback import running


async def finish(redis, variant_hash: str, audio: bytes | None, timestamps: bytes | None = None) -> None:
    if audio is not None:
        await redis.set(TTS_AUDIO_CACHE.format(hash=variant_hash), audio)
    if timestamps is not None:
        await redis.set(TTS_TIMESTAMPS_CACHE.format(hash=variant_hash), timestamps)
    await redis.lpush(TTS_PERSIST, variant_hash)


async def test_finished_audio_and_its_word_timestamps_reach_the_disk(app, persisted, monkeypatch):
    redis, cache = app.state.redis_client, app.state.audio_cache
    monkeypatch.setattr(cache_persister, "MAX_BATCH", 2)
    await finish(redis, "one", b"OggS one", b"[]")
    await finish(redis, "expired", None)
    await finish(redis, "two", b"OggS two")

    async with running(run_cache_persister(redis, cache)):
        await persisted(2)

    assert await cache.batch_retrieve(["one", "one:ts", "two", "expired"]) == {
        "one": b"OggS one",
        "one:ts": b"[]",
        "two": b"OggS two",
    }


async def test_audio_that_finishes_after_a_quiet_time_is_still_persisted(app, persisted, monkeypatch):
    redis, cache = app.state.redis_client, app.state.audio_cache
    monkeypatch.setattr(cache_persister, "BLOCK_S", 0.01)
    await finish(redis, "expired", None)
    quiet = asyncio.Event()

    class Redis:
        """The real one, saying when a wait for work has come back with none."""

        def __getattr__(self, name):
            return getattr(redis, name)

        async def brpop(self, *args, **kwargs):
            work = await redis.brpop(*args, **kwargs)
            if work is None:
                quiet.set()
            return work

    async with running(run_cache_persister(Redis(), cache)):
        await asyncio.wait_for(quiet.wait(), timeout=NEVER_S)
        await finish(redis, "late", b"OggS")
        await persisted(1)

    assert await cache.exists("late")
