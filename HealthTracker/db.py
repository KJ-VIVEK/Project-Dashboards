"""SQLite data layer for the Health Tracker: one database file per person, no network (see garmin_sync for the
one optional exception).

Two halves:
  * personal log  - one row per day (`daily_log`) plus a tick-list of supplements/medicines (`item_log`)
  * lab results   - parameters with a *range history*, reports (one per test date) and their results
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime

import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("HEALTH_DATA_DIR", os.path.join(BASE_DIR, "data"))
BACKUP_DIR = os.environ.get("HEALTH_BACKUP_DIR", os.path.join(BASE_DIR, "backups"))
LEGACY_DB = "health.db"   # the single-user file from before multi-user support

# The signed-in user's database file. Thread-local, NOT global: Streamlit runs every browser session in its own
# thread and app.py calls set_active() at the top of each run, so sessions can never see each other's data.
_local = threading.local()


def get_active() -> str | None:
    return getattr(_local, "path", None)


def set_active(path: str | None) -> None:
    _local.path = path


# A range with this start date applies to every result older than the next range's start.
EPOCH = "1900-01-01"

# ---------- the daily-log columns (single source of truth: schema, form, editor and CSV all read this) ----------
# key -> (label, unit, min, max, step, kind)       kind: "float" | "int"
NUMERIC_FIELDS: dict[str, tuple] = {
    "weight_kg":      ("Weight", "kg", 20.0, 300.0, 0.1, "float"),
    "waist_cm":       ("Waist", "cm", 30.0, 250.0, 0.5, "float"),
    "hip_cm":         ("Hip", "cm", 30.0, 250.0, 0.5, "float"),
    "neck_cm":        ("Neck", "cm", 15.0, 90.0, 0.5, "float"),
    "body_fat_pct":   ("Body fat", "%", 2.0, 70.0, 0.1, "float"),
    "muscle_mass_kg": ("Muscle mass", "kg", 10.0, 150.0, 0.1, "float"),
    "visceral_fat":   ("Visceral fat", "level", 1.0, 60.0, 1.0, "float"),
    "bp_sys":         ("BP systolic", "mmHg", 60, 260, 1, "int"),
    "bp_dia":         ("BP diastolic", "mmHg", 30, 160, 1, "int"),
    "resting_hr":     ("Resting heart rate", "bpm", 25, 220, 1, "int"),
    "spo2":           ("SpO2", "%", 50, 100, 1, "int"),
    "temp_c":         ("Body temperature", "°C", 30.0, 45.0, 0.1, "float"),
    "fasting_glucose": ("Fasting glucose (home)", "mg/dL", 20, 700, 1, "int"),
    "water_l":        ("Water", "L", 0.0, 15.0, 0.25, "float"),
    "tea_coffee":     ("Tea / coffee", "cups", 0, 30, 1, "int"),
    "sugary_drinks":  ("Sugary drinks", "glasses", 0, 30, 1, "int"),
    "fruit_veg":      ("Fruit & vegetables", "servings", 0, 30, 1, "int"),
    "alcohol_units":  ("Alcohol", "units", 0.0, 60.0, 0.5, "float"),
    "smoking":        ("Cigarettes / tobacco", "count", 0, 100, 1, "int"),
    "sleep_hours":    ("Sleep", "h", 0.0, 24.0, 0.25, "float"),
    "sleep_quality":  ("Sleep quality", "1-5", 1, 5, 1, "int"),
    "exercise_min":   ("Exercise", "min", 0, 600, 5, "int"),
    "steps":          ("Steps", "steps", 0, 100000, 500, "int"),
    "sun_min":        ("Sun exposure", "min", 0, 600, 5, "int"),
    "stress":         ("Stress", "1-5", 1, 5, 1, "int"),
    "mood":           ("Mood", "1-5", 1, 5, 1, "int"),
    # device metrics (imported from Garmin; also editable in the corrections table)
    "hr_avg":         ("Average heart rate", "bpm", 25, 220, 1, "int"),
    "hr_max":         ("Max heart rate", "bpm", 25, 260, 1, "int"),
    "hr_min":         ("Min heart rate", "bpm", 20, 220, 1, "int"),
    "stress_avg":     ("Stress, Garmin average", "0-100", 0, 100, 1, "int"),
    "hrv_ms":         ("HRV, overnight average", "ms", 5, 400, 1, "int"),
    "fitness_age":    ("Fitness age", "years", 10, 100, 1, "int"),
    "stress_max":     ("Stress, Garmin max", "0-100", 0, 100, 1, "int"),
    "distance_km":    ("Distance", "km", 0.0, 300.0, 0.1, "float"),
    "floors":         ("Floors climbed", "floors", 0, 500, 1, "int"),
    "calories_total": ("Calories, total", "kcal", 0, 15000, 1, "int"),
    "calories_active": ("Calories, active", "kcal", 0, 10000, 1, "int"),
    "intensity_moderate_min": ("Moderate intensity", "min", 0, 1440, 1, "int"),
    "intensity_vigorous_min": ("Vigorous intensity", "min", 0, 1440, 1, "int"),
    "body_battery_max": ("Body Battery, high", "0-100", 0, 100, 1, "int"),
    "body_battery_min": ("Body Battery, low", "0-100", 0, 100, 1, "int"),
    "vo2max":         ("VO2 max", "mL/kg/min", 10.0, 100.0, 0.1, "float"),
    "respiration_avg": ("Respiration, average", "breaths/min", 4.0, 60.0, 0.1, "float"),
    "sleep_deep_min": ("Deep sleep", "min", 0, 1440, 1, "int"),
    "sleep_light_min": ("Light sleep", "min", 0, 1440, 1, "int"),
    "sleep_rem_min":  ("REM sleep", "min", 0, 1440, 1, "int"),
    "sleep_awake_min": ("Awake during sleep", "min", 0, 1440, 1, "int"),
    # energy through the day (1 = flat, 5 = great), naps
    "energy_am":      ("Energy, morning", "1-5", 1, 5, 1, "int"),
    "energy_pm":      ("Energy, afternoon", "1-5", 1, 5, 1, "int"),
    "energy_eve":     ("Energy, evening", "1-5", 1, 5, 1, "int"),
    "nap_min":        ("Nap", "min", 0, 300, 5, "int"),
}
TEXT_FIELDS = ["breakfast", "lunch", "snack", "dinner", "diet_tags", "bedtime", "wake_time",
               "exercise_type", "symptoms", "notes", "last_caffeine"]
FLAG_FIELDS = ["outside_food", "snoring"]            # 0 / 1 / NULL
DAILY_COLUMNS = list(NUMERIC_FIELDS) + TEXT_FIELDS + FLAG_FIELDS

DIET_TAGS = ["Vegetarian", "Non-veg", "Fried", "Sweets", "Outside food", "Junk", "Home-cooked",
             "Fasting", "High protein", "Skipped a meal"]
ITEM_KINDS = ("supplement", "medicine")

COMMON_PANEL = [  # name, group, unit - ranges are deliberately NOT preset: they come from your lab's report
    ("Fasting glucose", "Diabetes", "mg/dL"), ("Post-prandial glucose", "Diabetes", "mg/dL"),
    ("HbA1c", "Diabetes", "%"), ("Fasting insulin", "Diabetes", "uIU/mL"),
    ("Total cholesterol", "Lipids", "mg/dL"), ("LDL", "Lipids", "mg/dL"), ("HDL", "Lipids", "mg/dL"),
    ("Triglycerides", "Lipids", "mg/dL"), ("VLDL", "Lipids", "mg/dL"), ("Non-HDL cholesterol", "Lipids", "mg/dL"),
    ("Lipoprotein(a)", "Lipids", "mg/dL"),
    ("ALT (SGPT)", "Liver", "U/L"), ("AST (SGOT)", "Liver", "U/L"), ("ALP", "Liver", "U/L"),
    ("GGT", "Liver", "U/L"), ("Bilirubin total", "Liver", "mg/dL"), ("Albumin", "Liver", "g/dL"),
    ("Creatinine", "Kidney", "mg/dL"), ("Urea", "Kidney", "mg/dL"), ("eGFR", "Kidney", "mL/min/1.73m2"),
    ("Uric acid", "Kidney", "mg/dL"), ("Urine albumin/creatinine ratio", "Kidney", "mg/g"),
    ("TSH", "Thyroid", "uIU/mL"), ("T3", "Thyroid", "ng/dL"), ("T4", "Thyroid", "ug/dL"),
    ("Haemoglobin", "Blood count", "g/dL"), ("WBC", "Blood count", "/uL"), ("Platelets", "Blood count", "/uL"),
    ("RBC", "Blood count", "million/uL"), ("MCV", "Blood count", "fL"), ("ESR", "Blood count", "mm/hr"),
    ("Vitamin D (25-OH)", "Vitamins & minerals", "ng/mL"), ("Vitamin B12", "Vitamins & minerals", "pg/mL"),
    ("Ferritin", "Vitamins & minerals", "ng/mL"), ("Iron", "Vitamins & minerals", "ug/dL"),
    ("Calcium", "Vitamins & minerals", "mg/dL"),
    ("hs-CRP", "Inflammation & heart", "mg/L"), ("Homocysteine", "Inflammation & heart", "umol/L"),
    ("Testosterone total", "Hormones & screening", "ng/dL"), ("PSA", "Hormones & screening", "ng/mL"),
]

_daily_ddl = ",\n    ".join(
    [f"{k} {'INTEGER' if v[5] == 'int' else 'REAL'}" for k, v in NUMERIC_FIELDS.items()]
    + [f"{k} TEXT" for k in TEXT_FIELDS] + [f"{k} INTEGER" for k in FLAG_FIELDS])

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS daily_log (
    date TEXT PRIMARY KEY,
    {_daily_ddl},
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS secrets (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS garmin_intraday (
    date TEXT NOT NULL,
    metric TEXT NOT NULL,
    ts INTEGER NOT NULL,          -- local wall-clock time as epoch milliseconds (Garmin's "local" convention)
    value REAL NOT NULL,
    PRIMARY KEY (date, metric, ts)
);
CREATE TABLE IF NOT EXISTS garmin_fields (
    date TEXT NOT NULL,
    field TEXT NOT NULL,
    PRIMARY KEY (date, field)
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    dose TEXT DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'supplement' CHECK (kind IN ('supplement','medicine')),
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS item_log (
    date TEXT NOT NULL,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    PRIMARY KEY (date, item_id)
);
CREATE TABLE IF NOT EXISTS lab_parameters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    grp TEXT NOT NULL DEFAULT 'Other',
    unit TEXT DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS lab_ranges (
    parameter_id INTEGER NOT NULL REFERENCES lab_parameters(id) ON DELETE CASCADE,
    effective_from TEXT NOT NULL,
    low REAL,
    high REAL,
    PRIMARY KEY (parameter_id, effective_from)
);
CREATE TABLE IF NOT EXISTS lab_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    test_date TEXT NOT NULL UNIQUE,
    lab TEXT DEFAULT '',
    fasting INTEGER,
    notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS lab_results (
    report_id INTEGER NOT NULL REFERENCES lab_reports(id) ON DELETE CASCADE,
    parameter_id INTEGER NOT NULL REFERENCES lab_parameters(id) ON DELETE CASCADE,
    value REAL NOT NULL,
    PRIMARY KEY (report_id, parameter_id)
);
CREATE TABLE IF NOT EXISTS goals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    metric TEXT NOT NULL UNIQUE,           -- a daily-log column, or 'trk_<tracker id>'
    direction TEXT NOT NULL CHECK (direction IN ('at_least','at_most')),
    target REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS trackers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    kind TEXT NOT NULL DEFAULT 'yesno' CHECK (kind IN ('yesno','number')),
    unit TEXT DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS tracker_log (
    date TEXT NOT NULL,
    tracker_id INTEGER NOT NULL REFERENCES trackers(id) ON DELETE CASCADE,
    value REAL NOT NULL,
    PRIMARY KEY (date, tracker_id)
);
CREATE TABLE IF NOT EXISTS experiments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    metric TEXT NOT NULL,
    change TEXT DEFAULT '',
    start_date TEXT NOT NULL,
    days INTEGER NOT NULL DEFAULT 14,
    stopped_on TEXT
);
CREATE TABLE IF NOT EXISTS reflections (
    week_start TEXT PRIMARY KEY,
    win TEXT DEFAULT '',
    change TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS checkups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    every_months INTEGER NOT NULL,
    last_done TEXT,
    lab_name TEXT DEFAULT '',              -- if set, the newest lab result with this name counts as 'done'
    note TEXT DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
"""


