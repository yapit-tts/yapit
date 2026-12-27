"""The TTS queue's order and the result consumer's finalization, against a real Redis."""

import asyncio
import base64
import json
import time
import uuid
from types import SimpleNamespace

import pytest
import redis

from tests.deadline import NEVER_S
from yapit.contracts import (
    AUDIO_JOB_WAKE,
    TTS_AUDIO_CACHE,
    TTS_BILLING_STREAM,
    TTS_INFLIGHT,
    TTS_JOBS,
    TTS_PERSIST,
    TTS_RESULTS,
    TTS_SUBSCRIBERS,
    YOLO_DLQ,
    YOLO_JOBS,
    YOLO_PROCESSING,
    YOLO_QUEUE,
    YOLO_RESULT,
    SynthesisJob,
    SynthesisParameters,
    WorkerResult,
    YoloResult,
    get_pubsub_channel,
    get_queue_name,
)
from yapit.gateway import backoff, visibility_scanner
from yapit.gateway.audio_job import run_audio_job_feeder
from yapit.gateway.cache_persister import run_cache_persister
from yapit.gateway.result_consumer import _process_result, run_result_consumer
from yapit.gateway.visibility_scanner import _scan_processing_sets, run_visibility_scanner
from yapit.queue import QueueConfig, pop_entry, pull_job, push_job, track_processing
from yapit.synth import SynthAdapter
from yapit.workers.tts_loop import run_tts_worker

QUEUE = get_queue_name("kokoro")
CONFIG = QueueConfig(queue_name=QUEUE, jobs_key=TTS_JOBS)


class StuckAdapter(SynthAdapter):
    """A worker's model that takes a job and never finishes it."""

    def __init__(self):
        self.took_a_job = asyncio.Event()

    async def initialize(self) -> None:
        pass

    async def synthesize(self, text: str, **kwargs) -> bytes:
        self.took_a_job.set()
        await asyncio.Future()
        raise AssertionError("unreachable")

    def calculate_duration_ms(self, audio_bytes: bytes) -> int:
        raise AssertionError("never synthesizes")


def synthesis_job() -> SynthesisJob:
    return SynthesisJob(
        job_id=uuid.uuid4(),
        variant_hash="job-block",
        user_id="reader",
        document_id=uuid.uuid4(),
        block_idx=0,
        model_slug="kokoro",
        voice_slug="af_heart",
        usage_multiplier=1.0,
        synthesis_parameters=SynthesisParameters(model="kokoro", voice="af_heart", text="A block."),
    )


async def requeue_from_a_stuck_worker(redis, redis_url: str, job: SynthesisJob, score: float, max_retries: int = 3):
    await push_job(redis, CONFIG, str(job.job_id), job.model_dump_json().encode(), score=score)
    adapter = StuckAdapter()
    worker = asyncio.create_task(run_tts_worker(redis_url, "kokoro", adapter, "stuck-worker"))
    try:
        await asyncio.wait_for(adapter.took_a_job.wait(), timeout=NEVER_S)
        await _scan_processing_sets(
            redis, "tts:processing:*", TTS_JOBS, visibility_timeout_s=0, max_retries=max_retries
        )
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


async def test_a_retried_job_keeps_its_late_score(app, _test_settings):
    redis = app.state.redis_client
    late = time.time() + 120
    job = synthesis_job()

    await requeue_from_a_stuck_worker(redis, _test_settings.redis_url, job, late)

    assert await redis.zscore(QUEUE, str(job.job_id)) == late


async def test_a_requeue_names_the_worker_that_held_the_job(app, _test_settings, metrics_events):
    await requeue_from_a_stuck_worker(app.state.redis_client, _test_settings.redis_url, synthesis_job(), time.time())

    [requeued] = [e for e in metrics_events() if e["event_type"] == "job_requeued"]
    assert requeued["worker_id"] == "stuck-worker"


