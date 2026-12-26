import datetime as dt
import hashlib
import uuid
from datetime import datetime
from enum import StrEnum, auto
from functools import cached_property
from typing import Any

from pydantic import BaseModel as PydanticModel
from pydantic import field_validator
from sqlalchemy import Index, LargeBinary, UniqueConstraint, false
from sqlalchemy.dialects import postgresql
from sqlalchemy.types import JSON
from sqlmodel import TEXT, Column, DateTime, Field, Relationship, SQLModel

from yapit.contracts import (
    MAX_DOCUMENT_FILE_NAME_LENGTH,
    MAX_DOCUMENT_TITLE_LENGTH,
    MAX_DOCUMENT_URL_LENGTH,
)
from yapit.gateway.markdown.models import StructuredDocument

# NOTE: Forward annotations do not work with SQLModel


class TTSModel(SQLModel, table=True):
    """A TTS model type."""

    id: int | None = Field(default=None, primary_key=True)

    slug: str = Field(unique=True, index=True)
    name: str
    description: str | None = Field(default=None)

    usage_multiplier: float = Field(default=1.0)
    is_active: bool = Field(default=True, index=True)

    voices: list["Voice"] = Relationship(
        back_populates="model",
        sa_relationship_kwargs={
            "cascade": "all, delete-orphan",
            "lazy": "selectin",
        },
    )
    block_variants: list["BlockVariant"] = Relationship(back_populates="model")


class Voice(SQLModel, table=True):
    """Concrete voice / synthesis parameterse belonging to a model."""

    id: int | None = Field(default=None, primary_key=True)
    model_id: int = Field(foreign_key="ttsmodel.id")

    slug: str
    name: str
    lang: str | None  # None -> multilingual
    description: str | None = Field(default=None)
    is_active: bool = Field(default=True, index=True)

    parameters: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False)
    )

    model: TTSModel = Relationship(back_populates="voices")
    block_variants: list["BlockVariant"] = Relationship(back_populates="voice")

    __table_args__ = (UniqueConstraint("slug", "model_id", name="unique_voice_per_model"),)


class DocumentMetadata(PydanticModel):
    """Metadata about a document."""

    content_type: str  # MIME type
    total_pages: int  # 1 for websites and text
    title: str | None = Field(default=None, max_length=MAX_DOCUMENT_TITLE_LENGTH)
    url: str | None = Field(default=None, max_length=MAX_DOCUMENT_URL_LENGTH)
    file_name: str | None = Field(default=None, max_length=MAX_DOCUMENT_FILE_NAME_LENGTH)
    file_size: int | None = None  # Content size in bytes

    # Both are read out of the document or off the upload rather than typed by the user,
    # so an over-long one is nothing they could fix: truncate rather than reject.

    @field_validator("title", mode="before")
    @classmethod
    def _clip_title(cls, v: Any) -> Any:
        return v[:MAX_DOCUMENT_TITLE_LENGTH] if isinstance(v, str) else v

    @field_validator("file_name", mode="before")
    @classmethod
    def _clip_file_name(cls, v: Any) -> Any:
        return v[:MAX_DOCUMENT_FILE_NAME_LENGTH] if isinstance(v, str) else v


def readable_by(user_id: str, owner_id: str, is_public: bool) -> bool:
    """Whether a user may play a document and prepare its audio: their own, or a public one."""
    return owner_id == user_id or is_public


