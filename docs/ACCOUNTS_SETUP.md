# Sign-in and email setup

SportSpot accounts can sign in with **email and password**, **Google** or **Facebook**. Email and
password works out of the box. Google, Facebook and real email delivery need keys that only the
project owner can create. Until they are set:

- the Google and Facebook buttons are hidden in the app and the endpoints answer `503`;
- in development every email (verification, reset and security codes) is printed to the API log.

| Where | Setting | What it is |
|---|---|---|
| Backend `.env` | `GOOGLE_CLIENT_IDS` | JSON list with the Google **Web** client ID, e.g. `["123-abc.apps.googleusercontent.com"]` |
| Backend `.env` | `FACEBOOK_APP_ID`, `FACEBOOK_APP_SECRET` | From the Facebook app's *Settings > Basic* |
| Backend `.env` | `EMAIL_PROVIDER`, `SMTP_*` | Your SMTP relay (see below) |
| App `local.properties` | `GOOGLE_WEB_CLIENT_ID` | The same Google **Web** client ID |
| App `local.properties` | `FACEBOOK_APP_ID`, `FACEBOOK_CLIENT_TOKEN` | From *Settings > Basic* and *Settings > Advanced* |

The app's values can also come from Gradle properties or environment variables of the same name
(useful in CI). `local.properties` and `.env` are ignored by git. The **App Secret and SMTP password
must never go into the app**.

## Google

The app uses Android Credential Manager ("Sign in with Google"). It receives a Google ID token, and
the API checks its signature against Google's public keys, the audience (`GOOGLE_CLIENT_IDS`), the
issuer and expiry. An email is only trusted when Google says it is verified.

1. Open [Google Cloud Console](https://console.cloud.google.com/), create a project (or pick one).
2. *Google Auth Platform > Branding*: set the app name, support email, logo, and the policy links
   `https://<your API host>/api/v1/legal/privacy` and `/api/v1/legal/terms`; under *Audience*
   choose **External**. While the app is in *Testing*, add your Google accounts as test users;
   publish it before going live.
3. *Clients > Create client*, type **Web application**, name it "SportSpot backend". No redirect
   URIs are needed. Copy its client ID: it goes into **both** `GOOGLE_CLIENT_IDS` (backend) and
   `GOOGLE_WEB_CLIENT_ID` (app). For the iOS app, also create an **iOS** client and add its ID to
   `GOOGLE_CLIENT_IDS` (see [IOS_SETUP.md](IOS_SETUP.md)).
4. *Clients > Create client*, type **Android**, for each build you install:
   - Debug: package `com.sportspot.app.debug`, SHA-1 of the debug keystore
     (`keytool -list -v -keystore ~/.android/debug.keystore -alias androiddebugkey -storepass android -keypass android`,
     or `./gradlew signingReport`).
   - Release: package `com.sportspot.app`, SHA-1 of your release key. If Google Play signs the app,
     use the *App signing key certificate* SHA-1 from Play Console (*Test and release > App integrity*).
   The Android clients are never entered anywhere; Google uses them to recognise the app.
5. Restart the API and rebuild the app.

## Facebook

The app uses the Facebook Login SDK. It receives a user access token, and the API asks Facebook
(`debug_token` with the app token) whether it was issued **for this app** and is valid, then reads
the profile with `appsecret_proof`. Facebook sign-in needs the user's email; accounts without one
are refused with a clear message. If the email already belongs to a SportSpot account, the user
must sign in as usual and connect Facebook from *Profile > Sign-in & security* (Google links
automatically, because Google verifies emails).

1. Go to [Meta for Developers](https://developers.facebook.com/apps/), *Create app*, use case
   **Authenticate and request data from users with Facebook Login**.
2. *Use cases > Facebook Login > Customize*: add the **email** permission (public_profile is
   included).
3. *App settings > Basic*: copy **App ID** and **App Secret**; fill in the privacy policy URL
   (`https://<your API host>/api/v1/legal/privacy`), terms URL (`/api/v1/legal/terms`), app icon and category (required to go live). Add an **Android** platform:
   - Package name `com.sportspot.app`, class name `com.sportspot.app.MainActivity`.
   - Key hashes for every signing key you use (debug and release / Play app signing):
     `keytool -exportcert -alias androiddebugkey -keystore ~/.android/debug.keystore -storepass android | openssl sha1 -binary | openssl base64`
     (for Play app signing, convert the SHA-1 shown in Play Console to base64).
4. *App settings > Advanced*: copy the **Client token**.
5. Put `FACEBOOK_APP_ID` and `FACEBOOK_APP_SECRET` in the backend `.env`, and `FACEBOOK_APP_ID` and
   `FACEBOOK_CLIENT_TOKEN` in the app's `local.properties`.
6. While the app is in development mode only people with a role on it (admins, developers,
   testers) can sign in. Switch it to **Live** after the business verification Meta asks for.
7. Facebook requires a data-deletion URL or callback. Account deletion is available in the app
   (*Profile > Delete account*); link a page explaining that in *Settings > Basic > Data deletion*.

The iOS app may send a Limited Login `id_token` instead of an access token; see
[IOS_SETUP.md](IOS_SETUP.md).

`FACEBOOK_GRAPH_VERSION` (default `v24.0`) only needs changing when Meta retires that version.

## Email

Emails are sent after the database transaction commits, in English or Greek (from the app's
language). They contain 6-digit codes, never links, and a code never appears in the subject.

| Email | When |
|---|---|
| Confirm your email | Registration, or "send a new code" |
| Password reset code | Forgot password |
| Confirm new email | Change email (sent to the **new** address) |
| Account deletion code | Deleting an account that has no password |
| Security notice | Password changed or added, email changed (sent to the old address), Google or Facebook connected or disconnected, account deleted |

Any SMTP relay works. Set `EMAIL_PROVIDER=smtp` (the API refuses to start in production with the
console provider) and:

```env
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_USERNAME=...
SMTP_PASSWORD=...
SMTP_STARTTLS=true     # port 587
SMTP_SSL=false         # or SMTP_SSL=true, SMTP_STARTTLS=false for port 465
SMTP_FROM=SportSpot <no-reply@yourdomain.com>
```

Examples: Amazon SES (`email-smtp.<region>.amazonaws.com`, SMTP credentials from the SES console),
Brevo (`smtp-relay.brevo.com`), Mailgun (`smtp.mailgun.org`), Postmark (`smtp.postmarkapp.com`).
Verify your sending domain with the provider and publish its SPF, DKIM and DMARC records so codes
don't land in spam.

## Limits and expiry

| Setting | Default |
|---|---|
| `EMAIL_VERIFICATION_TTL_MINUTES` | 1440 (verification codes last a day) |
| `EMAIL_CODE_TTL_MINUTES` | 30 (reset, email change and deletion codes) |
| `EMAIL_CODE_RESEND_SECONDS` | 60 between two codes of the same kind |

Codes are stored hashed, are single-use and lock after 5 wrong attempts. Sign-in, registration,
social sign-in, code requests and code checks are rate limited per IP and per account.

## Terms of Service and Privacy Policy

`GET /api/v1/legal/terms` and `GET /api/v1/legal/privacy` serve both texts as simple web pages in English
or Greek (`?lang=el`, or the browser's language). They are **drafts**: replace the bracketed placeholders
(company name, address, contact emails) in `app/modules/legal/documents.py` and have a lawyer review them
before launch. New accounts must accept the terms (the app says so on the sign-up page and under the
Google and Facebook buttons); each account stores when it accepted and which version (`LEGAL_VERSION`).
Bump `LEGAL_VERSION` whenever the texts change.
