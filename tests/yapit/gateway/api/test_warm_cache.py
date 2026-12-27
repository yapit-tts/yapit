"""`python -m yapit.gateway.warm_cache`, run against the queue a gateway and its worker drain."""

import asyncio
import runpy
from types import SimpleNamespace

import pytest
import redis.asyncio as redis

from tests.deadline import NEVER_S
from yapit.contracts import TTS_BILLING_STREAM
from yapit.gateway import db, synthesis
from yapit.gateway.cache_persister import run_cache_persister
from yapit.gateway.domain_models import BlockVariant, Document, TTSModel, Voice
from yapit.gateway.markdown import parse_markdown
from yapit.gateway.preview_sentences import preview_sentences
from yapit.gateway.result_consumer import run_result_consumer
from yapit.gateway.warm_cache import SHOWCASE_DOCS
from yapit.synth import SynthAdapter
from yapit.workers.tts_loop import run_tts_worker

from .conftest import put_in_environment
from .test_playback import running


class Reader(SynthAdapter):
    async def initialize(self) -> None: ...

    async def synthesize(self, text: str, **_kwargs) -> bytes:
        return f"OggS {text}".encode()

    def calculate_duration_ms(self, audio_bytes: bytes) -> int:
        return 1000


@pytest.fixture
def warm_cache(_test_settings, tmp_path, monkeypatch):
    """Runs the command to its end, in a thread since it brings its own event loop; returns its exit code."""
    put_in_environment(_test_settings, monkeypatch, tmp_path)

    def run() -> int:
        with pytest.raises(SystemExit) as exited:
            runpy.run_module("yapit.gateway.warm_cache", run_name="__main__")
        return exited.value.code

    async def run_beside_the_gateway() -> int:
        # The command opens the database of its process, which here is also the test's
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(db, "_engine", None)
            patch.setattr(db, "_session_factory", None)
            return await asyncio.to_thread(run)

    return run_beside_the_gateway


@pytest.fixture
def until_more_is_spoken(_test_settings):
    """Stands in for the wait between two looks for a block's audio: ends once another block has audio."""
    last_heard = ["0"]

    async def sleep(_interval: float) -> None:
        async with redis.from_url(_test_settings.redis_url) as client:
            heard = await client.xread({TTS_BILLING_STREAM: last_heard[-1]}, count=1, block=NEVER_S * 1000)
        assert heard, "no block got audio"
        [[_stream, [(entry_id, _)]]] = heard
        last_heard.append(entry_id)

    return sleep


async def pinned(cache) -> set[str]:
    reader = await cache._get_reader()
    return {key for (key,) in await reader.execute_fetchall("SELECT key FROM cache WHERE pinned=1")}


async def test_previews_and_showcase_documents_are_synthesized_once_and_then_pinned(
    app, session, _test_settings, warm_cache, persisted, until_more_is_spoken, monkeypatch
):
    monkeypatch.setattr(synthesis, "asyncio", SimpleNamespace(sleep=until_more_is_spoken))
    model = TTSModel(slug="kokoro", name="Kokoro")
    english, spanish = Voice(slug="af_heart", name="Heart", lang="en-us"), Voice(slug="ef_dora", name="Dora", lang="es")
    model.voices = [english, spanish, Voice(slug="af_old", name="Old", lang="en-us", is_active=False)]
    session.add(model)
    multilingual = Voice(slug="alloy", name="Alloy", lang=None)
    session.add(TTSModel(slug="openai-tts", name="Speech server", voices=[multilingual]))
    document = Document(
        id=SHOWCASE_DOCS[0].id,
        user_id="showcase",
        title="File Over App",
        original_text="Files outlive apps.",
        structured_content=app.state.document_transformer.transform(
            parse_markdown("Files outlive apps.")
        ).model_dump_json(),
    )
    session.add(document)
    await session.commit()
    cache = app.state.audio_cache
    await cache.store("no-longer-warmed", b"OggS", pinned=True)
    expected = {
        BlockVariant.get_hash(text, model, voice.slug, voice.parameters)
        for model, voice, texts in [
            ("kokoro", english, [*preview_sentences("en-us"), "Files outlive apps."]),
            ("kokoro", spanish, preview_sentences("es")),
            ("openai-tts", multilingual, [*preview_sentences(None), "Files outlive apps."]),
        ]
        for text in texts
    }

    async with running(
        run_result_consumer(app.state.redis_client),
        run_cache_persister(app.state.redis_client, cache),
        run_tts_worker(_test_settings.redis_url, "kokoro", Reader(), "worker"),
        run_tts_worker(_test_settings.redis_url, "openai-tts", Reader(), "speech-server"),
    ):
        assert await warm_cache() == 0
        await persisted(len(expected))

    # No worker any more, so a second run succeeds only on what the first one left
    assert await warm_cache() == 0
    assert await pinned(cache) == expected


async def test_warming_without_a_worker_fails(session, kokoro, warm_cache, monkeypatch):
    monkeypatch.setattr(synthesis, "asyncio", SimpleNamespace(sleep=lambda _interval: asyncio.sleep(0)))

    assert await warm_cache() == 1