class Document(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: str = Field()
    is_public: bool = Field(default=False)

    title: str | None = Field(default=None, max_length=MAX_DOCUMENT_TITLE_LENGTH)

    original_text: str = Field(sa_column=Column(TEXT))
    last_applied_filter_config: dict | None = Field(
        default=None,
        sa_column=Column(
            JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=True,
        ),
    )

    extraction_method: str | None = Field(default=None)  # processor slug used for extraction
    content_hash: str | None = Field(default=None, index=True)  # SHA256 of source content, for image cleanup
    # Structured content for frontend display (XML with block tags, images, tables, etc.)
    structured_content: str = Field(sa_column=Column(TEXT, nullable=False))

    # Cross-device sync: playback position
    last_block_idx: int | None = Field(default=None)
    last_played_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))

    created: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True)),
    )

    audio_characters: int = Field(default=0)

    @cached_property
    def audio_texts(self) -> list[str]:
        return StructuredDocument.model_validate_json(self.structured_content).get_audio_blocks()

    @classmethod
    def from_content(
        cls,
        *,
        user_id: str,
        title: str | None,
        original_text: str,
        structured_content: str,
        metadata: DocumentMetadata,
        extraction_method: str | None,
        is_public: bool,
        content_hash: str | None = None,
    ) -> "Document":
        doc = cls(
            user_id=user_id,
            title=title,
            original_text=original_text,
            structured_content=structured_content,
            extraction_method=extraction_method,
            content_hash=content_hash,
            is_public=is_public,
            metadata_dict=metadata.model_dump(),
        )
        doc.audio_characters = sum(len(t) for t in doc.audio_texts)
        return doc

    metadata_dict: dict | None = Field(  # Store as dict in DB - using different field name
        default=None,
        sa_column=Column(
            "metadata",
            JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=True,
        ),
    )

    __table_args__ = (Index("idx_document_user_created", "user_id", "created"),)


class BlockVariant(SQLModel, table=True):
    """Cached audio metadata, keyed by content hash (text + model + voice + params)."""

    hash: str = Field(primary_key=True)

    model_id: int = Field(foreign_key="ttsmodel.id")
    voice_id: int = Field(foreign_key="voice.id")

    duration_ms: int | None = Field(default=None)

    created: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True)),
    )

    model: TTSModel = Relationship(back_populates="block_variants")
    voice: Voice = Relationship(back_populates="block_variants")

    @staticmethod
    def get_hash(text: str, model_slug: str, voice_slug: str, parameters: dict) -> str:
        hasher = hashlib.sha256()
        hasher.update(text.encode("utf-8"))
        hasher.update(f"|{model_slug}".encode())
        hasher.update(f"|{voice_slug}".encode())
        for key, value in sorted(parameters.items()):
            hasher.update(f"|{key}={value}".encode())
        return hasher.hexdigest()


# Subscription Models


class PlanTier(StrEnum):
    free = auto()
    voice = auto()
    basic = auto()
    plus = auto()
    max = auto()


class BillingInterval(StrEnum):
    monthly = auto()
    yearly = auto()


class Plan(SQLModel, table=True):
    """Available subscription plans."""

    id: int | None = Field(default=None, primary_key=True)
    tier: PlanTier = Field(unique=True, index=True)
    name: str

    # Limits per billing period (None = unlimited, 0 = not available)
    server_kokoro_characters: int | None = Field(default=None)
    premium_voice_characters: int | None = Field(default=None)
    ocr_tokens: int | None = Field(default=None)  # Token equivalents (processor-specific calculation)

    # Stripe price IDs (None for free tier)
    stripe_price_id_monthly: str | None = Field(default=None)
    stripe_price_id_yearly: str | None = Field(default=None)

    # Trial period (card-required, usage limits still apply)
    trial_days: int = Field(default=0)

    # Display pricing (in cents)
    price_cents_monthly: int = Field(default=0)
    price_cents_yearly: int = Field(default=0)

    is_active: bool = Field(default=True)


class SubscriptionStatus(StrEnum):
    active = auto()
    trialing = auto()
    past_due = auto()
    canceled = auto()
    incomplete = auto()

    @staticmethod
    def from_stripe(stripe_status: str) -> "SubscriptionStatus":
        status = _STRIPE_STATUS_MAP.get(stripe_status)
        if status is None:
            raise ValueError(f"Unknown Stripe subscription status: {stripe_status!r}")
        return status


