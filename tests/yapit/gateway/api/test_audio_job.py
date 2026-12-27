"""Background audio jobs, driven at the HTTP API with a stub worker standing in for Kokoro.

The stub worker pulls from the real queue and hands each result to the real result consumer; the
feeder's step is the real feed_job, run for every wake the result consumer pushed. Each test steps
them by hand, so the queue's order is observed exactly rather than raced.
"""

import asyncio
import base64
import datetime as dt
import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import select

from tests.deadline import NEVER_S
from yapit.contracts import (
    AUDIO_JOB,
    AUDIO_JOB_AWAITED,
    AUDIO_JOB_WAKE,
    AUDIO_JOBS_RUNNING,
    TTS_AUDIO_CACHE,
    TTS_BILLING_STREAM,
    TTS_INFLIGHT,
    TTS_JOBS,
    TTS_PENDING,
    SynthesisJob,
    WorkerResult,
    get_pubsub_channel,
    get_queue_name,
)
from yapit.gateway import audio_job, backoff, metrics
from yapit.gateway.api.v1.ws import WSCursorMoved, WSSynthesizeRequest, _handle_cursor_moved, _handle_synthesize
from yapit.gateway.audio_job import SLICE_SIZE, _reconcile, feed_job, publish_job_state, run_audio_job_feeder
from yapit.gateway.auth import User, authenticate, authenticate_optional
from yapit.gateway.config import get_settings
from yapit.gateway.db import create_session
from yapit.gateway.domain_models import (
    Document,
    Plan,
    PlanTier,
    SubscriptionStatus,
    TTSModel,
    UsagePeriod,
    UserSubscription,
    Voice,
)
from yapit.gateway.exceptions import ResourceNotFoundError
from yapit.gateway.result_consumer import _process_result
from yapit.queue import QueueConfig, pull_job

from .conftest import DEFAULT_TEST_USER

QUEUE = get_queue_name("kokoro")
QUEUE_CONFIG = QueueConfig(queue_name=QUEUE, jobs_key=TTS_JOBS)


@pytest.fixture
def settings(app):
    return app.dependency_overrides[get_settings]().model_copy(update={"billing_enabled": False})


async def create_document(client, blocks: int, of: str = "book") -> uuid.UUID:
    content = "\n\n".join(f"Paragraph {i} of the {of} is read aloud." for i in range(blocks))
    response = await client.post("/v1/documents/text", json={"content": content})
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


async def start(client, document_id, first: int, last: int):
    return await client.post(
        f"/v1/documents/{document_id}/audio-job",
        json={
            "model": "kokoro",
            "voice": "af_heart",
            "ranges": [{"first_block": first, "last_block": last, "title": "Chapter 1"}],
        },
    )


class Pipeline:
    """The queue's consumers, stepped one result at a time."""

    def __init__(self, app, settings):
        self.redis = app.state.redis_client
        self.cache = app.state.audio_cache
        self.settings = settings
        self.synthesized: list[SynthesisJob] = []

    async def queued_jobs(self) -> list[SynthesisJob]:
        """The queue's jobs, in the order workers pull them."""
        job_ids = await self.redis.zrange(QUEUE, 0, -1)
        wrappers = [await self.redis.hget(TTS_JOBS, job_id) for job_id in job_ids]
        assert all(wrappers), "a queued job id has no job"
        return [SynthesisJob.model_validate_json(json.loads(w)["job"]) for w in wrappers if w]

    async def pull(self) -> SynthesisJob | None:
        if not await self.redis.zcard(QUEUE):
            return None
        pulled = await pull_job(self.redis, QUEUE_CONFIG, timeout=NEVER_S)
        assert pulled is not None, "a queued job id has no job"
        return SynthesisJob.model_validate_json(pulled.raw_job)

    async def finish(self, job: SynthesisJob, error: str | None = None, silent: bool = False) -> None:
        """The worker's result for a job, then the feeder's step for every job it woke."""
        self.synthesized.append(job)
        await _process_result(self.redis, _result_of(job, error, silent))
        await self.feed()

    async def feed(self) -> None:
        while (raw := await self.redis.rpop(AUDIO_JOB_WAKE)) is not None:
            await feed_job(self.redis, self.cache, self.settings, raw.decode())

    async def run(self, max_queued_job_blocks: list[int] | None = None) -> None:
        """Work the queue until it is empty, noting how many job blocks were queued before each pull."""
        await self.feed()
        while True:
            if max_queued_job_blocks is not None:
                max_queued_job_blocks.append(len(await self.queued_jobs()))
            job = await self.pull()
            if job is None:
                return
            await self.finish(job)


def _result_of(job: SynthesisJob, error: str | None, silent: bool) -> WorkerResult:
    has_audio = error is None and not silent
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
        worker_id="stub",
        processing_time_ms=1,
        queue_wait_ms=1,
        audio_base64=base64.b64encode(f"OggS {job.variant_hash}".encode()).decode() if has_audio else None,
        duration_ms=1000 if has_audio else None,
        error=error,
    )