@contextmanager
def connect(path: str | None = None):
    p = path or get_active()
    if p is None:
        raise RuntimeError("No active user: call db.set_active(path) first")
    conn = sqlite3.connect(p, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _migrate(c) -> None:
    """Databases made by an older version lack the newer daily-log columns: add them (data is untouched)."""
    have = {r["name"] for r in c.execute("PRAGMA table_info(daily_log)")}
    for col in DAILY_COLUMNS:
        if col not in have:
            kind = NUMERIC_FIELDS[col][5] if col in NUMERIC_FIELDS else ("int" if col in FLAG_FIELDS else "text")
            sql_type = {"float": "REAL", "text": "TEXT"}.get(kind, "INTEGER")
            c.execute(f"ALTER TABLE daily_log ADD COLUMN {col} {sql_type}")


def init(path: str | None = None) -> str:
    """Create the database (and its folder) if missing. Returns the path."""
    p = path or get_active()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with connect(p) as c:
        c.executescript(SCHEMA)
        _migrate(c)
    with contextlib.suppress(OSError):     # the file can hold an API key: owner-only (best effort, e.g. not on FAT)
        os.chmod(p, 0o600)
        os.chmod(os.path.dirname(p), 0o700)
    return p


def _clean(v):
    """NaN / '' / whitespace -> None, numpy scalars -> python."""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        return v or None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return v.item() if hasattr(v, "item") else v


# ---------- users (one SQLite file per user, named by a SHA-256 of the name) ----------
def user_path(name: str) -> str:
    """data/<first 12 hex of sha256(lower-cased name)>.db - the same scheme as the Expense Tracker."""
    h = hashlib.sha256(name.strip().lower().encode()).hexdigest()[:12]
    return os.path.join(DATA_DIR, f"{h}.db")


def _hash_pin(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 100_000).hex()


def legacy_path() -> str | None:
    p = os.path.join(DATA_DIR, LEGACY_DB)
    return p if os.path.exists(p) else None


def create_user(name: str, pin: str = "", adopt_legacy: bool = False) -> str:
    """Create a user's database. adopt_legacy moves the old single-user data/health.db into it."""
    name = " ".join(name.split())
    if not name:
        raise ValueError("Name required")
    os.makedirs(DATA_DIR, exist_ok=True)
    path = user_path(name)
    if os.path.exists(path):
        raise ValueError(f"User '{name}' already exists")
    old = legacy_path()
    if adopt_legacy and old:
        os.replace(old, path)
    init(path)
    set_meta("name", name, path)
    set_pin(path, pin)
    return path


def set_pin(path: str, pin: str) -> None:
    """Set the PIN (stored only as a salted PBKDF2-SHA256 hash). An empty PIN removes the lock."""
    if pin:
        salt = secrets.token_hex(16)
        set_meta("pin_salt", salt, path)
        set_meta("pin_hash", _hash_pin(pin, salt), path)
    else:
        set_meta("pin_salt", None, path)
        set_meta("pin_hash", None, path)


def list_users() -> list[dict]:
    out = []
    if os.path.isdir(DATA_DIR):
        for f in sorted(os.listdir(DATA_DIR)):
            if f.endswith(".db") and f != LEGACY_DB:
                p = os.path.join(DATA_DIR, f)
                try:
                    out.append({"name": get_meta("name", f[:-3], p), "path": p,
                                "locked": get_meta("pin_hash", None, p) is not None})
                except sqlite3.Error:
                    pass
    return sorted(out, key=lambda u: u["name"].casefold())


def verify_pin(path: str, pin: str) -> bool:
    h = get_meta("pin_hash", None, path)
    if h is None:
        return True
    return secrets.compare_digest(h, _hash_pin(pin, get_meta("pin_salt", "", path)))


def delete_user(path: str) -> None:
    """Remove a user's database. A final backup is kept in backups/ in case it was a mistake."""
    if os.path.exists(path):
        backup(path, reason="before-user-delete")
        os.remove(path)


# ---------- Garmin (optional, one personal account only) ----------
def garmin_owner() -> dict | None:
    """The one person Garmin sync is switched on for, if any."""
    return next((u for u in list_users() if get_meta("garmin_enabled", None, u["path"]) == "1"), None)


def garmin_enabled(path: str | None = None) -> bool:
    return get_meta("garmin_enabled", None, path) == "1"


def set_garmin_enabled(path: str, on: bool) -> None:
    """Switch Garmin sync on for ONE person, or off (which also deletes the saved API key and access token)."""
    if on:
        owner = garmin_owner()
        if owner and owner["path"] != path:
            raise ValueError(f"Garmin sync is already switched on for {owner['name']}. It is limited to one account.")
        set_meta("garmin_enabled", "1", path)
    else:
        set_meta("garmin_enabled", None, path)
        for name in GARMIN_SECRETS:
            delete_secret(name, path)


# ---------- secrets (API keys). Stored in the person's own database; never copied to backups or downloads ----------
GARMIN_SECRETS = ("garmin_api_key", "garmin_access_token")


def set_secret(name: str, value: str, path=None) -> None:
    value = (value or "").strip()
    if not value:
        raise ValueError("Empty secret")
    with connect(path) as c:
        c.execute("INSERT INTO secrets(name,value,updated_at) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET "
                  "value=excluded.value, updated_at=excluded.updated_at",
                  (name, value, datetime.now().isoformat(timespec="seconds")))


def get_secret(name: str, path=None) -> str | None:
    with connect(path) as c:
        r = c.execute("SELECT value FROM secrets WHERE name=?", (name,)).fetchone()
    return r["value"] if r else None


def delete_secret(name: str, path=None) -> None:
    with connect(path) as c:
        c.execute("DELETE FROM secrets WHERE name=?", (name,))


def secret_hint(name: str, path=None) -> str | None:
    """'...9d4a' - enough to recognise which key is saved, never enough to use it."""
    v = get_secret(name, path)
    return None if v is None else "..." + v[-4:]


def _strip_secrets(db_file: str) -> None:
    """Remove every secret from a COPY of a database (backups and downloads must never carry keys).
    Errors are NOT swallowed: a copy that might still hold a key must not be kept."""
    conn = sqlite3.connect(db_file)
    try:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='secrets'").fetchone():
            conn.execute("DELETE FROM secrets")
            conn.commit()
        conn.execute("VACUUM")             # so the key does not linger in free pages of the copy
    finally:
        conn.close()


# ---------- profile ----------
def get_meta(key: str, default=None, path=None):
    with connect(path) as c:
        r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_meta(key: str, value, path=None) -> None:
    with connect(path) as c:
        if value in (None, ""):
            c.execute("DELETE FROM meta WHERE key=?", (key,))
        else:
            c.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, str(value)))


