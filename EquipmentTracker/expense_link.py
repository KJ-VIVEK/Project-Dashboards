"""Optional bridge to the Expense Tracker: record an equipment payment there as a normal expense.

It only INSERTs into (and, for entries it made itself, DELETEs from) the Expense Tracker's own `entries` table. It never
changes the schema, never touches other rows, and it respects PIN-locked users: the PIN must be given each time and
is never stored. If the Expense Tracker's layout is not what we expect, nothing is written.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EXPENSE_DATA_DIR = os.environ.get("EXPENSE_DATA_DIR", os.path.join(BASE_DIR, "..", "ExpenseTracker", "data"))
TAG = "Equipment"
NEEDED = {"date", "type", "category", "amount", "note", "tag", "method"}


def _open(db_file: str) -> sqlite3.Connection:
    name = os.path.basename(db_file)             # a bare file name only: no path tricks
    path = os.path.join(EXPENSE_DATA_DIR, name)
    if not name.endswith(".db") or not os.path.isfile(path):
        raise ValueError("That Expense Tracker user was not found")
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(entries)")}
    if not NEEDED <= cols:
        conn.close()
        raise ValueError("The Expense Tracker database does not look as expected, so nothing was written")
    return conn


def _meta(conn, key):
    try:
        r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    return r["value"] if r else None


def users() -> list[dict]:
    """Expense Tracker users: file name, display name and whether a PIN protects them."""
    out = []
    if os.path.isdir(EXPENSE_DATA_DIR):
        for f in sorted(os.listdir(EXPENSE_DATA_DIR)):
            if f.endswith(".db") and f != "demo.db":
                try:
                    conn = _open(f)
                except (ValueError, sqlite3.Error):
                    continue
                try:
                    out.append({"file": f, "name": _meta(conn, "name") or f[:-3],
                                "locked": _meta(conn, "pin_hash") is not None})
                finally:
                    conn.close()
    return out


def check_pin(db_file: str, pin: str) -> bool:
    conn = _open(db_file)
    try:
        h = _meta(conn, "pin_hash")
        if h is None:
            return True
        salt = _meta(conn, "pin_salt") or ""
        got = hashlib.pbkdf2_hmac("sha256", (pin or "").encode(), bytes.fromhex(salt), 100_000).hex()
        return secrets.compare_digest(h, got)
    finally:
        conn.close()


def _title(text) -> str:
    return " ".join(w[:1].upper() + w[1:].lower() for w in str(text or "").split())


def add_entry(db_file: str, when, amount: float, category: str, note: str, method: str = "") -> int:
    """Insert one variable expense; returns its id. Re-uses the spelling of an existing category."""
    if amount is None or float(amount) <= 0:
        raise ValueError("Nothing to record: the amount is zero")
    conn = _open(db_file)
    try:
        cat = _title(category)
        for (c,) in conn.execute("SELECT DISTINCT category FROM entries"):
            if c and c.casefold() == cat.casefold():
                cat = c
                break
        cur = conn.execute(
            "INSERT INTO entries(date,type,category,amount,note,tag,method) VALUES (?,?,?,?,?,?,?)",
            (str(when)[:10], "variable", cat, float(amount), note, TAG, _title(method)))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def delete_entry(db_file: str, entry_id: int) -> bool:
    """Remove an entry this tracker created (it must still carry the Equipment tag). True if one was removed."""
    try:
        conn = _open(db_file)
    except ValueError:
        return False
    try:
        cur = conn.execute("DELETE FROM entries WHERE id=? AND tag=?", (int(entry_id), TAG))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
