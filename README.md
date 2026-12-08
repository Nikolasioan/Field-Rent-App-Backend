# SportSpot · Backend

The FastAPI service. The Android app lives in [Field-Rent-App-Android](https://github.com/Nikolasioan/Field-Rent-App-Android).

Book football, basketball, tennis, padel and volleyball fields from your phone, and let venues
manage their fields, opening hours and bookings in the same app.

| | |
|---|---|
| **Backend** | FastAPI · SQLAlchemy 2 (async) · PostgreSQL · Redis · Alembic · Stripe Connect |
| **Android** | Kotlin · Jetpack Compose (Material 3) · Hilt · Retrofit + kotlinx.serialization · Coil · Stripe PaymentSheet |

## What it does

**Players** (guests can browse without an account)
- Explore venues: search, sport filter, "near me", sort by distance, rating or price, favorites.
- Venue page: photos, fields (surface, indoor or outdoor, floodlights, players per side), amenities,
  cancellation policy, contact (call, email, website, directions) and Google-style ratings.
- Pick a day and time on a 3-week calendar, book one or more consecutive slots, pay by card in the
  app (Stripe) or pay at the venue. Times always show in the venue's timezone.
- My bookings (upcoming, past, cancelled), booking details with the venue's contact, self-service
  cancellation within the venue's policy (card payments are refunded automatically).
- One review per venue after playing there; edit or delete it. Venues can reply publicly.
- Profile, edit details, change password (signs out every device), delete account. English and Greek.

**Venue owners**
- Several venues per owner, each with any number of fields of any sport.
- Dashboard: today's bookings, next 7 days, revenue and bookings this month, occupancy,
  rating and cancellations, plus alerts (venue hidden, no fields yet, payouts not set up).
- Opening hours per field: weekly rules (days, from–to, slot length, start-time step for overlapping
  slots, price per window for peak times, valid from/until dates, labels, pause), special dates
  (closed all day or custom hours) and "copy hours to other fields". A week overview shows it at a glance.
- Bookings calendar per day and field, walk-in or phone bookings, booking details with the customer's
  contact, internal notes, mark paid or unpaid, cancel with a reason (the customer gets an email).
- Venue editor (logo, cover, details, contact, address and map coordinates, amenities, cancellation
  window, payment methods, visibility) and field editor (photos, sport, surface, price, visibility).
- Card payouts through Stripe Connect (Express onboarding opened from the app).

## Repository layout

```
                     FastAPI service
  app/core/                  config, database, security, rate limiting, middleware, email, errors
  app/db/                    declarative base, naming conventions, model registry
  app/modules/<feature>/     models.py · schemas.py · service.py · router.py per feature
                             (auth, users, companies, fields, availability, bookings, payments,
                             reviews, favorites)
  alembic/                   migrations
  scripts/seed.py            demo data
  tests/                     pytest suite (real PostgreSQL)
android/
  app/src/main/java/com/sportspot/app/
    core/model               API models
    core/network             Retrofit APIs, auth interceptor, token refresh, error mapping
    core/session             encrypted token storage (Android Keystore) and session state
    core/data                repositories
    core/designsystem        theme, typography and every reusable component, one folder each
    core/navigation          type-safe routes
    feature/<feature>/       one folder per screen: Screen + ViewModel + components/
    navigation/              app shell, bottom bars and navigation graphs per role
  app/src/main/res/values*/  English and Greek strings
.github/workflows/ci.yml     backend checks and tests, Android build, lint and unit tests
```

## Running locally

### Backend

```bash
cp .env.example .env       # fill in JWT_SECRET, and Stripe test keys if you want card payments
docker compose up --build                  # API on http://localhost:8000
docker compose exec api python -m scripts.seed   # demo data
```

Demo accounts (password `Demo1234`): `player@demo.app` and `owner@demo.app`.

Interactive API docs are at http://localhost:8000/docs in development (disabled in production).

Without Docker: Python 3.12+, PostgreSQL 16 and (optionally) Redis, then

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
alembic upgrade head
uvicorn app.main:app --reload
```

Checks: `ruff check . && ruff format --check . && mypy app && pytest`.

### Android

Open `android/` in Android Studio (or run `./gradlew assembleDebug`). JDK 17, compile SDK 36, min SDK 26.
The debug build talks to `http://10.0.2.2:8000/api/v1/`, which is your machine as seen from the emulator.
On a real device, change `API_BASE_URL` for the debug build type in `app/build.gradle.kts` and allow
that host in `app/src/debug/res/xml/network_security_config.xml`.

Release builds only talk HTTPS to `https://api.sportspot.app/api/v1/` (change it to your domain).
To sign a release, create `android/keystore.properties` (ignored by git) with
`storeFile`, `storePassword`, `keyAlias` and `keyPassword`.

## Stripe setup

1. Create a Stripe account and copy the **test** keys into `.env`
   (`STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`). Enable **Connect** (Express accounts).
2. Forward webhooks while developing:
   `stripe listen --forward-to localhost:8000/api/v1/payments/stripe/webhook`
   and put the printed signing secret into `STRIPE_WEBHOOK_SECRET`.
   In production, add the endpoint in the Stripe dashboard with the events
   `payment_intent.succeeded`, `payment_intent.payment_failed`, `payment_intent.canceled`
   and `account.updated`.
3. `PLATFORM_FEE_PERCENT` sets your commission on card payments (0 by default).
4. In the app, an owner turns on card payments in the venue editor and taps
   "Set up payouts with Stripe". Players only see "Pay now by card" once Stripe reports the
   account can accept charges.

Card bookings hold the slot for 15 minutes while the player pays; a background job releases unpaid
holds. Bookings become confirmed only from Stripe's signed webhook, never from the app. A payment
that arrives after its hold expired is confirmed if the slot is still free and refunded otherwise.

## Security

The API assumes every request may be hand-crafted (curl, scripts), not sent by the app.

- **Server-side authority**: prices, totals, statuses and availability are computed on the server.
  Request bodies reject unknown fields (`extra="forbid"`), so a client cannot set `price_cents`,
  `status`, `role` and the like. Only slots generated by the venue's schedule can be booked.
- **No double bookings**: a PostgreSQL exclusion constraint on (field, time range) plus a row lock
  per field make overlapping bookings impossible, even under concurrent requests (tested).
- **Authorization**: every owner endpoint loads resources through the owner (`404` for anything that
  isn't yours, so IDs can't be probed); players only see their own bookings.
- **Auth**: Argon2id password hashing; short-lived JWT access tokens (algorithm pinned, issuer and
  audience checked); opaque refresh tokens stored hashed, rotated on every use, with reuse
  detection that revokes the whole session family; password change and reset revoke all sessions.
  Reset codes are single-use, expire, and lock after a few wrong attempts. Login and reset responses
  never reveal whether an email is registered.
- **Abuse limits**: Redis rate limits per IP and per account on login, registration, reset, booking
  and reviews; caps on pending and upcoming bookings per player; idempotency keys on booking creation.
- **Payments**: Stripe webhooks are signature-verified and processed exactly once; card data never
  touches the API (PaymentSheet talks to Stripe directly).
- **Uploads**: size-limited, decoded and re-encoded with Pillow (strips metadata and anything that
  isn't an image), stored under random names.
- **HTTP hardening**: strict security headers, request body size limit, trusted hosts, no CORS (the
  only client is the native app), API docs disabled in production, uniform error format without
  stack traces, non-root Docker image.
- **App**: tokens encrypted with an Android Keystore AES-GCM key, HTTPS only in release builds,
  no cleartext traffic, backups exclude the session, R8 minification for release.

## Possible next steps

- Push notifications (Firebase Cloud Messaging) for booking reminders and venue alerts.
- Play Integrity API attestation if you want to restrict the API to genuine installs of the app.
- An admin web console for support and moderation.
