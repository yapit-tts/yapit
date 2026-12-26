"""The gateway as a server starts it, on a database of its own; and what the process records about itself."""

import asyncio
import contextlib
import json
import logging
import socket
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import asyncpg
import httpx
import pymupdf
import pytest
import uvicorn
from alembic import command
from fastapi import FastAPI
from google.genai import types
from loguru import logger
from sqlalchemy.engine import make_url
from sqlmodel import select

from tests.deadline import NEVER_S
from tests.yapit.gateway.test_auth_migration import alembic_config
from yapit import gateway
from yapit.gateway import create_app, db, web_bot_auth
from yapit.gateway.api.v1 import documents
from yapit.gateway.api.v1.documents import DocumentPrepareResponse
from yapit.gateway.auth import User, authenticate, authenticate_optional
from yapit.gateway.config import Settings, get_settings
from yapit.gateway.document.processors.gemini import GeminiExtractor
from yapit.gateway.document.processors.openai_compat import OpenAIExtractor
from yapit.gateway.domain_models import Document, Plan, SubscriptionStatus, UsageLog, UserSubscription
from yapit.gateway.reservations import get_reservation

from ..yolo_stand_in import yolo_worker
from .conftest import put_in_environment
from .test_ai_extraction_billing import _upload
from .test_batch_extraction import Gemini
from .test_documents import poll_for_document

LEGACY_SELFHOST = "86c4c0dd6eeb"


@contextlib.asynccontextmanager
async def serving(app: FastAPI):
    """The app between start-up and shutdown, as an ASGI server takes it through them."""
    to_app: asyncio.Queue = asyncio.Queue()
    from_app: asyncio.Queue = asyncio.Queue()
    server = asyncio.create_task(app({"type": "lifespan", "asgi": {"version": "3.0"}}, to_app.get, from_app.put))

    async def step(name: str) -> None:
        to_app.put_nowait({"type": f"lifespan.{name}"})
        answer = await asyncio.wait_for(from_app.get(), timeout=NEVER_S)
        assert answer["type"] == f"lifespan.{name}.complete", answer.get("message")

    await step("startup")
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield client
    finally:
        await step("shutdown")
        await server


@pytest.fixture
async def own_settings(_test_settings, tmp_path, monkeypatch) -> Settings:
    """Settings of a second gateway, sharing nothing with the one the other tests ask."""
    name = f"t_{uuid.uuid4().hex[:12]}"
    url = make_url(_test_settings.database_url)
    admin = await asyncpg.connect(url.set(drivername="postgresql").render_as_string(hide_password=False))
    await admin.execute(f"CREATE DATABASE {name}")
    await admin.close()

    database_url = url.set(database=name).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_session_factory", None)
    monkeypatch.setattr(web_bot_auth, "_key", None)
    monkeypatch.setattr(web_bot_auth, "SIGNER_PORT", 0)
    return _test_settings.model_copy(
        update={
            "database_url": database_url,
            "redis_url": f"{_test_settings.redis_url}/1",
            "audio_cache_config": _test_settings.audio_cache_config.model_copy(update={"path": str(tmp_path / "a")}),
            "document_cache_config": _test_settings.audio_cache_config.model_copy(update={"path": str(tmp_path / "d")}),
            "extraction_cache_config": _test_settings.audio_cache_config.model_copy(
                update={"path": str(tmp_path / "e")}
            ),
            "audio_export_dir": str(tmp_path / "exports"),
            "images_dir": str(tmp_path / "images"),
            "log_dir": str(tmp_path / "logs"),
            "db_seed": True,
        }
    )


def closed_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


