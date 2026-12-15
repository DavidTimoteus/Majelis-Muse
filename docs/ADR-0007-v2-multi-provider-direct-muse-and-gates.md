# ADR-0007: Majelis AI v2.0 — Multi-Provider Registry, Direct Muse Noise Protocol, SSE & Quality Gates

**Tanggal:** 2026-12-15  
**Status:** Disetujui pemilik (Opsi A)  
**Mengamandemen:** `DESIGN.md` §12, `ADR-0002`

## Konteks

Majelis AI v1.2 memiliki 11 cacat fungsional/stabilitas (P0–P2) serta keterbatasan arsitektur: hanya mendukung satu endpoint Muse OpenAI-compatible melalui bridge eksternal, memakai polling 1,5 detik yang merusak scroll/seleksi teks, belum punya atribusi `[speaker_name]:` antar kursi, dan belum memiliki quality gate untuk perubahan/upgrade.

Berdasarkan studi mendalam pada `chungvpn/musehub`, `Jonnyhlkw/muse-skill-fusion` (Bailian), `andrew-babo/muse4ai`, `czg86389-hub/muse2api`, dan `nikships/muse-cli`, pemilik menyetujui peningkatan menyeluruh ke v2.0 dengan syarat keamanan dan tanpa bentrok.

## Keputusan

1. **Multi-Account & Multi-Provider Registry (`provider_accounts`, `schema_version = 4`):**
   - Mendukung banyak akun `muse_direct` (koneksi langsung ke `muse.ai` via `Noise_XX_25519_AESGCM_SHA256` pure-`cryptography` + protobuf), banyak endpoint `openai_compat` (9Router, OpenRouter, NVIDIA NIM, Ollama, MuseBridge/`muse2api`), `gemini`, dan `muselink`.
   - Seluruh cookie dan API key dienkripsi AES-GCM-256 dengan AAD `acct:<id>` dan tidak pernah dikembalikan ke browser.
   - Jalur OpenAI-compatible tetap dipertahankan sebagai jalur first-class sejajar dengan `muse_direct` untuk mitigasi risiko perubahan protokol/ToS `muse.ai`.
2. **Per-Seat Binding & Editable Profiles:**
   - Setiap kursi dapat di-bind ke `account_id` tertentu, diedit `role`/`persona`/`soul`/`skills`, atau ditambah kursi kustom.
3. **Orkestrasi Adaptif & Diskusi 2 Putaran:**
   - Pipeline kerja otomatis menyesuaikan anggota ruang yang tersedia.
   - Mendukung `@all` / `@diskusi` (2 putaran `A→B→A→B`), `@semua` (1 putaran), dan mode ruang (`auto_pipeline`, `discuss`, `all_once`, `mentions_only`, `default_seat`).
   - Atribusi transkrip `[NamaPembicara]: isi` tanpa duplikasi pesan pemilik.
4. **Realtime SSE, Media & Scheduler:**
   - `EventBus` (`/api/events`) dengan fallback polling bila SSE terputus.
   - Lampiran lokal terautentikasi (`data/uploads/YYYY/MM/`, max 25 MB, whitelist ekstensi).
   - Diskusi terjadwal (`scheduled_tasks`) dengan dedup atomik SQLite dan grace window 15 menit.
5. **Local Briefing API (`/api/v1/brief`):**
   - Token Bearer scoped (`mjl_...`, disimpan sebagai SHA-256 hash) agar agen lokal (Hermes/CLI/MCP) dapat memberi tugas ke kursi tanpa cookie sesi.
6. **Bailian Merge-Upgrade Gate (`tools/merge_gate.py`) + Sentrux + Git:**
   - Repositori Git lokal + `tools/merge_gate.py` (15 machine gates) + `sentrux gate` wajib lulus sebelum setiap rilis.

## Risiko Residual

- Protokol `muse_direct` adalah protokol tidak resmi Meta (`hatch.metaaivm.com`); pemilik menanggung risiko ToS dan dapat beralih ke `openai_compat` / `gemini` kapan saja.
- Token Briefing API hanya boleh dipakai pada loopback lokal (`127.0.0.1` / `localhost`).
