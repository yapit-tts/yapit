"""Speech from an OpenAI-compatible server, stood in for at the HTTP level: from a queued block to its result."""

import asyncio
import base64
import io
import json
import time
import uuid
from types import SimpleNamespace

import av
import httpx
import numpy as np
import openai
import pytest
import redis

from tests.deadline import NEVER_S
from yapit.contracts import (
    TTS_JOBS,
    TTS_RESULTS,
    SynthesisJob,
    SynthesisParameters,
    WorkerResult,
    get_queue_name,
)
from yapit.gateway import api_tts_dispatcher, backoff, openai_tts_adapter
from yapit.gateway.api_tts_dispatcher import run_api_tts_dispatcher
from yapit.gateway.openai_tts_adapter import OpenAITTSAdapter
from yapit.queue import QueueConfig, push_job

from .test_playback import running
from .test_tts_queue import StandingStill

RATE = 48_000
STILL_SPEAKING = object()
QUEUE = QueueConfig(queue_name=get_queue_name("openai-tts"), jobs_key=TTS_JOBS)


def tone(seconds: float, container: str) -> bytes:
    codec = {"ogg": "libopus", "wav": "pcm_s16le"}[container]
    pcm = (np.sin(np.arange(int(RATE * seconds)) * 0.05) * 8000).astype(np.int16)
    buf = io.BytesIO()
    with av.open(buf, "w", format=container) as out:
        stream = out.add_stream(codec, rate=RATE, layout="mono")
        frame = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = RATE
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            out.mux(packet)
    return buf.getvalue()


@pytest.fixture
def server(monkeypatch):
    """The speech server: answers the queued responses in turn, and keeps the requests and the waits between them."""
    server = SimpleNamespace(responses=[], requests=[], waits=[], speaking=asyncio.Semaphore(0))

    async def respond(request: httpx.Request) -> httpx.Response:
        server.requests.append(json.loads(request.content))
        response = server.responses.pop(0)
        if response is STILL_SPEAKING:
            server.speaking.release()
            await asyncio.Future()
        if isinstance(response, Exception):
            raise response
        return response

    async def sleep(seconds: float) -> None:
        server.waits.append(seconds)

    client = openai.AsyncOpenAI(
        base_url="http://speech/v1",
        api_key="key",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        max_retries=0,
    )
    server.adapter = OpenAITTSAdapter(client, model="tts-1")
    monkeypatch.setattr(
        openai_tts_adapter, "asyncio", SimpleNamespace(sleep=sleep, get_running_loop=asyncio.get_running_loop)
    )
    return server


@pytest.fixture
def gateway(app, _test_settings, server):
    """A gateway's dispatcher, stopped as the block under `with` ends."""
    return lambda: running(run_api_tts_dispatcher(_test_settings.redis_url, "openai-tts", server.adapter, "gateway"))


async def queue_block(redis, text: str) -> None:
    job = SynthesisJob(
        job_id=uuid.uuid4(),
        variant_hash=text,
        user_id="reader",
        document_id=uuid.uuid4(),
        block_idx=0,
        model_slug="openai-tts",
        voice_slug="nova",
        usage_multiplier=1.0,
        synthesis_parameters=SynthesisParameters(model="openai-tts", voice="nova", text=text, kwargs={"voice": "nova"}),
    )
    await push_job(redis, QUEUE, str(job.job_id), job.model_dump_json().encode(), score=time.time())


async def next_result(redis) -> WorkerResult:
    answer = await redis.brpop(TTS_RESULTS, timeout=NEVER_S)
    assert answer is not None, "the block got no result"
    return WorkerResult.model_validate_json(answer[1])


@pytest.fixture
async def speak(app, gateway):
    """Queue a block for the running dispatcher and give its result."""
    redis = app.state.redis_client

    async def speak(text: str = "A block.") -> WorkerResult:
        await queue_block(redis, text)
        return await next_result(redis)

    async with gateway():
        yield speak


@pytest.mark.parametrize("container", ["ogg", "wav"])
async def test_a_block_comes_back_as_ogg_opus_whatever_the_server_sends(server, speak, container):
    server.responses = [httpx.Response(200, content=tone(1.5, container))]

    result = await speak("Hello.")

    [request] = server.requests
    assert (request["model"], request["voice"], request["input"]) == ("tts-1", "nova", "Hello.")
    assert (result.error, result.word_timestamps_json) == (None, None)
    assert result.duration_ms == pytest.approx(1500, abs=30)
    with av.open(io.BytesIO(base64.b64decode(result.audio_base64 or ""))) as audio:
        assert (audio.format.name, audio.streams.audio[0].codec_context.name) == ("ogg", "opus")


