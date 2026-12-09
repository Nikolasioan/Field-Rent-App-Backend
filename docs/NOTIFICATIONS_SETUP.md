# Push notifications and Play Integrity setup

Both features need keys that only the project owner can create. Until they are set everything still
works:

- **Push notifications:** every notification is still written to the in-app inbox (the bell), and
  in development each push is printed to the API log instead of being sent.
- **Play Integrity:** `PLAY_INTEGRITY_MODE=off` (the default) skips the check, and the app doesn't
  request tokens.

| Where | Setting | What it is |
|---|---|---|
| App `app/google-services.json` | (file) | Firebase config for both packages, downloaded from the Firebase console |
| App `local.properties` | `CLOUD_PROJECT_NUMBER` | The Google Cloud **project number** (digits, not the project ID) |
| Backend `.env` | `GOOGLE_SERVICE_ACCOUNT_FILE` or `GOOGLE_SERVICE_ACCOUNT_JSON` | Service account key: sends pushes and decodes integrity tokens |
| Backend `.env` | `PLAY_INTEGRITY_MODE` | `off`, `monitor` or `enforce` |
| Backend `.env` | `PLAY_INTEGRITY_CERT_DIGESTS` | Optional: SHA-256 of the app signing certificate |

`google-services.json`, `local.properties` and `.env` are ignored by git. The service account key
gives access to your Google Cloud project: **it must never go into the app or into git.**

One Google Cloud project is used for both features (a Firebase project *is* a Google Cloud project).

## 1. Firebase project and the app

1. Open the [Firebase console](https://console.firebase.google.com/) and *Create a project*. If you
   already created a Google Cloud project for Google sign-in, pick that one so everything lives in
   one place. Google Analytics is not needed.
2. *Project settings > General > Your apps > Add app > Android*, twice:
   - package `com.sportspot.app` (release builds),
   - package `com.sportspot.app.debug` (debug builds).
   No SHA-1 is needed for messaging.
3. Download `google-services.json` (after adding both apps it holds both) and save it as
   `app/google-services.json` in the Android project. Gradle reads it at build time; the app builds
   without it, just with push notifications turned off.
4. Cloud Messaging uses the **Firebase Cloud Messaging API (V1)**. It is on by default for new
   projects: check *Project settings > Cloud Messaging*. The legacy API is not used.

## 2. Service account for the API

1. *Firebase console > Project settings > Service accounts > Generate new private key*. This
   downloads a JSON key for the project's `firebase-adminsdk` account, which may send messages.
2. Put it on the server, outside the repository, readable only by the API user, and set
   `GOOGLE_SERVICE_ACCOUNT_FILE=/path/to/key.json`. On platforms that only take environment
   variables, put the whole JSON in `GOOGLE_SERVICE_ACCOUNT_JSON` instead.
3. Restart the API. The log line `Push provider: fcm` (written with the first notification)
   confirms it. Sign in on a phone that allowed notifications and book a field: the confirmation
   arrives within seconds.

If a key leaks: *Google Cloud console > IAM & Admin > Service accounts*, open the account, *Keys*,
delete the key and generate a new one.

## 3. Play Integrity

Play Integrity lets the API check that a request comes from **your genuine app, installed from
Google Play, on a genuine Android device**, not from a script or a modified app. It protects
sign-up, sign-in, password reset, booking, reviews and venue creation. Tokens are bound to the
exact request (method, path and body), so one can't be reused for another call.

1. *Google Cloud console > APIs & Services > Enable APIs and services*, search **Play Integrity
   API**, *Enable* (in the same project as above).
2. *Play Console > your app > Protected with Play > Play Integrity API > Get started > Link Cloud
   project*, and choose the same project. This needs the app to exist in Play Console; an internal
   testing release is enough.
3. Copy the **project number** (*Google Cloud console > Dashboard*, "Project number", digits only)
   into the Android project's `local.properties`:
   ```
   CLOUD_PROJECT_NUMBER=123456789012
   ```
   CI can pass it as an environment variable or Gradle property of the same name.
4. The service account from step 2 decodes tokens, because it belongs to the linked project. No
   extra role is needed.
5. Optional but recommended: pin the signing certificate. In *Play Console > Test and release >
   App integrity > App signing*, copy the **SHA-256** of the *App signing key certificate* and set
   ```
   PLAY_INTEGRITY_CERT_DIGESTS=["AB:CD:...:EF"]
   ```
   Hex with colons or base64url both work. Empty means any certificate Play recognizes for the
   package.

### Rolling it out

Integrity verdicts only pass for builds **installed from Google Play** (any track, including
internal testing). Debug builds installed from Android Studio fail the "recognized app" check.

1. Ship a release with `CLOUD_PROJECT_NUMBER` set and run the API with
   `PLAY_INTEGRITY_MODE=monitor`. Requests are never blocked; every failure is logged as
   `Play Integrity check failed` with the action and reason (`missing_token`, `app_not_recognized`,
   `device_integrity`, ...).
2. Once most users run the new version and the log shows few failures from real people, switch to
   `PLAY_INTEGRITY_MODE=enforce`. Failing requests then get `403 integrity_failed`, and the app asks
   the person to install it from Google Play.
3. If Google's servers can't be reached, requests are allowed and the outage is logged, so an
   outage never locks people out.

`PLAY_INTEGRITY_DEVICE_LABEL` defaults to `MEETS_DEVICE_INTEGRITY` (genuine, certified devices).
`MEETS_BASIC_INTEGRITY` also lets through rooted or uncertified devices.

The default quota is 10,000 token decodes per day. If the app grows past that, request more from
*Play Console > Play Integrity API settings*.

## How notifications behave

- **Right moment:** booking confirmations and cancellations go out at once. The day-before
  reminder arrives at 19:00 the evening before, in the player's time zone (not for bookings made
  that same evening), and a second one two hours before the game. The review prompt comes an hour
  after the game, at most once per venue a month, and never if you already reviewed it. Followers
  get a match-day reminder three hours before kick-off.
