"""Google ID token verification (Sign in with Google: Credential Manager on Android, the Google
Sign-In SDK on iOS).

The app receives an ID token (a JWT signed by Google) and sends it here. We verify it ourselves:
RS256 signature against Google's published keys, issuer, audience (our OAuth client IDs: the web
client the Android app names as serverClientId, and the iOS client), expiry,
and that Google has verified the email. Nothing the client says about the user is trusted.
"""

import jwt

from app.core.config import get_settings
from app.modules.auth.models import AuthProvider
from app.modules.auth.providers.base import (
    InvalidProviderToken,
    ProviderNotConfigured,
    ProviderProfile,
)
from app.modules.auth.providers.jwks import JwksCache

GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")


class GoogleKeyCache(JwksCache):
    """Google's signing keys, cached for as long as Google's Cache-Control allows."""

    def __init__(self, url: str = GOOGLE_CERTS_URL) -> None:
        super().__init__(url)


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
