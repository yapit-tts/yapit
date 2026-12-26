"""Subscription and usage tracking service."""

import datetime as dt
import uuid
from dataclasses import dataclass
from datetime import datetime

from loguru import logger
from redis.asyncio import Redis
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlmodel import col, select, update
from sqlmodel.ext.asyncio.session import AsyncSession

from yapit.gateway.domain_models import (
    Document,
    Plan,
    PlanTier,
    SubscriptionStatus,
    TTSModel,
    UsageLog,
    UsagePeriod,
    UsageType,
    UserSubscription,
    UserVoiceStats,
    Voice,
)
from yapit.gateway.exceptions import UsageLimitExceededError
from yapit.gateway.reservations import get_pending_reservations_total

# past_due: user keeps access during Stripe's dunning window.
ENTITLED_STATUSES = frozenset({SubscriptionStatus.active, SubscriptionStatus.trialing, SubscriptionStatus.past_due})

# Default free plan for users without subscription
FREE_PLAN = Plan(
    id=0,
    tier=PlanTier.free,
    name="Free",
    server_kokoro_characters=0,
    premium_voice_characters=0,
    ocr_tokens=0,
    trial_days=0,
    price_cents_monthly=0,
    price_cents_yearly=0,
    is_active=True,
)

# Rollover caps
MAX_ROLLOVER_TOKENS = 10_000_000  # 10M tokens
MAX_ROLLOVER_VOICE_CHARS = 1_000_000  # 1M characters


async def get_user_subscription(user_id: str, db: AsyncSession, *, for_update: bool = False) -> UserSubscription | None:
    """Get user's subscription with plan data.

    Args:
        for_update: If True, acquires row lock to prevent concurrent modifications.
            Use when you need to read-then-write atomically (e.g., billing).
    """
    query = select(UserSubscription).where(UserSubscription.user_id == user_id)
    if for_update:
        query = query.with_for_update()
    result = await db.exec(query)
    return result.first()


async def get_effective_plan(subscription: UserSubscription | None, db: AsyncSession) -> Plan:
    """Get the effective plan for a user. Stripe handles downgrade deferral natively."""
    if not subscription or subscription.status not in ENTITLED_STATUSES:
        return FREE_PLAN
    return subscription.plan


async def get_or_create_usage_period(
    user_id: str,
    subscription: UserSubscription,
    db: AsyncSession,
) -> UsagePeriod:
    """Get or create the current usage period using atomic upsert."""
    period_start = subscription.current_period_start
    period_end = subscription.current_period_end

    # Atomic upsert prevents race condition on concurrent requests.
    # Always includes plan_id so even the lazy-create path records which plan governs this period.
    stmt = pg_insert(UsagePeriod).values(
        user_id=user_id, period_start=period_start, period_end=period_end, plan_id=subscription.plan_id
    )
    stmt = stmt.on_conflict_do_nothing(index_elements=["user_id", "period_start"])
    await db.exec(stmt)
    await db.flush()

    # Fetch the row (either just inserted or already existed)
    result = await db.exec(
        select(UsagePeriod).where(UsagePeriod.user_id == user_id, UsagePeriod.period_start == period_start)
    )
    return result.one()


# The column holding a usage type, under one name on Plan (what it allows) and on UsagePeriod (what was used).
_COLUMN = {
    UsageType.server_kokoro: "server_kokoro_characters",
    UsageType.premium_voice: "premium_voice_characters",
    UsageType.ocr_tokens: "ocr_tokens",
}


@dataclass(frozen=True)
class _ExtraBalances:
    """The columns of UserSubscription a usage type spills into once the plan's allowance is used up."""

    rollover: str
    purchased: str


_EXTRA_BALANCES = {
    UsageType.premium_voice: _ExtraBalances(rollover="rollover_voice_chars", purchased="purchased_voice_chars"),
    UsageType.ocr_tokens: _ExtraBalances(rollover="rollover_tokens", purchased="purchased_tokens"),
}


