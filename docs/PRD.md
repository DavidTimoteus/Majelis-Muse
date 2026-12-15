# Product Requirements Document (PRD) — Majelis AI

**Versi:** 1.2  
**Tanggal:** 2026-11-30  
**Status:** Vertical slice + hardening v1.1 + manajemen ruang v1.2 selesai; integrasi provider live menunggu kredensial pemilik  
**Lokasi proyek:** `X:\majelis-ai`  
**Referensi:** repository prompt `happyhut1708/majelis-ai` hanya sebagai bahan acuan, bukan sumber aplikasi.

---

## 1. Ringkasan Eksekutif

Majelis AI adalah aplikasi web **lokal, untuk satu pemilik**, yang menyediakan ruang obrolan dengan tujuh kursi AI bernama plus Gemini sebagai pendapat kedua yang independen. Aplikasi tidak menyediakan Demo Mode: sebelum pemilik mengonfigurasi gateway Muse dan/atau kunci Gemini, kursi tidak berfungsi dan kesalahan penyedia ditampilkan apa adanya. Semua data disimpan di SQLite lokal; kredensial penyedia dienkripsi di disk.

Nilai utama: percakapan dan pekerjaan tim AI dapat diaudit langkah demi langkah, tidak ada jawaban palsu, tidak ada token AI yang diputar ulang setelah restart, dan tidak ada eksekusi instruksi dari prompt.

---

## 2. Masalah yang Dipecahkan

| Masalah | Dampak | Solusi produk |
|---|---|---|
| Jawaban AI sering dibuat-buat saat penyedia tidak terhubung | Pemilik mengira sistem bekerja | Tidak ada teks placeholder; status koneksi eksplisit; error tampil |
| Alur kerja multi-agen tidak transparan | Sulit membuktikan urutan dan sumber artefak | Task + step persisten, urutan step terinspect via API |
| Kunci API tersimpan plaintext di browser/konfigurasi | Kebocoran kredensial | AES-GCM di server, hanya status + hint yang dikembalikan |
| Job berbayar terulang setelah restart | Biaya dan duplikasi | Task `running`/`queued` ditandai `interrupted` saat startup |
| Prompt/Core Memory dianggap sebagai perintah sistem | Prompt injection | Konteks ditandai sebagai data; izin ada di kode, bukan prompt |
| Antarmuka multi-pengguna/cloud | Risiko isolation yang belum teruji | Scope sengaja loopback-only, single-owner |

---

## 3. Tujuan Produk

1. **G (Goal-1)** — Pemilik dapat membuat akun lokal sekali, masuk, dan mengelola seluruh data dari browser.
2. **G-2** — Pemilik dapat mengonfigurasi dua penyedia secara terpisah: gateway Muse/OpenAI-compatible dan API Gemini resmi, lalu menguji koneksi secara manual.
3. **G-3** — Pemilik dapat mengirim pesan ke ruang, menyebut `@NamaKursi`, memanggil semua anggota, atau memicu alur kerja.
4. **G-4** — Setiap pekerjaan memiliki status dan jejak langkah yang dapat dilihat.
5. **G-5** — Core Memory dan memori ruang hanya ditulis oleh pemilik, bukan oleh model.
6. **G-6** — Antarmuka monokrom, responsif, dapat diakses keyboard, dan bebas ketergantungan frontend.

---

## 4. Pengguna dan Persona

- **Pemilik (Tier-0):** satu akun lokal; mengelola kredensial, model, ruang, memori, dan seluruh percakapan.
- **Kursi AI (peran tetap):** Muse (koordinator), Arya (perencana), Bayu (pelaksana), Darma (peninjau), Nara (visual), Baskara (penasihat), Danu (analis data).
- **Gemini:** pendapat kedua yang independen; tidak menggantikan Muse dan tidak menjadi fallback diam-diam.

---

## 5. Scope

### 5.1 In-Scope
- FastAPI tunggal yang menyajikan API dan UI statis dari origin yang sama.
- Bind **hanya loopback** (`127.0.0.1:8765`); startup menolak host non-loopback.
- SQLite dengan transaksi pendek, WAL, dan foreign key.
- Enkripsi AES-GCM untuk kredensial; kunci lokal terpisah dari database.
- Autentikasi session cookie HttpOnly + SameSite; CSRF berbasis hash per session; pembatasan percobaan login.
- Enam ruang sistem + ruang buatan pemilik dengan keanggotaan kursi.
- Perutean pesan: sebutan langsung, panggilan grup, klasifikasi casual/work, alur kerja berurutan.
- FIFO per ruang; ruang berbeda dapat berjalan paralel.
- Manajemen Core Memory dan memori ruang secara eksplisit.
- UI tiga kolom responsif dengan reduced-motion dan label aksesibilitas.

