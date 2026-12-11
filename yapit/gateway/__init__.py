import asyncio
import datetime as dt
import socket
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import redis.asyncio as redis
import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from loguru import logger
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy import func
from sqlmodel import col, delete, select

from yapit.contracts import (
    TTS_JOBS,
    YOLO_JOBS,
)
from yapit.gateway import web_bot_auth
from yapit.gateway.api.v1 import routers as v1_routers
from yapit.gateway.api_tts_dispatcher import run_api_tts_dispatcher
from yapit.gateway.audio_export import ExportStore, run_export_sweeper
from yapit.gateway.audio_job import run_audio_job_feeder
from yapit.gateway.auth import ANONYMOUS_ID_PREFIX
from yapit.gateway.auth.mailer import create_mailer
from yapit.gateway.billing_consumer import run_billing_consumer
from yapit.gateway.billing_sync import run_billing_sync_loop
from yapit.gateway.cache import Cache
from yapit.gateway.cache_persister import run_cache_persister
from yapit.gateway.config import Settings, get_settings
from yapit.gateway.db import close_db, create_session, init_db, prepare_database
from yapit.gateway.deps import create_cache, create_image_storage
from yapit.gateway.document.batch_poller import BatchPoller
from yapit.gateway.document.defuddle_client import close_defuddle_client, init_defuddle_client
from yapit.gateway.document.processors.gemini import GeminiExtractor, create_gemini_config
from yapit.gateway.document.processors.openai_compat import OpenAIExtractor, create_openai_config
from yapit.gateway.document.types import BatchExtractor
from yapit.gateway.domain_models import Document, UsageLog, UserPreferences
from yapit.gateway.exceptions import APIError
from yapit.gateway.logging_config import (
    RequestContextMiddleware,
    api_error_handler,
    configure_logging,
    unhandled_exception_handler,
    validation_error_handler,
)
from yapit.gateway.markdown.transformer import DocumentTransformer
from yapit.gateway.metrics import init_metrics_db, record_event, start_metrics_writer, stop_metrics_writer
from yapit.gateway.openai_tts_adapter import OpenAITTSAdapter
from yapit.gateway.ops_alert import send_ops_alert
from yapit.gateway.rate_limit import limiter
from yapit.gateway.result_consumer import run_result_consumer
from yapit.gateway.storage import ImageStorage
from yapit.gateway.supervision import supervised
from yapit.gateway.visibility_scanner import run_visibility_scanner

