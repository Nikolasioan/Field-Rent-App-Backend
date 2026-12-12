# iOS app: server setup

The iOS app uses the same API as Android. These settings make the iOS-specific parts work. Until they
are set, everything else still works: iOS integrity proofs are let through (and logged), Universal
Links aren't offered, and shared league pages only link to Google Play.

| Setting | What it is |
|---|---|
| `APPLE_TEAM_ID` | The 10-character Team ID (Apple Developer > *Membership details*). Turns on App Attest and Universal Links. |
| `IOS_BUNDLE_ID` | Default `com.sportspot.app`. With the Team ID it forms the App ID `TEAMID.com.sportspot.app`. |
| `APP_ATTEST_ALLOW_DEVELOPMENT` | Default `false`. `true` accepts keys from Xcode (development) builds; refused in production. |
| `IOS_APP_STORE_URL` | Optional `https://apps.apple.com/app/id…`: an App Store button on shared league pages. |
| `GOOGLE_CLIENT_IDS` | Add the **iOS** OAuth client ID next to the web client ID (see below). |
| `FACEBOOK_APP_ID` | Already set for Android; also the audience of Limited Login ID tokens. |

## Push notifications

The iOS app registers with Firebase Cloud Messaging like Android and sends its FCM token to
`PUT /api/v1/me/push-devices` with `"platform": "ios"`. Pushes go through the same FCM service account
([NOTIFICATIONS_SETUP.md](NOTIFICATIONS_SETUP.md)); iOS devices get an APNs alert (title, body,
sound, `thread-id` for grouping, `apns-collapse-id` to replace an earlier one, `mutable-content`)
plus the same data keys as Android (`id`, `type`, `category`, `title`, `body`, `link`, `tag`,
`sent_at`). In the Firebase console, add the iOS app and upload an **APNs authentication key**
(*Project settings > Cloud Messaging > Apple app configuration*).

## App Attest (the iOS side of Play Integrity)

`PLAY_INTEGRITY_MODE` (`off` / `monitor` / `enforce`) applies to both platforms.

1. Once per install the app gets a challenge (`POST /api/v1/integrity/app-attest/challenge`, valid
   5 minutes, single use), has Apple attest a Secure Enclave key, and registers it
   (`POST /api/v1/integrity/app-attest/keys` with `key_id`, `attestation`, `challenge`). The API
   checks Apple's certificate chain (pinned to Apple's App Attestation root), the challenge, the App
   ID, the environment and that the key id matches the key, then stores the public key.
2. Each protected request carries `X-Integrity-Token: ios.<keyId>.<base64 assertion>`: the key's
   signature over the same request hash Android binds its token to. The API checks the signature,
   the App ID and that the signature counter went up, so a captured proof can't be replayed or
   moved onto another request.

Enable the **App Attest** capability for the App ID in the Apple Developer portal. Roll out as on
Android: `monitor` first, `enforce` once the logs show real users pass. Old devices and the
Simulator can't make proofs; with `enforce` they are refused like Android devices without Play.

## Universal Links

With `APPLE_TEAM_ID` set, `/.well-known/apple-app-site-association` lets the app open shared league
links (`/l/{id}`) directly. The app's entitlement lists `applinks:<your API host>`; Apple fetches the
file over HTTPS from that host, so it must be served without redirects.

## Sign in with Google

In Google Cloud Console, *Clients > Create client*, type **iOS**, bundle ID `com.sportspot.app`. Add
its client ID to `GOOGLE_CLIENT_IDS` (keep the web client ID for Android):
`GOOGLE_CLIENT_IDS=["123-web.apps.googleusercontent.com","123-ios.apps.googleusercontent.com"]`.
The iOS app's ID tokens have the iOS client as their audience.

## Facebook Login

Add an **iOS** platform to the Facebook app (bundle ID `com.sportspot.app`). The iOS SDK uses
*Limited Login* when the person declines tracking: the app then has an OpenID Connect ID token
instead of an access token and sends it as `id_token` to `POST /api/v1/auth/facebook` (or
`POST /api/v1/me/identities/facebook`) instead of `access_token`, exactly one of the two. The API
verifies it against Facebook's published keys (issuer `https://www.facebook.com`, audience
`FACEBOOK_APP_ID`, expiry); the Facebook user id is the same either way, so one account works from
both apps.
