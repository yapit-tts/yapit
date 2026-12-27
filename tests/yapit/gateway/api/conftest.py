import asyncio
import datetime as dt
import json
import re
import shutil
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pytest_asyncio
import redis.asyncio as aioredis
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel, text
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

from tests.deadline import NEVER_S
from yapit.gateway import audio_export, clock, create_app, metrics
from yapit.gateway.audio_export import ExportStore
from yapit.gateway.auth import User, authenticate, authenticate_optional
from yapit.gateway.auth.mailer import Email
from yapit.gateway.cache import CacheConfig
from yapit.gateway.config import Settings, get_settings
from yapit.gateway.db import close_db, create_session, get_engine, init_db
from yapit.gateway.deps import create_cache, create_image_storage, get_stripe_client
from yapit.gateway.domain_models import (
    Plan,
    PlanTier,
    SubscriptionStatus,
    TTSModel,
    UsagePeriod,
    UserSubscription,
    Voice,
)
from yapit.gateway.markdown.transformer import DocumentTransformer

from .stripe_stand_in import WEBHOOK_SECRET, StripeApi
from .test_billing_webhook import ensure_plan

DEFAULT_TEST_USER = User(id="default-test-user", is_anonymous=False)
APP_URL = "https://yapit.test"
SAME_ORIGIN = {"Origin": APP_URL}
SESSION_COOKIE = "__Host-yapit_session"  # APP_URL is https


class RecordingMailer:
    def __init__(self):
        self.sent: list[Email] = []

    async def send(self, email: Email) -> None:
        self.sent.append(email)


def _make_delete_statements():
    """Deferred because SQLModel.metadata isn't populated at import time.

    DELETE FROM is faster than TRUNCATE in testcontainers (0.43s → ~0.01s)
    because TRUNCATE acquires AccessExclusiveLock on each table.
    """
    # Reverse of sorted_tables = children before parents (FK safe)
    return [text(f"DELETE FROM {t.name}") for t in reversed(SQLModel.metadata.sorted_tables)]


_delete_stmts = None


@pytest.fixture(scope="session")
def postgres_container():
    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as postgres:
        yield postgres


@pytest.fixture(scope="session")
def redis_container():
    with RedisContainer("redis:7-alpine") as redis:
        yield redis


@pytest_asyncio.fixture(scope="session")
async def _create_schema(postgres_container):
    """Create DB schema once for the entire test session."""
    engine = create_async_engine(postgres_container.get_connection_url())
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    await engine.dispose()


@pytest.fixture(scope="session")
def _test_settings(postgres_container, redis_container, tmp_path_factory):
    scratch = tmp_path_factory.mktemp("gateway")
    return Settings(
        database_url=postgres_container.get_connection_url(),
        redis_url=f"redis://{redis_container.get_container_host_ip()}:{redis_container.get_exposed_port(6379)}",
        audio_cache_config=CacheConfig(path=str(scratch / "audio_cache")),
        audio_export_dir=str(scratch / "audio_exports"),
        document_cache_config=CacheConfig(path=str(scratch / "document_cache")),
        extraction_cache_config=CacheConfig(path=str(scratch / "extraction_cache")),
        image_storage_type="local",
        images_dir=str(scratch / "images"),
        app_url=APP_URL,
        smtp_host="",
        tts_processors_file="tests/empty_processors.json",
        ai_processor=None,
        auth_enabled=True,
        billing_enabled=True,
        ratelimit_enabled=False,
        metrics_database_url=None,
        # tests/conftest.py loads .env, which holds live keys on a developer's machine
        stripe_secret_key=None,
        stripe_webhook_secret=None,
        google_api_key=None,
        openai_tts_base_url=None,
        log_dir=str(scratch / "logs"),
        sqlalchemy_echo=False,
        db_drop_and_recreate=False,
        db_seed=False,
    )


