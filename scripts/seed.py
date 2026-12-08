"""Demo data for local development:  python -m scripts.seed

Creates one owner (owner@demo.app / Demo1234), one player (player@demo.app / Demo1234) and a few
venues in Athens and Thessaloniki with fields of every sport and realistic schedules.
"""

import asyncio
from datetime import time
from decimal import Decimal

from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import SessionFactory
from app.core.security import hash_password
from app.modules.availability.models import AvailabilityRule
from app.modules.companies.models import Company
from app.modules.fields.models import Field, Sport, Surface
from app.modules.users.models import User, UserRole

WEEKDAYS = [1, 2, 3, 4, 5]
WEEKEND = [6, 7]

VENUES = [
    {
        "name": "Olympic Arena Marousi",
        "city": "Athens",
        "address": "Kifisias Ave 120",
        "lat": 38.0369,
        "lng": 23.7873,
        "amenities": ["parking", "showers", "changing_rooms", "cafe"],
        "rating": ("4.60", 38),
        "fields": [
            ("Pitch A (5x5)", Sport.FOOTBALL, Surface.ARTIFICIAL_TURF, False, 5, 5000),
            ("Pitch B (7x7)", Sport.FOOTBALL, Surface.ARTIFICIAL_TURF, False, 7, 7000),
            ("Center Court", Sport.BASKETBALL, Surface.PARQUET, True, 5, 4000),
        ],
    },
    {
        "name": "Glyfada Padel Club",
        "city": "Athens",
        "address": "Poseidonos Ave 45",
        "lat": 37.8655,
        "lng": 23.7471,
        "amenities": ["parking", "showers", "equipment_rental", "cafe", "wifi"],
        "rating": ("4.85", 112),
        "fields": [
            ("Padel 1", Sport.PADEL, Surface.SYNTHETIC, False, 2, 3200),
            ("Padel 2", Sport.PADEL, Surface.SYNTHETIC, False, 2, 3200),
            ("Panoramic Court", Sport.PADEL, Surface.SYNTHETIC, True, 2, 4000),
            ("Clay Court", Sport.TENNIS, Surface.CLAY, False, 2, 2500),
        ],
    },
    {
        "name": "Thessaloniki Beach Sports",
        "city": "Thessaloniki",
        "address": "Nikis Ave 2",
        "lat": 40.6263,
        "lng": 22.9481,
        "amenities": ["showers", "lockers", "first_aid"],
        "rating": ("4.30", 21),
        "fields": [
            ("Beach Volley 1", Sport.VOLLEYBALL, Surface.SAND, False, 2, 2000),
            ("Beach Volley 2", Sport.VOLLEYBALL, Surface.SAND, False, 2, 2000),
            ("Hard Court", Sport.TENNIS, Surface.HARD, False, 2, 2200),
        ],
    },
]


async def main() -> None:
    settings = get_settings()
    async with SessionFactory() as session, session.begin():
        if await session.scalar(select(User).where(User.email == "owner@demo.app")):
            print("Demo data already present")
            return
        owner = User(
            email="owner@demo.app",
            password_hash=hash_password("Demo1234"),
            full_name="Demo Owner",
            phone="+30 210 0000000",
            role=UserRole.OWNER,
        )
        player = User(
            email="player@demo.app",
            password_hash=hash_password("Demo1234"),
            full_name="Demo Player",
            phone="+30 690 0000000",
            role=UserRole.PLAYER,
        )
        session.add_all([owner, player])
        await session.flush()

        for venue in VENUES:
            avg, count = venue["rating"]
            company = Company(
                owner_id=owner.id,
                name=venue["name"],
                description=f"Welcome to {venue['name']}! Book online in seconds.",
                email="info@example.com",
                phone="+30 210 1234567",
                address=venue["address"],
                city=venue["city"],
                latitude=venue["lat"],
                longitude=venue["lng"],
                amenities=venue["amenities"],
                rating_avg=Decimal(avg),
                rating_count=count,
                cancellation_hours=12,
                allow_on_site_payment=True,
            )
            session.add(company)
            await session.flush()
            for order, (name, sport, surface, indoor, per_side, price) in enumerate(venue["fields"]):
                field = Field(
                    company_id=company.id,
                    name=name,
                    sport=sport,
                    surface=surface,
                    is_indoor=indoor,
                    has_lighting=True,
                    players_per_side=per_side,
                    base_price_cents=price,
                    sort_order=order,
                )
                session.add(field)
                await session.flush()
                slot = 90 if sport in (Sport.PADEL, Sport.TENNIS) else 60
                session.add_all(
                    [
                        AvailabilityRule(
                            field_id=field.id,
                            weekdays=WEEKDAYS,
                            start_time=time(9),
                            end_time=time(17),
                            slot_minutes=slot,
                            step_minutes=slot,
                            label="Off-peak",
                            price_cents=int(price * 0.8),
                        ),
                        AvailabilityRule(
                            field_id=field.id,
                            weekdays=WEEKDAYS,
                            start_time=time(17),
                            end_time=time(23, 30 if slot == 90 else 0),
                            slot_minutes=slot,
                            step_minutes=slot,
                            label="Peak",
                        ),
                        AvailabilityRule(
                            field_id=field.id,
                            weekdays=WEEKEND,
                            start_time=time(9),
                            end_time=time(21),
                            slot_minutes=slot,
                            step_minutes=slot,
                            label="Weekend",
                        ),
                    ]
                )
    print(f"Seeded demo data. API: {settings.public_base_url}{settings.api_prefix}")
    print("  owner@demo.app / Demo1234   player@demo.app / Demo1234")


if __name__ == "__main__":
    asyncio.run(main())
