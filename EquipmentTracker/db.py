"""SQLite data layer for the Equipment Tracker (one household database + a folder of attached files)."""
from __future__ import annotations

import math
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta

import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("EQUIPMENT_DB", os.path.join(BASE_DIR, "data", "equipment.db"))
BACKUP_DIR = os.environ.get("EQUIPMENT_BACKUP_DIR", os.path.join(BASE_DIR, "backups"))
ATTACH_DIR = os.environ.get("EQUIPMENT_ATTACH_DIR", "")   # default: an "attachments" folder next to the database

# ---- fixed vocabularies ---------------------------------------------------------------------------------
CATEGORIES = ["Kitchen", "Cleaning", "Climate", "Laundry", "Electronics", "Computing", "Entertainment", "Furniture",
              "Tools", "Health & Fitness", "Water", "Power Backup", "Vehicle", "Other"]
STATUSES = ["Active", "In repair", "Stored", "Sold", "Discarded", "Gifted"]
GONE = ["Sold", "Discarded", "Gifted"]                      # no longer in the house
PAYMENT_METHODS = ["Credit Card", "Debit Card", "UPI", "Cash", "Net Banking", "EMI", "Cheque", "Wallet",
                   "Exchange / Trade-in", "Gift", "Warranty (free)"]
BUY_REASONS = ["New need", "Replacement (old one broke)", "Upgrade", "Gift", "Convenience / time saving",
               "Health", "Saving money", "Safety", "Hobby", "Other"]
USE_FREQUENCY = {"Daily": 365, "Alternate days": 182, "Twice a week": 104, "Weekly": 52, "Bi-weekly": 26,
                 "Monthly": 12, "A few times a year": 4}   # uses per year, for cost per use
BENEFIT_TAGS = ["Time saved", "Health", "Comfort", "Money saved", "Productivity", "Safety", "Fun", "Convenience"]
SERVICE_KINDS = ["Preventive service", "Breakdown repair", "Part / consumable replacement", "Inspection"]
PROVIDERS = ["Company service centre", "Local technician", "DIY", "AMC visit"]
OUTCOMES = ["Fixed", "Partly fixed", "Not fixed"]
SCHEDULE_KINDS = ["Maintenance", "Consumable", "Renewal"]
FUEL_TYPES = ["Petrol", "Diesel", "CNG", "Electric", "Hybrid", "None"]
PRIORITIES = ["High", "Medium", "Low"]
WISH_STATUSES = ["Planned", "Bought", "Dropped"]
ATTACH_KINDS = ["Invoice / receipt", "Warranty card", "Service bill", "Photo", "Manual", "Other"]
ATTACH_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".txt", ".doc", ".docx", ".xls", ".xlsx"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_ATTACH_BYTES = 25 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS equipment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, category TEXT NOT NULL, brand TEXT, model TEXT, serial_no TEXT, location TEXT,
    status TEXT NOT NULL DEFAULT 'Active',
    purchase_date TEXT, price REAL CHECK (price IS NULL OR price >= 0), seller TEXT, payment_method TEXT,
    emi_months INTEGER, emi_amount REAL, is_gift INTEGER NOT NULL DEFAULT 0,
    buy_reason TEXT, buy_why TEXT, alternatives TEXT,
    warranty_start TEXT, warranty_end TEXT, ext_warranty_end TEXT,
    life_years REAL, use_frequency TEXT,
    benefit_rating INTEGER CHECK (benefit_rating IS NULL OR benefit_rating BETWEEN 1 AND 5),
    benefit_tags TEXT, benefit_note TEXT, benefit_value_month REAL, last_review TEXT,
    sold_date TEXT, sold_value REAL,
    reg_no TEXT, fuel_type TEXT, odometer_km REAL,
    notes TEXT, expense_db TEXT, expense_entry_id INTEGER, next_service_due TEXT,
    replacement_cost REAL, resale_estimate REAL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE CASCADE,
    date TEXT NOT NULL, kind TEXT NOT NULL, issue TEXT, work_done TEXT,
    provider_type TEXT, provider_name TEXT, under_warranty INTEGER NOT NULL DEFAULT 0,
    parts_cost REAL, labour_cost REAL, amount REAL NOT NULL DEFAULT 0 CHECK (amount >= 0),
    payment_method TEXT, reimbursed REAL, downtime_days REAL, outcome TEXT, odometer_km REAL, notes TEXT,
    schedule_id INTEGER, expense_db TEXT, expense_entry_id INTEGER);
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE CASCADE,
    task TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'Maintenance',
    interval_months REAL, interval_km REAL, last_done TEXT, last_done_km REAL, est_cost REAL,
    active INTEGER NOT NULL DEFAULT 1, notes TEXT);
