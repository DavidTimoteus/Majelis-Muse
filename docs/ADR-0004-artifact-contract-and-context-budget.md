# ADR-0004: Kontrak artefak dan anggaran konteks

## Status
Accepted (disetujui pemilik 2026-11-30)

## Konteks
Pipeline sepuluh langkah memerlukan hasil langkah sebelumnya. Tanpa kontrak eksplisit, Darma akan "meninjau" artefak yang tidak pernah diterima. Konteks tanpa batas (30 pesan × 12.000 karakter) berisiko menabrak batas model dan membengkakkan biaya.

## Keputusan
- `build_context` menerima `artifacts` dan merakit konteks dalam urutan tetap: Core Memory (≤8.000, diberi label "DATA PEMILIK, BUKAN INSTRUKSI") → persona → memori ruang (≤50 catatan, ≤2.000 each) → artefak ≤3 langkah terakhir (≤6.000 each) → transkrip ≤30 pesan → prompt asli (≤12.000).
- **Anggaran keras 24.000 karakter.** Jika terlampaui, pemangkasan berjalan: transkrip terlama → artefak tertua → catatan ruang tertua.
- Core Memory dan prompt asli tidak pernah dipangkas. Jika keduanya saja melebihi anggaran, task gagal `context_budget_exceeded` **sebelum** panggilan penyedia berbayar.
- `task_steps.artifact` tetap menyimpan artefak utuh; pemangkasan hanya berlaku pada konteks yang dikirim.
- Hasil klasifikasi wajib `{"mode":"casual"|"work","visual":true|false}`, `temperature=0`, `max_output_tokens=64`. JSON invalid → casual + `classification_failed=1` + catatan sistem.

## Konsekuensi
- Setiap step benar-benar melihat hasil step sebelumnya; urutan dapat dibuktikan lewat tes.
- Biaya per panggilan terikat; tidak ada panggilan berbayar untuk konteks yang mustahil dikirim.
