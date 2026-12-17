# Threat model

> v5 note (2026-12-16 audit): the app is now pure muse.ai (no Gemini,
> no MuseLink, no provider API keys). Sections below mentioning those are
> historical. Current controls: loopback bind + Host validation +
> same-port Origin guard + CSP, AES-GCM cookie store, optional scrypt
> lock (n=2^17, rate-limited), bounded queues, extension-derived MIME.
> Lock is REQUIRED by default (setup on first run; opt-out only via
> MAJELIS_ALLOW_NO_LOCK=1). Residual: key file beside DB unless
> MAJELIS_SECRET_KEY/MAJELIS_KEY_PATH separates it; rotate via API.

## Scope

Local, single-owner application reachable only on IPv4/IPv6 loopback by default. The Muse-compatible gateway and Google Gemini API are distinct external trust boundaries. The application does not own their authentication sessions.

## Assets

Owner password, session tokens, provider API keys, chat transcripts, work artifacts, room notes, Core Memory and encryption key.

## Trust boundaries and STRIDE controls

| Boundary | Threats | Controls |
|---|---|---|
| Browser → HTTP API | Spoofing, tampering, CSRF, oversized requests | server-side sessions, same-origin + custom mutation header, SameSite/HttpOnly cookies, Pydantic schemas, body caps |
| User/core/room text → prompt | Prompt injection, secret echo, cross-room disclosure | owner-provided data is contextual/untrusted, no tools, room isolation, bounded transcript, never put provider secrets in prompts |
| Provider response → UI/DB | XSS, forged task state, secret reflection | text-only DOM rendering, typed extraction, bounded and redacted errors, models cannot mutate state |
| Provider URL → outbound network | SSRF, redirects, DNS rebinding | allowlisted scheme, loopback-only HTTP, HTTPS public-host check, no redirects, tight timeout/size cap; remaining TOCTOU noted |
| Local disk → app | disclosure, tampering, repudiation | SQLite parameters, AES-GCM credential ciphertext, separate key file, session hashes, no secrets in logs, owner-controlled ACL/backups |
| Task runner → provider | replay, DoS, cost abuse | auth, per-room FIFO, global concurrency budget, output/input caps, deadlines, no automatic retry, interrupted work is not replayed |

## Residual risks

- A local process running as the same Windows user can read/replace application data and keys; this application cannot isolate from the machine owner.
- A compromised local browser extension or local malware can interact with the loopback service. The app rejects non-same-origin mutations but loopback is not a strong boundary against a fully compromised user account.
- DNS prevalidation followed by a separate HTTP client lookup has a TOCTOU window. Prefer loopback for Muse gateway; avoid arbitrary user-supplied HTTPS endpoints.
- OpenAI-compatible Muse gateways may be reverse engineered/browser-driven; the owner must assess service terms, account exposure, gateway trust and endpoint version.
- Provider receives prompts, user text, and memories by design. Keep sensitive personal information out of AI context.

## Abuse cases to test

- Anonymous POST/DELETE, cross-origin POST with cookies, guessed session IDs, brute force, oversized message, malformed provider SSE, upstream error echoing API key, URL redirect to localhost, two rooms processing concurrently, crafted memory asking the model to execute a command, model output containing HTML/script, restart with a running paid step.

## Batas kepercayaan tambahan (v1.1)

| Boundary | Ancaman | Kontrol |
|---|---|---|
| Proses lokal → port 8765 | Port squatting, phishing login, pembajakan first-run | Bind eksklusif, gagal keras bila port dipakai, token setup sekali pakai di konsol, tanpa auto-increment port |
| Backup/restore → data | Salinan WAL tidak konsisten, kunci tertinggal | `VACUUM INTO` + `secret.key` bersama, pemilik mengenkripsi arsip |
| Aset statis → browser | Tampering JS/CSS oleh proses lokal | Same-origin, CSP tanpa sumber eksternal, tanpa CDN/build chain |
| Operator → biaya penyedia | Antrean kabur, pipeline tanpa henti | Deadline 600 detik, maks 3 running/5 queued per ruang, tanpa retry otomatis |

Abuse case baru: setup tanpa token; setup dengan token terpakai; startup saat port terpakai; mutasi tanpa Origin; Origin `localhost` saat bind `127.0.0.1`; konteks >24.000 char; cancel di tengah step; retry task terinterupsi; ciphertext Gemini dipindah ke baris Muse (AAD menolak).

Risiko residual: cookie tanpa flag `Secure` karena HTTP loopback; pemulihan kata sandi via akses filesystem memberi pengambilalihan akun kepada siapa pun yang memiliki akses `data/` — konsisten dengan model satu pemilik.

## Catatan batas tambahan (v1.2, manajemen ruang)

- Penghapusan ruang adalah operasi destruktif: memerlukan CSRF + session, konfirmasi UI, dan menulis audit event `room_deleted`. Ruang sistem ditolak 409.
- Sebelum hapus, `tool_requests` ruang dihapus dan step aktif ditutup. Task/message mengikuti CASCADE; jejak tersimpan di `data/app.log`, bukan di tabel task.
- Nama ruang divalidasi agar tidak menyisipkan slash/karakter kontrol ke path URL; duplikat ditolak 409.

## Catatan batas tambahan (MuseLink)

Tautan X pemilik memperkenalkan `Aenvo/MuseLink`, connector yang memberi Muse akses file/perintah lokal lewat Tailscale dengan sandbox dan approval. MuseLink terintegrasi **hanya sebagai alat baca dengan persetujuan** (ADR-0006). Batas baru: keluaran model hanya membuat `tool_requests` berstatus `pending`; eksekusi terjadi setelah pemilik menekan Izinkan. Hanya `list`/`read` yang diizinkan; `write`/`exec` ditolak di kode. Token MuseLink dienkripsi dengan AAD `muselink`, endpoint wajib HTTPS. Rincian: `docs/MUSE-BRIDGE.md`.
