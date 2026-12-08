"""Payment provider abstraction.

The rest of the app only talks to `PaymentGateway`, so tests use a fake and the provider can be
swapped without touching booking logic. Amounts are always computed server-side.
"""

import contextlib
from dataclasses import dataclass, field
from typing import Any, Protocol

import stripe

from app.core.config import get_settings
from app.core.errors import ServiceUnavailable, ValidationFailed


@dataclass(frozen=True, slots=True)
class IntentResult:
    id: str
    client_secret: str


@dataclass(frozen=True, slots=True)
class WebhookEvent:
    id: str
    type: str
    data: dict[str, Any] = field(default_factory=dict)


class PaymentGateway(Protocol):
    async def create_payment_intent(
        self,
        *,
        amount_cents: int,
        currency: str,
        destination_account: str,
        application_fee_cents: int,
        metadata: dict[str, str],
        description: str,
        receipt_email: str | None,
        idempotency_key: str,
    ) -> IntentResult: ...

    async def get_client_secret(self, intent_id: str) -> str: ...

    async def cancel_payment_intent(self, intent_id: str) -> None: ...

    async def refund(self, intent_id: str, amount_cents: int | None, idempotency_key: str) -> None: ...

    def parse_webhook(self, payload: bytes, signature: str | None) -> WebhookEvent: ...

    async def create_connected_account(self, *, email: str | None, country: str, business_name: str) -> str: ...

    async def create_onboarding_link(self, account_id: str, refresh_url: str, return_url: str) -> str: ...

    async def get_account_charges_enabled(self, account_id: str) -> bool: ...


class StripeGateway:
    """Stripe Connect with destination charges: the player pays the platform, Stripe transfers the
    money (minus the optional platform fee) to the company's connected account automatically."""

    def __init__(self, secret_key: str, webhook_secret: str | None):
        self._client = stripe.StripeClient(secret_key, http_client=stripe.HTTPXClient(), max_network_retries=2)
        self._webhook_secret = webhook_secret

    async def create_payment_intent(
        self,
        *,
        amount_cents: int,
        currency: str,
        destination_account: str,
        application_fee_cents: int,
        metadata: dict[str, str],
        description: str,
        receipt_email: str | None,
        idempotency_key: str,
    ) -> IntentResult:
        params: dict[str, Any] = {
            "amount": amount_cents,
            "currency": currency,
            "automatic_payment_methods": {"enabled": True},
            "transfer_data": {"destination": destination_account},
            "metadata": metadata,
            "description": description,
        }
        if application_fee_cents > 0:
            params["application_fee_amount"] = application_fee_cents
        if receipt_email:
            params["receipt_email"] = receipt_email
        try:
            intent = await self._client.v1.payment_intents.create_async(
                params,  # type: ignore[arg-type]
                options={"idempotency_key": idempotency_key},
            )
        except stripe.StripeError as exc:
            raise ServiceUnavailable("Payment provider error, please try again", code="payment_provider_error") from exc
        assert intent.client_secret is not None
        return IntentResult(id=intent.id, client_secret=intent.client_secret)

    async def get_client_secret(self, intent_id: str) -> str:
        try:
            intent = await self._client.v1.payment_intents.retrieve_async(intent_id)
        except stripe.StripeError as exc:
            raise ServiceUnavailable("Payment provider error", code="payment_provider_error") from exc
        assert intent.client_secret is not None
        return intent.client_secret

    async def cancel_payment_intent(self, intent_id: str) -> None:
        # Fails if already succeeded/canceled; the webhook flow reconciles those cases.
        with contextlib.suppress(stripe.StripeError):
            await self._client.v1.payment_intents.cancel_async(intent_id)

    async def refund(self, intent_id: str, amount_cents: int | None, idempotency_key: str) -> None:
        params: dict[str, Any] = {"payment_intent": intent_id, "reverse_transfer": True}
        if amount_cents is not None:
            params["amount"] = amount_cents
        try:
            await self._client.v1.refunds.create_async(
                params,  # type: ignore[arg-type]
                options={"idempotency_key": idempotency_key},
            )
        except stripe.StripeError as exc:
            raise ServiceUnavailable("Refund failed, please try again", code="payment_provider_error") from exc

    def parse_webhook(self, payload: bytes, signature: str | None) -> WebhookEvent:
        if not self._webhook_secret or not signature:
            raise ValidationFailed("Invalid signature", code="invalid_signature")
        try:
            event = stripe.Webhook.construct_event(payload, signature, self._webhook_secret)
        except (ValueError, stripe.SignatureVerificationError) as exc:
            raise ValidationFailed("Invalid signature", code="invalid_signature") from exc
        return WebhookEvent(id=event.id, type=event.type, data=event.data.object.to_dict())

    async def create_connected_account(self, *, email: str | None, country: str, business_name: str) -> str:
        params: dict[str, Any] = {
            "type": "express",
            "country": country,
            "capabilities": {"card_payments": {"requested": True}, "transfers": {"requested": True}},
            "business_profile": {"name": business_name},
        }
        if email:
            params["email"] = email
        try:
            account = await self._client.v1.accounts.create_async(params)  # type: ignore[arg-type]
        except stripe.StripeError as exc:
            raise ServiceUnavailable("Payment provider error", code="payment_provider_error") from exc
        return account.id

    async def create_onboarding_link(self, account_id: str, refresh_url: str, return_url: str) -> str:
        try:
            link = await self._client.v1.account_links.create_async(
                {
                    "account": account_id,
                    "refresh_url": refresh_url,
                    "return_url": return_url,
                    "type": "account_onboarding",
                }
            )
        except stripe.StripeError as exc:
            raise ServiceUnavailable("Payment provider error", code="payment_provider_error") from exc
        return link.url

    async def get_account_charges_enabled(self, account_id: str) -> bool:
        try:
            account = await self._client.v1.accounts.retrieve_async(account_id)
        except stripe.StripeError as exc:
            raise ServiceUnavailable("Payment provider error", code="payment_provider_error") from exc
        return bool(account.charges_enabled)


_gateway: PaymentGateway | None = None


def get_payment_gateway() -> PaymentGateway:
    global _gateway
    if _gateway is None:
        settings = get_settings()
        if settings.stripe_secret_key is None:
            raise ServiceUnavailable("Online payments are not configured", code="payments_disabled")
        _gateway = StripeGateway(
            settings.stripe_secret_key.get_secret_value(),
            settings.stripe_webhook_secret.get_secret_value() if settings.stripe_webhook_secret else None,
        )
    return _gateway


def set_payment_gateway(gateway: PaymentGateway | None) -> None:
    """Used by tests to inject a fake gateway."""
    global _gateway
    _gateway = gateway