@pytest.fixture
def pipeline(app, settings):
    return Pipeline(app, settings)


@contextmanager
def signed_in_as(app, user_id: str):
    user = User(id=user_id, is_anonymous=False)
    app.dependency_overrides[authenticate] = lambda: user
    app.dependency_overrides[authenticate_optional] = lambda: user
    try:
        yield
    finally:
        app.dependency_overrides[authenticate] = lambda: DEFAULT_TEST_USER
        app.dependency_overrides[authenticate_optional] = lambda: DEFAULT_TEST_USER


async def subscribe(user_id: str, server_kokoro_characters: int | None) -> None:
    now = datetime.now(tz=dt.UTC)
    async with create_session() as session:
        plan = Plan(tier=PlanTier.basic, name="Basic", server_kokoro_characters=server_kokoro_characters)
        session.add(plan)
        await session.flush()
        subscription = UserSubscription(
            user_id=user_id,
            plan_id=plan.id,
            status=SubscriptionStatus.active,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
        session.add(subscription)
        session.add(
            UsagePeriod(
                user_id=user_id,
                period_start=subscription.current_period_start,
                period_end=subscription.current_period_end,
            )
        )
        await session.commit()


async def billed_blocks(redis) -> list[int]:
    entries = await redis.xrange(TTS_BILLING_STREAM)
    return sorted(json.loads(fields[b"data"])["block_idx"] for _, fields in entries)


async def test_a_500_block_job_never_queues_more_than_a_slice_and_caches_every_block(client, kokoro, pipeline):
    document_id = await create_document(client, 500)

    response = await start(client, document_id, 0, 499)
    assert response.status_code == 201, response.text
    assert response.json()["total_blocks"] == 500

    queued_before_each_pull: list[int] = []
    await pipeline.run(queued_before_each_pull)

    assert max(queued_before_each_pull) == SLICE_SIZE == 16
    assert len(pipeline.synthesized) == 500
    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"], job["total_blocks"]) == ("done", 500, 500)


async def test_a_block_cached_before_the_job_is_not_billed(client, kokoro, pipeline, app):
    document_id = await create_document(client, 30)
    await start(client, document_id, 0, 9)
    await pipeline.run()

    response = await start(client, document_id, 0, 19)
    assert response.json()["cached_blocks"] == 10
    await pipeline.run()

    assert await billed_blocks(app.state.redis_client) == list(range(20))


async def test_a_listener_is_pulled_before_every_job_block_queued(client, kokoro, pipeline, app, settings):
    document_id = await create_document(client, 120)
    await start(client, document_id, 0, 99)
    await pipeline.feed()
    assert len(await pipeline.queued_jobs()) == 16

    await listen(app, settings, document_id, block_idx=110)

    assert [job.block_idx for job in await pipeline.queued_jobs()][:2] == [110, 0]


async def test_a_block_playback_asks_for_while_its_job_block_waits_is_moved_up(client, kokoro, pipeline, app, settings):
    document_id = await create_document(client, 50)
    await start(client, document_id, 0, 49)
    await pipeline.feed()

    await listen(app, settings, document_id, block_idx=12)

    queue_order = [job.block_idx for job in await pipeline.queued_jobs()]
    assert queue_order[0] == 12
    assert len(queue_order) == 16


class FakeWebSocket:
    async def send_json(self, data) -> None:
        pass


async def listen(app, settings, document_id: uuid.UUID, block_idx: int) -> None:
    """Playback asking for a block, as the WebSocket's synthesize message does."""
    await _handle_synthesize(
        FakeWebSocket(),
        WSSynthesizeRequest(document_id=document_id, block_indices=[block_idx], model="kokoro", voice="af_heart"),
        DEFAULT_TEST_USER,
        app.state.redis_client,
        app.state.audio_cache,
        settings,
    )


async def test_a_block_a_worker_already_took_is_not_queued_again_when_playback_asks_for_it(
    client, kokoro, pipeline, app, settings
):
    document_id = await create_document(client, 30)
    await start(client, document_id, 0, 29)
    await pipeline.feed()
    taken = await pipeline.pull()
    assert taken is not None

    await listen(app, settings, document_id, block_idx=taken.block_idx)

    assert taken.block_idx not in [job.block_idx for job in await pipeline.queued_jobs()]
    await pipeline.finish(taken)
    await pipeline.run()
    assert sorted(job.block_idx for job in pipeline.synthesized) == list(range(30))


async def test_a_block_gone_from_the_cache_since_it_was_synthesized_is_synthesized_again(
    client, kokoro, pipeline, app, settings
):
    redis = app.state.redis_client
    document_id = await create_document(client, 5)
    await listen(app, settings, document_id, block_idx=0)
    await pipeline.run()
    variant_hash = pipeline.synthesized[0].variant_hash
    await redis.delete(TTS_AUDIO_CACHE.format(hash=variant_hash))

    await listen(app, settings, document_id, block_idx=0)
    await pipeline.run()

    assert await redis.exists(TTS_AUDIO_CACHE.format(hash=variant_hash))
    assert await billed_blocks(redis) == [0, 0]


async def test_a_second_job_is_refused_while_one_runs(client, kokoro):
    first = await create_document(client, 40)
    second = await create_document(client, 40)
    assert (await start(client, first, 0, 39)).status_code == 201

    assert (await start(client, second, 0, 39)).status_code == 409


async def test_a_job_on_an_unlimited_plan_runs_to_its_last_block(client, kokoro, app):
    await subscribe(DEFAULT_TEST_USER.id, server_kokoro_characters=None)
    settings = app.dependency_overrides[get_settings]()
    pipeline = Pipeline(app, settings)
    earlier = await create_document(client, 40)
    await start(client, earlier, 0, 39)
    await pipeline.run()
    document_id = await create_document(client, 50)

    assert (await start(client, document_id, 0, 49)).status_code == 201
    await pipeline.run()

    # Both documents' paragraphs read the same text, so the second job synthesizes only blocks 40 to 49
    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"], len(pipeline.synthesized)) == ("done", 50, 50)


async def test_a_job_whose_usage_runs_out_queues_nothing_further(client, kokoro, app, session):
    await subscribe(DEFAULT_TEST_USER.id, server_kokoro_characters=100_000)
    pipeline = Pipeline(app, app.dependency_overrides[get_settings]())
    document_id = await create_document(client, 50)
    await start(client, document_id, 0, 49)
    await pipeline.feed()

    usage = (await session.exec(select(UsagePeriod))).one()
    usage.server_kokoro_characters = 100_000
    await session.commit()
    await pipeline.run()

    assert len(pipeline.synthesized) == 16
    assert (await client.get(f"/v1/documents/{document_id}/audio-job")).json()["status"] == "usage_limit"


async def test_a_job_whose_voice_is_deactivated_queues_nothing_further(client, kokoro, pipeline, session):
    document_id = await create_document(client, 50)
    await start(client, document_id, 0, 49)
    await pipeline.feed()

    voice = await session.get(Voice, kokoro.id)
    assert voice is not None
    voice.is_active = False
    await session.commit()
    await pipeline.run()

    assert len(pipeline.synthesized) == 16
    assert (await client.get(f"/v1/documents/{document_id}/audio-job")).json()["status"] == "failed"


async def test_a_job_over_a_document_its_user_can_no_longer_read_queues_nothing_further(client, kokoro, pipeline, app):
    document_id = await create_document(client, 50)
    await client.patch(f"/v1/documents/{document_id}", json={"is_public": True})
    with signed_in_as(app, "second-reader"):
        await start(client, document_id, 0, 49)
    await pipeline.feed()

    await client.patch(f"/v1/documents/{document_id}", json={"is_public": False})
    await pipeline.run()

    assert len(pipeline.synthesized) == SLICE_SIZE
    # Public again only so the second reader can read the job's state
    await client.patch(f"/v1/documents/{document_id}", json={"is_public": True})
    with signed_in_as(app, "second-reader"):
        job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["error"]) == ("failed", "The document is no longer available")


