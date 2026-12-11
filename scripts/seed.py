"""Demo data for local development:  python -m scripts.seed

Creates one owner (owner@demo.app / Demo1234), one player (player@demo.app / Demo1234) and a few
venues in Athens and Thessaloniki with fields of every sport and realistic schedules.
"""

import asyncio
import random
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db.models  # noqa: F401  (registers every table, for foreign keys like companies → admin_accounts)
from app.core.config import get_settings
from app.core.database import SessionFactory
from app.core.security import hash_password
from app.core.time import utcnow
from app.modules.availability.models import AvailabilityRule
from app.modules.bookings.models import Booking, BookingSource, BookingStatus, CancelledBy, PaymentMethod, PaymentStatus
from app.modules.bookings.service import _new_reference
from app.modules.companies.models import Company
from app.modules.fields.models import Field, Sport, Surface
from app.modules.leagues import fixtures
from app.modules.leagues import service as leagues
from app.modules.leagues.models import EventType, LeagueFormat
from app.modules.leagues.schemas import EventIn, LeagueCreate, PlayerCreate, ResultIn, ScheduleIn, TeamCreate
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


DEMO_TEAMS = [
    ("Marousi Lions", "MAR", "#F2C94C"),
    ("Kifisia Eagles", "KIF", "#2F80ED"),
    ("Halandri United", "HAL", "#EB5757"),
    ("Psychiko Rovers", "PSY", "#27AE60"),
    ("Glyfada Sharks", "GLY", "#56CCF2"),
    ("Piraeus Stars", "PIR", "#9B51E0"),
]
DEMO_PLAYERS = ["Nikos", "Giorgos", "Kostas", "Dimitris", "Yannis", "Alexis", "Petros"]


async def seed_league(session: AsyncSession, owner: User, company: Company) -> None:
    """A 5-a-side league hosted by the first venue, with three rounds already played."""
    league = await leagues.create_league(
        session,
        owner,
        LeagueCreate(
            name="Marousi 5-a-side League",
            season="2026-27",
            description="Weeknight 5-a-side league. Matches on Pitch A at 21:00.",
            sport=Sport.FOOTBALL,
            format=LeagueFormat.ROUND_ROBIN,
            company_id=company.id,
            settings={"legs": 2},
        ),
    )
    rosters = []
    for name, short, color in DEMO_TEAMS:
        team = await leagues.add_team(session, league.id, owner, TeamCreate(name=name, short_name=short, color=color))
        players = [
            (await leagues.add_player(session, team.id, owner, PlayerCreate(name=f"{first} {short}", number=n + 1))).id
            for n, first in enumerate(DEMO_PLAYERS)
        ]
        rosters.append((team.id, players))
    start = date.today() - timedelta(days=21)
    matches = await fixtures.generate_schedule(
        session, league.id, owner, ScheduleIn(start_date=start, days_between_rounds=7, kickoff_time=time(21))
    )
    squads = dict(rosters)
    for i, match in enumerate(m for m in matches if m.round <= 3):
        assert match.home_team and match.away_team
        home, away = (i * 7 + 3) % 4, (i * 5 + 1) % 3
        home_players, away_players = squads[match.home_team.id], squads[match.away_team.id]
        events = [
            EventIn(
                type=EventType.GOAL,
                team_id=match.home_team.id,
                player_id=home_players[g % 5],
                assist_player_id=home_players[(g + 1) % 5],
                minute=8 + g * 11,
            )
            for g in range(home)
        ] + [
            EventIn(type=EventType.GOAL, team_id=match.away_team.id, player_id=away_players[g % 5], minute=12 + g * 9)
            for g in range(away)
        ]
        events.append(EventIn(type=EventType.YELLOW_CARD, team_id=match.away_team.id, player_id=away_players[i % 6]))
        await fixtures.submit_result(
            session, match.id, owner, ResultIn(home_score=home, away_score=away, events=events)
        )


DEMO_CUSTOMERS = [
    ("Nikos Papadopoulos", "+30 694 1112233"),
    ("Maria Georgiou", "+30 697 2223344"),
    ("Kostas Dimitriou", "+30 698 3334455"),
    ("Eleni Nikolaou", "+30 693 4445566"),
    ("Giorgos Ioannou", "+30 695 5556677"),
    ("Anna Vasileiou", "+30 699 6667788"),
]