def get_limit_for_usage_type(plan: Plan, usage_type: UsageType) -> int | None:
    """Get the limit for a usage type from a plan. None means unlimited."""
    return getattr(plan, _COLUMN[usage_type])


def _increment_usage(usage_period: UsagePeriod, usage_type: UsageType, amount: int) -> None:
    column = _COLUMN[usage_type]
    setattr(usage_period, column, getattr(usage_period, column) + amount)


def _get_total_available(
    subscription: UserSubscription | None,
    usage_type: UsageType,
    subscription_remaining: int,
) -> int:
    """Get total available: subscription remaining + rollover + purchased.

    Note: rollover can be negative (debt from past overages). A negative
    rollover reduces total_available, potentially blocking new operations.
    """
    extra = _EXTRA_BALANCES.get(usage_type)
    if not subscription or not extra:
        return subscription_remaining
    return subscription_remaining + getattr(subscription, extra.rollover) + getattr(subscription, extra.purchased)


async def get_available_usage(
    user_id: str,
    usage_type: UsageType,
    db: AsyncSession,
    *,
    billing_enabled: bool = True,
    redis: Redis | None = None,
) -> tuple[int | None, int]:
    """Return (available, current usage). available is None when unlimited.

    For token/voice billing, sums the waterfall: subscription + rollover + purchased.
    Free users (no subscription) get 0 for paid features.
    When billing_enabled=False (self-hosting), everything is unlimited.

    If redis is provided, pending reservations (in-flight extractions) are subtracted
    so concurrent requests can't jointly exceed the limit.
    """
    if not billing_enabled:
        return None, 0

    subscription = await get_user_subscription(user_id, db)
    plan = await get_effective_plan(subscription, db)

    limit = get_limit_for_usage_type(plan, usage_type)
    if limit is None:
        return None, 0

    # Get current usage (need subscription for usage period)
    current = 0
    if subscription and subscription.status in ENTITLED_STATUSES:
        usage_period = await get_or_create_usage_period(user_id, subscription, db)
        current = getattr(usage_period, _COLUMN[usage_type])

    subscription_remaining = max(0, limit - current)
    total_available = _get_total_available(subscription, usage_type, subscription_remaining)

    if redis is not None:
        pending = await get_pending_reservations_total(redis, user_id)
        total_available = max(0, total_available - pending)

    return total_available, current


async def check_usage_limit(
    user_id: str,
    usage_type: UsageType,
    amount: int,
    db: AsyncSession,
    *,
    billing_enabled: bool = True,
    redis: Redis | None = None,
) -> None:
    """Raise UsageLimitExceededError unless `amount` fits in the user's available usage."""
    available, current = await get_available_usage(
        user_id, usage_type, db, billing_enabled=billing_enabled, redis=redis
    )
    if available is None:
        return
    if amount > available:
        raise UsageLimitExceededError(
            usage_type=usage_type,
            limit=available,
            current=current,
            requested=amount,
        )


def _consume_from_tiers(
    subscription: UserSubscription,
    usage_period: UsagePeriod,
    plan: Plan,
    usage_type: UsageType,
    amount: int,
) -> dict:
    """Consume usage from subscription → rollover → purchased. Returns breakdown."""
    # Get current period usage and limit
    current = getattr(usage_period, _COLUMN[usage_type])
    limit = get_limit_for_usage_type(plan, usage_type) or 0

    subscription_remaining = max(0, limit - current)
    from_subscription = min(amount, subscription_remaining)
    remaining = amount - from_subscription

    # Track breakdown for audit
    breakdown = {"from_subscription": from_subscription, "from_rollover": 0, "from_purchased": 0}

    # Increment period counter for subscription portion
    if from_subscription > 0:
        _increment_usage(usage_period, usage_type, from_subscription)

    if remaining <= 0:
        return breakdown

    # Consume from: rollover (if positive) → purchased (pure, to 0) → rollover (debt)
    extra = _EXTRA_BALANCES[usage_type]
    rollover = getattr(subscription, extra.rollover)
    purchased = getattr(subscription, extra.purchased)

    from_rollover = min(remaining, max(0, rollover))
    remaining -= from_rollover
    from_purchased = min(remaining, max(0, purchased))
    overflow = remaining - from_purchased

    setattr(subscription, extra.rollover, rollover - from_rollover - overflow)
    setattr(subscription, extra.purchased, purchased - from_purchased)
    breakdown |= {"from_rollover": from_rollover, "from_purchased": from_purchased}

    if overflow > 0:
        breakdown["overflow_to_debt"] = overflow
        logger.bind(user_id=subscription.user_id, usage_type=usage_type.value).warning(
            f"{extra.rollover} went to debt: {getattr(subscription, extra.rollover)} (overflow {overflow})"
        )

    return breakdown