CREATE TABLE IF NOT EXISTS amc (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE CASCADE,
    provider TEXT, start_date TEXT NOT NULL, end_date TEXT NOT NULL, cost REAL NOT NULL CHECK (cost >= 0),
    payment_method TEXT, visits_per_year INTEGER, covers TEXT, notes TEXT,
    expense_db TEXT, expense_entry_id INTEGER);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE CASCADE,
    date TEXT NOT NULL, rating INTEGER CHECK (rating BETWEEN 1 AND 5), worth_it TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS wishlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, category TEXT, target_price REAL, priority TEXT DEFAULT 'Medium', reason TEXT,
    target_month TEXT, replaces_id INTEGER, status TEXT NOT NULL DEFAULT 'Planned', notes TEXT,
    converted_id INTEGER, added TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE CASCADE,
    service_id INTEGER, kind TEXT, label TEXT, filename TEXT NOT NULL, orig_name TEXT, size INTEGER,
    added TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS service_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE CASCADE,
    item TEXT NOT NULL, added TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, service_id INTEGER);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

EQUIPMENT_COLS = ["name", "category", "brand", "model", "serial_no", "location", "status", "purchase_date", "price",
                  "seller", "payment_method", "emi_months", "emi_amount", "is_gift", "buy_reason", "buy_why",
                  "alternatives", "warranty_start", "warranty_end", "ext_warranty_end", "life_years", "use_frequency",
                  "benefit_rating", "benefit_tags", "benefit_note", "benefit_value_month", "last_review", "sold_date",
                  "sold_value", "reg_no", "fuel_type", "odometer_km", "notes", "expense_db", "expense_entry_id", "next_service_due",
                  "replacement_cost", "resale_estimate"]
SERVICE_COLS = ["equipment_id", "date", "kind", "issue", "work_done", "provider_type", "provider_name", "under_warranty",
                "parts_cost", "labour_cost", "amount", "payment_method", "reimbursed", "downtime_days", "outcome",
                "odometer_km", "notes", "schedule_id", "expense_db", "expense_entry_id"]
SCHEDULE_COLS = ["equipment_id", "task", "kind", "interval_months", "interval_km", "last_done", "last_done_km",
                 "est_cost", "active", "notes"]
AMC_COLS = ["equipment_id", "provider", "start_date", "end_date", "cost", "payment_method", "visits_per_year",
            "covers", "notes", "expense_db", "expense_entry_id"]
WISH_COLS = ["name", "category", "target_price", "priority", "reason", "target_month", "replaces_id", "status", "notes",
             "converted_id"]


