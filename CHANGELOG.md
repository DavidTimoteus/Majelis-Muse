# Changelog

All notable changes to **Majelis Muse Studio** are documented here.

## [5.0.0] - 2026-12-16
### Added
- **VM Attachments & Generated Media Sync**: Inline images (`≤ 3.5 MB`) and `/fs/write` file upload to Muse VMs, plus automatic `/media/raw/...` download (with late media watcher) for Muse-generated images/videos.
- **Multi-Step 2FA Authenticator App Login**: Headless Playwright login detects secondary TOTP/password screens and prompts in-drawer without closing the session.
- **Auto-Reconnect & Session Keepalive**: Tunnel retry-once on disconnect or HTTP `502/503/504` with automatic VM wake; periodic background keepalive backfills missing `vm_id`.
- **Workspace Productivity**: In-place agent editing, Deliverables Task Board (`todo -> running -> done`), Pinned Artifacts, member relay reordering (`↑`/`↓`), Reset VM Sessions, Export `.md`, and message actions (Copy / Pin / Retry).
- **Safe DOM Markdown**: Zero-`innerHTML` Markdown renderer with fenced code blocks and 1-click copy.
- **Security Hardening**: `nosniff`, `DENY`, `no-referrer`, `COOP` headers, loopback `Origin` CSRF guard, and optional `scrypt` Studio Password Lock.
- **UI/UX Polish**: 2-zone Studio Floor (*Zona Meja Kerja* + *Pojok Santai `Zzz`*), WCAG AA Daylight contrast, `Escape` focus management, incremental message DOM updates, and responsive mobile slide-out rail.

## [4.0.0] - 2026-12-15
### Changed
- Rebuilt UI into **Majelis Muse Studio** — 100% pure `muse.ai` Cozy Frosted Glass workspace (Daylight & Twilight themes), bespoke SVG mascots, Living Studio Floor, and Workspace Desk.
- Fixed live `muse.ai` wire protocol (`/api/auth/check`, `/api/hatch/token`, `/api/hatch/vm/wake`, `ServiceResponse` protobuf field #1, `{ok, result}` envelope unwrapping).

## [3.0.0] - 2026-12-15
### Changed
- Focused architecture exclusively on multi-account `muse.ai` collaboration with direct `Noise_XX` encrypted tunnels.
