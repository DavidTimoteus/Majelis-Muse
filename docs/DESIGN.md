# System Design — Majelis AI

**Versi:** 1.0  
**Tanggal:** 2026-11-30  
**Dokumen terkait (semua di folder `docs/`):** `PRD.md`, `SPEC.md`, `THREAT-MODEL.md`, `MUSE-BRIDGE.md`, `ADR-0001-local-first-fastapi.md`, `ADR-0002-provider-boundary-and-secrets.md`

---

## 1. Prinsip Desain

1. **Satu origin, satu proses.** API dan UI dilayani oleh FastAPI yang sama; tidak ada CORS dan tidak ada rantai pasok frontend.
2. **Loopback sebagai batas keamanan.** Startup menolak bind selain `127.0.0.1`, `localhost`, atau `::1`.
3. **Kredensial tidak pernah melintas ke browser.** Server menyimpan ciphertext AES-GCM dan mengembalikan status saja.
4. **Model output adalah data.** Tidak ada `eval`, `innerHTML`, SQL dari model, atau aksi atas nama model.
5. **Durabilitas sebelum eksekusi.** Pesan dan task ditulis lebih dulu; restart tidak memutar ulang panggilan berbayar.
6. **Kegagalan terlihat.** Tidak ada fallback diam-diam, tidak ada jawaban demo, tidak ada status "connected" tanpa uji live.

---

## 2. Arsitektur

```mermaid
flowchart LR
    B[Browser: HTML/CSS/JS statis] -->|same-origin + cookie + CSRF| F[FastAPI :8765 loopback]
    F --> D[(SQLite WAL)]
    F --> K[(secret.key AES-GCM)]
    F --> M[MuseClient: OpenAI-compatible]
    F --> G[GeminiClient: REST native]
    M --> GW[Gateway Muse milik pemilik]
    G --> GO[Google Generative Language API]
```

### Komponen Python

| Modul | Tanggung jawab | Batas |
|---|---|---|
| `app/main.py` | App factory, lifespan, rute, middleware header, same-origin enforcement | Tidak pernah mengembalikan kredensial |
| `app/auth.py` | scrypt, session, CSRF hash, throttle login | Tidak menyimpan session di browser storage |
| `app/database.py` | Skema, seed, CRUD, recovery | Hanya menerima/menyimpan ciphertext |
| `app/crypto.py` | AES-GCM, kunci lokal eksklusif | Kunci tidak pernah dicetak atau dikirim |
| `app/providers.py` | Parsing SSE/JSON, validasi URL, adapter HTTP, redaksi error | Tidak ada fallback; redirect mati |
| `app/orchestration.py` | FIFO per ruang, klasifikasi, pipeline, step persisten | Tidak mengarang artefak |
| `app/domain.py` | Definisi kursi/ruang, skema input, susunan konteks | Konteks dibatasi panjangnya |
| `app/static/` | UI dependency-free, tiga kolom, aksesibel | `textContent` untuk teks model |

---

## 3. Model Data

```mermaid
erDiagram
    USERS ||--o{ SESSIONS : has
    SESSIONS ||--o{ LOGIN_ATTEMPTS : throttle
    ROOMS ||--o{ ROOM_MEMBERS : contains
    SEATS ||--o{ ROOM_MEMBERS : joins
    ROOMS ||--o{ MESSAGES : holds
    ROOMS ||--o{ TASKS : queues
    TASKS ||--o{ TASK_STEPS : records
    MESSAGES }o--o| TASKS : linked
    MESSAGES }o--o| TASK_STEPS : linked
    ROOMS ||--o{ ROOM_MEMORY : notes
    CORE_MEMORY ||--|| OWNER : single
    PROVIDER_SETTINGS ||--|| PROVIDER : muse|gemini
```

Tabel penting:

- `users(id, username UNIQUE, password_hash, display_name, created_at)`
- `sessions(session_id PK, user_id FK, csrf_hash, created_at)`
- `provider_settings(provider_type PK, endpoint, model_id, enabled, encrypted_credential BLOB, hint, updated_at)`
- `tasks(id, room_id FK, original_prompt, mode, status, created_at, started_at, completed_at, error_message)`
- `task_steps(id, task_id FK, step_order, seat_id, seat_name, artifact, status, error_message, UNIQUE(task_id, step_order))`
- `messages(id, room_id FK, speaker_id, speaker_name, content, kind, timestamp, task_id, step_id)`

