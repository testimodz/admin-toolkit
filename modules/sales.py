import base64
import re
import sqlite3
from datetime import date, datetime
from io import BytesIO

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from PIL import Image, ImageChops, ImageDraw, ImageOps, UnidentifiedImageError

from db import get_db
from util import nice, rnd, terbilang, to_int, to_num

bp = Blueprint("sales", __name__, url_prefix="/penjualan")

STATUS = ["Belum dibayar", "Lunas", "Dibatalkan"]
METODE = ["Tunai", "Transfer", "QRIS", "Lainnya"]
SETTING_KEYS = {
    "nama_usaha": "Nama usaha", "alamat": "Alamat", "telepon": "Telepon",
    "email": "Email", "rekening": "Rekening pembayaran",
    "kota": "Kota (untuk tanda tangan)", "penandatangan": "Nama penandatangan",
    "jabatan_penandatangan": "Jabatan penandatangan",
    "kode_surat": "Kode nomor surat keluar (contoh: SK)",
}
PREFIX = {"invoices": "INV", "delivery_notes": "SJ", "receipts": "KW"}
SUB = "COALESCE((SELECT SUM(ROUND(qty*harga)) FROM invoice_items WHERE invoice_id = i.id), 0)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT, nomor TEXT NOT NULL UNIQUE,
    tanggal TEXT NOT NULL, jatuh_tempo TEXT, pelanggan TEXT NOT NULL, alamat TEXT,
    diskon INTEGER NOT NULL DEFAULT 0, ppn REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'Belum dibayar', catatan TEXT);
CREATE TABLE IF NOT EXISTS invoice_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    deskripsi TEXT NOT NULL, qty REAL NOT NULL, satuan TEXT, harga INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS delivery_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, nomor TEXT NOT NULL UNIQUE,
    tanggal TEXT NOT NULL, invoice_id INTEGER REFERENCES invoices(id) ON DELETE SET NULL,
    penerima TEXT NOT NULL, alamat TEXT, kendaraan TEXT, sopir TEXT, catatan TEXT);
CREATE TABLE IF NOT EXISTS delivery_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    note_id INTEGER NOT NULL REFERENCES delivery_notes(id) ON DELETE CASCADE,
    deskripsi TEXT NOT NULL, qty REAL NOT NULL, satuan TEXT);
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, nomor TEXT NOT NULL UNIQUE,
    tanggal TEXT NOT NULL, invoice_id INTEGER REFERENCES invoices(id) ON DELETE SET NULL,
    diterima_dari TEXT NOT NULL, jumlah INTEGER NOT NULL, untuk TEXT NOT NULL,
    metode TEXT NOT NULL DEFAULT 'Tunai');
