"""Playback as a tab drives it: over the WebSocket, with the real queue, worker loop and result consumer.

Only the voice is a stand-in: it reads a block back as audio, one second long.
"""

import asyncio
import contextlib
import json
import uuid

import pytest
from sqlmodel import select

from tests.deadline import NEVER_S
from yapit.contracts import (
    MAX_TTS_BLOCKS_PER_MINUTE,
    TTS_AUDIO_CACHE,
    TTS_BILLING_STREAM,
    TTS_INFLIGHT,
    TTS_JOBS,
    TTS_RESULTS,
    TTS_TIMESTAMPS_CACHE,
    get_pubsub_channel,
)
from yapit.gateway import backoff, result_consumer, synthesis
from yapit.gateway.auth import authenticate_ws
from yapit.gateway.domain_models import BlockVariant, Document
from yapit.gateway.result_consumer import run_result_consumer
from yapit.gateway.spoken_texts import spoken_texts
from yapit.synth import SynthAdapter
from yapit.workers.tts_loop import run_tts_worker

from .conftest import DEFAULT_TEST_USER, settings_changed
from .test_audio_job import QUEUE, create_document


class Reader(SynthAdapter):
    """Speaks a block once `tab` was told that it is queued, which a real voice always takes longer than."""

    def __init__(self, tab: "Tab"):
        self.tab = tab

    async def initialize(self) -> None: ...

    async def synthesize(self, text: str, **_kwargs) -> bytes:
        await asyncio.wait_for(self.tab.told_queued.acquire(), timeout=NEVER_S)
        if "2" in text:
            raise RuntimeError("out of memory")
        return b"" if "3" in text else f"OggS {text}".encode()

    def calculate_duration_ms(self, audio_bytes: bytes) -> int:
        return 1000

    def get_word_timestamps(self) -> list[dict]:
        return [{"t": "Paragraph", "s": 0.0, "e": 1.0}]


class Tab:
    """A browser tab's end of the socket. `gone` set, its next message finds the connection broken that way."""

    def __init__(self):
        self.to_gateway: asyncio.Queue = asyncio.Queue()
        self.from_gateway: asyncio.Queue = asyncio.Queue()
        self.gone: Exception | None = None
        self.found_gone = asyncio.Event()
        self.told_queued = asyncio.Semaphore(0)

    def say(self, message: dict | str) -> None:
        text = message if isinstance(message, str) else json.dumps(message)
        self.to_gateway.put_nowait({"type": "websocket.receive", "text": text})

    async def hear(self) -> dict:
        async with asyncio.timeout(NEVER_S):
            message = await self.from_gateway.get()
        return json.loads(message["text"])

    def play(self, document_id: uuid.UUID, *blocks: int, **changes: str) -> None:
        request = {"type": "synthesize", "document_id": str(document_id), "block_indices": blocks}
        self.say(request | {"model": "kokoro", "voice": "af_heart"} | changes)


@contextlib.asynccontextmanager
async def open_tab(app):
    tab = Tab()
    tab.to_gateway.put_nowait({"type": "websocket.connect"})

    async def send(message: dict) -> None:
        if tab.gone:
            tab.found_gone.set()
            raise tab.gone
        if message["type"] == "websocket.send":
            tab.from_gateway.put_nowait(message)
            if json.loads(message["text"]).get("status") == "queued":
                tab.told_queued.release()

    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "path": "/v1/ws/tts",
        "raw_path": b"/v1/ws/tts",
        "query_string": b"",
        "root_path": "",
        "scheme": "ws",
        "headers": [(b"host", b"test")],
        "subprotocols": [],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }
    connection = asyncio.create_task(app(scope, tab.to_gateway.get, send))
    try:
        yield tab
    finally:
        tab.to_gateway.put_nowait({"type": "websocket.disconnect", "code": 1001})
        await asyncio.wait_for(connection, timeout=NEVER_S)


