# ADR-0008 — Majelis deliberation protocol (v6)

## Context
Modes discuss/relay/all/none are turn-taking, not deliberation: no phases,
no synthesis role, no decision record, no owner approval gate. Each member
is a full Muse agent (own VM/memory/tools), so execution must not start
from discussion alone.

## Decision
New auto_mode `majelis`: phase 1 Usulan (all members), phase 2 Kritik
(all, named rebuttal), phase 3 Sintesis (first member = synthesizer).
Single-member rooms collapse to Usulan -> Sintesis. Every phase prompt
forbids execution. Synthesis must use the exact sections Keputusan /
Pertanyaan Terbuka / Langkah Berikutnya; the hub parses them into a
`room_decisions` row with status `proposed`. Only the owner can approve
or reject (API + UI buttons), exactly once (409 afterwards). Decisions
are exported in room Markdown and audited via log_event.

## Consequences
- A discussion now ends in an auditable, approvable decision instead of
  loose chat text.
- Cost is bounded: 2N+1 replies for N members, inside the existing
  per-room queue bound and per-account lock.
- Approval records intent only; executing next steps stays an explicit
  owner action (task Jalankan / new instruction), never automatic.
