from enum import StrEnum

from app.core.schemas import ResponseModel
from app.modules.fields.models import Sport


class RecommendationReason(StrEnum):
    PLAYED_HERE = "played_here"
    YOUR_SPORT = "your_sport"
    YOUR_TIMES = "your_times"
    NEARBY = "nearby"
    TOP_RATED = "top_rated"
    POPULAR = "popular"


class RecommendationOut(ResponseModel):
    """Why a venue is recommended, shown on its card ("Because you play padel")."""

    reason: RecommendationReason
    sport: Sport | None = None
