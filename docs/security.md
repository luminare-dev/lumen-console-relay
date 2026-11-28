# Security model

## What the relay holds

| Asset | Where | Protection |
|---|---|---|
| Panel client and application keys | SQLite, `panels` | AES-256-GCM with `RELAY_SECRET_KEY`; the associated data binds each value to its row and column |
| Push addresses (Expo push tokens, ntfy topics) | SQLite, `devices` | AES-256-GCM, as above; whoever has one can push to that phone |
| Device tokens | SQLite, `devices` | SHA-256 hash only; 256 random bits, shown once at pairing |
| Pairing codes | SQLite, `pairing` | SHA-256 hash only; one-time by default, expire after 15 minutes |
| `RELAY_SECRET_KEY`, `EXPO_ACCESS_TOKEN`, `NTFY_TOKEN` | env file | root-owned file, mode 600; never in the database, the command line or the logs |
| Alert state (server names, ids, states) | SQLite | not encrypted; no secrets |

The database file is created with mode 600 inside a volume that only the container user
(uid 10001) can read. A copy of the database without the env file reveals panel origins,
server names and alert history, but no key, push address or usable token. Keep a backup of the
env file apart from backups of the volume.

## Threats and answers

- **Database leak.** Keys and push addresses are encrypted; tokens and codes are hashed.
- **Relay host compromise.** An attacker with the env file and the database can use the panel
  keys. Limit what they can do: a dedicated subuser account with two read permissions, an
  application key with read access to nodes only, and Allowed IPs on both
  ([panel-access.md](panel-access.md)). Rotate the keys on the panel after an incident.
- **Pairing brute force.** A code has about 59 bits. Pairing is limited to
  `RELAY_PAIR_ATTEMPTS_PER_MINUTE` (default 5) per client address, failed pairings to 50 per hour
  for the whole relay (then pairing pauses), and codes expire. The long-lived
  `RELAY_REGISTRATION_SECRET` is optional and off by default; it must be at least 24 characters.
- **Stolen device token.** It can read the open alerts and panel names of the panels its pairing
  allowed, change its own subscriptions and push address, send three test pushes per ten minutes
  and unregister. It cannot see keys or other devices. `lumen-relay device remove ID` revokes it.
- **Pushing to someone else's phone.** Registration needs a pairing code or the registration
  secret. ntfy topics must start with `NTFY_TOPIC_PREFIX` and have 16 to 64 more characters,
  so a paired device cannot make the relay publish to other topics on your ntfy server; give the
  relay's ntfy token write access to that prefix only.
- **Push flood.** Each problem is pushed once; flapping within `RELAY_COOLDOWN_MINUTES` is not
  pushed again; more than three new alerts become one summary; at most
  `RELAY_DEVICE_MAX_PER_HOUR` pushes per device.
- **Request smuggling of client addresses.** `X-Forwarded-For` is trusted only with
  `RELAY_TRUST_PROXY=true`, which the compose file sets because the port is bound to 127.0.0.1;
  the relay then takes the last address, the one the proxy added.
- **Server-side request forgery.** Panels are added only on the relay's command line. The node
  probe goes to the node addresses the panel reports (a GET to `/api/system`, nothing sent).
- **Transport security.** Panel, Wings, Expo and ntfy calls use https/wss with certificate
  checks; redirects are refused. `RELAY_INSECURE_TEST_MODE` allows http for the tests and must
  never be set in production.
- **Denial of service.** Request bodies are limited to 16 KiB, socket reads time out after 15
  seconds, the API allows 120 requests per minute per address, and the container has 96 MB of
  memory and 256 processes. Put the reverse proxy's own limits in front.

## Encryption details

`RELAY_SECRET_KEY` is 32 random bytes (`lumen-relay genkey`). Each value is sealed as
`0x01 || nonce(12) || AES-256-GCM(value, associated data "panel:<id>:<column>")`. Nonces are
random; at the relay's write rate there is no risk of reuse.

Key rotation: set the new key as `RELAY_SECRET_KEY`, the old one as `RELAY_SECRET_KEY_OLD`, run
`lumen-relay rekey`, remove `RELAY_SECRET_KEY_OLD`, restart. Until `rekey` runs, values sealed
with either key can be read.

## Polling versus console sockets

| | Polling (mode a) | Console sockets (mode b) |
|---|---|---|
| Delay | up to `RELAY_POLL_SECONDS` | seconds |
| Tells crash from stop | no ("stopped or crashed") | yes |
| Panel permissions | server access, `backup.read` | `websocket.connect` |
| Load | one request per server per round | one open connection per server, a token every ten minutes |
| Sees console output | no | yes (only status and daemon messages are read; nothing is kept) |
| Covers disk, memory, backups, nodes | yes | no (polling keeps running) |

Turning sockets off (`RELAY_REALTIME=false`) keeps the relay to plain read-only API calls.

## TLS and the reverse proxy

The relay speaks plain HTTP on 127.0.0.1 and expects a reverse proxy with a valid certificate in
front ([deploy/apache-relay.conf](../deploy/apache-relay.conf),
[deploy/nginx-relay.conf](../deploy/nginx-relay.conf)). The app refuses `http://` relay
addresses. Do not publish the container port on a public interface.

## Logs

The relay logs panel ids, device ids, alert ids and transport results. It never logs keys, push
addresses, device tokens, pairing codes or console output. The integration test checks the log
for the keys and tokens it used.

## Reporting a vulnerability

See [SECURITY.md](https://github.com/luminare-dev/.github/blob/main/SECURITY.md).
