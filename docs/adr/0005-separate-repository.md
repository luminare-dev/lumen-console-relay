# 0005. The relay lives in its own repository

- **Status:** accepted
- **Date:** 2026-11-28

## Context

Lumen Console (the app) noted a push relay as a follow-up. The relay could live in the app
repository (`relay/`) or in a repository of its own.

## Considered options

1. A `relay/` folder in luminare-dev/lumen-console
2. A new public repository, luminare-dev/lumen-console-relay

## Decision

Chosen option 2, because the relay has its own release cycle and artefacts:

- it ships a container image (GHCR) and a source archive; the app ships store builds and a web
  preview. One release-please setup per repository keeps versions and changelogs separate;
- different language and tools (Python and Docker versus TypeScript, Expo and Jest), so CI jobs,
  Dependabot ecosystems and lint settings do not mix;
- people who self-host the relay need no app sources, and app contributors need no Docker;
- a server that holds panel keys deserves its own security policy, issue tracker and history.

## Consequences

- Good: small, focused repositories; the image tag equals the relay version.
- Bad: the device API is a contract between two repositories. It is versioned (`/v1/`), described
  in [docs/api.md](../api.md), and the app keeps working without a relay (local checks stay).
