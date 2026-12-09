"""What every identity provider returns once it has verified a token server-side."""

from dataclasses import dataclass
from typing import Protocol

from app.core.errors import ServiceUnavailable, Unauthorized
from app.modules.auth.models import AuthProvider


@dataclass(frozen=True, slots=True)
class ProviderProfile:
    provider: AuthProvider
    subject: str  # the provider's stable user id
    email: str | None  # lowercase; None when the provider has no (verified) email
    email_verified: bool
    name: str | None


class IdentityVerifier(Protocol):
    provider: AuthProvider

    async def verify(self, token: str) -> ProviderProfile:
        """Verify the token with the provider. Raise InvalidProviderToken if it isn't genuine,
        meant for this app, and current."""
        ...


class InvalidProviderToken(Unauthorized):
    code = "invalid_provider_token"
    message = "We couldn't verify that sign-in. Please try again."


class ProviderNotConfigured(ServiceUnavailable):
    code = "provider_not_configured"
    message = "This sign-in method isn't available right now"


class ProviderUnavailable(ServiceUnavailable):
    code = "provider_unavailable"
    message = "The sign-in service didn't respond. Please try again."
