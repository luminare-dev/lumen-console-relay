# Configuration

All settings come from the environment; with Docker Compose from one env file
(`/etc/lumen-console-relay/relay.env`, root, mode 600; template: [examples/relay.env](../examples/relay.env)).
Panels and devices are not configured here: panels are added with `lumen-relay panel add`, devices
pair from the app.

| Setting | Default | What |
|---|---|---|
| `RELAY_SECRET_KEY` | (required) | 32 bytes, base64 or hex (`lumen-relay genkey`); encrypts keys and push addresses |
| `RELAY_SECRET_KEY_OLD` | empty | the previous key during a rotation (`lumen-relay rekey`) |
| `RELAY_PUBLIC_URL` | empty | the https address of the relay, used in pairing links and test messages |
| `RELAY_REGISTRATION_SECRET` | empty | optional long-lived pairing secret (24+ characters) for all panels |
| `RELAY_LISTEN` | `0.0.0.0:8080` | address inside the container (compose publishes 127.0.0.1:2590) |
| `RELAY_DATA_DIR` | `/data` | folder of `relay.sqlite3` |
| `RELAY_TRUST_PROXY` | `false` | take the client address from `X-Forwarded-For` (only behind a local proxy) |
| `RELAY_POLL_SECONDS` | `60` | seconds between poll rounds (10 to 3600) |
| `RELAY_BACKUP_EVERY` | `10` | read backups every N rounds |
| `RELAY_MAX_SERVERS` | `300` | servers per panel |
| `RELAY_REALTIME` | `true` | console sockets (mode b); per panel: `panel set ID --realtime off` |
| `RELAY_MAX_SOCKETS` | `50` | open console sockets in total; more servers are polled only |
| `RELAY_DISK_PERCENT` | `90` | disk threshold (50 to 99); per panel: `panel set ID --disk N` |
| `RELAY_MEMORY_PERCENT` | `95` | memory threshold (50 to 100) |
| `RELAY_NODE_PERCENT` | `95` | node allocation threshold (50 to 150) |
| `RELAY_COOLDOWN_MINUTES` | `30` | an alert that comes back within this time after its push is not pushed again |
| `RELAY_DEVICE_MAX_PER_HOUR` | `30` | pushes per device and hour (test pushes not counted) |
| `RELAY_PAIR_ATTEMPTS_PER_MINUTE` | `5` | pairing attempts per client address |
| `EXPO_ENABLED` | `true` | offer the Expo transport |
| `EXPO_ACCESS_TOKEN` | empty | needed with Expo "enhanced push security" |
| `EXPO_PUSH_URL` | Expo's API | override for tests |
| `NTFY_URL` | empty | the ntfy server (https); empty turns ntfy off |
| `NTFY_TOKEN` | empty | ntfy access token with write access to the prefix |
| `NTFY_TOPIC_PREFIX` | `lumenrelay_` | topics devices may register |
| `RELAY_LOG_LEVEL` | `info` | `debug`, `info`, `warning`, `error` |
| `RELAY_INSECURE_TEST_MODE` | `false` | allows http and ws for the tests; never in production |

## Command line

```text
lumen-relay serve                        API, poller and console sockets
lumen-relay genkey                       a new RELAY_SECRET_KEY
lumen-relay panel add --id ID --url URL [--name N] [--application-key] [--all-servers]
                      [--no-realtime] [--disk N --memory N --node N] [--keys-stdin] [--no-check]
lumen-relay panel set ID [--name N] [--enable|--disable] [--realtime on|off]
                      [--client-key] [--application-key] [--disk N …]
lumen-relay panel list [--json] | remove ID | check ID
lumen-relay pair [--panels all|ID,ID] [--ttl MINUTES] [--uses N] [--no-qr]
lumen-relay device list | remove ID | test ID
lumen-relay status                       panels, devices, open alerts, last pushes
lumen-relay rekey                        re-encrypt with a new key
```

`panel add` asks for the keys (or reads them from standard input with `--keys-stdin`, one per
line: client key, then application key) and checks them against the panel. `panel check` runs
one round without pushes and prints what the relay sees.

With Docker Compose prefix the commands with
`docker compose -f deploy/compose.yaml exec relay`.