def get_profile(path=None) -> dict:
    h = get_meta("height_cm", None, path)
    return {"name": get_meta("name", "", path), "dob": get_meta("dob", "", path),
            "height_cm": float(h) if h else None}


# ---------- daily log ----------
def save_daily(day: str, values: dict, taken_items=(), path=None) -> int:
    """Merge one form submission into the day's row. Returns how many fields were written.

    Blank fields are ignored, so you can log in pieces (sleep in the morning, meals through the day) and a later
    submit never wipes something already stored. To correct or clear a value use `update_daily`.
    """
    clean = {k: _clean(v) for k, v in values.items() if k in DAILY_COLUMNS}
    clean = {k: v for k, v in clean.items() if v is not None}
    taken = [int(i) for i in taken_items]
    if not clean and not taken:
        return 0                                      # nothing to write: do not create an empty "logged" day
    now = datetime.now().isoformat(timespec="seconds")
    with connect(path) as c:
        c.execute("INSERT OR IGNORE INTO daily_log(date) VALUES(?)", (day,))
        if clean:
            sets = ", ".join(f"{k}=?" for k in clean)
            c.execute(f"UPDATE daily_log SET {sets}, updated_at=? WHERE date=?", (*clean.values(), now, day))
            _unmark_garmin(c, day, clean)             # a value you typed is yours, not Garmin's
        for item_id in taken:
            c.execute("INSERT OR IGNORE INTO item_log(date,item_id) VALUES(?,?)", (day, item_id))
        c.execute("UPDATE daily_log SET updated_at=? WHERE date=?", (now, day))
    return len(clean) + len(taken)


