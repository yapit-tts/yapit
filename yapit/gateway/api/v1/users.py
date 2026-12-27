import datetime as dt
import hashlib
import uuid
from datetime import datetime
from typing import Annotated

import stripe
from fastapi import APIRouter, Header, HTTPException, Request, Response, status
from loguru import logger
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlmodel import col, delete, select

from yapit.contracts import MAX_EXTRACTION_PROMPT_LENGTH
from yapit.gateway.auth import ANONYMOUS_ID_PREFIX, sign_anonymous_id, verify_anonymous_token
from yapit.gateway.auth.sessions import clear_session_cookie
from yapit.gateway.constants import estimate_duration_ms
from yapit.gateway.deps import AuthenticatedUser, DbSession, SettingsDep, SignedInAccount, StripeClient
from yapit.gateway.domain_models import (
    Document,
    EmailChallenge,
    SubscriptionStatus,
    UsageLog,
    UsagePeriod,
    UserAccount,
    UserPreferences,
    UserSubscription,
    UserVoiceStats,
)
from yapit.gateway.rate_limit import limiter
from yapit.gateway.scheme import COLOUR_NAMES, Mode, read_scheme
from yapit.gateway.usage import get_engagement_stats, get_usage_breakdown, get_usage_summary, get_user_subscription

router = APIRouter(prefix="/v1/users", tags=["Users"])


@router.get("/me/subscription")
async def get_my_subscription(
    db: DbSession,
    auth_user: AuthenticatedUser,
    stripe_client: StripeClient,
    settings: SettingsDep,
) -> dict:
    """Get current user's subscription and usage summary."""
    if not settings.billing_enabled:
        return {
            "billing_enabled": False,
            "plan": {"tier": "max", "name": "Self-Hosted"},
            "subscription": None,
            "limits": {"server_kokoro_characters": None, "premium_voice_characters": None, "ocr_tokens": None},
            "usage": {"server_kokoro_characters": 0, "premium_voice_characters": 0, "ocr_tokens": 0},
            "extra_balances": {
                "rollover_tokens": 0,
                "rollover_voice_chars": 0,
                "purchased_tokens": 0,
                "purchased_voice_chars": 0,
            },
            "period": None,
            "schedule_pending": False,
        }

    summary = await get_usage_summary(auth_user.id, db)

    # Check Stripe directly for pending schedule (e.g., deferred downgrade)
    schedule_pending = False
    if summary.get("subscription") and stripe_client:
        sub = await get_user_subscription(auth_user.id, db)
        if sub and sub.stripe_subscription_id:
            try:
                stripe_sub = await stripe_client.v1.subscriptions.retrieve_async(sub.stripe_subscription_id)
                schedule_pending = stripe_sub.schedule is not None
            except Exception:
                logger.bind(user_id=auth_user.id).warning("Failed to check Stripe schedule status")

    summary["schedule_pending"] = schedule_pending
    return summary


class VoiceUsageItem(BaseModel):
    voice_slug: str | None
    voice_name: str | None
    model_slug: str | None
    total_chars: int
    event_count: int


class DocumentUsageItem(BaseModel):
    document_id: str | None
    document_title: str | None
    content_hash: str
    total_tokens: int
    page_count: int


class UsageBreakdownResponse(BaseModel):
    premium_voice: list[VoiceUsageItem]
    ocr: list[DocumentUsageItem]


@router.get("/me/usage-breakdown", response_model=UsageBreakdownResponse)
async def get_my_usage_breakdown(
    auth_user: AuthenticatedUser,
    db: DbSession,
) -> UsageBreakdownResponse:
    """Get per-voice and per-document usage breakdown for the current allowance month."""
    data = await get_usage_breakdown(auth_user.id, db)
    return UsageBreakdownResponse(**data)


# Engagement stats


class VoiceEngagement(BaseModel):
    voice_slug: str
    voice_name: str | None
    model_slug: str
    total_duration_ms: int
    total_characters: int
    synth_count: int


class EngagementResponse(BaseModel):
    total_duration_ms: int
    total_characters: int
    total_synths: int
    document_count: int
    voices: list[VoiceEngagement]


@router.get("/me/engagement", response_model=EngagementResponse)
async def get_my_engagement(
    auth_user: AuthenticatedUser,
    db: DbSession,
) -> EngagementResponse:
    """Get lifetime engagement stats (persistent, survives document deletion)."""
    data = await get_engagement_stats(auth_user.id, db)
    return EngagementResponse(**data)


# Cross-device sync: User preferences


class PreferencesResponse(BaseModel):
    pinned_voices: list[str]
    auto_import_shared_documents: bool
    default_documents_public: bool
    extraction_prompt: str | None


VoiceSlug = Annotated[str, StringConstraints(max_length=64)]


