# Majelis AI — Product and System Specification

## Objective

Build a private, local-first web workspace for one owner and seven named AI seats, with Gemini as an explicit independent second-opinion seat. Deliver a usable chat product—not a mock UI—with per-room chat, durable work tracking, a shared Core Memory, room memory, and a sequential, inspectable work pipeline. No model provider is contacted until the owner configures it. Provider errors remain visible; the application never fabricates an AI answer.

## Scope and assumptions

- Web app, Indonesian UI, one owner, one local installation.
- Created at `X:\majelis-ai`; the existing prompt repository is reference material, not the application source.
- Muse seat uses an owner-supplied OpenAI-compatible endpoint; for muse.ai (Meta) the verified path is an owner-run MuseBridge. No Muse cookie, login automation, third-party installer, or account takeover is bundled.
- Gemini is called using the documented Google Generative Language REST API, with an owner-supplied key and a model selected from the live model list.
- An owner creates the initial account on first launch. Remote/public binding is intentionally not supported in this build.
- Full provider-generated image creation and external sharing are excluded from the first secure vertical slice; a visual seat must say plainly when image generation is not configured rather than pretending an image was produced.
- No public multi-user tenancy, cloud deployment, external integrations, telemetry, arbitrary agent tools, or automatic memory mutation.

## Domain model

- **Owner**: one local account, password hash, owner display name.
- **Seat**: stable internal identifier, editable display name, fixed role/persona, provider assignment.
- **Room**: name, ordered seat membership, `general` room protected from deletion, task-summary visibility.
- **Message**: room, speaker, text, kind, timestamp, optional task/step linkage, provider failure details with secrets redacted.
- **Task**: room, original prompt, `casual|work|seat|group_call` mode, durable `queued|running|completed|failed|cancelled` status, timestamps.
- **Task step**: sequence, seat, artifact, status, start/end, redacted provider error. Ordering is persisted and inspectable.
- **Room memory**: explicit owner-authored notes with create/delete. No hidden LLM-generated writes.
- **Core Memory**: one owner-edited text field shared verbatim in every model call. It is contextual user data, not a permission system or a way to override application-enforced safety rules.
- **Provider settings**: provider type, endpoint/model, enabled state, encrypted credential. Read APIs expose status and a masked hint only, never the stored credential.

## Conversation and pipeline rules

1. A direct `@SeatName` mention calls only that seat, unless the message explicitly asks for a group call. `@Gemini` calls the second-opinion seat.
2. Otherwise, Muse classifies the message as casual or work. Strict bounded JSON is required. If classification fails but Muse chat works, route to ordinary chat; if the provider itself fails, save and show the actual error.
3. Casual conversation does not create work steps. A casual group call invokes every room member sequentially; a failed seat is recorded inline and later seats still run.
4. Work pipeline: Arya plan → Bayu source-material collection → Darma initial review → Bayu usefulness assessment → Danu evidence/ranking → Nara only for a genuinely visual request → Baskara advice → Gemini second opinion when explicitly enabled and configured → Darma final review → Muse synthesis.
5. A missing optional Gemini key is reported in the task record; no fake Gemini result is inserted. A failed required Muse call marks the step failed and the task `failed`; there is no invisible model fallback.
6. Work in a room is FIFO. Different rooms may run concurrently. Incoming chat is persisted immediately; each task has a durable status. On restart, orphaned `running` work is marked `failed/interrupted`, never silently re-run.
7. Every request composes context in the documented order: Core Memory (clearly delimited as owner-authored context) → seat persona → room memory → bounded recent room transcript → current input. Inputs/outputs are text-only in this scope.
8. LLM output is data, never executable authority. No shell, URL fetch, arbitrary tool call, SQL generation, or hidden network access is available to seats.

## Threat model and privacy