async def test_cancel_takes_the_jobs_waiting_blocks_off_the_queue(client, kokoro, pipeline):
    document_id = await create_document(client, 50)
    await start(client, document_id, 0, 49)
    await pipeline.feed()
    in_progress = await pipeline.pull()
    assert in_progress is not None

    assert (await client.delete(f"/v1/documents/{document_id}/audio-job")).status_code == 204
    assert await pipeline.queued_jobs() == []

    await pipeline.finish(in_progress)
    await pipeline.run()
    assert await pipeline.queued_jobs() == []
    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"]) == ("cancelled", 1)


async def test_cancel_records_each_block_it_takes_off_the_queue_as_evicted(client, kokoro, pipeline, metrics_events):
    document_id = await create_document(client, 50)
    await start(client, document_id, 0, 49)
    await pipeline.feed()
    queued = {job.block_idx for job in await pipeline.queued_jobs()}
    assert queued

    await client.delete(f"/v1/documents/{document_id}/audio-job")

    evicted = [e for e in metrics_events() if e["event_type"] == "synthesis_evicted"]
    assert {e["block_idx"] for e in evicted} == queued
    assert {(e["document_id"], e["data"]["reason"]) for e in evicted} == {(str(document_id), "audio_job_cancelled")}


async def billed_documents(redis) -> set[uuid.UUID]:
    entries = await redis.xrange(TTS_BILLING_STREAM)
    return {uuid.UUID(json.loads(fields[b"data"])["document_id"]) for _, fields in entries}