class PreferencesUpdate(BaseModel):
    pinned_voices: list[VoiceSlug] | None = Field(None, max_length=500)
    auto_import_shared_documents: bool | None = None
    default_documents_public: bool | None = None
    extraction_prompt: str | None = Field(None, max_length=MAX_EXTRACTION_PROMPT_LENGTH)


@router.get("/me/preferences", response_model=PreferencesResponse)
async def get_preferences(
    auth_user: AuthenticatedUser,
    db: DbSession,
) -> PreferencesResponse:
    """Get user preferences for cross-device sync."""
    prefs = await db.get(UserPreferences, auth_user.id)
    if not prefs:
        return PreferencesResponse(
            pinned_voices=[],
            auto_import_shared_documents=False,
            default_documents_public=False,
            extraction_prompt=None,
        )
    return PreferencesResponse(
        pinned_voices=prefs.pinned_voices,
        auto_import_shared_documents=prefs.auto_import_shared_documents,
        default_documents_public=prefs.default_documents_public,
        extraction_prompt=prefs.extraction_prompt,
    )


@router.patch("/me/preferences", response_model=PreferencesResponse)
async def update_preferences(
    body: PreferencesUpdate,
    auth_user: AuthenticatedUser,
    db: DbSession,
) -> PreferencesResponse:
    """Update user preferences for cross-device sync."""
    prefs = await _preferences_to_change(auth_user.id, db)
    if body.pinned_voices is not None:
        prefs.pinned_voices = body.pinned_voices
    if body.auto_import_shared_documents is not None:
        prefs.auto_import_shared_documents = body.auto_import_shared_documents
    if body.default_documents_public is not None:
        prefs.default_documents_public = body.default_documents_public
    if body.extraction_prompt is not None:
        prefs.extraction_prompt = body.extraction_prompt if body.extraction_prompt else None
    prefs.updated = datetime.now(tz=dt.UTC)

    await db.commit()
    await db.refresh(prefs)
    return PreferencesResponse(
        pinned_voices=prefs.pinned_voices,
        auto_import_shared_documents=prefs.auto_import_shared_documents,
        default_documents_public=prefs.default_documents_public,
        extraction_prompt=prefs.extraction_prompt,
    )


async def _preferences_to_change(user_id: str, db: DbSession) -> UserPreferences:
    """The account's row, made here for its first change; a browser that signs in sends several changes at once."""
    new = UserPreferences(user_id=user_id).model_dump()
    await db.exec(pg_insert(UserPreferences).values(new).on_conflict_do_nothing(index_elements=["user_id"]))
    return await db.get_one(UserPreferences, user_id)


class AccountScheme(BaseModel):
    mode: Mode
    colours: dict[str, str]
    set_at: str  # changes with every send, so a browser can tell a scheme sent again from one it has seen


class SchemeSent(AccountScheme):
    faint: list[str]


class SchemeText(BaseModel):
    text: str


@router.get("/me/scheme")
async def get_scheme(auth_user: AuthenticatedUser, db: DbSession) -> AccountScheme | None:
    prefs = await db.get(UserPreferences, auth_user.id)
    if not prefs or not prefs.custom_scheme:
        return None
    scheme = AccountScheme.model_validate(prefs.custom_scheme)
    scheme.colours = {name: scheme.colours[name] for name in COLOUR_NAMES}  # jsonb does not keep the order of keys
    return scheme


@router.put("/me/scheme")
async def set_scheme(body: SchemeText, auth_user: AuthenticatedUser, db: DbSession) -> SchemeSent:
    """Read a custom colour scheme out of the text and store its colours; the text itself is not kept."""
    reading = read_scheme(body.text)
    if reading.scheme is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "SCHEME_REFUSED", "message": "\n".join(reading.refused)},
        )

    now = datetime.now(tz=dt.UTC)
    scheme = AccountScheme(mode=reading.scheme.mode, colours=reading.scheme.colours, set_at=now.isoformat())
    prefs = await _preferences_to_change(auth_user.id, db)
    prefs.custom_scheme = scheme.model_dump()
    prefs.updated = now
    await db.commit()
    return SchemeSent(**scheme.model_dump(), faint=reading.faint)


# User stats


class UserStatsResponse(BaseModel):
    total_audio_ms: int
    total_characters: int
    document_count: int


@router.get("/me/stats", response_model=UserStatsResponse)
async def get_user_stats(
    auth_user: AuthenticatedUser,
    db: DbSession,
) -> UserStatsResponse:
    """Get user's lifetime usage stats."""
    result = await db.exec(
        select(
            func.coalesce(func.sum(Document.audio_characters), 0),
            func.count(Document.id),
        ).where(Document.user_id == auth_user.id)
    )
    total_characters, document_count = result.one()

    return UserStatsResponse(
        total_audio_ms=estimate_duration_ms(total_characters),
        total_characters=total_characters,
        document_count=document_count,
    )


# Anonymous session tokens


