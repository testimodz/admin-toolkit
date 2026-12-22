import re
import sqlite3
import uuid
from datetime import date
from pathlib import Path

from flask import (Blueprint, abort, current_app, flash, redirect, render_template,
                   request, send_from_directory, url_for)
from werkzeug.utils import secure_filename

from db import get_db
from modules.audit import log_activity
from modules.document_layouts import layout_for
from modules.sales import ensure_person, people_names
from modules.settings import get_settings, save_setting

bp = Blueprint("letters", __name__, url_prefix="/surat")

SIFAT = ["Biasa", "Penting", "Segera", "Rahasia"]
STATUS_IN = ["Baru", "Diproses", "Selesai"]
ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]
MAX_FILE = 5 * 1024 * 1024
MAGIC = {".pdf": (b"%PDF",), ".png": (b"\x89PNG",), ".jpg": (b"\xff\xd8",),
         ".jpeg": (b"\xff\xd8",), ".webp": (b"RIFF",)}

SCHEMA = """
CREATE TABLE IF NOT EXISTS letters_out (
    id INTEGER PRIMARY KEY AUTOINCREMENT, nomor TEXT NOT NULL UNIQUE, tanggal TEXT NOT NULL,
    sifat TEXT NOT NULL DEFAULT 'Biasa', lampiran TEXT, perihal TEXT NOT NULL,
    tujuan TEXT NOT NULL, alamat_tujuan TEXT, isi TEXT NOT NULL, tembusan TEXT,
    penandatangan TEXT, jabatan TEXT);
CREATE TABLE IF NOT EXISTS letters_in (
    id INTEGER PRIMARY KEY AUTOINCREMENT, no_agenda INTEGER NOT NULL,
    tanggal_terima TEXT NOT NULL, tanggal_surat TEXT, nomor_surat TEXT,
    pengirim TEXT NOT NULL, perihal TEXT NOT NULL, ringkasan TEXT, tindak_lanjut TEXT,
    status TEXT NOT NULL DEFAULT 'Baru', file TEXT, file_name TEXT);
CREATE TABLE IF NOT EXISTS letter_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT, nama TEXT NOT NULL, perihal TEXT, isi TEXT NOT NULL);
"""

DEFAULT_TEMPLATES = [
    ("Pemberitahuan", "Pemberitahuan",
     "Sehubungan dengan [keperluan], dengan ini kami sampaikan bahwa [isi pemberitahuan].\n\n"
     "Demikian pemberitahuan ini kami sampaikan. Atas perhatian dan kerja sama Bapak/Ibu, kami ucapkan terima kasih."),
    ("Penawaran barang atau jasa", "Penawaran [barang atau jasa]",
     "Bersama surat ini kami mengajukan penawaran [barang atau jasa] dengan rincian sebagai berikut:\n\n"
     "1. [nama barang atau jasa], harga Rp [harga]\n\n"
     "Harga berlaku selama [jumlah] hari sejak surat ini diterbitkan.\n\n"
     "Demikian penawaran ini kami sampaikan. Atas perhatian Bapak/Ibu, kami ucapkan terima kasih."),
    ("Pengingat pembayaran", "Pengingat Pembayaran Invoice [nomor invoice]",
     "Kami informasikan bahwa invoice nomor [nomor invoice] sebesar Rp [jumlah] telah jatuh tempo pada [tanggal].\n\n"
     "Mohon pembayaran dapat segera diselesaikan. Apabila pembayaran sudah dilakukan, mohon abaikan surat ini "
     "dan kirimkan bukti transfer kepada kami.\n\n"
     "Demikian disampaikan, terima kasih atas perhatian dan kerja samanya."),
    ("Permohonan", "Permohonan [hal yang dimohon]",
     "Melalui surat ini kami mengajukan permohonan [hal yang dimohon] dengan alasan [alasan].\n\n"
     "Demikian permohonan ini kami sampaikan. Atas perhatian dan bantuan Bapak/Ibu, kami ucapkan terima kasih."),
]


# ---------- helper ----------

def arsip_dir():
    return Path(current_app.config["ARSIP_DIR"])


