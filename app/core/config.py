"""Application settings, loaded from environment variables (and an optional .env file)."""

import re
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
    # OAuth client IDs whose Google ID tokens are accepted (the token's audience): the *Web
    # application* client ID that the Android app passes to Credential Manager as serverClientId, and
    # the *iOS* client ID that the iOS app signs in with (its token's audience is the iOS client).
    # JSON list, e.g. ["123-web.apps.googleusercontent.com", "123-ios.apps.googleusercontent.com"].
    google_client_ids: list[str] = Field(default_factory=list)
    # Also the audience of Facebook Limited Login ID tokens (iOS), which need no app secret.
    facebook_app_id: str | None = None
    facebook_app_secret: SecretStr | None = None
    facebook_graph_version: str = "v24.0"

    # Version (date) of the Terms of Service and Privacy Policy that new accounts accept. Bump it when
    # the texts in app/modules/legal change; each account stores the version it accepted.
    legal_version: str = "2026-12-09"

    # --- Bookings ----------------------------------------------------------------------------
    booking_hold_minutes: int = 15  # how long an unpaid online booking blocks its slot
    booking_max_days_ahead: int = 90
    owner_booking_max_days_ahead: int = 366  # phone bookings and the first week of a series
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

    # --- Google service account (push notifications and Play Integrity) -----------------------
    # The JSON key of a Google Cloud service account in the Firebase project, either as a file path
    # or inline. Empty: push notifications are printed to the log (development) and Play Integrity
    # tokens cannot be decoded. See docs/NOTIFICATIONS_SETUP.md.
    google_service_account_file: str | None = None
    google_service_account_json: SecretStr | None = None

    # --- Push notifications ---------------------------------------------------------------------
    # fcm | console | memory. Empty: fcm when a service account is configured, otherwise console.
    push_provider: str | None = None
    push_hourly_cap: int = 6  # pushes per person per hour (security alerts are never capped)
    push_daily_low_priority_cap: int = 3  # review prompts, fixture lists, replies: pushes per day
    notification_retention_days: int = 90  # inbox history kept per person

    # --- Play Integrity ---------------------------------------------------------------------------
    # off: tokens are ignored (development, debug builds). monitor: verdicts are checked and logged
    # but never block. enforce: protected endpoints (sign-up, sign-in, password reset, bookings,
    # reviews, new venues) reject requests without a passing verdict.
    play_integrity_mode: str = "off"
    android_package_name: str = "com.sportspot.app"
    # SHA-256 digests of the app signing certificate (Play Console > App integrity), base64url or
    # hex. Empty: any certificate Play recognizes for the package.
    play_integrity_cert_digests: list[str] = Field(default_factory=list)
    # MEETS_DEVICE_INTEGRITY (default, genuine Android devices) or MEETS_BASIC_INTEGRITY (also lets
    # through older or unlocked devices).
    play_integrity_device_label: str = "MEETS_DEVICE_INTEGRITY"
    # App Links: SHA-256 fingerprints of the app signing certificate as "AA:BB:…" (Play Console >
    # App integrity > App signing). They let shared league links open straight in the app.
    android_app_link_fingerprints: list[str] = Field(default_factory=list)
    play_integrity_max_age_seconds: int = 120

    # --- iOS app ------------------------------------------------------------------------------------
    # Apple Developer Team ID (10 characters, Membership details). Enables App Attest checks (the iOS
    # counterpart of Play Integrity, under the same PLAY_INTEGRITY_MODE) and Universal Links. Empty:
    # iOS integrity proofs can't be checked and are let through (logged), like a Google outage.
    apple_team_id: str | None = None
    ios_bundle_id: str = "com.sportspot.app"
    # Accept attestations from development builds (Xcode, the aps-environment "development"
    # entitlement). Keep false in production: only App Store and TestFlight builds then pass.
    app_attest_allow_development: bool = False
    # The App Store page, e.g. https://apps.apple.com/app/id1234567890. Shown on shared league pages.
    ios_app_store_url: str | None = None

    @field_validator("apple_team_id")
    @classmethod
    def _check_team_id(cls, v: str | None) -> str | None:
        v = (v or "").strip().upper() or None
        if v is not None and not re.fullmatch(r"[A-Z0-9]{10}", v):
            raise ValueError("APPLE_TEAM_ID is the 10-character Team ID from the Apple Developer account")
        return v

    @field_validator("play_integrity_mode")
    @classmethod
    def _check_integrity_mode(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in ("off", "monitor", "enforce"):
            raise ValueError("PLAY_INTEGRITY_MODE must be off, monitor or enforce")
        return v

    @field_validator("ios_app_store_url")
    @classmethod
    def _check_app_store_url(cls, v: str | None) -> str | None:
        v = (v or "").strip() or None
        if v is not None and not v.startswith("https://"):
            raise ValueError("IOS_APP_STORE_URL must be an https:// link")
        return v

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
            if self.play_integrity_mode != "off" and not self.google_service_account_configured:
                raise ValueError("PLAY_INTEGRITY_MODE needs a Google service account to decode tokens")
            if self.app_attest_allow_development:
                raise ValueError("APP_ATTEST_ALLOW_DEVELOPMENT can't be on in production")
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
    def ios_app_id(self) -> str | None:
        """The App ID ("TEAMID.bundle.id") that App Attest keys and Universal Links are bound to."""
        return f"{self.apple_team_id}.{self.ios_bundle_id}" if self.apple_team_id else None

    @property
    def google_service_account_configured(self) -> bool:
        return bool(self.google_service_account_file or self.google_service_account_json)

    @property
    def payments_enabled(self) -> bool:
        return self.stripe_secret_key is not None


@lru_cache
def get_settings() -> Settings:
    return Settings()
