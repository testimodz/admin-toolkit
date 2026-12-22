import logging
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from importlib.metadata import version as pkg_version
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest

from flask import (Blueprint, abort, current_app, flash, redirect, render_template,
                   request, send_from_directory, url_for)

from db import get_db
from modules.audit import activity_list, activity_stats
from modules.settings import save_setting
from util import tgl

bp = Blueprint("server", __name__, url_prefix="/server")
log = logging.getLogger("toolkit")

TIMEOUT = 3
CHECK_TYPES = {"http": "Situs web (HTTP)", "tcp": "Port (TCP)", "systemd": "Layanan systemd"}
BACKUP_RE = re.compile(r"^backup-\d{8}-\d{6}\.zip$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS service_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, nama TEXT NOT NULL,
    jenis TEXT NOT NULL CHECK (jenis IN ('http', 'tcp', 'systemd')), target TEXT NOT NULL);
"""


# ---------- pengaturan kecil ----------

def get_setting(key, default=""):
    r = get_db().execute("SELECT value FROM settings WHERE key = ?", [key]).fetchone()
    return r["value"] if r and r["value"] not in (None, "") else default


# ---------- info sistem ----------

def _read(path):
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def meter(used, total):
    return {"used": used, "total": total, "pct": round(used * 100 / total) if total else 0}


def uptime_text():
    raw = _read("/proc/uptime").split()
    if not raw:
        return None
    s = int(float(raw[0]))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    parts = ([f"{d} hari"] if d else []) + ([f"{h} jam"] if h else []) + [f"{s // 60} menit"]
    return " ".join(parts)


def memory():
    info = {}
    for line in _read("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        try:
            info[k] = int(v.split()[0]) * 1024
        except (ValueError, IndexError):
            pass
    total, avail = info.get("MemTotal"), info.get("MemAvailable")
    return meter(total - avail, total) if total and avail is not None else None


def load():
    try:
        l1, l5, l15 = os.getloadavg()
    except (OSError, AttributeError):
        return None
    cpus = os.cpu_count() or 1
    return {"l1": l1, "l5": l5, "l15": l15, "cpus": cpus, "pct": min(round(l1 * 100 / cpus), 100)}


def disks():
    base = Path(current_app.config["DATABASE"]).parent
    targets = [("Disk data", base)]
    try:
        if os.stat(base).st_dev != os.stat("/").st_dev:
            targets.append(("Disk sistem (/)", Path("/")))
    except OSError:
        pass
    out = []
    for label, p in targets:
        u = shutil.disk_usage(p)
        out.append({"label": label, "free": u.free, **meter(u.used, u.total)})
    return out


def dir_size(path):
    path = Path(path)
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) if path.exists() else 0


def os_name():
    for line in _read("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip('"')
    return f"{platform.system()} {platform.release()}"


@bp.route("/")
def index():
    cfg = current_app.config
    data_dir = Path(cfg["DATABASE"]).parent
    return render_template(
        "server/status.html", tab="status", uptime=uptime_text(), mem=memory(), load=load(), disks=disks(),
        sizes={"db": Path(cfg["DATABASE"]).stat().st_size if Path(cfg["DATABASE"]).exists() else 0,
               "arsip": dir_size(cfg["ARSIP_DIR"]), "backup": dir_size(cfg["BACKUP_DIR"])},
        info={"Nama host": platform.node(), "Sistem": os_name(), "Kernel": platform.release(),
              "Python": platform.python_version(), "Flask": pkg_version("Flask"), "Folder data": str(data_dir)})


# ---------- layanan ----------

def run_check(c):
    start = time.perf_counter()
    ok, detail = False, ""
    try:
        if c["jenis"] == "http":
            req = urlrequest.Request(c["target"], headers={"User-Agent": "toolkit-admin/1.0"})
            try:
                with urlrequest.urlopen(req, timeout=TIMEOUT) as resp:
                    ok, detail = resp.status < 400, f"HTTP {resp.status}"
            except urlerror.HTTPError as e:
                ok, detail = e.code < 400, f"HTTP {e.code}"
        elif c["jenis"] == "tcp":
            host, port = c["target"].rsplit(":", 1)
            with socket.create_connection((host, int(port)), timeout=TIMEOUT):
                ok, detail = True, "Port terbuka"
        else:
            r = subprocess.run(["systemctl", "is-active", c["target"]],
                               capture_output=True, text=True, timeout=TIMEOUT)
            text = (r.stdout.strip() or r.stderr.strip() or "tidak diketahui").splitlines()[0]
            ok, detail = r.returncode == 0, text
    except FileNotFoundError:
        detail = "systemctl tidak tersedia di sistem ini"
    except subprocess.TimeoutExpired:
        detail = "Timeout"
    except (OSError, ValueError) as e:
        detail = str(getattr(e, "reason", e)) or e.__class__.__name__
    return {"ok": ok, "detail": detail, "ms": round((time.perf_counter() - start) * 1000)}


@bp.route("/layanan")
def services():
    rows = [dict(r) for r in get_db().execute("SELECT * FROM service_checks ORDER BY nama COLLATE NOCASE")]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for row, res in zip(rows, pool.map(run_check, rows)):
            row.update(res)
    for row in rows:
        if not row["ok"]:
            log.warning("Cek layanan gagal: %s (%s) - %s", row["nama"], row["target"], row["detail"])
    return render_template("server/services.html", tab="services", rows=rows, types=CHECK_TYPES,
                           checked_at=datetime.now().strftime("%H:%M:%S"))


def _target_error(jenis, target):
    if jenis == "http" and not re.fullmatch(r"https?://\S+", target):
        return "Alamat harus diawali http:// atau https://."
    if jenis == "tcp":
        m = re.fullmatch(r"([A-Za-z0-9.\-]+):(\d{1,5})", target)
        if not m or not 1 <= int(m.group(2)) <= 65535:
            return "Isi dengan format host:port, contoh 127.0.0.1:5432."
    if jenis == "systemd" and not re.fullmatch(r"[A-Za-z0-9@._:\-]+", target):
        return "Nama unit tidak valid, contoh: nginx.service."
    return None


@bp.route("/layanan/baru", methods=["GET", "POST"])
@bp.route("/layanan/<int:pid>/ubah", methods=["GET", "POST"])
def service_form(pid=None):
    db, errors, editing = get_db(), {}, bool(pid)
    data = dict(db.execute("SELECT * FROM service_checks WHERE id = ?", [pid]).fetchone() or abort(404)) \
        if pid else {"jenis": "http"}
    if request.method == "POST":
        data.update({k: request.form.get(k, "").strip() for k in ("nama", "jenis", "target")})
        if not data["nama"]:
            errors["nama"] = "Wajib diisi."
        if data["jenis"] not in CHECK_TYPES:
            errors["jenis"] = "Pilih jenis pengecekan."
        elif not data["target"]:
            errors["target"] = "Wajib diisi."
        else:
            err = _target_error(data["jenis"], data["target"])
            if err:
                errors["target"] = err
        if not errors:
            if pid:
                db.execute("UPDATE service_checks SET nama=?, jenis=?, target=? WHERE id=?",
                           [data["nama"], data["jenis"], data["target"], pid])
            else:
                db.execute("INSERT INTO service_checks (nama, jenis, target) VALUES (?, ?, ?)",
                           [data["nama"], data["jenis"], data["target"]])
            db.commit()
            flash("Layanan disimpan.")
            return redirect(url_for("server.services"))
    return render_template("server/service_form.html", tab="services", data=data, errors=errors,
                           editing=editing, types=CHECK_TYPES)


@bp.post("/layanan/<int:pid>/hapus")
def service_delete(pid):
    get_db().execute("DELETE FROM service_checks WHERE id = ?", [pid])
    get_db().commit()
    flash("Layanan dihapus dari daftar.")
    return redirect(url_for("server.services"))


# ---------- backup ----------

_lock = threading.Lock()
_last_check = 0.0


def backup_dir():
    p = Path(current_app.config["BACKUP_DIR"])
    p.mkdir(parents=True, exist_ok=True)
    return p


def list_backups():
    items = []
    for f in sorted(backup_dir().iterdir(), reverse=True):
        if BACKUP_RE.match(f.name):
            st = f.stat()
            items.append({"nama": f.name, "ukuran": st.st_size, "waktu": datetime.fromtimestamp(st.st_mtime)})
    return items


def prune():
    keep = max(int(get_setting("backup_simpan", "10") or 10), 1)
    for old in list_backups()[keep:]:
        (backup_dir() / old["nama"]).unlink(missing_ok=True)
        log.info("Backup lama dihapus: %s", old["nama"])


def make_backup(kind="manual"):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = backup_dir() / f"backup-{stamp}.zip"
    tmp_zip, tmp_db = backup_dir() / f"_zip-{stamp}.tmp", backup_dir() / f"_db-{stamp}.tmp"
    src, dst = sqlite3.connect(current_app.config["DATABASE"]), sqlite3.connect(tmp_db)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    try:
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(tmp_db, "toolkit.db")
            for f in sorted(Path(current_app.config["ARSIP_DIR"]).glob("*")):
                if f.is_file():
                    z.write(f, f"arsip/{f.name}")
        tmp_zip.replace(target)
    finally:
        tmp_db.unlink(missing_ok=True)
        tmp_zip.unlink(missing_ok=True)
    log.info("Backup %s dibuat: %s (%d byte)", kind, target.name, target.stat().st_size)
    prune()
    return target


@bp.before_app_request
def auto_backup():
    """Cek paling banyak sekali per jam; buat backup bila yang terakhir lebih dari 24 jam."""
    global _last_check
    if request.endpoint == "static" or time.time() - _last_check < 3600:
        return
    if not _lock.acquire(blocking=False):
        return
    try:
        _last_check = time.time()
        if get_setting("backup_otomatis", "1") != "1":
            return
        backups = list_backups()
        if not backups or datetime.now() - backups[0]["waktu"] > timedelta(hours=24):
            make_backup("otomatis")
    except Exception:
        log.exception("Backup otomatis gagal")
    finally:
        _lock.release()


def stats():
    backups = list_backups()
    if not backups:
        return {"last_backup": None}
    w = backups[0]["waktu"]
    return {"last_backup": f"{tgl(w.date().isoformat())} {w:%H:%M}"}


@bp.route("/backup")
def backups():
    return render_template("server/backup.html", tab="backup", items=list_backups(),
                           otomatis=get_setting("backup_otomatis", "1") == "1",
                           simpan=get_setting("backup_simpan", "10"))


@bp.post("/backup/buat")
def backup_create():
    try:
        name = make_backup("manual").name
        flash(f"Backup dibuat: {name}")
    except Exception:
        log.exception("Backup manual gagal")
        flash("Backup gagal. Lihat tab Log untuk detailnya.")
    return redirect(url_for("server.backups"))


@bp.post("/backup/pengaturan")
def backup_settings():
    save_setting("backup_otomatis", "1" if request.form.get("otomatis") else "0")
    simpan = request.form.get("simpan", type=int) or 10
    save_setting("backup_simpan", str(min(max(simpan, 1), 365)))
    get_db().commit()
    prune()
    flash("Pengaturan backup disimpan.")
    return redirect(url_for("server.backups"))


@bp.route("/backup/<nama>/unduh")
def backup_download(nama):
    if not BACKUP_RE.match(nama) or not (backup_dir() / nama).exists():
        abort(404)
    return send_from_directory(backup_dir(), nama, as_attachment=True)


@bp.route("/backup/<nama>/pulih")
def backup_restore(nama):
    """Pulihkan database dari file backup ZIP. Konfirmasi keras via parameter ?ya=1."""
    if not BACKUP_RE.match(nama) or not (backup_dir() / nama).exists():
        abort(404)
    if request.args.get("ya") != "1":
        flash("Konfirmasi pemulihan backup diperlukan.")
        return redirect(url_for("server.backups"))
    try:
        target = make_backup("sebelum-pulih-" + nama)
        tmp_restore = backup_dir() / f"_restore-{nama}.tmp"
        with zipfile.ZipFile(backup_dir() / nama) as z:
            z.extract("toolkit.db", tmp_restore.parent)
        db_path = Path(current_app.config["DATABASE"])
        db_path.unlink(missing_ok=True)
        (tmp_restore.parent / "toolkit.db").replace(db_path)
        log.info("Backup dipulihkan: %s (sebelumnya dicadangkan ke %s)", nama, target.name)
        flash(f"Data berhasil dipulihkan dari {nama}. Cadangan sebelum pemulihan: {target.name}")
    except Exception:
        log.exception("Pulih backup gagal")
        flash("Gagal memulihkan backup. Lihat tab Log untuk detailnya.")
    return redirect(url_for("server.backups"))


@bp.post("/backup/<nama>/hapus")
def backup_delete(nama):
    if not BACKUP_RE.match(nama):
        abort(404)
    (backup_dir() / nama).unlink(missing_ok=True)
    log.info("Backup dihapus manual: %s", nama)
    flash("Backup dihapus.")
    return redirect(url_for("server.backups"))


# ---------- log ----------

def tail(path, n=200):
    try:
        with open(path, "rb") as f:
            f.seek(max(Path(path).stat().st_size - 200_000, 0))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    return text.splitlines()[-n:][::-1]


@bp.route("/log")
def logs():
    db = get_db()
    units = [r["target"] for r in db.execute(
        "SELECT DISTINCT target FROM service_checks WHERE jenis = 'systemd' ORDER BY target")]
    unit = request.args.get("unit", "")
    n = min(max(request.args.get("n", 100, type=int), 10), 500)
    journal = None
    if unit in units:  # hanya unit yang terdaftar di tab Layanan
        try:
            r = subprocess.run(["journalctl", "-u", unit, "-n", str(n), "--no-pager", "-o", "short-iso"],
                               capture_output=True, text=True, timeout=8)
            journal = (r.stdout or r.stderr or "Tidak ada keluaran.")[-200_000:]
        except FileNotFoundError:
            journal = "journalctl tidak tersedia di sistem ini."
        except subprocess.TimeoutExpired:
            journal = "journalctl terlalu lama merespons."
    return render_template("server/log.html", tab="log", lines=tail(current_app.config["LOG_FILE"]),
                           units=units, unit=unit, n=n, journal=journal)


@bp.route("/aktivitas")
def activity():
    modul = request.args.get("modul", "")
    q = request.args.get("q", "").strip()
    stats = activity_stats()
    rows = activity_list(modul=modul or None, q=q, limit=200)
    modul_list = [r["modul"] for r in get_db().execute(
        "SELECT DISTINCT modul FROM activity_log ORDER BY modul")]
    return render_template("server/activity.html", tab="activity", stats=stats, rows=rows,
                           modul_list=modul_list, modul=modul, q=q)


@bp.route("/maintenance")
def maintenance():
    db = get_db()
    tables = [r["name"] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
    table_stats = []
    for t in tables:
        try:
            n = db.execute(f"SELECT COUNT(*) AS n FROM [{t}]").fetchone()["n"]
            table_stats.append({"nama": t, "baris": n})
        except sqlite3.Error:
            table_stats.append({"nama": t, "baris": None})
    flash_message = None
    if request.args.get("aksi") == "vacuum":
        db.execute("VACUUM")
        db.commit()
        log.info("Database vacuum dilakukan")
        flash_message = "Database vacuum selesai (ruang kosong dikembalikan ke sistem)."
    elif request.args.get("aksi") == "reindex":
        db.execute("REINDEX")
        db.commit()
        log.info("Database reindex dilakukan")
        flash_message = "Reindex selesai (indeks database dibangun ulang)."
    return render_template("server/maintenance.html", tab="maintenance", tables=table_stats,
                           integrity=integrity, flash_message=flash_message)