async def seed_bookings(
    session: AsyncSession, owner: User, player: User, company: Company, fields: list[Field]
) -> None:
    """Ten weeks of past bookings and the coming week, so the owner dashboard has something to show."""
    rng = random.Random(7)  # noqa: S311 - demo data, the same on every run
    tz = ZoneInfo(company.timezone or "Europe/Athens")
    today = utcnow().astimezone(tz).date()
    now = utcnow()
    taken: set[tuple[object, datetime]] = set()
    regular = uuid4()  # one weekly team, booked by phone
    for offset in range(-70, 8):
        day = today + timedelta(days=offset)
        weekend = day.isoweekday() >= 6
        for field in fields:
            for hour in range(9, 23):
                # Evenings and weekends fill up, mornings stay quiet.
                chance = 0.75 if hour >= 18 or weekend else 0.15
                regular_slot = field is fields[0] and day.isoweekday() == 2 and hour == 20
                if not regular_slot and rng.random() > chance:
                    continue
                start = datetime.combine(day, time(hour), tz).astimezone(UTC)
                if (field.id, start) in taken:
                    continue
                taken.add((field.id, start))
                past = start < now
                weights = [6, 3, 1]  # app, phone, walk-in
                source = BookingSource.PHONE if regular_slot else rng.choices(list(BookingSource), weights)[0]
                manual = source != BookingSource.APP
                name, phone = rng.choice(DEMO_CUSTOMERS)
                if regular_slot:
                    name, phone = "Marousi Lions", "+30 691 9998877"
                online = not manual and rng.random() < 0.6
                paid = online or (past and rng.random() < 0.9)
                cancelled = not regular_slot and rng.random() < 0.06
                booking = Booking(
                    reference=_new_reference(),
                    field_id=field.id,
                    company_id=company.id,
                    user_id=None if manual else player.id,
                    created_by_id=owner.id if manual else player.id,
                    start_at=start,
                    end_at=start + timedelta(minutes=60),
                    slot_count=1,
                    source=source,
                    series_id=regular if regular_slot else None,
                    no_show=past and manual and not paid and rng.random() < 0.5,
                    status=BookingStatus.CANCELLED if cancelled else BookingStatus.CONFIRMED,
                    payment_method=PaymentMethod.ONLINE if online else PaymentMethod.ON_SITE,
                    payment_status=PaymentStatus.PAID if paid and not cancelled else PaymentStatus.UNPAID,
                    price_cents=field.base_price_cents if hour >= 17 or weekend else int(field.base_price_cents * 0.8),
                    currency=get_settings().currency,
                    customer_name="Demo Player" if not manual else name,
                    customer_phone=player.phone if not manual else phone,
                    cancelled_at=start - timedelta(days=1) if cancelled else None,
                    cancelled_by=CancelledBy.PLAYER if cancelled else None,
                )
                session.add(booking)
    await session.flush()


async def main() -> None:
    settings = get_settings()
    async with SessionFactory() as session, session.begin():
        if await session.scalar(select(User).where(User.email == "owner@demo.app")):
            print("Demo data already present")
            return
        owner = User(
            email="owner@demo.app",
            password_hash=hash_password("Demo1234"),
            email_verified_at=utcnow(),
            terms_accepted_at=utcnow(),
            terms_version=get_settings().legal_version,
            full_name="Demo Owner",
            phone="+30 210 0000000",
            role=UserRole.OWNER,
        )
        player = User(
            email="player@demo.app",
            password_hash=hash_password("Demo1234"),
            email_verified_at=utcnow(),
            terms_accepted_at=utcnow(),
            terms_version=get_settings().legal_version,
            full_name="Demo Player",
            phone="+30 690 0000000",
            role=UserRole.PLAYER,
        )
        session.add_all([owner, player])
        await session.flush()

        companies = []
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
            companies.append(company)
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
        first_fields = list(
            await session.scalars(select(Field).where(Field.company_id == companies[0].id).order_by(Field.sort_order))
        )
        await seed_bookings(session, owner, player, companies[0], first_fields)
        await seed_league(session, owner, companies[0])
    print(f"Seeded demo data. API: {settings.public_base_url}{settings.api_prefix}")
    print("  owner@demo.app / Demo1234   player@demo.app / Demo1234")


if __name__ == "__main__":
    asyncio.run(main())