class AnonymousSessionResponse(BaseModel):
    id: str
    token: str


@router.post("/anonymous-session", response_model=AnonymousSessionResponse)
@limiter.limit("5/hour")
async def create_anonymous_session(
    request: Request,
    settings: SettingsDep,
) -> AnonymousSessionResponse:
    """Issue a server-signed anonymous session ID."""
    session_id = str(uuid.uuid4())
    token = sign_anonymous_id(session_id, settings.anonymous_session_secret)
    return AnonymousSessionResponse(id=session_id, token=token)


# Guest-to-registered conversion


class ClaimResponse(BaseModel):
    claimed_documents: int


class ClaimRequest(BaseModel):
    anonymous_token: str


@router.post("/claim-anonymous", response_model=ClaimResponse)
async def claim_anonymous_data(
    body: ClaimRequest,
    auth_user: AuthenticatedUser,
    settings: SettingsDep,
    db: DbSession,
    x_anonymous_id: str | None = Header(None, alias="X-Anonymous-ID"),
) -> ClaimResponse:
    """Transfer documents from anonymous session to authenticated user.

    Called by frontend after user signs up, to claim any data created while anonymous.
    """
    if auth_user.is_anonymous or not x_anonymous_id:
        return ClaimResponse(claimed_documents=0)

    if not verify_anonymous_token(x_anonymous_id, body.anonymous_token, settings.anonymous_session_secret):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid anonymous session token")

    anon_user_id = f"{ANONYMOUS_ID_PREFIX}{x_anonymous_id}"

    doc_result = await db.exec(
        update(Document).where(col(Document.user_id) == anon_user_id).values(user_id=auth_user.id)
    )

    await db.commit()

    claimed_docs = doc_result.rowcount if doc_result.rowcount else 0

    if claimed_docs:
        logger.info(f"User {auth_user.id} claimed {claimed_docs} docs from {anon_user_id}")

    return ClaimResponse(claimed_documents=claimed_docs)


class AccountUpdate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None  # empty or null clears it


@router.patch("/me", status_code=status.HTTP_204_NO_CONTENT)
async def update_account(body: AccountUpdate, user: SignedInAccount, db: DbSession) -> None:
    account = await db.get_one(UserAccount, user.id)
    account.name = body.name or None
    db.add(account)
    await db.commit()


# Account deletion


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(
    response: Response,
    auth_user: AuthenticatedUser,
    db: DbSession,
    settings: SettingsDep,
    stripe_client: StripeClient,
) -> None:
    """Delete user account and anonymize billing data.

    This action is irreversible. Deletes:
    - All documents (cascades to blocks and block variants)
    - User preferences
    - The account, with its sessions, API tokens and OAuth identities

    Anonymizes (for aggregate analysis):
    - Subscription records
    - Usage periods
    - Usage logs
    """
    user_id = auth_user.id
    anon_id = f"deleted-{hashlib.sha256(user_id.encode()).hexdigest()[:12]}"

    # 1. Cancel Stripe subscription if active
    sub = await get_user_subscription(user_id, db)
    if (
        sub
        and sub.stripe_subscription_id
        and sub.status in (SubscriptionStatus.active, SubscriptionStatus.trialing, SubscriptionStatus.past_due)
    ) and stripe_client:
        try:
            await stripe_client.v1.subscriptions.cancel_async(sub.stripe_subscription_id)
            logger.info(f"Canceled Stripe subscription {sub.stripe_subscription_id} for user deletion")
        except stripe.InvalidRequestError as e:
            logger.warning(f"Failed to cancel Stripe subscription: {e}")

    # 2. Delete user-owned data (cascades handle blocks → block variants)
    await db.exec(delete(Document).where(col(Document.user_id) == user_id))
    await db.exec(delete(UserPreferences).where(col(UserPreferences.user_id) == user_id))

    # 3. Anonymize billing data (preserves patterns for aggregate analysis)
    await db.exec(update(UserSubscription).where(col(UserSubscription.user_id) == user_id).values(user_id=anon_id))
    await db.exec(update(UsagePeriod).where(col(UsagePeriod.user_id) == user_id).values(user_id=anon_id))
    await db.exec(update(UsageLog).where(col(UsageLog.user_id) == user_id).values(user_id=anon_id))
    await db.exec(update(UserVoiceStats).where(col(UserVoiceStats.user_id) == user_id).values(user_id=anon_id))

    # 4. Delete the account: its sessions, API tokens and OAuth identities cascade
    if settings.auth_enabled and not auth_user.is_anonymous:
        await db.exec(delete(UserAccount).where(col(UserAccount.id) == user_id))
        await db.exec(delete(EmailChallenge).where(col(EmailChallenge.email) == auth_user.email))
        clear_session_cookie(response, settings)

    await db.commit()

    logger.info(f"Account deletion complete for user {user_id} (anonymized as {anon_id})")