@contextmanager
def connect(path: str | None = None):
    p = path or DB_PATH
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    conn = sqlite3.connect(p, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# columns added after the first release: an older database (or an older backup) gets them on open
_MIGRATIONS = {"equipment": {"next_service_due": "TEXT", "replacement_cost": "REAL", "resale_estimate": "REAL"},
               "services": {"work_done": "TEXT"}}


def init_db(path: str | None = None) -> None:
    with connect(path) as c:
        c.executescript(SCHEMA)
        for table, cols in _MIGRATIONS.items():
            have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
            for col, ddl in cols.items():
                if col not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


# ---------- small helpers ----------
def fmt(text) -> str:
    """Letter Case for labels ('living ROOM' -> 'Living Room'); known acronyms stay upper-case."""
    keep = {"AC", "TV", "UPS", "EMI", "RO", "UV", "LED", "PC", "GPS", "AMC", "CCTV", "UPI", "ID"}
    out = []
    for w in " ".join(str(text or "").split()).split(" "):
        out.append(w.upper() if w.upper() in keep else w[:1].upper() + w[1:].lower())
    return " ".join(out)


def _clean(v):
    """Python value -> something SQLite stores: blanks and NaN become NULL, dates become ISO text."""
    if v is None:
        return None
    if isinstance(v, (date, datetime)):
        return v.isoformat()[:10]
    if isinstance(v, float) and math.isnan(v):
        return None
    if isinstance(v, str):
        v = v.strip()
        return v or None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(v, "item"):          # numpy scalar
        return v.item()
    return v


def _iso(v, label) -> str | None:
    v = _clean(v)
    if v is None:
        return None
    try:
        return date.fromisoformat(str(v)[:10]).isoformat()
    except ValueError:
        raise ValueError(f"{label} is not a valid date")


def _money(v, label) -> float | None:
    v = _clean(v)
    if v is None:
        return None
    v = float(v)
    if v < 0:
        raise ValueError(f"{label} cannot be negative")
    return v


def _insert(table, cols, data, path) -> int:
    keys = [k for k in cols if k in data]
    with connect(path) as c:
        cur = c.execute(f"INSERT INTO {table}({','.join(keys)}) VALUES ({','.join('?' * len(keys))})",
                        [_clean(data[k]) for k in keys])
        return cur.lastrowid


def _update(table, cols, row_id, data, path) -> None:
    keys = [k for k in cols if k in data]
    if not keys:
        return
    with connect(path) as c:
        c.execute(f"UPDATE {table} SET {','.join(k + '=?' for k in keys)} WHERE id=?",
                  [_clean(data[k]) for k in keys] + [int(row_id)])


def _df(sql, params=(), path=None) -> pd.DataFrame:
    with connect(path) as c:
        return pd.read_sql_query(sql, c, params=params)


def _distinct(column, table="equipment", path=None) -> list[str]:
    with connect(path) as c:
        return [r[0] for r in c.execute(f"SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL")
                if r[0]]


def _canonical(value, existing, title=True) -> str | None:
    """Tidy a label and re-use the spelling already stored (so 'lg' does not become a second 'LG').
    `title=False` keeps what you typed (brands such as iPhone, LG, CoolAir)."""
    v = fmt(value) if title else " ".join(str(value or "").split())
    if not v:
        return None
    for e in existing:
        if e and e.casefold() == v.casefold():
            return e
    return v


def categories(path=None) -> list[str]:
    return sorted(set(CATEGORIES) | set(_distinct("category", path=path)))


def locations(path=None) -> list[str]:
    return sorted(_distinct("location", path=path))


def brands(path=None) -> list[str]:
    return sorted(_distinct("brand", path=path))


def payment_methods(path=None) -> list[str]:
    used = set()
    for table in ("equipment", "services", "amc"):
        used |= set(_distinct("payment_method", table, path))
    return list(dict.fromkeys(PAYMENT_METHODS + sorted(used - set(PAYMENT_METHODS))))


# ---------- equipment ----------
def _check_equipment(d: dict, path, partial=False) -> dict:
    d = dict(d)
    if not partial or "name" in d:
        if not (_clean(d.get("name"))):
            raise ValueError("Name is required")
        d["name"] = " ".join(str(d["name"]).split())
    if not partial or "category" in d:
        cat = _canonical(d.get("category"), categories(path))
        if not cat:
            raise ValueError("Category is required")
        d["category"] = cat
    for k in ("brand", "location", "seller"):
        if k in d:
            d[k] = _canonical(d[k], _distinct(k, path=path), title=(k == "location")) if _clean(d[k]) else None
    for k in ("purchase_date", "warranty_start", "warranty_end", "ext_warranty_end", "sold_date", "last_review",
              "next_service_due"):
        if k in d:
            d[k] = _iso(d[k], k.replace("_", " ").capitalize())
    for k in ("price", "emi_amount", "benefit_value_month", "sold_value", "life_years", "odometer_km", "replacement_cost",
              "resale_estimate"):
        if k in d:
            d[k] = _money(d[k], k.replace("_", " ").capitalize())
    if "status" in d and d["status"] not in STATUSES:
        raise ValueError(f"Status must be one of {STATUSES}")
    if "use_frequency" in d and _clean(d["use_frequency"]) not in (None, *USE_FREQUENCY):
        raise ValueError("Unknown usage frequency")
    if "benefit_rating" in d and _clean(d["benefit_rating"]) is not None:
        d["benefit_rating"] = int(d["benefit_rating"])
        if not 1 <= d["benefit_rating"] <= 5:
            raise ValueError("Benefit rating must be 1 to 5")
    if d.get("warranty_start") and d.get("warranty_end") and d["warranty_end"] < d["warranty_start"]:
        raise ValueError("Warranty ends before it starts")
    if d.get("purchase_date") and d["purchase_date"] > date.today().isoformat() and not partial:
        raise ValueError("Purchase date is in the future: add it to the Wishlist instead")
    if d.get("sold_date") and d.get("purchase_date") and d["sold_date"] < d["purchase_date"]:
        raise ValueError("Sold / removed date is before the purchase date")
    if "is_gift" in d:
        d["is_gift"] = int(bool(d["is_gift"]))
    if isinstance(d.get("benefit_tags"), (list, tuple)):
        d["benefit_tags"] = ", ".join(d["benefit_tags"])
    return d


def add_equipment(path=None, **fields) -> int:
    d = _check_equipment(fields, path)
    d.setdefault("status", "Active")
    return _insert("equipment", EQUIPMENT_COLS, d, path)


def update_equipment(equipment_id, path=None, **fields) -> None:
    _update("equipment", EQUIPMENT_COLS, equipment_id, _check_equipment(fields, path, partial=True), path)


def get_equipment(path=None) -> pd.DataFrame:
    return _df("SELECT * FROM equipment ORDER BY name COLLATE NOCASE", path=path)


def get_one(equipment_id, path=None) -> dict | None:
    with connect(path) as c:
        r = c.execute("SELECT * FROM equipment WHERE id=?", (int(equipment_id),)).fetchone()
    return dict(r) if r else None


def delete_equipment(equipment_id, path=None) -> None:
    """Delete an item with its services, schedules, AMCs, reviews and files. A snapshot (with the files) is taken first."""
    backup(path)
    for a in get_attachments(equipment_id, path).to_dict("records"):
        delete_attachment(a["id"], path)
    shutil.rmtree(os.path.join(_attach_root(path), str(int(equipment_id))), ignore_errors=True)
    with connect(path) as c:
        c.execute("UPDATE wishlist SET converted_id=NULL WHERE converted_id=?", (int(equipment_id),))
        c.execute("UPDATE wishlist SET replaces_id=NULL WHERE replaces_id=?", (int(equipment_id),))
        c.execute("DELETE FROM equipment WHERE id=?", (int(equipment_id),))


def mark_gone(equipment_id, status, when, value=None, path=None) -> None:
    if status not in GONE:
        raise ValueError(f"Status must be one of {GONE}")
    update_equipment(equipment_id, path, status=status, sold_date=when, sold_value=value if status == "Sold" else None)


# ---------- services ----------
def add_service(path=None, **f) -> int:
    """Log a service. Extra, not stored on the service itself: `next_due` (date of the next service, kept on the
    equipment) and `plan_ids` (open plan items this service took care of)."""
    d = dict(f)
    next_due, plan_ids = _iso(d.pop("next_due", None), "Next service due"), list(d.pop("plan_ids", None) or [])
    if not d.get("equipment_id") or not get_one(d["equipment_id"], path):
        raise ValueError("Pick the equipment this service was for")
    d["date"] = _iso(d.get("date"), "Service date")
    if not d["date"]:
        raise ValueError("Service date is required")
    if next_due and next_due <= d["date"]:
        raise ValueError("The next service must be due after this one")
    mine = {int(p) for p in get_plans(path, d["equipment_id"], open_only=True)["id"]}
    if any(int(p) not in mine for p in plan_ids):
        raise ValueError("A plan item does not belong to this equipment (or is already done)")
    if d["kind"] not in SERVICE_KINDS:
        raise ValueError(f"Kind must be one of {SERVICE_KINDS}")
    for k in ("parts_cost", "labour_cost", "reimbursed", "downtime_days", "odometer_km"):
        d[k] = _money(d.get(k), k.replace("_", " ").capitalize())
    amount = _money(d.get("amount"), "Amount")
    if amount is None:
        amount = (d["parts_cost"] or 0) + (d["labour_cost"] or 0)
    if d["parts_cost"] is not None and d["labour_cost"] is not None and abs(d["parts_cost"] + d["labour_cost"] - amount) > 0.01:
        raise ValueError("Parts + labour does not match the amount paid")
    if (d["reimbursed"] or 0) > amount + 0.01:
        raise ValueError("Reimbursed is more than the amount paid")
    d["amount"] = amount
    d["under_warranty"] = int(bool(d.get("under_warranty")))
    sid = _insert("services", SERVICE_COLS, d, path)
    eq, km = get_one(d["equipment_id"], path), d["odometer_km"]
    if km is not None and km > (eq.get("odometer_km") or 0):
        update_equipment(d["equipment_id"], path, odometer_km=km)
    if _clean(d.get("schedule_id")):
        mark_done(d["schedule_id"], d["date"], km, path)
    if plan_ids:
        with connect(path) as c:
            c.executemany("UPDATE service_plans SET done=1, service_id=? WHERE id=?", [(sid, int(p)) for p in plan_ids])
    # the service that was due closes the reminder (unless a new date is given); an extra visit well before it does not
    due = eq.get("next_service_due")
    if next_due:
        update_equipment(d["equipment_id"], path, next_service_due=next_due)
    elif due and d["date"] >= (date.fromisoformat(due) - timedelta(days=14)).isoformat():
        update_equipment(d["equipment_id"], path, next_service_due=None)
    return sid


def update_service(service_id, path=None, **f) -> None:
    d = dict(f)
    if "date" in d:
        d["date"] = _iso(d["date"], "Service date")
    for k in ("parts_cost", "labour_cost", "amount", "reimbursed", "downtime_days", "odometer_km"):
        if k in d:
            d[k] = _money(d[k], k.replace("_", " ").capitalize())
    _update("services", SERVICE_COLS, service_id, d, path)


def get_services(path=None) -> pd.DataFrame:
    return _df("SELECT s.*, e.name AS equipment, e.category FROM services s JOIN equipment e ON e.id=s.equipment_id "
               "ORDER BY s.date DESC, s.id DESC", path=path)


def get_service(service_id, path=None) -> dict | None:
    with connect(path) as c:
        r = c.execute("SELECT * FROM services WHERE id=?", (int(service_id),)).fetchone()
    return dict(r) if r else None


def delete_service(service_id, path=None) -> None:
    with connect(path) as c:
        c.execute("UPDATE service_plans SET done=0, service_id=NULL WHERE service_id=?", (int(service_id),))
    for a in get_attachments(None, path, service_id=service_id).to_dict("records"):
        delete_attachment(a["id"], path)
    with connect(path) as c:
        c.execute("DELETE FROM services WHERE id=?", (int(service_id),))


# ---------- plans for the next service (a list that grows until the service happens) ----------
def add_plan(equipment_id, item, when=None, path=None) -> int:
    if not get_one(equipment_id, path):
        raise ValueError("Pick the equipment")
    item = " ".join(str(item or "").split())
    if not item:
        raise ValueError("Write what you want done at the next service")
    with connect(path) as c:
        dup = c.execute("SELECT 1 FROM service_plans WHERE equipment_id=? AND done=0 AND lower(item)=lower(?)",
                        (int(equipment_id), item)).fetchone()
        if dup:
            raise ValueError("That is already on the list")
        return c.execute("INSERT INTO service_plans(equipment_id,item,added) VALUES (?,?,?)",
                         (int(equipment_id), item, _iso(when or date.today(), "Date"))).lastrowid


def get_plans(path=None, equipment_id=None, open_only=False) -> pd.DataFrame:
    sql, params = ("SELECT p.*, e.name AS equipment FROM service_plans p JOIN equipment e ON e.id=p.equipment_id "
                   "WHERE 1=1"), []
    if equipment_id is not None:
        sql += " AND p.equipment_id=?"
        params.append(int(equipment_id))
    if open_only:
        sql += " AND p.done=0"
    return _df(sql + " ORDER BY p.added, p.id", params, path)


def delete_plan(plan_id, path=None) -> None:
    with connect(path) as c:
        c.execute("DELETE FROM service_plans WHERE id=?", (int(plan_id),))


def set_next_service(equipment_id, when, path=None) -> None:
    """Set (or with None, clear) the date the next service is due."""
    update_equipment(equipment_id, path, next_service_due=when)


# ---------- maintenance schedules ----------
def add_schedule(path=None, **f) -> int:
    d = dict(f)
    if not get_one(d.get("equipment_id") or -1, path):
        raise ValueError("Pick the equipment")
    if not _clean(d.get("task")):
        raise ValueError("Task is required")
    if d.get("kind", "Maintenance") not in SCHEDULE_KINDS:
        raise ValueError(f"Kind must be one of {SCHEDULE_KINDS}")
    for k in ("interval_months", "interval_km", "last_done_km", "est_cost"):
        d[k] = _money(d.get(k), k.replace("_", " ").capitalize())
    if not d["interval_months"] and not d["interval_km"]:
        raise ValueError("Give a repeat interval in months, in km, or both")
    d["last_done"] = _iso(d.get("last_done"), "Last done")
    d.setdefault("active", 1)
    return _insert("schedules", SCHEDULE_COLS, d, path)


def update_schedule(schedule_id, path=None, **f) -> None:
    d = dict(f)
    if "last_done" in d:
        d["last_done"] = _iso(d["last_done"], "Last done")
    _update("schedules", SCHEDULE_COLS, schedule_id, d, path)


def mark_done(schedule_id, when, km=None, path=None) -> None:
    update_schedule(schedule_id, path, last_done=when, last_done_km=km)


def get_schedules(path=None) -> pd.DataFrame:
    return _df("SELECT s.*, e.name AS equipment FROM schedules s JOIN equipment e ON e.id=s.equipment_id "
               "ORDER BY e.name COLLATE NOCASE, s.task", path=path)


def delete_schedule(schedule_id, path=None) -> None:
    with connect(path) as c:
        c.execute("UPDATE services SET schedule_id=NULL WHERE schedule_id=?", (int(schedule_id),))
        c.execute("DELETE FROM schedules WHERE id=?", (int(schedule_id),))


# ---------- AMC ----------
def add_amc(path=None, **f) -> int:
    d = dict(f)
    if not get_one(d.get("equipment_id") or -1, path):
        raise ValueError("Pick the equipment")
    d["start_date"], d["end_date"] = _iso(d.get("start_date"), "Start date"), _iso(d.get("end_date"), "End date")
    if not d["start_date"] or not d["end_date"]:
        raise ValueError("Start and end dates are required")
    if d["end_date"] <= d["start_date"]:
        raise ValueError("The contract must end after it starts")
    d["cost"] = _money(d.get("cost"), "Cost")
    if d["cost"] is None:
        raise ValueError("Cost is required")
    return _insert("amc", AMC_COLS, d, path)


def get_amc(path=None) -> pd.DataFrame:
    return _df("SELECT a.*, e.name AS equipment FROM amc a JOIN equipment e ON e.id=a.equipment_id "
               "ORDER BY a.start_date DESC", path=path)


def delete_amc(amc_id, path=None) -> None:
    with connect(path) as c:
        c.execute("DELETE FROM amc WHERE id=?", (int(amc_id),))


# ---------- reviews ("was it worth it?") ----------
def add_review(equipment_id, rating, worth_it, note="", when=None, path=None) -> None:
    when = _iso(when or date.today(), "Review date")
    if not 1 <= int(rating) <= 5:
        raise ValueError("Rating must be 1 to 5")
    with connect(path) as c:
        c.execute("INSERT INTO reviews(equipment_id,date,rating,worth_it,note) VALUES (?,?,?,?,?)",
                  (int(equipment_id), when, int(rating), worth_it, _clean(note)))
    update_equipment(equipment_id, path, benefit_rating=int(rating), last_review=when)


def get_reviews(path=None) -> pd.DataFrame:
    return _df("SELECT r.*, e.name AS equipment FROM reviews r JOIN equipment e ON e.id=r.equipment_id "
               "ORDER BY r.date DESC, r.id DESC", path=path)


# ---------- wishlist ----------
def _check_wish(d: dict) -> dict:
    d = dict(d)
    if "name" in d and not _clean(d["name"]):
        raise ValueError("Name is required")
    if "target_price" in d:
        d["target_price"] = _money(d["target_price"], "Target price")
    if _clean(d.get("target_month")) and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(d["target_month"])):
        raise ValueError("Target month must look like 2027-03")
    if d.get("priority") not in (None, *PRIORITIES):
        raise ValueError(f"Priority must be one of {PRIORITIES}")
    return d


