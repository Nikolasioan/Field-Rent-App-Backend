# Admin console

The admin console is a separate web app ([Field-Rent-App-Admin-Web-Page](https://github.com/Nikolasioan/Field-Rent-App-Admin-Web-Page))
for the SportSpot team: support, moderation, refunds and platform numbers. It talks to this API under
`/api/v1/admin`, through a reverse proxy on its own origin (for example `https://admin.sportspot.app`
serves the console and forwards `/api/` here), so the API never needs CORS.

## Setting it up

1. Set in the API's environment:

   | Variable | |
   |---|---|
   | `ADMIN_ORIGIN` | Where the console is served, e.g. `https://admin.sportspot.app`. Unsafe requests must come from it and invitation links point to it. |
   | `ADMIN_SECRET_KEY` | A random value (`python -c "import secrets; print(secrets.token_urlsafe(48))"`), different from `JWT_SECRET`. Encrypts the authenticator secrets. Required in production; don't change it later, or every admin must set up their authenticator again. |
   | `ADMIN_IP_ALLOWLIST` | Optional JSON list of addresses or CIDR ranges (office, VPN). Everyone else gets `404` from every admin route. |
   | `ADMIN_SESSION_IDLE_MINUTES`, `ADMIN_SESSION_MAX_HOURS`, `ADMIN_STEP_UP_MINUTES` | 30, 12 and 5 by default. |
   | `ADMIN_ENABLED` | `false` turns the whole admin API off (`404`). |

   The proxy in front of the API must pass the real client address (uvicorn runs with
   `--proxy-headers`; set `FORWARDED_ALLOW_IPS` to the proxy's address) for the allowlist, rate limits and
   the audit log to see real addresses.

2. Create the first super admin on the server:

   ```bash
   docker compose exec api python -m scripts.create_admin --email you@example.com --name "Your Name"
   ```

   It prints a one-time setup link (valid 72 hours). Open it, choose a password (12+ characters) and scan
   the QR code with an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password, Authy).
   Keep the ten recovery codes somewhere safe. Invite everyone else from the console (Admins page).

## Roles

| | Super admin | Support | Read-only |
|---|:-:|:-:|:-:|
| Dashboard, users, venues, bookings, payments, reviews, leagues | ✓ | ✓ | ✓ |
| Audit log | ✓ | ✓ | |
| Suspend / reinstate users and venues, sign users out, mark venues checked | ✓ | ✓ | |
| Cancel bookings, refund card payments | ✓ | ✓ | |
| Remove reviews, owner replies and leagues | ✓ | ✓ | |
| Invite admins, change roles, deactivate, reset someone's sign-in | ✓ | | |

## Security model

- **Separate identities.** Admins are not app users: their own table, their own sign-in, cookie sessions that
  the app API never accepts, and app tokens never work on admin routes. The app's old `admin` role grants
  nothing any more (the migration turns such accounts into plain owners).
- **Two-step sign-in.** Password (Argon2id), then a 6-digit authenticator code (RFC 6238) or a one-time
  recovery code. Codes are single use. The second step must come from the same address within 5 minutes.
  Unknown emails, wrong passwords, unfinished and locked accounts all get the same answer in the same time.
- **Lockout and rate limits.** 5 wrong passwords or codes in a row lock the account for 15 minutes and end
  its sessions; sign-in, codes and setup are rate limited per address.
- **Sessions.** A random token in an `HttpOnly`, `SameSite=Strict` cookie (`Secure` and `__Host-` prefixed
  over HTTPS); only its hash is stored. 30 minutes idle and 12 hours at most. Admins can see and end their
  sessions; password changes end the others; role changes, deactivation and sign-in resets end all of them.
- **CSRF.** Unsafe requests need the session's CSRF token (an HMAC of the session token) in `X-CSRF-Token`, an
  `Origin` equal to `ADMIN_ORIGIN` when the browser sends one, and `Sec-Fetch-Site: same-origin`.
- **Step-up.** Suspensions, cancellations, refunds, removing leagues, new recovery codes and every change to
  admins need an authenticator code entered in the last 5 minutes.
- **Secrets at rest.** Authenticator secrets are encrypted with AES-256-GCM (key derived from
  `ADMIN_SECRET_KEY`, bound to the account id); recovery codes, setup links and session tokens are stored as
  hashes. Setup links carry their token in the URL fragment, so it never reaches server logs.
- **Audit log.** Every action and every sign-in event (successful or not): who, what, which target, the reason,
  before/after values (a removed review's text, a refund's amounts), address, browser and request id. Actions
  are written in the same transaction as the change. The table is append-only: a database trigger refuses
  `UPDATE` and `DELETE`. For tamper evidence against the database owner too, also ship the table to separate
  storage.
- **Input.** Like the rest of the API: unknown fields and query parameters are refused, every list is paged,
  search text is escaped, IDs are UUIDs.

## What admin actions do

- **Suspend a user**: they can't sign in, every token and push device stops at once, they get an email with the
  reason (optional). Bookings, reviews and venues stay; suspend a venue separately if needed. Signing in with
  the right password then says the account is suspended.
- **Suspend a venue**: hidden from players and not bookable; the owner sees it as suspended and can't show it
  again. Optionally cancel and refund its upcoming bookings (players and the venue are emailed). Reinstating can
  show it again at once or leave that to the owner.
- **Cancel a booking**: cancelled "by SportSpot", card payments refunded in full, both sides told.
- **Refund**: all or part of what is left of a card payment (Stripe, reversing the venue's transfer). The
  booking itself stays; cancel it to free the slot.
- **Remove a review or a reply**: the venue's rating is recalculated, the author (or owner) is emailed, and the
  removed text is kept in the audit log.
- **Remove a league**: deleted with its teams and matches; its coordinators are emailed.

## Growth statistics

`GET /api/v1/admin/growth?days=7..366` powers the console's Growth page. Days are calendar days in
Europe/Athens.

| Number | Meaning |
| --- | --- |
| Today / yesterday | Sign-ups, active users, returning users (active, signed up on an earlier day), confirmed bookings and their value, people who booked for the first time. |
| Daily / weekly / monthly active users | Distinct people who used the app today, in the last 7 and the last 30 days. |
| Stickiness | Average daily active users over 30 days ÷ monthly active users. |
| New vs returning per day | Sign-ups that day, and people who came back that day. |
| First-week activation | Of the players who signed up in the period and have had 7 days since, the share who booked within those 7 days. |
| Sign-up methods | Email, Google or Facebook, for accounts created in the period. |
| Retention | For each of the last 8 sign-up weeks (Monday to Sunday), the share of those people who used the app in each later week. |
| Repeat bookers | People with 2+ confirmed app bookings in the period, and those who had also booked before it. |
| Cancellations and no-shows | Who cancelled (player, venue, SportSpot), and no-shows among bookings that have started. |
| Busiest hours | Confirmed bookings by weekday and start hour. |
| Cities | Live venues, bookings and booked value per city. |

**How "active" is measured.** Every signed-in request marks the person active for the day
(`app/modules/users/activity.py`). It writes at most once per person per day, and stores only the
day (`user_activity_days`), never what they did. Rows go when the account is deleted. The migration
fills in past days from account creation, last sign-in and session refreshes still on record.
