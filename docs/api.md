# Device API

JSON over HTTPS (TLS at the reverse proxy). Requests with a body send
`Content-Type: application/json` and at most 16 KiB. Errors answer
`{"error": "<code>", "detail": "<text>"}`. Device calls send `Authorization: Bearer <device token>`.
Every answer has `Cache-Control: no-store`.

| Method and path | Auth | What |
|---|---|---|
| `GET /healthz` | none | `{"ok": true}` (container health check) |
| `GET /v1/info` | none | name, version, transports, ntfy server and topic prefix, events, poll interval |
| `POST /v1/devices` | pairing code | register a device; answers the device token once |
| `GET /v1/device` | device | the device, its panels with subscribed events, last poll and error |
| `PUT /v1/device` | device | change push address, language, label or subscriptions |
| `DELETE /v1/device` | device | unregister (204) |
| `POST /v1/device/test` | device | send a test push (3 per 10 minutes) |
| `GET /v1/device/alerts` | device | open alerts of the subscribed panels, with the text in the device's language |

## Register

```http
POST /v1/devices
{"pairing": "K7QM-XW3D-PA9T", "transport": "expo", "address": "ExponentPushToken[…]",
 "platform": "ios", "language": "de", "label": "Phone"}
```

- `pairing`: a code from `lumen-relay pair` (case and dashes do not matter) or the
  `RELAY_REGISTRATION_SECRET`.
- `transport`: `expo` (address: an Expo push token) or `ntfy` (address: a topic that starts
  with the relay's `ntfy.prefix` and has 16 to 64 more letters, digits, `-` or `_`; leave it
  empty and the relay makes a random topic, answered as `device.ntfyTopic`).
- `language`: `en` or `de`; `platform`: `ios`, `android`, `web` or `other`; `label`: up to 60
  characters.

`201` answers `deviceId`, `deviceToken` and the same body as `GET /v1/device`. The device is
subscribed to every event of every panel its code allows. Errors: `400 transport|address|label`,
`403 pairing` (wrong, used or expired), `429 rateLimited|pairingLocked`.

## Device view

```json
{
  "device": {"id": "aR_ZIa0EM9Mg", "transport": "ntfy", "ntfyTopic": "lumenrelay_…", "label": "Phone", "language": "de",
             "platform": "ios", "disabled": null, "createdAt": 1795000000},
  "panels": [{"id": "main", "name": "Main", "origin": "https://panel.example.org",
              "flavor": "pterodactyl", "realtime": true, "nodes": true, "thresholds": {},
              "events": ["offline", "resources", "backups", "nodes"], "lastPollAt": 1795000060,
              "lastError": null, "enabled": true}],
  "relay": {"name": "lumen-console-relay", "version": "0.1.0", "transports": ["expo", "ntfy"],
            "ntfy": {"url": "https://ntfy.example.org", "prefix": "lumenrelay_"},
            "events": ["offline", "resources", "backups", "nodes"], "pollSeconds": 60}
}
```

`disabled` is set when the transport reported the address as gone (Expo:
`DeviceNotRegistered`); sending a new `address` enables the device again.

Events are the app's per-panel switches: `offline` (server stopped, crashed or unreachable),
`resources` (disk, memory), `backups`, `nodes` (node unreachable or over-allocated).

## Update

```http
PUT /v1/device
{"subscriptions": {"main": ["offline", "nodes"]}, "language": "en"}
```

`subscriptions` replaces all subscriptions; a panel with an empty list is unsubscribed. Only
panels the pairing allowed are accepted.

## Pushes

Title and text match the app's notifications. The data (Expo `data`, ntfy `click`) carries a
deep link that opens the server in the app:

```text
lumenconsole://alert?origin=https%3A%2F%2Fpanel.example.org&server=a1b2c3d4
lumenconsole://alert?origin=https%3A%2F%2Fpanel.example.org&node=3
```

Expo `data` also has `origin`, `panel`, `alert` (the alert id, as in the app), `kind`, `server`
or `node`, and `url` (the deep link).

## Pairing link

`lumen-relay pair` prints `lumenconsole://relay?url=<RELAY_PUBLIC_URL>&code=<code>` and, with
`qrencode` installed, a QR code of it. Scanned with the phone camera it opens the app's relay
screen with both fields filled in.
