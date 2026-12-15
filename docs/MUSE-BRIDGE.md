# Menghubungkan kursi Muse ke muse.ai (Meta)

## Fakta yang terverifikasi

- `https://muse.ai/` adalah agen pribadi Meta. Halaman tersebut **tidak menampilkan dokumentasi API chat publik**; `https://muse.ai/api` dan `/llms.txt` mengembalikan 401.
- Proyek pihak ketiga **`DaBinBinah/muse-bridge`** (MIT, Python, README diperiksa 2026-11-30) menyediakan reverse proxy OpenAI-compatible ke muse.ai:
  - Base URL: `http://127.0.0.1:18610/v1`
  - Endpoint: `POST /v1/chat/completions`, `GET /v1/models`
  - API key: dibuat di dashboard, berawalan `m2a-`
  - Dashboard: `http://127.0.0.1:18610/dashboard`
  - Login ke muse.ai dilakukan lewat jendela browser di dashboard bridge; cookie akun disimpan **di bridge**, bukan di Majelis AI.
- Alternatif lain: `Some1sm/MuseBridge` juga OpenAI-compatible di `http://127.0.0.1:8765/v1`, **tetapi port ini bentrok dengan Majelis AI**. Jika memakai bridge itu, ubah port bridge-nya.
- `qualixar/claude-bot-bridge` hanya macOS dan memakai Accessibility API, bukan server HTTP; kurang cocok untuk setup ini.

## Rekomendasi: MuseBridge di port 18610

### 1. Pasang bridge (dilakukan pemilik, bukan aplikasi ini)

```powershell
git clone https://github.com/DaBinBinah/muse-bridge.git
cd muse-bridge
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -e .
copy .env.example .env
```

Edit `.env`: ubah `MUSE2API_DRIVER=mock` menjadi `MUSE2API_DRIVER=browser`.

```powershell
.venv\Scripts\python -m muse2api
```

### 2. Tambahkan akun muse.ai di bridge

Buka `http://127.0.0.1:18610/dashboard`, masuk ke halaman **Accounts**, klik **Browser login**, lalu selesaikan login muse.ai di jendela yang muncul. Bridge menyimpan sesi akun Anda.

Bridge juga mendukung import manual `hatch_sess` + `hatch_native_auth_device` bila login otomatis tidak tersedia.

### 3. Buat API key bridge

Di dashboard, buat API key. Salin nilai yang diawali `m2a-`.

### 4. Uji bridge langsung

```powershell
curl http://127.0.0.1:18610/v1/models -H "Authorization: Bearer m2a_..."
```

### 5. Isi Pengaturan di Majelis AI

Buka `http://127.0.0.1:8765` → Pengaturan → bagian **Penyedia Muse**:

| Field | Nilai |
|---|---|
| Endpoint | `http://127.0.0.1:18610/v1` |
| Model ID | ambil dari `GET /v1/models`, mis. `gpt-4o` |
| API key | `m2a_...` dari dashboard bridge |
| Aktifkan | dicentang |

Klik **Uji koneksi**. Jika daftar model muncul, koneksi terbukti. Simpan pengaturan.

## Batasan yang tidak boleh disalahpahami

- Majelis AI **tidak** mengimpor cookie, tidak menyimpan `hatch_sess`, dan tidak mengotomatiskan login muse.ai. Semua itu terjadi di bridge yang Anda jalankan sendiri.
- Aplikasi hanya menyimpan **endpoint + API key bridge**, terenkripsi AES-GCM, dan tidak pernah menampilkannya lagi.
- Bridge adalah perangkat pihak ketiga. Tinjau source, provenance rilis, dan ketentuan layanan Muse sebelum memakainya. Otomasi akun konsumen mungkin melanggar ToS; risiko ini ditanggung pemilik.
- Model Muse memproses prompt Anda di server Meta. Jangan kirim data sensitif.
- Tidak ada fallback diam-diam: bila bridge mati atau key salah, error ditampilkan apa adanya.

## Status implementasi

Adapter OpenAI-compatible di aplikasi sudah mendukung endpoint ini tanpa perubahan protokol. Yang tersisa hanyalah menjalankan bridge dan mengisi tiga field di atas. Ini adalah langkah live yang harus dilakukan pemilik; saya tidak mengklaim koneksi berhasil tanpa Uji Koneksi nyata.

## Tambahan: MuseLink (dari tautan X pemilik, 2026-11-30)

Tautan: `https://x.com/Jonnyhlkw/status/2127221080045883662`

Fakta terverifikasi dari README resmi `github.com/Aenvo/MuseLink` (MIT, Rust/Tauri, 332 star, diperbarui 2026-11-30):

- MuseLink adalah **connector perangkat**, bukan server chat OpenAI-compatible. Ia memungkinkan Muse (Meta) membaca/menulis file di folder yang diizinkan dan, di Windows, menjalankan perintah dalam sandbox dengan approval popup lokal (default 120 detik, lewat waktu = tolak).
- Akses lintas jaringan memakai Tailscale Funnel (publik), Tailscale Serve (tailnet saja), atau Cloudflare named tunnel. Token per-Muse disimpan sebagai SHA-256, dengan scope folder/operasi per token.
- Command execution **default mati**; hanya Windows yang mendukung sandbox `WRITE_RESTRICTED` + JobObject. Linux/macOS menolak fitur ini.
- Repo menyatakan biner belum ditandatangani secara komersial; Windows bisa memunculkan peringatan unknown publisher.

### Keputusan implementasi (disetujui pemilik, ADR-0006)

MuseLink **terintegrasi secara terbatas**, bukan sebagai pengganti chat:

1. MuseBridge tetap menjadi jalur chat `/v1/chat/completions`. MuseLink bukan server chat.
2. Aplikasi menambahkan provider `muselink` (endpoint HTTPS + token terenkripsi). Kursi boleh **mengusulkan** operasi `list`/`read` lewat marker `[[MUSELINK:{...}]]`.
3. Usulan menjadi baris `tool_requests` berstatus `pending`. **Tidak ada eksekusi otomatis.** Pemilik menekan Izinkan atau Tolak di panel "Izin alat".
4. Operasi `write` dan `exec` sengaja tidak diimplementasikan. Mengaktifkannya memerlukan ADR baru.

Pemilik tetap mengontrol scope folder di MuseLink. Batasi ke satu folder uji, jangan aktifkan command execution di MuseLink, dan pakai Tailscale Serve bila tidak perlu publik.
