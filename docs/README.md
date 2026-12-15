# Dokumentasi Majelis AI

Semua file Markdown proyek berada di folder ini. Tidak ada Markdown di root atau folder lain.

## Mulai dari sini

| File | Isi |
|---|---|
| `PRD.md` | Product Requirements Document v1.2, user story, requirement, kriteria penerimaan |
| `DESIGN.md` | Arsitektur, model data, API, pipeline, keamanan, UI, operasional |
| `SPEC.md` | Spesifikasi produk dan sistem, batasan, addendum v1.1 + v1.2 |
| `PLAN.md` | Rencana implementasi dan status work slices |
| `TODO.md` | Checklist implementasi dan bukti verifikasi |
| `README.md` | Indeks ini |
| `AUDIT-v1.2.md` | Audit mendalam manajemen ruang, integritas data, dan keamanan |

## Keamanan dan keputusan

| File | Isi |
|---|---|
| `THREAT-MODEL.md` | STRIDE, batas kepercayaan v1.1/v1.2, abuse case, risiko residual |
| `MUSE-BRIDGE.md` | Panduan terverifikasi menghubungkan kursi Muse ke muse.ai via bridge lokal |
| `ADR-0001-local-first-fastapi.md` | Keputusan FastAPI same-origin + amendment port guard/Origin |
| `ADR-0002-provider-boundary-and-secrets.md` | Adapter provider + AES-GCM + amendment muse.ai |
| `ADR-0003-password-kdf-parameters.md` | scrypt N=2¹⁷, `maxmem`, rehash |
| `ADR-0004-artifact-contract-and-context-budget.md` | Kontrak artefak dan anggaran konteks 24.000 char |
| `ADR-0005-task-lifecycle.md` | Cancel, retry, deadline, konkurensi |
| `ADR-0006-muselink-approved-tools.md` | Integrasi MuseLink read-only dengan persetujuan pemilik |

## Desain visual

| File | Isi |
|---|---|
| `DESIGN-SYSTEM-MASTER.md` | Token tema v2, tipografi, komponen, anti-pattern |
| `DESIGN-SYSTEM-WORKSPACE.md` | Override untuk halaman workspace tiga kolom |

File desain ini awalnya berada di `design-system/majelis-ai/` sesuai konvensi skill `ui-ux-pro-max`. File dipindahkan ke sini agar seluruh dokumentasi berada dalam satu folder. Jika skill dijalankan ulang, file lama akan dibuat ulang di lokasi semula dan harus disinkronkan kembali ke sini.

## Status singkat

- 99 tes `unittest` lulus offline.
- `sentrux gate`: quality 7020, tanpa degradasi pada baseline aktual.
- Server: loopback `127.0.0.1:8765` (saat ini dimatikan).
- Koneksi live Muse/Gemini masih menunggu kredensial dan Uji Koneksi pemilik.
