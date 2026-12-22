import csv
import io
import re
import sqlite3
from datetime import date

from flask import (Blueprint, Response, abort, flash, redirect, render_template,
                   request, url_for)

from db import get_db
from modules.audit import log_activity
from modules.document_layouts import layout_for
from modules.sales import METODE
from modules.settings import get_settings
from util import MONTHS, rnd, to_num

bp = Blueprint("finance", __name__, url_prefix="/keuangan")

JENIS = ["Masuk", "Keluar"]
KATEGORI = ["Penjualan", "Pembelian barang", "Gaji", "Operasional", "Transportasi",
            "Listrik, air, internet", "Sewa", "Lainnya"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS cash (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tanggal TEXT NOT NULL,
    jenis TEXT NOT NULL CHECK (jenis IN ('Masuk', 'Keluar')),
    kategori TEXT NOT NULL,
    keterangan TEXT,
    jumlah INTEGER NOT NULL CHECK (jumlah > 0),
    metode TEXT NOT NULL DEFAULT 'Tunai',
    receipt_id INTEGER UNIQUE REFERENCES receipts(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_cash_tanggal ON cash(tanggal);
"""

PENDING = "FROM receipts WHERE id NOT IN (SELECT receipt_id FROM cash WHERE receipt_id IS NOT NULL)"


def stats():
    bulan = date.today().strftime("%Y-%m")
    rows = get_db().execute(
        "SELECT jenis, SUM(jumlah) AS n FROM cash WHERE substr(tanggal, 1, 7) = ? GROUP BY jenis",
        [bulan]).fetchall()
    d = {r["jenis"]: r["n"] for r in rows}
    return {"ada": bool(rows), "masuk": d.get("Masuk", 0), "keluar": d.get("Keluar", 0)}


def _filters():
    bulan = request.args.get("bulan")
    if bulan is None:
        bulan = date.today().strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-\d{2}", bulan):
        bulan = ""
    jenis = request.args.get("jenis", "")
    q = request.args.get("q", "").strip()
    sql, params = " WHERE 1=1", []
    if bulan:
        sql += " AND substr(c.tanggal, 1, 7) = ?"
        params.append(bulan)
    if jenis in JENIS:
        sql += " AND c.jenis = ?"
        params.append(jenis)
    if q:
        sql += " AND (c.kategori LIKE ? OR c.keterangan LIKE ?)"
        params += [f"%{q}%"] * 2
    return sql, params, {"bulan": bulan, "jenis": jenis, "q": q}


def _rows():
    sql, params, filters = _filters()
    rows = get_db().execute(
        "SELECT c.*, r.nomor AS kw_nomor FROM cash c LEFT JOIN receipts r ON r.id = c.receipt_id"
        + sql + " ORDER BY c.tanggal DESC, c.id DESC", params).fetchall()
    return rows, filters


@bp.route("/")
def index():
    rows, filters = _rows()
    masuk = sum(r["jumlah"] for r in rows if r["jenis"] == "Masuk")
    keluar = sum(r["jumlah"] for r in rows if r["jenis"] == "Keluar")
    pending = get_db().execute(f"SELECT COUNT(*) AS n {PENDING}").fetchone()["n"]
    return render_template("finance/list.html", tab="cash", rows=rows, filters=filters, jenis_list=JENIS,
                           masuk=masuk, keluar=keluar, saldo=masuk - keluar, pending=pending)


@bp.route("/baru", methods=["GET", "POST"])
@bp.route("/<int:pid>/ubah", methods=["GET", "POST"])
def form(pid=None):
    db, errors, editing = get_db(), {}, bool(pid)
    if pid:
        row = db.execute("SELECT * FROM cash WHERE id = ?", [pid]).fetchone() or abort(404)
        data = dict(row)
    else:
        jenis = request.args.get("jenis")
        data = {"tanggal": date.today().isoformat(), "metode": METODE[0],
                "jenis": jenis if jenis in JENIS else "Keluar"}
    if request.method == "POST":
        f = request.form
        data.update({k: f.get(k, "").strip() for k in ("tanggal", "kategori", "keterangan")})
        data["jenis"] = f.get("jenis") if f.get("jenis") in JENIS else "Keluar"
        data["metode"] = f.get("metode") if f.get("metode") in METODE else METODE[0]
        data["jumlah"] = rnd(to_num(f.get("jumlah")))
        if not data["tanggal"]:
            errors["tanggal"] = "Wajib diisi."
        if not data["kategori"]:
            errors["kategori"] = "Wajib diisi."
        if data["jumlah"] <= 0:
            errors["jumlah"] = "Jumlah harus lebih dari 0."
        if not errors:
            cols = ("tanggal", "jenis", "kategori", "keterangan", "jumlah", "metode")
            if pid:
                db.execute(f"UPDATE cash SET {', '.join(c + '=?' for c in cols)} WHERE id = ?",
                           [data[c] for c in cols] + [pid])
            else:
                db.execute(f"INSERT INTO cash ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                           [data[c] for c in cols])
            db.commit()
            log_activity("keuangan", "simpan", str(data.get("id") or ""),
                         f"{data.get('jenis')} {data.get('keterangan')} {data.get('jumlah')}")
            flash("Transaksi disimpan.")
            return redirect(url_for("finance.index", bulan=data["tanggal"][:7]))
    cats = KATEGORI + [r["kategori"] for r in db.execute(
        "SELECT DISTINCT kategori FROM cash ORDER BY kategori") if r["kategori"] not in KATEGORI]
    return render_template("finance/form.html", tab="cash", data=data, errors=errors, editing=editing,
                           jenis_list=JENIS, metode=METODE, categories=cats)


@bp.post("/<int:pid>/hapus")
def delete(pid):
    db = get_db()
    row = db.execute("SELECT tanggal, jenis, keterangan FROM cash WHERE id = ?", [pid]).fetchone()
    if row is None:
        abort(404)
    db.execute("DELETE FROM cash WHERE id = ?", [pid])
    db.commit()
    log_activity("keuangan", "hapus", str(row["tanggal"]), f"{row['jenis']} {row['keterangan']}")
    flash("Transaksi dihapus.")
    return redirect(request.referrer or url_for("finance.index"))


@bp.post("/sinkron")
def sync():
    db = get_db()
    n = db.execute(f"SELECT COUNT(*) AS n {PENDING}").fetchone()["n"]
    db.execute(
        "INSERT INTO cash (tanggal, jenis, kategori, keterangan, jumlah, metode, receipt_id) "
        "SELECT tanggal, 'Masuk', 'Penjualan', untuk || ' (' || diterima_dari || ')', jumlah, metode, id "
        + PENDING)
    db.commit()
    flash(f"{n} kwitansi dicatat sebagai uang masuk." if n else "Semua kwitansi sudah tercatat.")
    return redirect(url_for("finance.index", bulan=""))


@bp.route("/ekspor.csv")
def export():
    rows, _ = _rows()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Tanggal", "Jenis", "Kategori", "Keterangan", "Metode", "Masuk", "Keluar"])
    for r in rows:
        m = r["jumlah"] if r["jenis"] == "Masuk" else ""
        k = r["jumlah"] if r["jenis"] == "Keluar" else ""
        w.writerow([r["tanggal"], r["jenis"], r["kategori"], r["keterangan"], r["metode"], m, k])
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=kas.csv"})


def _balance_before(day):
    return get_db().execute(
        "SELECT COALESCE(SUM(CASE jenis WHEN 'Masuk' THEN jumlah ELSE -jumlah END), 0) AS n "
        "FROM cash WHERE tanggal < ?", [day]).fetchone()["n"]


def _year_data(tahun):
    months = [{"nama": MONTHS[i], "bln": f"{tahun}-{i + 1:02d}", "masuk": 0, "keluar": 0} for i in range(12)]
    for r in get_db().execute(
            "SELECT substr(tanggal, 6, 2) AS m, jenis, SUM(jumlah) AS n FROM cash "
            "WHERE substr(tanggal, 1, 4) = ? GROUP BY m, jenis", [tahun]):
        months[int(r["m"]) - 1][r["jenis"].lower()] = r["n"]
    for m in months:
        m["selisih"] = m["masuk"] - m["keluar"]
    tot = {"masuk": sum(m["masuk"] for m in months), "keluar": sum(m["keluar"] for m in months)}
    tot["selisih"] = tot["masuk"] - tot["keluar"]
    return months, tot


def _recap(length, value):
    kat = {"Masuk": [], "Keluar": []}
    for r in get_db().execute(
            f"SELECT jenis, kategori, SUM(jumlah) AS n FROM cash WHERE substr(tanggal, 1, {int(length)}) = ? "
            "GROUP BY jenis, kategori ORDER BY n DESC", [value]):
        kat[r["jenis"]].append(dict(r))
    return kat


@bp.route("/laporan")
def report():
    db = get_db()
    tahun = request.args.get("tahun", "")
    if not re.fullmatch(r"\d{4}", tahun):
        tahun = str(date.today().year)
    years = sorted({r["y"] for r in db.execute("SELECT DISTINCT substr(tanggal, 1, 4) AS y FROM cash")}
                   | {str(date.today().year)}, reverse=True)
    months, tot = _year_data(tahun)
    peak = max([m[k] for m in months for k in ("masuk", "keluar")] + [1])
    for m in months:
        m["pm"], m["pk"] = round(m["masuk"] * 100 / peak, 1), round(m["keluar"] * 100 / peak, 1)
    return render_template("finance/report.html", tab="report", tahun=tahun, years=years,
                           months=months, tot=tot, kat=_recap(4, tahun))


@bp.route("/laporan/cetak")
def report_print():
    db = get_db()
    bulan = request.args.get("bulan", "")
    if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", bulan):
        awal = _balance_before(bulan + "-01")
        run, entries = awal, []
        for r in db.execute("SELECT c.*, r.nomor AS kw_nomor FROM cash c LEFT JOIN receipts r ON r.id = c.receipt_id "
                            "WHERE substr(c.tanggal, 1, 7) = ? ORDER BY c.tanggal, c.id", [bulan]):
            run += r["jumlah"] if r["jenis"] == "Masuk" else -r["jumlah"]
            entries.append({**dict(r), "saldo": run})
        tot = {"masuk": sum(e["jumlah"] for e in entries if e["jenis"] == "Masuk"),
               "keluar": sum(e["jumlah"] for e in entries if e["jenis"] == "Keluar")}
        return render_template("finance/print_report.html", mode="bulan", s=get_settings(),
                               periode=f"{MONTHS[int(bulan[5:]) - 1]} {bulan[:4]}", awal=awal, akhir=run,
                               entries=entries, tot=tot, kat=_recap(7, bulan),
                               layout=layout_for("finance"))
    tahun = request.args.get("tahun", "")
    if not re.fullmatch(r"\d{4}", tahun):
        tahun = str(date.today().year)
    months, tot = _year_data(tahun)
    awal = _balance_before(tahun + "-01-01")
    run = awal
    for m in months:
        run += m["selisih"]
        m["saldo"] = run
    return render_template("finance/print_report.html", mode="tahun", s=get_settings(), periode=f"Tahun {tahun}",
                           awal=awal, akhir=run, months=months, tot=tot, kat=_recap(4, tahun),
                           layout=layout_for("finance"))
