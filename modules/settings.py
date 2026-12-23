import base64
import re
from io import BytesIO

from flask import (Blueprint, current_app, flash, redirect, render_template, request,
                   url_for)
from PIL import Image, ImageChops, ImageDraw, ImageOps, UnidentifiedImageError

from db import get_db
from modules.document_layouts import LAYOUTS, LAYOUT_MODULES, LAYOUT_VALUES, get_layouts
from modules.modules_registry import MODULES_DEF

bp = Blueprint("settings", __name__, url_prefix="/pengaturan")

SETTING_KEYS = {
    "nama_usaha": "Nama usaha", "alamat": "Alamat", "telepon": "Telepon",
    "email": "Email", "rekening": "Rekening pembayaran",
    "kota": "Kota (untuk tanda tangan)", "penandatangan": "Nama penandatangan",
    "jabatan_penandatangan": "Jabatan penandatangan",
    "kode_surat": "Kode nomor surat keluar (contoh: SK)",
}
DEFAULT_WARNA = "#0f6e6e"
MODULE_TAB = "modul"
TABS = {"usaha", "tampilan", MODULE_TAB}
LOGO_TYPES = {"image/png", "image/jpeg", "image/webp"}
LOGO_MAX = 2 * 1024 * 1024
LOGO_MAX_PIXELS = 20_000_000
LOGO_MAX_SIDE = 1600
LOGO_PROCESS_VERSION = "1"
LETTERHEAD_TYPES = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}
LETTERHEAD_MAX = 2 * 1024 * 1024
ZOOM_MIN = 50
ZOOM_MAX = 150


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
    settings = {key: "" for key in SETTING_KEYS}
    settings["nama_usaha"] = "Nama Usaha Anda"
    settings["warna"] = DEFAULT_WARNA
    settings["kop_zoom"] = 100
    settings["ttd"] = ""
    settings["ttd_zoom"] = 100
    settings["stempel"] = ""
    settings["stempel_zoom"] = 100
    for row in get_db().execute("SELECT key, value FROM settings"):
        settings[row["key"]] = row["value"]
    for key in ("kop_zoom", "ttd_zoom", "stempel_zoom"):
        try:
            zoom = int(settings.get(key, 100))
        except (TypeError, ValueError):
            zoom = 100
        settings[key] = zoom if ZOOM_MIN <= zoom <= ZOOM_MAX else 100
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", settings["warna"] or ""):
        settings["warna"] = DEFAULT_WARNA
    color = settings["warna"].lower()
    settings["warna"] = color
    settings["warna_teks"] = _on_color(color)
    settings["aksen_gelap"] = _readable(color, "#ffffff", "#000000")
    settings["aksen_terang"] = _readable(color, "#18222c", "#ffffff")
    settings["teks_terang"] = _on_color(settings["aksen_terang"])
    if settings.get("logo") and settings.get("logo_processed") != LOGO_PROCESS_VERSION:
        migrate_saved_logo(settings)
    return settings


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


def validate_letterhead(raw, mimetype):
    with Image.open(BytesIO(raw)) as image:
        if image.format != LETTERHEAD_TYPES[mimetype]:
            raise ValueError("format kop tidak cocok dengan tipe file.")
        if image.width * image.height > LOGO_MAX_PIXELS:
            raise ValueError("dimensi kop terlalu besar (maksimal 20 megapiksel).")


def validate_print_asset(raw, mimetype):
    expected_format = LETTERHEAD_TYPES.get(mimetype)
    if not expected_format:
        raise ValueError("format gambar tidak didukung.")
    with Image.open(BytesIO(raw)) as image:
        if image.format != expected_format:
            raise ValueError("format gambar tidak cocok dengan tipe file.")
        if image.width * image.height > LOGO_MAX_PIXELS:
            raise ValueError("dimensi gambar terlalu besar (maksimal 20 megapiksel).")
        image.verify()


def save_print_asset(form, key, label, errors):
    if form.get("hapus_" + key):
        get_db().execute("DELETE FROM settings WHERE key = ?", [key])
        return

    upload = request.files.get(key)
    if not upload or not upload.filename:
        return

    raw = upload.read(LETTERHEAD_MAX + 1)
    if upload.mimetype not in LETTERHEAD_TYPES or len(raw) > LETTERHEAD_MAX:
        errors.append(f"{label} tidak disimpan: gunakan PNG, JPG, atau WebP maksimal 2 MB.")
        return
    try:
        validate_print_asset(raw, upload.mimetype)
    except ValueError as exc:
        errors.append(f"{label} tidak disimpan: {exc}")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        errors.append(f"{label} tidak disimpan: file gambar tidak valid atau dimensinya terlalu besar.")
    else:
        data = base64.b64encode(raw).decode()
        save_setting(key, f"data:{upload.mimetype};base64,{data}")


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


