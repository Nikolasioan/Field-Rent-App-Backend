import uuid
from datetime import datetime, time
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from app.core.schemas import RequestModel, ResponseModel
from app.modules.notifications.catalog import Category

# FCM registration tokens (Android and iOS alike: the iOS app registers its APNs token with Firebase
# and sends the FCM token) are ~160 characters of [A-Za-z0-9_:-]; anything else is not a token.
PushToken = Annotated[str, StringConstraints(min_length=32, max_length=512, pattern=r"^[A-Za-z0-9_:\-]+$")]


class DeviceIn(RequestModel):
    token: PushToken
    platform: Literal["android", "ios"] = "android"
    app_version: Annotated[str, StringConstraints(max_length=32)] | None = None
    # IANA name of the phone's time zone ("Europe/Athens"), for quiet hours.
    timezone: Annotated[str, StringConstraints(max_length=64, pattern=r"^[A-Za-z0-9_+\-/]+$")] | None = None


class DeviceRemoveIn(RequestModel):
    token: PushToken


class CategorySetting(ResponseModel):
    category: Category
    enabled: bool
    locked: bool  # security alerts are always on


class NotificationSettingsOut(ResponseModel):
    categories: list[CategorySetting]
    quiet_hours_enabled: bool
    quiet_start: str  # "23:00", in the phone's time zone
    quiet_end: str
    timezone: str


class NotificationSettingsIn(RequestModel):
    categories: dict[Category, bool] | None = Field(default=None, max_length=len(Category))
    quiet_hours_enabled: bool | None = None
    quiet_start: time | None = None
    quiet_end: time | None = None


class NotificationOut(ResponseModel):
    id: uuid.UUID
    type: str
    category: str
    title: str
    body: str
    link: str | None
    created_at: datetime
    read: bool
    # Same tag as the push, so the app can clear the phone notification once it was read in the app.
    tag: str


class UnreadCountOut(ResponseModel):
    unread: int
    unseen: int  # arrived since the inbox was last opened: what the bell badge shows