@pytest_asyncio.fixture(scope="session")
async def _shared_app(_create_schema, _test_settings) -> FastAPI:
    """Session-scoped app: containers, schema, and app state created once."""
    settings = _test_settings

    @asynccontextmanager
    async def _test_lifespan(app: FastAPI):
        """Minimal lifespan: app state only, no background tasks."""
        init_db(settings)
        app.state.redis_client = await aioredis.from_url(settings.redis_url, decode_responses=False)
        app.state.audio_cache = create_cache(settings.audio_cache_type, settings.audio_cache_config)
        app.state.export_store = open_export_store(settings)
        app.state.document_cache = create_cache(settings.document_cache_type, settings.document_cache_config)
        app.state.extraction_cache = create_cache(settings.extraction_cache_type, settings.extraction_cache_config)
        app.state.image_storage = create_image_storage(settings)
        app.state.document_transformer = DocumentTransformer(
            max_block_chars=settings.max_block_chars,
            soft_limit_mult=settings.soft_limit_mult,
            min_chunk_size=settings.min_chunk_size,
        )
        app.state.ai_extractor_config = None
        app.state.ai_extractor = None
        app.state.mailer = RecordingMailer()
        yield
        for cache in [app.state.audio_cache, app.state.document_cache, app.state.extraction_cache]:
            await cache.close()
        await app.state.redis_client.aclose()
        await close_db()

    app = create_app(settings)
    app.router.lifespan_context = _test_lifespan
    app.dependency_overrides[authenticate] = lambda: DEFAULT_TEST_USER
    app.dependency_overrides[authenticate_optional] = lambda: DEFAULT_TEST_USER

    async with app.router.lifespan_context(app):
        yield app


@pytest_asyncio.fixture(autouse=True)
async def _clean_tables(_shared_app, _test_settings):
    """Clear all state between tests: DB rows, Redis, and SQLite caches."""
    global _delete_stmts
    if _delete_stmts is None:
        _delete_stmts = _make_delete_statements()

    engine = get_engine()
    async with engine.begin() as conn:
        for stmt in _delete_stmts:
            await conn.execute(stmt)
    await _shared_app.state.redis_client.flushdb()
    _shared_app.state.mailer = RecordingMailer()
    for build in list(audio_export._builds.values()):
        build.task.cancel()
        await asyncio.gather(build.task, return_exceptions=True)
    shutil.rmtree(_test_settings.audio_export_dir, ignore_errors=True)
    _shared_app.state.export_store = open_export_store(_test_settings)
    for cache in [_shared_app.state.audio_cache, _shared_app.state.document_cache, _shared_app.state.extraction_cache]:
        writer = await cache._get_writer()
        await writer.execute("DELETE FROM cache")
        await writer.commit()


def open_export_store(settings: Settings) -> ExportStore:
    return ExportStore.open(Path(settings.audio_export_dir), settings.audio_export_max_size_mb * 1024 * 1024)


@pytest.fixture
def app(_shared_app):
    """The shared app; what a test overrides in it ends with the test."""
    overrides = dict(_shared_app.dependency_overrides)
    yield _shared_app
    _shared_app.dependency_overrides = overrides


@pytest.fixture
def test_user():
    return User(id="test-user-123", is_anonymous=False, email="test@example.com")


@pytest.fixture
def as_test_user(app, test_user):
    app.dependency_overrides[authenticate] = lambda: test_user
    app.dependency_overrides[authenticate_optional] = lambda: test_user
    return test_user


@pytest.fixture
def as_subscribed_user(app, subscribed_user):
    user = User(id=subscribed_user["user_id"], is_anonymous=False)
    app.dependency_overrides[authenticate] = lambda: user
    app.dependency_overrides[authenticate_optional] = lambda: user
    return user


@pytest_asyncio.fixture
async def client(app):
    async with AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest_asyncio.fixture
async def session():
    async with create_session() as session:
        yield session


@pytest.fixture
async def subscribed_user(session):
    """Create a subscribed user with a plan and usage data for waterfall testing."""
    now = datetime.now(tz=dt.UTC)

    plan = Plan(
        tier=PlanTier.basic,
        name="Test Basic",
        server_kokoro_characters=10_000,
        premium_voice_characters=5_000,
        ocr_tokens=100_000,
    )
    session.add(plan)
    await session.flush()

    # Create subscription with rollover/purchased for waterfall testing
    subscription = UserSubscription(
        user_id="test-subscribed-user",
        plan_id=plan.id,
        status=SubscriptionStatus.active,
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=29),
        rollover_tokens=50_000,
        rollover_voice_chars=2_000,
        purchased_tokens=25_000,
        purchased_voice_chars=1_000,
    )
    session.add(subscription)

    # Create usage period (starts empty)
    usage_period = UsagePeriod(
        user_id="test-subscribed-user",
        period_start=subscription.current_period_start,
        period_end=subscription.current_period_end,
        server_kokoro_characters=0,
        premium_voice_characters=0,
        ocr_tokens=0,
    )
    session.add(usage_period)
    await session.commit()

    return {
        "user_id": "test-subscribed-user",
        "plan": plan,
        "subscription": subscription,
        "usage_period": usage_period,
    }


