# Daftar modul aplikasi (dipakai app.py untuk sidebar dan settings.py untuk manajemen modul).
# Ubah ready default di sini bila modul baru belum siap dipakai.
MODULES_DEF = [
    {"icon": "users", "label": "Data Kontak", "endpoint": "people.index",
     "desc": "Pelanggan, pemasok, karyawan, dan pihak lainnya"},
    {"icon": "payroll", "label": "Gaji", "endpoint": "payroll.index",
     "desc": "Slip gaji karyawan beserta catatan kasnya"},
    {"icon": "attendance", "label": "Kehadiran", "endpoint": "attendance.index",
     "desc": "Absensi harian, lembur, cuti, dan rekap bulanan"},
    {"icon": "wallet", "label": "Keuangan", "endpoint": "finance.index",
     "desc": "Pencatatan kas dan laporan keuangan"},
    {"icon": "server", "label": "Sistem", "endpoint": "server.index",
     "desc": "Status server, pengecekan layanan, backup, dan log"},
    {"icon": "mail", "label": "Surat-surat", "endpoint": "letters.index",
     "desc": "Surat umum, arsip, disposisi, dan penomoran"},
    {"icon": "receipt", "label": "Transaksi", "endpoint": "sales.index",
     "desc": "Invoice, surat jalan, dan kwitansi"},
]

# Modul teknis yang dipatok di paling bawah sidebar (di atas Pengaturan), tidak ikut urutan A-Z.
BOTTOM_ENDPOINTS = {"server.index"}


def is_bottom(endpoint):
    return endpoint in BOTTOM_ENDPOINTS


def build_modules(settings):
    """Bangun daftar modul dengan readiness dari settings (default aktif), urut A-Z.

    Modul teknis (Sistem) merapat ke bawah; di template dipisah lewat `is_bottom`.
    """
    modules = []
    for m in MODULES_DEF:
        key = "modul_" + m["endpoint"]
        val = settings.get(key)
        ready = True if val is None else val == "1"
        modules.append({**m, "ready": ready})
    return sorted(modules, key=lambda m: (is_bottom(m["endpoint"]), m["label"].lower()))