def store_file(fs):
    """Simpan berkas unggahan. Mengembalikan (nama_tersimpan, nama_asli, pesan_error)."""
    ext = Path(fs.filename).suffix.lower()
    if ext not in MAGIC:
        return None, None, "Berkas harus PDF, PNG, JPG, atau WebP."
    raw = fs.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        return None, None, "Ukuran berkas maksimal 5 MB."
    if not raw.startswith(MAGIC[ext]):
        return None, None, "Isi berkas tidak cocok dengan ekstensinya."
    name = uuid.uuid4().hex + ext
    (arsip_dir() / name).write_bytes(raw)
    return name, secure_filename(fs.filename) or "berkas" + ext, None


def remove_file(name):
    if name:
        (arsip_dir() / name).unlink(missing_ok=True)


def fields(form, *names):
    return {n: form.get(n, "").strip() for n in names}


def next_out_number(tgl, kode):
    best = 0
    for r in get_db().execute("SELECT nomor FROM letters_out WHERE tanggal LIKE ?", [tgl[:4] + "-%"]):
        m = re.match(r"\s*(\d+)", r["nomor"])
        if m:
            best = max(best, int(m.group(1)))
    return f"{best + 1:03d}/{kode}/{ROMAN[int(tgl[5:7]) - 1]}/{tgl[:4]}"


def next_agenda(tgl):
    return get_db().execute(
        "SELECT COALESCE(MAX(no_agenda), 0) + 1 AS n FROM letters_in WHERE substr(tanggal_terima, 1, 4) = ?",
        [tgl[:4]]).fetchone()["n"]


def ensure_seed():
    db = get_db()
    if db.execute("SELECT 1 FROM settings WHERE key = 'letters_seeded'").fetchone():
        return
    db.executemany("INSERT INTO letter_templates (nama, perihal, isi) VALUES (?, ?, ?)", DEFAULT_TEMPLATES)
    save_setting("letters_seeded", "1")
    db.commit()


def stats():
    db = get_db()
    n = db.execute("SELECT COUNT(*) AS n FROM letters_in WHERE status != 'Selesai'").fetchone()["n"]
    baru = db.execute("SELECT * FROM letters_in WHERE status != 'Selesai' "
                      "ORDER BY tanggal_terima DESC, id DESC LIMIT 5").fetchall()
    return {"masuk_aktif": n, "baru": baru}


def _search(table, cols, order):
    q = request.args.get("q", "").strip()
    sql, params = f"SELECT * FROM {table} WHERE 1=1", []
    if q:
        sql += " AND (" + " OR ".join(f"{c} LIKE ?" for c in cols) + ")"
        params += [f"%{q}%"] * len(cols)
    return get_db().execute(sql + f" ORDER BY {order}", params).fetchall(), q


# ---------- surat keluar ----------

@bp.route("/")
def index():
    return redirect(url_for("letters.out_list"))


@bp.route("/keluar")
def out_list():
    rows, q = _search("letters_out", ("nomor", "tujuan", "perihal"), "tanggal DESC, id DESC")
    return render_template("letters/list.html", tab="out", kind="out", title="Surat keluar", rows=rows,
                           q=q, new_label="Buat surat", new_url=url_for("letters.out_form"), statuses=[])


OUT_COLS = ("nomor", "tanggal", "sifat", "lampiran", "perihal", "tujuan", "alamat_tujuan",
            "isi", "tembusan", "penandatangan", "jabatan")


