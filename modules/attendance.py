import csv
import io
import re
import sqlite3
from datetime import date

from flask import (Blueprint, Response, abort, flash, redirect, render_template,
                   request, url_for)

from db import get_db
from modules.document_layouts import layout_for
from modules.payroll import employee_names
from modules.sales import ensure_person
from modules.settings import get_settings
from util import MONTHS, nice, terbilang, to_num

bp = Blueprint("attendance", __name__, url_prefix="/kehadiran")

STATUS = ["Hadir", "Izin", "Sakit", "Cuti", "Libur", "Alpa"]
COLUMNS = ("tanggal", "karyawan", "status", "jam_masuk", "jam_pulang", "lembur", "keterangan")

SCHEMA = """
CREATE TABLE IF NOT EXISTS attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tanggal TEXT NOT NULL,
    karyawan TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Hadir',
    jam_masuk TEXT,
    jam_pulang TEXT,
    lembur REAL NOT NULL DEFAULT 0,
    keterangan TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_attendance_unik ON attendance(tanggal, karyawan);
CREATE INDEX IF NOT EXISTS idx_attendance_tanggal ON attendance(tanggal);
"""

# ---------- helper ----------

def _month():
    bulan = request.args.get("bulan")
    if bulan is None:
        bulan = date.today().strftime("%Y-%m")
    return bulan if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", bulan) else ""

def periode_label(bulan):
    try:
        return f"{MONTHS[int(bulan[5:7]) - 1]} {bulan[:4]}"
    except (ValueError, IndexError):
        return bulan

def fields(form, *names):
    return {n: form.get(n, "").strip() for n in names}

def _filters():
    bulan = _month()
    status = request.args.get("status", "")
    q = request.args.get("q", "").strip()
    sql, params = " WHERE 1=1", []
    if bulan:
        sql += " AND substr(tanggal, 1, 7) = ?"
        params.append(bulan)
    if status in STATUS:
        sql += " AND status = ?"
        params.append(status)
    if q:
        sql += " AND (karyawan LIKE ? OR keterangan LIKE ?)"
        params += [f"%{q}%"] * 2
    return sql, params, {"bulan": bulan, "status": status, "q": q}

def _rows():
    sql, params, filters = _filters()
    rows = get_db().execute(
        "SELECT * FROM attendance" + sql + " ORDER BY tanggal DESC, karyawan COLLATE NOCASE", params
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["lembur"] = nice(d["lembur"])
        out.append(d)
    return out, filters

def stats():
    today = date.today().isoformat()
    rows = get_db().execute(
        "SELECT status, COUNT(*) AS n FROM attendance WHERE tanggal = ? GROUP BY status", [today]
    ).fetchall()
    per = {r["status"]: r["n"] for r in rows}
    return {"hadir": per.get("Hadir", 0), "total": sum(per.values())}

# ---------- absensi ----------

@bp.route("/")
def index():
    rows, filters = _rows()
    hadir = sum(1 for r in rows if r["status"] == "Hadir")
    return render_template("attendance/list.html", tab="harian", rows=rows, filters=filters,
                           status_list=STATUS, hadir=hadir)

@bp.route("/baru", methods=["GET", "POST"])
@bp.route("/<int:pid>/ubah", methods=["GET", "POST"])
def form(pid=None):
    db, errors, editing = get_db(), {}, bool(pid)
    if pid:
        row = db.execute("SELECT * FROM attendance WHERE id = ?", [pid]).fetchone() or abort(404)
        data = dict(row)
        data["lembur"] = nice(data["lembur"])
    else:
        data = {"tanggal": date.today().isoformat(), "status": STATUS[0], "lembur": 0}
    if request.method == "POST":
        f = request.form
        data.update(fields(f, *COLUMNS))
        data["lembur"] = max(to_num(data["lembur"]), 0)
        data["status"] = data["status"] if data["status"] in STATUS else STATUS[0]
        if not data["tanggal"]:
            errors["tanggal"] = "Wajib diisi."
        elif not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data["tanggal"]):
            errors["tanggal"] = "Tanggal tidak valid."
        if not data["karyawan"]:
            errors["karyawan"] = "Wajib diisi."
        for key, label in (("jam_masuk", "Jam masuk"), ("jam_pulang", "Jam pulang")):
            if data[key] and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", data[key]):
                errors[key] = "Format jam harus HH:MM."
        if data["status"] != "Hadir":
            data["jam_masuk"] = data["jam_pulang"] = ""
            data["lembur"] = 0
        if not errors:
            try:
                if pid:
                    db.execute(f"UPDATE attendance SET {', '.join(c + '=?' for c in COLUMNS)} WHERE id = ?",
                               [data[c] for c in COLUMNS] + [pid])
                else:
                    db.execute(f"INSERT INTO attendance ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
                               [data[c] for c in COLUMNS])
                if f.get("simpan_orang"):
                    ensure_employee(data["karyawan"])
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                errors["karyawan"] = "Karyawan ini sudah punya catatan kehadiran pada tanggal tersebut."
            else:
                flash("Kehadiran disimpan.")
                return redirect(url_for("attendance.index", bulan=data["tanggal"][:7]))
    return render_template("attendance/form.html", tab="harian", data=data, errors=errors,
                           editing=editing, status_list=STATUS, people=employee_names())

def ensure_employee(nama):
    ensure_person(nama, "", "Karyawan")