def update_daily(day: str, changes: dict, path=None) -> None:
    """Overwrite exact values for one day (None clears a field). Used by the table editor."""
    changes = {k: _clean(v) for k, v in changes.items() if k in DAILY_COLUMNS}
    if not changes:
        return
    sets = ", ".join(f"{k}=?" for k in changes)
    with connect(path) as c:
        c.execute(f"UPDATE daily_log SET {sets}, updated_at=? WHERE date=?",
                  (*changes.values(), datetime.now().isoformat(timespec="seconds"), day))
        _unmark_garmin(c, day, changes)


def delete_days(days, path=None) -> None:
    days = list(days)
    if not days:
        return
    backup(path, reason="before-delete")
    with connect(path) as c:
        for d in days:
            c.execute("DELETE FROM daily_log WHERE date=?", (d,))
            c.execute("DELETE FROM item_log WHERE date=?", (d,))
            c.execute("DELETE FROM garmin_fields WHERE date=?", (d,))
            c.execute("DELETE FROM garmin_intraday WHERE date=?", (d,))
            c.execute("DELETE FROM tracker_log WHERE date=?", (d,))


def _unmark_garmin(c, day: str, fields) -> None:
    c.executemany("DELETE FROM garmin_fields WHERE date=? AND field=?", [(day, k) for k in fields])


def save_garmin_day(day: str, values: dict, overwrite_manual: bool = False, path=None) -> list[str]:
    """Write Garmin-imported values into a day. Returns the fields written.

    A field is written when it is empty, or when an earlier Garmin import put it there (so today's step count can
    keep growing). A value you typed yourself is never replaced unless `overwrite_manual` is set.
    """
    clean = {k: v for k, v in ((k, _clean(v)) for k, v in values.items() if k in DAILY_COLUMNS) if v is not None}
    if not clean:
        return []
    with connect(path) as c:
        row = c.execute("SELECT * FROM daily_log WHERE date=?", (day,)).fetchone()
        ours = {r["field"] for r in c.execute("SELECT field FROM garmin_fields WHERE date=?", (day,))}
        todo = {k: v for k, v in clean.items()
                if overwrite_manual or row is None or row[k] is None or k in ours}
        if not todo:
            return []
        c.execute("INSERT OR IGNORE INTO daily_log(date) VALUES(?)", (day,))
        sets = ", ".join(f"{k}=?" for k in todo)
        c.execute(f"UPDATE daily_log SET {sets}, updated_at=? WHERE date=?",
                  (*todo.values(), datetime.now().isoformat(timespec="seconds"), day))
        c.executemany("INSERT OR IGNORE INTO garmin_fields(date,field) VALUES(?,?)", [(day, k) for k in todo])
    return list(todo)


