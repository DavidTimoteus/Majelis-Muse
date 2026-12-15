# ADR-0003: Parameter scrypt untuk kata sandi

## Status
Accepted (disetujui pemilik 2026-11-30)

## Konteks
Aplikasi single-owner lokal menghindari dependensi non-stdlib. KDF awal memakai scrypt N=2¹⁴, r=8, p=1 (~16 MiB). Audit v1.1 menunjukkan ini di bawah minimum OWASP untuk scrypt.

## Keputusan
- Gunakan `hashlib.scrypt` stdlib dengan **N=131072 (2¹⁷), r=8, p=1, dklen=32, salt 16 byte acak**, dan `maxmem=200 MiB` secara eksplisit.
- Format hash menyimpan parameter: `scrypt$n=131072,r=8,p=1$<salt_hex>$<hash_hex>`.
- Hash lama format `scrypt$N$r$p$salt$hash` tetap diverifikasi. Saat login berhasil dengan parameter lama, hash ditulis ulang otomatis (`needs_rehash`).
- Argon2id ditolak karena memerlukan `argon2-cffi`, bertentangan dengan rantai pasok minimal.

## Konsekuensi
- Biaya ~0,5–1,5 detik dan ~128 MiB RAM sesaat per login/hash.
- Aman untuk satu pemilik dengan throttle login; tidak cocok untuk banyak pengguna tanpa pembatasan laju yang lebih ketat.
- Perubahan format hash bersifat additif dan tidak memaksa reset kata sandi.
