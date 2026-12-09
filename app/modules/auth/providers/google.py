"""Google ID token verification (Sign in with Google via Android Credential Manager).

The app receives an ID token (a JWT signed by Google) and sends it here. We verify it ourselves:
RS256 signature against Google's published keys, issuer, audience (our OAuth client IDs), expiry,
and that Google has verified the email. Nothing the client says about the user is trusted.
"""

import asyncio
import re
import time
from typing import Any

import httpx
import jwt

from app.core.config import get_settings
from app.modules.auth.models import AuthProvider
from app.modules.auth.providers.base import (
    InvalidProviderToken,
    ProviderNotConfigured,
    ProviderProfile,
    ProviderUnavailable,
)

GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
_DEFAULT_KEY_TTL = 3600
_MAX_AGE = re.compile(r"max-age=(\d+)")


class GoogleKeyCache:
    """Google's signing keys, cached for as long as Google's Cache-Control allows."""

    def __init__(self, url: str = GOOGLE_CERTS_URL) -> None:
        self._url = url
        self._keys: dict[str, Any] = {}
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    async def get(self, kid: str) -> Any:
        if time.monotonic() >= self._expires_at or kid not in self._keys:
            await self._refresh(force=kid not in self._keys)
        key = self._keys.get(kid)
        if key is None:
            raise InvalidProviderToken()
        return key

    async def _refresh(self, *, force: bool) -> None:
        async with self._lock:
            if not force and time.monotonic() < self._expires_at:
                return
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    response = await client.get(self._url)
                    response.raise_for_status()
            except httpx.HTTPError as exc:
                raise ProviderUnavailable() from exc
            keys: dict[str, Any] = {}
            for jwk in response.json().get("keys", []):
                if jwk.get("kty") == "RSA" and jwk.get("kid"):
                    keys[jwk["kid"]] = jwt.PyJWK.from_dict(jwk, algorithm="RS256").key
            match = _MAX_AGE.search(response.headers.get("cache-control", ""))
            ttl = int(match.group(1)) if match else _DEFAULT_KEY_TTL
            self._keys = keys
            self._expires_at = time.monotonic() + min(ttl, 24 * 3600)


class GoogleVerifier:
    provider = AuthProvider.GOOGLE

    def __init__(self, keys: GoogleKeyCache | None = None) -> None:
        self._keys = keys or GoogleKeyCache()

    async def verify(self, token: str) -> ProviderProfile:
        settings = get_settings()
        if not settings.google_enabled:
            raise ProviderNotConfigured()
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise InvalidProviderToken() from exc
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise InvalidProviderToken()
        key = await self._keys.get(header["kid"])
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],  # pinned: never trust the token's own "alg"
                audience=settings.google_client_ids,
                issuer=GOOGLE_ISSUERS,
                leeway=30,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise InvalidProviderToken() from exc
        email = claims.get("email")
        verified = claims.get("email_verified") in (True, "true")
        return ProviderProfile(
            provider=AuthProvider.GOOGLE,
            subject=str(claims["sub"]),
            email=email.strip().lower() if isinstance(email, str) and verified else None,
            email_verified=verified,
            name=claims.get("name") if isinstance(claims.get("name"), str) else None,
        )