Status task: `queued → running → completed | failed`. Status langkah: `running → completed | failed`.

---

## 4. Alur Permintaan

### 4.1 Autentikasi

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as FastAPI
    participant DB as SQLite
    U->>A: POST /api/setup (username, password, nama)
    A->>DB: INSERT user (scrypt hash)
    U->>A: POST /api/login
    A->>DB: cek throttle + verify hash
    A->>DB: INSERT session(sid, csrf_hash)
    A-->>U: cookie HttpOnly + csrf_token (body)
    U->>A: GET /api/csrf (setelah reload)
    A-->>U: csrf_token dari memori server / regenerate
```

### 4.2 Pesan dan Pekerjaan

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as API
    participant Q as Room Queue
    participant O as Orchestrator
    participant P as Provider
    U->>A: POST /api/messages + CSRF
    A->>A: INSERT message + INSERT task(queued)
    A-->>U: 202 task_id
    Q->>O: process_task(task_id)
    O->>P: klasifikasi JSON (Muse)
    P-->>O: {"mode":"work"}
    O->>P: artefak per step berurutan
    P-->>O: teks atau error teredam
    O->>A: UPDATE step + task + message
    U->>A: polling /api/tasks/{id}
```

---

## 5. Pipeline Kerja

Urutan implementasi di `app/orchestration.py`:

```text
[sebutan @Kursi]        → satu step kursi itu
[panggil semua]         → semua anggota berurutan, gagal tidak menghentikan
[auto]                  → klasifikasi Muse (strict JSON)
   ├─ casual            → satu balasan Muse, TANPA step kerja
   └─ work              → Arya → Bayu → Darma → Bayu → Danu
                           → [Nara jika visual] → Baskara
                           → [Gemini jika enabled] → Darma → Muse
```

Konteks setiap panggilan disusun `app/domain.build_context`:
Core Memory (ditandai "bukan izin") → persona kursi → memori ruang → transkrip terakhir (≤30) → input saat ini.

---

## 6. API Surface

| Method | Path | CSRF | Fungsi |
|---|---|---|---|
| GET | `/`, `/setup`, `/login`, `/health` | — | Halaman dan health |
| GET | `/api/session` | — | Status setup/auth |
| POST | `/api/setup`, `/api/login`, `/api/logout` | logout | Session |
| GET | `/api/csrf` | — | Ambil/regenerasi token CSRF |
| GET/POST/DELETE | `/api/rooms`, `/api/rooms/{id}` | mutasi | Ruang |
| GET | `/api/rooms/{id}/messages` | — | Riwayat |
| POST | `/api/messages` | ya | Kirim pesan → 202 + task_id |
| GET | `/api/tasks`, `/api/tasks/{id}`, `/api/tasks/{id}/steps` | — | Jejak kerja |
| GET/PUT | `/api/core-memory` | PUT | Memori inti |
| GET/POST/DELETE | `/api/rooms/{id}/memory[/{note}]` | mutasi | Memori ruang |
| GET/POST/DELETE | `/api/providers[/{type}]` | mutasi | Pengaturan penyedia |
| POST | `/api/providers/{type}/test` | ya | Uji koneksi live |
| GET | `/api/seats` | — | Daftar kursi |

Semua rute `/api/*` selain session/setup/login/health/csrf mensyaratkan session valid.

---

## 7. Desain Keamanan

| Ancaman | Kontrol implementasi |
|---|---|
| Session fixation / CSRF | Token acak, cookie HttpOnly+SameSite, hash CSRF per session, pengecekan Origin |
| Brute force | 5 gagal / 15 menit per username |
| XSS dari model | `textContent`, CSP tanpa `unsafe-inline`, tidak ada `innerHTML` |
| SQL injection | Semua query parametrized |
| SSRF | `validate_provider_url`, DNS resolve → semua IP harus global, redirect mati, timeout 30s, batas 2 MB |
| Kebocoran kunci | AES-GCM, kunci terpisah, respons hanya status+hint, error diredam |
| Replay job | Startup menandai task berjalan `interrupted_by_restart` |
| Prompt injection | Konteks ditandai sebagai data; tidak ada tool/eksekusi; izin di kode |
| Clickjacking | `X-Frame-Options: DENY`, CSP `frame-ancestors 'none'` |