def save_intraday(day: str, metric: str, rows, path=None) -> int:
    """Replace one day's time series for a metric. rows = [(ts_local_ms, value), ...]. Returns rows stored."""
    clean = [(int(t), float(v)) for t, v in rows if t is not None and v is not None]
    with connect(path) as c:
        c.execute("DELETE FROM garmin_intraday WHERE date=? AND metric=?", (day, metric))
        c.executemany("INSERT OR REPLACE INTO garmin_intraday(date,metric,ts,value) VALUES(?,?,?,?)",
                      [(day, metric, t, v) for t, v in clean])
    return len(clean)


def intraday_df(day: str, metric: str, path=None) -> pd.DataFrame:
    with connect(path) as c:
        df = pd.read_sql_query("SELECT ts, value FROM garmin_intraday WHERE date=? AND metric=? ORDER BY ts",
                               c, params=(day, metric))
    df["time"] = pd.to_datetime(df["ts"], unit="ms")          # the local wall-clock time of day
    return df


def intraday_days(metric: str, path=None) -> list[str]:
    with connect(path) as c:
        return [r["date"] for r in c.execute(
            "SELECT DISTINCT date FROM garmin_intraday WHERE metric=? ORDER BY date DESC", (metric,))]


def garmin_latest_day(path=None) -> str | None:
    """The newest day that already holds a value imported from Garmin (None if there is none)."""
    with connect(path) as c:
        return c.execute("SELECT MAX(date) AS d FROM garmin_fields").fetchone()["d"]


def garmin_pairs(path=None) -> set[tuple[str, str]]:
    """Every (day, field) whose value came from Garmin rather than from you."""
    with connect(path) as c:
        return {(r["date"], r["field"]) for r in c.execute("SELECT date, field FROM garmin_fields")}


def garmin_fields_for(day: str, path=None) -> list[str]:
    with connect(path) as c:
        return [r["field"] for r in c.execute("SELECT field FROM garmin_fields WHERE date=? ORDER BY field", (day,))]


def daily_df(path=None) -> pd.DataFrame:
    """Every daily row, oldest first, with `date` as datetime64."""
    with connect(path) as c:
        df = pd.read_sql_query("SELECT * FROM daily_log ORDER BY date", c)
    df["date"] = pd.to_datetime(df["date"])
    return df


def item_log_df(path=None) -> pd.DataFrame:
    with connect(path) as c:
        df = pd.read_sql_query(
            "SELECT l.date, i.id AS item_id, i.name, i.kind FROM item_log l JOIN items i ON i.id=l.item_id "
            "ORDER BY l.date", c)
    df["date"] = pd.to_datetime(df["date"])
    return df


def day_row(day: str, path=None) -> dict | None:
    with connect(path) as c:
        r = c.execute("SELECT * FROM daily_log WHERE date=?", (day,)).fetchone()
        if r is None:
            return None
        row = dict(r)
        row["items_taken"] = [x["item_id"] for x in c.execute("SELECT item_id FROM item_log WHERE date=?", (day,))]
        row["trackers_logged"] = [x["tracker_id"] for x in c.execute(
            "SELECT tracker_id FROM tracker_log WHERE date=?", (day,))]
    return row


# ---------- supplements & medicines ----------
def add_item(name: str, dose: str = "", kind: str = "supplement", path=None) -> bool:
    name = " ".join((name or "").split())
    if not name or kind not in ITEM_KINDS:
        return False
    with connect(path) as c:
        try:
            c.execute("INSERT INTO items(name,dose,kind) VALUES(?,?,?)", (name, (dose or "").strip(), kind))
        except sqlite3.IntegrityError:
            return False
    return True


def items_df(active_only=False, path=None) -> pd.DataFrame:
    with connect(path) as c:
        return pd.read_sql_query(
            f"SELECT id, name, dose, kind, active FROM items {'WHERE active=1' if active_only else ''} "
            "ORDER BY kind DESC, name", c)


def update_item(item_id: int, name: str, dose: str, active: bool, path=None) -> bool:
    """Save an edit. False if the new name is empty or already used by another item (nothing is changed)."""
    name = " ".join(str(name).split())
    if not name:
        return False
    with connect(path) as c:
        try:
            c.execute("UPDATE items SET name=?, dose=?, active=? WHERE id=?",
                      (name, (dose or "").strip(), int(bool(active)), int(item_id)))
        except sqlite3.IntegrityError:
            return False
    return True


# ---------- lab parameters & ranges ----------
def add_parameter(name: str, grp: str = "Other", unit: str = "", low=None, high=None, path=None) -> int | None:
    name = " ".join((name or "").split())
    if not name:
        return None
    with connect(path) as c:
        try:
            cur = c.execute("INSERT INTO lab_parameters(name,grp,unit) VALUES(?,?,?)",
                            (name, " ".join((grp or "Other").split()) or "Other", (unit or "").strip()))
        except sqlite3.IntegrityError:
            return None
        pid = cur.lastrowid
        if _clean(low) is not None or _clean(high) is not None:
            c.execute("INSERT INTO lab_ranges(parameter_id,effective_from,low,high) VALUES(?,?,?,?)",
                      (pid, EPOCH, _clean(low), _clean(high)))
    return pid


def load_common_panel(path=None) -> int:
    """Add the standard parameters that are missing (names/units only). Returns how many were added."""
    return sum(add_parameter(n, g, u, path=path) is not None for n, g, u in COMMON_PANEL)


def update_parameter(pid: int, name: str, grp: str, unit: str, active: bool, path=None) -> bool:
    """Save an edit. False if the new name is empty or already used by another parameter (nothing is changed)."""
    name = " ".join(str(name).split())
    if not name:
        return False
    with connect(path) as c:
        try:
            c.execute("UPDATE lab_parameters SET name=?, grp=?, unit=?, active=? WHERE id=?",
                      (name, " ".join(str(grp or "Other").split()) or "Other", (unit or "").strip(),
                       int(bool(active)), int(pid)))
        except sqlite3.IntegrityError:
            return False
    return True


