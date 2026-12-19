# Toolkit Administrasi

Aplikasi administrasi untuk dijalankan di komputer sendiri (localhost): data orang, penjualan
(invoice, surat jalan, kwitansi), keuangan, surat, dan pemantauan server.
Dibuat dengan Python, Flask, dan SQLite. Tidak butuh internet saat dipakai.

## Menjalankan
    git clone <alamat-repo-ini>
    cd admin-toolkit
    python3 -m venv .venv
    source .venv/bin/activate        # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python app.py

Buka http://127.0.0.1:5000 lalu isi nama usaha, logo, dan warna di **Pengaturan usaha**.
Butuh Python 3.9 atau lebih baru.

## Memperbarui
    git pull
    pip install -r requirements.txt

## Data
Semua data usaha ada di folder `data/` dan **tidak ikut git** (sudah ada di `.gitignore`):
- `data/toolkit.db`: database
- `data/arsip/`: scan surat masuk
- `data/backup/`: hasil backup (zip)
- `data/toolkit.log`: log aplikasi

Untuk memindahkan data ke komputer lain, salin folder `data/` atau pakai file zip dari menu
Server, Backup. Langkah memulihkannya ada di halaman itu.

## Struktur
- `app.py`: aplikasi utama dan daftar modul
- `db.py`, `util.py`: koneksi database dan fungsi bantu
- `modules/`: logika tiap fitur (route, aturan, tabel database)
- `templates/<modul>/`: tampilan halaman dan dokumen cetak
- `static/`: `style.css` (aplikasi), `print.css` (dokumen cetak)

## Modul
- [x] Data orang
- [x] Penjualan (invoice, surat jalan, kwitansi)
- [x] Keuangan (kas masuk/keluar, laporan bulanan dan tahunan)
- [x] Surat dan dokumen (surat keluar, arsip surat masuk, disposisi, template)
- [x] Server (status, cek layanan, backup, log)

Aplikasi ini belum memiliki login. Jalankan hanya di `127.0.0.1` dan jangan dibuka ke jaringan.
