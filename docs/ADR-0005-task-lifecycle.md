# ADR-0005: Siklus hidup task, cancel, retry, dan batas biaya

## Status
Accepted (disetujui pemilik 2026-11-30)

## Konteks
Status `cancelled` disebut dalam spesifikasi tanpa endpoint; task yang terinterupsi restart menjadi jalan buntu. Pipeline sepuluh langkah tanpa deadline dan batas konkurensi berisiko biaya tak terkendali sebelum kredensial live dipasang.

## Keputusan
- Status task: `queued → running → completed | failed | cancelled`.
- `POST /api/tasks/{id}/cancel` menandai `cancelled`; step berjalan ditutup dengan `cancelled_by_owner`; artefak yang sudah tersimpan tidak dihapus.
- `POST /api/tasks/{id}/retry` **membuat task baru** dengan prompt sama; task lama tetap sebagai jejak audit. Tidak ada retry otomatis.
- Deadline task 600 detik (`deadline_at`); lewat deadline → `failed` dengan `task_deadline_exceeded`.
- Batas: maksimal 3 task `running` global dan 5 task `queued` per ruang; permintaan berikutnya ditolak 429.
- Restart menandai work in-flight `interrupted_by_restart` dan tidak pernah memutar ulang panggilan berbayar.
- Pemicu group call adalah token eksplisit `@semua`, bukan frasa bahasa alami.

## Konsekuensi
- Pemilik punya tombol batal dan jalur lanjut setelah restart tanpa mengulang task lama.
- Kontrol biaya bersifat server-side, bukan sekadar label UI.
- Perlu migrasi kolom `deadline_at`, `classification`, `classification_failed`, `is_visual` (sudah diterapkan sebagai `schema_version=2`; skema saat ini `schema_version=3` karena tabel `tool_requests`).
