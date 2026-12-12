"""Server-side verification of Google and Facebook sign-in tokens."""

from app.modules.auth.models import AuthProvider
from app.modules.auth.providers.base import (
    IdentityVerifier,
    InvalidProviderToken,
    ProviderNotConfigured,
    ProviderProfile,
    ProviderUnavailable,
)
from app.modules.auth.providers.facebook import FacebookLimitedLoginVerifier, FacebookVerifier
from app.modules.auth.providers.google import GoogleVerifier

__all__ = [
    "IdentityVerifier",
    "InvalidProviderToken",
    "ProviderNotConfigured",
    "ProviderProfile",
    "ProviderUnavailable",
    "get_limited_login_verifier",
    "get_verifier",
    "set_limited_login_verifier",
    "set_verifier",
    "verify_facebook",
]

_verifiers: dict[AuthProvider, IdentityVerifier] = {}


def get_verifier(provider: AuthProvider) -> IdentityVerifier:
    if provider not in _verifiers:
        _verifiers[provider] = GoogleVerifier() if provider == AuthProvider.GOOGLE else FacebookVerifier()
    return _verifiers[provider]


def set_verifier(provider: AuthProvider, verifier: IdentityVerifier | None) -> None:
    """Swap a verifier (tests use fakes; nothing else should call this)."""
    if verifier is None:
        _verifiers.pop(provider, None)
    else:
        _verifiers[provider] = verifier


_limited_login: IdentityVerifier | None = None


def get_limited_login_verifier() -> IdentityVerifier:
    """Facebook Limited Login (iOS): verifies OpenID Connect ID tokens instead of access tokens."""
    global _limited_login
    if _limited_login is None:
        _limited_login = FacebookLimitedLoginVerifier()
    return _limited_login


def set_limited_login_verifier(verifier: IdentityVerifier | None) -> None:
    global _limited_login
    _limited_login = verifier


async def verify_facebook(*, access_token: str | None, id_token: str | None) -> ProviderProfile:
    """A Facebook sign-in sends an access token (classic login) or an ID token (Limited Login)."""
    if id_token is not None:
        return await get_limited_login_verifier().verify(id_token)
    if access_token is None:
        raise InvalidProviderToken()
    return await get_verifier(AuthProvider.FACEBOOK).verify(access_token)
