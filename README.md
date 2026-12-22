# Toolkit Administrasi

Aplikasi administrasi lokal untuk data kontak, penjualan, keuangan, surat, dan pemantauan server. Aplikasi dibuat dengan Python, Flask, dan SQLite.

## Persyaratan

- Python 3.9 atau lebih baru
- Git untuk mengambil kode dari GitHub
- Koneksi internet saat clone dan memasang dependensi. Setelah itu, aplikasi bisa digunakan offline, kecuali saat menjalankan pengecekan HTTP/TCP yang dikonfigurasi di menu **Manajemen Sistem > Layanan**.

## Instalasi di Windows

Buka PowerShell, lalu jalankan:

```powershell
git clone https://github.com/testimodz/admin-toolkit.git
cd admin-toolkit
py -3 --version
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Pastikan versi yang ditampilkan `py -3 --version` adalah Python 3.9 atau lebih baru. Jika perintah `py` tidak tersedia, instal Python dari python.org atau gunakan `python` sebagai penggantinya.

## Instalasi di Linux

Contoh berikut untuk Ubuntu/Debian. Buka Terminal, lalu jalankan:

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip
git clone https://github.com/testimodz/admin-toolkit.git
cd admin-toolkit
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

Pastikan versi Python adalah 3.9 atau lebih baru. Untuk distro Linux lain, pasang paket Python 3, pip, dan venv melalui package manager distro tersebut.

## Membuka aplikasi

Setelah aplikasi berjalan, buka <http://127.0.0.1:5000> di browser. Pada penggunaan pertama, isi data usaha melalui menu **Pengaturan**. Untuk menghentikan aplikasi, tekan `Ctrl+C` di terminal tempat aplikasi berjalan.

## Menjalankan kembali

Setelah instalasi selesai, aplikasi dapat dijalankan tanpa koneksi internet:

**Windows (PowerShell):**

```powershell
.\.venv\Scripts\python.exe app.py
```

**Linux (dari folder project):**

```bash
source .venv/bin/activate
python app.py
```

Pengecekan layanan HTTP/TCP di menu **Manajemen Sistem > Layanan** menghubungi target yang ditambahkan pengguna. Fitur lain tidak memerlukan koneksi internet saat aplikasi digunakan.

## Memperbarui aplikasi

Perintah berikut memerlukan koneksi internet. Jalankan dari folder project:

```bash
git pull
```

Lalu pasang pembaruan dependensi:

**Windows (PowerShell):**

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**Linux (setelah mengaktifkan virtual environment):**

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Data dan backup

Data disimpan lokal di folder `data/` dan tidak ikut Git:

- `data/toolkit.db`: database, pengaturan, dan data aplikasi
- `data/arsip/`: arsip surat masuk
- `data/backup/`: file backup ZIP
- `data/toolkit.log`: log aplikasi
- `data/.secret_key`: kunci sesi lokal

Jangan hapus folder `data/` jika ingin mempertahankan data. Untuk memindahkan instalasi, salin folder `data/` atau buat dan pulihkan backup melalui menu **Manajemen Sistem > Backup**.

## Modul

- Data kontak: pelanggan, pemasok, karyawan, dan kategori yang dikelola pengguna
- Transaksi: invoice, surat jalan, dan kwitansi
- Keuangan: kas masuk/keluar dan laporan
- Gaji: slip gaji karyawan beserta catatan kasnya
- Kehadiran: absensi harian, lembur, cuti, dan rekap bulanan
- Surat-surat: surat keluar, arsip surat masuk, disposisi, dan template
- Manajemen Sistem: status server, pengecekan layanan, backup, dan log

## Keamanan

Aplikasi belum memiliki login dan hanya ditujukan untuk penggunaan lokal. Secara default, aplikasi hanya menerima koneksi di `127.0.0.1` dari komputer yang sama. Jangan ubah host ke `0.0.0.0` atau membuka port aplikasi ke jaringan publik tanpa menambahkan autentikasi dan perlindungan yang memadai.