async def test_a_job_sent_to_the_dlq_names_the_worker_that_held_it(app, _test_settings, metrics_events):
    await requeue_from_a_stuck_worker(
        app.state.redis_client, _test_settings.redis_url, synthesis_job(), time.time(), max_retries=0
    )

    [dead] = [e for e in metrics_events() if e["event_type"] == "job_dlq"]
    assert dead["worker_id"] == "stuck-worker"


def worker_result(job_id: uuid.UUID, variant_hash: str) -> WorkerResult:
    return WorkerResult(
        job_id=job_id,
        variant_hash=variant_hash,
        user_id="listener",
        document_id=uuid.uuid4(),
        block_idx=0,
        model_slug="kokoro",
        voice_slug="af_heart",
        text_length=12,
        usage_multiplier=1.0,
        worker_id="stub",
        processing_time_ms=1,
        queue_wait_ms=1,
        audio_base64=base64.b64encode(b"OggS audio").decode(),
        duration_ms=1000,
    )


async def test_a_result_whose_marker_expired_is_kept_and_billed(app):
    redis = app.state.redis_client

    await _process_result(redis, worker_result(uuid.uuid4(), "late"))

    assert await redis.get(TTS_AUDIO_CACHE.format(hash="late")) == b"OggS audio"
    assert await redis.xlen(TTS_BILLING_STREAM) == 1


async def test_a_result_leaves_the_marker_of_another_job_for_its_variant(app):
    redis = app.state.redis_client
    expired_job, current_job = uuid.uuid4(), uuid.uuid4()
    await redis.set(TTS_INFLIGHT.format(hash="shared"), str(current_job))

    await _process_result(redis, worker_result(expired_job, "shared"))
    assert await redis.get(TTS_INFLIGHT.format(hash="shared")) == str(current_job).encode()

    await _process_result(redis, worker_result(current_job, "shared"))
    assert await redis.get(TTS_INFLIGHT.format(hash="shared")) is None
    assert await redis.xlen(TTS_BILLING_STREAM) == 1


async def test_a_duplicate_result_is_billed_once(app):
    redis = app.state.redis_client
    job_id = uuid.uuid4()
    await redis.set(TTS_INFLIGHT.format(hash="retried"), str(job_id))

    await _process_result(redis, worker_result(job_id, "retried"))
    await _process_result(redis, worker_result(job_id, "retried"))

    assert await redis.xlen(TTS_BILLING_STREAM) == 1


async def test_an_error_after_the_audio_of_the_same_job_is_not_reported(app, metrics_events):
    redis = app.state.redis_client
    result = worker_result(uuid.uuid4(), "retried")

    await _process_result(redis, result)
    await _process_result(redis, result.model_copy(update={"audio_base64": None, "error": "Synthesis failed"}))

    assert [e["event_type"] for e in metrics_events()] == ["synthesis_complete"]


async def test_an_error_result_leaves_the_marker_of_another_job_for_its_variant(app):
    redis = app.state.redis_client
    failed_job, current_job = uuid.uuid4(), uuid.uuid4()
    await redis.set(TTS_INFLIGHT.format(hash="shared"), str(current_job))
    failed = worker_result(failed_job, "shared").model_copy(update={"audio_base64": None, "error": "Synthesis failed"})
    await redis.sadd(TTS_SUBSCRIBERS.format(hash="shared"), f"listener:{failed.document_id}:0")
    channel = get_pubsub_channel("listener", failed.document_id)
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel)
    await pubsub.get_message(timeout=NEVER_S)

    await _process_result(redis, failed)
    assert await redis.get(TTS_INFLIGHT.format(hash="shared")) == str(current_job).encode()
    await _process_result(redis, worker_result(current_job, "shared"))

    # Read up to a marker published after both results, as a channel delivers in order
    await redis.publish(channel, json.dumps({"type": "heard_so_far"}))
    heard = []
    while (message := await pubsub.get_message(ignore_subscribe_messages=True, timeout=NEVER_S)) is not None:
        data = json.loads(message["data"])
        if data["type"] == "heard_so_far":
            break
        heard.append(data["status"])
    else:
        pytest.fail("the marker never came")
    await pubsub.aclose()
    assert heard == ["cached"]