async def test_ogg_audio_without_a_readable_duration_is_estimated_by_its_size(server, speak):
    server.responses = [httpx.Response(200, content=b"OggS" + bytes(14_496))]

    assert (await speak()).duration_ms == 1000


async def test_a_server_that_sends_no_audio_fails_the_block(server, speak):
    server.responses = [httpx.Response(200, content=b"<html>")]

    result = await speak()

    assert result.error == "Synthesis failed"
    assert "couldn't be decoded" in (result.error_detail or "")


async def test_a_busy_or_unreachable_server_is_asked_again_ever_later(server, speak, metrics_events):
    server.responses = [
        httpx.Response(429),
        httpx.Response(503),
        httpx.ConnectError("refused"),
        httpx.Response(200, content=tone(0.5, "ogg")),
    ]

    result = await speak()

    assert result.error is None
    assert len(server.waits) == 3 and server.waits == sorted(server.waits)
    assert [e["event_type"] for e in metrics_events()] == ["api_rate_limit"]


@pytest.mark.parametrize("failure", [httpx.Response(503), httpx.ConnectError("refused")], ids=["busy", "unreachable"])
async def test_a_server_that_stays_down_fails_the_block_in_the_end(server, speak, failure):
    server.responses = [failure] * 20

    result = await speak()

    assert result.error == "Synthesis failed"
    assert len(server.requests) == 6


async def test_a_request_the_server_refuses_is_not_sent_again(server, speak):
    server.responses = [httpx.Response(400, json={"error": {"message": "no such voice"}})]

    result = await speak()

    assert "no such voice" in (result.error_detail or "")
    assert len(server.requests) == 1


async def test_the_dispatcher_goes_on_after_an_error_and_past_an_evicted_block(app, server, speak, monkeypatch):
    redis = app.state.redis_client
    recovered = asyncio.Event()

    async def the_queue_is_back(_seconds: float) -> None:
        await redis.delete(QUEUE.queue_name)
        await redis.zadd(QUEUE.queue_name, {"evicted-while-it-was-queued": 0})
        recovered.set()

    monkeypatch.setattr(backoff, "asyncio", SimpleNamespace(sleep=the_queue_is_back))
    server.responses = [httpx.Response(200, content=tone(0.5, "ogg"))]
    await redis.hset(TTS_JOBS, "unreadable", "not json")
    await redis.zadd(QUEUE.queue_name, {"unreadable": 0})
    await asyncio.wait_for(recovered.wait(), timeout=NEVER_S)

    assert (await speak()).error is None


async def test_the_blocks_being_spoken_as_the_gateway_stops_are_spoken_by_the_next(app, server, gateway):
    redis = app.state.redis_client
    server.responses = [STILL_SPEAKING] * 2 + [httpx.Response(200, content=tone(0.5, "ogg"))] * 2

    async with gateway():
        for text in ["One.", "Two."]:
            await queue_block(redis, text)
            await asyncio.wait_for(server.speaking.acquire(), timeout=NEVER_S)
    async with gateway():
        results = [await next_result(redis), await next_result(redis)]

    assert {(result.variant_hash, result.error) for result in results} == {("One.", None), ("Two.", None)}


async def test_a_block_spoken_before_the_gateway_stops_is_delivered(app, server, gateway, monkeypatch):
    client = app.state.redis_client
    delivering = asyncio.Event()

    async def from_url(*args, **options):
        dispatchers = await redis.asyncio.from_url(*args, **options)

        async def delivered_slowly(*args):
            delivering.set()
            for _ in range(50):  # many times the round trips that ending the dispatcher's wait takes
                await client.ping()
            return await dispatchers.lpush(*args)

        return StandingStill(dispatchers, lpush=delivered_slowly)

    monkeypatch.setattr(api_tts_dispatcher, "redis", SimpleNamespace(from_url=from_url))
    server.responses = [httpx.Response(200, content=tone(0.5, "ogg"))]
    async with gateway():
        await queue_block(client, "Hello.")
        await asyncio.wait_for(delivering.wait(), timeout=NEVER_S)

    assert (await next_result(client)).error is None
    assert len(server.requests) == 1
