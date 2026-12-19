import sqlite3
from flask import g, current_app


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(_=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_app(app, schemas):
    """Daftarkan koneksi DB dan buat tabel dari skema tiap modul."""
    app.teardown_appcontext(close_db)
    with app.app_context():
        conn = get_db()
        for sql in schemas:
            conn.executescript(sql)
        conn.commit()