# Scanner constants
TTS_VISIBILITY_TIMEOUT_S = 20
YOLO_VISIBILITY_TIMEOUT_S = 10
VISIBILITY_SCAN_INTERVAL_S = 15
MAX_RETRIES = 3
USAGE_LOG_RETENTION_DAYS = 31
GUEST_DOC_TTL_DAYS = 30
EXTRACTION_PROMPT_PATH = Path(__file__).parent / "document" / "prompts" / "extraction.txt"
VERSION_FILE = Path("/app/version.txt")  # written by the Dockerfile from the GIT_COMMIT build arg


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.dependency_overrides[get_settings]()
    assert isinstance(settings, Settings)

    await init_metrics_db(settings.metrics_database_url)
    await start_metrics_writer()
    record_startup()

    init_db(settings)
    await prepare_database(settings)

    app.state.redis_client = await redis.from_url(settings.redis_url, decode_responses=False)
    app.state.audio_cache = create_cache(settings.audio_cache_type, settings.audio_cache_config)
    app.state.export_store = ExportStore.open(
        Path(settings.audio_export_dir), settings.audio_export_max_size_mb * 1024 * 1024
    )
    app.state.document_cache = create_cache(settings.document_cache_type, settings.document_cache_config)
    app.state.extraction_cache = create_cache(settings.extraction_cache_type, settings.extraction_cache_config)
    app.state.image_storage = create_image_storage(settings)
    app.state.document_transformer = DocumentTransformer(
        max_block_chars=settings.max_block_chars,
        soft_limit_mult=settings.soft_limit_mult,
        min_chunk_size=settings.min_chunk_size,
    )

    init_defuddle_client(settings.defuddle_service_url)
    web_bot_auth.init_web_bot_auth(settings.web_bot_auth_private_key, settings.app_url)
    signer = uvicorn.Server(
        uvicorn.Config(web_bot_auth.signer_app, host="0.0.0.0", port=web_bot_auth.SIGNER_PORT, lifespan="off")
    )
    signer_task = asyncio.create_task(signer.serve())
    app.state.mailer = create_mailer(settings)

    async def alert_ai_out_of_credit() -> None:
        await send_ops_alert(
            app.state.redis_client,
            app.state.mailer,
            settings.ops_alert_email,
            key="ai-out-of-credit",
            subject=f"yapit: AI Transform is down, {settings.ai_processor} is out of credit",
            text=(
                f"The {settings.ai_processor} API answered HTTP 402: the account has no credit left. "
                "Every AI Transform upload fails until it is topped up "
                "(Gemini: https://aistudio.google.com/billing, Buy credits). "
                "This alert repeats at most once an hour while uploads keep failing."
            ),
        )

    # Document extractors
    if settings.ai_processor == "gemini":
        app.state.ai_extractor_config = create_gemini_config()
        app.state.ai_extractor = GeminiExtractor(
            api_key=settings.google_api_key,
            redis=app.state.redis_client,
            image_storage=app.state.image_storage,
            prompt_path=EXTRACTION_PROMPT_PATH,
            on_out_of_credit=alert_ai_out_of_credit,
        )
        logger.info("AI extractor: gemini")
    elif settings.ai_processor == "openai":
        assert settings.ai_processor_base_url, "AI_PROCESSOR_BASE_URL required for openai processor"
        assert settings.ai_processor_api_key, "AI_PROCESSOR_API_KEY required for openai processor"
        assert settings.ai_processor_model, "AI_PROCESSOR_MODEL required for openai processor"
        app.state.ai_extractor_config = create_openai_config(settings.ai_processor_model)
        app.state.ai_extractor = OpenAIExtractor(
            base_url=settings.ai_processor_base_url,
            api_key=settings.ai_processor_api_key,
            model=settings.ai_processor_model,
            prompt_path=EXTRACTION_PROMPT_PATH,
            redis=app.state.redis_client,
            image_storage=app.state.image_storage,
            on_out_of_credit=alert_ai_out_of_credit,
        )
        logger.info(f"AI extractor: openai ({settings.ai_processor_model} @ {settings.ai_processor_base_url})")
    else:
        app.state.ai_extractor_config = None
        app.state.ai_extractor = None

    background_tasks: list[asyncio.Task] = []

    # TTS result consumer (hot path: Redis SET + notify, no SQLite, no Postgres)
    result_consumer_task = asyncio.create_task(
        supervised("result-consumer", run_result_consumer(app.state.redis_client))
    )
    background_tasks.append(result_consumer_task)

    # Cache persister (drain-on-wake: Redis audio → batched SQLite writes)
    cache_persister_task = asyncio.create_task(
        supervised("cache-persister", run_cache_persister(app.state.redis_client, app.state.audio_cache))
    )
    background_tasks.append(cache_persister_task)

    background_tasks.append(
        asyncio.create_task(
            supervised(
                "audio-job-feeder",
                run_audio_job_feeder(app.state.redis_client, app.state.audio_cache, settings),
            )
        )
    )

    # TTS billing consumer (cold path: Postgres on own connection pool)
    billing_consumer_task = asyncio.create_task(
        supervised("billing-consumer", run_billing_consumer(app.state.redis_client, settings.database_url))
    )
    background_tasks.append(billing_consumer_task)

    # TTS visibility scanner
    tts_visibility_task = asyncio.create_task(
        supervised(
            "tts-visibility",
            run_visibility_scanner(
                app.state.redis_client,
                processing_pattern="tts:processing:*",
                jobs_key=TTS_JOBS,
                visibility_timeout_s=TTS_VISIBILITY_TIMEOUT_S,
                max_retries=MAX_RETRIES,
                scan_interval_s=VISIBILITY_SCAN_INTERVAL_S,
                name="tts-visibility",
            ),
        )
    )
    background_tasks.append(tts_visibility_task)

    # YOLO visibility scanner
    yolo_visibility_task = asyncio.create_task(
        supervised(
            "yolo-visibility",
            run_visibility_scanner(
                app.state.redis_client,
                processing_pattern="yolo:processing:*",
                jobs_key=YOLO_JOBS,
                visibility_timeout_s=YOLO_VISIBILITY_TIMEOUT_S,
                max_retries=MAX_RETRIES,
                scan_interval_s=VISIBILITY_SCAN_INTERVAL_S,
                name="yolo-visibility",
            ),
        )
    )
    background_tasks.append(yolo_visibility_task)

    # OpenAI-compatible TTS dispatcher (any /v1/audio/speech endpoint)
    if settings.openai_tts_base_url and not settings.openai_tts_model:
        logger.warning("OPENAI_TTS_BASE_URL is set but OPENAI_TTS_MODEL is missing — OpenAI TTS disabled")
    if settings.openai_tts_base_url and settings.openai_tts_model:
        adapter = OpenAITTSAdapter(
            base_url=settings.openai_tts_base_url,
            api_key=settings.openai_tts_api_key or "",
            model=settings.openai_tts_model,
        )
        task = asyncio.create_task(
            supervised(
                "openai-tts-dispatcher",
                run_api_tts_dispatcher(
                    redis_url=settings.redis_url,
                    model="openai-tts",
                    adapter=adapter,
                    worker_id="gateway-openai-tts",
                ),
            )
        )
        background_tasks.append(task)
        logger.info(f"OpenAI TTS dispatcher started ({settings.openai_tts_model} @ {settings.openai_tts_base_url})")

    background_tasks.append(
        asyncio.create_task(supervised("audio-export-sweeper", run_export_sweeper(app.state.export_store)))
    )

    all_caches = [app.state.audio_cache, app.state.document_cache, app.state.extraction_cache]
    maintenance_task = asyncio.create_task(supervised("cache-maintenance", _cache_maintenance_task(all_caches)))
    background_tasks.append(maintenance_task)

    background_tasks.append(asyncio.create_task(supervised("usage-log-cleanup", _usage_log_cleanup_task())))
    background_tasks.append(
        asyncio.create_task(supervised("guest-cleanup", _guest_cleanup_task(app.state.image_storage)))
    )

    if settings.stripe_secret_key:
        background_tasks.append(
            asyncio.create_task(
                supervised(
                    "billing-sync",
                    run_billing_sync_loop(settings.stripe_secret_key, app.state.redis_client),
                )
            )
        )

    # Batch extraction poller (only for extractors that support batch)
    batch_poller = None
    if isinstance(app.state.ai_extractor, BatchExtractor):
        config = app.state.ai_extractor_config
        assert config is not None and config.extraction_cache_prefix is not None
        batch_poller = BatchPoller(
            gemini_client=app.state.ai_extractor.client,
            redis=app.state.redis_client,
            extraction_cache=app.state.extraction_cache,
            transformer=app.state.document_transformer,
            extraction_cache_prefix=config.extraction_cache_prefix,
            output_token_multiplier=config.output_token_multiplier,
        )
        await batch_poller.start()

    yield

    signer.should_exit = True
    await signer_task

    if batch_poller:
        await batch_poller.stop()

    for task in background_tasks:
        task.cancel()
    await asyncio.gather(*background_tasks, return_exceptions=True)

    for cache in all_caches:
        await cache.close()

    await close_defuddle_client()
    await stop_metrics_writer()
    await close_db()
    await app.state.redis_client.aclose()


