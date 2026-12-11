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
- Explore venues: search, sport filter, sort by distance, rating or price, favorites.
- "Near me" shows only venues within a radius the person picks (2, 5, 10, 25 or 50 km, 10 km by
  default), closest first, with a one-tap "widen the search" when nothing is close.
- A personal "Recommended" order that learns from each person's own activity: the sports they book
  and follow, venues they book, favourite, rate well or open, the days, hours and prices they usually
  book and the area they play in. Each card says why ("You played here", "Because you play padel",
  "Open at your usual times", "Near you"). New accounts and guests get a quality, popularity and
  distance ranking, and personal factors fade in as history grows. Badly rated venues sink. People can
  turn it off in their profile, which also erases the browsing history it kept (page views, 180 days).
- Venue page: photos, fields (surface, indoor or outdoor, floodlights, players per side), amenities,
  cancellation policy, contact (call, email, website, directions) and Google-style ratings.
- Pick a day and time on a 3-week calendar, book one or more consecutive slots, pay by card in the
  app (Stripe) or pay at the venue. Times always show in the venue's timezone.
- My bookings (upcoming, past, cancelled), booking details with the venue's contact, self-service
  cancellation within the venue's policy (card payments are refunded automatically).
- One review per venue after playing there; edit or delete it. Venues can reply publicly.
- Deals and discount codes: a "Deal" badge on venue cards, a "Deals near you" row, crossed-out prices
  on the slots a deal covers, and a "Have a code?" box at checkout with the discount shown before
  paying. At most one notification a week per venue about a new deal (players who play that sport
  nearby or saved the venue), with its own switch in the notification settings.
- Profile and edit details. English and Greek.

**Accounts** (players and owners)
- Sign in with email and password, Google or Facebook. Emails are confirmed with a 6-digit code;
  booking, reviewing, adding venues and creating leagues need a confirmed email.
- Forgot password by emailed code, change or add a password, change email (confirmed on the new
  address), connect or disconnect Google and Facebook, see signed-in devices and sign them out,
  delete the account. Security emails for every sensitive change. See
  [docs/ACCOUNTS_SETUP.md](docs/ACCOUNTS_SETUP.md) for the keys to create.

**Notifications**
- Push notifications for the moments that matter: booking confirmed or cancelled, reminders the day
  before and two hours before a game, a review prompt after playing, replies to your reviews; for
  venues new bookings, cancellations, new reviews and payouts ready; for followed leagues and teams
  new fixtures, match changes, results and match-day reminders; leagues: invitations, join requests
  and their answers, being removed from a league or losing a coordinator role, and (for main
  coordinators, grouped) people becoming coordinators, stepping down or leaving; new sign-ins and
  security changes. Members leaving or declining an invitation stay silent.
- Professional delivery rules: quiet hours in the person's timezone, hourly and daily caps,
  low-priority messages only in the daytime, bursts merged into one ("3 new results"), duplicates
  suppressed, reminders withdrawn when a booking is cancelled, stale messages dropped.
- An inbox with unread count, per-category settings matching the Android channels, Greek and English
  text, and deep links to the right screen. See
  [docs/NOTIFICATIONS_SETUP.md](docs/NOTIFICATIONS_SETUP.md) for the Firebase keys.

**Venue owners**
- Several venues per owner, each with any number of fields of any sport.
- Dashboard, "Today": today's bookings, revenue, how full the fields are and free slots left,
  money still to collect (played, pay-at-venue bookings not marked paid, with a one-tap list),
  reviews waiting for a reply, plus alerts (venue hidden, no fields yet, payouts not set up).
- Dashboard, "Insights", for a week, month, quarter or year (browse back in time), the whole venue or
  one field, each number compared with the same stretch of the previous period: revenue, bookings,
  occupancy, average booking, cancellation and no-show rates; revenue over time (with what's already
  booked ahead); a busiest days and hours heatmap; how people book (app, phone, walk-in); how they
  paid (in the app, at the venue, still to collect, lost to no-shows); fields ranked; new and
  returning customers and the regulars; ratings and the latest reviews. Only the owner sees them.
- A Monday-morning summary notification of last week (only for venues that had bookings).
- Opening hours per field: weekly rules (days, from–to, slot length, start-time step for overlapping
  slots, price per window for peak times, valid from/until dates, labels, pause), special dates
  (closed all day or custom hours) and "copy hours to other fields". A week overview shows it at a glance.
- Bookings calendar per day and field, booking details with the customer's contact, internal notes,
  mark paid or unpaid, mark a no-show, cancel with a reason (the customer gets an email).
- Phone and walk-in bookings: pick a past customer by name or phone (with their no-shows shown), an
  agreed price, an optional email confirmation, and "every week" for regular teams (up to 26 weeks,
  with a preview of which weeks are free; cancel one week or the rest of the series). They block the
  slot for players at once, and count in the dashboard as paid at the venue.
