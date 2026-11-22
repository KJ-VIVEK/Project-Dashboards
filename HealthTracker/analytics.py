"""Pure calculations for the Health Tracker (no Streamlit, no database writes)."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

import db

LOW, HIGH, NORMAL, NO_RANGE = "Low", "High", "Normal", "No range"


# ---------- body ----------
def age_years(dob: str | None, on: date | None = None) -> int | None:
    try:
        d = datetime.strptime(dob, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    on = on or date.today()
    return on.year - d.year - ((on.month, on.day) < (d.month, d.day))


def bmi(weight_kg, height_cm) -> float | None:
    if not weight_kg or not height_cm or pd.isna(weight_kg) or pd.isna(height_cm):
        return None
    return float(weight_kg) / (float(height_cm) / 100) ** 2


def bmi_label(value) -> str:
    """Asian-Indian cut-offs (WHO Asia-Pacific): overweight from 23, obese from 25."""
    if value is None:
        return ""
    return ("Underweight" if value < 18.5 else "Normal" if value < 23 else
            "Overweight" if value < 25 else "Obese")


def waist_hip_ratio(waist, hip) -> float | None:
    if not waist or not hip or pd.isna(waist) or pd.isna(hip):
        return None
    return float(waist) / float(hip)


def bp_label(sys_, dia) -> str:
    if sys_ is None or dia is None or pd.isna(sys_) or pd.isna(dia):
        return ""
    if sys_ >= 140 or dia >= 90:
        return "High"
    if sys_ >= 130 or dia >= 85:
        return "High-normal"
    return "Normal"


def sleep_hours_between(bedtime: str | None, wake: str | None) -> float | None:
    """'23:30' -> '06:45' = 7.25 h (handles crossing midnight)."""
    try:
        b = datetime.strptime(bedtime, "%H:%M")
        w = datetime.strptime(wake, "%H:%M")
    except (TypeError, ValueError):
        return None
    if w <= b:
        w += timedelta(days=1)
    return round((w - b).total_seconds() / 3600, 2)


# ---------- ranges & flags ----------
def flag(value, low, high) -> str:
    low = None if low is None or pd.isna(low) else low
    high = None if high is None or pd.isna(high) else high
    if low is None and high is None:
        return NO_RANGE
    if low is not None and value < low:
        return LOW
    if high is not None and value > high:
        return HIGH
    return NORMAL


def range_text(low, high) -> str:
    low = None if low is None or pd.isna(low) else low
    high = None if high is None or pd.isna(high) else high
    if low is None and high is None:
        return "-"
    if low is None:
        return f"up to {high:g}"
    if high is None:
        return f"{low:g} and above"
    return f"{low:g} - {high:g}"


def _distance(v, low, high) -> float:
    """How far a value is outside its range (0 when inside or when there is no range)."""
    d = 0.0
    if low is not None and not pd.isna(low) and v < low:
        d = max(d, low - v)
    if high is not None and not pd.isna(high) and v > high:
        d = max(d, v - high)
    return d


def trend_label(prev, last, low, high) -> str:
    """Direction of change *relative to the range*: closer to normal is 'improving', further is 'worsening'."""
    if prev is None or last is None or pd.isna(prev) or pd.isna(last):
        return ""
    if flag(prev, low, high) == NO_RANGE:
        return "up" if last > prev else "down" if last < prev else "unchanged"
    dp, dl = _distance(prev, low, high), _distance(last, low, high)
    if dl < dp:
        return "improving"
    if dl > dp:
        return "worsening"
    return "within range" if dl == 0 else "unchanged"


def labs_flagged(path=None) -> pd.DataFrame:
    """Every result with the range that was valid on its test date: low, high, flag, range."""
    res = db.results_df(path)
    if res.empty:
        return res.assign(low=None, high=None, flag=None, range=None)
    rng = db.ranges_df(path)
    by_pid = {pid: g.sort_values("effective_from") for pid, g in rng.groupby("parameter_id")}
    lows, highs = [], []
    for r in res.itertuples():
        g = by_pid.get(r.parameter_id)
        if g is None:
            lows.append(None); highs.append(None); continue
        day = r.test_date.strftime("%Y-%m-%d")
        valid = g[g["effective_from"] <= day]
        row = valid.iloc[-1] if len(valid) else g.iloc[0]   # result older than the first range: use the first
        lows.append(None if pd.isna(row["low"]) else row["low"])
        highs.append(None if pd.isna(row["high"]) else row["high"])
    res = res.assign(low=lows, high=highs)
    res["low"] = pd.to_numeric(res["low"])
    res["high"] = pd.to_numeric(res["high"])
    res["flag"] = [flag(v, lo, hi) for v, lo, hi in zip(res["value"], res["low"], res["high"])]
    res["range"] = [range_text(lo, hi) for lo, hi in zip(res["low"], res["high"])]
    return res


def latest_labs(flagged: pd.DataFrame) -> pd.DataFrame:
    """One row per parameter: latest value, flag, previous value/date, change, trend."""
    if flagged.empty:
        return pd.DataFrame(columns=["grp", "name", "unit", "test_date", "value", "range", "flag", "low", "high",
                                     "prev_value", "prev_date", "change", "trend"])
    rows = []
    for _, g in flagged.sort_values("test_date").groupby("parameter_id", sort=False):
        last = g.iloc[-1]
        prev = g.iloc[-2] if len(g) > 1 else None
        rows.append({
            "grp": last["grp"], "name": last["name"], "unit": last["unit"], "test_date": last["test_date"],
            "value": last["value"], "range": last["range"], "flag": last["flag"],
            "low": last["low"], "high": last["high"],
            "prev_value": None if prev is None else prev["value"],
            "prev_date": None if prev is None else prev["test_date"],
            "change": None if prev is None else last["value"] - prev["value"],
            "trend": "" if prev is None else trend_label(prev["value"], last["value"], last["low"], last["high"]),
            "n": len(g)})
    return pd.DataFrame(rows).sort_values(["grp", "name"]).reset_index(drop=True)


# ---------- personal log ----------
def latest_value(daily: pd.DataFrame, col: str):
    """(value, date) of the most recent non-empty entry, or (None, None)."""
    s = daily[["date", col]].dropna()
    if s.empty:
        return None, None
    r = s.iloc[-1]
    return r[col], r["date"]


def previous_value(daily: pd.DataFrame, col: str):
    s = daily[col].dropna()
    return s.iloc[-2] if len(s) > 1 else None


def window(daily: pd.DataFrame, days: int | None, today: date | None = None) -> pd.DataFrame:
    if days is None or daily.empty:
        return daily
    today = today or date.today()
    start = pd.Timestamp(today - timedelta(days=days - 1))
    return daily[daily["date"] >= start]


def logged_days(daily: pd.DataFrame, path=None) -> pd.DataFrame:
    """The rows for days that hold something YOU entered: a value that did not come from Garmin, a ticked
    supplement or a tracker value. A day that only has imported Garmin data is not a day you logged, so it must not count towards
    'days logged', 'today is logged' or supplement adherence."""
    if daily.empty:
        return daily
    imported = db.garmin_pairs(path)
    ticked = {d.strftime("%Y-%m-%d") for d in db.item_log_df(path)["date"]} | db.tracker_dates(path)
    cols = [c for c in db.DAILY_COLUMNS if c in daily]

    def mine(row) -> bool:
        day = row["date"].strftime("%Y-%m-%d")
        return day in ticked or any(pd.notna(row[c]) and (day, c) not in imported for c in cols)

    return daily[daily.apply(mine, axis=1)]


def adherence(daily: pd.DataFrame, items_taken: pd.DataFrame, items: pd.DataFrame) -> pd.DataFrame:
    """% of logged days each active item was ticked. Pass only the days you logged (see logged_days): the
    denominator is the number of rows given."""
    n_days = len(daily)
    if n_days == 0 or items.empty:
        return pd.DataFrame(columns=["name", "kind", "dose", "days_taken", "days_logged", "pct"])
    taken = items_taken[items_taken["date"].isin(daily["date"])]
    counts = taken.groupby("item_id")["date"].nunique()
    out = items[items["active"] == 1].copy()
    out["days_taken"] = out["id"].map(counts).fillna(0).astype(int)
    out["days_logged"] = n_days
    out["pct"] = (100 * out["days_taken"] / n_days).round(0)
    return out[["name", "kind", "dose", "days_taken", "days_logged", "pct"]]


def tag_counts(daily: pd.DataFrame) -> dict:
    counts: dict[str, int] = {}
    for tags in daily["diet_tags"].dropna():
        for tag in str(tags).split(","):
            tag = tag.strip()
            if tag:
                counts[tag] = counts.get(tag, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def fmt_num(v, nd=1) -> str:
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return "-"
    text = f"{v:,.{nd}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text