### 5.2 Out-of-Scope (sengaja)
- Deploy publik/multi-tenant, TLS publik, CORS lintas origin.
- Impor cookie/sesi akun Muse, automasi login, atau pemasangan gateway.
- Pembuatan gambar/video sungguhan oleh Nara (kursi hanya merancang konsep teks).
- Alat eksekusi: shell, generasi SQL, fetch URL, webhook, atau aksi atas nama model.
- Telemetrik eksternal, analitik, atau integrasi pihak ketiga.
- Pemulihan kata sandi via email (single-owner lokal).

---

## 6. User Stories

| ID | Sebagai pemilik, saya ingin… | Agar… | Kriteria penerimaan |
|---|---|---|---|
| US-01 | Menyiapkan akun saat pertama kali membuka aplikasi | Tidak ada akun default | Setup hanya berhasil jika belum ada user; setup kedua ditolak 403 |
| US-02 | Masuk dan keluar | Session tidak tersimpan di localStorage | Cookie HttpOnly; logout menghapus session di DB |
| US-03 | Mengubah endpoint, model, dan kunci penyedia | Menghubungkan gateway milik sendiri | Kunci dienkripsi; GET tidak pernah mengembalikan kunci |
| US-04 | Menguji koneksi secara manual | Tidak mengira penyedia sudah aktif | Test Connection memanggil `/models` dan menampilkan daftar atau error |
| US-05 | Memilih ruang dan mengirim pesan | Berbicara dengan kursi tertentu | Pesan tersimpan sebelum diproses; task dibuat dengan status `queued` |
| US-06 | Menyebut `@Arya` | Hanya kursi itu yang dipanggil | Satu step untuk kursi tersebut; tidak ada klasifikasi |
| US-07 | Memanggil semua anggota | Diskusi grup | Semua anggota dipanggil berurutan; kegagalan tidak menghentikan berikutnya |
| US-08 | Melihat jejak pekerjaan | Audit urutan dan artefak | `GET /api/tasks/{id}` mengembalikan task + step berurutan |
| US-09 | Mengedit Core Memory dan memori ruang | Memberi konteks tanpa mengubah izin | Hanya pemilik yang dapat menulis; model tidak pernah menulis otomatis |
| US-10 | Membuat ruang baru | Mengatur keanggotaan | Nama unik; minimal satu anggota; ruang `#umum` tidak bisa dihapus |

---

## 7. Requirement FUNGSIONAL