async def test_a_job_cancelled_and_replaced_while_its_block_is_queued_queues_nothing_more_of_it(
    client, kokoro, pipeline, app, monkeypatch
):
    cancelled = await create_document(client, 30)
    document_id = await create_document(client, 20, of="essay")
    request_synthesis = audio_job.request_synthesis

    async def cancel_and_start_another_meanwhile(**kwargs):
        monkeypatch.setattr(audio_job, "request_synthesis", request_synthesis)
        assert (await client.delete(f"/v1/documents/{cancelled}/audio-job")).status_code == 204
        assert (await start(client, document_id, 0, 19)).status_code == 201
        return await request_synthesis(**kwargs)

    await start(client, cancelled, 0, 29)
    monkeypatch.setattr(audio_job, "request_synthesis", cancel_and_start_another_meanwhile)
    await pipeline.run()

    assert {job.document_id for job in pipeline.synthesized} == {document_id}
    assert await billed_documents(app.state.redis_client) == {document_id}
    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"], len(pipeline.synthesized)) == ("done", 20, 20)


async def test_a_job_cancelled_and_replaced_while_its_top_up_reads_the_database_leaves_the_next_job_whole(
    client, kokoro, pipeline, monkeypatch
):
    cancelled = await create_document(client, 30)
    document_id = await create_document(client, 20, of="essay")
    get_voice = audio_job.get_voice

    async def cancel_and_start_another_meanwhile(*args, **kwargs):
        monkeypatch.setattr(audio_job, "get_voice", get_voice)
        await client.delete(f"/v1/documents/{cancelled}/audio-job")
        await start(client, document_id, 0, 19)
        return await get_voice(*args, **kwargs)

    await start(client, cancelled, 0, 29)
    monkeypatch.setattr(audio_job, "get_voice", cancel_and_start_another_meanwhile)
    await pipeline.run()

    assert {job.document_id for job in pipeline.synthesized} == {document_id}
    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"], len(pipeline.synthesized)) == ("done", 20, 20)


async def test_a_replaced_jobs_top_up_that_ends_it_leaves_the_next_job_running(client, kokoro, pipeline, monkeypatch):
    cancelled = await create_document(client, 30)
    document_id = await create_document(client, 20, of="essay")
    get_voice = audio_job.get_voice

    async def start_another_and_lose_the_voice(*args, **kwargs):
        monkeypatch.setattr(audio_job, "get_voice", get_voice)
        await client.delete(f"/v1/documents/{cancelled}/audio-job")
        await start(client, document_id, 0, 19)
        raise ResourceNotFoundError("Voice", "af_heart")

    await start(client, cancelled, 0, 29)
    monkeypatch.setattr(audio_job, "get_voice", start_another_and_lose_the_voice)
    await pipeline.run()

    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"]) == ("done", 20)


async def test_a_cancel_just_after_the_top_up_checks_its_job_takes_the_block_off_the_queue(
    client, kokoro, pipeline, monkeypatch
):
    document_id = await create_document(client, 30)
    is_current = audio_job._is_current

    async def cancel_once_checked(*args):
        monkeypatch.setattr(audio_job, "_is_current", is_current)
        current = await is_current(*args)
        await client.delete(f"/v1/documents/{document_id}/audio-job")
        return current

    await start(client, document_id, 0, 29)
    monkeypatch.setattr(audio_job, "_is_current", cancel_once_checked)
    await pipeline.feed()

    assert await pipeline.queued_jobs() == []
    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"]) == ("cancelled", 0)


def evicted_blocks(events: list[dict]) -> list[int]:
    return sorted(e["block_idx"] for e in events if e["event_type"] == "synthesis_evicted")


async def test_cancel_leaves_a_block_a_listener_waits_on(client, kokoro, pipeline, app, settings, metrics_events):
    document_id = await create_document(client, 50)
    await start(client, document_id, 0, 49)
    await pipeline.feed()
    await listen(app, settings, document_id, block_idx=7)

    await client.delete(f"/v1/documents/{document_id}/audio-job")

    assert [job.block_idx for job in await pipeline.queued_jobs()] == [7]
    assert 7 not in evicted_blocks(metrics_events())


async def test_cancel_leaves_the_blocks_another_users_job_awaits(client, kokoro, pipeline, app, metrics_events):
    document_id = await create_document(client, 10)
    await client.patch(f"/v1/documents/{document_id}", json={"is_public": True})
    await start(client, document_id, 0, 9)
    with signed_in_as(app, "second-reader"):
        await start(client, document_id, 0, 9)
    await pipeline.feed()

    await client.delete(f"/v1/documents/{document_id}/audio-job")
    assert evicted_blocks(metrics_events()) == []
    await pipeline.run()

    assert len(pipeline.synthesized) == 10
    with signed_in_as(app, "second-reader"):
        job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"]) == ("done", 10)