- Venue editor (logo, cover, details, contact, address and map coordinates, amenities, cancellation
  window, payment methods, visibility) and field editor (photos, sport, surface, price, visibility).
- Card payouts through Stripe Connect (Express onboarding opened from the app).
- Promotions: automatic deals ("20% off weekdays 14:00–17:00 on Padel Court 1") and discount codes
  ("SUMMER10", a percentage or an amount), with dates, days and hours, chosen fields, total uses,
  once per player, first booking only and a minimum length. Pause, change or end at any time:
  bookings already made keep their price.
- Promotion results: bookings, money brought in and discount given; for deals, the deal's hours while
  it ran against the same hours just before (how full, bookings, revenue, extra revenue after the
  discount) with the other hours as a season check; new customers it brought and how many came back
  later at full price; and a plain verdict (paying off, not paying off, bringing new people, mostly
  regulars, too early to tell).

**Leagues** (any account can organize; a venue can host its own leagues on its fields)
- Football, basketball, volleyball, tennis and padel, each with its own correct scoring rules.
- Formats: round robin (single or home and away), knockout bracket (byes for the top seeds), groups
  then knockout (snake-drafted groups, bracket drawn from the tables keeping group mates apart) and
  custom (every match added by hand, league or knockout).
- Teams (seed, colors, captain) and players (number, position). Fixtures get dates from a start day,
  days between rounds and a kick-off time in the league's time zone; matches can be moved, linked to a
  field of the hosting venue, postponed or cancelled.
- Results: football goals, penalties, own goals, assists, yellow and red cards and penalty shoot-outs in
  drawn knockout matches; basketball quarters (or halves) plus overtime and box scores; volleyball sets
  (25 with two clear, tie-break to 15) and player points, aces and blocks; tennis and padel sets
  (6-4, 7-5, 7-6, short sets, super tie-break). Walkovers use each sport's official score.
- Tables with each sport's points and tie-breakers (football 3/1/0; basketball 2/1, 0 for a forfeit;
  volleyball 3/3/2/1/0 by sets; set and game differences for racket sports), recent form and the
  places that qualify from each group.
- Leaderboards (goals, assists, cards; points, rebounds, assists, steals, blocks per game; volleyball
  points, aces, blocks) and football suspensions from red cards and accumulated yellows.
- Joining. Public leagues can take join requests: anyone signs up their team (name, colours, players,
  a phone and a note) and the organizer approves or declines each one, with an optional reason. The
  switch can change at any time; requests stop by themselves once the fixtures are drawn or the league
  is full. An approved team is created with its players and its manager keeps the roster up to date.
  Private leagues are visible only to the organizer and members. Members join by an email invitation or
  the league's 8-letter invite code (which the organizer can renew or turn off), find the league under
  My leagues, can leave at any time, and the organizer can remove them at any time.
- Coordinators. Whoever creates a league is its main coordinator. Main coordinators can invite more
  main coordinators or regular coordinators, remove regular coordinators at any time, and are the only
  ones who can edit or delete the league. Regular coordinators run the day to day (results, fixtures,
  teams, members) and can step down at any time. A main coordinator can only step down, or delete
  their account, once someone else is main too; if an account disappears another way, the
  longest-serving coordinator is invited to take over.