def add_wish(path=None, **f) -> int:
    d = _check_wish(f)
    if not _clean(d.get("name")):
        raise ValueError("Name is required")
    return _insert("wishlist", WISH_COLS, d, path)


def update_wish(wish_id, path=None, **f) -> None:
    _update("wishlist", WISH_COLS, wish_id, _check_wish(f), path)


def get_wishlist(path=None) -> pd.DataFrame:
    return _df("SELECT * FROM wishlist ORDER BY CASE status WHEN 'Planned' THEN 0 ELSE 1 END, "
               "CASE priority WHEN 'High' THEN 0 WHEN 'Medium' THEN 1 ELSE 2 END, target_month", path=path)


def delete_wish(wish_id, path=None) -> None:
    with connect(path) as c:
        c.execute("DELETE FROM wishlist WHERE id=?", (int(wish_id),))


def buy_wish(wish_id, path=None, **equipment_fields) -> int:
    """Turn a planned purchase into an equipment record. The wish keeps a link to it."""
    with connect(path) as c:
        w = c.execute("SELECT * FROM wishlist WHERE id=?", (int(wish_id),)).fetchone()
    if not w or w["status"] != "Planned":
        raise ValueError("That wishlist item is not planned any more")
    f = {"name": w["name"], "category": w["category"] or "Other", "buy_why": w["reason"], **equipment_fields}
    new_id = add_equipment(path, **f)
    update_wish(wish_id, path, status="Bought", converted_id=new_id)
    if w["replaces_id"]:
        eq = get_one(w["replaces_id"], path)
        if eq and eq["status"] not in GONE:
            update_equipment(w["replaces_id"], path, notes=((eq.get("notes") or "") + f"\nReplaced by {f['name']}").strip())
    return new_id


