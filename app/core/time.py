from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

# Days in platform statistics ("today", "active users per day") start at midnight here.
PLATFORM_TZ = "Europe/Athens"


def utcnow() -> datetime:
    return datetime.now(UTC)


def platform_today() -> date:
    return utcnow().astimezone(ZoneInfo(PLATFORM_TZ)).date()
