"""App Attest key registration (iOS). No account needed: the proof comes before sign-up."""

from fastapi import APIRouter, Depends, Request, status

from app.api.deps import SessionDep
from app.core.rate_limit import RateLimit, client_ip
from app.modules.integrity import service
from app.modules.integrity.schemas import AttestKeyIn, ChallengeOut

router = APIRouter(prefix="/integrity/app-attest", tags=["integrity"])


@router.post(
    "/challenge",
    response_model=ChallengeOut,
    dependencies=[Depends(RateLimit("app_attest_challenge", limit=30, window_seconds=600))],
)
async def challenge() -> ChallengeOut:
    """A one-time challenge (5 minutes) for attesting a new key."""
    return ChallengeOut(challenge=await service.issue_challenge())


@router.post(
    "/keys",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(RateLimit("app_attest_keys", limit=20, window_seconds=3600))],
)
async def register_key(data: AttestKeyIn, request: Request, session: SessionDep) -> None:
    """Register a key Apple attested for this app (`DCAppAttestService.attestKey`)."""
    await service.register_key(session, data, client_ip(request))
