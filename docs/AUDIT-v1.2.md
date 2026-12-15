# Audit Mendalam v1.2 — Majelis AI

**Tanggal:** 2026-11-30  
**Metode:** skill `code-review-analysis` + `requesting-code-review`, pembacaan source, grep pola berbahaya, eksekusi 95 tes `unittest`, dan verifikasi gate struktural.  
**Ru lingkup:** manajemen ruang (tambah/edit/hapus), integritas data, keamanan, UI/UX, dan konsistensi dokumentasi.

## Ringkasan

Kondisi dasar sehat: 95 tes lulus sebelum perbaikan, 99 tes lulus sesudahnya; gate tanpa degradasi, tidak ada `eval`/`exec`/`os.system`/`pickle.loads`, SQL parametrized untuk semua nilai pengguna, tidak ada kredensial hardcode. Namun ada **satu kekurangan fungsional yang diminta pemilik** dan **beberapa cacat integritas** yang belum teruji.

## Temuan

| ID | Sev | Lokasi | Bukti | Perbaikan |
|---|---|---|---|---|
| A-01 | P0 | `app/static/app.js` `renderRooms`, `index.html` | UI hanya punya tombol tambah ruang dan rename via topbar. **Tidak ada tombol hapus ruang**, dan tidak ada editor keanggotaan untuk ruang yang sudah ada, padahal `DELETE /api/rooms/{id}` dan `PUT /api/rooms/{id}` sudah ada. | Modal "Kelola ruang" berisi nama, checkbox anggota, dan hapus (dengan konfirmasi) untuk ruang non-sistem. |
| A-02 | P0 | `app/main.py` `edit_room` | `db.update_room` mengUPDATE PRIMARY KEY `rooms.name`. Jika nama baru sudah ada, `sqlite3.IntegrityError` tidak ditangani → HTTP 500, bukan 409. | Cek duplikat sebelum update + tangkap `IntegrityError` → 409. |
| A-03 | P1 | `app/database.py` `delete_room` | Menghapus ruang hanya `DELETE FROM rooms`. `tool_requests.room_id` tidak punya FK, sehingga baris yatim tertinggal. Task `queued`/`running` ikut terhapus oleh CASCADE tanpa catatan audit. | Sebelum hapus: tutup step aktif, hapus `tool_requests` ruang tersebut, hapus ruang, dan catat `room_deleted` di audit log. Baris task/message mengikuti CASCADE; jejak penghapusan ada di log, bukan di tabel task. |
| A-04 | P1 | `app/main.py` `create_room`, `edit_room` | Nama ruang hanya divalidasi panjang. Karakter `/` atau karakter kontrol bisa masuk ke path URL dan merusak rute; nama kosong setelah trim masih bisa lolong dari UI. | Validasi kanonik: trim, 1–64 char, tanpa `/`, `\`, karakter kontrol, atau whitespace di ujung. |
| A-05 | P1 | `app/database.py` `create_room` | Pemeriksaan duplikat hanya di API; ada jendela race dua permintaan bersamaan. | Tangkap `IntegrityError` di DB/API dan kembalikan 409. |
| A-06 | P1 | `app/static/app.js` `renameRoom` | Rename mengambil daftar anggota lama otomatis. Pengguna tidak bisa mengubah keanggotaan saat rename, jadi `PUT` tidak pernah memakai kemampuan `seat_ids`-nya. | Editor ruang memakai checkbox anggota yang bisa diubah. |
| A-07 | P2 | `app/static/index.html` | Ruang sistem (`is_system=1`) tidak dibedakan secara visual, jadi tombol hapus akan tampak bisa dipakai padahal ditolak 409. | Tandai ruang sistem dengan label "sistem" dan sembunyikan tombol hapusnya. |
| A-08 | P2 | `app/main.py` `remove_room` | Tidak ada audit log untuk penghapusan ruang, padahal event lain (task, tool) sudah dicatat. | Tambah `auditlog.log_event("room_deleted", ...)`. |
| A-09 | P2 | `app/static/styles.css` | f-string SQL di `_columns`, `_ensure_column`, dan `update_room` memakaiidentifier yang berasal dari konstanta kode, bukan input pengguna. Aman, tetapi belum didokumentasikan. | Tambah catatan di DESIGN.md bahwa identifier hanya dari whitelist internal. |
| A-10 | P2 | `docs/` | `ADR-0006` dan `MUSE-BRIDGE.md` sudah benar, tetapi `PLAN.md` belum mencatat phase MuseLink/tool approval. | Sinkronkan plan dan checklist. |

## Hal yang sudah baik

- Semua nilai pengguna memakai query parametrized; tidak ada SQL injection.
- `textContent` dipakai untuk semua teks model; tidak ada `innerHTML` dengan data eksternal.
- Tidak ada `eval`, `exec`, `os.system`, `shell=True`, `pickle.loads`, atau kredensial hardcode di kode produksi.
- Session, CSRF, Origin guard, setup token, KDF, enkripsi kredensial, dan batas konteks sudah teruji.
- Gate struktural: 0 cycle, 0 god file, coupling 0.

## Rencana perbaikan

1. Terapkan A-01 sampai A-08 dengan tes terlebih dahulu.
2. Jalankan ulang 95+ tes dan gate.
3. Perbarui `PLAN.md`, `TODO.md`, dan documentasi terkait.
4. Verifikasi manual lewat UI satu kali, lalu matikan server.