def set_range(pid: int, low, high, effective_from: str | None = None, keep_history: bool = True, path=None) -> None:
    """Set a parameter's reference range.

    keep_history=True  -> add a new range that applies from `effective_from` on; older results keep the old range.
    keep_history=False -> correct the current range in place (a typo, say); nothing is added to the history.
    The very first range is always stored from EPOCH so that it covers every result already entered. A new range
    cannot start before the current one (it would never become the current range), so an earlier date is moved to
    the current range's start.
    """
    pid, low, high = int(pid), _clean(low), _clean(high)
    with connect(path) as c:
        latest = c.execute("SELECT effective_from FROM lab_ranges WHERE parameter_id=? "
                           "ORDER BY effective_from DESC LIMIT 1", (pid,)).fetchone()
        if latest is None:
            start = EPOCH
        elif keep_history:
            start = max(effective_from or date.today().isoformat(), latest["effective_from"])
        else:
            start = latest["effective_from"]
        if low is None and high is None:
            c.execute("DELETE FROM lab_ranges WHERE parameter_id=? AND effective_from=?", (pid, start))
            return
        c.execute("INSERT INTO lab_ranges(parameter_id,effective_from,low,high) VALUES(?,?,?,?) "
                  "ON CONFLICT(parameter_id,effective_from) DO UPDATE SET low=excluded.low, high=excluded.high",
                  (pid, start, low, high))


def parameters_df(active_only=False, path=None) -> pd.DataFrame:
    """One row per parameter with its *current* range (the newest one)."""
    sql = """
    SELECT p.id, p.grp, p.name, p.unit, p.active, r.low, r.high, r.effective_from AS range_since
    FROM lab_parameters p
    LEFT JOIN lab_ranges r ON r.parameter_id = p.id AND r.effective_from =
         (SELECT MAX(effective_from) FROM lab_ranges WHERE parameter_id = p.id)
    {where} ORDER BY p.grp, p.name"""
    with connect(path) as c:
        return pd.read_sql_query(sql.format(where="WHERE p.active=1" if active_only else ""), c)


def ranges_df(path=None) -> pd.DataFrame:
    with connect(path) as c:
        return pd.read_sql_query(
            "SELECT p.name, r.parameter_id, r.effective_from, r.low, r.high FROM lab_ranges r "
            "JOIN lab_parameters p ON p.id=r.parameter_id ORDER BY p.name, r.effective_from", c)


# ---------- lab reports ----------
def save_report(test_date: str, values: dict, lab: str = "", fasting: bool | None = None, notes: str = "",
                path=None) -> int:
    """Create (or extend) the report for `test_date` and merge `{parameter_id: value}` into it. Returns #values."""
    values = {int(k): float(v) for k, v in values.items() if _clean(v) is not None}
    with connect(path) as c:
        c.execute("INSERT OR IGNORE INTO lab_reports(test_date) VALUES(?)", (test_date,))
        rid = c.execute("SELECT id FROM lab_reports WHERE test_date=?", (test_date,)).fetchone()["id"]
        c.execute("UPDATE lab_reports SET lab=COALESCE(NULLIF(?,''),lab), fasting=COALESCE(?,fasting), "
                  "notes=COALESCE(NULLIF(?,''),notes) WHERE id=?",
                  ((lab or "").strip(), None if fasting is None else int(fasting), (notes or "").strip(), rid))
        for pid, v in values.items():
            c.execute("INSERT INTO lab_results(report_id,parameter_id,value) VALUES(?,?,?) "
                      "ON CONFLICT(report_id,parameter_id) DO UPDATE SET value=excluded.value", (rid, pid, v))
    return len(values)


def delete_report(test_date: str, path=None) -> None:
    backup(path, reason="before-delete")
    with connect(path) as c:
        c.execute("DELETE FROM lab_reports WHERE test_date=?", (test_date,))


def delete_result(test_date: str, pid: int, path=None) -> None:
    backup(path, reason="before-delete")
    with connect(path) as c:
        c.execute("DELETE FROM lab_results WHERE parameter_id=? AND report_id="
                  "(SELECT id FROM lab_reports WHERE test_date=?)", (int(pid), test_date))


def reports_df(path=None) -> pd.DataFrame:
    with connect(path) as c:
        return pd.read_sql_query("SELECT id, test_date, lab, fasting, notes FROM lab_reports ORDER BY test_date", c)


def results_df(path=None) -> pd.DataFrame:
    """Raw results (no flags): test_date, lab, fasting, parameter_id, grp, name, unit, value."""
    sql = """
    SELECT rp.test_date, rp.lab, rp.fasting, p.id AS parameter_id, p.grp, p.name, p.unit, r.value
    FROM lab_results r JOIN lab_reports rp ON rp.id=r.report_id JOIN lab_parameters p ON p.id=r.parameter_id
    ORDER BY rp.test_date, p.grp, p.name"""
    with connect(path) as c:
        df = pd.read_sql_query(sql, c)
    df["test_date"] = pd.to_datetime(df["test_date"])
    return df


def last_lab_name(path=None) -> str:
    with connect(path) as c:
        r = c.execute("SELECT lab FROM lab_reports WHERE lab<>'' ORDER BY test_date DESC LIMIT 1").fetchone()
    return r["lab"] if r else ""


# ---------- goals ----------
GOAL_DIRECTIONS = ("at_least", "at_most")
SUGGESTED_GOALS = [("steps", "at_least", 8000), ("sleep_hours", "at_least", 7), ("water_l", "at_least", 2),
                   ("exercise_min", "at_least", 30), ("alcohol_units", "at_most", 0), ("smoking", "at_most", 0),
                   ("sugary_drinks", "at_most", 0)]


