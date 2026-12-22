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
from modules.sales import METODE, ensure_person
from modules.settings import get_settings
from util import MONTHS, rnd, terbilang, to_num

bp = Blueprint("payroll", __name__, url_prefix="/gaji")

ITEM_JENIS = ["Pendapatan", "Potongan"]
KAS_KATEGORI = "Gaji"
STATUS_KARYAWAN = ["", "Karyawan Tetap", "Karyawan Kontrak", "Magang", "Harian / Lepas"]

# rincian standar slip gaji; baris yang tidak diisi tidak ikut tercetak
PENDAPATAN_FIELDS = (
    ("gaji_pokok", "Gaji pokok"),
    ("tunjangan", "Tunjangan"),
    ("uang_makan", "Uang makan"),
    ("lembur", "Uang lembur"),
    ("bonus", "Bonus / insentif"),
)
POTONGAN_FIELDS = (
    ("bpjs", "BPJS / iuran"),
    ("potongan_absen", "Potongan absen"),
    ("potongan_lain", "Potongan lain-lain"),
)
FIXED_SECTIONS = (("Pendapatan", PENDAPATAN_FIELDS), ("Potongan", POTONGAN_FIELDS))

SCHEMA = """
CREATE TABLE IF NOT EXISTS payslips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nomor TEXT NOT NULL UNIQUE,
    periode TEXT NOT NULL,
    tanggal TEXT NOT NULL,
    karyawan TEXT NOT NULL,
    jabatan TEXT,
    status TEXT,
    metode TEXT NOT NULL DEFAULT 'Tunai',
    pph_persen REAL NOT NULL DEFAULT 0,
    catatan TEXT,
    cash_id INTEGER UNIQUE REFERENCES cash(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS payslip_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slip_id INTEGER NOT NULL REFERENCES payslips(id) ON DELETE CASCADE,
    jenis TEXT NOT NULL CHECK (jenis IN ('Pendapatan', 'Potongan')),
    deskripsi TEXT NOT NULL,
    jumlah INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payslips_periode ON payslips(periode);
"""

PEND = ("COALESCE((SELECT SUM(jumlah) FROM payslip_items "
        "WHERE slip_id = p.id AND jenis = 'Pendapatan'), 0)")
POT = ("COALESCE((SELECT SUM(jumlah) FROM payslip_items "
       "WHERE slip_id = p.id AND jenis = 'Potongan'), 0)")

# ---------- helper ----------

def ensure_columns():
    """Tambah kolom baru pada database yang dibuat sebelum PPh 21 berpersen ada."""
    cols = {r["name"] for r in get_db().execute("PRAGMA table_info(payslips)")}
    if "pph_persen" not in cols:
        get_db().execute("ALTER TABLE payslips ADD COLUMN pph_persen REAL NOT NULL DEFAULT 0")
    if "status" not in cols:
        get_db().execute("ALTER TABLE payslips ADD COLUMN status TEXT")

def pph_amount(pendapatan, persen):
    """PPh 21 dihitung dari bruto (total pendapatan) dikali persen, dibulatkan rupiah."""
    return rnd(max(pendapatan, 0) * max(persen, 0) / 100)

def next_number(tgl):
    prefix = f"SG/{tgl[:4]}/{tgl[5:7]}/"
    row = get_db().execute(
        "SELECT nomor FROM payslips WHERE nomor LIKE ? ORDER BY nomor DESC LIMIT 1",
        [prefix + "%"]).fetchone()
    n = int(row["nomor"].rsplit("/", 1)[1]) + 1 if row else 1
    return f"{prefix}{n:03d}"

def fields(form, *names):
    return {n: form.get(n, "").strip() for n in names}

def employee_names():
    """Nama karyawan dari Data Kontak; jika belum ada, tampilkan semua kontak aktif."""
    rows = get_db().execute(
        "SELECT nama, kategori FROM people WHERE aktif = 1 ORDER BY nama COLLATE NOCASE"
    ).fetchall()
    karyawan = [dict(r) for r in rows if r["kategori"].strip().lower() == "karyawan"]
    return karyawan or [dict(r) for r in rows]