async def record_usage(
    user_id: str,
    usage_type: UsageType,
    amount: int,
    db: AsyncSession,
    *,
    reference_id: str | None = None,
    description: str | None = None,
    details: dict | None = None,
    event_id: str | None = None,
    commit: bool = True,
) -> bool:
    """Record usage and consume from subscription → rollover → purchased.

    Creates audit log for all users. Only consumes from tiers for subscribed users.
    Uses FOR UPDATE lock to prevent concurrent modifications (TOCTOU safety).

    When event_id is provided, deduplicates via UNIQUE constraint on UsageLog.event_id.
    Returns False if the event was already processed (duplicate). OCR callers pass
    event_id=None: a page extracted at once is billed once, and a batch's bills are stored with its document.

    When commit=False, the caller manages the transaction (e.g., billing consumer
    batching multiple record_usage calls per user in one transaction).
    """
    # Dedup gate: insert the audit log first, bail on conflict before any tier mutations
    log_id = uuid.uuid4()
    now = datetime.now(tz=dt.UTC)
    log_details = details.copy() if details else {}

    insert_stmt = pg_insert(UsageLog).values(
        id=log_id,
        user_id=user_id,
        type=usage_type,
        amount=amount,
        reference_id=reference_id,
        description=description,
        details=log_details if log_details else None,
        event_id=event_id,
        created=now,
    )
    if event_id is not None:
        insert_stmt = insert_stmt.on_conflict_do_nothing(index_elements=["event_id"])
    result = await db.exec(insert_stmt.returning(UsageLog.id))  # ty: ignore[no-matching-overload]
    if not result.first():
        return False

    # Log inserted — safe to mutate tier balances
    subscription = await get_user_subscription(user_id, db, for_update=True)
    breakdown = None

    if subscription:
        plan = await get_effective_plan(subscription, db)
        usage_period = await get_or_create_usage_period(user_id, subscription, db)

        if usage_type in _EXTRA_BALANCES:
            breakdown = _consume_from_tiers(subscription, usage_period, plan, usage_type, amount)
        else:
            _increment_usage(usage_period, usage_type, amount)

    if breakdown:
        log_details["consumption_breakdown"] = breakdown
        await db.exec(update(UsageLog).where(col(UsageLog.id) == log_id).values(details=log_details))

    if commit:
        await db.commit()

    return True