async def test_two_jobs_over_the_same_blocks_synthesize_and_bill_each_block_once(client, kokoro, pipeline, app):
    document_id = await create_document(client, 10)
    await client.patch(f"/v1/documents/{document_id}", json={"is_public": True})
    await start(client, document_id, 0, 9)
    with signed_in_as(app, "second-reader"):
        await start(client, document_id, 0, 9)
    await pipeline.feed()

    await pipeline.run()

    assert len(pipeline.synthesized) == 10
    assert await billed_blocks(app.state.redis_client) == list(range(10))
    for user_id in (DEFAULT_TEST_USER.id, "second-reader"):
        with signed_in_as(app, user_id):
            assert (await client.get(f"/v1/documents/{document_id}/audio-job")).json()["status"] == "done"


async def test_a_cursor_move_leaves_a_block_a_job_awaits_in_the_queue(
    client, kokoro, pipeline, app, settings, metrics_events
):
    document_id = await create_document(client, 30)
    await listen(app, settings, document_id, block_idx=3)
    await start(client, document_id, 0, 9)
    await pipeline.feed()

    await _handle_cursor_moved(
        WSCursorMoved(document_id=document_id, cursor=20),
        DEFAULT_TEST_USER,
        app.state.redis_client,
    )

    pending = TTS_PENDING.format(user_id=DEFAULT_TEST_USER.id, document_id=document_id)
    assert not await app.state.redis_client.exists(pending)
    assert 3 in [job.block_idx for job in await pipeline.queued_jobs()]
    assert 3 not in evicted_blocks(metrics_events())
    await pipeline.run()
    assert (await client.get(f"/v1/documents/{document_id}/audio-job")).json()["cached_blocks"] == 10


async def test_a_cursor_move_records_each_block_it_takes_off_the_queue_as_evicted_and_not_one_a_worker_took(
    client, kokoro, pipeline, app, settings, metrics_events
):
    document_id = await create_document(client, 30)
    for block_idx in (3, 4, 5):
        await listen(app, settings, document_id, block_idx=block_idx)
    taken = await pipeline.pull()
    assert taken is not None

    await _handle_cursor_moved(
        WSCursorMoved(document_id=document_id, cursor=20),
        DEFAULT_TEST_USER,
        app.state.redis_client,
    )

    evicted = [e for e in metrics_events() if e["event_type"] == "synthesis_evicted"]
    assert sorted((e["block_idx"], e["data"]["reason"]) for e in evicted) == [
        (block_idx, "cursor_moved") for block_idx in (3, 4, 5) if block_idx != taken.block_idx
    ]


async def test_a_job_whose_queued_blocks_were_lost_with_the_gateway_queues_them_again(client, kokoro, pipeline, app):
    redis = app.state.redis_client
    document_id = await create_document(client, 40)
    await start(client, document_id, 0, 39)
    await pipeline.feed()
    for job in await pipeline.queued_jobs():
        await redis.zrem(QUEUE, str(job.job_id))
        await redis.hdel(TTS_JOBS, str(job.job_id))
        await redis.delete(TTS_INFLIGHT.format(hash=job.variant_hash))

    await _reconcile(redis, app.state.audio_cache, pipeline.settings)
    await pipeline.run()

    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"]) == ("done", 40)


async def test_a_job_block_that_outwaits_its_marker_keeps_its_place_in_the_slice(client, kokoro, pipeline, app):
    redis = app.state.redis_client
    document_id = await create_document(client, 40)
    await start(client, document_id, 0, 39)
    await pipeline.feed()
    queued = await pipeline.queued_jobs()
    for job in queued:
        await redis.delete(TTS_INFLIGHT.format(hash=job.variant_hash))

    await _reconcile(redis, app.state.audio_cache, pipeline.settings)

    assert await pipeline.queued_jobs() == queued
    for job in queued:
        assert await redis.get(TTS_INFLIGHT.format(hash=job.variant_hash)) == str(job.job_id).encode()


async def test_a_block_the_worker_fails_does_not_stall_the_job(client, kokoro, pipeline):
    document_id = await create_document(client, 30)
    await start(client, document_id, 0, 29)
    await pipeline.feed()
    failing = await pipeline.pull()
    assert failing is not None

    await pipeline.finish(failing, error="Synthesis failed")
    await pipeline.run()

    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"], job["pending_blocks"]) == ("failed", 29, [failing.block_idx])
    assert job["error"].startswith("1 of the blocks have no audio")


async def test_a_block_with_no_audio_to_synthesize_counts_as_prepared(client, kokoro, pipeline, app):
    document_id = await create_document(client, 30)
    await start(client, document_id, 0, 29)
    await pipeline.feed()
    silent = await pipeline.pull()
    assert silent is not None

    await pipeline.finish(silent, silent=True)
    await pipeline.run()

    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"], job["pending_blocks"]) == ("done", 30, [])
    assert (await estimate(client, document_id))["uncached_characters"] == [0] * 30
    assert await billed_blocks(app.state.redis_client) == [i for i in range(30) if i != silent.block_idx]