async def test_two_jobs_for_one_variant_bill_once_with_their_results_past_the_hot_caches_lifetime_apart(app):
    redis = app.state.redis_client
    first_job, second_job = uuid.uuid4(), uuid.uuid4()

    await _process_result(redis, worker_result(first_job, "twice-queued"))
    await redis.delete(TTS_AUDIO_CACHE.format(hash="twice-queued"))  # the hot cache's 300 s run out
    await _process_result(redis, worker_result(second_job, "twice-queued"))

    assert await redis.xlen(TTS_BILLING_STREAM) == 1


# The scanner that finds jobs a worker took and never finished


async def track(redis, worker_id: str, job_id: uuid.UUID, queue: str = YOLO_QUEUE, dlq: str = YOLO_DLQ) -> None:
    key = YOLO_PROCESSING.format(worker_id=worker_id)
    await track_processing(redis, key, str(job_id), b"{}", retry_count=3, score=0, queue_name=queue, dlq_key=dlq)


async def test_a_page_whose_worker_never_finishes_is_answered_with_an_error(app):
    redis = app.state.redis_client
    job_id = uuid.uuid4()
    await track(redis, "stuck-worker", job_id)

    await _scan_processing_sets(redis, "yolo:processing:*", YOLO_JOBS, visibility_timeout_s=0, max_retries=3)

    answer = await redis.brpop(YOLO_RESULT.format(job_id=job_id), timeout=NEVER_S)
    assert answer is not None
    assert YoloResult.model_validate_json(answer[1]).error == "Job moved to DLQ after 3 retries"
    [dead] = await redis.lrange(YOLO_DLQ, 0, -1)
    assert json.loads(dead)["job_id"] == str(job_id)


async def test_a_job_still_in_time_stays_with_its_worker(app):
    redis = app.state.redis_client
    await track(redis, "working", uuid.uuid4())

    await _scan_processing_sets(redis, "yolo:processing:*", YOLO_JOBS, visibility_timeout_s=60, max_retries=3)

    assert await redis.hlen(YOLO_PROCESSING.format(worker_id="working")) == 1
    assert await redis.exists(YOLO_DLQ) == 0


