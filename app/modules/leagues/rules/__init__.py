"""Sport rules registry."""

from app.modules.fields.models import Sport
from app.modules.leagues.rules.base import SportRules
from app.modules.leagues.rules.basketball import BasketballRules
from app.modules.leagues.rules.football import FootballRules
from app.modules.leagues.rules.racket import PadelRules, TennisRules
from app.modules.leagues.rules.volleyball import VolleyballRules

_RULES: dict[Sport, SportRules] = {
    rules.sport: rules for rules in (FootballRules(), BasketballRules(), VolleyballRules(), TennisRules(), PadelRules())
}


def get_rules(sport: Sport) -> SportRules:
    return _RULES[sport]


__all__ = ["SportRules", "get_rules"]
