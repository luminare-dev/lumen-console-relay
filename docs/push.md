# Push transports

The relay supports two ways to reach a phone. A relay can offer both; each device picks one in
the app.

## ntfy (no Expo account)

At pairing the relay makes a random topic such as `lumenrelay_9f2c…` (24 random characters
after the prefix) and tells the app. The relay publishes to `NTFY_URL` with `NTFY_TOKEN`; you subscribe to
the same topic in the ntfy app on the phone. A tap on the notification opens the deep link, which
opens the server in Lumen Console.

On a private ntfy server (`auth-default-access: deny-all`):

```bash
# a publisher account for the relay, write-only to the prefix
ntfy user add lumen-relay
ntfy access lumen-relay 'lumenrelay_*' write-only
ntfy token add lumen-relay           # -> NTFY_TOKEN
# the phone's read-only account
ntfy access phone 'lumenrelay_*' read-only
```

In the ntfy app, add the server and log in with the phone account, then subscribe to the topic
the Lumen Console app shows (it also offers an "Open in ntfy" link). iOS: a self-hosted ntfy
server needs `upstream-base-url: "https://ntfy.sh"` in its `server.yml` for instant delivery
(ntfy's own documentation explains why); only a message id and the topic hash go upstream.

## Expo push

For builds of Lumen Console with an EAS project, the app registers an Expo push token. The relay
posts to Expo's push API (`https://exp.host/--/api/v2/push/send`), which hands the message to
FCM (Android) or APNs (iOS).

What is needed once, in the Expo account that builds the app:

1. An EAS project for the app (`eas init`); its project id goes into `app.json`
   (`extra.eas.projectId`), so `getExpoPushTokenAsync` works.
2. Push credentials: an FCM V1 service account key for Android and an APNs key for iOS
   (`eas credentials`).
3. Optional: "enhanced push security" for the project, then an access token
   (expo.dev → Account settings → Access tokens) as `EXPO_ACCESS_TOKEN` on the relay.

Without these, register the phone with ntfy instead. `EXPO_ENABLED=false` hides the Expo option.

The relay reads the push ticket of each message. `DeviceNotRegistered` disables the device until
the app sends a new token. Push receipts (the second, delayed answer from FCM/APNs) are not
fetched; a failure there shows up as a missing notification and in the Expo dashboard.

## Test

`POST /v1/device/test` (the app's "Send test push") or `lumen-relay device test ID` sends one
message to a device. `lumen-relay status` lists the last pushes with the transport's answer.
