# Rollback Majelis Muse
Semua fitur baru dibangun di branch, main tidak disentuh sampai Boss merge.
Rollback rilis: `git checkout v6.10.0` lalu restart studio; data/ tidak diubah.
Rollback PR: tutup PR tanpa merge, atau `git revert <hash>` sesudah merge.
Backup data sebelum update: salin folder data/ utuh.