Lihat `docs/THREAT-MODEL.md` untuk STRIDE penuh dan risiko residual.

---

## 8. Desain UI

- **Layout:** grid tiga kolom (280px / 1fr / 280px), header chat menempati dua baris di tengah.
- **Breakpoint:** 1200px (kolom 240px), 900px (tumpuk), 600px (padding dan lebar pesan disesuaikan).
- **Tema v2:** monokrom gelap presisi — canvas `#090a0c`, panel `#101215`, hairline `rgba(236,240,247,.07)`, teks `#f3f5f7`, aksen tunggal `#6b74d6`. Tanpa gradient, glass, side-stripe, atau emoji ikon.
- **Komponen:** daftar ruang, area chat, input multiline, daftar kursi, editor Core Memory, catatan ruang, modal pengaturan dan ruang baru.
- **Aksesibilitas:** `aria-label`, `role="dialog"`, fokus terlihat, Enter/Shift+Enter, `prefers-reduced-motion`.
- **Status:** indikator penyedia, loading, error, dan empty state; tidak ada data dummy.

---

## 9. Penanganan Error dan Observabilitas

- Error penyedia dibatasi 400 karakter, disamarkan (kunci, Bearer, api_key), lalu disimpan di `task_steps.error_message` dan `tasks.error_message`.
- Klasifikasi gagal parse → casual **hanya jika** penyedia menjawab; kegagalan transport → task `failed`.
- Tidak ada logging body permintaan, kata sandi, atau kunci mentah.
- `access_log` Uvicorn dimatikan di `run.py` untuk mengurangi jejak data sensitif di URL.

---

## 10. Strategi Pengujian

| Lapisan | File | Cakupan |
|---|---|---|
| Parser & URL | `tests/test_providers.py` | SSE/JSON/Gemini, redaksi, validasi SSRF, adapter dengan `MockTransport` |
| Keamanan | `tests/test_auth.py` | scrypt, session, CSRF, throttle, expiry |
| Persistensi | `tests/test_database.py` | skema, seed, memory, ciphertext, recovery |
| Orkestrasi | `tests/test_orchestration.py` | sebutan, grup, urutan step, visual, Gemini, kegagalan |
| API | `tests/test_api.py` | setup/login/CSRF, kunci tidak bocor, task, header, bind guard |
| UI | `tests/test_ui.py` | kontrak statis DOM/CSP/responsif/a11y |

Runner: `py -3.14 -m unittest discover -s tests -v`. Semua pengujian offline; penyedia nyata hanya diuji pemilik melalui tombol Test Connection.

---

## 11. Operasional

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
py -3.14 run.py
# buka http://127.0.0.1:8765
```

- Data: `data/majelis.db`, `data/secret.key` — keduanya wajib dibackup bersama; jangan commit (lihat `.gitignore`).
- Gate struktural: `sentrux gate X:\majelis-ai` (baseline aktual: quality 7020, 0 cycle, 0 god file, coupling 0). Ambang regresi: penurunan >2% atau cycle/god file/coupling >0.
- Indeks semantik opsional: `ccc index` setelah perubahan kode.

---

## 12. Keputusan yang Tidak Boleh Diubah Tanpa ADR Baru

- Bind publik / multi-user / CORS.
- Menyimpan kredensial plaintext atau mengembalikannya ke UI.
- Mengimpor cookie/sesi akun Muse atau mengotomatisasi login.
- Memberi model alat eksekusi atau menulis memori otomatis.
- Mengganti runner tes dari `unittest` ke framework lain.

---

## 13. Pembaruan v1.1 — implementasi aktual

- **Keamanan:** scrypt `n=131072,r=8,p=1` + `maxmem=200 MiB`, format hash berparameter dan rehash saat login; cookie `SameSite=Strict`; Origin mutasi wajib `http://127.0.0.1:8765`; token setup 32 byte dicetak ke konsol, sekali pakai, kedaluwarsa 30 menit.
- **Skema:** `schema_version=3` dengan migrasi additif (`tool_requests` ditambahkan di v1.2); `sessions.expires_at`/`last_seen_at` (idle 8 jam); `tasks.deadline_at`/`classification`/`classification_failed`/`is_visual`; indeks `idx_attempts`, `idx_tasks_room`, `idx_messages_room`; `UNIQUE(task_id, step_order)`.
- **Konteks:** kontrak artefak dan anggaran 24.000 karakter — ADR 0004. Urutan pemangkasan: transkrip → artefak → catatan ruang; inti dan prompt tidak dipangkas.
- **Siklus task:** cancel/retry/deadline/konkurensi — ADR 0005. Group call hanya `@semua`.
- **API baru:** `PUT /api/rooms/{id}`, `PUT /api/seats/{id}`, `GET /api/providers/{type}/models`, `POST /api/tasks/{id}/cancel`, `POST /api/tasks/{id}/retry`, `?after_id=` pada pesan.
- **Log:** `data/app.log` berputar 5×1 MB; peristiwa `setup_ok`, `login_ok/fail`, `password_rehashed`, `task_created`, `task_cancelled`, `task_retried`, `provider_test`, `startup`. Tanpa badan permintaan atau kredensial.
- **CSP eksplisit:** `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'`, ditambah COOP/CORP same-origin.
- **Backup:** gunakan `VACUUM INTO` agar salinan WAL konsisten, bersama `data/secret.key`:
  `py -3.14 -c "import sqlite3;c=sqlite3.connect(r'data\majelis.db');c.execute(\"VACUUM INTO 'data\\backup\\majelis.db'\")"`