def set_goal(metric: str, direction: str, target, path=None) -> None:
    """One goal per metric: 'at least' or 'at most' a daily target. Replaces an existing goal for that metric."""
    if direction not in GOAL_DIRECTIONS:
        raise ValueError(f"direction must be one of {GOAL_DIRECTIONS}")
    with connect(path) as c:
        c.execute("INSERT INTO goals(metric,direction,target) VALUES(?,?,?) ON CONFLICT(metric) DO UPDATE SET "
                  "direction=excluded.direction, target=excluded.target", (metric, direction, float(target)))


def goals_df(path=None) -> pd.DataFrame:
    with connect(path) as c:
        return pd.read_sql_query("SELECT id, metric, direction, target FROM goals ORDER BY id", c)


def delete_goal(metric: str, path=None) -> None:
    with connect(path) as c:
        c.execute("DELETE FROM goals WHERE metric=?", (metric,))


def add_suggested_goals(path=None) -> int:
    """Add the starter goals for metrics that have none yet. Returns how many were added."""
    have = set(goals_df(path)["metric"])
    todo = [g for g in SUGGESTED_GOALS if g[0] not in have]
    for metric, direction, target in todo:
        set_goal(metric, direction, target, path)
    return len(todo)


# ---------- your own trackers (yes/no or a number, logged in the daily log) ----------
TRACKER_KINDS = ("yesno", "number")
SUGGESTED_TRACKERS = [("Morning daylight (10+ min)", "yesno", ""), ("Water first thing", "yesno", ""),
                      ("Walk after lunch", "yesno", ""), ("Caffeine cutoff kept", "yesno", ""),
                      ("Meditation or breathing", "number", "min"), ("Screen time before bed", "number", "min"),
                      ("Reading", "number", "min")]


def add_tracker(name: str, kind: str = "yesno", unit: str = "", path=None) -> int | None:
    name = " ".join((name or "").split())
    if not name or kind not in TRACKER_KINDS:
        return None
    with connect(path) as c:
        try:
            return c.execute("INSERT INTO trackers(name,kind,unit) VALUES(?,?,?)",
                             (name, kind, (unit or "").strip())).lastrowid
        except sqlite3.IntegrityError:
            return None


def add_suggested_trackers(names=None, path=None) -> int:
    """Add the starter trackers (all of them, or just those whose names are given). Returns how many were new."""
    wanted = [t for t in SUGGESTED_TRACKERS if names is None or t[0] in names]
    return sum(add_tracker(n, k, u, path) is not None for n, k, u in wanted)


def trackers_df(active_only: bool = False, path=None) -> pd.DataFrame:
    with connect(path) as c:
        return pd.read_sql_query(f"SELECT id, name, kind, unit, active FROM trackers "
                                 f"{'WHERE active=1' if active_only else ''} ORDER BY id", c)


def update_tracker(tid: int, name: str, unit: str, active: bool, path=None) -> bool:
    """Save an edit. False if the new name is empty or already used by another tracker (nothing is changed)."""
    name = " ".join(str(name).split())
    if not name:
        return False
    with connect(path) as c:
        try:
            c.execute("UPDATE trackers SET name=?, unit=?, active=? WHERE id=?",
                      (name, (unit or "").strip(), int(bool(active)), int(tid)))
        except sqlite3.IntegrityError:
            return False
    return True


def save_tracker_values(day: str, values: dict, path=None) -> int:
    """Merge {tracker_id: value} into a day; blank (None) values are ignored. Returns how many were saved."""
    clean = {int(k): float(v) for k, v in values.items() if _clean(v) is not None}
    if not clean:
        return 0
    with connect(path) as c:
        c.execute("INSERT OR IGNORE INTO daily_log(date) VALUES(?)", (day,))     # every logged day has a daily row
        for tid, v in clean.items():
            c.execute("INSERT INTO tracker_log(date,tracker_id,value) VALUES(?,?,?) "
                      "ON CONFLICT(date,tracker_id) DO UPDATE SET value=excluded.value", (day, tid, v))
    return len(clean)


def tracker_wide(path=None) -> pd.DataFrame:
    """One row per day with a column `trk_<id>` for each tracker that has values (yes/no are 1.0 / 0.0)."""
    with connect(path) as c:
        long = pd.read_sql_query("SELECT date, tracker_id, value FROM tracker_log", c)
    if long.empty:
        return pd.DataFrame({"date": pd.to_datetime([])})
    wide = long.pivot(index="date", columns="tracker_id", values="value")
    wide.columns = [f"trk_{c}" for c in wide.columns]
    wide = wide.reset_index()
    wide["date"] = pd.to_datetime(wide["date"])
    return wide


def tracker_dates(path=None) -> set[str]:
    with connect(path) as c:
        return {r["date"] for r in c.execute("SELECT DISTINCT date FROM tracker_log")}


# ---------- experiments (n-of-1: change one thing for a while and compare) ----------
def start_experiment(name: str, metric: str, change: str = "", days: int = 14, start_date: str | None = None,
                     path=None) -> int:
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("Give the experiment a name")
    with connect(path) as c:
        return c.execute("INSERT INTO experiments(name,metric,change,start_date,days) VALUES(?,?,?,?,?)",
                         (name, metric, (change or "").strip(), start_date or date.today().isoformat(),
                          max(3, int(days)))).lastrowid


def experiments_df(path=None) -> pd.DataFrame:
    with connect(path) as c:
        return pd.read_sql_query("SELECT id, name, metric, change, start_date, days, stopped_on FROM experiments "
                                 "ORDER BY start_date DESC, id DESC", c)


def stop_experiment(eid: int, on: str | None = None, path=None) -> None:
    with connect(path) as c:
        c.execute("UPDATE experiments SET stopped_on=? WHERE id=? AND stopped_on IS NULL",
                  (on or date.today().isoformat(), int(eid)))


def delete_experiment(eid: int, path=None) -> None:
    with connect(path) as c:
        c.execute("DELETE FROM experiments WHERE id=?", (int(eid),))


