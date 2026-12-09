"""Distance maths for venue search, done in the database so filtering and sorting scale."""

import math
from typing import Any

from sqlalchemy import ColumnElement, and_, func, literal

from app.modules.companies.models import Company

EARTH_RADIUS_KM = 6371.0
KM_PER_DEGREE_LAT = 111.32


def distance_km(lat: float, lng: float) -> Any:
    """Great-circle distance from (lat, lng) to each venue, in km (spherical law of cosines)."""
    rlat, rlng = func.radians(literal(lat)), func.radians(literal(lng))
    clat, clng = func.radians(Company.latitude), func.radians(Company.longitude)
    cos_angle = func.cos(rlat) * func.cos(clat) * func.cos(clng - rlng) + func.sin(rlat) * func.sin(clat)
    return EARTH_RADIUS_KM * func.acos(func.least(1.0, func.greatest(-1.0, cos_angle)))


def within_radius(lat: float, lng: float, radius_km: float) -> ColumnElement[bool]:
    """Venues within the radius. A bounding box (served by the coordinates index) narrows the rows
    first; the exact distance then trims the box's corners."""
    dlat = radius_km / KM_PER_DEGREE_LAT
    conditions = [
        Company.latitude.is_not(None),
        Company.longitude.is_not(None),
        Company.latitude.between(lat - dlat, lat + dlat),
    ]
    cos_lat = math.cos(math.radians(lat))
    if cos_lat > 0.01:  # near the poles every longitude is close, so the box would not help
        dlng = radius_km / (KM_PER_DEGREE_LAT * cos_lat)
        if lng - dlng >= -180 and lng + dlng <= 180:  # skip the box where it would cross the antimeridian
            conditions.append(Company.longitude.between(lng - dlng, lng + dlng))
    conditions.append(distance_km(lat, lng) <= radius_km)
    return and_(*conditions)