- **Gate:** ambang regresi = penurunan skor > 2% dari baseline, atau cycle/god file/coupling > 0. Skor `sentrux gate` adalah metrik komposit, bukan persentase kelulusan fungsional.
- **Deviasi sadar:** kunci ruang tetap slug (`#umum`) bukan integer PK agar data dan API yang sudah ada tidak rusak; perilaku setara dengan id kanonik.
- **Identifier SQL internal:** tiga f-string SQL di `database.py` (`_columns`, `_ensure_column`, daftar tabel di `update_room`) hanya memakai nama tabel/kolom dari konstanta kode, bukan input pengguna. Semua nilai pengguna tetap parametrized.

## 14. Tema v2 dan koneksi muse.ai

- **Tema:** "modern seamless" berbasis pola Linear (permukaan achromatic `#090a0c`/`#101215`, border `rgba(236,240,247,.07)`, satu aksen `#6b74d6`). Tanpa gradient text, glassmorphism, side-stripe, atau kartu identik. Transisi hanya `background-color`/`color`/`border-color` ≤160 ms dengan ease-out, dan dimatikan pada `prefers-reduced-motion`. Font lokal sistem + monospace, tanpa CDN.
- **Nama yang diedit:** nama kursi (`PUT /api/seats/{id}`) dan nama ruang (`PUT /api/rooms/{id}`) kini tersedia lewat inline edit di UI; validasi nama kursi tanpa spasi.
- **muse.ai (Meta):** tidak ada API chat publik. Jalur chat adalah `DaBinBinah/muse-bridge` di `http://127.0.0.1:18610/v1`; jalur alat lokal adalah `Aenvo/MuseLink` (ADR-0006). Majelis AI hanya menerima endpoint + kunci/token terenkripsi; cookie muse.ai tetap di bridge. Panduan: `docs/MUSE-BRIDGE.md`.
- **Tool requests:** marker `[[MUSELINK:{...}]]` dari model menjadi baris `tool_requests` pending. Panel "Izin alat" menampilkan Izinkan/Tolak. Hanya `list`/`read` dieksekusi; `write`/`exec` ditolak. Hasil dicatat di audit log teredaksi.

## 15. Pembaruan v1.2 — manajemen ruang

- Modal **Kelola ruang** menyediakan ubah nama, ubah keanggotaan, dan hapus ruang dengan konfirmasi. Ruang sistem diberi label dan tombol hapusnya disembunyikan.
- Nama ruang divalidasi kanonik: 1–64 karakter, tanpa `/`, `\`, atau karakter kontrol. Duplikat nama mengembalikan 409 (termasuk race via `IntegrityError`).
- `delete_room` menutup step aktif, menghapus baris `tool_requests`, lalu menghapus ruang. Task/message mengikuti `ON DELETE CASCADE`; jejak penghapusan tercatat sebagai `room_deleted` di `data/app.log`.
- Audit event ruang: `room_created`, `room_updated`, `room_deleted`.
- `schema_version=3` menambahkan tabel `tool_requests` secara additif tanpa mengubah data lama.
- Bukti dan temuan lengkap: `docs/AUDIT-v1.2.md`.