**Admin console** (separate web app: [Field-Rent-App-Admin-Web-Page](https://github.com/Nikolasioan/Field-Rent-App-Admin-Web-Page))
- Its own admin accounts with two-step sign-in (password + authenticator app, recovery codes), short cookie
  sessions, lockout, an optional IP allowlist and a fresh code for sensitive actions. Roles: super admin,
  support, read-only.
- Dashboard of platform numbers; users (suspend, reinstate, sign out everywhere); venues (a "to check" queue,
  suspend with optional cancel-and-refund, reinstate); bookings and payments (cancel, full or partial refunds);
  review and reply removal; leagues (remove); admins (invite, roles, deactivate, reset sign-in).
- An append-only audit log of every admin action and sign-in. See [docs/ADMIN_CONSOLE.md](docs/ADMIN_CONSOLE.md).

## Repository layout

```
                     FastAPI service
  app/core/                  config, database, security, rate limiting, middleware, email, errors
  app/db/                    declarative base, naming conventions, model registry
  app/modules/<feature>/     models.py · schemas.py · service.py · router.py per feature
  app/modules/admin/         admin console API: security/, auth/, account/, team/, dashboard/, users/,
                             venues/, bookings/, reviews/, leagues/, audit_log/ (one folder per area)
                             (auth, users, companies, fields, availability, bookings, payments,
                             reviews, favorites, leagues)
  app/modules/leagues/rules/ one rules class per sport: result validation, table points, tie-breakers
  app/modules/leagues/       scheduling.py (fixture formats), standings.py, statistics.py
  alembic/                   migrations
  scripts/seed.py            demo data
  scripts/create_admin.py    the first admin console account (prints a one-time setup link)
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

Emails (verification and reset codes) are printed to the API log until SMTP is configured. Google and
Facebook sign-in stay hidden until their keys are set: see [docs/ACCOUNTS_SETUP.md](docs/ACCOUNTS_SETUP.md).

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
Optional keys for Google and Facebook sign-in go in `local.properties` (see [docs/ACCOUNTS_SETUP.md](docs/ACCOUNTS_SETUP.md)).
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
- **Promotions**: the price is always worked out on the server from the venue's slot prices and
  promotions; the app sends only the slots and, optionally, a code. Codes are checked for dates,
  pause, total and per-player uses and first-booking rules, and their uses are counted from live
  bookings under a row lock, so the last use can't be taken twice and a cancellation gives it back.
  After 10 wrong codes in an hour (per account and per IP) no code is looked at until the hour is
  over, so a right guess is indistinguishable from a wrong one.
- **No double bookings**: a PostgreSQL exclusion constraint on (field, time range) plus a row lock
  per field make overlapping bookings impossible, even under concurrent requests (tested).
- **Authorization**: every owner endpoint loads resources through the owner (`404` for anything that
  isn't yours, so IDs can't be probed); players only see their own bookings.
- **Auth**: Argon2id password hashing; short-lived JWT access tokens (algorithm pinned, issuer and
  audience checked); opaque refresh tokens stored hashed, rotated on every use, with reuse
  detection that revokes the whole session family. Access tokens carry their session, so signing a
  device out takes effect immediately. Password change and reset revoke every other session.
  Email codes are stored as HMACs, single-use, expire, and lock after 5 wrong attempts. Login and
  reset responses never reveal whether an email is registered.
- **Social sign-in**: Google ID tokens are verified locally against Google's published keys
  (signature, audience, issuer, expiry, verified email). Facebook tokens are checked with Facebook's
  `debug_token` (issued for this app, valid, same user) and read with `appsecret_proof`. A Google
  sign-in on an unconfirmed email account takes it over only after wiping its password and sessions,
  so nobody can pre-register someone else's address; Facebook never links automatically.
- **Abuse limits**: Redis rate limits per IP and per account on login, registration, social sign-in, codes, reset, booking
  and reviews; caps on pending and upcoming bookings per player; idempotency keys on booking creation.
- **Leagues**: only coordinators can change a league's teams, players or results (`404` for anyone
  else; a team's manager may change only its players), and only main coordinators can change the
  league itself, delete it or manage coordinators (`403` for regular coordinators). Private leagues, their tables, matches and teams
  answer `404` to everyone but coordinators and members, on every endpoint; turning a league private
  or removing a member also stops their notifications. Invitations never reveal whether an email has an
  account, are only shown to a confirmed address, and invite codes are rate limited against guessing;
  results are validated against the sport's rules and the teams' own rosters, so nobody can
  post impossible scores or stats for players of another team. Captains' phone numbers are shown to
  coordinators only.
- **Play Integrity**: sign-up, sign-in, password reset, booking, reviews and venue creation can
  require a Play Integrity token bound to the exact request (method, path, body hash), proving the
  call comes from the genuine app from Google Play on a genuine device. Tokens are single-use and
  must be under 2 minutes old; `monitor` mode logs failures before `enforce` rejects them.
- **Notifications**: push devices are tied to their sign-in session, so a signed-out or revoked
  device stops receiving the account's notifications; tapping a notification only opens screens
  through a non-exported activity, so other apps can't inject links; settings and inbox are
  per-account (`404` for anyone else's notification).
- **Payments**: Stripe webhooks are signature-verified and processed exactly once; card data never
  touches the API (PaymentSheet talks to Stripe directly).
- **Uploads**: size-limited, decoded and re-encoded with Pillow (strips metadata and anything that
  isn't an image), stored under random names.
- **HTTP hardening**: strict security headers, request body size limit, trusted hosts, no CORS (the
  only client is the native app), API docs disabled in production, uniform error format without
  stack traces, non-root Docker image.
- **Admin console**: separate admin accounts and cookie sessions, two-step sign-in, lockout, CSRF and origin
  checks, step-up codes for sensitive actions, optional IP allowlist, append-only audit log. App tokens never
  reach admin routes. See [docs/ADMIN_CONSOLE.md](docs/ADMIN_CONSOLE.md).
- **App**: tokens encrypted with an Android Keystore AES-GCM key, HTTPS only in release builds,
  no cleartext traffic, backups exclude the session, R8 minification for release.

