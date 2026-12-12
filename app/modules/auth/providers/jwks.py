"""A provider's published signing keys (JWKS), cached for as long as its Cache-Control allows."""

import asyncio
import re
import time
from typing import Any

import httpx
import jwt

from app.modules.auth.providers.base import InvalidProviderToken, ProviderUnavailable

_DEFAULT_KEY_TTL = 3600
_MAX_KEY_TTL = 24 * 3600
_MAX_AGE = re.compile(r"max-age=(\d+)")


class JwksCache:
    def __init__(self, url: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._url = url
        self._transport = transport
        self._keys: dict[str, Any] = {}
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    async def get(self, kid: str) -> Any:
        """The RS256 public key with this id. An unknown id forces one refresh (keys rotate), then
        counts as an invalid token."""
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
                async with httpx.AsyncClient(timeout=10, transport=self._transport) as client:
                    response = await client.get(self._url)
                    response.raise_for_status()
                document = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise ProviderUnavailable() from exc
            keys: dict[str, Any] = {}
            for jwk in document.get("keys", []) if isinstance(document, dict) else []:
                if isinstance(jwk, dict) and jwk.get("kty") == "RSA" and jwk.get("kid"):
                    keys[jwk["kid"]] = jwt.PyJWK.from_dict(jwk, algorithm="RS256").key
            match = _MAX_AGE.search(response.headers.get("cache-control", ""))
            ttl = int(match.group(1)) if match else _DEFAULT_KEY_TTL
            self._keys = keys
            self._expires_at = time.monotonic() + min(ttl, _MAX_KEY_TTL)
