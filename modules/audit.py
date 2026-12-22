import sqlite3
from datetime import datetime

from flask import g

from db import get_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    waktu TEXT NOT NULL,
    modul TEXT NOT NULL,
    aksi TEXT NOT NULL,
    target TEXT,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_activity_waktu ON activity_log(waktu);
CREATE INDEX IF NOT EXISTS idx_activity_modul ON activity_log(modul);
"""

def log_activity(modul, aksi, target="", detail=""):
    """Catat aktivitas admin ke activity_log. Dipanggil setelah CRUD berhasil."""
    db = get_db()
    db.execute(
        "INSERT INTO activity_log (waktu, modul, aksi, target, detail) "
        "VALUES (?, ?, ?, ?, ?)",
        [datetime.now().isoformat(timespec="seconds"), modul, aksi, target, detail])
    db.commit()

def activity_stats():
    n = get_db().execute("SELECT COUNT(*) AS n FROM activity_log").fetchone()["n"]
    rows = get_db().execute(
        "SELECT * FROM activity_log ORDER BY waktu DESC LIMIT 10").fetchall()
    return {"count": n, "recent": [dict(r) for r in rows]}

def activity_list(modul=None, q="", limit=100):
    sql, params = "SELECT * FROM activity_log WHERE 1=1", []
    if modul:
        sql += " AND modul = ?"
        params.append(modul)
    if q:
        sql += " AND (target LIKE ? OR detail LIKE ? OR aksi LIKE ?)"
        params += [f"%{q}%"] * 3
    sql += " ORDER BY waktu DESC LIMIT ?"
    params.append(limit)
    return [dict(r) for r in get_db().execute(sql, params)]
