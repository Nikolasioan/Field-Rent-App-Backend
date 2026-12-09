"""Server-side verification of Google and Facebook sign-in tokens."""

from app.modules.auth.models import AuthProvider
from app.modules.auth.providers.base import (
    IdentityVerifier,
    InvalidProviderToken,
    ProviderNotConfigured,
    ProviderProfile,
    ProviderUnavailable,
)
from app.modules.auth.providers.facebook import FacebookVerifier
from app.modules.auth.providers.google import GoogleVerifier

__all__ = [
    "IdentityVerifier",
    "InvalidProviderToken",
    "ProviderNotConfigured",
    "ProviderProfile",
    "ProviderUnavailable",
    "get_verifier",
    "set_verifier",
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