_STRIPE_STATUS_MAP: dict[str, SubscriptionStatus] = {
    "active": SubscriptionStatus.active,
    "trialing": SubscriptionStatus.trialing,
    "past_due": SubscriptionStatus.past_due,
    "canceled": SubscriptionStatus.canceled,
    "incomplete": SubscriptionStatus.incomplete,
    "incomplete_expired": SubscriptionStatus.canceled,
    "unpaid": SubscriptionStatus.past_due,
}


TIER_RANK: dict[PlanTier, int] = {
    PlanTier.free: 0,
    PlanTier.voice: 1,
    PlanTier.basic: 2,
    PlanTier.plus: 3,
    PlanTier.max: 4,
}


def tier_rank(tier: PlanTier | None) -> int:
    return TIER_RANK.get(tier, 0) if tier else 0


class UserSubscription(SQLModel, table=True):
    """User's active subscription."""

    user_id: str = Field(primary_key=True)
    plan_id: int = Field(foreign_key="plan.id")

    status: SubscriptionStatus = Field(default=SubscriptionStatus.active)

    # Stripe references
    stripe_customer_id: str | None = Field(default=None, index=True)
    stripe_subscription_id: str | None = Field(default=None, unique=True, index=True)

    # Stripe's billing period, a month or a year; yapit.gateway.allowance splits it into the months limits are for
    current_period_start: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    current_period_end: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))

    # Cancellation
    cancel_at_period_end: bool = Field(default=False)
    cancel_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    canceled_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))

    @property
    def is_canceling(self) -> bool:
        """True if subscription will cancel (either via cancel_at_period_end or cancel_at)."""
        if self.cancel_at_period_end:
            return True
        return bool(self.cancel_at and self.cancel_at <= self.current_period_end)

    # Trial eligibility: highest tier ever subscribed (for per-tier trial logic)
    highest_tier_subscribed: PlanTier | None = Field(default=None)

    ever_paid: bool = Field(default=False)

    # Rollover: unused subscription tokens/chars carried forward (capped)
    rollover_tokens: int = Field(default=0)  # Capped at 10M
    rollover_voice_chars: int = Field(default=0)  # Capped at 1M
    # The last renewal carried over before UsagePeriod.carried_by_renewal recorded it; nothing writes it any more
    last_rollover_invoice_id: str | None = Field(default=None)

    # Purchased: from token/voice packs (uncapped, persists after cancellation)
    purchased_tokens: int = Field(default=0)
    purchased_voice_chars: int = Field(default=0)

    created: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True)),
    )
    updated: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True)),
    )

    plan: Plan = Relationship(sa_relationship_kwargs={"lazy": "selectin"})


class UsagePeriod(SQLModel, table=True):
    """Usage counters for an allowance month."""

    id: int | None = Field(default=None, primary_key=True)
    user_id: str = Field(index=True)
    plan_id: int | None = Field(default=None, foreign_key="plan.id")

    period_start: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    period_end: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))

    # Counters (characters for TTS, token equivalents for OCR)
    server_kokoro_characters: int = Field(default=0)
    premium_voice_characters: int = Field(default=0)
    ocr_tokens: int = Field(default=0)  # Token equivalents consumed this period

    # This was the last month of its billing period, and the paid renewal has carried over what it left
    carried_by_renewal: bool = Field(default=False, sa_column_kwargs={"server_default": false()})

    __table_args__ = (
        UniqueConstraint("user_id", "period_start", name="uq_usage_period_user_period"),
        Index("idx_usage_period_user_period", "user_id", "period_start"),
    )


class UsageType(StrEnum):
    server_kokoro = auto()
    premium_voice = auto()
    ocr_tokens = auto()


class UsageLog(SQLModel, table=True):
    """Immutable audit log for usage events (character equivalents for TTS, token equivalents for OCR)."""

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: str = Field(index=True)

    type: UsageType
    amount: int  # character equivalents for TTS, token equivalents for OCR

    description: str | None = Field(default=None)
    details: dict | None = Field(
        default=None,
        sa_column=Column(postgresql.JSONB(), nullable=True),
    )

    # Reference to what was used (variant_hash, cache_key, etc.)
    reference_id: str | None = Field(default=None, index=True)

    # Idempotency key for at-least-once billing (job_id for TTS, None for OCR)
    event_id: str | None = Field(default=None, unique=True)

    created: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True)),
    )

    __table_args__ = (
        Index("idx_usage_log_created", "created"),
        Index("idx_usage_log_user_created", "user_id", "created"),
    )


