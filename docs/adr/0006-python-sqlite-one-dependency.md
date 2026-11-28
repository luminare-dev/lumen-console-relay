# 0006. Python, SQLite and one dependency

- **Status:** accepted
- **Date:** 2026-11-28

## Context

The relay runs next to a panel on small hosts (the first one has 3.7 GB of memory and little to
spare). It needs HTTP in and out, a WebSocket client, storage and encryption of keys at rest.

## Considered options

1. Node.js with Express, ws and better-sqlite3
2. Go, one static binary
3. Python standard library (http.server, urllib, sqlite3, a small WebSocket client) plus
   `cryptography` for AES-GCM

## Decision

Chosen option 3. It uses about 30 to 40 MB, runs in Docker or with plain `python3`, matches the
other Luminare server tools (lumen-watchdog), and keeps the supply chain to one well-audited
package (with cffi and pycparser), installed from hash-pinned wheels. The standard library has no
AES, and a home-made cipher is not an option, so `cryptography` is the one exception.

## Consequences

- Good: few moving parts, tests run with `unittest` and in-process mocks.
- Bad: one thread per console socket. Thread stacks are set to 512 KiB and `RELAY_MAX_SOCKETS`
  (default 50) caps them; servers beyond the cap are watched by polling only.
