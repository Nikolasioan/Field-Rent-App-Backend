"""Facebook Login verification.

The app receives a user access token from the Facebook SDK and sends it here. We ask Facebook
whether the token is valid *and was issued to our app* (debug_token with our app token), then read
the profile with that token plus an appsecret_proof, and check both answers describe the same user.
A token issued to any other app is rejected, so tokens harvested elsewhere can't be replayed.

On iOS, Facebook Login may run in *Limited Login* mode (always when the person declines App Tracking
Transparency). There is no access token then, only an OpenID Connect ID token signed by Facebook.
:class:`FacebookLimitedLoginVerifier` checks it ourselves: RS256 signature against Facebook's
published keys, issuer, audience (our app id) and expiry.
"""

import hashlib
import hmac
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
from app.modules.auth.providers.jwks import JwksCache

GRAPH_URL = "https://graph.facebook.com"
LIMITED_LOGIN_JWKS_URL = "https://limited.facebook.com/.well-known/oauth/openid/jwks/"
LIMITED_LOGIN_ISSUERS = ("https://www.facebook.com", "https://facebook.com")


class FacebookVerifier:
    provider = AuthProvider.FACEBOOK

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def verify(self, token: str) -> ProviderProfile:
        settings = get_settings()
        if not settings.facebook_enabled or settings.facebook_app_secret is None:
            raise ProviderNotConfigured()
        app_id = settings.facebook_app_id
        secret = settings.facebook_app_secret.get_secret_value()
        base = f"{GRAPH_URL}/{settings.facebook_graph_version}"
        proof = hmac.new(secret.encode(), token.encode(), hashlib.sha256).hexdigest()

        async with httpx.AsyncClient(timeout=10, transport=self._transport) as client:
            debug = await self._get(
                client, f"{base}/debug_token", {"input_token": token, "access_token": f"{app_id}|{secret}"}
            )
            data = debug.get("data") or {}
            if not data.get("is_valid") or str(data.get("app_id")) != app_id or not data.get("user_id"):
                raise InvalidProviderToken()
            me = await self._get(
                client,
                f"{base}/me",
                {"fields": "id,name,email", "access_token": token, "appsecret_proof": proof},
            )
        if str(me.get("id")) != str(data["user_id"]):
            raise InvalidProviderToken()
        email = me.get("email")
        return ProviderProfile(
            provider=AuthProvider.FACEBOOK,
            subject=str(me["id"]),
            # Facebook only returns an email the person has confirmed with Facebook.
            email=email.strip().lower() if isinstance(email, str) and email else None,
            email_verified=isinstance(email, str) and bool(email),
            name=me.get("name") if isinstance(me.get("name"), str) else None,
        )

    @staticmethod
    async def _get(client: httpx.AsyncClient, url: str, params: dict[str, str]) -> dict[str, Any]:
        try:
            response = await client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise ProviderUnavailable() from exc
        if response.status_code >= 500:
            raise ProviderUnavailable()
        if response.status_code != 200:
            raise InvalidProviderToken()  # Graph API answers 400 for expired or malformed tokens
        body = response.json()
        if not isinstance(body, dict):
            raise InvalidProviderToken()
        return body


class FacebookLimitedLoginVerifier:
    provider = AuthProvider.FACEBOOK

    def __init__(self, keys: JwksCache | None = None) -> None:
        self._keys = keys or JwksCache(LIMITED_LOGIN_JWKS_URL)

    async def verify(self, token: str) -> ProviderProfile:
        settings = get_settings()
        if not settings.facebook_app_id:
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
                audience=settings.facebook_app_id,
                issuer=LIMITED_LOGIN_ISSUERS,
                leeway=30,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise InvalidProviderToken() from exc
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise InvalidProviderToken()
        email = claims.get("email")
        name = claims.get("name")
        return ProviderProfile(
            provider=AuthProvider.FACEBOOK,
            # The same app-scoped user id the Graph API returns, so an account links either way.
            subject=subject,
            # Present only when the person shared it; Facebook only shares emails it has confirmed.
            email=email.strip().lower() if isinstance(email, str) and email else None,
            email_verified=isinstance(email, str) and bool(email),
            name=name if isinstance(name, str) else None,
        )
