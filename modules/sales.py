import sqlite3
from datetime import date, datetime

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from db import get_db
from modules.audit import log_activity
from modules.document_layouts import layout_for
from modules.people import default_category
from modules.settings import get_settings
from util import nice, rnd, terbilang, to_int, to_num

bp = Blueprint("sales", __name__, url_prefix="/penjualan")

STATUS = ["Belum dibayar", "Lunas", "Dibatalkan"]
METODE = ["Tunai", "Transfer", "QRIS", "Lainnya"]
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
CREATE TABLE IF NOT EXISTS units (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nama TEXT NOT NULL COLLATE NOCASE UNIQUE);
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
    """Simpan ke Data Kontak bila namanya belum ada (tidak membuat duplikat)."""
    db = get_db()
    if not nama or db.execute("SELECT 1 FROM people WHERE nama = ? COLLATE NOCASE", [nama]).fetchone():
        return
    if not db.execute("SELECT 1 FROM people_categories WHERE nama = ? COLLATE NOCASE",
                      [kategori]).fetchone():
        kategori = default_category()
    if not kategori:
        raise ValueError("Tambahkan kategori kontak sebelum menyimpan kontak baru.")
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
                sub = sum(rnd(i["qty"] * i["harga"]) for i in items)
                tot = breakdown(sub, data["diskon"], data["ppn"])
                log_activity("transaksi", "simpan", data.get("nomor", pid),
                             f"{data.get('pelanggan')} total {tot['total']}")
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
                           metode=METODE, receipt_method=receipt_method, units=units())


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
    db = get_db()
    row = db.execute("SELECT nomor, pelanggan FROM invoices WHERE id = ?", [pid]).fetchone()
    if row is None:
        abort(404)
    db.execute("DELETE FROM invoices WHERE id = ?", [pid])
    db.commit()
    log_activity("transaksi", "hapus", row["nomor"], row["pelanggan"])
    flash("Invoice dihapus.")
    return redirect(url_for("sales.invoices"))


@bp.route("/invoice/<int:pid>/cetak")
def invoice_print(pid):
    row = get_invoice(pid) or abort(404)
    items = load_items("invoice_items", "invoice_id", pid)
    tot = breakdown(sum(i["jumlah"] for i in items), row["diskon"], row["ppn"])
    return render_template("sales/print_invoice.html", d=row, items=items, tot=tot,
                           s=get_settings(), terbilang=terbilang(tot["total"]),
                           layout=layout_for("sales"))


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
                log_activity("transaksi", "simpan", data.get("nomor", pid),
                             f"{data.get('penerima')} surat jalan")
            except sqlite3.IntegrityError:
                db.rollback()
                errors["nomor"] = "Nomor ini sudah dipakai dokumen lain."
            else:
                flash("Surat jalan disimpan.")
                return redirect(url_for("sales.deliveries"))
    return render_template("sales/delivery_form.html", tab="delivery", data=data, items=items,
                           errors=errors, editing=editing, people=people_names(), units=units())


@bp.post("/surat-jalan/<int:pid>/hapus")
def delivery_delete(pid):
    db = get_db()
    row = db.execute("SELECT nomor, penerima FROM delivery_notes WHERE id = ?", [pid]).fetchone()
    if row is None:
        abort(404)
    db.execute("DELETE FROM delivery_notes WHERE id = ?", [pid])
    db.commit()
    log_activity("transaksi", "hapus", row["nomor"], row["penerima"], "surat jalan")
    flash("Surat jalan dihapus.")
    return redirect(url_for("sales.deliveries"))


@bp.route("/surat-jalan/<int:pid>/cetak")
def delivery_print(pid):
    row = get_db().execute(
        "SELECT d.*, i.nomor AS inv_nomor FROM delivery_notes d "
        "LEFT JOIN invoices i ON i.id = d.invoice_id WHERE d.id = ?", [pid]).fetchone() or abort(404)
    return render_template("sales/print_delivery.html", d=row,
                           items=load_items("delivery_items", "note_id", pid), s=get_settings(),
                           layout=layout_for("sales"))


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
                log_activity("transaksi", "simpan", data.get("nomor", pid),
                             f"{data.get('diterima_dari')} {data.get('jumlah')}")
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
    row = get_db().execute(
        "SELECT r.*, i.nomor AS inv_nomor FROM receipts r "
        "LEFT JOIN invoices i ON i.id = r.invoice_id WHERE r.id = ?", [pid]
    ).fetchone() or abort(404)
    data = dict(row)
    data["untuk"] = receipt_description(data["invoice_id"], data["untuk"])
    return render_template("sales/print_receipt.html", d=data, s=get_settings(),
                           terbilang=terbilang(row["jumlah"]), layout=layout_for("sales"))

# ---------- satuan barang ----------

DEFAULT_UNITS = ["pcs", "unit", "kg", "gram", "liter", "meter", "box", "lembar",
                 "paket", "lusin", "dus", "botol", "roll", "set", "ekor"]


def units():
    """Daftar satuan barang untuk saran input (datalist)."""
    rows = get_db().execute("SELECT nama FROM units ORDER BY nama COLLATE NOCASE").fetchall()
    if not rows:
        db = get_db()
        db.executemany("INSERT OR IGNORE INTO units (nama) VALUES (?)", [[u] for u in DEFAULT_UNITS])
        db.commit()
        rows = db.execute("SELECT nama FROM units ORDER BY nama COLLATE NOCASE").fetchall()
    return [r["nama"] for r in rows]


@bp.route("/satuan", methods=["GET", "POST"])
def units_page():
    db, errors = get_db(), {}
    if request.method == "POST":
        nama = request.form.get("nama", "").strip()
        if not nama:
            errors["nama"] = "Nama satuan wajib diisi."
        elif len(nama) > 30:
            errors["nama"] = "Nama satuan maksimal 30 karakter."
        elif db.execute("SELECT 1 FROM units WHERE nama = ? COLLATE NOCASE", [nama]).fetchone():
            errors["nama"] = "Satuan tersebut sudah ada."
        else:
            db.execute("INSERT INTO units (nama) VALUES (?)", [nama])
            db.commit()
            log_activity("transaksi", "simpan", nama, "satuan baru")
            flash(f"Satuan {nama} ditambahkan.")
            return redirect(url_for("sales.units_page"))
    units()  # pastikan seed terisi
    rows = db.execute("SELECT * FROM units ORDER BY nama COLLATE NOCASE").fetchall()
    return render_template("sales/units.html", tab="units", rows=rows, errors=errors)


@bp.post("/satuan/<int:pid>/hapus")
def unit_delete(pid):
    row = get_db().execute("SELECT nama FROM units WHERE id = ?", [pid]).fetchone()
    if row is None:
        abort(404)
    get_db().execute("DELETE FROM units WHERE id = ?", [pid])
    get_db().commit()
    log_activity("transaksi", "hapus", row["nama"], "satuan")
    flash(f"Satuan {row['nama']} dihapus.")
    return redirect(url_for("sales.units_page"))
