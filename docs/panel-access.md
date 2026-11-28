# Panel access

The relay reads the same endpoints as the app's own alert check and nothing else. It never
changes anything on the panel, never sends console commands and never reads node daemon tokens.

| Call | Key | Needed for | Permission |
|---|---|---|---|
| `GET /api/client` | client | server list | access to the server (owner or subuser) |
| `GET /api/client/servers/{id}/resources` | client | state, disk, memory | access to the server |
| `GET …/backups` | client | backup alerts | subuser permission `backup.read` |
| `GET …/websocket` + the Wings socket | client | crash and stop events (mode b) | subuser permission `websocket.connect` |
| `GET /api/client/account`, `/api/client/version` | client | key check, flavour detection | none |
| `GET /api/application/nodes` | application | node alerts | read access to nodes |
| `GET https://<node>:<port>/api/system` | none | node reachability (401 = Wings runs) | none |

## Least privilege: a dedicated relay account

Client API keys of Pterodactyl and Hydrodactyl have no scopes: a key can do everything its
account can do. The way to limit the relay is therefore to limit the account:

1. Create a user for the relay (for example `lumen-relay`, not an administrator) with a long random
   password and 2FA you keep in your password manager.
2. On every server you want watched, add that user as a **subuser** with only:
   - `websocket.connect` (Console → "Connect"), for the console socket;
   - `backup.read` (Backups → "Read"), for backup alerts.

   Without `websocket.connect` the relay falls back to polling for that server; without
   `backup.read` it skips backup alerts for it.
3. Log in as that user, create a client API key (Account → API Credentials) and restrict
   **Allowed IPs** to the public address of the relay host.
4. `lumen-relay panel add --id main --url https://panel.example.org` and paste the key.

The relay sees only those servers and can do only what the two permissions allow: read console
output and stats, list backups. It cannot start, stop or change anything. Console output can
contain player names or other data; the relay reads only status and daemon messages and keeps
nothing else.

### Root admin key (not recommended)

With `--all-servers` and a client key of a root administrator, the relay watches every server
(`type=admin-all`) without subuser setup. That key can do everything on the panel, so a leak of
the relay host and its env file would be a leak of the panel. Use it only when the relay runs on
the panel host itself and the key has an Allowed IPs restriction.

## Application key (node alerts, optional)

Node alerts (unreachable, over-allocated) need the Application API. Where the panel offers
per-resource permissions for application keys (Admin → Application API), give **Read** on
*Nodes* and *None* on everything else, and restrict Allowed IPs. Add it with
`lumen-relay panel add … --application-key` or later with `lumen-relay panel set ID
--application-key`.

The node probe needs no daemon token: a running Wings answers 401 to an unauthenticated
request, no answer means the node is down. Nodes on `http://` are not probed.

## Wings and the console socket

Wings checks the socket's `Origin` header against the panel address. The relay sends the
panel's origin, as the panel's own console does, so no `allowed_origins` change is needed. The
console token lives about ten minutes; the relay asks the panel for a new one when Wings says
`token expiring`. Close code 4409 (server suspended) pauses the socket for ten minutes.

## Rate limits on the panel

Pterodactyl allows 720 client API requests per minute per key by default
(`APP_API_CLIENT_RATELIMIT`). One poll round costs one request per page of servers, one per
server for `/resources`, one per server with backups every tenth round, and one console token
per watched server every ten minutes. 100 servers every 60 seconds are about 110 requests a
minute.