@bp.route("/keluar/baru", methods=["GET", "POST"])
@bp.route("/keluar/<int:pid>/ubah", methods=["GET", "POST"])
def out_form(pid=None):
    ensure_seed()
    db, errors, editing, s = get_db(), {}, bool(pid), get_settings()
    if pid:
        data = dict(db.execute("SELECT * FROM letters_out WHERE id = ?", [pid]).fetchone() or abort(404))
    else:
        today = date.today().isoformat()
        data = {"tanggal": today, "nomor": next_out_number(today, s["kode_surat"] or "SK"), "sifat": SIFAT[0],
                "penandatangan": s["penandatangan"], "jabatan": s["jabatan_penandatangan"]}
        tpl = db.execute("SELECT * FROM letter_templates WHERE id = ?",
                         [request.args.get("template", type=int)]).fetchone()
        if tpl:
            data.update(perihal=tpl["perihal"], isi=tpl["isi"])
    if request.method == "POST":
        data.update(fields(request.form, *OUT_COLS))
        data["tujuan"] = data["tujuan"].replace("\r\n", "\n").replace("\r", "\n")
        data["sifat"] = data["sifat"] if data["sifat"] in SIFAT else SIFAT[0]
        errors = {k: "Wajib diisi." for k in ("nomor", "tanggal", "perihal", "tujuan", "isi") if not data[k]}
        if not errors:
            try:
                if pid:
                    db.execute(f"UPDATE letters_out SET {', '.join(c + '=?' for c in OUT_COLS)} WHERE id = ?",
                               [data[c] for c in OUT_COLS] + [pid])
                else:
                    db.execute(f"INSERT INTO letters_out ({', '.join(OUT_COLS)}) VALUES ({', '.join('?' * len(OUT_COLS))})",
                               [data[c] for c in OUT_COLS])
                db.commit()
                log_activity("surat-surat", "simpan", data.get("nomor", pid),
                             f"{data.get('perihal')} ke {data.get('tujuan')}")
            except sqlite3.IntegrityError:
                db.rollback()
                errors["nomor"] = "Nomor ini sudah dipakai surat lain."
            else:
                flash("Surat disimpan." + (" Masih ada teks dalam [kurung siku] yang perlu diganti."
                                           if re.search(r"\[[^\]]+\]", data["isi"] + data["perihal"]) else ""))
                return redirect(url_for("letters.out_list"))
    templates = db.execute("SELECT id, nama FROM letter_templates ORDER BY nama").fetchall()
    return render_template("letters/out_form.html", tab="out", data=data, errors=errors, editing=editing,
                           sifat_list=SIFAT, templates=templates)


@bp.post("/keluar/<int:pid>/hapus")
def out_delete(pid):
    db = get_db()
    row = db.execute("SELECT nomor, tujuan FROM letters_out WHERE id = ?", [pid]).fetchone()
    if row is None:
        abort(404)
    db.execute("DELETE FROM letters_out WHERE id = ?", [pid])
    db.commit()
    log_activity("surat-surat", "hapus", row["nomor"], row["tujuan"])
    flash("Surat dihapus.")
    return redirect(url_for("letters.out_list"))


@bp.route("/keluar/<int:pid>/cetak")
def out_print(pid):
    row = get_db().execute("SELECT * FROM letters_out WHERE id = ?", [pid]).fetchone() or abort(404)
    tembusan = [t.strip() for t in (row["tembusan"] or "").splitlines() if t.strip()]
    return render_template("letters/print_letter.html", d=row, s=get_settings(), tembusan=tembusan,
                           layout=layout_for("letters"), show_doc_heading=False, letterhead_left=True)


# ---------- surat masuk ----------

@bp.route("/masuk")
def in_list():
    rows, q = _search("letters_in", ("nomor_surat", "pengirim", "perihal"), "tanggal_terima DESC, id DESC")
    return render_template("letters/list.html", tab="in", kind="in", title="Surat masuk", rows=rows,
                           q=q, new_label="Catat surat masuk", new_url=url_for("letters.in_form"), statuses=[])


IN_COLS = ("tanggal_terima", "tanggal_surat", "nomor_surat", "pengirim", "perihal",
           "ringkasan", "tindak_lanjut", "status")


@bp.route("/masuk/baru", methods=["GET", "POST"])
@bp.route("/masuk/<int:pid>/ubah", methods=["GET", "POST"])
def in_form(pid=None):
    db, errors, editing = get_db(), {}, bool(pid)
    if pid:
        data = dict(db.execute("SELECT * FROM letters_in WHERE id = ?", [pid]).fetchone() or abort(404))
    else:
        data = {"tanggal_terima": date.today().isoformat(), "status": STATUS_IN[0]}
    if request.method == "POST":
        data.update(fields(request.form, *IN_COLS))
        data["status"] = data["status"] if data["status"] in STATUS_IN else STATUS_IN[0]
        errors = {k: "Wajib diisi." for k in ("tanggal_terima", "pengirim", "perihal") if not data[k]}
        new = None
        fs = request.files.get("berkas")
        if not errors and fs and fs.filename:
            stored, orig, err = store_file(fs)
            if err:
                errors["berkas"] = err
            else:
                new = (stored, orig)
        if not errors:
            old_file = data.get("file")
            if new:
                data["file"], data["file_name"] = new
            elif request.form.get("hapus_berkas"):
                data["file"] = data["file_name"] = None
            cols = IN_COLS + ("file", "file_name")
            if pid:
                db.execute(f"UPDATE letters_in SET {', '.join(c + '=?' for c in cols)} WHERE id = ?",
                           [data.get(c) for c in cols] + [pid])
            else:
                db.execute(f"INSERT INTO letters_in ({', '.join(cols)}, no_agenda) VALUES ({', '.join('?' * len(cols))}, ?)",
                           [data.get(c) for c in cols] + [next_agenda(data["tanggal_terima"])])
            if request.form.get("simpan_orang"):
                ensure_person(data["pengirim"], "", "Lainnya")
            db.commit()
            if old_file and old_file != data.get("file"):
                remove_file(old_file)
            log_activity("surat-surat", "simpan", data.get("nomor_surat", pid),
                         f"{data.get('pengirim')} {data.get('perihal')}")
            flash("Surat masuk disimpan.")
            return redirect(url_for("letters.in_list"))
    return render_template("letters/in_form.html", tab="in", data=data, errors=errors, editing=editing,
                           status_list=STATUS_IN, people=people_names())


