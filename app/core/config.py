"""Application settings, loaded from environment variables (and an optional .env file)."""

from enum import StrEnum
from functools import lru_cache

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- General -----------------------------------------------------------------------------
    app_name: str = "SportSpot API"
    environment: Environment = Environment.DEVELOPMENT
    api_prefix: str = "/api/v1"
    # Public base URL of the API, used to build absolute media URLs and Stripe return URLs.
    public_base_url: str = "http://localhost:8000"
    allowed_hosts: list[str] = Field(default_factory=lambda: ["*"])
    log_level: str = "INFO"

    # --- Database / cache -------------------------------------------------------------------
    database_url: str = "postgresql+asyncpg://sportspot:sportspot@localhost:5432/sportspot"
    database_pool_size: int = 10
    redis_url: str | None = "redis://localhost:6379/0"
    # Abuse limits on login, codes, bookings and reviews. Only end-to-end test runs, which sign in
    # many times a minute from one address, turn them off; production refuses to start without them.
    rate_limits_enabled: bool = True

    # --- Auth --------------------------------------------------------------------------------
    jwt_secret: SecretStr = SecretStr("dev-only-insecure-secret-change-me-please-0123456789")
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "sportspot-api"
    jwt_audience: str = "sportspot-app"
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 30
    password_reset_ttl_minutes: int = 15
    password_reset_max_attempts: int = 5  # wrong guesses before a one-time code stops working
    email_verification_ttl_minutes: int = 60 * 24
    email_code_ttl_minutes: int = 30  # email change and account deletion codes
    email_code_resend_seconds: int = 60  # minimum time between two codes of the same kind

    # --- Social sign-in -----------------------------------------------------------------------
    # OAuth client IDs whose Google ID tokens are accepted: the *Web application* client ID that the
    # app passes to Credential Manager as serverClientId. JSON list, e.g. ["123-abc.apps.googleusercontent.com"].
    google_client_ids: list[str] = Field(default_factory=list)
    facebook_app_id: str | None = None
    facebook_app_secret: SecretStr | None = None
    facebook_graph_version: str = "v24.0"

    # Version (date) of the Terms of Service and Privacy Policy that new accounts accept. Bump it when
    # the texts in app/modules/legal change; each account stores the version it accepted.
    legal_version: str = "2026-12-09"

    # --- Bookings ----------------------------------------------------------------------------
    booking_hold_minutes: int = 15  # how long an unpaid online booking blocks its slot
    booking_max_days_ahead: int = 90
    booking_min_lead_minutes: int = 0  # how close to start time a slot can still be booked
    booking_max_slots: int = 8  # max consecutive slots in one booking

    # --- Payments (Stripe) -------------------------------------------------------------------
    stripe_secret_key: SecretStr | None = None
    stripe_publishable_key: str | None = None
    stripe_webhook_secret: SecretStr | None = None
    platform_fee_percent: float = 0.0  # application fee kept by the platform on online payments
    currency: str = "eur"

    # --- Media -------------------------------------------------------------------------------
    media_root: str = "./media"
    media_url_path: str = "/media"
    max_upload_bytes: int = 8 * 1024 * 1024
    max_request_bytes: int = 10 * 1024 * 1024

    # --- Email -------------------------------------------------------------------------------
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str = "SportSpot <no-reply@sportspot.app>"
    smtp_starttls: bool = True
    smtp_ssl: bool = False  # implicit TLS (usually port 465) instead of STARTTLS
    # console | smtp | memory. Empty: smtp when SMTP_HOST is set, otherwise console.
    email_provider: str | None = None

    @field_validator("currency")
    @classmethod
    def _lower_currency(cls, v: str) -> str:
        return v.lower()

    @model_validator(mode="after")
    def _check_production(self) -> "Settings":
        if self.environment == Environment.PRODUCTION:
            secret = self.jwt_secret.get_secret_value()
            if secret.startswith("dev-only") or len(secret) < 32:
                raise ValueError("JWT_SECRET must be set to a strong random value in production")
            if self.allowed_hosts == ["*"]:
                raise ValueError("ALLOWED_HOSTS must be restricted in production")
            if not self.redis_url:
                raise ValueError("REDIS_URL is required in production (rate limiting)")
            if not self.rate_limits_enabled:
                raise ValueError("RATE_LIMITS_ENABLED can't be turned off in production")
            if self.email_provider in ("console", "memory") or (not self.email_provider and not self.smtp_host):
                raise ValueError("A real email provider (SMTP_HOST) is required in production")
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == Environment.PRODUCTION

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_ids)

    @property
    def facebook_enabled(self) -> bool:
        return bool(self.facebook_app_id and self.facebook_app_secret)

    @property
    def payments_enabled(self) -> bool:
        return self.stripe_secret_key is not None


@lru_cache
def get_settings() -> Settings:
    return Settings()