async def test_the_scanner_looks_at_every_worker_and_goes_on_after_an_error(app, monkeypatch):
    """More workers than one SCAN answers with, and a pass that fails on something that is no job."""
    redis = app.state.redis_client
    waits = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 1:
            await redis.delete(YOLO_PROCESSING.format(worker_id="broken"))
        else:
            raise asyncio.CancelledError

    monkeypatch.setattr(backoff, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(
        visibility_scanner, "asyncio", SimpleNamespace(sleep=sleep, CancelledError=asyncio.CancelledError)
    )
    await redis.hset(YOLO_PROCESSING.format(worker_id="broken"), "job", "not json")
    for n in range(250):
        await track(redis, f"worker-{n}", uuid.uuid4())

    with pytest.raises(asyncio.CancelledError):
        await run_visibility_scanner(
            redis, "yolo:processing:*", YOLO_JOBS, visibility_timeout_s=0, max_retries=3, scan_interval_s=15
        )

    assert waits[-1] == 15
    assert await redis.llen(YOLO_DLQ) == 250


# A consumer that stops while it waits: in a deploy the workers and the next gateway go on beside it


@pytest.fixture
def push_unseen(_test_settings):
    """Pushes to a key while the event loop stands still, so that what waits on the key has not heard of it yet."""
    with redis.from_url(_test_settings.redis_url) as client:
        yield lambda key, *entries: client.lpush(key, *entries)


class StandingStill:
    """The real Redis or cache, with `calls` made in place of the methods they are named after."""

    def __init__(self, client, **calls):
        self.client = client
        self.calls = calls

    def __getattr__(self, name):
        return self.calls.get(name) or getattr(self.client, name)


async def blocked(client) -> None:
    async with asyncio.timeout(NEVER_S):
        while not (await client.info("clients"))["blocked_clients"]:
            pass


async def stop(consumer: asyncio.Task) -> None:
    consumer.cancel()
    async with asyncio.timeout(NEVER_S):
        await asyncio.gather(consumer, return_exceptions=True)
    assert consumer.cancelled()


@pytest.mark.parametrize("key", [TTS_RESULTS, TTS_PERSIST, AUDIO_JOB_WAKE])
async def test_what_reaches_a_consumer_as_it_stops_is_left_for_the_next(app, _test_settings, push_unseen, key):
    client = app.state.redis_client
    consumer = {
        TTS_RESULTS: lambda: run_result_consumer(client),
        TTS_PERSIST: lambda: run_cache_persister(client, app.state.audio_cache),
        AUDIO_JOB_WAKE: lambda: run_audio_job_feeder(client, app.state.audio_cache, _test_settings),
    }[key]
    stopping = asyncio.create_task(consumer())
    await blocked(client)

    push_unseen(key, "first", "second")
    await stop(stopping)

    assert await client.keys() == [key.encode()]
    assert [await client.rpop(key), await client.rpop(key)] == [b"first", b"second"]


@pytest.mark.parametrize("command", ["bzpopmin", "hget", "hdel"])
async def test_a_job_pulled_as_its_puller_stops_is_left_for_the_next(app, command):
    client = app.state.redis_client
    answered = asyncio.Event()

    async def answered_as_it_stops(*args, **options):
        answer = await getattr(client, command)(*args, **options)
        answered.set()
        await asyncio.sleep(0)
        return answer

    job = synthesis_job()
    await push_job(client, CONFIG, str(job.job_id), job.model_dump_json().encode(), score=7)
    pulling = asyncio.create_task(pull_job(StandingStill(client, **{command: answered_as_it_stops}), CONFIG))
    await asyncio.wait_for(answered.wait(), timeout=NEVER_S)
    await stop(pulling)

    pulled = await pull_job(client, CONFIG)
    assert pulled is not None
    assert (pulled.job_id, pulled.raw_job.decode(), pulled.score) == (str(job.job_id), job.model_dump_json(), 7)
    assert await client.keys() == []


async def test_a_result_taken_before_the_consumer_stops_still_reaches_its_listener(app):
    client = app.state.redis_client
    storing = asyncio.Event()

    async def stored_slowly(*args, **options):
        storing.set()
        for _ in range(50):  # many times the round trips that ending the consumer's wait takes
            await client.ping()
        return await client.set(*args, **options)

    await client.lpush(TTS_RESULTS, worker_result(uuid.uuid4(), "taken").model_dump_json())
    consumer = asyncio.create_task(run_result_consumer(StandingStill(client, set=stored_slowly)))
    await asyncio.wait_for(storing.wait(), timeout=NEVER_S)
    await stop(consumer)

    assert await client.lrange(TTS_PERSIST, 0, -1) == [b"taken"]


async def test_a_wait_that_runs_out_as_it_is_stopped_puts_nothing_back(app):
    client = app.state.redis_client
    waiting = asyncio.Event()

    async def runs_out_once_stopped(*_args, **_options):
        waiting.set()
        while not await client.keys():
            pass

    popping = asyncio.create_task(pop_entry(StandingStill(client, brpop=runs_out_once_stopped), "list", timeout=1))
    await waiting.wait()
    await stop(popping)

    assert await client.keys() == []


async def test_an_empty_queue_gives_no_job(app):
    assert await pull_job(app.state.redis_client, CONFIG, timeout=0.01) is None