@pytest.fixture
def stripe_api(app):
    api = StripeApi()
    app.dependency_overrides[get_stripe_client] = lambda: api.client
    with settings_changed(app, stripe_webhook_secret=WEBHOOK_SECRET):
        yield api
    app.dependency_overrides.pop(get_stripe_client)


@pytest.fixture
async def basic(session):
    return await ensure_plan(
        session,
        tier=PlanTier.basic,
        monthly_price_id="price_basic_m",
        yearly_price_id="price_basic_y",
        ocr_tokens=1000,
        premium_voice_characters=100,
    )


@pytest.fixture
def set_time(monkeypatch):
    """Moves the clock that says which allowance month it is."""
    return lambda moment: monkeypatch.setattr(clock, "now", lambda: moment)


@pytest.fixture
async def kokoro(session):
    model = TTSModel(slug="kokoro", name="Kokoro")
    voice = Voice(slug="af_heart", name="Heart", lang="en-us", model=model)
    session.add(model)
    session.add(voice)
    await session.commit()
    return voice


@pytest.fixture
def real_auth(app):
    """Authenticate requests the way production does, instead of as a fixed test user."""
    overrides = {dep: app.dependency_overrides.pop(dep) for dep in (authenticate, authenticate_optional)}
    yield
    app.dependency_overrides.update(overrides)


@pytest_asyncio.fixture
async def browser(app, real_auth):
    """A client at the app's origin that keeps cookies, like the browser the frontend runs in."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=APP_URL) as client:
        yield client


@contextmanager
def recorded_statements():
    """Collects the SQL sent to the database."""
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = get_engine().sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


# Signing in through the API, as the frontend does


@contextmanager
def settings_changed(app, **changes):
    original = app.dependency_overrides[get_settings]
    changed = original().model_copy(update=changes)
    app.dependency_overrides[get_settings] = lambda: changed
    try:
        yield changed
    finally:
        app.dependency_overrides[get_settings] = original


def put_in_environment(settings: Settings, monkeypatch, directory: Path) -> None:
    """Leave a process started in `directory` to read exactly these settings from its environment."""
    monkeypatch.chdir(directory)  # Settings also reads the .env of the directory it runs in
    values = settings.model_dump(mode="json")
    for name in [name for name, value in values.items() if isinstance(value, dict)]:
        values |= {f"{name}__{key}": value for key, value in values.pop(name).items()}
    for name, value in values.items():
        if value is None:
            monkeypatch.delenv(name.upper(), raising=False)
        else:
            monkeypatch.setenv(name.upper(), value if isinstance(value, str) else json.dumps(value))


def mailed_link(app) -> str:
    mail: Email = app.state.mailer.sent[-1]
    return next(word for word in mail.text.split() if "/auth/email" in word)


async def request_sign_in(browser, app, email: str) -> tuple[str, str]:
    """Ask for a sign-in email; return the link's token and the code, read off the mail as a person would."""
    response = await browser.post("/v1/auth/email/start", json={"email": email})
    assert response.status_code == 202, response.text
    mail: Email = app.state.mailer.sent[-1]
    token = parse_qs(urlsplit(mailed_link(app)).fragment)["token"][0]
    code = re.search(r"\b\d{6}\b", mail.text)
    assert code is not None
    return token, code.group()


async def sign_in(browser, app, email: str) -> dict:
    token, _ = await request_sign_in(browser, app, email)
    response = await browser.post("/v1/auth/email/verify", json={"token": token}, headers=SAME_ORIGIN)
    assert response.status_code == 200, response.text
    return response.json()["user"]


async def signed_in_user(browser) -> dict | None:
    response = await browser.get("/v1/auth/session")
    assert response.status_code == 200
    return response.json()["user"]


@pytest.fixture
def persisted(metrics_events):
    """Waits until the persister has reported these many entries written."""

    async def wait(entries: int) -> None:
        async with asyncio.timeout(NEVER_S):
            while entries > 0:
                event = await metrics._write_queue.get()
                if event["event_type"] == "cache_persisted":
                    entries -= event["data"]["batch_size"]

    return wait
