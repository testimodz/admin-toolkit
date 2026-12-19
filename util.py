import math
from datetime import date

MONTHS = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
          "Agustus", "September", "Oktober", "November", "Desember"]
_ONES = ["", "satu", "dua", "tiga", "empat", "lima", "enam", "tujuh",
         "delapan", "sembilan", "sepuluh", "sebelas"]


def to_num(s, default=0.0):
    try:
        return float(str(s).strip().replace(",", "."))
    except ValueError:
        return default


def to_int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def rnd(x):
    """Pembulatan setengah ke atas (sama dengan Math.round di browser)."""
    return int(math.floor(x + 0.5))


def nice(n):
    n = float(n or 0)
    return int(n) if n == int(n) else n


def rp(n):
    return "Rp " + f"{rnd(n or 0):,}".replace(",", ".")


def tgl(s):
    try:
        y, m, d = s.split("-")
        return f"{int(d)} {MONTHS[int(m) - 1]} {y}"
    except Exception:
        return s or ""


def qty(n):
    n = float(n or 0)
    return str(int(n)) if n == int(n) else f"{n:g}".replace(".", ",")


def _join(head, rest):
    return head + (" " + _tb(rest) if rest else "")


def _tb(n):
    if n < 12:
        return _ONES[n]
    if n < 20:
        return _ONES[n - 10] + " belas"
    if n < 100:
        return _join(_ONES[n // 10] + " puluh", n % 10)
    if n < 200:
        return _join("seratus", n - 100)
    if n < 1000:
        return _join(_ONES[n // 100] + " ratus", n % 100)
    if n < 2000:
        return _join("seribu", n - 1000)
    if n < 10**6:
        return _join(_tb(n // 1000) + " ribu", n % 1000)
    for size, name in ((10**12, "triliun"), (10**9, "miliar"), (10**6, "juta")):
        if n >= size:
            return _join(_tb(n // size) + " " + name, n % size)


def terbilang(n):
    n = int(n)
    if n <= 0:
        return "Nol rupiah"
    return (_tb(n) + " rupiah").capitalize()


def size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            txt = f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
            return txt.replace(".", ",")
        n /= 1024


DAYS = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


def hari_ini():
    d = date.today()
    return f"{DAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1]} {d.year}"