def running_commit() -> str:
    try:
        return VERSION_FILE.read_text().strip()
    except FileNotFoundError:
        return "unknown"


def record_startup() -> None:
    """Record which code this process runs; in Docker the hostname is the container id, which names its image."""
    record_event("gateway_started", data={"commit": running_commit(), "container": socket.gethostname()})


async def _cache_maintenance_task(caches: list[Cache]) -> None:
    """Background task to vacuum caches if bloated."""
    await asyncio.sleep(60)
    while True:
        for cache in caches:
            try:
                await cache.vacuum_if_needed(bloat_threshold=2.0)
            except Exception as e:
                logger.exception(f"Cache vacuum failed: {e}")
        await asyncio.sleep(86400)


async def _usage_log_cleanup_task() -> None:
    """Delete UsageLog entries older than retention period."""
    await asyncio.sleep(3600)  # Wait 1h after startup before first run
    while True:
        try:
            cutoff = datetime.now(tz=dt.UTC) - timedelta(days=USAGE_LOG_RETENTION_DAYS)
            async with create_session() as db:
                result = await db.exec(delete(UsageLog).where(col(UsageLog.created) < cutoff))
                await db.commit()
                if result.rowcount:
                    logger.info(
                        f"UsageLog cleanup: deleted {result.rowcount} rows older than {USAGE_LOG_RETENTION_DAYS} days"
                    )
        except Exception as e:
            logger.exception(f"UsageLog cleanup failed: {e}")
        await asyncio.sleep(86400)


