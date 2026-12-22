from db import get_db

LAYOUTS = (("minimalis", "Minimalis"), ("formal", "Formal"))
LAYOUT_MODULES = (
    ("sales", "Transaksi", "Invoice, surat jalan, dan kwitansi"),
    ("finance", "Keuangan", "Laporan kas"),
    ("payroll", "Gaji", "Slip gaji karyawan"),
    ("attendance", "Kehadiran", "Rekap kehadiran dan cuti bulanan"),
    ("letters", "Surat-surat", "Surat keluar, undangan, dan disposisi"),
)
DEFAULT_LAYOUTS = {"sales": "minimalis", "finance": "formal", "payroll": "minimalis",
                   "attendance": "formal", "letters": "formal"}
LAYOUT_VALUES = {value for value, _ in LAYOUTS}


def get_layouts():
    layouts = DEFAULT_LAYOUTS.copy()
    for row in get_db().execute("SELECT key, value FROM settings WHERE substr(key, 1, 7) = 'layout_'"):
        key = row["key"][7:]
        if key in layouts and row["value"] in LAYOUT_VALUES:
            layouts[key] = row["value"]
    return layouts


def layout_for(module):
    return get_layouts()[module]