def read_fixed(form):
    """Rincian standar; hanya baris yang diisi (jumlah > 0) yang ikut tersimpan."""
    items = []
    for jenis, section in FIXED_SECTIONS:
        for key, label in section:
            jumlah = rnd(to_num(form.get(key)))
            if jumlah > 0:
                items.append({"jenis": jenis, "deskripsi": label, "jumlah": jumlah})
    return items

def fixed_values(form):
    """Nilai mentah field standar untuk mengisi ulang form."""
    return {key: form.get(key, "").strip()
            for _, section in FIXED_SECTIONS for key, _ in section}

def read_items(form):
    """Baris lain-lain di luar rincian standar."""
    ds, js, hs = (form.getlist(k) for k in ("deskripsi", "jenis", "jumlah"))
    items = []
    for i, d in enumerate(ds):
        d = d.strip()
        jumlah = rnd(to_num(hs[i])) if i < len(hs) else 0
        if not d or jumlah <= 0:
            continue
        items.append({"deskripsi": d,
                      "jenis": js[i] if i < len(js) and js[i] in ITEM_JENIS else ITEM_JENIS[0],
                      "jumlah": jumlah})
    return items

def split_fixed(items):
    """Pisahkan rincian standar dari baris lain-lain agar form bisa diisi ulang."""
    labels = {label.lower(): (key, jenis) for jenis, section in FIXED_SECTIONS
              for key, label in section}
    labels.update({"gaji pokok": ("gaji_pokok", "Pendapatan"),
                   "bonus": ("bonus", "Pendapatan"),
                   "insentif": ("bonus", "Pendapatan")})
    fixed, extra = {}, []
    for i in items:
        hit = labels.get(i["deskripsi"].strip().lower())
        if hit and i["jenis"] == hit[1]:
            fixed.setdefault(hit[0], 0)
            fixed[hit[0]] += i["jumlah"]
        else:
            extra.append(i)
    return fixed, extra

def load_items(pid):
    return [dict(r) for r in get_db().execute(
        "SELECT * FROM payslip_items WHERE slip_id = ? ORDER BY id", [pid])]

def replace_items(pid, items):
    db = get_db()
    db.execute("DELETE FROM payslip_items WHERE slip_id = ?", [pid])
    db.executemany(
        "INSERT INTO payslip_items (slip_id, jenis, deskripsi, jumlah) VALUES (?, ?, ?, ?)",
        [[pid, i["jenis"], i["deskripsi"], i["jumlah"]] for i in items])

def totals(items):
    pend = sum(i["jumlah"] for i in items if i["jenis"] == "Pendapatan")
    pot = sum(i["jumlah"] for i in items if i["jenis"] == "Potongan")
    return {"pendapatan": pend, "potongan": pot, "diterima": pend - pot}

def periode_label(periode):
    try:
        return f"{MONTHS[int(periode[5:7]) - 1]} {periode[:4]}"
    except (ValueError, IndexError):
        return periode

def stats():
    ensure_columns()
    bulan = date.today().strftime("%Y-%m")
    rows = get_db().execute(
        f"SELECT {PEND} AS pend, {POT} AS pot FROM payslips p WHERE substr(p.periode, 1, 7) = ?",
        [bulan]).fetchall()
    return {"count": len(rows), "total": sum(r["pend"] - r["pot"] for r in rows)}

def _cash_keterangan(data):
    return f"Slip gaji {data['nomor']} - {data['karyawan']}"

def _sync_cash(db, data, diterima, cash_id):
    """Catat atau perbarui uang keluar di modul Keuangan. Mengembalikan id baris kas."""
    if not cash_id:
        cur = db.execute(
            "INSERT INTO cash (tanggal, jenis, kategori, keterangan, jumlah, metode) "
            "VALUES (?, 'Keluar', ?, ?, ?, ?)",
            [data["tanggal"], KAS_KATEGORI, _cash_keterangan(data), diterima, data["metode"]])
        return cur.lastrowid
    db.execute("UPDATE cash SET tanggal = ?, keterangan = ?, jumlah = ?, metode = ? WHERE id = ?",
               [data["tanggal"], _cash_keterangan(data), diterima, data["metode"], cash_id])
    return cash_id

