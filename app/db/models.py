"""Import every model so SQLAlchemy's metadata (and Alembic autogenerate) sees all tables."""

from app.db.base import Base
from app.modules.admin.models import AdminAccount, AdminAuditLog, AdminLoginChallenge, AdminSession
from app.modules.auth.models import OneTimeCode, RefreshToken, SocialIdentity
from app.modules.availability.models import AvailabilityException, AvailabilityRule
from app.modules.bookings.models import Booking
from app.modules.companies.models import Company
from app.modules.favorites.models import Favorite
from app.modules.fields.models import Field, FieldPhoto
from app.modules.leagues.models import (
    JoinRequest,
    League,
    LeagueFollow,
    LeagueInvite,
    LeagueMember,
    Match,
    MatchEvent,
    Player,
    PlayerMatchStat,
    Team,
    TeamFollow,
)
from app.modules.notifications.models import Notification, NotificationSettings, PushDevice
from app.modules.payments.models import Payment, ProcessedWebhookEvent
from app.modules.promotions.models import Promotion
from app.modules.recommendations.models import VenueView
from app.modules.reviews.models import Review
from app.modules.users.models import User, UserActivityDay

__all__ = [
    "AdminAccount",
    "AdminAuditLog",
    "AdminLoginChallenge",
    "AdminSession",
    "AvailabilityException",
    "AvailabilityRule",
    "Base",
    "Booking",
    "Company",
    "Favorite",
    "Field",
    "FieldPhoto",
    "JoinRequest",
    "League",
    "LeagueFollow",
    "LeagueInvite",
    "LeagueMember",
    "Match",
    "MatchEvent",
    "Notification",
    "NotificationSettings",
    "OneTimeCode",
    "Payment",
    "Player",
    "PlayerMatchStat",
    "ProcessedWebhookEvent",
    "Promotion",
    "PushDevice",
    "RefreshToken",
    "Review",
    "SocialIdentity",
    "Team",
    "TeamFollow",
    "User",
    "UserActivityDay",
    "VenueView",
]
