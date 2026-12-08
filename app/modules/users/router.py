from fastapi import APIRouter, status

from app.api.deps import CurrentUser, SessionDep
from app.modules.users import service
from app.modules.users.schemas import ChangePasswordRequest, DeleteAccountRequest, UpdateMeRequest, UserOut

router = APIRouter(prefix="/me", tags=["me"])


@router.get("", response_model=UserOut)
async def get_me(user: CurrentUser) -> UserOut:
    return UserOut.model_validate(user)


@router.patch("", response_model=UserOut)
async def update_me(data: UpdateMeRequest, user: CurrentUser, session: SessionDep) -> UserOut:
    return await service.update_me(session, user, data)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(data: ChangePasswordRequest, user: CurrentUser, session: SessionDep) -> None:
    await service.change_password(session, user, data.current_password, data.new_password)


@router.post("/delete", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(data: DeleteAccountRequest, user: CurrentUser, session: SessionDep) -> None:
    await service.delete_account(session, user, data.password)