def _filters():
    bulan = request.args.get("bulan")
    if bulan is None:
        bulan = date.today().strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", bulan):
        bulan = ""
    q = request.args.get("q", "").strip()
    sql, params = " WHERE 1=1", []
    if bulan:
        sql += " AND substr(p.periode, 1, 7) = ?"
        params.append(bulan)
    if q:
        sql += " AND (p.nomor LIKE ? OR p.karyawan LIKE ? OR p.jabatan LIKE ? OR p.status LIKE ?)"
        params += [f"%{q}%"] * 4
    return sql, params, {"bulan": bulan, "q": q}

def _rows():
    ensure_columns()
    sql, params, filters = _filters()
    rows = get_db().execute(
        f"SELECT p.*, {PEND} AS pend, {POT} AS pot FROM payslips p"
        + sql + " ORDER BY p.periode DESC, p.id DESC", params).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["diterima"] = d["pend"] - d["pot"]
        d["periode_label"] = periode_label(d["periode"])
        out.append(d)
    return out, filters

# ---------- slip gaji ----------

@bp.route("/")
def index():
    return redirect(url_for("payroll.slips"))

@bp.route("/slip")
def slips():
    rows, filters = _rows()
    total = sum(r["diterima"] for r in rows)
    return render_template("payroll/list.html", rows=rows, filters=filters,
                           total=total, metode=METODE)

SLIP_COLS = ("nomor", "periode", "tanggal", "karyawan", "jabatan", "status", "metode", "pph_persen", "catatan")

@bp.route("/slip/baru", methods=["GET", "POST"])
@bp.route("/slip/<int:pid>/ubah", methods=["GET", "POST"])
def slip_form(pid=None):
    ensure_columns()
    db, errors, editing = get_db(), {}, bool(pid)
    if pid:
        row = db.execute("SELECT * FROM payslips WHERE id = ?", [pid]).fetchone() or abort(404)
        data, all_items = dict(row), load_items(pid)
        # slip lama dengan PPh 21 nominal manual: ubah ke persen agar bisa dihitung ulang
        legacy_pph = [i for i in all_items if i["deskripsi"].strip().lower() == "pph 21"
                      and i["jenis"] == "Potongan"]
        if legacy_pph and not data.get("pph_persen"):
            base = totals([i for i in all_items if i not in legacy_pph])["pendapatan"]
            if base > 0:
                data["pph_persen"] = round(legacy_pph[0]["jumlah"] * 100 / base, 2)
        all_items = [i for i in all_items if i not in legacy_pph]
        fixed, extra_items = split_fixed(all_items)
        data.update(fixed)
    else:
        today = date.today()
        data = {"nomor": next_number(today.isoformat()), "periode": today.strftime("%Y-%m"),
                "tanggal": today.isoformat(), "metode": METODE[0], "pph_persen": 0}
        extra_items = [{}]
    if request.method == "POST":
        f = request.form
        data.update(fields(f, "nomor", "karyawan", "jabatan", "status", "catatan"))
        data.update(periode=f.get("periode", "").strip(), tanggal=f.get("tanggal", "").strip())
        data["metode"] = f.get("metode") if f.get("metode") in METODE else METODE[0]
        try:
            pph_persen = float(str(f.get("pph_persen", "0")).strip().replace(",", ".") or 0)
        except ValueError:
            pph_persen = 0
        data["pph_persen"] = min(max(pph_persen, 0), 100)
        catat_kas = f.get("catat_kas") == "on"
        extra_items = read_items(f)
        items = read_fixed(f) + extra_items
        # PPh 21 tidak diketik manual: selalu dihitung ulang dari total pendapatan x persen
        items = [i for i in items if i["deskripsi"] != "PPh 21"]
        pph = pph_amount(totals(items)["pendapatan"], data["pph_persen"])
        if data["pph_persen"] > 0:
            items.append({"jenis": "Potongan", "deskripsi": "PPh 21", "jumlah": pph})
        data.update(fixed_values(f))  # agar rincian tetap terisi bila validasi gagal
        errors = {k: "Wajib diisi." for k in ("nomor", "periode", "tanggal", "karyawan") if not data[k]}
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", data["periode"] or ""):
            errors["periode"] = "Pilih bulan periode gaji."
        if not items:
            errors["items"] = "Isi minimal satu rincian gaji."
        tot = totals(items)
        if not errors and tot["diterima"] <= 0:
            errors["items"] = "Total yang diterima harus lebih dari 0."
        if not errors:
            try:
                if pid:
                    db.execute(f"UPDATE payslips SET {', '.join(c + '=?' for c in SLIP_COLS)} WHERE id = ?",
                               [data[c] for c in SLIP_COLS] + [pid])
                else:
                    cur = db.execute(
                        f"INSERT INTO payslips ({', '.join(SLIP_COLS)}) VALUES ({', '.join('?' * len(SLIP_COLS))})",
                        [data[c] for c in SLIP_COLS])
                    pid = cur.lastrowid
                replace_items(pid, items)
                if catat_kas:
                    data["cash_id"] = _sync_cash(db, data, tot["diterima"], data.get("cash_id"))
                elif data.get("cash_id"):
                    db.execute("DELETE FROM cash WHERE id = ?", [data["cash_id"]])
                    data["cash_id"] = None
                db.execute("UPDATE payslips SET cash_id = ? WHERE id = ?",
                           [data.get("cash_id"), pid])
                if f.get("simpan_orang"):
                    ensure_person(data["karyawan"], "", "Karyawan")
                db.commit()
                log_activity("payroll", "simpan", data.get("nomor", pid),
                             f"{data.get('karyawan')} diterima {totals(items)['diterima']}")
            except sqlite3.IntegrityError:
                db.rollback()
                errors["nomor"] = "Nomor ini sudah dipakai slip gaji lain."
            else:
                flash("Slip gaji disimpan." + (" Uang keluar juga dicatat di Keuangan."
                                               if data.get("cash_id") else ""))
                return redirect(url_for("payroll.slips", bulan=data["periode"][:7]))
    return render_template("payroll/form.html", data=data, items=extra_items, errors=errors,
                           editing=editing, metode=METODE, jenis_list=ITEM_JENIS,
                           people=employee_names(), sections=FIXED_SECTIONS,
                           status_list=[s for s in STATUS_KARYAWAN if s],
                           catat_kas=data.get("cash_id") is not None or not editing)