- **Quiet hours** (default 23:00 to 08:00 in the person's own timezone, adjustable): notifications
  wait until morning, except security alerts, cancellations and your own just-made booking.
  Low-priority messages (review prompts, replies, fixture lists, venue reviews) only go out between
  09:00 and 21:00.
- **No streams of pushes:** a venue's first new booking is pushed at once; more in the next 10
  minutes are collected into one "3 new bookings" notification (the same for cancellations, and
  for reviews within an hour). League results and match changes entered in a row are merged into
  one ("Cup: 3 new results"). Bookings that arrive overnight become one notification in the
  morning. On top of that, at most 6 pushes an hour and 3 low-priority ones a day per person;
  anything over the cap still lands in the inbox, just without a push.
- **Never wrong:** right before sending, every notification re-checks what it is about. A reminder
  for a cancelled or moved booking, a result that was cleared, a deleted review or a review prompt
  for a venue you already reviewed is dropped; scores, match times and review texts are refreshed
  to what they are now. A booking cancelled before the venue was told about it is never mentioned
  at all (no "new booking" followed by "booking cancelled"). A score fixed after followers saw it
  is announced as "Result corrected", and fixtures drawn again as "Fixtures updated".
- **Tidy on the phone:** a later notification about the same booking replaces the earlier one,
  several of one kind are grouped under a summary, and a notification read in the app's inbox
  disappears from the phone's notification shade.
- **Per-category settings** in *Profile > Notifications*, matching the Android notification
  channels. Security alerts can't be turned off. Text is in the person's language (Greek or
  English), and tapping opens the right screen.
- **Privacy:** a phone stops receiving the account's notifications as soon as it signs out, or when
  its session is revoked from another device. Inbox history is kept for 90 days.
