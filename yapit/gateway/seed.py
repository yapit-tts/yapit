"""Database seeding for models, voices, plans, etc."""

import json
from pathlib import Path

import httpx
from loguru import logger
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from yapit.gateway.config import Settings
from yapit.gateway.domain_models import Plan, PlanTier, TTSModel, Voice

KOKORO_VOICES_JSON = Path(__file__).parent.parent / "workers/kokoro/voices.json"


def create_models() -> list[TTSModel]:
    """Create TTS models with voices. Used for fresh DB seeding only."""
    kokoro = TTSModel(slug="kokoro", name="Kokoro")
    for v in json.loads(KOKORO_VOICES_JSON.read_text()):
        parameters: dict = {"voice": v["index"], "speed": 1.0}
        if not v["language"].startswith("en"):
            # Cache-busting marker, must match migration c7d8e9f0a1b2 (see its docstring)
            parameters["g2p"] = "native"
        kokoro.voices.append(
            Voice(
                slug=v["index"],
                name=v["name"],
                lang=v["language"],
                description=f"Quality grade {v['overallGrade']}",
                parameters=parameters,
            )
        )

    return [kokoro]


def create_plans(settings: Settings) -> list[Plan]:
    """Create subscription plans. See margin_calculator.py for pricing analysis."""
    return [
        Plan(
            tier=PlanTier.free,
            name="Free",
            server_kokoro_characters=0,
            premium_voice_characters=0,
            ocr_tokens=0,
            trial_days=0,
            price_cents_monthly=0,
            price_cents_yearly=0,
        ),
        Plan(
            tier=PlanTier.voice,
            name="Voice",
            server_kokoro_characters=None,  # unlimited
            premium_voice_characters=0,
            ocr_tokens=0,
            stripe_price_id_monthly=settings.stripe_price_voice_monthly,
            stripe_price_id_yearly=settings.stripe_price_voice_yearly,
            trial_days=3,
            price_cents_monthly=300,
            price_cents_yearly=2700,
        ),
        Plan(
            tier=PlanTier.basic,
            name="Basic",
            server_kokoro_characters=None,  # unlimited
            premium_voice_characters=0,
            ocr_tokens=5_000_000,  # 5M tokens
            stripe_price_id_monthly=settings.stripe_price_basic_monthly,
            stripe_price_id_yearly=settings.stripe_price_basic_yearly,
            trial_days=3,
            price_cents_monthly=1000,
            price_cents_yearly=9000,
        ),
    ]


async def seed_database(
    db: AsyncSession, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> None:
    """Seed database with models, voices, and plans.

    Idempotent — safe to leave DB_SEED=1 permanently:
    - Kokoro model + voices: created only when no models exist.
    - Plans: only missing tiers are inserted; existing rows are never modified.
    - openai-tts model + voices: synced from settings on every run.

    The speech server is asked for its voices through `transport`; None is httpx's own.
    """
    existing_models = (await db.exec(select(TTSModel))).all()
    if not existing_models:
        for model in create_models():
            db.add(model)

    # Migrations insert plan rows (b1c2d3e4f5a6 adds 'voice'), so a migrated DB has plans but no models
    existing_tiers = {plan.tier for plan in (await db.exec(select(Plan))).all()}
    for plan in create_plans(settings):
        if plan.tier not in existing_tiers:
            db.add(plan)
    await db.commit()

    await _sync_openai_tts_voices(db, settings, transport)
    await _deactivate_unconfigured_models(db, settings)


OPENAI_TTS_SLUG = "openai-tts"


async def _discover_voices(base_url: str, transport: httpx.AsyncBaseTransport | None) -> list[str] | None:
    """Try GET {base_url}/audio/voices — a community extension, not all servers support it."""
    try:
        async with httpx.AsyncClient(timeout=5.0, transport=transport) as client:
            resp = await client.get(f"{base_url}/audio/voices")
            resp.raise_for_status()
            raw = resp.json().get("voices", [])
            if not raw:
                return None
            # Normalize: some servers return strings, others return objects
            voices = [
                v if isinstance(v, str) else v.get("name") or v.get("voice_id") or v.get("id") or str(v) for v in raw
            ]
            logger.info(f"Discovered {len(voices)} voices from {base_url}/audio/voices")
            return voices
    except Exception as e:
        logger.info(f"Voice discovery not available at {base_url}/audio/voices: {e}")
    return None


async def _sync_openai_tts_voices(
    db: AsyncSession, settings: Settings, transport: httpx.AsyncBaseTransport | None
) -> None:
    """Create or sync the openai-tts model and voices. Skips if not configured."""
    if not settings.openai_tts_base_url:
        return

    voice_names = await _discover_voices(settings.openai_tts_base_url, transport)
    if not voice_names and settings.openai_tts_voices:
        voice_names = [v.strip() for v in settings.openai_tts_voices.split(",") if v.strip()]
    if not voice_names:
        logger.warning(
            "OpenAI TTS configured but no voices found — set OPENAI_TTS_VOICES "
            "or use a server that supports GET /v1/audio/voices"
        )
        return

    voice_defs = [
        {"slug": name, "name": name.title(), "lang": None, "parameters": {"voice": name}} for name in voice_names
    ]
    canonical_slugs = {vd["slug"] for vd in voice_defs}

    display_name = settings.openai_tts_model or "Server TTS"

    model = (await db.exec(select(TTSModel).where(TTSModel.slug == OPENAI_TTS_SLUG))).first()
    if model is None:
        model = TTSModel(slug=OPENAI_TTS_SLUG, name=display_name)
        db.add(model)
        await db.flush()
    elif model.name != display_name:
        model.name = display_name
        db.add(model)

    existing_slugs = set((await db.exec(select(Voice.slug).where(col(Voice.model_id) == model.id))).all())

    new_voices = [vd for vd in voice_defs if vd["slug"] not in existing_slugs]
    if new_voices:
        await db.exec(
            pg_insert(Voice)
            .values([{**vd, "model_id": model.id} for vd in new_voices])
            .on_conflict_do_nothing(constraint="unique_voice_per_model")
        )
        logger.info(f"Added {len(new_voices)} OpenAI TTS voices: {[v['slug'] for v in new_voices]}")

    stale_slugs = existing_slugs - canonical_slugs
    if stale_slugs:
        stale_voices = (
            await db.exec(select(Voice).where(col(Voice.model_id) == model.id, col(Voice.slug).in_(stale_slugs)))
        ).all()
        for voice in stale_voices:
            voice.is_active = False
            db.add(voice)
        logger.info(f"Deactivated {len(stale_slugs)} stale OpenAI TTS voices: {sorted(stale_slugs)}")

    await db.commit()


async def _deactivate_unconfigured_models(db: AsyncSession, settings: Settings) -> None:
    """Set is_active on the openai-tts model based on whether its backend is configured."""
    should_be_active = settings.openai_tts_base_url is not None
    model = (await db.exec(select(TTSModel).where(TTSModel.slug == OPENAI_TTS_SLUG))).first()
    if model is not None and model.is_active != should_be_active:
        model.is_active = should_be_active
        db.add(model)
        await db.commit()
        logger.info(f"{'Activated' if should_be_active else 'Deactivated'} model {model.slug}")