@bp.post("/<int:pid>/hapus")
def delete(pid):
    get_db().execute("DELETE FROM attendance WHERE id = ?", [pid])
    get_db().commit()
    flash("Catatan kehadiran dihapus.")
    return redirect(request.referrer or url_for("attendance.index"))

@bp.route("/ekspor.csv")
def export():
    rows, filters = _rows()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Tanggal", "Karyawan", "Status", "Jam masuk", "Jam pulang", "Lembur (jam)", "Keterangan"])
    for r in rows:
        w.writerow([r["tanggal"], r["karyawan"], r["status"], r["jam_masuk"] or "",
                    r["jam_pulang"] or "", r["lembur"], r["keterangan"] or ""])
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=kehadiran.csv"})

# ---------- rekap ----------

def _recap(bulan):
    rows = get_db().execute(
        "SELECT karyawan, "
        + ", ".join(f"SUM(CASE WHEN status = '{s}' THEN 1 ELSE 0 END) AS s{i}" for i, s in enumerate(STATUS))
        + ", COALESCE(SUM(lembur), 0) AS lembur FROM attendance"
        " WHERE substr(tanggal, 1, 7) = ? GROUP BY karyawan ORDER BY karyawan COLLATE NOCASE",
        [bulan]).fetchall()
    out, totals = [], {s: 0 for s in STATUS}
    totals["lembur"] = 0
    for r in rows:
        d = {"karyawan": r["karyawan"], "lembur": nice(r["lembur"]),
             "total": sum(r[f"s{i}"] for i in range(len(STATUS)))}
        for i, s in enumerate(STATUS):
            d[s] = r[f"s{i}"]
            totals[s] += r[f"s{i}"]
        totals["lembur"] += d["lembur"]
        out.append(d)
    totals["lembur"] = nice(totals["lembur"])
    return out, totals

def _recap_years():
    years = {r["y"] for r in get_db().execute(
        "SELECT DISTINCT substr(tanggal, 1, 4) AS y FROM attendance")}
    years.add(str(date.today().year))
    return sorted(years, reverse=True)

@bp.route("/rekap")
def recap():
    bulan = _month() or date.today().strftime("%Y-%m")
    rows, totals = _recap(bulan)
    return render_template("attendance/recap.html", tab="recap", bulan=bulan,
                           periode_label=periode_label(bulan), rows=rows,
                           totals=totals, status_list=STATUS)

@bp.route("/rekap/cetak")
def recap_print():
    bulan = _month() or date.today().strftime("%Y-%m")
    rows, totals = _recap(bulan)
    return render_template("attendance/print_recap.html", periode_label=periode_label(bulan),
                           bulan=bulan, rows=rows, totals=totals, status_list=STATUS,
                           s=get_settings(), layout=layout_for("attendance"))

# ---------- bulk absensi ----------

def _get_employees():
    return [r["nama"] for r in get_db().execute(
        "SELECT nama FROM people WHERE aktif = 1 AND kategori = 'Karyawan' ORDER BY nama COLLATE NOCASE"
    ).fetchall()]

@bp.route("/bulk")
def bulk_index():
    today = date.today().isoformat()
    target = request.args.get("tanggal", today)
    rows = get_db().execute(
        "SELECT karyawan, status, jam_masuk, jam_pulang, lembur, keterangan FROM attendance WHERE tanggal = ?",
        [target]).fetchall()
    existing = {r["karyawan"]: dict(r) for r in rows}
    employees = _get_employees()
    return render_template("attendance/bulk.html", target=target, employees=employees,
                           existing=existing, status_list=STATUS)

@bp.post("/bulk")
def bulk_save():
    target = request.form.get("tanggal", date.today().isoformat())
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", target):
        flash("Tanggal tidak valid.")
        return redirect(url_for("attendance.bulk_index", tanggal=target))
    employees = _get_employees()
    db = get_db()
    count = 0
    for nama in employees:
        pref = f"{nama}"
        status = request.form.get(f"status_{pref}", "Hadir")
        if status not in STATUS:
            status = "Hadir"
        jam_masuk = request.form.get(f"jam_masuk_{pref}", "").strip()
        jam_pulang = request.form.get(f"jam_pulang_{pref}", "").strip()
        lembur = request.form.get(f"lembur_{pref}", "").strip()
        keterangan = request.form.get(f"keterangan_{pref}", "").strip()
        if status != "Hadir":
            jam_masuk = jam_pulang = ""
            lembur = "0"
        if not jam_masuk and not jam_pulang and not keterangan and status == "Hadir" and not lembur:
            continue  # skip default hadir tanpa keterangan
        try:
            lembur_val = float(lembur) if lembur else 0
        except ValueError:
            lembur_val = 0
        if jam_masuk and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", jam_masuk):
            jam_masuk = ""
        if jam_pulang and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", jam_pulang):
            jam_pulang = ""
        db.execute(
            "INSERT INTO attendance (tanggal, karyawan, status, jam_masuk, jam_pulang, lembur, keterangan)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(tanggal, karyawan) DO UPDATE SET"
            " status=excluded.status, jam_masuk=excluded.jam_masuk, jam_pulang=excluded.jam_pulang,"
            " lembur=excluded.lembur, keterangan=excluded.keterangan",
            [target, nama, status, jam_masuk, jam_pulang, lembur_val, keterangan])
        count += 1
    db.commit()
    flash(f"Bulk absensi {target} disimpan untuk {count} karyawan.")
    return redirect(url_for("attendance.index", bulan=target[:7]))