# ---------- attachments (files live on disk, the database keeps only the name) ----------
def _attach_root(path=None) -> str:
    return ATTACH_DIR or os.path.join(os.path.dirname(path or DB_PATH), "attachments")


def save_attachment(equipment_id, data: bytes, orig_name: str, kind="Other", label="", service_id=None,
                    path=None) -> int:
    if not get_one(equipment_id, path):
        raise ValueError("Unknown equipment")
    ext = os.path.splitext(orig_name or "")[1].lower()
    if ext not in ATTACH_EXT:
        raise ValueError(f"'{ext or orig_name}' is not an allowed file type ({', '.join(sorted(ATTACH_EXT))})")
    if len(data) > MAX_ATTACH_BYTES:
        raise ValueError("File is larger than 25 MB")
    if not data:
        raise ValueError("File is empty")
    if kind not in ATTACH_KINDS:
        kind = "Other"
    folder = os.path.join(_attach_root(path), str(int(equipment_id)))
    os.makedirs(folder, exist_ok=True)
    stored = uuid.uuid4().hex + ext
    with open(os.path.join(folder, stored), "wb") as fh:
        fh.write(data)
    with connect(path) as c:
        cur = c.execute("INSERT INTO attachments(equipment_id,service_id,kind,label,filename,orig_name,size) "
                        "VALUES (?,?,?,?,?,?,?)",
                        (int(equipment_id), service_id, kind, _clean(label), stored,
                         os.path.basename(orig_name), len(data)))
        return cur.lastrowid


