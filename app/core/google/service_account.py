"""OAuth 2.0 access tokens for a Google Cloud service account (server-to-server).

Used to call Firebase Cloud Messaging and the Play Integrity API. The service account's private key
signs a short JWT assertion that Google's token endpoint exchanges for an access token, which is
cached until shortly before it expires. No Google SDK needed, and nothing blocks the event loop.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import jwt

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 (a URL, not a secret)
_ASSERTION_TTL = 3600
_REFRESH_MARGIN = 300  # renew five minutes before expiry


class GoogleAuthError(Exception):
    """The service account is missing, invalid, or Google could not issue a token."""


@dataclass(frozen=True)
class _Credentials:
    client_email: str
    private_key: str
    project_id: str
    token_uri: str


class ServiceAccount:
    def __init__(self, info: dict[str, Any]) -> None:
        try:
            self._credentials = _Credentials(
                client_email=info["client_email"],
                private_key=info["private_key"],
                project_id=info["project_id"],
                token_uri=info.get("token_uri") or _TOKEN_URL,
            )
        except KeyError as exc:
            raise GoogleAuthError(f"Service account JSON is missing {exc}") from exc
        self._tokens: dict[str, tuple[str, float]] = {}
        self._lock = asyncio.Lock()

    @property
    def project_id(self) -> str:
        return self._credentials.project_id

    async def access_token(self, scope: str) -> str:
        cached = self._tokens.get(scope)
        if cached and cached[1] - _REFRESH_MARGIN > time.time():
            return cached[0]
        async with self._lock:
            cached = self._tokens.get(scope)
            if cached and cached[1] - _REFRESH_MARGIN > time.time():
                return cached[0]
            token, expires_at = await self._fetch(scope)
            self._tokens[scope] = (token, expires_at)
            return token

    async def _fetch(self, scope: str) -> tuple[str, float]:
        now = int(time.time())
        assertion = jwt.encode(
            {
                "iss": self._credentials.client_email,
                "scope": scope,
                "aud": self._credentials.token_uri,
                "iat": now,
                "exp": now + _ASSERTION_TTL,
            },
            self._credentials.private_key,
            algorithm="RS256",
        )
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(
                    self._credentials.token_uri,
                    data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
                )
        except httpx.HTTPError as exc:
            raise GoogleAuthError("Google token endpoint unreachable") from exc
        if response.status_code != 200:
            raise GoogleAuthError(f"Google refused the service account ({response.status_code})")
        body = response.json()
        return str(body["access_token"]), now + float(body.get("expires_in", _ASSERTION_TTL))


_account: ServiceAccount | None = None
_loaded = False


def _load() -> ServiceAccount | None:
    settings = get_settings()
    raw: str | None = None
    if settings.google_service_account_json is not None:
        raw = settings.google_service_account_json.get_secret_value()
    elif settings.google_service_account_file:
        raw = Path(settings.google_service_account_file).read_text(encoding="utf-8")
    if not raw:
        return None
    try:
        return ServiceAccount(json.loads(raw))
    except (ValueError, GoogleAuthError):
        logger.exception("Invalid Google service account JSON")
        return None


def get_service_account() -> ServiceAccount | None:
    global _account, _loaded
    if not _loaded:
        _account, _loaded = _load(), True
    return _account


def set_service_account(account: ServiceAccount | None) -> None:
    global _account, _loaded
    _account, _loaded = account, True
