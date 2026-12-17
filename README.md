# Majelis Muse Studio

> **100% Native Multi-Account `muse.ai` Agent Workspace** — connect multiple `muse.ai` accounts into one local-first collaborative studio with encrypted `Noise_XX` VM tunnels, live 2-zone Studio Floor, multi-round discussions, relay pipelines, attachments & media sync, deliverables board, and cozy frosted-glass UI.

![CI](https://github.com/DavidTimoteus/Majelis-Muse/actions/workflows/ci.yml/badge.svg)
![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab.svg)

---

## Highlights (v5.0)

- **100% Pure `muse.ai` Protocol Engine**
  - Direct `Noise_XX_25519_AESGCM_SHA256` encrypted WebSocket tunnel (`wss://hatch.metaaivm.com/v1/noise`) with multi-chunk protobuf reassembly and Chrome TLS impersonation (`curl_cffi`).
  - Auto-reconnect retry on HTTP `502/503/504` or dropped tunnels with automatic `/api/hatch/vm/wake`.
  - Background **Session Keepalive** that refreshes active sessions and automatically backfills missing `vm_id`s.
  - Supports both **Cookie import** (raw header, JSON, Cookie-Editor array, Netscape `cookies.txt`) and **headless Playwright Email/OTP + Multi-Step 2FA Authenticator App** login.
- **Attachments & Generated Media Sync**
  - Send images (`≤ 3.5 MB` inline base64) and documents (uploaded to VM via `POST /fs/write`) directly to `muse.ai` VMs.
  - Automatically downloads Muse-generated images, videos, and files over `/media/raw/...` (including late-arriving media) and attaches them to the workspace stream.
- **Multi-Agent Orchestration**
  - **Majelis 3 Fase** (Usulan → Kritik → Sintesis): synthesis is parsed into a decision board; only the owner can approve/reject, execution never starts from discussion alone (ADR-0008).
  - **Rapat Diskusi 2x** (`A → B → A → B`) with live round tracking (`PUTARAN 1/2`, `PUTARAN 2/2`).
  - **Estafet Relay** (`A → B → C`) with customizable member ordering (`↑` / `↓`).
  - **Giliran 1x**, **Manual `@tag`**, and **1-on-1 Direct Desk**.
- **Living Studio Floor & Workspace Productivity**
  - **2-Zone Studio Floor**: *Zona Meja Kerja* (animated SVG mascots with live thinking/typing speech bubbles) + *Pojok Santai (`Zzz`)* with 1-click **Wake VM**.
  - **Workspace Desk**: Shared Brief, **Deliverables Task Board** (with 1-click **Jalankan**), **Pinned Artifacts**, Shared Files, and Recurring Schedules.
  - **Safe DOM Markdown** renderer (zero `innerHTML`, syntax-framed code blocks with 1-click copy), per-message **Copy / Pin / Retry**, **Reset VM Sessions**, and 1-click **Export `.md`**.
- **Local-First Security**
  - Strictly bound to loopback (`127.0.0.1`).
  - Muse cookies encrypted at rest with **AES-GCM** (`data/secret.key`, AAD per account).
  - Security headers (CSP `default-src 'self'`, `nosniff`, `X-Frame-Options: DENY`, `no-referrer`, COOP/CORP) + loopback `Host` validation (DNS-rebinding guard) + same-port loopback `Origin` CSRF guard. No external fonts/CDN.
  - **Studio Password Lock (wajib secara default)** (parameterized `scrypt` n=2^17 with legacy rehash, min 8 chars, login rate-limit, session revocation on password change; `HttpOnly; SameSite=Strict` cookie, opt-out eksplisit `MAJELIS_ALLOW_NO_LOCK=1`; kunci enkripsi bisa dari `MAJELIS_SECRET_KEY`/`MAJELIS_KEY_PATH` dan dirotasi via `/api/security/rotate-key`).

---

## Architecture

```mermaid
flowchart LR
    UI["Browser UI (Vanilla ES Modules + Safe DOM Markdown + SSE)"]
    API["FastAPI Backend (127.0.0.1:8765)"]
    HUB["MuseHub Orchestrator + Scheduler + Keepalive"]
    DB[("SQLite WAL (data/musehub.db)\nAES-GCM Encrypted Cookies")]
    GW["Noise_XX + Protobuf Tunnel (curl_cffi)"]
    VM1["muse.ai VM #1"]
    VM2["muse.ai VM #2"]

    UI <-->|"REST + SSE"| API
    API --> HUB
    HUB <--> DB
    HUB --> GW
    GW <-->|"WSS Encrypted"| VM1
    GW <-->|"WSS Encrypted"| VM2
```

---

## Quickstart

### 1. Prerequisites
- Python **3.12+** (tested on 3.12, 3.13, and 3.14)
- One or more `muse.ai` accounts

### 2. Install & Run

```bash
git clone https://github.com/DavidTimoteus/Majelis-Muse.git
cd Majelis-Muse

python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
python run.py
```

Open **`http://127.0.0.1:8765`** in your browser.

> Optional: headless Email/OTP auto-login needs `pip install -r requirements-login.txt` then `playwright install chromium`. Cookie import works without it.

### 3. Database Backup

```bash
python run.py --backup
```

Creates a consistent SQLite `VACUUM INTO` snapshot plus encryption key backup inside `data/backup/`.

---

## Project Structure

```text
Majelis-Muse/
├── app/
│   ├── main.py              # FastAPI app, lifespan, SSE, accounts, rooms, schedules
│   ├── routes_workspace.py  # Tasks, pinned artifacts, export .md, reset VM, lock wajib
│   ├── hub.py               # Multi-agent orchestration, media sync, prompt builder
│   ├── muse_client.py       # Noise_XX gateway, curl_cffi TLS, /fs/write, /media/raw
│   ├── muse_noise.py        # Pure-cryptography Noise_XX_25519_AESGCM_SHA256
│   ├── muse_proto.py        # Code-built Hatch Noise protobuf descriptors
│   ├── muse_login.py        # Headless Playwright Email/OTP + 2FA TOTP login
│   ├── muse_cookies.py      # Multi-format cookie parser & masker
│   ├── keepalive.py         # Background session keepalive & vm_id backfill
│   ├── scheduler.py         # Recurring workspace discussion runner
│   ├── security.py          # Security headers, Origin CSRF guard, scrypt lock wajib
│   ├── db.py                # SQLite WAL persistence & idempotent migrations
│   ├── crypto.py            # AES-GCM secret store
│   ├── attachments.py       # Path-traversal safe local upload store
│   ├── events.py            # In-process SSE pub/sub event bus
│   └── static/              # Cozy Frosted Glass UI (index.html, styles.css, app.js, mascots.js, markdown.js)
├── tests/
│   └── test_muse_hub.py     # Unit, protocol, orchestrator, API, security & UI tests
├── run.py                   # Loopback launcher & backup utility
└── requirements.txt
```

---

## Testing

```bash
python -m unittest discover -s tests -v
```

---

## Credits & License

Protocol details informed by `nikships/muse-cli` (MIT) and community documentation around `chungvpn/musehub` (no license detected on GitHub; no code copied).

Licensed under the [MIT License](LICENSE).