async def test_a_gateway_configured_by_its_environment_starts_with_everything_it_offers(
    own_settings, tmp_path, monkeypatch
):
    configured = own_settings.model_copy(
        update={
            "ai_processor": "gemini",
            "google_api_key": "no-such-key",
            "stripe_secret_key": "sk_test_none",
            "openai_tts_base_url": f"http://127.0.0.1:{closed_port()}/v1",
            "openai_tts_model": "a-speech-model",
            "openai_tts_voices": "alloy, nova",
        }
    )
    put_in_environment(configured, monkeypatch, tmp_path)
    tasks_before = asyncio.all_tasks()

    app = create_app()
    async with serving(app) as client:
        assert (await client.get("/health")).json() == {"status": "ok"}
        models = {model["slug"]: model for model in (await client.get("/v1/models")).json()}
        assert set(models) == {"kokoro", "openai-tts"}
        assert {voice["slug"] for voice in models["openai-tts"]["voices"]} == {"alloy", "nova"}
        assert isinstance(app.state.ai_extractor, GeminiExtractor)
        assert app.dependency_overrides[get_settings]() == configured

    assert asyncio.all_tasks() == tasks_before


READER = User(id="reader", is_anonymous=False)


@pytest.fixture
def gemini_settings(own_settings) -> Settings:
    return own_settings.model_copy(update={"ai_processor": "gemini", "google_api_key": "no-such-key"})


def gateway_for_reader(settings: Settings) -> FastAPI:
    app = create_app(settings)
    for dependency in (authenticate, authenticate_optional):
        app.dependency_overrides[dependency] = lambda: READER
    return app


@contextlib.contextmanager
def set_when_logged(message: str):
    logged = asyncio.Event()
    sink = logger.add(lambda line: logged.set() if message in line else None)
    try:
        yield logged
    finally:
        logger.remove(sink)


def extract_through(app: FastAPI, gemini: Gemini, tmp_path) -> None:
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Extract this page.")
    app.state.ai_extractor = GeminiExtractor(
        client=gemini,
        redis=app.state.redis_client,
        image_storage=app.state.image_storage,
        prompt_path=prompt,
    )


async def subscribe_reader() -> None:
    async with db.create_session() as session:
        plan = (await session.exec(select(Plan).where(Plan.name == "Basic"))).one()
        now = datetime.now(UTC)
        session.add(
            UserSubscription(
                user_id=READER.id,
                plan_id=plan.id,
                status=SubscriptionStatus.active,
                current_period_start=now,
                current_period_end=now + timedelta(days=30),
            )
        )
        await session.commit()


async def submit_batch(client: httpx.AsyncClient) -> str:
    """Submit a file of a subscribed reader's as a batch; returns its content hash."""
    await subscribe_reader()
    prepared = await _upload(client, 1)
    body = {"hash": prepared.hash, "ai_transform": True, "batch_mode": True}
    response = await client.post("/v1/documents/document", json=body)
    assert response.status_code == 202, response.text
    return prepared.content_hash


async def seen_at_the_next_gateway(settings: Settings, content_hash: str) -> tuple[str, str | None, bool]:
    """The batch's status and error, and whether its reservation is held."""
    app = gateway_for_reader(settings.model_copy(update={"ai_processor": None}))  # one that asks Gemini nothing
    async with serving(app) as client:
        batch = (await client.get(f"/v1/documents/batch/{content_hash}/status")).json()
        reservation = await get_reservation(app.state.redis_client, READER.id, content_hash)
    return batch["status"], batch["error"], reservation is not None


async def test_a_gateway_told_to_stop_finishes_the_batch_it_is_preparing(gemini_settings, tmp_path):
    app = gateway_for_reader(gemini_settings)
    uploading = asyncio.Event()

    with set_when_logged("Waiting for 1 extractions") as waited_for:

        class SlowGemini(Gemini):
            async def upload(self, file, config):
                uploading.set()
                await waited_for.wait()
                return await super().upload(file, config)

        async with serving(app) as client:
            extract_through(app, SlowGemini(), tmp_path)
            async with yolo_worker(app.state.redis_client):
                content_hash = await submit_batch(client)
                await asyncio.wait_for(uploading.wait(), NEVER_S)

    assert await seen_at_the_next_gateway(gemini_settings, content_hash) == ("PENDING", None, True)


