from fastapi import APIRouter, Depends, status

from app.api.deps import CurrentUser, SessionDep
from app.core.rate_limit import RateLimit
from app.modules.users import service
from app.modules.users.schemas import DeleteAccountRequest, UpdateMeRequest, UserOut

router = APIRouter(prefix="/me", tags=["me"])


@router.get("", response_model=UserOut)
async def get_me(user: CurrentUser) -> UserOut:
    return UserOut.model_validate(user)


@router.patch("", response_model=UserOut)
async def update_me(data: UpdateMeRequest, user: CurrentUser, session: SessionDep) -> UserOut:
    return await service.update_me(session, user, data)


@router.post(
    "/delete/code",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(RateLimit("delete_code", limit=5, window_seconds=3600))],
)
async def request_deletion_code(user: CurrentUser, session: SessionDep) -> dict[str, str]:
    await service.send_deletion_code(session, user)
    return {"message": "We emailed you a code."}


@router.post(
    "/delete",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(RateLimit("delete_account", limit=10, window_seconds=900))],
)
async def delete_account(data: DeleteAccountRequest, user: CurrentUser, session: SessionDep) -> None:
    await service.delete_account(session, user, data.password, data.code)