@bp.route("/masuk/<int:pid>/disposisi")
def in_dispo(pid):
    row = get_db().execute("SELECT * FROM letters_in WHERE id = ?", [pid]).fetchone() or abort(404)
    return render_template("letters/print_disposisi.html", d=row, s=get_settings(),
                           layout=layout_for("letters"))


@bp.post("/masuk/<int:pid>/status")
def in_status(pid):
    status = request.form.get("status")
    if status in STATUS_IN:
        get_db().execute("UPDATE letters_in SET status = ? WHERE id = ?", [status, pid])
        get_db().commit()
    return redirect(request.referrer or url_for("letters.in_list"))


@bp.post("/masuk/<int:pid>/hapus")
def in_delete(pid):
    db = get_db()
    row = db.execute("SELECT nomor_surat, pengirim FROM letters_in WHERE id = ?", [pid]).fetchone()
    if row is None:
        abort(404)
    db.execute("DELETE FROM letters_in WHERE id = ?", [pid])
    db.commit()
    if row["file"]:
        remove_file(row["file"])
    log_activity("surat-surat", "hapus", row["nomor_surat"], row["pengirim"])
    flash("Surat masuk dihapus.")
    return redirect(url_for("letters.in_list"))


@bp.route("/masuk/<int:pid>/berkas")
def in_file(pid):
    row = get_db().execute("SELECT file, file_name FROM letters_in WHERE id = ?", [pid]).fetchone()
    if not row or not row["file"]:
        abort(404)
    return send_from_directory(arsip_dir(), row["file"], download_name=row["file_name"])


# ---------- template ----------

@bp.route("/template")
def tpl_list():
    ensure_seed()
    rows, q = _search("letter_templates", ("nama", "perihal"), "nama COLLATE NOCASE")
    return render_template("letters/list.html", tab="tpl", kind="tpl", title="Template surat", rows=rows,
                           q=q, new_label="Buat template", new_url=url_for("letters.tpl_form"), statuses=[])


@bp.route("/template/baru", methods=["GET", "POST"])
@bp.route("/template/<int:pid>/ubah", methods=["GET", "POST"])
def tpl_form(pid=None):
    db, errors, editing = get_db(), {}, bool(pid)
    data = dict(db.execute("SELECT * FROM letter_templates WHERE id = ?", [pid]).fetchone() or abort(404)) if pid else {}
    if request.method == "POST":
        data.update(fields(request.form, "nama", "perihal", "isi"))
        errors = {k: "Wajib diisi." for k in ("nama", "isi") if not data[k]}
        if not errors:
            if pid:
                db.execute("UPDATE letter_templates SET nama=?, perihal=?, isi=? WHERE id=?",
                           [data["nama"], data["perihal"], data["isi"], pid])
            else:
                db.execute("INSERT INTO letter_templates (nama, perihal, isi) VALUES (?, ?, ?)",
                           [data["nama"], data["perihal"], data["isi"]])
            db.commit()
            flash("Template disimpan.")
            return redirect(url_for("letters.tpl_list"))
    return render_template("letters/tpl_form.html", tab="tpl", data=data, errors=errors, editing=editing)


@bp.post("/template/<int:pid>/hapus")
def tpl_delete(pid):
    get_db().execute("DELETE FROM letter_templates WHERE id = ?", [pid])
    get_db().commit()
    flash("Template dihapus.")
    return redirect(url_for("letters.tpl_list"))