@pytest.fixture
async def tab(app):
    """A tab of the test user's, on a yapit where usage is not limited."""
    app.dependency_overrides[authenticate_ws] = lambda: DEFAULT_TEST_USER
    with settings_changed(app, billing_enabled=False):
        async with open_tab(app) as tab:
            yield tab


@contextlib.asynccontextmanager
async def running(*loops):
    tasks = [asyncio.create_task(loop) for loop in loops]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture
async def synthesis_running(app, tab, _test_settings):
    async with running(
        run_result_consumer(app.state.redis_client),
        run_tts_worker(_test_settings.redis_url, "kokoro", Reader(tab), "worker"),
    ):
        yield


async def variant_hash(session, document_id: uuid.UUID, block: int, voice) -> str:
    text = (await spoken_texts(session, document_id))[block]
    return BlockVariant.get_hash(text=text, model_slug="kokoro", voice_slug=voice.slug, parameters=voice.parameters)


async def test_a_played_block_is_queued_then_ready_and_its_audio_can_be_fetched(
    client,
    app,
    session,
    kokoro,
    tab,
    synthesis_running,
):
    document_id = await create_document(client, 2)

    tab.play(document_id, 0)

    assert (await tab.hear())["status"] == "queued"
    ready = await tab.hear()
    assert (ready["status"], ready["block_idx"], ready["duration_ms"]) == ("cached", 0, 1000)
    assert json.loads(ready["word_timestamps"]) == [{"t": "Paragraph", "s": 0.0, "e": 1.0}]
    audio = await client.get(ready["audio_url"])
    assert (audio.content, audio.headers["content-type"]) == (
        b"OggS Paragraph 0 of the book is read aloud.",
        "audio/ogg",
    )


async def test_a_block_the_voice_fails_on_or_has_nothing_to_say_for_is_answered_as_such(
    client,
    kokoro,
    tab,
    synthesis_running,
):
    document_id = await create_document(client, 4)

    tab.play(document_id, 2)
    assert [(m["status"], m["error"]) for m in (await tab.hear(), await tab.hear())] == [
        ("queued", None),
        ("error", "Synthesis failed"),
    ]
    tab.play(document_id, 3)
    assert [(await tab.hear())["status"] for _ in range(2)] == ["queued", "skipped"]


async def test_a_block_already_prepared_is_answered_at_once_with_its_words(
    client,
    app,
    session,
    kokoro,
    tab,
):
    """Words are kept beside the audio: in Redis at first, then with it in the cache, or nowhere for an old block."""
    document_id = await create_document(client, 3)
    model_id, voice_id = kokoro.model_id, kokoro.id
    hashes = [await variant_hash(session, document_id, block, kokoro) for block in range(3)]
    for hash in hashes:
        session.add(BlockVariant(hash=hash, model_id=model_id, voice_id=voice_id, duration_ms=1000))
        await app.state.audio_cache.store(hash, b"OggS")
    await session.commit()
    await app.state.redis_client.set(TTS_TIMESTAMPS_CACHE.format(hash=hashes[0]), b"[0]")
    await app.state.audio_cache.store(f"{hashes[1]}:ts", b"[1]")

    tab.play(document_id, 0, 1, 2)

    answers = [await tab.hear() for _ in range(3)]
    assert [(a["status"], a["word_timestamps"]) for a in answers] == [
        ("cached", "[0]"),
        ("cached", "[1]"),
        ("cached", None),
    ]
    assert (await client.get(answers[2]["audio_url"])).content == b"OggS"


async def test_audio_no_longer_kept_is_not_found(client, session, kokoro):
    session.add(BlockVariant(hash="gone", model_id=kokoro.model_id, voice_id=kokoro.id))
    await session.commit()

    response = await client.get("/v1/audio/gone")

    assert (response.status_code, response.json()["detail"]) == (404, "Audio not cached")


async def test_blocks_past_the_documents_end_are_skipped(client, kokoro, tab):
    document_id = await create_document(client, 1)

    tab.play(document_id, -1, 1, 0)

    assert [(await tab.hear())["status"] for _ in range(3)] == ["skipped", "skipped", "queued"]