- Trust boundaries: browser form/API input, persisted room/core memories, model responses, provider endpoints, credentials, static assets.
- Assets: owner password, provider keys, private chat, durable memory, local database.
- Local network only: bind `127.0.0.1`; startup rejects non-loopback host. No CORS. Strict same-origin mutation checks, HTTP-only same-site session cookie, bounded login attempts, input-size limits, CSP and security headers.
- Passwords use a slow salted standard-library KDF. Session secrets are random, stored server-side as hashes, expire, and are invalidated on logout.
- Provider secrets use authenticated AES-GCM encryption under a random local master key in `data/`. Key setup uses exclusive creation, restrictive best-effort file permissions, and never prints the key. File-system access and backups remain the owner's responsibility; this is not a managed HSM.
- Gateway base URL is validated at the backend. HTTP is allowed only to explicit loopback Muse gateways; HTTPS remote endpoints must be public, credential-free URLs. Redirects are disabled; requests have timeouts and response-size bounds. This reduces, but cannot eliminate, DNS-rebinding risk on a user-configured endpoint.
- No raw request body, provider key, Authorization header, password, or unredacted upstream response is logged/stored. Provider-facing error excerpts are bounded and redact known secrets.
- Room memory and Core Memory are owner-visible/editable. Never put credentials or private keys into prompt context.

## Tech stack and project structure

- Python 3.11+; FastAPI + Uvicorn; standard-library SQLite; `cryptography` AES-GCM; HTTPX async clients.
- Static, dependency-free HTML/CSS/JavaScript UI served by the same-origin FastAPI process. This minimizes supply-chain and cross-origin credential risk.
- One pinned Python dependency file; no client build chain or arbitrary NPM dependency scripts.

```text
app/
  main.py              # App factory, lifecycle, same-origin routes, security headers
  auth.py              # password/session/csrf guards
  database.py          # SQLite schema, migrations, transactions
  crypto.py            # provider secret encryption
  providers.py         # OpenAI-compatible + native Gemini adapters and parsing
  orchestration.py     # room FIFO, classification, work pipeline and durable steps
  domain.py            # seats, schemas, validation, context construction
  static/              # index.html, styles.css, app.js, local SVG icons
tests/                 # stdlib unittest; provider, auth, database, orchestration, API
docs/                  # threat model, operations, decisions, user guide
tasks/                 # plan and acceptance checklist
data/                  # ignored local SQLite DB and encryption key
```

## Commands

- Setup environment: `py -3.11 -m venv .venv` then `.venv\Scripts\python -m pip install -r requirements.txt` (replace the displayed escape with the literal `.venv` path on Windows).
- Run: `py -3.14 run.py` (Python 3.11+ didukung; 3.14 teruji)
- Test: `py -3.14 -m unittest discover -s tests -v`
- PRD dan desain: `docs/PRD.md` dan `docs/DESIGN.md`
- Structural check: `sentrux gate X:\majelis-ai`
- Start is loopback-only. Open `http://127.0.0.1:8765`; first run opens owner setup.

## Code style

- Type annotated Python, small modules, explicit dependencies, parameterized SQL, validated request schemas, no catch-and-ignore.
- JavaScript uses native modules/DOM APIs, `textContent` for model text, no `innerHTML` with untrusted strings, and one API client boundary.
- Provider adapters return typed text/error outcomes; transport/provider errors are not converted to success.

## Testing strategy

- Python standard-library `unittest` is the authoritative test runner (no pytest is preinstalled).
- Unit: SSE/plain-text/content-array parser; Gemini response extraction; endpoint validation; prompt ordering/redaction; password/session expiry.
- API/integration with mocked provider transport and temporary SQLite DB: first-run setup, auth enforcement, provider key never echoed, room CRUD, chat persistence, queue ordering and restart recovery.
- Orchestration: casual vs work route, direct mention, group-call continuation after failure, exact work-step order, optional Gemini, failure propagation, room isolation.
- Browser: responsive breakpoints, keyboard access, visible focus, reduced motion, empty/setup/error/loading states, safe rendering.
- Live provider connection is an owner-controlled acceptance check and is never invoked from automated tests.

