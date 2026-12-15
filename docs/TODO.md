# Implementation checklist

## v1.0 — secure foundation
- [x] T1 Bootstrap and startup safety
- [x] T2 SQLite persistence and recovery
- [x] T3 Owner setup, authentication and CSRF
- [x] T4 Encryption and secret-safe provider settings
- [x] T5 Muse/OpenAI-compatible and Gemini adapters
- [x] T6 Seats, rooms and explicit memory
- [x] T7 FIFO task runner and auditable pipeline
- [x] T8 Responsive chat application
- [x] T9 Provider/settings experience
- [x] T10 Docs, accessibility and final gates

## v1.1 — audit P0/P1 (approved by owner)
- [x] scrypt N=2¹⁷ + maxmem + parameterized hash + rehash
- [x] One-time setup token printed to console
- [x] SameSite=Strict + strict Origin guard
- [x] schema_version 2 additive migration + indexes
- [x] Artifact contract + 24k context budget + visual classification
- [x] Cancel / retry / deadline / concurrency caps
- [x] API: PUT room, PUT seat, models, after_id, cancel, retry
- [x] Redacted rotating audit log
- [x] CSP exact string + COOP/CORP + focus trap + aria-live + char counter
- [x] Backup via VACUUM INTO + --reset-password + --rotate-key
- [x] ADR 0003–0006 and synchronized v1.1/v1.2 docs

## Verification evidence
- [x] `py -3.14 -m unittest discover -s tests -v` — 84 tests, OK
- [x] Loopback smoke test previously verified (`/health` 200, `/` 200, bind `127.0.0.1:8765`)
- [x] `sentrux gate` — 0 cycles, 0 god files, 0 coupling
- [ ] Live Test Connection Muse (owner credentials pending)
- [ ] Live Test Connection Gemini (owner credentials pending)
- [ ] Manual backup/restore exercise on real data (owner action)

## v1.2 — room management audit
- [x] Deep audit report: `docs/AUDIT-v1.2.md`
- [x] Room create/edit/delete fully available in UI
- [x] Membership editor for existing rooms
- [x] Canonical room-name validation and duplicate handling (409)
- [x] Room deletion cleanup and audit events
- [x] 99 `unittest` tests, OK
- [x] `sentrux gate` no degradation