async def test_the_feeder_queues_a_new_jobs_first_slice(client, kokoro, app, settings):
    document_id = await create_document(client, 30)
    feeder = asyncio.create_task(run_audio_job_feeder(app.state.redis_client, app.state.audio_cache, settings))
    try:
        await start(client, document_id, 0, 29)
        pulled = await pull_job(app.state.redis_client, QUEUE_CONFIG, timeout=NEVER_S)
    finally:
        feeder.cancel()
        await asyncio.gather(feeder, return_exceptions=True)

    assert pulled is not None
    assert SynthesisJob.model_validate_json(pulled.raw_job).block_idx == 0


@contextmanager
def feeding(app, settings):
    """The feeder as the gateway runs it."""
    feeder = asyncio.create_task(run_audio_job_feeder(app.state.redis_client, app.state.audio_cache, settings))
    try:
        yield
    finally:
        feeder.cancel()


async def pull_next(app) -> SynthesisJob:
    pulled = await pull_job(app.state.redis_client, QUEUE_CONFIG, timeout=NEVER_S)
    assert pulled is not None, "nothing was queued"
    return SynthesisJob.model_validate_json(pulled.raw_job)


async def test_the_feeder_finds_a_job_nothing_woke_it_for(client, kokoro, app, settings, monkeypatch):
    """As after a restart of the gateway: it looks through the running jobs each time no wake came for a while."""
    monkeypatch.setattr(audio_job, "RECONCILE_INTERVAL_S", 0.01)
    with feeding(app, settings):
        document_id = await create_document(client, 3)
        await start(client, document_id, 0, 2)
        for _ in range(3):
            await pull_next(app)
        # The worker went with its blocks, and so did the wake their results would have been
        await app.state.redis_client.delete(*await app.state.redis_client.keys(TTS_INFLIGHT.format(hash="*")))

        assert (await pull_next(app)).block_idx in range(3)


async def test_the_feeder_goes_on_after_an_error(client, kokoro, app, settings, monkeypatch, metrics_events):
    redis = app.state.redis_client
    document_id = await create_document(client, 1)
    await redis.set(AUDIO_JOB_WAKE, "not a list")

    async def the_list_is_back(_seconds: float) -> None:
        await redis.delete(AUDIO_JOB_WAKE)
        await start(client, document_id, 0, 0)

    monkeypatch.setattr(backoff, "asyncio", SimpleNamespace(sleep=the_list_is_back))

    with feeding(app, settings):
        assert (await pull_next(app)).block_idx == 0
    assert "error" in [e["event_type"] for e in metrics_events()]


async def test_one_readers_broken_job_does_not_hold_up_anothers(client, kokoro, app, settings, metrics_events):
    redis = app.state.redis_client
    document_id = await create_document(client, 1)
    await redis.sadd(AUDIO_JOBS_RUNNING, "someone")
    await redis.hset(AUDIO_JOB.format(user_id="someone"), mapping={"id": "1", "spec": "{}", "status": "running"})
    await redis.lpush(AUDIO_JOB_WAKE, "someone")
    written = metrics._write_queue
    assert written is not None

    with feeding(app, settings):
        broken = await asyncio.wait_for(written.get(), timeout=NEVER_S)
        for _ in range(2):
            await start(client, document_id, 0, 0)
            assert (await pull_next(app)).block_idx == 0
            await client.delete(f"/v1/documents/{document_id}/audio-job")
            await redis.delete(*await redis.keys(TTS_INFLIGHT.format(hash="*")))

    assert (broken["event_type"], broken["data"]["user_id"]) == ("error", "someone")


async def test_a_broken_job_does_not_keep_the_reconcile_from_the_others(client, kokoro, app, pipeline):
    redis = app.state.redis_client
    document_id = await create_document(client, 1)
    await start(client, document_id, 0, 0)
    await redis.delete(AUDIO_JOB_WAKE)
    for user in ("a", "b", "c", "d"):  # the others are looked at in Redis's order, before and after the broken ones
        await redis.sadd(AUDIO_JOBS_RUNNING, user)
        await redis.hset(AUDIO_JOB.format(user_id=user), mapping={"id": "1", "spec": "{}", "status": "running"})

    await _reconcile(redis, app.state.audio_cache, pipeline.settings)

    assert [job.block_idx for job in await pipeline.queued_jobs()] == [0]