# ---------- weekly reflections ----------
def save_reflection(week_start: str, win: str = "", change: str = "", path=None) -> None:
    with connect(path) as c:
        c.execute("INSERT INTO reflections(week_start,win,change) VALUES(?,?,?) ON CONFLICT(week_start) DO UPDATE SET "
                  "win=excluded.win, change=excluded.change", (week_start, (win or "").strip(), (change or "").strip()))


def reflections_df(path=None) -> pd.DataFrame:
    with connect(path) as c:
        return pd.read_sql_query("SELECT week_start, win, change FROM reflections ORDER BY week_start DESC", c)


# ---------- preventive-care calendar ----------
# (name, every N months, lab parameter whose newest result counts as 'done', note, minimum age). Suggestions to edit.
SUGGESTED_CHECKUPS = [
    ("Annual health check-up", 12, "", "A general check-up with your doctor", 0),
    ("Blood sugar (HbA1c)", 12, "HbA1c", "Every 6 months if it is borderline or you have diabetes", 0),
    ("Lipid profile (cholesterol)", 12, "LDL", "", 0),
    ("Vitamin D", 12, "Vitamin D (25-OH)", "", 0),
    ("Vitamin B12", 12, "Vitamin B12", "", 0),
    ("Thyroid (TSH)", 12, "TSH", "", 0),
    ("Kidney function (creatinine)", 12, "Creatinine", "", 0),
    ("Liver enzymes (ALT)", 12, "ALT (SGPT)", "", 0),
    ("Eye test", 12, "", "", 0),
    ("Dental check-up", 6, "", "", 0),
    ("Blood pressure check (at a clinic or pharmacy)", 12, "", "", 0),
    ("Flu vaccine", 12, "", "", 0),
    ("Review cancer screening with your doctor (colon from 45, prostate from 50)", 12, "",
     "How and how often depends on you and your doctor", 45),
]


def add_checkup(name: str, every_months: int, lab_name: str = "", note: str = "", last_done: str | None = None,
                path=None) -> int | None:
    name = " ".join((name or "").split())
    if not name or int(every_months) < 1:
        return None
    with connect(path) as c:
        try:
            return c.execute("INSERT INTO checkups(name,every_months,last_done,lab_name,note) VALUES(?,?,?,?,?)",
                             (name, int(every_months), last_done or None, (lab_name or "").strip(),
                              (note or "").strip())).lastrowid
        except sqlite3.IntegrityError:
            return None


def add_suggested_checkups(age: int | None = None, path=None) -> int:
    """Add the starter check-ups that are missing (those with a minimum age only when `age` reaches it, or is unknown)."""
    return sum(add_checkup(n, m, lab, note, path=path) is not None
               for n, m, lab, note, min_age in SUGGESTED_CHECKUPS if age is None or age >= min_age)


def checkups_df(active_only: bool = True, path=None) -> pd.DataFrame:
    with connect(path) as c:
        return pd.read_sql_query(f"SELECT id, name, every_months, last_done, lab_name, note, active FROM checkups "
                                 f"{'WHERE active=1' if active_only else ''} ORDER BY name", c)


def update_checkup(cid: int, name: str, every_months: int, active: bool, path=None) -> bool:
    name = " ".join(str(name).split())
    if not name or int(every_months) < 1:
        return False
    with connect(path) as c:
        try:
            c.execute("UPDATE checkups SET name=?, every_months=?, active=? WHERE id=?",
                      (name, int(every_months), int(bool(active)), int(cid)))
        except sqlite3.IntegrityError:
            return False
    return True


def mark_checkup_done(cid: int, day: str, path=None) -> None:
    with connect(path) as c:
        c.execute("UPDATE checkups SET last_done=? WHERE id=?", (day, int(cid)))


# ---------- backups ----------
def _backup_dir(path: str) -> str:
    return os.path.join(BACKUP_DIR, os.path.splitext(os.path.basename(path))[0])


def backup(path: str | None = None, keep: int = 30, reason: str = "daily") -> str | None:
    """Copy a user's database into backups/<user-hash>/ using SQLite's online backup.

    'daily' runs at most once a day; any other reason (before-delete, manual...) always makes a copy.
    Only the newest `keep` automatic snapshots are kept; before-delete copies are never pruned.
    """
    src = path or get_active()
    if not src or not os.path.exists(src):
        return None
    dest_dir = _backup_dir(src)
    os.makedirs(dest_dir, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(dest_dir, 0o700)          # backups hold health data: owner-only, like the database itself
    stamp = date.today().isoformat() if reason == "daily" else datetime.now().strftime("%Y-%m-%d_%H%M%S-%f")[:-3]
    dest = os.path.join(dest_dir, f"{reason}_{stamp}.db")
    if reason == "daily" and os.path.exists(dest):
        return dest
    s, d = sqlite3.connect(src), sqlite3.connect(dest)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    try:
        _strip_secrets(dest)
    except Exception:
        os.remove(dest)                    # never leave behind a copy that might still contain an API key
        raise
    with contextlib.suppress(OSError):
        os.chmod(dest, 0o600)
    auto = sorted(f for f in os.listdir(dest_dir) if f.startswith(("daily_", "manual_")))
    for old in auto[:-keep] if keep and len(auto) > keep else []:
        os.remove(os.path.join(dest_dir, old))
    return dest


def list_backups(path: str | None = None) -> list[str]:
    src = path or get_active()
    d = _backup_dir(src) if src else ""
    return sorted(os.listdir(d), reverse=True) if os.path.isdir(d) else []


def database_bytes(path: str | None = None) -> bytes:
    """A copy of the user's whole database for the 'download everything' button (never written to disk).
    API keys are removed from the copy."""
    import tempfile
    src = path or get_active()
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "health.db")
        s, d = sqlite3.connect(src), sqlite3.connect(dest)
        try:
            s.backup(d)
        finally:
            d.close()
            s.close()
        _strip_secrets(dest)
        with open(dest, "rb") as f:
            return f.read()