async def get_usage_summary(
    user_id: str,
    db: AsyncSession,
) -> dict:
    """Get usage summary for current period."""
    subscription = await get_user_subscription(user_id, db)
    plan = await get_effective_plan(subscription, db)

    # Get usage if subscribed
    usage = {"server_kokoro_characters": 0, "premium_voice_characters": 0, "ocr_tokens": 0}
    period_info = None
    extra_balances = {
        "rollover_tokens": 0,
        "rollover_voice_chars": 0,
        "purchased_tokens": 0,
        "purchased_voice_chars": 0,
    }

    if subscription and subscription.status in ENTITLED_STATUSES:
        usage_period = await get_or_create_usage_period(user_id, subscription, db)
        usage = {
            "server_kokoro_characters": usage_period.server_kokoro_characters,
            "premium_voice_characters": usage_period.premium_voice_characters,
            "ocr_tokens": usage_period.ocr_tokens,
        }
        period_info = {
            "start": usage_period.period_start.isoformat(),
            "end": usage_period.period_end.isoformat(),
        }
        extra_balances = {
            "rollover_tokens": subscription.rollover_tokens,
            "rollover_voice_chars": subscription.rollover_voice_chars,
            "purchased_tokens": subscription.purchased_tokens,
            "purchased_voice_chars": subscription.purchased_voice_chars,
        }

    subscribed_tier = (
        subscription.plan.tier if subscription and subscription.status in ENTITLED_STATUSES else PlanTier.free
    )

    return {
        "plan": {
            "tier": plan.tier,
            "name": plan.name,
        },
        "subscribed_tier": subscribed_tier,
        "subscription": {
            "status": subscription.status,
            "current_period_start": subscription.current_period_start.isoformat(),
            "current_period_end": subscription.current_period_end.isoformat(),
            "cancel_at_period_end": subscription.cancel_at_period_end,
            "cancel_at": subscription.cancel_at.isoformat() if subscription.cancel_at else None,
            "is_canceling": subscription.is_canceling,
        }
        if subscription
        else None,
        "limits": {
            "server_kokoro_characters": plan.server_kokoro_characters,
            "premium_voice_characters": plan.premium_voice_characters,
            "ocr_tokens": plan.ocr_tokens,
        },
        "usage": usage,
        "extra_balances": extra_balances,
        "period": period_info,
    }


async def get_usage_breakdown(
    user_id: str,
    db: AsyncSession,
) -> dict:
    """Get per-voice and per-document usage breakdown for the current billing period."""
    subscription = await get_user_subscription(user_id, db)
    if not subscription or subscription.status not in ENTITLED_STATUSES:
        return {"premium_voice": [], "ocr": []}

    period_start = subscription.current_period_start
    period_end = subscription.current_period_end

    premium_voice = await _voice_breakdown(user_id, period_start, period_end, db)
    ocr = await _document_breakdown(user_id, period_start, period_end, db)

    return {"premium_voice": premium_voice, "ocr": ocr}


async def _voice_breakdown(
    user_id: str,
    period_start: datetime,
    period_end: datetime,
    db: AsyncSession,
) -> list[dict]:
    voice_slug_col = UsageLog.details["voice_slug"].astext  # ty: ignore[not-subscriptable]
    model_slug_col = UsageLog.details["model_slug"].astext  # ty: ignore[not-subscriptable]

    rows = (
        await db.exec(
            select(
                voice_slug_col.label("voice_slug"),
                model_slug_col.label("model_slug"),
                func.sum(UsageLog.amount).label("total_chars"),
                func.count().label("event_count"),
            )
            .where(
                col(UsageLog.user_id) == user_id,
                UsageLog.type == UsageType.premium_voice,
                col(UsageLog.created) >= period_start,
                col(UsageLog.created) < period_end,
            )
            .group_by(voice_slug_col, model_slug_col)
            .order_by(func.sum(UsageLog.amount).desc())
        )
    ).all()

    if not rows:
        return []

    # Resolve voice display names: (voice_slug, model_slug) → voice_name
    voice_names: dict[tuple[str, str], str] = {}
    # fmt: off
    voices = (
        await db.exec(
            select(Voice.slug, Voice.name, TTSModel.slug.label("model_slug")).join(TTSModel)  # ty: ignore[unresolved-attribute]
        )
    ).all()
    # fmt: on
    for v in voices:
        voice_names[(v.slug, v.model_slug)] = v.name

    return [
        {
            "voice_slug": r.voice_slug,
            "voice_name": voice_names.get((r.voice_slug, r.model_slug)) if r.voice_slug else None,
            "model_slug": r.model_slug,
            "total_chars": r.total_chars,
            "event_count": r.event_count,
        }
        for r in rows
    ]