async def test_a_job_whose_state_expired_makes_room_for_the_next(client, kokoro, app, pipeline):
    redis = app.state.redis_client
    document_id = await create_document(client, 3)
    await start(client, document_id, 0, 2)
    await redis.delete(AUDIO_JOB.format(user_id=DEFAULT_TEST_USER.id))
    assert (await start(client, document_id, 0, 2)).status_code == 409

    await _reconcile(redis, app.state.audio_cache, pipeline.settings)

    assert (await start(client, document_id, 0, 2)).status_code == 201


async def test_a_paragraph_that_comes_twice_is_synthesized_once(client, kokoro, pipeline):
    response = await client.post("/v1/documents/text", json={"content": "The same line.\n\nThe same line."})
    document_id = response.json()["id"]
    await start(client, document_id, 0, 1)

    await pipeline.run()

    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()
    assert (job["status"], job["cached_blocks"], len(pipeline.synthesized)) == ("done", 2, 1)


async def test_reconciling_leaves_blocks_that_are_on_their_way_and_forgets_those_that_arrived(
    client, kokoro, pipeline, app
):
    redis = app.state.redis_client
    document_id = await create_document(client, 5)
    await start(client, document_id, 0, 4)
    await pipeline.feed()
    with_the_worker, arrived, slow, taken_over = [
        await pipeline.pull(),
        await pipeline.pull(),
        *(await pipeline.queued_jobs())[:2],
    ]
    await redis.set(TTS_AUDIO_CACHE.format(hash=arrived.variant_hash), b"OggS")
    slow_marker = TTS_INFLIGHT.format(hash=slow.variant_hash)
    await redis.expire(slow_marker, 5)
    await redis.set(TTS_INFLIGHT.format(hash=taken_over.variant_hash), "another job")
    queued = await pipeline.queued_jobs()

    await _reconcile(redis, app.state.audio_cache, pipeline.settings)

    assert await pipeline.queued_jobs() == queued, "nothing is queued twice"
    assert await redis.ttl(slow_marker) > 5, "a block still queued keeps its marker"
    [awaited_key] = await redis.keys(AUDIO_JOB_AWAITED.format(job_id="*"))
    awaited = {raw.decode() for raw in await redis.hkeys(awaited_key)}
    assert with_the_worker.variant_hash in awaited and arrived.variant_hash not in awaited


async def test_cancelling_a_job_that_ended_leaves_it_as_it_ended(client, kokoro, pipeline):
    document_id = await create_document(client, 1)
    await start(client, document_id, 0, 0)
    await pipeline.run()

    assert (await client.delete(f"/v1/documents/{document_id}/audio-job")).status_code == 204

    assert (await client.get(f"/v1/documents/{document_id}/audio-job")).json()["status"] == "done"


async def test_a_job_that_cannot_be_says_why(client, kokoro, session):
    document_id = await create_document(client, 2)
    old = Document(user_id=DEFAULT_TEST_USER.id, original_text="", structured_content='{"blocks": 1}')
    session.add(old)
    await session.commit()

    assert (await start(client, uuid.uuid4(), 0, 0)).status_code == 404
    assert (await start(client, document_id, 1, 0)).status_code == 422
    beyond = await start(client, document_id, 0, 2)
    assert (beyond.status_code, "2 audio blocks" in beyond.json()["detail"]) == (422, True)
    unreadable = await start(client, old.id, 0, 0)
    assert (unreadable.status_code, "older version" in unreadable.json()["detail"]) == (422, True)
    assert (await client.delete(f"/v1/documents/{document_id}/audio-job")).status_code == 404


