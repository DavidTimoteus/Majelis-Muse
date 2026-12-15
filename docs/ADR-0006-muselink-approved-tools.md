# ADR-0006: MuseLink tool requests with owner approval

## Status
Accepted (owner approved 2026-11-30)

## Context
Owner supplied `https://x.com/Jonnyhlkw/status/2127221080045883662` describing `Aenvo/MuseLink`, an open-source connector (MIT, Rust/Tauri) that lets Muse remotely read/write scoped files and, on Windows, run sandboxed commands with local approval. The owner asked to integrate it.

MuseLink is not a chat API. It exposes `GET /agent/v1/health`, `/roots`, `/list`, `/read`, `/write`, `/exec`, and `/client/identity` (verified from `core/api.rs` v0.3). The application's existing invariant is that model output is data and never authority.

## Decision
- Add a third provider setting, `muselink`, storing endpoint + token encrypted with the same AES-GCM scheme (AAD = `muselink`). Only HTTPS endpoints are accepted; loopback HTTP is not.
- A seat may **propose** a tool by emitting a strict marker: `[[MUSELINK:{"op":"read","root":"alias","path":"file.txt"}]]`. Proposals are parsed as data, validated (operation allowlist, no `..`, bounded lengths), and stored as `tool_requests` rows with status `pending`.
- No tool executes automatically. The owner sees pending requests in the UI and clicks **Izinkan** or **Tolak**. Only after approval does the server call MuseLink.
- Only `list` and `read` are implemented. `write` and `exec` are explicitly rejected so that no model output can modify or execute anything on the host in this version. Enabling them requires another ADR.
- Results are written back as system messages; every approval/denial is logged in the redacted audit log.

## Consequences
- The product gains verified local read capability without violating "model output is data".
- Approval is a deliberate owner action; prompts cannot grant authority.
- The integration depends on a third-party connector and Tailscale/Cloudflare tunnel; the owner controls its scope and must review terms and provenance.
- Read responses are capped at 2 MB in this build; larger files need chunking in a future version.