async def test_what_cannot_be_played_says_why(client, app, session, kokoro, tab):
    document_id = await create_document(client, 1)
    old = Document(user_id=DEFAULT_TEST_USER.id, original_text="", structured_content='{"blocks": 1}')
    session.add(old)
    await session.commit()

    tab.play(uuid.uuid4(), 0)
    tab.play(document_id, 0, voice="nobody")
    tab.play(old.id, 0)
    tab.say({"type": "sing"})
    tab.say({"type": "watch", "document_id": "not an id"})
    tab.say("{")
    tab.say("[]")

    errors = [(await tab.hear())["error"] for _ in range(7)]
    assert errors[0] == "Document not found or access denied"
    assert "nobody" in errors[1]
    assert "older version" in errors[2]
    assert errors[3] == "Unknown message type: sing"
    assert "document_id" in errors[4]
    assert errors[5:] == ["Invalid JSON", "Internal server error"]


async def test_playing_far_too_much_at_once_is_refused(client, kokoro, tab):
    document_id = await create_document(client, 1)
    batches = MAX_TTS_BLOCKS_PER_MINUTE // 32
    for _ in range(batches):
        tab.play(document_id, *[0] * 32)
    for _ in range(batches * 32):
        await tab.hear()

    tab.play(document_id, *[0] * 32)

    assert await tab.hear() == {"type": "error", "error": "Rate limit exceeded. Please slow down."}


async def test_a_reader_out_of_usage_is_told_and_nothing_is_queued(client, app, kokoro, tab):
    document_id = await create_document(client, 1)
    with settings_changed(app, billing_enabled=True):
        async with open_tab(app) as limited:
            limited.play(document_id, 0)
            answer = await limited.hear()

    assert (answer["status"], answer["recoverable"], answer["audio_url"]) == ("error", False, None)
    assert answer["error"].startswith("Out of TTS characters")
    assert await app.state.redis_client.zcard(QUEUE) == 0


async def test_one_block_failing_to_queue_leaves_the_others(client, app, session, kokoro, tab, monkeypatch):
    document_id = await create_document(client, 2)
    broken = TTS_INFLIGHT.format(hash=await variant_hash(session, document_id, 0, kokoro))
    await app.state.redis_client.sadd(broken, "not a marker")

    tab.play(document_id, 0, 1)

    # SET overwrites any type unless asked for the old value, which Redis then refuses to read
    assert [((m := await tab.hear())["block_idx"], m["status"]) for _ in range(2)] == [(0, "error"), (1, "queued")]


# The channel a tab hears its document on


async def test_a_tab_watching_a_document_hears_of_its_audio_job(client, kokoro, tab):
    document_id = await create_document(client, 1)

    tab.say({"type": "watch", "document_id": str(document_id)})

    message = await tab.hear()
    assert (message["type"], message["job"]) == ("audio_job", None)


async def test_a_message_that_cannot_be_forwarded_does_not_cost_the_next(client, app, kokoro, tab, monkeypatch):
    async def at_once(_seconds: float) -> None: ...

    monkeypatch.setattr(backoff, "asyncio", type("asyncio", (), {"sleep": staticmethod(at_once)}))
    redis = app.state.redis_client
    document_id = await create_document(client, 1)
    channel = get_pubsub_channel(DEFAULT_TEST_USER.id, str(document_id))
    tab.say({"type": "watch", "document_id": str(document_id)})
    await tab.hear()

    await redis.publish(channel, b"\xff")
    await redis.publish(channel, '"next"')

    assert await tab.hear() == "next"


