# 0007. Polling for everything, console sockets for crashes

- **Status:** accepted
- **Date:** 2026-11-28

## Context

The panel has no push or webhook API for server state in Pterodactyl 1.12 (Hydrodactyl has
experimental webhooks on its canary branch). Wings reports state changes and crashes only on the
per-server console socket.

## Considered options

1. Polling only (`/resources` every N seconds)
2. Console sockets only
3. Both: polling for every rule, sockets for crash and stop events

## Decision

Chosen option 3. Polling covers disk, memory, backups and nodes and needs no extra permission;
it also closes stop alerts. The socket tells a crash from a requested stop within seconds, which a
poll cannot. A server whose socket is live is exempt from the poll's own stop rule, so a stop
made in the panel is not reported.

## Consequences

- Good: fast crash pushes; the relay still works when sockets are refused (missing
  `websocket.connect`, Wings `allowed_origins`, more servers than `RELAY_MAX_SOCKETS`).
- Bad: one socket per server is a long-lived connection to Wings and a console token issued every
  ten minutes. `RELAY_REALTIME=false` (or `panel set ID --realtime off`) turns it off.
- Hydrodactyl webhooks can be added later as a third source when they are stable.
