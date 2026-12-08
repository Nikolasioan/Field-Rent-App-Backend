import uuid

from fastapi import APIRouter, Header, Request
from fastapi.responses import HTMLResponse

from app.api.deps import CurrentOwner, SessionDep
from app.core.errors import ValidationFailed
from app.core.schemas import ResponseModel
from app.modules.companies.service import get_owned_company
from app.modules.payments import service
from app.modules.payments.gateway import get_payment_gateway

router = APIRouter(prefix="/payments", tags=["payments"])
owner_router = APIRouter(prefix="/owner/companies/{company_id}/payments", tags=["owner · payments"])

MAX_WEBHOOK_BYTES = 256 * 1024


@router.post("/stripe/webhook", include_in_schema=False)
async def stripe_webhook(
    request: Request, session: SessionDep, stripe_signature: str | None = Header(None, alias="Stripe-Signature")
) -> dict[str, bool]:
    payload = await request.body()
    if len(payload) > MAX_WEBHOOK_BYTES:
        raise ValidationFailed("Payload too large")
    event = get_payment_gateway().parse_webhook(payload, stripe_signature)  # rejects unsigned/forged events
    await service.handle_webhook(session, event)
    return {"received": True}


_RETURN_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>SportSpot</title></head>
<body style="font-family:sans-serif;text-align:center;padding:48px">
<h2>{title}</h2><p>You can return to the SportSpot app now.</p>
<p><a href="sportspot://owner/payments">Open SportSpot</a></p></body></html>"""


@router.get("/stripe/onboarding/return", include_in_schema=False, response_class=HTMLResponse)
async def onboarding_return() -> HTMLResponse:
    return HTMLResponse(_RETURN_PAGE.format(title="Payment setup submitted"))


@router.get("/stripe/onboarding/refresh", include_in_schema=False, response_class=HTMLResponse)
async def onboarding_refresh() -> HTMLResponse:
    return HTMLResponse(_RETURN_PAGE.format(title="The setup link expired, start again from the app"))


class OnboardingLinkOut(ResponseModel):
    url: str


class PaymentAccountStatusOut(ResponseModel):
    connected: bool
    charges_enabled: bool


@owner_router.post("/onboarding", response_model=OnboardingLinkOut)
async def start_onboarding(company_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> OnboardingLinkOut:
    company = await get_owned_company(session, company_id, owner, for_update=True)
    return OnboardingLinkOut(url=await service.onboarding_link(session, company, owner.email))


@owner_router.get("/status", response_model=PaymentAccountStatusOut)
async def account_status(company_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> PaymentAccountStatusOut:
    company = await get_owned_company(session, company_id, owner, for_update=True)
    enabled = await service.refresh_account_status(session, company)
    return PaymentAccountStatusOut(connected=company.stripe_account_id is not None, charges_enabled=enabled)