async def _document_breakdown(
    user_id: str,
    period_start: datetime,
    period_end: datetime,
    db: AsyncSession,
) -> list[dict]:
    rows = (
        await db.exec(
            select(
                UsageLog.reference_id.label("content_hash"),  # ty: ignore[unresolved-attribute]
                func.sum(UsageLog.amount).label("total_tokens"),
                func.count(func.distinct(UsageLog.details["page_idx"].astext)).label(  # ty: ignore[not-subscriptable]
                    "page_count"
                ),
            )
            .where(
                col(UsageLog.user_id) == user_id,
                UsageLog.type == UsageType.ocr_tokens,
                col(UsageLog.created) >= period_start,
                col(UsageLog.created) < period_end,
            )
            .group_by(UsageLog.reference_id)
            .order_by(func.sum(UsageLog.amount).desc())
        )
    ).all()

    if not rows:
        return []

    # Resolve document titles via content_hash
    content_hashes = [r.content_hash for r in rows if r.content_hash]
    doc_map: dict[str, tuple[str, str | None]] = {}  # content_hash → (doc_id, title)
    docs = (
        await db.exec(
            select(Document.content_hash, Document.id, Document.title).where(
                col(Document.content_hash).in_(content_hashes),
                col(Document.user_id) == user_id,
            )
        )
    ).all()
    for d in docs:
        if d.content_hash not in doc_map:
            doc_map[d.content_hash] = (str(d.id), d.title)

    return [
        {
            "document_id": doc_map.get(r.content_hash, (None, None))[0],
            "document_title": doc_map.get(r.content_hash, (None, None))[1],
            "content_hash": r.content_hash,
            "total_tokens": r.total_tokens,
            "page_count": r.page_count,
        }
        for r in rows
    ]


async def get_engagement_stats(user_id: str, db: AsyncSession) -> dict:
    """Get lifetime engagement stats aggregated from UserVoiceStats."""
    rows = (
        await db.exec(
            select(  # ty: ignore[no-matching-overload]
                UserVoiceStats.voice_slug,
                UserVoiceStats.model_slug,
                func.sum(UserVoiceStats.total_duration_ms).label("total_duration_ms"),
                func.sum(UserVoiceStats.total_characters).label("total_characters"),
                func.sum(UserVoiceStats.synth_count).label("synth_count"),
            )
            .where(col(UserVoiceStats.user_id) == user_id)
            .group_by(UserVoiceStats.voice_slug, UserVoiceStats.model_slug)
            .order_by(func.sum(UserVoiceStats.total_duration_ms).desc())
        )
    ).all()

    # Resolve voice display names
    voice_names: dict[tuple[str, str], str] = {}
    if rows:
        # fmt: off
        voices = (
            await db.exec(
                select(Voice.slug, Voice.name, TTSModel.slug.label("model_slug")).join(TTSModel)  # ty: ignore[unresolved-attribute]
            )
        ).all()
        # fmt: on
        for v in voices:
            voice_names[(v.slug, v.model_slug)] = v.name

    voices_list = [
        {
            "voice_slug": r.voice_slug,
            "voice_name": voice_names.get((r.voice_slug, r.model_slug)),
            "model_slug": r.model_slug,
            "total_duration_ms": r.total_duration_ms,
            "total_characters": r.total_characters,
            "synth_count": r.synth_count,
        }
        for r in rows
    ]

    doc_count = (await db.exec(select(func.count(Document.id)).where(Document.user_id == user_id))).one()

    return {
        "total_duration_ms": sum(v["total_duration_ms"] for v in voices_list),
        "total_characters": sum(v["total_characters"] for v in voices_list),
        "total_synths": sum(v["synth_count"] for v in voices_list),
        "document_count": doc_count,
        "voices": voices_list,
    }
