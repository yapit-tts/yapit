import os

from pydantic_settings import BaseSettings, SettingsConfigDict

from yapit.gateway.cache import CacheConfig, Caches


class Settings(BaseSettings):
    sqlalchemy_echo: bool
    db_drop_and_recreate: bool  # If True: drops all tables and recreates (dev mode)
    db_seed: bool

    database_url: str
    redis_url: str
    cors_origins: list[str]

    audio_cache_type: Caches
    audio_cache_config: CacheConfig
    audio_export_dir: str  # exported audio files, kept a day
    audio_export_max_size_mb: int  # the most the exported files and the builds writing them take

    auth_enabled: bool
    app_url: str  # the public origin: sign-in links, the Origin check, the session cookie's Secure flag

    smtp_host: str  # empty: auth emails go to the gateway log instead
    smtp_port: int
    smtp_username: str
    smtp_password: str
    smtp_sender: str
    ops_alert_email: str  # empty: outages that need the operator are only logged

    # an empty client id hides the provider
    google_client_id: str
    google_client_secret: str
    github_client_id: str
    github_client_secret: str

    openai_tts_base_url: str | None = None
    openai_tts_api_key: str | None = None
    openai_tts_model: str | None = None
    openai_tts_voices: str | None = None  # comma-separated fallback voice names

    document_cache_type: Caches
    document_cache_config: CacheConfig
    link_max_age_s: int  # a link pasted again after this long is fetched again

    extraction_cache_type: Caches
    extraction_cache_config: CacheConfig

    ai_processor: str | None = None
    google_api_key: str | None = None

    ai_processor_base_url: str | None = None
    ai_processor_api_key: str | None = None
    ai_processor_model: str | None = None

    # Image storage: "local" or "r2"
    image_storage_type: str
    images_dir: str | None = None  # Required for local storage

    # R2 config (required if image_storage_type == "r2")
    r2_account_id: str | None = None
    r2_access_key_id: str | None = None
    r2_secret_access_key: str | None = None
    r2_bucket_name: str | None = None
    r2_public_url: str | None = None

    # Worker replica counts (for queue semaphore sizing)
    kokoro_cpu_replicas: int
    yolo_cpu_replicas: int

    document_max_download_size: int = 100 * 1024 * 1024  # 100MB default

    max_block_chars: int
    soft_limit_mult: float
    min_chunk_size: int

    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None

    # Stripe price IDs (from stripe_setup.py output)
    # Test IDs go in .env.dev, live IDs go in .env.prod
    stripe_price_voice_monthly: str | None = None
    stripe_price_voice_yearly: str | None = None
    stripe_price_basic_monthly: str | None = None
    stripe_price_basic_yearly: str | None = None
    stripe_price_plus_monthly: str | None = None
    stripe_price_plus_yearly: str | None = None
    stripe_price_max_monthly: str | None = None
    stripe_price_max_yearly: str | None = None

    defuddle_service_url: str
    # Base64 PKCS#8 DER Ed25519 key (docs/web-bot-auth.md); empty: page requests go out unsigned and
    # /.well-known/http-message-signatures-directory answers 404
    web_bot_auth_private_key: str

    anonymous_session_secret: str

    billing_enabled: bool  # Self-hosting: set False to disable subscription/usage limits
    ratelimit_enabled: bool  # False in dev/CI: the integration suite makes all requests from one IP

    metrics_database_url: str | None = None
    log_dir: str

    model_config = SettingsConfigDict(
        env_prefix="",
        env_file=[os.getenv("ENV_FILE", ""), ".env"],
        extra="ignore",
        env_nested_delimiter="__",
    )


def get_settings() -> Settings:
    """Dependency injection placeholder - always overridden in create_app()."""
    raise NotImplementedError("get_settings should be overridden via dependency_overrides")