@pytest.mark.parametrize(
    "next_message, how",
    [
        ("forwarded", OSError("connection reset")),
        ("answer", OSError("connection reset")),
        ("block", OSError("connection reset")),
        ("answer", RuntimeError("the socket is closed")),
    ],
)
async def test_a_tab_that_is_gone_is_let_go(client, app, kokoro, metrics_events, next_message, how):
    """The gateway finds out at the next message it sends."""
    app.dependency_overrides[authenticate_ws] = lambda: DEFAULT_TEST_USER
    document_id = await create_document(client, 1)
    channel = get_pubsub_channel(DEFAULT_TEST_USER.id, str(document_id))

    async with open_tab(app) as tab:
        tab.say({"type": "watch", "document_id": str(document_id)})
        await tab.hear()
        tab.gone = how
        if next_message == "forwarded":
            await app.state.redis_client.publish(channel, "{}")
        elif next_message == "answer":
            tab.say({"type": "sing"})
        else:
            tab.play(document_id, 0)
        await asyncio.wait_for(tab.found_gone.wait(), timeout=NEVER_S)

    heard = [e["event_type"] for e in metrics_events()]
    assert heard[-1] == "ws_disconnect"
    assert ("error" in heard) == isinstance(how, RuntimeError)


async def test_moving_the_cursor_with_nothing_asked_for_is_no_error(client, session, kokoro, tab):
    document_id = await create_document(client, 1)

    tab.say({"type": "cursor_moved", "document_id": str(document_id), "cursor": 0})
    tab.play(document_id, 0)

    assert (await tab.hear())["status"] == "queued"


async def test_moving_the_cursor_takes_waiting_blocks_off_the_queue(client, app, session, kokoro, tab):
    redis = app.state.redis_client
    document_id = await create_document(client, 2)
    tab.play(document_id, 0, 1)
    assert [(await tab.hear())["status"] for _ in range(2)] == ["queued", "queued"]
    evicted, replaced = [
        TTS_INFLIGHT.format(hash=await variant_hash(session, document_id, block, kokoro)) for block in (0, 1)
    ]
    await redis.set(replaced, "a-newer-job")

    tab.say({"type": "cursor_moved", "document_id": str(document_id), "cursor": 5})
    tab.say({"type": "sing"})
    await tab.hear()

    assert (await redis.zcard(QUEUE), await redis.hlen(TTS_JOBS)) == (0, 0)
    assert await redis.mget(evicted, replaced) == [None, b"a-newer-job"]


async def test_moving_the_cursor_leaves_a_block_a_worker_took(client, app, session, kokoro, tab):
    redis = app.state.redis_client
    document_id = await create_document(client, 1)
    moved = {"type": "cursor_moved", "document_id": str(document_id), "cursor": 0}

    async def play() -> None:
        tab.play(document_id, 0)
        assert (await tab.hear())["status"] == "queued"

    await play()
    [taken] = await redis.zrange(QUEUE, 0, -1)
    await redis.zrem(QUEUE, taken)
    await redis.hdel(TTS_JOBS, taken)
    tab.say(moved)
    await play()  # joins the job the worker has
    tab.say(moved)
    await play()

    marker = TTS_INFLIGHT.format(hash=await variant_hash(session, document_id, 0, kokoro))
    assert await redis.get(marker) == taken, "the worker's result is still awaited"
    assert await redis.zcard(QUEUE) == 0


# Hearing a voice before choosing it


async def test_a_voice_preview_waits_for_its_audio(client, app, session, kokoro, monkeypatch):
    waits = []

    async def spoken_meanwhile(seconds: float) -> None:
        waits.append(seconds)
        [variant] = (await session.exec(select(BlockVariant))).all()
        await app.state.redis_client.set(TTS_AUDIO_CACHE.format(hash=variant.hash), b"OggS")

    monkeypatch.setattr(synthesis, "asyncio", type("asyncio", (), {"sleep": staticmethod(spoken_meanwhile)}))

    with settings_changed(app, billing_enabled=False):
        first = (await client.get("/v1/models/kokoro/voices/af_heart/preview")).json()
        again = (await client.get("/v1/models/kokoro/voices/af_heart/preview")).json()

    assert (first["error"], len(waits)) == (None, 1)
    assert again == first
    assert (await client.get(first["audio_url"])).content == b"OggS"


