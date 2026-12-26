"""The gateway as a server starts it, on a database of its own; and what the process records about itself."""

import asyncio
import contextlib
import json
import logging
import socket
import uuid

import asyncpg
import httpx
import pytest
import uvicorn
from alembic import command
from fastapi import FastAPI
from sqlalchemy.engine import make_url
from sqlmodel import select

from tests.yapit.gateway.test_auth_migration import alembic_config
from yapit import gateway
from yapit.gateway import create_app, db, web_bot_auth
from yapit.gateway.config import Settings, get_settings
from yapit.gateway.document.processors.gemini import GeminiExtractor
from yapit.gateway.document.processors.openai_compat import OpenAIExtractor
from yapit.gateway.domain_models import Document, Plan

from .conftest import put_in_environment

LEGACY_SELFHOST = "86c4c0dd6eeb"


@contextlib.asynccontextmanager
async def serving(app: FastAPI):
    """The app between start-up and shutdown, as an ASGI server takes it through them."""
    to_app: asyncio.Queue = asyncio.Queue()
    from_app: asyncio.Queue = asyncio.Queue()
    server = asyncio.create_task(app({"type": "lifespan", "asgi": {"version": "3.0"}}, to_app.get, from_app.put))

    async def step(name: str) -> None:
        to_app.put_nowait({"type": f"lifespan.{name}"})
        answer = await asyncio.wait_for(from_app.get(), timeout=30)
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
