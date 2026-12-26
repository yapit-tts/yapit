"""Finished audio on its way from Redis into the audio cache on disk."""

import asyncio
from types import SimpleNamespace

import pytest

from tests.deadline import NEVER_S
from yapit.contracts import TTS_AUDIO_CACHE, TTS_PERSIST, TTS_TIMESTAMPS_CACHE
from yapit.gateway import backoff, cache_persister
from yapit.gateway.cache_persister import run_cache_persister

from .test_playback import running
from .test_tts_queue import StandingStill, stop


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


@pytest.mark.parametrize("command", ["rpop", "mget", "store"])
async def test_a_batch_being_written_as_the_gateway_stops_reaches_the_disk(app, command):
    redis, cache = app.state.redis_client, app.state.audio_cache
    owner = cache if command == "store" else redis
    under_way = asyncio.Event()

    async def answered_as_it_stops(*args, **options):
        answer = await getattr(owner, command)(*args, **options)
        under_way.set()
        await asyncio.sleep(0)
        return answer

    calls = {command: answered_as_it_stops}
    await finish(redis, "one", b"OggS one")
    await finish(redis, "two", b"OggS two")
    persister = asyncio.create_task(run_cache_persister(StandingStill(redis, **calls), StandingStill(cache, **calls)))
    await asyncio.wait_for(under_way.wait(), timeout=NEVER_S)
    await stop(persister)

    assert await cache.batch_retrieve(["one", "two"]) == {"one": b"OggS one", "two": b"OggS two"}


async def test_a_batch_whose_write_fails_as_the_gateway_stops_is_left_for_the_next(app):
    redis = app.state.redis_client
    writing, full = asyncio.Event(), asyncio.Event()

    async def disk_is_full():
        writing.set()
        await full.wait()
        raise OSError("database or disk is full")

    await finish(redis, "one", b"OggS one")
    await finish(redis, "two", b"OggS two")
    persister = asyncio.create_task(
        run_cache_persister(redis, StandingStill(app.state.audio_cache, commit=disk_is_full))
    )
    await asyncio.wait_for(writing.wait(), timeout=NEVER_S)
    asyncio.get_running_loop().call_soon(full.set)
    await stop(persister)

    assert [await redis.rpop(TTS_PERSIST), await redis.rpop(TTS_PERSIST)] == [b"one", b"two"]


async def test_audio_whose_write_failed_is_written_once_the_disk_has_room(app, persisted, monkeypatch):
    redis, cache = app.state.redis_client, app.state.audio_cache
    outcomes = iter([OSError("database or disk is full"), None])

    async def full_at_first():
        if failure := next(outcomes):
            raise failure
        await cache.commit()

    monkeypatch.setattr(backoff, "asyncio", SimpleNamespace(sleep=lambda _seconds: asyncio.sleep(0)))
    await finish(redis, "one", b"OggS one")
    async with running(run_cache_persister(redis, StandingStill(cache, commit=full_at_first))):
        await persisted(1)

    assert await cache.exists("one")
