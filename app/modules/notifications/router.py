import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, status

from app.api.deps import CurrentUser, Pagination, SessionDep, current_session_id
from app.core.rate_limit import RateLimit
from app.core.schemas import Page
from app.modules.auth.service import pick_locale
from app.modules.notifications import service
from app.modules.notifications.schemas import (
    DeviceIn,
    DeviceRemoveIn,
    NotificationOut,
    NotificationSettingsIn,
    NotificationSettingsOut,
    UnreadCountOut,
)

router = APIRouter(prefix="/me", tags=["notifications"])


@router.put(
    "/push-devices",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(RateLimit("push_device", limit=30, window_seconds=3600))],
)
async def register_device(
    data: DeviceIn,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    accept_language: Annotated[str | None, Header()] = None,
) -> None:
    """Register (or refresh) this install's push token. The app calls it on start and whenever
    Firebase rotates the token."""
    await service.register_device(session, user, current_session_id(request), data, pick_locale(accept_language))


@router.post("/push-devices/remove", status_code=status.HTTP_204_NO_CONTENT)
async def remove_device(data: DeviceRemoveIn, user: CurrentUser, session: SessionDep) -> None:
    await service.unregister_device(session, user, data.token)


@router.get("/notification-settings", response_model=NotificationSettingsOut)
async def get_settings(user: CurrentUser, session: SessionDep) -> NotificationSettingsOut:
    return await service.get_settings_for(session, user)


@router.patch(
    "/notification-settings",
    response_model=NotificationSettingsOut,
    dependencies=[Depends(RateLimit("notification_settings", limit=60, window_seconds=600))],
)
async def update_settings(
    data: NotificationSettingsIn, user: CurrentUser, session: SessionDep
) -> NotificationSettingsOut:
    return await service.update_settings(session, user, data)


@router.get("/notifications", response_model=Page[NotificationOut])
async def inbox(user: CurrentUser, session: SessionDep, paging: Pagination) -> Page[NotificationOut]:
    return await service.inbox(session, user, paging)


@router.get("/notifications/unread-count", response_model=UnreadCountOut)
async def unread_count(user: CurrentUser, session: SessionDep) -> UnreadCountOut:
    unread, unseen = await service.unread_count(session, user)
    return UnreadCountOut(unread=unread, unseen=unseen)


@router.post("/notifications/seen", status_code=status.HTTP_204_NO_CONTENT)
async def mark_seen(user: CurrentUser, session: SessionDep) -> None:
    await service.mark_seen(session, user)


@router.post("/notifications/read-all", status_code=status.HTTP_204_NO_CONTENT)
async def read_all(user: CurrentUser, session: SessionDep) -> None:
    await service.mark_all_read(session, user)


@router.post("/notifications/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def read_one(notification_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await service.mark_read(session, user, notification_id)
