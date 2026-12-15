# ADR-0001: Local-first, same-origin FastAPI application

## Status
Accepted

## Context

The system handles private chat and model provider secrets, is initially for one owner, and must be easy to run on a Windows desktop without introducing a web build toolchain. A browser UI must not hold provider credentials or call arbitrary external hosts directly.

## Decision

Serve a static dependency-free UI and typed API from one FastAPI process, bound strictly to loopback, with SQLite storage and provider adapters on the server. Do not expose a remote deployment mode in this build.

## Alternatives considered

- **Separate SPA/backend:** larger install and CORS/session attack surface without a multi-client requirement.
- **Browser-only localStorage app:** exposes provider keys to JavaScript and cannot protect shared memory or enforce room queue semantics.
- **Remote hosted multi-tenant service:** requires tenant isolation, deployment secrets, TLS, account recovery and operational controls beyond the request.

## Consequences

- Same-origin requests simplify CSRF/CORS boundaries and local launch.
- Local one-user concurrency is bounded; multi-user/cloud hosting requires a new threat model and ADR.
- The user must protect the local data directory and backups.

## Amendment v1.1 (2026-11-30)

- Startup binds only `127.0.0.1:8765` and fails hard if that port is already occupied; no automatic port increment (prevents a squatting process from serving a fake login page at the remembered address).
- Every mutation requires an `Origin` header exactly equal to `http://127.0.0.1:8765` in addition to a session-bound CSRF token. These are server-side controls, not CORS configuration.