async def test_a_stopped_gateway_says_the_batch_it_could_not_finish_preparing_failed(gemini_settings, monkeypatch):
    monkeypatch.setattr(gateway, "EXTRACTION_DEADLINE_S", 0)

    async with serving(gateway_for_reader(gemini_settings)) as client:
        content_hash = await submit_batch(client)  # no YOLO worker runs, so it waits for its figures

    message = "The server restarted while preparing your document. Please try again."
    assert await seen_at_the_next_gateway(gemini_settings, content_hash) == ("FAILED", message, False)


class PageGemini(Gemini):
    """Answers each page with its number, once `answers` lets it."""

    def __init__(self, answers: dict[int, asyncio.Event] | None = None) -> None:
        super().__init__()
        self.answers = answers or {}
        self.asked: asyncio.Queue[int] = asyncio.Queue()
        self.aio.models = SimpleNamespace(generate_content=self.generate_content)

    async def generate_content(self, model, contents, config) -> types.GenerateContentResponse:
        [pdf] = [part.inline_data.data for part in contents if isinstance(part, types.Part)]
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            page = int(doc[0].get_text().split()[1])
        self.asked.put_nowait(page)
        if page in self.answers:
            await self.answers[page].wait()
        return types.GenerateContentResponse(
            candidates=[types.Candidate(content=types.Content(parts=[types.Part(text=f"Read page {page}.")]))],
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=100, candidates_token_count=10, total_token_count=110
            ),
        )


CUT_OFF = "The server restarted while extracting your document. Please try again."


async def extract(client: httpx.AsyncClient, prepared: DocumentPrepareResponse, ai_transform: bool = True) -> str:
    body = {"hash": prepared.hash, "ai_transform": ai_transform}
    response = await client.post("/v1/documents/document", json=body)
    assert response.status_code == 202, response.text
    return response.json()["extraction_id"]


async def pages_billed() -> list[int]:
    async with db.create_session() as session:
        return sorted(row.details["page_idx"] for row in await session.exec(select(UsageLog)))


async def test_a_gateway_told_to_stop_finishes_the_extraction_under_way(gemini_settings, tmp_path):
    app = gateway_for_reader(gemini_settings)
    with set_when_logged("Waiting for 1 extractions") as waited_for:
        async with serving(app) as client:
            gemini = PageGemini({0: waited_for})
            extract_through(app, gemini, tmp_path)
            await subscribe_reader()
            prepared = await _upload(client, 1)
            async with yolo_worker(app.state.redis_client):
                extraction_id = await extract(client, prepared)
                await asyncio.wait_for(gemini.asked.get(), NEVER_S)

    app = gateway_for_reader(gemini_settings)
    async with serving(app) as client:
        seen = await poll_for_document(client, extraction_id)
        document = (await client.get(f"/v1/documents/{seen.document_id}")).json()
        assert document["original_text"] == "Read page 0."
        assert await get_reservation(app.state.redis_client, READER.id, prepared.content_hash) is None
        assert await pages_billed() == [0]


async def test_an_extraction_a_stopping_gateway_cuts_off_says_so_and_bills_each_page_once(
    gemini_settings, tmp_path, monkeypatch
):
    monkeypatch.setattr(gateway, "EXTRACTION_DEADLINE_S", 0)
    tasks_before = asyncio.all_tasks()

    app = gateway_for_reader(gemini_settings)
    async with serving(app) as client:
        extract_through(app, PageGemini({1: asyncio.Event()}), tmp_path)
        cached = asyncio.Event()
        store = app.state.extraction_cache.store

        async def store_and_tell(key: str, data: bytes):
            await store(key, data)
            cached.set()

        monkeypatch.setattr(app.state.extraction_cache, "store", store_and_tell)
        await subscribe_reader()
        prepared = await _upload(client, 2)
        async with yolo_worker(app.state.redis_client):
            extraction_id = await extract(client, prepared)
            await asyncio.wait_for(cached.wait(), NEVER_S)

    assert asyncio.all_tasks() == tasks_before

    app = gateway_for_reader(gemini_settings)
    async with serving(app) as client:
        seen = await poll_for_document(client, extraction_id)
        assert seen.error == CUT_OFF
        assert await get_reservation(app.state.redis_client, READER.id, prepared.content_hash) is None
        assert await pages_billed() == [0]

        extract_through(app, PageGemini(), tmp_path)
        async with yolo_worker(app.state.redis_client):
            seen = await poll_for_document(client, await extract(client, prepared))
        assert seen.document_id
        assert await pages_billed() == [0, 1]