def module_settings():
    """Ambil status aktif/nonaktif tiap modul dari settings (default aktif)."""
    values = {m["endpoint"]: True for m in MODULES_DEF}
    for row in get_db().execute("SELECT key, value FROM settings WHERE substr(key, 1, 6) = 'modul_'"):
        ep = row["key"][6:]
        if ep in values:
            values[ep] = row["value"] == "1"
    return values


@bp.route("/", methods=["GET", "POST"])
def index():
    tab = request.values.get("tab", "usaha")
    if tab not in TABS:
        tab = "usaha"

    if request.method == "POST":
        form = request.form
        errors = []
        if tab == MODULE_TAB:
            for m in MODULES_DEF:
                ep = m["endpoint"]
                save_setting("modul_" + ep, "1" if form.get("modul_" + ep) else "0")
            message = "Pengaturan modul disimpan."
        elif tab == "usaha":
            for key in SETTING_KEYS:
                save_setting(key, form.get(key, "").strip())
            message = "Data usaha disimpan."
        else:
            layouts = get_layouts()
            submitted = {
                key: form.get("layout_" + key, layouts[key])
                for key, _, _ in LAYOUT_MODULES
            }
            if any(value not in LAYOUT_VALUES for value in submitted.values()):
                errors.append("Pilihan layout tidak valid; pengaturan layout tidak disimpan.")
            else:
                for key, value in submitted.items():
                    save_setting("layout_" + key, value)
            if re.fullmatch(r"#[0-9a-fA-F]{6}", form.get("warna", "")):
                save_setting("warna", form["warna"])
            for key, label in (("kop_zoom", "kop"), ("ttd_zoom", "tanda tangan"),
                               ("stempel_zoom", "stempel")):
                try:
                    zoom = int(form.get(key, "100"))
                except (TypeError, ValueError):
                    errors.append(f"Ukuran {label} tidak valid; gunakan nilai antara 50% dan 150%.")
                else:
                    if ZOOM_MIN <= zoom <= ZOOM_MAX:
                        save_setting(key, str(zoom))
                    else:
                        errors.append(f"Ukuran {label} tidak valid; gunakan nilai antara 50% dan 150%.")
            logo = request.files.get("logo")
            if form.get("hapus_logo"):
                get_db().execute("DELETE FROM settings WHERE key IN ('logo', 'logo_processed')")
            elif logo and logo.filename:
                raw = logo.read(LOGO_MAX + 1)
                if logo.mimetype not in LOGO_TYPES or len(raw) > LOGO_MAX:
                    errors.append("Logo tidak disimpan: gunakan PNG, JPG, atau WebP maksimal 2 MB.")
                else:
                    try:
                        processed = process_logo(raw, logo.mimetype)
                    except ValueError as exc:
                        errors.append(f"Logo tidak disimpan: {exc}")
                    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                        errors.append("Logo tidak disimpan: file gambar tidak valid atau dimensinya terlalu besar.")
                    else:
                        save_setting("logo", "data:image/png;base64," + base64.b64encode(processed).decode())
                        save_setting("logo_processed", LOGO_PROCESS_VERSION)
            letterhead = request.files.get("kop_surat")
            if form.get("hapus_kop_surat"):
                get_db().execute("DELETE FROM settings WHERE key = 'kop_surat'")
            elif letterhead and letterhead.filename:
                raw = letterhead.read(LETTERHEAD_MAX + 1)
                if letterhead.mimetype not in LETTERHEAD_TYPES or len(raw) > LETTERHEAD_MAX:
                    errors.append("Kop tidak disimpan: gunakan PNG, JPG, atau WebP maksimal 2 MB.")
                else:
                    try:
                        validate_letterhead(raw, letterhead.mimetype)
                    except ValueError as exc:
                        errors.append(f"Kop tidak disimpan: {exc}")
                    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                        errors.append("Kop tidak disimpan: file gambar tidak valid atau dimensinya terlalu besar.")
                    else:
                        data = base64.b64encode(raw).decode()
                        save_setting("kop_surat", f"data:{letterhead.mimetype};base64,{data}")
            save_print_asset(form, "ttd", "Tanda tangan", errors)
            save_print_asset(form, "stempel", "Stempel", errors)
            message = "Tampilan dokumen disimpan."
        get_db().commit()
        flash(" ".join(errors) if errors else message)
        return redirect(url_for("settings.index", tab=tab))

    return render_template("settings.html", tab=tab, settings=get_settings(),
                           labels=SETTING_KEYS, layout_modules=LAYOUT_MODULES,
                           layout_options=LAYOUTS, layouts=get_layouts(),
                           module_defs=MODULES_DEF, module_active=module_settings())
