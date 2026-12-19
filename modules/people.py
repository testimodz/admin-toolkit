import csv
import io
import re
from datetime import datetime

from flask import (Blueprint, Response, abort, flash, redirect,
                   render_template, request, url_for)

from db import get_db

bp = Blueprint("people", __name__, url_prefix="/orang")

CATEGORIES = ["Karyawan", "Siswa", "Anggota", "Pelanggan", "Lainnya"]
FIELDS = ["nama", "kategori", "nomor_induk", "email", "telepon", "alamat", "catatan"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    nama        TEXT NOT NULL,
    kategori    TEXT NOT NULL,
    nomor_induk TEXT,
    email       TEXT,
    telepon     TEXT,
    alamat      TEXT,
    catatan     TEXT,
    aktif       INTEGER NOT NULL DEFAULT 1,
    dibuat      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_people_nama ON people(nama);
"""


def stats():
    rows = get_db().execute(
        "SELECT kategori, COUNT(*) AS n FROM people WHERE aktif = 1 GROUP BY kategori"
    ).fetchall()
    per = {r["kategori"]: r["n"] for r in rows}
    return {"total": sum(per.values()), "per_kategori": per}


def _filtered():
    q = request.args.get("q", "").strip()
    kategori = request.args.get("kategori", "")
    status = request.args.get("status", "aktif")

    sql, params = "SELECT * FROM people WHERE 1=1", []
    if q:
        sql += " AND (nama LIKE ? OR nomor_induk LIKE ? OR email LIKE ? OR telepon LIKE ?)"
        params += [f"%{q}%"] * 4
    if kategori in CATEGORIES:
        sql += " AND kategori = ?"
        params.append(kategori)
    if status == "aktif":
        sql += " AND aktif = 1"
    elif status == "nonaktif":
        sql += " AND aktif = 0"
    sql += " ORDER BY nama COLLATE NOCASE"
    rows = get_db().execute(sql, params).fetchall()
    return rows, {"q": q, "kategori": kategori, "status": status}


def _validate(form):
    data = {f: form.get(f, "").strip() for f in FIELDS}
    data["aktif"] = 1 if form.get("aktif") else 0
    errors = {}
    if not data["nama"]:
        errors["nama"] = "Nama wajib diisi."
    if data["kategori"] not in CATEGORIES:
        errors["kategori"] = "Pilih salah satu kategori."
    if data["email"] and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", data["email"]):
        errors["email"] = "Format email belum benar, contoh: nama@domain.com."
    return data, errors


@bp.route("/")
def index():
    rows, filters = _filtered()
    return render_template("people/list.html", rows=rows, filters=filters,
                           categories=CATEGORIES)


@bp.route("/baru", methods=["GET", "POST"])
def new():
    data, errors = {"kategori": CATEGORIES[0], "aktif": 1}, {}
    if request.method == "POST":
        data, errors = _validate(request.form)
        if not errors:
            get_db().execute(
                "INSERT INTO people (nama, kategori, nomor_induk, email, telepon,"
                " alamat, catatan, aktif, dibuat) VALUES (?,?,?,?,?,?,?,?,?)",
                [data[f] for f in FIELDS] + [data["aktif"], datetime.now().isoformat(timespec="seconds")],
            )
            get_db().commit()
            flash(f"{data['nama']} ditambahkan.")
            return redirect(url_for("people.index"))
    return render_template("people/form.html", data=data, errors=errors,
                           categories=CATEGORIES, editing=False)


@bp.route("/<int:pid>/ubah", methods=["GET", "POST"])
def edit(pid):
    row = get_db().execute("SELECT * FROM people WHERE id = ?", [pid]).fetchone()
    if row is None:
        abort(404)
    data, errors = dict(row), {}
    if request.method == "POST":
        data, errors = _validate(request.form)
        if not errors:
            get_db().execute(
                "UPDATE people SET nama=?, kategori=?, nomor_induk=?, email=?,"
                " telepon=?, alamat=?, catatan=?, aktif=? WHERE id=?",
                [data[f] for f in FIELDS] + [data["aktif"], pid],
            )
            get_db().commit()
            flash("Perubahan disimpan.")
            return redirect(url_for("people.index"))
    return render_template("people/form.html", data=data, errors=errors,
                           categories=CATEGORIES, editing=True, pid=pid)


@bp.route("/<int:pid>/hapus", methods=["POST"])
def delete(pid):
    get_db().execute("DELETE FROM people WHERE id = ?", [pid])
    get_db().commit()
    flash("Data dihapus.")
    return redirect(url_for("people.index"))


@bp.route("/ekspor.csv")
def export():
    rows, _ = _filtered()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Nama", "Kategori", "Nomor induk", "Email", "Telepon", "Alamat", "Catatan", "Status"])
    for r in rows:
        w.writerow([r["nama"], r["kategori"], r["nomor_induk"], r["email"],
                    r["telepon"], r["alamat"], r["catatan"],
                    "Aktif" if r["aktif"] else "Nonaktif"])
    # utf-8-sig supaya Excel membaca huruf dengan benar
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=data-orang.csv"})