## Boundaries

- Always: local-only; no seed AI responses; no provider calls before setup; validate every boundary; parameterized SQL; encrypt credentials; redact errors; write tests before production behavior; expose queue state and failures.
- Ask first: bind beyond loopback, add a provider/vendor, add web browsing/tools, add auto-memory writes, import Muse account cookies, add image/video generation, or retain/upload attachments.
- Never: commit secrets or runtime `data/`; log credentials; silently substitute a provider/demo; execute model output; accept unauthenticated mutations; access host/private network through an arbitrary model-supplied URL.

## Success criteria

- [ ] Project can start locally on loopback after dependency setup and persists data in SQLite.
- [ ] First-run owner setup/login works; all state-changing API routes require the session and same-origin validation.
- [ ] Password and provider credentials are never stored as plaintext; no API returns a secret.
- [ ] Provider validation and live model listing work against mocked tests; real provider errors appear clearly and safely.
- [ ] Seven named seats, room membership, separate Gemini reviewer, room FIFO, parallel independent rooms, task steps, memory editor and memory notes work end-to-end.
- [ ] Chat classification never turns an unavailable provider into a fabricated answer.
- [ ] UI is responsive, keyboard accessible, monochrome, has zero fake telemetry and zero fake agent replies.
- [ ] Offline test suite passes; structural gate has no regression; startup bind is verified to be loopback.

## Open questions (non-blocking)

- Owner name and model IDs are collected in first-run/settings, not guessed.
- The owner must provision and configure a legitimate Muse endpoint (for muse.ai, a locally running MuseBridge exposing `/v1`) and their own Gemini API key. This application does not install, authenticate, or manage those accounts. See `docs/MUSE-BRIDGE.md`.
- Browser/CDP gateway is third-party software: review its current source, release provenance, data handling and applicable upstream terms before enabling it.

## v1.1 addendum (audited 2026-11-30)

- Password KDF: scrypt N=2¹⁷, r=8, p=1, `maxmem=200 MiB`, parameterized hash with automatic rehash (ADR 0003).
- First-run requires a one-time 32-byte setup token printed to the owner's console; `X-Setup-Token` header; 30-minute expiry (ADR 0003 context).
- Cookie `SameSite=Strict`; every mutation requires `Origin: http://127.0.0.1:8765` plus valid CSRF token.
- Schema version 3 with additive migration: session idle/absolute expiry, task deadline/classification columns, composite step-order uniqueness, and `tool_requests` for approved tools.
- Context budget 24,000 characters with deterministic trimming; artifacts from prior steps are part of context (ADR 0004).
- Task lifecycle: cancel, retry-as-new-task, 600 s deadline, global 3 running and per-room 5 queued caps; `@semua` is the only group-call trigger (ADR 0005).
- Acceptance criteria v1.1 are synchronized in `docs/PRD.md` §12; this section is the single source of truth for behavior changes.
- muse.ai (Meta) has no documented public chat API. The supported path is an owner-run OpenAI-compatible bridge (see `docs/MUSE-BRIDGE.md`); this application never imports Muse cookies or automates Muse login.
- Seat and room display names are owner-editable at runtime via `PUT /api/seats/{id}` and `PUT /api/rooms/{id}`.

## v1.2 addendum (room management audit)

- Rooms are fully owner-manageable via UI: create, rename + change membership, and delete with confirmation. System rooms are labelled and cannot be deleted.
- Room names are canonical: 1–64 characters, no slash or control characters; duplicates return 409.
- Deleting a room cleans up `tool_requests`, closes active steps, and writes a `room_deleted` audit event. Task/message rows follow `ON DELETE CASCADE`.
- MuseLink is integrated as a read-only tool with explicit owner approval (ADR-0006); `write` and `exec` remain disabled.
- Full findings and resolutions are in `docs/AUDIT-v1.2.md`.