async def test_pages_answered_while_another_is_being_cached_are_billed_when_cut_off(
    gemini_settings, tmp_path, monkeypatch
):
    monkeypatch.setattr(gateway, "EXTRACTION_DEADLINE_S", 0)

    app = gateway_for_reader(gemini_settings)
    with (
        set_when_logged("Cutting off 1 extractions") as cut_off,
        set_when_logged("Page 1: ") as first_answered,
        set_when_logged("Page 2: ") as second_answered,
    ):
        async with serving(app) as client:
            extract_through(app, PageGemini(), tmp_path)
            store = app.state.extraction_cache.store

            async def store_once_cut_off(key: str, data: bytes):
                await cut_off.wait()
                return await store(key, data)

            monkeypatch.setattr(app.state.extraction_cache, "store", store_once_cut_off)
            await subscribe_reader()
            prepared = await _upload(client, 2)
            async with yolo_worker(app.state.redis_client):
                extraction_id = await extract(client, prepared)
                await asyncio.wait_for(asyncio.gather(first_answered.wait(), second_answered.wait()), NEVER_S)

    async with serving(gateway_for_reader(gemini_settings)) as client:
        assert (await poll_for_document(client, extraction_id)).error == CUT_OFF
        assert await pages_billed() == [0, 1]


async def test_a_document_stored_as_the_gateway_cuts_its_extraction_off_reaches_its_reader(own_settings, monkeypatch):
    monkeypatch.setattr(gateway, "EXTRACTION_DEADLINE_S", 0)
    stored = asyncio.Event()

    app = gateway_for_reader(own_settings)
    with set_when_logged("Cutting off 1 extractions") as cut_off:

        @contextlib.asynccontextmanager
        async def session_slow_to_close():
            async with db.create_session() as session:
                yield session
            stored.set()
            await cut_off.wait()

        monkeypatch.setattr(documents, "create_session", session_slow_to_close)
        async with serving(app) as client:
            extraction_id = await extract(client, await _upload(client, 1), ai_transform=False)
            await asyncio.wait_for(stored.wait(), NEVER_S)

    async with serving(gateway_for_reader(own_settings)) as client:
        seen = await poll_for_document(client, extraction_id)
        [document] = (await client.get("/v1/documents")).json()
        assert str(seen.document_id) == document["id"]


async def test_a_free_extraction_a_stopping_gateway_cuts_off_says_so(own_settings, monkeypatch):
    monkeypatch.setattr(gateway, "EXTRACTION_DEADLINE_S", 0)

    async def never_done(content, pages):
        await asyncio.Event().wait()
        yield

    monkeypatch.setattr(documents.pdf, "extract", never_done)
    async with serving(gateway_for_reader(own_settings)) as client:
        extraction_id = await extract(client, await _upload(client, 1), ai_transform=False)

    async with serving(gateway_for_reader(own_settings)) as client:
        assert (await poll_for_document(client, extraction_id)).error == CUT_OFF


async def test_library_warnings_reach_the_gateways_log_file_once_migrations_have_run(own_settings, tmp_path):
    libraries = ["stripe", "httpx", "uvicorn.error"]
    uvicorn.Config(create_app)  # sets up uvicorn's loggers, as the server does before it makes the app

    async with serving(create_app(own_settings)):
        for library in libraries:
            logging.getLogger(library).info("%s is fine", library)
            logging.getLogger(library).warning("%s is in trouble", library)

    lines = (tmp_path / "logs" / "gateway.jsonl").read_text().splitlines()
    messages = [json.loads(line)["record"]["message"] for line in lines]
    assert [m for m in messages if m.endswith("is in trouble")] == [f"{library} is in trouble" for library in libraries]
    assert not [m for m in messages if m.endswith("is fine")]