### 7.1 Autentikasi dan Keamanan
- FR-A1: Kata sandi 12–128 karakter, di-hash dengan scrypt (N=2¹⁷, r=8, p=1, `maxmem=200 MiB`) + salt acak 16 byte; hash menyimpan parameter dan di-rehash saat login.
- FR-A2: Token session acak 48 byte disimpan server-side sebagai hash; cookie `majelis_session`, HttpOnly, SameSite=Strict, path `/`, absolut 24 jam + idle 8 jam.
- FR-A3: Setiap mutasi (POST/PUT/DELETE) wajib memiliki header `X-CSRF-Token` yang cocok dengan hash CSRF session dan Origin yang sama.
- FR-A4: Maksimal 5 percobaan login gagal per username dalam 15 menit.
- FR-A5: Semua respons menyertakan CSP, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`.

### 7.2 Penyedia
- FR-P1: Endpoint HTTP hanya untuk loopback; endpoint remote wajib HTTPS.
- FR-P2: URL tidak boleh memuat username/password, query, atau fragment.
- FR-P3: DNS remote di-resolve sebelum koneksi; alamat private/reserved ditolak; redirect dinonaktifkan.
- FR-P4: Kredensial dienkripsi AES-GCM dengan kunci 256-bit acak di `data/secret.key`; API hanya mengembalikan `enabled`, `model_id`, `endpoint`, `hint`.
- FR-P5: Error upstream dibatasi 400 karakter dan kredensial disamarkan sebelum disimpan/ditampilkan.
- FR-P6: Tidak ada fallback antar penyedia; kegagalan Muse bersifat fatal untuk step wajib.

### 7.3 Percakapan dan Orkestrasi
- FR-O1: Pesan disimpan lebih dulu, lalu task `queued` dibuat.
- FR-O2: Sebutan `@Nama` memanggil hanya kursi itu.
- FR-O3: Klasifikasi wajib JSON `{"mode":"casual"|"work"}`; jika parsing gagal tetapi penyedia menjawab, arahkan ke casual; jika penyedia gagal, task gagal.
- FR-O4: Percakapan casual tidak membuat step kerja.
- FR-O5: Urutan kerja: Arya → Bayu (bahan) → Darma (awal) → Bayu (kegunaan) → Danu → [Nara jika visual] → Baskara → [Gemini jika aktif] → Darma (akhir) → Muse (sintesis).
- FR-O6: Kursi wajib yang gagal menghentikan pipeline dan menandai task `failed`; Gemini yang gagal dicatat inline dan tidak menggagalkan task.
- FR-O7: FIFO per ruang; antrean antar ruang berjalan paralel.
- FR-O8: Saat startup, task `queued`/`running` ditandai `failed` dengan `interrupted_by_restart`; tidak pernah diputar ulang.

### 7.4 Antarmuka
- FR-U1: Tiga kolom: ruang, percakapan, anggota+memori.
- FR-U2: Breakpoint 1200/900/600 px; kolom menjadi tumpukan pada layar sempit.
- FR-U3: Teks model dirender dengan `textContent`; tidak ada `innerHTML` untuk data teks.
- FR-U4: Enter mengirim, Shift+Enter baris baru; fokus terlihat; `prefers-reduced-motion` dihormati.
- FR-U5: Status penyedia, error, loading, dan keadaan kosong ditampilkan dengan jelas; tidak ada avatar/telemetrik palsu.

---

## 8. Requirement NON-FUNGSIONAL

| Kategori | Target |
|---|---|
| Privasi | Seluruh data lokal; tanpa telemetrik; kredensial tidak pernah kembali ke browser |
| Keamanan | Loopback-only, same-origin, enkripsi at-rest, KDF lambat, error teredam |
| Reliabilitas | Tidak ada replay job berbayar; error penyedia terlihat; transaksi DB pendek |
| Kinerja | Timeout 30 detik per penyedia; batas respons 2 MB; batas pesan 12.000 karakter |
| Maintainability | Modul kecil beranotasi; SQL parametrized; stdlib `unittest` sebagai runner |
| Aksesibilitas | WCAG dasar: label, aria, keyboard, reduced motion |
| Dependensi | Python 3.11+; FastAPI, Uvicorn, Pydantic, httpx, cryptography; tanpa build tool frontend |

---

## 9. Kriteria Penerimaan

- [x] Suite `unittest` hijau offline, mencakup parser provider, auth, database, domain, orkestrasi, API, dan kontrak UI.
- [x] Startup terikat `127.0.0.1:8765`; `/health` dan `/` mengembalikan 200.
- [x] Setup/login/logout, CSRF, dan pembatasan login teruji.
- [x] Kunci penyedia tidak pernah muncul di respons API.
- [x] Urutan pipeline persis teruji, termasuk Nara pada permintaan visual dan Gemini sebagai pendapat kedua.
- [x] Kegagalan penyedia tidak menghasilkan teks buatan.
- [x] Restart menandai pekerjaan berjalan sebagai terinterupsi.
- [x] Gate struktural: 0 cycle, 0 god file, coupling 0, tanpa degradasi dari baseline aktual.
- [ ] Uji koneksi live ke gateway Muse milik pemilik (menunggu endpoint + kunci).
- [ ] Uji koneksi live ke Gemini dengan kunci API pemilik (menunggu kunci).

---

## 10. Asumsi, Ketergantungan, dan Risiko

- Pemilik menyediakan endpoint OpenAI-compatible yang sah. Untuk muse.ai (Meta), jalur terverifikasi adalah MuseBridge lokal yang menyimpan sesi akun di bridge; aplikasi tidak memasang bridge, tidak mengimpor cookie, dan tidak mengautentikasi akun tersebut. Lihat `docs/MUSE-BRIDGE.md`.
- Gateways berbasis browser/CDP adalah perangkat pihak ketiga; pemilik wajib meninjau source, provenance rilis, dan ketentuan layanan sebelum mengaktifkannya.
- Validasi DNS memiliki celah TOCTOU; untuk Muse disarankan endpoint loopback.
- Akses filesystem oleh proses dengan user yang sama tidak dapat dicegah oleh aplikasi ini.
- Bot lokal/ekstensi browser yang dikompromikan masih dapat berinteraksi dengan layanan loopback.

---

## 11. Pertanyaan Terbuka (non-blocking)

- Nama tampilan pemilik, model ID Muse, dan model ID Gemini dipilih pemilik setelah `Test Connection`.
- Apakah Gemini diaktifkan untuk semua pekerjaan atau hanya permintaan tertentu — saat ini mengikuti flag `enabled` pada pengaturan.
- Penambahan img/video generation, ekspor percakapan, dan retention policy memerlukan keputusan terpisah.

---

## 12. Pembaruan v1.1 (audit 2026-11-30)

Persetujuan pemilik: scrypt N=2¹⁷ + `maxmem`, token setup sekali pakai, SameSite=Strict + Origin ketat. Lihat ADR 0003–0006.

| # | Kriteria | Status |
|---|---|---|
| 1 | Suite `unittest` hijau offline, tujuh area uji | Terpenuhi |
| 2 | Bind loopback terverifikasi; bind non-loopback ditolak | Terpenuhi |
| 3 | Setup/login/logout, token setup, CSRF, throttle, Origin | Terpenuhi |
| 4 | Kredensial tidak pernah muncul di respons API | Terpenuhi |
| 5 | Urutan pipeline persis, termasuk Nara (visual) dan Gemini | Terpenuhi |
| 6 | Kegagalan penyedia tidak menghasilkan teks buatan | Terpenuhi |
| 7 | Restart menandai pekerjaan berjalan sebagai terinterupsi | Terpenuhi |
| 8 | Gate struktural tanpa cycle/god file/coupling | Terpenuhi |
| 9 | scrypt N=2¹⁷ dengan `maxmem`, rehash otomatis | Terpenuhi |
| 10 | `schema_version=3`, `UNIQUE(task_id, step_order)`, kolom deadline/klasifikasi, tabel `tool_requests` | Terpenuhi |
| 11 | Artefak step sebelumnya masuk konteks, anggaran 24.000 char | Terpenuhi |
| 12 | Token setup sekali pakai di konsol | Terpenuhi |
| 13 | Cancel/retry berfungsi; status `cancelled` tampil di UI | Terpenuhi |
| 14 | Deadline 600 detik dan batas konkurensi 3/5 | Terpenuhi |
| 15 | CSP eksplisit, `aria-live`, focus ring 2px, focus trap modal | Terpenuhi |
| 16 | Backup `VACUUM INTO` dan rotasi kunci | Dokumentasi, uji manual menunggu pemilik |
| 17 | Uji koneksi live Muse | Menunggu kredensial pemilik |
| 18 | Uji koneksi live Gemini | Menunggu kredensial pemilik |

## 13. Catatan koneksi Muse (pemilik, 2026-11-30)

- `muse.ai` adalah agen pribadi Meta tanpa API chat publik; `muse.ai/api` dan `/llms.txt` menolak akses 401.
- Jalur yang tersedia: pemilik menjalankan `DaBinBinah/muse-bridge` (MIT) secara lokal. Bridge menyediakan `http://127.0.0.1:18610/v1`, key `m2a-...`, dan menyimpan sesi muse.ai di bridge.
- Aplikasi tetap hanya menyimpan endpoint + key bridge yang terenkripsi, tidak mengimpor cookie, tidak mengotomatiskan login. Lihat `docs/MUSE-BRIDGE.md`.
- Nama anggota ruang dan nama ruang dapat diubah pemilik lewat inline edit; bukan lagi statis.
- MuseLink terintegrasi sebagai alat baca dengan persetujuan pemilik (ADR-0006): `list`/`read` saja, `write`/`exec` tidak diaktifkan.

## 14. Pembaruan v1.2 (audit manajemen ruang)

| # | Kriteria | Status |
|---|---|---|
| 19 | Ruang bisa dibuat, diubah nama+anggotanya, dan dihapus lewat UI | Terpenuhi |
| 20 | Nama ruang divalidasi; duplikat mengembalikan 409, bukan 500 | Terpenuhi |
| 21 | Hapus ruang membersihkan `tool_requests` dan menulis audit log | Terpenuhi |
| 22 | Ruang sistem ditandai dan tombol hapusnya disembunyikan | Terpenuhi |
| 23 | Laporan audit lengkap di `docs/AUDIT-v1.2.md` | Terpenuhi |
| 24 | Suite `unittest` 99 tes lulus; gate tanpa degradasi | Terpenuhi |
- MuseLink (tautan X pemilik) terintegrasi sebagai alat baca dengan persetujuan: model mengusulkan `list`/`read`, pemilik menekan Izinkan/Tolak, `write`/`exec` tidak diaktifkan (ADR-0006).