def get_attachments(equipment_id=None, path=None, service_id=None) -> pd.DataFrame:
    sql, params = "SELECT * FROM attachments WHERE 1=1", []
    if equipment_id is not None:
        sql += " AND equipment_id=?"
        params.append(int(equipment_id))
    if service_id is not None:
        sql += " AND service_id=?"
        params.append(int(service_id))
    return _df(sql + " ORDER BY added DESC, id DESC", params, path)


def attachment_file(row, path=None) -> str:
    """Absolute path of an attachment (the stored name is never user-controlled, but we still refuse odd names)."""
    name = os.path.basename(str(row["filename"]))
    return os.path.join(_attach_root(path), str(int(row["equipment_id"])), name)


def delete_attachment(attachment_id, path=None) -> None:
    with connect(path) as c:
        r = c.execute("SELECT * FROM attachments WHERE id=?", (int(attachment_id),)).fetchone()
        c.execute("DELETE FROM attachments WHERE id=?", (int(attachment_id),))
    if r:
        try:
            os.remove(attachment_file(dict(r), path))
        except FileNotFoundError:
            pass


# ---------- backups (database snapshot + a mirror of the attached files) ----------
def _stem(path) -> str:
    return os.path.splitext(os.path.basename(path or DB_PATH))[0]


def _mirror_files(path) -> None:
    """Copy attached files that are not yet in the backup mirror. The mirror never deletes, so a file removed
    from the app can still be recovered from it."""
    src, dst = _attach_root(path), os.path.join(BACKUP_DIR, _stem(path) + "-files")
    if not os.path.isdir(src):
        return
    for root, _, files in os.walk(src):
        for f in files:
            target = os.path.join(dst, os.path.relpath(os.path.join(root, f), src))
            if not os.path.exists(target):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(os.path.join(root, f), target)