"""


# ---------- helper ----------

def next_number(table, tgl):
    prefix = f"{PREFIX[table]}/{tgl[:4]}/{tgl[5:7]}/"
    row = get_db().execute(
        f"SELECT nomor FROM {table} WHERE nomor LIKE ? ORDER BY nomor DESC LIMIT 1",
        [prefix + "%"]).fetchone()
    n = (to_int(row["nomor"].rsplit("/", 1)[1]) or 0) + 1 if row else 1
    return f"{prefix}{n:03d}"


def breakdown(sub, diskon, ppn):
    dasar = max(sub - diskon, 0)
    pajak = rnd(dasar * ppn / 100)
    return {"subtotal": sub, "diskon": diskon, "pajak": pajak, "total": dasar + pajak}


DEFAULT_WARNA = "#0f6e6e"


def _rgb(h):
    return [int(h[i:i + 2], 16) for i in (1, 3, 5)]


def _lum(h):
    def lin(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(c) for c in _rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a, b):
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _mix(a, b, t):
    return "#" + "".join(f"{round(x * (1 - t) + y * t):02x}" for x, y in zip(_rgb(a), _rgb(b)))


def _readable(h, bg, toward):
    """Gelapkan atau terangkan warna sampai kontrasnya terhadap bg minimal 4,5."""
    for i in range(11):
        c = _mix(h, toward, i / 10)
        if _contrast(c, bg) >= 4.5:
            return c
    return toward


def _on_color(h):
    return "#ffffff" if _contrast(h, "#ffffff") >= _contrast(h, "#000000") else "#000000"


def get_settings():
    s = {k: "" for k in SETTING_KEYS}
    s["nama_usaha"] = "Nama Usaha Anda"
    s["warna"] = DEFAULT_WARNA
    for r in get_db().execute("SELECT key, value FROM settings"):
        s[r["key"]] = r["value"]
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", s["warna"] or ""):
        s["warna"] = DEFAULT_WARNA
    w = s["warna"].lower()
    s["warna"] = w
    s["warna_teks"] = _on_color(w)
    s["aksen_gelap"] = _readable(w, "#ffffff", "#000000")
    s["aksen_terang"] = _readable(w, "#18222c", "#ffffff")
    s["teks_terang"] = _on_color(s["aksen_terang"])
    if s.get("logo") and s.get("logo_processed") != LOGO_PROCESS_VERSION:
        migrate_saved_logo(s)
    return s


def fields(form, *names):
    return {n: form.get(n, "").strip() for n in names}


def read_items(form, priced):
    ds, qs, ss, hs = (form.getlist(k) for k in ("deskripsi", "qty", "satuan", "harga"))
    items = []
    for i, d in enumerate(ds):
        if not d.strip():
            continue
        it = {"deskripsi": d.strip(),
              "qty": nice(to_num(qs[i])) if i < len(qs) else 1,
              "satuan": ss[i].strip() if i < len(ss) else ""}
        if priced:
            it["harga"] = rnd(to_num(hs[i])) if i < len(hs) else 0
        items.append(it)
    return items


def load_items(table, fk, pid):
    rows = [dict(r) for r in get_db().execute(
        f"SELECT * FROM {table} WHERE {fk} = ? ORDER BY id", [pid])]
    for r in rows:
        r["qty"] = nice(r["qty"])
        if "harga" in r:
            r["jumlah"] = rnd(r["qty"] * r["harga"])
    return rows


def replace_items(table, fk, pid, items, cols):
    db = get_db()
    db.execute(f"DELETE FROM {table} WHERE {fk} = ?", [pid])
    db.executemany(
        f"INSERT INTO {table} ({fk}, {', '.join(cols)}) VALUES (?, {', '.join('?' * len(cols))})",
        [[pid] + [i[c] for c in cols] for i in items])


def upsert(table, cols, data, pid):
    db = get_db()
    if pid:
        db.execute(f"UPDATE {table} SET {', '.join(c + '=?' for c in cols)} WHERE id = ?",
                   [data.get(c) for c in cols] + [pid])
        return pid
    return db.execute(
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        [data.get(c) for c in cols]).lastrowid


def check(data, required, items=None):
    errors = {k: "Wajib diisi." for k in required if not data.get(k)}
    if items is not None and (not items or any(i["qty"] <= 0 for i in items)):
        errors["items"] = "Isi minimal satu baris dengan jumlah lebih dari 0."
    return errors


def people_names():
    return [dict(r) for r in get_db().execute(
        "SELECT nama, alamat FROM people WHERE aktif = 1 ORDER BY nama COLLATE NOCASE")]


def ensure_person(nama, alamat="", kategori="Pelanggan"):
    """Simpan ke Data orang bila namanya belum ada (tidak membuat duplikat)."""
    db = get_db()
    if not nama or db.execute("SELECT 1 FROM people WHERE nama = ? COLLATE NOCASE", [nama]).fetchone():
        return
    db.execute("INSERT INTO people (nama, kategori, alamat, aktif, dibuat) VALUES (?, ?, ?, 1, ?)",
               [nama, kategori, alamat or None, datetime.now().isoformat(timespec="seconds")])


def fill_alamat(nama):
    r = get_db().execute("SELECT alamat FROM people WHERE nama = ? COLLATE NOCASE", [nama]).fetchone()
    return (r["alamat"] or "") if r else ""


def invoice_total(iid):
    r = get_db().execute(
        f"SELECT i.diskon, i.ppn, {SUB} AS sub FROM invoices i WHERE i.id = ?", [iid]).fetchone()
    return breakdown(int(r["sub"]), r["diskon"], r["ppn"])["total"] if r else 0


def invoice_description(iid):
    row = get_db().execute(
        "SELECT GROUP_CONCAT(deskripsi, '; ') AS uraian FROM invoice_items WHERE invoice_id = ?",
        [iid]).fetchone()
    return (row["uraian"] or "") if row else ""


def receipt_description(iid, value):
    value = value or ""
    if iid and value.startswith(("Pembayaran invoice ", "Pelunasan invoice ")):
        return invoice_description(iid) or value
    return value


def get_invoice(iid):
    return get_db().execute("SELECT * FROM invoices WHERE id = ?", [iid]).fetchone() if iid else None


def create_invoice_receipt(iid, method=METODE[0]):
    db = get_db()
    inv = get_invoice(iid)
    if not inv or inv["status"] != "Lunas":
        return False
    paid = db.execute(
        "SELECT COALESCE(SUM(jumlah), 0) AS total FROM receipts WHERE invoice_id = ?", [iid]
    ).fetchone()["total"]
    remaining = invoice_total(iid) - paid
    if remaining <= 0:
        return False
    today = date.today().isoformat()
    db.execute(
        "INSERT INTO receipts (nomor, tanggal, invoice_id, diterima_dari, jumlah, untuk, metode) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [next_number("receipts", today), today, iid, inv["pelanggan"], remaining,
         invoice_description(iid) or "Barang/jasa", method if method in METODE else METODE[0]])
    return True


def create_invoice_delivery(iid):
    db = get_db()
    inv = get_invoice(iid)
    if not inv or db.execute(
            "SELECT 1 FROM delivery_notes WHERE invoice_id = ?", [iid]).fetchone():
        return False
    items = load_items("invoice_items", "invoice_id", iid)
    if not items:
        return False
    pid = db.execute(
        "INSERT INTO delivery_notes (nomor, tanggal, invoice_id, penerima, alamat) "
        "VALUES (?, ?, ?, ?, ?)",
        [next_number("delivery_notes", inv["tanggal"]), inv["tanggal"], iid,
         inv["pelanggan"], inv["alamat"]]).lastrowid
    replace_items("delivery_items", "note_id", pid, items, ("deskripsi", "qty", "satuan"))
    return True


def stats():
    today = date.today().isoformat()
    n = total = 0
    telat = []
    for r in get_db().execute(
            f"SELECT i.id, i.nomor, i.pelanggan, i.jatuh_tempo, i.diskon, i.ppn, {SUB} AS sub "
            "FROM invoices i WHERE status = 'Belum dibayar' ORDER BY jatuh_tempo, id"):
        t = breakdown(int(r["sub"]), r["diskon"], r["ppn"])["total"]
        n += 1
        total += t
        if r["jatuh_tempo"] and r["jatuh_tempo"] < today:
            telat.append({"id": r["id"], "nomor": r["nomor"], "pelanggan": r["pelanggan"],
                          "jatuh_tempo": r["jatuh_tempo"], "total": t})
    return {"belum": n, "nilai": total, "telat": telat}


def _delete(table, pid, back, label):
    get_db().execute(f"DELETE FROM {table} WHERE id = ?", [pid])
    get_db().commit()
    flash(f"{label} dihapus.")
    return redirect(url_for(back))


# ---------- invoice ----------

@bp.route("/")
def index():
    return redirect(url_for("sales.invoices"))


@bp.route("/invoice")
def invoices():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    sql = f"SELECT i.*, {SUB} AS sub FROM invoices i WHERE 1=1"
    params = []
    if q:
        sql += " AND (nomor LIKE ? OR pelanggan LIKE ?)"
        params += [f"%{q}%"] * 2
    if status in STATUS:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY tanggal DESC, id DESC"
    today = date.today().isoformat()
    rows = []
    for r in get_db().execute(sql, params):
        d = dict(r)
        d["total"] = breakdown(int(d["sub"]), d["diskon"], d["ppn"])["total"]
        d["telat"] = d["status"] == "Belum dibayar" and bool(d["jatuh_tempo"]) and d["jatuh_tempo"] < today
        rows.append(d)
    return render_template("sales/list.html", tab="invoice", kind="invoice", title="Invoice",
                           new_label="Buat invoice", new_url=url_for("sales.invoice_form"),
                           rows=rows, filters={"q": q, "status": status}, statuses=STATUS,
                           metode=METODE)


INV_COLS = ("nomor", "tanggal", "jatuh_tempo", "pelanggan", "alamat", "diskon", "ppn", "status", "catatan")


@bp.route("/invoice/baru", methods=["GET", "POST"])
@bp.route("/invoice/<int:pid>/ubah", methods=["GET", "POST"])
def invoice_form(pid=None):
    db, errors, editing = get_db(), {}, bool(pid)
    has_delivery = bool(pid and db.execute(
        "SELECT 1 FROM delivery_notes WHERE invoice_id = ?", [pid]).fetchone())
    create_delivery = False
    receipt_method = METODE[0]
    if pid:
        row = get_invoice(pid) or abort(404)
        data, items = dict(row), load_items("invoice_items", "invoice_id", pid)
        receipt = db.execute(
            "SELECT metode FROM receipts WHERE invoice_id = ? ORDER BY tanggal DESC, id DESC LIMIT 1",
            [pid]).fetchone()
        if receipt:
            receipt_method = receipt["metode"]
    else:
        today = date.today()
        data = {"tanggal": today.isoformat(), "nomor": next_number("invoices", today.isoformat()),
                "jatuh_tempo": "",
                "diskon": 0, "ppn": 0, "status": STATUS[0]}
        items = []
    if request.method == "POST":
        f = request.form
        data.update(fields(f, "nomor", "tanggal", "jatuh_tempo", "pelanggan", "alamat", "catatan"))
        data["diskon"] = max(rnd(to_num(f.get("diskon"))), 0)
        data["ppn"] = max(to_num(f.get("ppn")), 0)
        data["status"] = f.get("status") if f.get("status") in STATUS else STATUS[0]
        receipt_method = f.get("metode_kwitansi") if f.get("metode_kwitansi") in METODE else METODE[0]
        create_delivery = not has_delivery and f.get("buat_surat_jalan") == "on"
        items = read_items(f, True)
        errors = check(data, ["nomor", "tanggal", "pelanggan"], items)
        if not errors:
            data["alamat"] = data["alamat"] or fill_alamat(data["pelanggan"])
            try:
                new_id = upsert("invoices", INV_COLS, data, pid)
                replace_items("invoice_items", "invoice_id", new_id, items,
                              ("deskripsi", "qty", "satuan", "harga"))
                delivery_created = create_delivery and create_invoice_delivery(new_id)
                receipt_created = create_invoice_receipt(new_id, receipt_method)
                if f.get("simpan_orang"):
                    ensure_person(data["pelanggan"], data["alamat"])
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                duplicate = db.execute(
                    "SELECT 1 FROM invoices WHERE nomor = ? AND id != COALESCE(?, -1)",
                    [data["nomor"], pid]).fetchone()
                if duplicate:
                    errors["nomor"] = "Nomor ini sudah dipakai dokumen lain."
                else:
                    raise
            else:
                flash("Invoice disimpan.")
                if delivery_created:
                    flash("Surat jalan juga dibuat.")
                if receipt_created:
                    flash("Kwitansi pelunasan juga dibuat.")
                return redirect(url_for("sales.invoices"))
    return render_template("sales/invoice_form.html", tab="invoice", data=data, items=items,
                           errors=errors, editing=editing, statuses=STATUS, people=people_names(),
                           has_delivery=has_delivery, create_delivery=create_delivery,
                           metode=METODE, receipt_method=receipt_method)


@bp.post("/invoice/<int:pid>/status")
def invoice_status(pid):
    status = request.form.get("status")
    if status in STATUS:
        db = get_db()
        db.execute("UPDATE invoices SET status = ? WHERE id = ?", [status, pid])
        method = request.form.get("metode_kwitansi", METODE[0])
        receipt_created = create_invoice_receipt(pid, method) if status == "Lunas" else False
        db.commit()
        flash(f"Status invoice diubah menjadi {status}.")
        if receipt_created:
            flash("Kwitansi pelunasan juga dibuat.")
    return redirect(url_for("sales.invoices"))


@bp.post("/invoice/<int:pid>/hapus")
def invoice_delete(pid):
    return _delete("invoices", pid, "sales.invoices", "Invoice")


@bp.route("/invoice/<int:pid>/cetak")
def invoice_print(pid):
    row = get_invoice(pid) or abort(404)
    items = load_items("invoice_items", "invoice_id", pid)
    tot = breakdown(sum(i["jumlah"] for i in items), row["diskon"], row["ppn"])
    return render_template("sales/print_invoice.html", d=row, items=items, tot=tot,
                           s=get_settings(), terbilang=terbilang(tot["total"]))


# ---------- surat jalan ----------

DEL_COLS = ("nomor", "tanggal", "invoice_id", "penerima", "alamat", "kendaraan", "sopir", "catatan")


@bp.route("/surat-jalan")
def deliveries():
    q = request.args.get("q", "").strip()
    sql = ("SELECT d.*, i.nomor AS inv_nomor FROM delivery_notes d "
           "LEFT JOIN invoices i ON i.id = d.invoice_id WHERE 1=1")
    params = []
    if q:
        sql += " AND (d.nomor LIKE ? OR d.penerima LIKE ?)"
        params += [f"%{q}%"] * 2
    rows = get_db().execute(sql + " ORDER BY d.tanggal DESC, d.id DESC", params).fetchall()
    return render_template("sales/list.html", tab="delivery", kind="delivery", title="Surat jalan",
                           new_label="Buat surat jalan", new_url=url_for("sales.delivery_form"),
                           rows=rows, filters={"q": q, "status": ""}, statuses=[])


@bp.route("/surat-jalan/baru", methods=["GET", "POST"])
@bp.route("/surat-jalan/<int:pid>/ubah", methods=["GET", "POST"])
def delivery_form(pid=None):
    db, errors, editing = get_db(), {}, bool(pid)
    if pid:
        row = db.execute("SELECT * FROM delivery_notes WHERE id = ?", [pid]).fetchone() or abort(404)
        data, items = dict(row), load_items("delivery_items", "note_id", pid)
    else:
        today = date.today().isoformat()
        data, items = {"tanggal": today, "nomor": next_number("delivery_notes", today)}, []
        inv = get_invoice(request.args.get("dari_invoice", type=int))
        if inv:
            data.update(invoice_id=inv["id"], penerima=inv["pelanggan"], alamat=inv["alamat"])
            items = load_items("invoice_items", "invoice_id", inv["id"])
    if request.method == "POST":
        f = request.form
        data.update(fields(f, "nomor", "tanggal", "penerima", "alamat", "kendaraan", "sopir", "catatan"))
        data["invoice_id"] = to_int(f.get("invoice_id"))
        items = read_items(f, False)
        errors = check(data, ["nomor", "tanggal", "penerima"], items)
        if not errors:
            data["alamat"] = data["alamat"] or fill_alamat(data["penerima"])
            try:
                new_id = upsert("delivery_notes", DEL_COLS, data, pid)
                replace_items("delivery_items", "note_id", new_id, items, ("deskripsi", "qty", "satuan"))
                if f.get("simpan_orang"):
                    ensure_person(data["penerima"], data["alamat"])
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                errors["nomor"] = "Nomor ini sudah dipakai dokumen lain."
            else:
                flash("Surat jalan disimpan.")
                return redirect(url_for("sales.deliveries"))
    return render_template("sales/delivery_form.html", tab="delivery", data=data, items=items,
                           errors=errors, editing=editing, people=people_names())


@bp.post("/surat-jalan/<int:pid>/hapus")
def delivery_delete(pid):
    return _delete("delivery_notes", pid, "sales.deliveries", "Surat jalan")


@bp.route("/surat-jalan/<int:pid>/cetak")
def delivery_print(pid):
    row = get_db().execute(
        "SELECT d.*, i.nomor AS inv_nomor FROM delivery_notes d "
        "LEFT JOIN invoices i ON i.id = d.invoice_id WHERE d.id = ?", [pid]).fetchone() or abort(404)
    return render_template("sales/print_delivery.html", d=row,
                           items=load_items("delivery_items", "note_id", pid), s=get_settings())


# ---------- kwitansi ----------

RCP_COLS = ("nomor", "tanggal", "invoice_id", "diterima_dari", "jumlah", "untuk", "metode")


@bp.route("/kwitansi")
def receipts():
    q = request.args.get("q", "").strip()
    sql = ("SELECT r.*, i.nomor AS inv_nomor FROM receipts r "
           "LEFT JOIN invoices i ON i.id = r.invoice_id WHERE 1=1")
    params = []
    if q:
        sql += " AND (r.nomor LIKE ? OR r.diterima_dari LIKE ?)"
        params += [f"%{q}%"] * 2
    rows = get_db().execute(sql + " ORDER BY r.tanggal DESC, r.id DESC", params).fetchall()
    return render_template("sales/list.html", tab="receipt", kind="receipt", title="Kwitansi",
                           new_label="Buat kwitansi", new_url=url_for("sales.receipt_form"),
                           rows=rows, filters={"q": q, "status": ""}, statuses=[])


@bp.route("/kwitansi/baru", methods=["GET", "POST"])
@bp.route("/kwitansi/<int:pid>/ubah", methods=["GET", "POST"])
def receipt_form(pid=None):
    db, errors, editing = get_db(), {}, bool(pid)
    inv_nomor = ""
    invoice_options = []
    for inv in db.execute(
            f"SELECT i.id, i.nomor, i.pelanggan, i.status, i.diskon, i.ppn, {SUB} AS sub, "
            "(SELECT GROUP_CONCAT(deskripsi, '; ') FROM invoice_items WHERE invoice_id = i.id) AS uraian "
            "FROM invoices i ORDER BY i.tanggal DESC, i.id DESC").fetchall():
        invoice_options.append({
            "id": inv["id"],
            "nomor": inv["nomor"],
            "pelanggan": inv["pelanggan"],
            "uraian": inv["uraian"] or "",
            "jumlah": breakdown(int(inv["sub"]), inv["diskon"], inv["ppn"])["total"],
            "status": inv["status"],
        })
    if pid:
        row = db.execute("SELECT * FROM receipts WHERE id = ?", [pid]).fetchone() or abort(404)
        data = dict(row)
        data["untuk"] = receipt_description(data["invoice_id"], data["untuk"])
    else:
        today = date.today().isoformat()
        data = {"tanggal": today, "nomor": next_number("receipts", today), "metode": METODE[0]}
        inv = get_invoice(request.args.get("dari_invoice", type=int))
        if inv:
            data.update(invoice_id=inv["id"], diterima_dari=inv["pelanggan"],
                        jumlah=invoice_total(inv["id"]),
                        untuk=invoice_description(inv["id"]) or "Barang/jasa")
    if data.get("invoice_id"):
        inv_nomor = (get_invoice(data["invoice_id"]) or {"nomor": ""})["nomor"]
    if request.method == "POST":
        f = request.form
        data.update(fields(f, "nomor", "tanggal", "diterima_dari", "untuk"))
        data["invoice_id"] = to_int(f.get("invoice_id"))
        data["jumlah"] = max(rnd(to_num(f.get("jumlah"))), 0)
        data["metode"] = f.get("metode") if f.get("metode") in METODE else METODE[0]
        if data["invoice_id"]:
            inv = get_invoice(data["invoice_id"])
            if inv:
                if not data["diterima_dari"]:
                    data["diterima_dari"] = inv["pelanggan"]
                if data["jumlah"] <= 0:
                    data["jumlah"] = invoice_total(inv["id"])
                if not data["untuk"]:
                    data["untuk"] = invoice_description(inv["id"]) or "Barang/jasa"
        errors = check(data, ["nomor", "tanggal", "diterima_dari", "untuk"])
        if data["jumlah"] <= 0:
            errors["jumlah"] = "Jumlah harus lebih dari 0."
        if not errors:
            try:
                upsert("receipts", RCP_COLS, data, pid)
                if f.get("simpan_orang"):
                    ensure_person(data["diterima_dari"])
                if f.get("tandai_lunas") and data["invoice_id"]:
                    db.execute("UPDATE invoices SET status = 'Lunas' WHERE id = ?", [data["invoice_id"]])
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                errors["nomor"] = "Nomor ini sudah dipakai dokumen lain."
            else:
                flash("Kwitansi disimpan.")
                return redirect(url_for("sales.receipts"))
    return render_template("sales/receipt_form.html", tab="receipt", data=data, errors=errors,
                           editing=editing, metode=METODE, inv_nomor=inv_nomor,
                           invoice_options=invoice_options, people=people_names())


@bp.post("/kwitansi/<int:pid>/hapus")
def receipt_delete(pid):
    return _delete("receipts", pid, "sales.receipts", "Kwitansi")


@bp.route("/kwitansi/<int:pid>/cetak")
def receipt_print(pid):
    row = get_db().execute("SELECT * FROM receipts WHERE id = ?", [pid]).fetchone() or abort(404)
    data = dict(row)
    data["untuk"] = receipt_description(data["invoice_id"], data["untuk"])
    return render_template("sales/print_receipt.html", d=data, s=get_settings(),
                           terbilang=terbilang(row["jumlah"]))


# ---------- pengaturan ----------

LOGO_TYPES = {"image/png", "image/jpeg", "image/webp"}
LOGO_MAX = 2 * 1024 * 1024
LOGO_MAX_PIXELS = 20_000_000
LOGO_MAX_SIDE = 1600
LOGO_PROCESS_VERSION = "1"


def process_logo(raw, mimetype):
    expected_format = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}[mimetype]
    with Image.open(BytesIO(raw)) as source:
        if source.format != expected_format:
            raise ValueError("format gambar tidak cocok dengan tipe file.")
        if source.width * source.height > LOGO_MAX_PIXELS:
            raise ValueError("dimensi gambar terlalu besar (maksimal 20 megapiksel).")
        image = ImageOps.exif_transpose(source).convert("RGBA")

    red, green, blue = image.convert("RGB").split()
    darkest = ImageChops.darker(ImageChops.darker(red, green), blue)
    brightest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    light = darkest.point(lambda value: 255 if value >= 215 else 0)
    neutral = ImageChops.subtract(brightest, darkest).point(lambda value: 255 if value <= 45 else 0)
    background = ImageChops.multiply(light, neutral)

    connected = ImageOps.expand(background, border=1, fill=255)
    ImageDraw.floodfill(connected, (0, 0), 128)
    connected = connected.crop((1, 1, image.width + 1, image.height + 1))
    keep = connected.point(lambda value: 0 if value == 128 else 255)
    image.putalpha(ImageChops.multiply(image.getchannel("A"), keep))

    bounds = image.getchannel("A").point(lambda value: 255 if value > 8 else 0).getbbox()
    if bounds:
        padding = max(2, round(max(image.size) * .02))
        left, top, right, bottom = bounds
        image = image.crop((max(0, left - padding), max(0, top - padding),
                            min(image.width, right + padding), min(image.height, bottom + padding)))

    image.thumbnail((LOGO_MAX_SIDE, LOGO_MAX_SIDE), Image.Resampling.LANCZOS)
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def migrate_saved_logo(settings):
    try:
        header, encoded = settings["logo"].split(",", 1)
        mimetype = header[5:].split(";", 1)[0]
        if not header.startswith("data:") or mimetype not in LOGO_TYPES:
            raise ValueError("format logo tidak didukung.")
        raw = base64.b64decode(encoded, validate=True)
        processed = process_logo(raw, mimetype)
    except (ValueError, UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        current_app.logger.warning("Logo lama tidak dapat diproses otomatis: %s", exc)
        save_setting("logo_processed", "failed")
        get_db().commit()
        settings["logo_processed"] = "failed"
        return
    settings["logo"] = "data:image/png;base64," + base64.b64encode(processed).decode()
    settings["logo_processed"] = LOGO_PROCESS_VERSION
    save_setting("logo", settings["logo"])
    save_setting("logo_processed", LOGO_PROCESS_VERSION)
    get_db().commit()


def save_setting(key, value):
    get_db().execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", [key, value])


@bp.route("/pengaturan", methods=["GET", "POST"])
def settings():
    if request.method == "POST":
        f = request.form
        for k in SETTING_KEYS:
            save_setting(k, f.get(k, "").strip())
        if re.fullmatch(r"#[0-9a-fA-F]{6}", f.get("warna", "")):
            save_setting("warna", f["warna"])
        logo = request.files.get("logo")
        error = None
        if f.get("hapus_logo"):
            get_db().execute("DELETE FROM settings WHERE key = 'logo'")
            get_db().execute("DELETE FROM settings WHERE key = 'logo_processed'")
        elif logo and logo.filename:
            raw = logo.read(LOGO_MAX + 1)
            if logo.mimetype not in LOGO_TYPES or len(raw) > LOGO_MAX:
                error = "Logo tidak disimpan: gunakan PNG, JPG, atau WebP maksimal 2 MB."
            else:
                try:
                    processed = process_logo(raw, logo.mimetype)
                except ValueError as exc:
                    error = f"Logo tidak disimpan: {exc}"
                except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                    error = "Logo tidak disimpan: file gambar tidak valid atau dimensinya terlalu besar."
                else:
                    save_setting("logo", "data:image/png;base64," + base64.b64encode(processed).decode())
                    save_setting("logo_processed", LOGO_PROCESS_VERSION)
        get_db().commit()
        flash(error or "Pengaturan disimpan.")
        return redirect(url_for("sales.settings"))
    return render_template("sales/settings.html", tab="settings", s=get_settings(), labels=SETTING_KEYS)
