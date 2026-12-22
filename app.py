import logging
import secrets
from logging.handlers import RotatingFileHandler
from pathlib import Path
from flask import Flask, render_template

import db
import util
from modules import attendance, audit, finance, letters, payroll, people, sales, server, settings

BASE = Path(__file__).parent

# Tambah modul baru: buat blueprint di modules/, daftarkan di create_app(),
# lalu ubah ready=True di sini.
MODULES = [
    {"icon": "users", "label": "Data Kontak", "endpoint": "people.index", "ready": True,
     "desc": "Pelanggan, pemasok, karyawan, dan pihak lainnya"},
    {"icon": "receipt", "label": "Transaksi", "endpoint": "sales.index", "ready": True,
     "desc": "Invoice, surat jalan, dan kwitansi"},
    {"icon": "wallet", "label": "Keuangan", "endpoint": "finance.index", "ready": True,
     "desc": "Pencatatan kas dan laporan keuangan"},
    {"icon": "payroll", "label": "Gaji", "endpoint": "payroll.index", "ready": True,
     "desc": "Slip gaji karyawan beserta catatan kasnya"},
    {"icon": "attendance", "label": "Kehadiran", "endpoint": "attendance.index", "ready": True,
     "desc": "Absensi harian, lembur, cuti, dan rekap bulanan"},
    {"icon": "mail", "label": "Surat-surat", "endpoint": "letters.index", "ready": True,
     "desc": "Surat umum, arsip, disposisi, dan penomoran"},
    {"icon": "server", "label": "Manajemen Sistem", "endpoint": "server.index", "ready": True,
     "desc": "Status server, pengecekan layanan, backup, dan log"},
]


def create_app():
    app = Flask(__name__)
    app.config["DATABASE"] = BASE / "data" / "toolkit.db"
    app.config["ARSIP_DIR"] = BASE / "data" / "arsip"
    app.config["BACKUP_DIR"] = BASE / "data" / "backup"
    app.config["LOG_FILE"] = BASE / "data" / "toolkit.log"
    app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024
    app.config["ARSIP_DIR"].mkdir(parents=True, exist_ok=True)

    # kunci sesi dibuat sekali per instalasi dan disimpan di data/ (tidak ikut git)
    key_file = BASE / "data" / ".secret_key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
    app.config["SECRET_KEY"] = key_file.read_text().strip()

    logger = logging.getLogger("toolkit")
    if not logger.handlers:
        handler = RotatingFileHandler(app.config["LOG_FILE"], maxBytes=500_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)

    db.init_app(app, [people.SCHEMA, sales.SCHEMA, finance.SCHEMA, letters.SCHEMA, server.SCHEMA,
                      payroll.SCHEMA, attendance.SCHEMA, audit.SCHEMA])
    app.register_blueprint(settings.bp)
    app.register_blueprint(people.bp)
    app.register_blueprint(sales.bp)
    app.register_blueprint(finance.bp)
    app.register_blueprint(letters.bp)
    app.register_blueprint(server.bp)
    app.register_blueprint(payroll.bp)
    app.register_blueprint(attendance.bp)

    for fn in (util.rp, util.tgl, util.qty):
        app.add_template_filter(fn, fn.__name__)
    app.add_template_filter(util.size, "ukuran")

    @app.context_processor
    def inject_modules():
        return {"modules": MODULES, "brand": settings.get_settings()}

    @app.route("/")
    def home():
        return render_template("home.html", today=util.hari_ini(), stats=people.stats(), sales=sales.stats(),
                               cash=finance.stats(), letters=letters.stats(),
                               server=server.stats(), payroll=payroll.stats(),
                               presence=attendance.stats())

    logger.info("Aplikasi dimulai")
    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000, debug=True)