def _restore_missing_files(path) -> None:
    src, dst = os.path.join(BACKUP_DIR, _stem(path) + "-files"), _attach_root(path)
    if not os.path.isdir(src):
        return
    for root, _, files in os.walk(src):
        for f in files:
            target = os.path.join(dst, os.path.relpath(os.path.join(root, f), src))
            if not os.path.exists(target):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(os.path.join(root, f), target)


def backup(path: str | None = None, keep: int = 30) -> str:
    path = path or DB_PATH
    dest_dir = os.path.join(BACKUP_DIR, _stem(path))
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3] + ".db")
    src, dst = sqlite3.connect(path), sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    for old in sorted(os.listdir(dest_dir))[:-keep]:
        os.remove(os.path.join(dest_dir, old))
    _mirror_files(path)
    return dest


def backup_if_stale(path: str | None = None, hours: int = 20) -> str | None:
    path = path or DB_PATH
    if not os.path.exists(path):
        return None
    d = os.path.join(BACKUP_DIR, _stem(path))
    if os.path.isdir(d) and os.listdir(d):
        newest = os.path.getmtime(os.path.join(d, sorted(os.listdir(d))[-1]))
        if datetime.now().timestamp() - newest < hours * 3600:
            _mirror_files(path)
            return None
    return backup(path)


