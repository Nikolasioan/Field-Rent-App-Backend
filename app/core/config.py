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

    # --- Auth --------------------------------------------------------------------------------
    jwt_secret: SecretStr = SecretStr("dev-only-insecure-secret-change-me-please-0123456789")
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "sportspot-api"
    jwt_audience: str = "sportspot-app"
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 30
    password_reset_ttl_minutes: int = 15
    password_reset_max_attempts: int = 5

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
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == Environment.PRODUCTION

    @property
    def payments_enabled(self) -> bool:
        return self.stripe_secret_key is not None


@lru_cache
def get_settings() -> Settings:
    return Settings()