class UserVoiceStats(SQLModel, table=True):
    """Persistent per-voice-per-month engagement stats. Survives document deletion."""

    id: int | None = Field(default=None, primary_key=True)
    user_id: str = Field(index=True)
    voice_slug: str
    model_slug: str
    month: dt.date  # first day of month, e.g. 2026-02-01
    total_characters: int = Field(default=0)
    total_duration_ms: int = Field(default=0)
    synth_count: int = Field(default=0)

    __table_args__ = (UniqueConstraint("user_id", "voice_slug", "model_slug", "month", name="uq_user_voice_stats"),)


class UserPreferences(SQLModel, table=True):
    """User-synced preferences (cross-device)."""

    user_id: str = Field(primary_key=True)
    pinned_voices: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
    )

    auto_import_shared_documents: bool = Field(default=False)  # skip banner, auto-clone on visit
    default_documents_public: bool = Field(default=False)  # new docs created with is_public=True
    extraction_prompt: str | None = Field(default=None, sa_column=Column(TEXT, nullable=True))

    created: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True)),
    )
    updated: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True)),
    )


# Auth. Every other table keeps `user_id` as a plain string without a foreign key,
# because anonymous ids (`anon-…`) share those columns and have no account row.


class UserAccount(SQLModel, table=True):
    """A signed-up user. Ids migrated from Stack Auth keep their Stack Auth value."""

    id: str = Field(primary_key=True)
    email: str = Field(unique=True)  # lowercased and trimmed
    name: str | None = Field(default=None)
    created: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    last_sign_in: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class OAuthIdentity(SQLModel, table=True):
    """A Google or GitHub account that signs in to a user."""

    provider: str = Field(primary_key=True)
    provider_account_id: str = Field(primary_key=True)
    user_id: str = Field(foreign_key="useraccount.id", ondelete="CASCADE", index=True)
    email: str | None = Field(default=None)
    created: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class Passkey(SQLModel, table=True):
    """A WebAuthn credential (a security key, or a platform or synced passkey) that signs in to a user."""

    credential_id: str = Field(primary_key=True)  # base64url, as the browser reports it
    user_id: str = Field(foreign_key="useraccount.id", ondelete="CASCADE", index=True)
    public_key: bytes = Field(sa_column=Column(LargeBinary, nullable=False))  # COSE-encoded
    sign_count: int  # 0 for authenticators that keep no counter, synced passkeys among them
    transports: list[str] = Field(
        default_factory=list, sa_column=Column(JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False)
    )
    label: str
    created: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    last_used: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class AuthSessionKind(StrEnum):
    browser = auto()  # the session cookie
    api = auto()  # a bearer API token


class AuthSession(SQLModel, table=True):
    """A browser session or an API token, stored by the SHA-256 of its secret."""

    token_hash: str = Field(primary_key=True)
    user_id: str = Field(foreign_key="useraccount.id", ondelete="CASCADE", index=True)
    kind: AuthSessionKind
    label: str | None = Field(default=None)
    created: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    expires: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    last_used: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class EmailChallengePurpose(StrEnum):
    sign_in = auto()
    change_email = auto()


class EmailChallenge(SQLModel, table=True):
    """One emailed sign-in link and code, usable once before `expires`."""

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    email: str = Field(index=True)
    purpose: EmailChallengePurpose
    user_id: str | None = Field(default=None, foreign_key="useraccount.id", ondelete="CASCADE")
    token_hash: str = Field(unique=True)
    code_hash: str
    browser_nonce_hash: str | None = Field(default=None)  # the requesting browser's, for a link opened in it
    attempts: int = Field(default=0)
    created: datetime = Field(
        default_factory=lambda: datetime.now(tz=dt.UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    expires: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    consumed: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