@bp.post("/slip/<int:pid>/hapus")
def slip_delete(pid):
    db = get_db()
    row = db.execute("SELECT cash_id FROM payslips WHERE id = ?", [pid]).fetchone()
    if row is None:
        abort(404)
    row = db.execute("SELECT nomor, karyawan FROM payslips WHERE id = ?", [pid]).fetchone()
    if row is None:
        abort(404)
    db.execute("DELETE FROM payslips WHERE id = ?", [pid])
    if row["cash_id"]:
        db.execute("DELETE FROM cash WHERE id = ?", [row["cash_id"]])
    db.commit()
    log_activity("payroll", "hapus", row["nomor"], row["karyawan"])
    flash("Slip gaji dihapus.")
    return redirect(url_for("payroll.slips"))

@bp.route("/slip/<int:pid>/cetak")
def slip_print(pid):
    ensure_columns()
    row = get_db().execute("SELECT * FROM payslips WHERE id = ?", [pid]).fetchone() or abort(404)
    items = load_items(pid)
    tot = totals(items)
    per = {"Pendapatan": [i for i in items if i["jenis"] == "Pendapatan"],
           "Potongan": [i for i in items if i["jenis"] == "Potongan"]}
    for i in per["Potongan"]:
        if i["deskripsi"] == "PPh 21" and row["pph_persen"]:
            i["deskripsi"] = f"PPh 21 ({row['pph_persen']:g}%)"
    return render_template("payroll/print_slip.html", d=row, per=per, tot=tot,
                           s=get_settings(), terbilang=terbilang(tot["diterima"]),
                           periode_label=periode_label(row["periode"]),
                           layout=layout_for("payroll"))

@bp.route("/ekspor.csv")
def export():
    rows, _ = _rows()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Nomor", "Periode", "Karyawan", "Jabatan", "Status", "Dibayar", "Metode",
                "Total pendapatan", "Total potongan", "Diterima", "Catatan"])
    for r in rows:
        w.writerow([r["nomor"], r["periode"], r["karyawan"], r["jabatan"], r["status"], r["tanggal"],
                    r["metode"], r["pend"], r["pot"], r["diterima"], r["catatan"]])
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=slip-gaji.csv"})