async def test_a_selfhosted_database_from_before_alembic_is_upgraded_keeping_its_documents(own_settings):
    await asyncio.to_thread(command.upgrade, alembic_config(), LEGACY_SELFHOST)
    legacy = await asyncpg.connect(own_settings.database_url.replace("+asyncpg", ""))
    await legacy.execute("DROP TABLE alembic_version")
    await legacy.execute(
        "INSERT INTO document (id, user_id, is_public, title, original_text, structured_content, audio_characters)"
        " VALUES (gen_random_uuid(), 'selfhost', false, 'Kept', 'text', '{}', 4)"
    )
    await legacy.close()
    app = create_app(
        own_settings.model_copy(
            update={
                "ai_processor": "openai",
                "ai_processor_base_url": "http://llm.test/v1",
                "ai_processor_api_key": "none",
                "ai_processor_model": "a-vision-model",
                "openai_tts_base_url": f"http://127.0.0.1:{closed_port()}/v1",
                "openai_tts_voices": "alloy",
            }
        )
    )

    async with serving(app):
        async with db.create_session() as session:
            assert (await session.exec(select(Document.title))).all() == ["Kept"]
            assert {plan.name for plan in await session.exec(select(Plan))} == {"Free", "Voice", "Basic"}
        assert isinstance(app.state.ai_extractor, OpenAIExtractor)


async def test_a_development_gateway_starts_with_an_emptied_database_each_time(own_settings):
    settings = own_settings.model_copy(update={"db_drop_and_recreate": True, "db_seed": False})
    async with serving(create_app(settings)), db.create_session() as session:
        session.add(Document(user_id="u", title="Old", original_text="t", structured_content="{}"))
        await session.commit()

    async with serving(create_app(settings)) as client:
        async with db.create_session() as session:
            assert (await session.exec(select(Document))).all() == []
        assert (await client.get("/v1/models")).json() == []


def test_settings_come_from_the_app_never_from_a_default():
    with pytest.raises(NotImplementedError):
        get_settings()


async def test_the_extraction_prompt_can_be_read(client):
    prompt = (await client.get("/v1/extraction-prompt")).text

    assert "markdown" in prompt.lower()


async def test_too_many_requests_are_told_to_wait(browser, app, monkeypatch):
    limiter = app.state.limiter
    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()

    answers = [await browser.post("/v1/auth/email/start", json={"email": f"{i}@example.com"}) for i in range(11)]

    assert [answer.status_code for answer in answers] == [202] * 10 + [429]
    assert answers[-1].json() == {"detail": "Too many requests. Please wait a moment and try again."}
    limiter.reset()


async def test_a_starting_gateway_records_the_commit_its_version_endpoint_reports(
    client, metrics_events, tmp_path, monkeypatch
):
    version_file = tmp_path / "version.txt"
    version_file.write_text("3f2c9e1d0b7a\n")
    monkeypatch.setattr(gateway, "VERSION_FILE", version_file)

    gateway.record_startup()

    [started] = [e for e in metrics_events() if e["event_type"] == "gateway_started"]
    assert started["data"]["commit"] == "3f2c9e1d0b7a"
    assert started["data"]["container"]
    assert (await client.get("/version")).json() == {"commit": "3f2c9e1d0b7a"}


async def test_a_gateway_built_without_a_commit_records_it_as_unknown(metrics_events, tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "VERSION_FILE", tmp_path / "absent.txt")

    gateway.record_startup()

    [started] = [e for e in metrics_events() if e["event_type"] == "gateway_started"]
    assert started["data"]["commit"] == "unknown"