async def test_a_voice_preview_that_never_comes_gives_up_after_fifteen_seconds(client, app, kokoro, monkeypatch):
    waited = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(synthesis, "asyncio", type("asyncio", (), {"sleep": staticmethod(sleep)}))

    with settings_changed(app, billing_enabled=False):
        preview = (await client.get("/v1/models/kokoro/voices/af_heart/preview")).json()

    assert (preview["audio_url"], preview["error"]) == (None, "Synthesis timed out")
    assert sum(waited) == pytest.approx(15, abs=0.2)


async def test_the_voices_of_a_model_are_those_active(client, session, kokoro):
    assert [v["slug"] for v in (await client.get("/v1/models/kokoro/voices")).json()] == ["af_heart"]
    kokoro.is_active = False
    await session.commit()

    assert (await client.get("/v1/models/kokoro/voices")).json() == []


# The consumer the workers' results reach


async def test_the_result_consumer_goes_on_after_a_result_it_cannot_read_or_use(
    client,
    app,
    session,
    kokoro,
    tab,
    monkeypatch,
    metrics_events,
):
    redis = app.state.redis_client
    monkeypatch.setattr(result_consumer, "POLL_S", 0.01)
    document_id = await create_document(client, 2)
    tab.play(document_id, 0, 1)
    assert [(await tab.hear())["status"] for _ in range(2)] == ["queued", "queued"]
    jobs = {}
    for wrapper in (await redis.hgetall(TTS_JOBS)).values():
        job = json.loads(json.loads(wrapper)["job"])
        jobs[job["block_idx"]] = {
            k: job[k] for k in ("job_id", "variant_hash", "user_id", "document_id", "block_idx")
        } | {
            "model_slug": "kokoro",
            "voice_slug": "af_heart",
            "text_length": 10,
            "usage_multiplier": 1.0,
            "worker_id": "worker",
            "processing_time_ms": 1,
            "queue_wait_ms": 1,
        }

    async def the_rest_arrives(_seconds: float) -> None:
        await redis.lpush(TTS_RESULTS, json.dumps(jobs[0] | {"audio_base64": "x"}))
        await redis.lpush(TTS_RESULTS, json.dumps(jobs[1] | {"audio_base64": "T2dnUw=="}))

    monkeypatch.setattr(backoff, "asyncio", type("asyncio", (), {"sleep": staticmethod(the_rest_arrives)}))

    idle = asyncio.Event()
    brpop = redis.brpop

    async def noticing_idleness(*args, **options):
        result = await brpop(*args, **options)
        if result is None:
            idle.set()
        return result

    monkeypatch.setattr(redis, "brpop", noticing_idleness)

    async with running(run_result_consumer(redis)):
        await asyncio.wait_for(idle.wait(), timeout=NEVER_S)
        await redis.lpush(TTS_RESULTS, "not a result")
        answers = [await tab.hear() for _ in range(2)]
        billed = await redis.xread({TTS_BILLING_STREAM: 0}, block=NEVER_S * 1000)
        assert billed, "no billing entry was written"

    assert {a["block_idx"]: a["status"] for a in answers} == {0: "error", 1: "cached"}
    [[_stream, entries]] = billed
    assert [json.loads(fields[b"data"])["block_idx"] for _, fields in entries] == [1]


@pytest.mark.parametrize(
    "changed",
    [{"text": "other"}, {"model_slug": "other"}, {"voice_slug": "other"}, {"parameters": {"voice": "a", "speed": 2.0}}],
    ids=["text", "model", "voice", "speed"],
)
def test_audio_is_shared_only_by_what_sounds_the_same(changed):
    spoken = {"text": "a", "model_slug": "kokoro", "voice_slug": "a", "parameters": {"voice": "a", "speed": 1.0}}
    same = spoken | {"parameters": {"speed": 1.0, "voice": "a"}}

    assert BlockVariant.get_hash(**same) == BlockVariant.get_hash(**spoken)
    assert BlockVariant.get_hash(**spoken | changed) != BlockVariant.get_hash(**spoken)
