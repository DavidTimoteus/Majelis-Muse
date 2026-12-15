# Implementation Plan: Majelis AI

## Overview

Loopback-only, single-owner agent-chat workspace with SQLite durability, encrypted provider settings, a monochrome responsive client, and a strict observable pipeline. Version 1.1 adds the audit P0/P1 hardening and a verified path to muse.ai through an owner-run bridge.

## Architecture decisions (current)

1. One FastAPI origin serves API and static UI; no CORS and no frontend build chain.
2. SQLite with autocommit short statements; WAL; no write lock spans a provider call.
3. OpenAI-compatible adapter for an owner-managed Muse bridge and native Gemini REST adapter. No silent fallback.
4. Loopback-only bind with hard failure on port conflict.
5. scrypt `n=131072,r=8,p=1` + `maxmem`; provider secrets AES-256-GCM with AAD = provider type.
6. Durable task/step rows, per-room FIFO, global running cap 3, per-room queued cap 5.
7. Explicit owner memory only; model output is data, never authority.
8. No Demo Mode; unconfigured providers are visibly unavailable.

## Dependency graph

```text
SPEC + threat model + ADRs
  └── domain + SQLite(v2) + crypto
       ├── auth (scrypt/session/CSRF/Origin) + guarded API
       ├── provider adapters + protocol tests
       │    └── orchestrator (artifacts, budget, cancel/retry/deadline)
       │         └── chat + room + task APIs
       └── static UI (theme v2) + settings
            └── offline acceptance suite
```

## Work slices and status

### Phase 1 — Secure foundation
- [x] T1 Bootstrap, dependency pins, loopback guard, docs, ignore runtime data
- [x] T2 SQLite schema v3, additive migration, seed seats/rooms, restart recovery
- [x] T3 First-run setup token, scrypt, session expiry, CSRF + Origin, login throttle

### Phase 2 — Provider boundary
- [x] T4 AES-GCM credential store, masked settings responses, key rotation CLI
- [x] T5 Muse/OpenAI-compatible + Gemini adapters, URL validation, redaction, live test

### Phase 3 — Agent workspace
- [x] T6 Seats, rooms, explicit memory, editable seat/room names
- [x] T7 FIFO runner, classification, exact pipeline, artifacts, budget, cancel/retry

### Phase 4 — Product and verification
- [x] T8 Responsive monochrome UI theme v2, keyboard access, focus trap, reduced motion
- [x] T9 Provider/settings experience with Test Connection and MuseBridge guidance
- [x] T10 Docs, ADR 0001–0006, accessibility, 99-test suite, structural gate

### Phase 5 — Audit v1.1 hardening
- [x] P0-1 Schema v2, composite uniqueness, indexes
- [x] P0-2 Parameterized scrypt with automatic rehash
- [x] P0-3 One-time setup token and hard port binding
- [x] P0-4 Artifact contract and 24,000-character context budget
- [x] P0-5 Cancel, retry, deadline, concurrency caps
- [x] P1 API additions, redacted audit log, backup/rotation CLI, CSP exact string
- [x] P2 Documentation synchronization and ADRs

### Phase 6 — Audit v1.2 room management
- [x] A-01 UI kelola ruang: tambah, ubah nama+anggota, hapus dengan konfirmasi
- [x] A-02 Duplicate room rename returns 409, bukan 500
- [x] A-03 Hapus ruang membersihkan `tool_requests` dan menulis audit log
- [x] A-04 Validasi nama ruang kanonik (tanpa slash/karakter kontrol)
- [x] A-05 Race create ruang ditangani lewat `IntegrityError` → 409
- [x] A-06 Editor anggota ruang memakai `seat_ids` pada `PUT`
- [x] A-07 Ruang sistem diberi label dan tombol hapus disembunyikan
- [x] A-08 Audit log `room_created`, `room_updated`, `room_deleted`
- [x] A-09 Catatan identifier SQL internal di DESIGN.md
- [x] A-10 Sinkronisasi dokumen v1.2

## Risk register (current)

| Risk | Mitigation |
|---|---|
| muse.ai has no public chat API | Owner-run MuseBridge at loopback; app stores only endpoint + key; no cookie import |
| Third-party bridge/ToS | Owner reviews source, provenance, terms; documented in `docs/MUSE-BRIDGE.md` |
| SSRF via provider URL | Loopback-only HTTP, public HTTPS, DNS resolve check, no redirects, size/timeout caps |
| Prompt injection | Context labeled as data, no tools, permissions enforced in code |
| Duplicate paid calls | Durable steps, no auto-replay, retry creates a new task |
| Context/cost blowup | 24k budget, deadline, concurrency caps, no automatic retries |
| Local disk theft | Separate AES-GCM key, best-effort permissions, owner-controlled backups |

## Open (owner action)

- Run MuseBridge and complete Uji Koneksi for Muse.
- Provide a Gemini API key and complete Uji Koneksi.
- Exercise `--backup` once against real data.
