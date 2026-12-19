# Changelog

All notable changes to **Majelis Muse Studio** are documented here.

## [6.10.0] - 2026-12-19

### Activity Rail Navigation Shell, 3-Layer Referral & Selective Integration of PRs #33–#35
- **Activity Rail & Full-Stage Views (`app/static/views.js`, `app/static/index.html`, `app/static/styles.css`):** Replaced the overloaded 468px `#agentsDrawer` with a 2-level shell: slim left Activity Rail (desktop) + 6-icon mobile bottom nav (`Chat`, `Agen`, `Kuota`, `Tim`, `Jaringan`, `Aman`), dedicated full-stage views, master-detail `Agen` workspace (4 tabs: `Profil`, `Kuota & Referral`, `Jaringan`, `Izin & Alat`), and focused `#agentsDrawer` strictly for Add/Edit Agent.
- **Fixed Hidden Proxy/WireGuard Tab Bug (`app/static/index.html`, `app/static/app.js`):** Moved `Pool Proxy HTTP / SOCKS5` and `Native WireGuard VPN Bridge` out of the `Organisasi` tab into their own `Jaringan` view; removed fragile `setupDrawerTabs()`.
- **Command Palette `Ctrl+K` & Toast Feedback (`app/static/palette.js`, `app/static/app.js`):** Added instant keyboard jump to rooms, agents, referral codes, views, and quick actions, plus non-blocking `#studioToast` feedback across full-stage pages.
- **3-Layer Referral & Read-Only Probe (`app/db.py`, `app/hub.py`, `app/muse_client.py`, `app/routes_workspace.py`):** Added additive + schema columns (`referral_code`, `referral_uses_left`, `referral_reward`, `referral_updated_at`), `set_account_referral()` / `parse_referral_report()` (supporting `CODE:`, `REFERRAL:`, `INVITE_CODE:`, `REFERRAL_CODE:` with placeholder rejection), `REFERRAL_MARKER = "[MAJELIS-REFERRAL]"` agent fallback, `PUT /api/accounts/{id}/referral` manual save/clear, `GET /api/accounts/{id}/referral/probe` read-only HTTP status diagnostics (no leaked cookies/bodies), region-matched `Accept-Language`, and expanded `REFERRAL_CANDIDATE_PATHS` (26 paths from PR #33, skipping false-positive HTML regex and silent auto-prompting).
- **Fixed `usage_summary()` Lookup Bug (`app/db.py`, `app/static/usage.js`):** Emitted both `id` and `account_id` plus referral metadata so mini quota bars and detail views match reliably.
- **Selective Typography & GPU-Only Motion (`app/static/styles.css`, `app/static/sw.js`):** Adopted `text-rendering: optimizeLegibility`, `orbDrift` ambient motion, `popIn` modal reveal, avatar hover spring, and smooth quota bar width transitions while avoiding wildcard `*` transitions, gradient shimmer, and list-item flicker. Bumped SW cache to `majelis-shell-v9`.
- **Tests (`tests/test_referral_v69.py`):** Added regression coverage for DB migration, manual referral save/clear, agent marker parsing (including placeholder rejection), sanitized endpoint probe, Activity Rail DOM separation, and zero `innerHTML` across all 6 JS modules.

## [6.9.0] - 2026-12-19

### Referral Muncul, Design Premium, Motion (PR #33–#35)
- Probe referral 21 jalur + halaman invite, kode tersimpan per akun, fallback agent otomatis.
- Tipografi Inter/system, hierarki, kartu/tombol polish.
- Motion: ambient drift, rise-in, modal spring, gradient shimmer, transisi tema, reduced-motion.

## [6.8.0] - 2026-12-19

### Audit Fixes for PRs #30–#32 (Referral, Remember Device, Avatar & Ruang Koordinasi)
- **Fixed DB Migration Crash (`app/db.py`):** Moved `avatar_image` column migration from `rooms` to `accounts` in `_ensure_columns()` so existing v6.7 databases upgrade cleanly without `OperationalError`.
- **Fixed Per-Account Auto-Approve (`app/db.py`, `app/hub.py`, `app/routes_workspace.py`):** Selected `a.auto_allow`, `a.org_role`, and `a.avatar_image` in `get_room_members()`, honored `member.auto_allow` inside `build_prompt()`, moved `/api/accounts/auto-allow-all` ahead of parametric routes, and added audit log events (`account.auto_allow`, `account.auto_allow_all`).
- **Fixed Coordination Room Creation & Broadcast (`app/static/app.js`, `app/routes_workspace.py`):** Read `r.room?.id` from `POST /api/rooms`, sent `{ title }` matching `DelegateIn` on `POST /api/broadcast` with honest error handling, and excluded `rejected` tasks from `/api/coordination` `open_tasks`.
- **Fixed Remember Device 30-Day Cookie (`app/static/app.js`, `app/routes_workspace.py`):** Forwarded `#rememberDevice` from `unlockStudio()` to `POST /api/auth/login` and respected `remember_device` on `POST /api/auth/setup` too.
- **Expanded Mascot Schema (`app/main.py`):** Added `panda`, `dog`, `frog`, `dragon` to both `MuseAccountIn` and `LoginCompleteIn`.
- **On-Disk Validated Avatar Storage (`app/avatar_utils.py`, `app/routes_workspace.py`, `app/hub.py`, `app/main.py`):** Strictly decodes base64 and verifies PNG/JPEG/WebP/GIF magic bytes, writes avatars to `data/avatars/<id>.<ext>`, serves them via `GET /api/accounts/{id}/avatar-image` (`Cache-Control: private, max-age=3600`), prevents multi-MB data URLs from bloating `/api/accounts` and `/api/rooms` SSE JSON, auto-saves generated avatar images & markdown-bold `**AVATAR:**` replies, and deletes avatar files on account removal.
- **Hardened Referral Parser & Credential Box (`app/muse_client.py`, `app/routes_workspace.py`, `app/static/app.js`):** Rejected generic/error `"code"` strings, forwarded `on_cookie_refresh` during referral checks, sanitized `credential-box` connector names against prompt injection, and replaced `window.prompt()` with an inline connector form.
- **UI & PWA Polish (`app/static/index.html`, `app/static/styles.css`, `app/static/app.js`, `app/static/sw.js`):** Replaced the dangerous `Auto-Approve Semua Akun` confirm-cancel footgun with explicit `Aktifkan Semua` / `Matikan Semua` controls, aligned `.org-grid.cols-2` (2×2) and `.mascot-picker` (5×2) with zero orphan buttons, split agent secondary actions into `.agent-sec-row`, rendered custom avatars in `renderStudioFloor()`, and bumped SW cache to `majelis-shell-v7`.

## [6.7.0] - 2026-12-18

### Core Resilience, Video Generation & Region-Lock Engine + Multi-WireGuard Bridge (Opsi 2)
- **Native Multi-WireGuard `sing-box` Bridge (No Docker):** New `app/wireguard_bridge.py` & `/api/wireguard` endpoints (`GET`, `POST /import`, `POST /reload`, `DELETE`) let owners paste WireGuard `.conf` profiles (ProtonVPN, Windscribe, Mullvad, Cloudflare WARP) to map 1 loopback SOCKS5 port (`127.0.0.1:10810+`) per account with **fail-closed routing (`final: "block"`)**, encrypted storage (`wg_tunnels`, included in atomic key rotation), automatic `proxy_pool` registration, and clean headless shutdown (zero zombie processes).
- **Region-Lock & Datacenter IP Intelligence:** Added `classify_ip_risk()` (detects datacenter/VPN ASNs vs residential ISPs + US/CA rollout region), `detect_region_lock_text()` (distinguishes IP vs account-level region lock on login and `/api/session`), and region-matched `Accept-Language` headers.
- **Hotfix Encrypted Proxy Resolution in Keepalive & Usage Sync:** `app/keepalive.py` and `MuseHub.sync_usage()` now use `hub.resolve_proxy(acct)` instead of masked `proxy_url`.
- **Automatic `Set-Cookie` Session Refresh (`hatch_vml` / `hatch_sess`):** Captures rotated `Set-Cookie` headers from `/api/session` and `/api/auth/check`, merges via `merge_cookie_updates()`, and persists re-encrypted cookies automatically.
- **Long-Running Video Generation & 150 MB Media Store:** Adaptive `poll_late_media` extends up to **300 seconds** when video intent is detected, raises `download_media` timeout to **120s**, allows up to **150 MB** for downloaded VM videos while keeping user uploads capped at 25 MB, and adds a 1-click **"Tarik Media"** button (`POST /api/rooms/{room_id}/messages/{msg_id}/pull-media`) to fetch delayed videos without spending tokens.
- **Smart Quota & Video-Limit Auto-Failover + Anti False-429:** Adaptive chat history polling (`1.5s → 4.0s`), `429` `Retry-After` exponential backoff, and automatic failover to the healthiest alternate account with highest remaining quota when an account hits quota/video limits.
- Bumped Service Worker cache to `majelis-shell-v6`.

## [6.6.0] - 2026-12-17

### Security & Networking (Proxy/VPN Hardening — Paket A)
- **Fixed WebSocket (`wss://`) Proxy Bypass:** `build_curl_proxies()` in `app/proxy_utils.py` now populates `http`, `https`, `ws`, `wss`, and `all` schemes plus `CurlOpt.HTTPPROXYTUNNEL` for HTTP proxies so `wss://hatch.metaaivm.com/v1/noise` never leaks out the host IP.
- **Fixed SOCKS5 DNS Leak:** Automatic `socks5://` → `socks5h://` normalization enforces remote DNS resolution across HTTP, WebSocket, and Exit-IP probes.
- **Encrypted Account Proxies & Credential Masking:** Account proxies are now stored in `accounts.encrypted_proxy` (AES-256-GCM with AAD `acct-proxy:<id>`) while `GET /api/accounts` and `GET /api/rooms` strictly emit masked URLs (`scheme://***@host:port`); editing an account preserves its encrypted proxy when the masked placeholder is unchanged.
- **Atomic Key Rotation for Proxy Pool:** `POST /api/security/rotate-key` now atomically re-encrypts `accounts.encrypted_secret`, `accounts.encrypted_proxy`, and `proxy_pool.encrypted_url` together via `SecretStore.rotate_items()`.
- **Immediate Tunnel Reset on Assign:** `POST /api/accounts/{id}/assign-proxy` now drops the cached `MuseAccountClient` immediately (`await hub.drop_client`) so traffic switches to the newly assigned proxy without restarting.
- **Playwright Auto-Login Proxy, WebRTC Anti-Leak, Timezone Matching & SOCKS5 Auth Bridge:** `BrowserLoginManager.start()` accepts `proxy_url` / `proxy_id` / `region`, disables non-proxied WebRTC UDP, matches browser `timezone_id`/`locale` to the proxy region, and runs an ephemeral local `Socks5AuthBridge` (RFC 1928/1929) whenever Chromium needs authenticated SOCKS5.
- **Exit-IP Diagnostics & Same-IP Warm Cap (`≤2` accounts/IP):** Added `POST /api/proxies/{id}/test` and upgraded `POST /api/accounts/{id}/proxy-test` + Proxy Pool UI with real Exit IP, country, ISP, latency, `socks5h` DNS status, and Same-IP collision warnings.
- Bumped Service Worker cache to `majelis-shell-v5`.

## [6.5.0] - 2026-12-17
### Changed
- **Button Placement & Spatial Ergonomics (Law of Proximity)**:
  - Removed destructive `Hapus Ruang` from top-right topbar; added contextual per-room hover actions (`⚙` Settings & `🗑` Delete) directly beside each room in the left sidebar `RUANG KERJA` list, plus a clean topbar `⋯` popover menu (*Atur Ruang*, *Reset VM*, *Ekspor .md*, *Hapus Ruang*).
  - Simplified active room topbar right side to 2 controls (`Meja Kerja` + `⋯`), moved sidebar collapse `⇤` into sidebar header (with expand `⇥` appearing only when collapsed), and grouped `+ Baru` + `💬 Diskusi` right on the `RUANG KERJA` header.
  - Simplified Agent Cards in Drawer to `Edit`, `Uji VM`, and a `⋯` popover (*Wake VM*, *Tes Proxy*, *Hapus Agen*); grouped Organization buttons into *Operasional* and *Administrasi*; routed footer `#statusBtn` to the `Keamanan` drawer tab.
  - **Composer Alur Varian 1**: Replaced the 5-button chip row with a compact 1-pill `#modeSelect` dropdown next to the composer estimate.
### Fixed
- **Zero-Overflow Responsive Consolidation (`styles.css`)**: Merged duplicate media queries, removed ~80 lines of dead Studio Floor CSS, fixed desktop `#mobileRailBtn` leakage, fixed `≤820px` drawer right-edge clipping, added mobile welcome menu button, upgraded tablet/mobile Meja Kerja sheet with backdrop + close `✕`, made Markdown tables horizontally scrollable inside chat bubbles, and raised sidebar agent quota pane height (`36vh`).

## [6.4.0] - 2026-12-17
### Changed
- **Compact Member Strip (Replaces Bulky Studio Floor)**: Replaced the tall Studio Floor card with a 1-line member roster strip (`member-strip`), freeing ~180px of vertical chat space while keeping 1-click `@tag`, live thinking/typing state, round badge, and relay banner.
- **Always-Visible Quota Placement**: Added mini quota progress bars directly under each agent in the left sidebar (`AGEN MUSE.AI`) plus a dedicated **Kuota** tab (`#deskUsagePanel`) in the right Workspace Desk so quota is visible without opening the drawer.
- **UI Polish (#28, #29)**: Custom slim scrollbars, horizontal scrollable drawer tabs, responsive inputs, and synced sidebar badge `STUDIO v6.4`.
### Fixed
- **Agent Feature Buttons (`Kuota / Status / Goal / Jadwal / VM`)**: Fixed bug where clicking any of the 5 buttons wrote output into the hidden `#usagePanel` in another tab; results now render immediately in an inline `.agent-feature-out` card right below the clicked agent's buttons.
- **Instant Non-Blocking Quota Display**: `loadUsage()` reads `GET /api/usage` immediately (showing saved official snapshots + local estimates without blocking on 6 failing direct-sync HTTP probes), with explicit **Coba Sync Langsung** and **Perbarui via Agent** buttons.

## [6.3.0] - 2026-12-17
### Added
- **Attachment Preview, Delete & 25 MB Guard** (#27): Image/video thumbnails in composer tray, `DELETE /api/rooms/{room_id}/attachments/{att_id}` with ref-counted SHA-256 file cleanup, topbar Delete Room action, collapsible sidebar, compact/large Studio Floor toggle, unified form design system, and PWA shell (`manifest.webmanifest`, `sw.js`, `icon.svg`).
- **Delta Prompt & Diskusi Antar Agent** (#26): Persistent-session delta prompt trimming + 1-click *Diskusi Antar Agent* (Majelis 3-phase) room launcher.
- **Skill Center Grid Polish** (#25): Responsive Skill Center row alignment.
### Fixed
- **Delta Prompt Live Activation (`app/hub.py`)**: Match `sender_kind in ("muse", "agent")` and `status == "done"` so delta prompt trimming actually activates for real `muse` messages and never truncates history on `streaming`/`error` placeholders.
- **PWA Service Worker Cache Hygiene (`app/static/sw.js`)**: Only cache same-origin `res.ok` responses (`majelis-shell-v2`), preventing `404`/`500` error pages from polluting offline cache.

## [6.2.0] - 2026-12-17
### Added
- **Proxy/VPN Pool (US-first) & Per-Account Proxy Testing** (#20, #21): Encrypted proxy pool with 1-IP-per-account assignment, per-account proxy visibility + live test button, and owner VPN setup guide.
- **Paket H Security Governance & Media Dedup** (#13): `SECURITY.md`, GitHub CodeQL workflow, Dependabot config, and SHA-256 attachment deduplication (`by-hash/...`).
- **UI & Markdown Upgrades** (#14, #24): Section tabs in Agents Drawer (`Agen / Kuota / Org / Keamanan`), keyboard Focus Trap (`Tab`/`Shift+Tab`) in Drawer & Modals, and safe DOM Markdown rendering for tables, blockquotes, and `https?://` links.
- **Zero-Token Direct Quota Sync** (#12): Quota button queries Muse gateway directly without burning agent turns.
### Fixed
- **Audit Fase 1–2 Hardening** (#22): Explicit WAL lock-cache invalidation, `sec-fetch-site: cross-site` CSRF guard, SSE `Last-Event-ID` replay buffer, SQLite-persisted login rate-limit, and account/room memory cleanup.
- **SSE Fresh-Connect Replay Guard**: Skip stale buffer replay when `last_event_id == 0` (fresh page loads) while preserving missed-event replay on reconnect (`last_event_id > 0`).
- **Drawer Tab Consistency**: Apply initial active tab filter (`agen`) on drawer open, keep `#drawerStatus` visible across all tabs, and isolate inner Cookie/Email tab pills from drawer section tabs.

## [6.1.1] - 2026-12-17
### Security
- **Fix P0 Auth Bypass (`/api/auth/setup`)**: `/api/auth/setup` is now allowed unauthenticated ONLY during initial setup (`setup_required()`); once a studio password is active, changing or resetting it requires a valid authenticated session cookie (`401` otherwise).
- **Crash-Safe Key Rotation (`SecretStore`)**: `decrypt()` automatically verifies and promotes a staged `.key.new` via AES-GCM+AAD if a crash occurred between SQLite commit and `os.replace`; `POST /api/security/rotate-key` also drops cached in-memory account clients after rotation.
- Paket G (audit Astra P0): lock password wajib secara default (428 sampai setup; opt-out `MAJELIS_ALLOW_NO_LOCK=1`), kunci enkripsi dari `MAJELIS_SECRET_KEY`/`MAJELIS_KEY_PATH`, rotasi kunci atomik re-encrypt semua akun, tes isolasi AAD lintas akun.
### Changed
- **Setup Password Modal (`#setupModal`)**: Replaced plaintext `window.prompt(...)` with a masked frosted-glass password setup modal with confirmation & inline validation; preserved spaces in password inputs to match backend policy.

## [6.1.0] - 2026-12-17
### Added
- Paket F (sapuan Facebook): latensi per akun dari keepalive, ringkasan pool siap/abnormal/cooldown + kuota tertinggi, brief semalam + laporan pagi.
- Paket C closed-loop delegation: task codes, expected-output contract, result returns to review, mandor accept/rework (max 2, then stuck)/reject.
- Paket D persistent employees (identity/soul/memory/skills, switch account), tiered API keys (read/generate/staff) with /v1 employees+tasks, broadcast.
- Paket E quota thresholds + Smart Switch routing, per-account circuit breaker cooldown, approval records + auto-allow kill switch, health score with shared-proxy/needs-login flags.

## [6.0.0] - 2026-12-17
### Added
- AI organization: mandor/karyawan roles per account, mandor-to-karyawan task delegation dispatched to the assignee direct room, Skill Center templates (coding/video/desain/marketing/research/mandor) + Skill Builder custom templates applied to accounts, monitoring dashboard, per-account proxy/VPN test, Account Creator wizard (owner signup + cookie import), developer tools panel, usage panel split into `static/usage.js`, pinned `requirements.lock`.
- Direct Muse feature reads over the gateway (status/goals/schedules/VM/skills/connectors) with no agent turn and no token cost; protocol-health error classification (auth/protocol/busy/network) in keepalive and API errors; rolling topic summary replaces the blind history cut in prompts.
### Added
- Token usage per account: local chars/4 estimate ledger with today/7d/30d/total windows and 14-day bars in the agents drawer, plus official quota snapshots reported by the agent itself via subscription-status (Muse reports usage against allowance, not exact token balance).
- Muse feature actions per agent (Kuota/Status/Goal/Jadwal/VM) sent to its direct room.
- Auto-Allow per room (default off): routine reversible agent actions pre-approved in prompt, Majelis decisions auto-approved into tasks; payment/sending/deletion still require explicit owner approval.

### Added
- Majelis v6.1: per-room synthesizer choice, reply budget (full 2N+1 / lean N+1 / minimal 2) with visible estimate in composer and room settings, and a Disent section in synthesis recorded on the decision board and Markdown export. Additive DB migration for existing databases.

### Added
- Approving a Majelis decision materializes its next steps as board tasks (assignee: synthesizer), atomically and exactly once.
### Changed
- CI: actions/checkout v7 + actions/setup-python v7 (Node 20 deprecation gone), pip-audit gate on runtime + login requirements.

### Added
- Majelis v6 deliberation mode: Usulan -> Kritik -> Sintesis phases, structured synthesis parsed into a decision board, owner approve/reject gate (once only, 409 after), decisions in Markdown export, ADR-0008.

### Fixed
- Audit hardening: loopback Host validation + same-port Origin + CSP/CORP, UUID account IDs (was per-process `hash()`), cookie-parser secret-echo removal and header-injection validation, extension-derived attachment MIME + `is_relative_to` path guard, streamed upload cap with room check first, parameterized scrypt n=2^17 + rehash + login rate-limit + session revocation, bounded room turn queue with stop-cancels-queued, per-account turn lock, placeholder finalization on decrypt failure, transactional SQLite unit-of-work with one-time versioned migration + pre-migration backup, scheduler parse errors as 422 with logged ticks, backup key warning + 0600, prompt head/tail budget with dedupe, cross-room attachment/artifact scoping, full-history export, member/proxy validation, no external fonts, optional Playwright dependency, pinned requirement ranges, CI permissions/concurrency/ruff.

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