async def estimate(client, document_id) -> dict:
    response = await client.get(
        f"/v1/documents/{document_id}/audio-job/estimate", params={"model": "kokoro", "voice": "af_heart"}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_the_estimate_counts_the_billed_characters_of_uncached_blocks_only(
    client, kokoro, pipeline, app, settings, session
):
    model = await session.get(TTSModel, kokoro.model_id)
    assert model is not None
    model.usage_multiplier = 2.0
    await session.commit()
    await subscribe(DEFAULT_TEST_USER.id, server_kokoro_characters=100_000)
    document_id = await create_document(client, 12)
    await listen(app, settings, document_id, block_idx=10)
    await pipeline.run()
    # As the cache persister leaves it past the hot cache's lifetime: on disk only
    variant_hash = pipeline.synthesized[0].variant_hash
    await app.state.audio_cache.store(variant_hash, b"OggS")
    await app.state.redis_client.delete(TTS_AUDIO_CACHE.format(hash=variant_hash))

    result = await estimate(client, document_id)

    # "Paragraph 1 of the book is read aloud." is 38 characters, "Paragraph 11 ..." 39, each billed twice
    assert result["uncached_characters"] == [76] * 10 + [0, 78]
    assert result["available_characters"] == 100_000


async def test_the_estimate_shows_no_server_kokoro_on_the_free_plan(client, kokoro):
    document_id = await create_document(client, 3)

    result = await estimate(client, document_id)

    assert (result["plan_includes_voice"], result["available_characters"]) == (False, 0)


async def test_the_estimate_tells_a_used_up_quota_from_a_plan_without_server_kokoro(client, kokoro, session):
    await subscribe(DEFAULT_TEST_USER.id, server_kokoro_characters=1_000)
    usage = (await session.exec(select(UsagePeriod))).one()
    usage.server_kokoro_characters = 1_000
    await session.commit()
    document_id = await create_document(client, 3)

    result = await estimate(client, document_id)

    assert (result["plan_includes_voice"], result["available_characters"]) == (True, 0)


async def test_the_estimate_names_the_document_of_a_running_job_until_it_ends(client, kokoro):
    running = await create_document(client, 20)
    other = await create_document(client, 20)
    await start(client, running, 0, 19)

    assert (await estimate(client, other))["running_job_document_id"] == str(running)

    await client.delete(f"/v1/documents/{running}/audio-job")
    assert (await estimate(client, other))["running_job_document_id"] is None


async def test_a_running_jobs_pending_blocks_are_those_not_yet_cached(client, kokoro, pipeline):
    document_id = await create_document(client, 40)
    await start(client, document_id, 5, 24)
    await pipeline.feed()
    first = await pipeline.pull()
    assert first is not None
    await pipeline.finish(first)

    job = (await client.get(f"/v1/documents/{document_id}/audio-job")).json()

    assert job["pending_blocks"] == [i for i in range(5, 25) if i != first.block_idx]


async def test_a_document_without_a_job_answers_none(client, kokoro):
    document_id = await create_document(client, 3)

    response = await client.get(f"/v1/documents/{document_id}/audio-job")

    assert (response.status_code, response.json()) == (200, None)


async def heard(app, pubsub) -> list[dict | None]:
    """The job states a tab watching the channel was sent, in order, up to now.

    Up to now: a marker published after them arrives after them, as a channel delivers in order.
    """
    (channel,) = pubsub.channels
    await app.state.redis_client.publish(channel, json.dumps({"type": "heard_so_far"}))
    messages = []
    while (message := await pubsub.get_message(ignore_subscribe_messages=True, timeout=NEVER_S)) is not None:
        data = json.loads(message["data"])
        if data["type"] == "heard_so_far":
            return [m["job"] for m in messages if m["type"] == "audio_job"]
        messages.append(data)
    raise AssertionError("the channel went quiet before its marker arrived")


async def watching(app, document_id):
    pubsub = app.state.redis_client.pubsub()
    await pubsub.subscribe(get_pubsub_channel(DEFAULT_TEST_USER.id, document_id))
    await pubsub.get_message(timeout=NEVER_S)  # the subscribe confirmation
    return pubsub


async def test_a_tab_on_the_document_hears_each_block_the_job_caches_and_its_end(client, kokoro, pipeline, app):
    document_id = await create_document(client, 10)
    pubsub = await watching(app, document_id)
    await start(client, document_id, 0, 2)

    await pipeline.run()

    states = await heard(app, pubsub)
    assert [(s["status"], s["cached_blocks"]) for s in states][-3:] == [("running", 1), ("running", 2), ("done", 3)]
    await pubsub.aclose()


async def test_a_tab_on_the_document_hears_its_job_cancelled(client, kokoro, pipeline, app):
    document_id = await create_document(client, 40)
    await start(client, document_id, 0, 39)
    await pipeline.feed()
    pubsub = await watching(app, document_id)

    await client.delete(f"/v1/documents/{document_id}/audio-job")

    assert [s["status"] for s in await heard(app, pubsub)] == ["cancelled"]
    await pubsub.aclose()


async def test_a_tab_on_another_document_hears_nothing_of_the_job(client, kokoro, pipeline, app):
    document_id = await create_document(client, 5)
    other = await create_document(client, 5)
    pubsub = await watching(app, other)
    await start(client, document_id, 0, 4)

    await pipeline.run()

    assert await heard(app, pubsub) == []
    await pubsub.aclose()


async def test_the_state_published_for_a_tab_watching_the_document_is_where_its_job_stands(
    client, kokoro, pipeline, app
):
    document_id = await create_document(client, 40)
    await start(client, document_id, 0, 39)
    await pipeline.feed()
    pubsub = await watching(app, document_id)

    await publish_job_state(app.state.redis_client, app.state.audio_cache, DEFAULT_TEST_USER.id, document_id)

    assert [(s["status"], s["total_blocks"]) for s in await heard(app, pubsub)] == [("running", 40)]
    await pubsub.aclose()


async def test_the_state_published_for_a_tab_watching_a_document_without_a_job_is_none(client, kokoro, app):
    document_id = await create_document(client, 3)
    pubsub = await watching(app, document_id)

    await publish_job_state(app.state.redis_client, app.state.audio_cache, DEFAULT_TEST_USER.id, document_id)

    assert await heard(app, pubsub) == [None]
    await pubsub.aclose()