def list_backups(path: str | None = None) -> list[dict]:
    d = os.path.join(BACKUP_DIR, _stem(path))
    out = []
    for name in sorted(os.listdir(d), reverse=True) if os.path.isdir(d) else []:
        if not name.endswith(".db"):
            continue
        try:
            taken = datetime.strptime(name[:15], "%Y%m%d-%H%M%S")
        except ValueError:
            continue
        full = os.path.join(d, name)
        out.append({"file": full, "taken": taken, "size": os.path.getsize(full)})
    return out


def restore(backup_file: str, path: str | None = None) -> str:
    """Replace the live database with a snapshot. The current data is snapshotted first (returned). Attached files
    that the snapshot refers to and that are missing on disk are brought back from the backup mirror."""
    path = path or DB_PATH
    check = sqlite3.connect(backup_file)
    try:
        ok = check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        check.close()
    if not ok:
        raise ValueError("That backup file is damaged, so nothing was restored.")
    keep = shutil.copyfile(backup_file, os.path.join(tempfile.mkdtemp(), "restore.db"))
    try:
        safety = backup(path)
        src, dst = sqlite3.connect(keep), sqlite3.connect(path)
        try:
            src.backup(dst)
        finally:
            src.close()
            dst.close()
    finally:
        shutil.rmtree(os.path.dirname(keep), ignore_errors=True)
    init_db(path)
    _restore_missing_files(path)
    return safety