async def _guest_cleanup_task(image_storage: ImageStorage) -> None:
    """Delete inactive guest users and all their data.

    A guest user is inactive if none of their documents have been played or
    created within GUEST_DOC_TTL_DAYS.
    """
    from yapit.gateway.api.v1.documents import delete_documents_with_images

    await asyncio.sleep(120)
    while True:
        try:
            cutoff = datetime.now(tz=dt.UTC) - timedelta(days=GUEST_DOC_TTL_DAYS)
            async with create_session() as db:
                # Find guest users whose most recent activity is older than cutoff
                inactive_users = await db.exec(
                    select(Document.user_id)
                    .where(col(Document.user_id).startswith(ANONYMOUS_ID_PREFIX))
                    .group_by(Document.user_id)
                    .having(func.max(func.coalesce(Document.last_played_at, Document.created)) < cutoff)
                )
                user_ids = list(inactive_users.all())

                if user_ids:
                    docs_result = await db.exec(select(Document).where(col(Document.user_id).in_(user_ids)))
                    deleted = await delete_documents_with_images(docs_result.all(), db, image_storage)
                    await db.exec(delete(UserPreferences).where(col(UserPreferences.user_id).in_(user_ids)))
                    await db.commit()
                    logger.info(f"Guest cleanup: {len(user_ids)} users, {deleted} docs")

                # Sweep orphaned guest preferences (no documents at all)
                orphaned = await db.exec(
                    select(UserPreferences.user_id).where(
                        col(UserPreferences.user_id).startswith(ANONYMOUS_ID_PREFIX),
                        ~col(UserPreferences.user_id).in_(
                            select(Document.user_id)
                            .where(col(Document.user_id).startswith(ANONYMOUS_ID_PREFIX))
                            .distinct()
                        ),
                    )
                )
                orphan_ids = list(orphaned.all())
                if orphan_ids:
                    await db.exec(delete(UserPreferences).where(col(UserPreferences.user_id).in_(orphan_ids)))
                    await db.commit()
                    logger.info(f"Guest cleanup: {len(orphan_ids)} orphaned preferences purged")
        except Exception as e:
            logger.exception(f"Guest cleanup failed: {e}")
        await asyncio.sleep(86400)


def create_app(
    settings: Settings | None = None,
) -> FastAPI:
    if settings is None:
        settings = Settings()  # type: ignore

    configure_logging(Path(settings.log_dir))

    app = FastAPI(
        title="Yapit Gateway",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.limiter = limiter
    limiter.enabled = settings.ratelimit_enabled

    app.dependency_overrides[get_settings] = lambda: settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(SlowAPIMiddleware)
    app.add_middleware(RequestContextMiddleware)

    @app.exception_handler(RateLimitExceeded)
    async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
        client_ip = request.client.host if request.client else "unknown"
        logger.warning(f"Rate limit hit: {client_ip} on {request.url.path}")
        return JSONResponse(
            status_code=429, content={"detail": "Too many requests. Please wait a moment and try again."}
        )

    app.exception_handler(APIError)(api_error_handler)
    app.exception_handler(RequestValidationError)(validation_error_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)

    for r in v1_routers:
        app.include_router(r)
    app.include_router(web_bot_auth.router)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/version")
    async def version():
        return {"commit": running_commit()}

    @app.get("/v1/extraction-prompt")
    async def extraction_prompt():
        return PlainTextResponse(EXTRACTION_PROMPT_PATH.read_text())

    return app
