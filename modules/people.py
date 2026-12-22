import csv
import io
import re
from datetime import datetime

from flask import (Blueprint, Response, abort, flash, redirect,
                   render_template, request, url_for)

from db import get_db
from modules.audit import log_activity

bp = Blueprint("people", __name__, url_prefix="/orang")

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
CREATE TABLE IF NOT EXISTS people_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nama TEXT NOT NULL COLLATE NOCASE UNIQUE
);
INSERT INTO people_categories (nama)
SELECT seed.nama
FROM (
    SELECT 'Pelanggan' AS nama
    UNION ALL SELECT 'Pemasok'
    UNION ALL SELECT 'Karyawan'
    UNION ALL SELECT 'Lainnya'
) AS seed
WHERE NOT EXISTS (SELECT 1 FROM people_categories);
INSERT OR IGNORE INTO people_categories (nama)
SELECT DISTINCT TRIM(kategori) FROM people WHERE TRIM(kategori) <> '';
"""


def get_categories():
    return [r["nama"] for r in get_db().execute(
        "SELECT nama FROM people_categories ORDER BY id"
    )]


def default_category(categories=None):
    categories = categories if categories is not None else get_categories()
    for preferred in ("Pelanggan", "Lainnya"):
        if preferred in categories:
            return preferred
    return categories[0] if categories else ""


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
    if kategori in get_categories():
        sql += " AND kategori = ?"
        params.append(kategori)
    if status == "aktif":
        sql += " AND aktif = 1"
    elif status == "nonaktif":
        sql += " AND aktif = 0"
    sql += " ORDER BY nama COLLATE NOCASE"
    rows = get_db().execute(sql, params).fetchall()
    return rows, {"q": q, "kategori": kategori, "status": status}


def _validate(form, categories):
    data = {f: form.get(f, "").strip() for f in FIELDS}
    data["aktif"] = 1 if form.get("aktif") else 0
    errors = {}
    if not data["nama"]:
        errors["nama"] = "Nama wajib diisi."
    if data["kategori"] not in categories:
        errors["kategori"] = "Pilih salah satu kategori."
    if data["email"] and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", data["email"]):
        errors["email"] = "Format email belum benar, contoh: nama@domain.com."
    return data, errors


@bp.route("/")
def index():
    rows, filters = _filtered()
    return render_template("people/list.html", rows=rows, filters=filters,
                           categories=get_categories())


@bp.route("/kategori", methods=["GET", "POST"])
def categories():
    db = get_db()
    errors = {}
    if request.method == "POST":
        nama = request.form.get("nama", "").strip()
        if not nama:
            errors["nama"] = "Nama kategori wajib diisi."
        elif len(nama) > 50:
            errors["nama"] = "Nama kategori maksimal 50 karakter."
        elif db.execute("SELECT 1 FROM people_categories WHERE nama = ? COLLATE NOCASE",
                        [nama]).fetchone():
            errors["nama"] = "Kategori tersebut sudah ada."
        else:
            db.execute("INSERT INTO people_categories (nama) VALUES (?)", [nama])
            db.commit()
            flash(f"Kategori {nama} ditambahkan.")
            return redirect(url_for("people.categories"))

    rows = db.execute(
        "SELECT c.id, c.nama, COUNT(p.id) AS jumlah FROM people_categories c "
        "LEFT JOIN people p ON p.kategori = c.nama COLLATE NOCASE "
        "GROUP BY c.id, c.nama ORDER BY c.id"
    ).fetchall()
    return render_template("people/categories.html", categories=rows, errors=errors)


@bp.post("/kategori/<int:category_id>/hapus")
def category_delete(category_id):
    db = get_db()
    category = db.execute("SELECT id, nama FROM people_categories WHERE id = ?",
                          [category_id]).fetchone()
    if category is None:
        abort(404)

    alternatives = [r["nama"] for r in db.execute(
        "SELECT nama FROM people_categories WHERE id != ? ORDER BY id", [category_id]
    )]
    if not alternatives:
        flash("Minimal harus ada satu kategori kontak.")
        return redirect(url_for("people.categories"))

    count = db.execute("SELECT COUNT(*) AS n FROM people WHERE kategori = ? COLLATE NOCASE",
                       [category["nama"]]).fetchone()["n"]
    replacement = request.form.get("ganti_ke", "")
    if count and replacement not in alternatives:
        flash("Pilih kategori pengganti agar data kontak tidak kehilangan kategori.")
        return redirect(url_for("people.categories"))
    if count:
        db.execute("UPDATE people SET kategori = ? WHERE kategori = ? COLLATE NOCASE",
                   [replacement, category["nama"]])
    db.execute("DELETE FROM people_categories WHERE id = ?", [category_id])
    db.commit()
    flash(f"Kategori {category['nama']} dihapus.")
    return redirect(url_for("people.categories"))


@bp.route("/baru", methods=["GET", "POST"])
def new():
    categories = get_categories()
    data, errors = {"kategori": default_category(categories), "aktif": 1}, {}
    if request.method == "POST":
        data, errors = _validate(request.form, categories)
        if not errors:
            get_db().execute(
                "INSERT INTO people (nama, kategori, nomor_induk, email, telepon,"
                " alamat, catatan, aktif, dibuat) VALUES (?,?,?,?,?,?,?,?,?)",
                [data[f] for f in FIELDS] + [data["aktif"], datetime.now().isoformat(timespec="seconds")],
            )
            get_db().commit()
            log_activity("data kontak", "simpan", data["nama"], data["kategori"])
            flash(f"{data['nama']} ditambahkan.")
            return redirect(url_for("people.index"))
    return render_template("people/form.html", data=data, errors=errors,
                           categories=categories, editing=False)


@bp.route("/<int:pid>/ubah", methods=["GET", "POST"])
def edit(pid):
    row = get_db().execute("SELECT * FROM people WHERE id = ?", [pid]).fetchone()
    if row is None:
        abort(404)
    data, errors = dict(row), {}
    categories = get_categories()
    if data["kategori"] not in categories:
        categories.append(data["kategori"])
    if request.method == "POST":
        data, errors = _validate(request.form, categories)
        if not errors:
            get_db().execute(
                "UPDATE people SET nama=?, kategori=?, nomor_induk=?, email=?,"
                " telepon=?, alamat=?, catatan=?, aktif=? WHERE id=?",
                [data[f] for f in FIELDS] + [data["aktif"], pid],
            )
            get_db().commit()
            log_activity("data kontak", "simpan", data["nama"], data["kategori"])
            flash("Perubahan disimpan.")
            return redirect(url_for("people.index"))
    return render_template("people/form.html", data=data, errors=errors,
                           categories=categories, editing=True, pid=pid)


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
    w.writerow(["Nama", "Kategori", "Nomor referensi", "Email", "Telepon", "Alamat", "Catatan", "Status"])
    for r in rows:
        w.writerow([r["nama"], r["kategori"], r["nomor_induk"], r["email"],
                    r["telepon"], r["alamat"], r["catatan"],
                    "Aktif" if r["aktif"] else "Nonaktif"])
    # utf-8-sig supaya Excel membaca huruf dengan benar
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=data-kontak.csv"})
