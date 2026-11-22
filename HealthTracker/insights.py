"""What your own data says: goals and streaks, sleep regularity, your personal baselines, what moves with what,
best versus worst days, labs against habits, 14-day experiments, energy through the day, and what is due.

Everything here is pure (DataFrames in, plain values out) and runs locally. These are patterns in YOUR numbers, not
medical findings: a correlation is not a cause, and a few weeks of data can mislead. The wording says so.
"""
from __future__ import annotations

import calendar
import math
from datetime import date, timedelta

import numpy as np
import pandas as pd

import db

ENERGY_COLS = ["energy_am", "energy_pm", "energy_eve"]
PART_LABEL = {"energy_am": "Morning", "energy_pm": "Afternoon", "energy_eve": "Evening"}
SLEEP_ANCHOR = 18 * 60            # sleep times are measured from 18:00, so a bedtime after midnight does not wrap


# ---------------------------------------------------------------- the frame everything works on
def _minutes(text) -> float | None:
    try:
        h, m = str(text).split(":")[:2]
        return int(h) * 60 + int(m)
    except (TypeError, ValueError):
        return None


def prepare(daily: pd.DataFrame, tracker_wide: pd.DataFrame | None = None) -> pd.DataFrame:
    """The daily log (plus tracker columns) sorted by date, with `energy_avg` and `caffeine_hour` added."""
    df = daily.copy()
    if tracker_wide is not None and len(tracker_wide.columns) > 1:
        df = df.merge(tracker_wide, on="date", how="left")
    have = [c for c in ENERGY_COLS if c in df]
    df["energy_avg"] = df[have].mean(axis=1) if have else np.nan
    if "last_caffeine" in df:
        df["caffeine_hour"] = df["last_caffeine"].map(lambda t: None if _minutes(t) is None else _minutes(t) / 60)
        df["caffeine_hour"] = pd.to_numeric(df["caffeine_hour"])
    return df.sort_values("date").reset_index(drop=True)


def catalog(trackers: pd.DataFrame | None = None) -> dict[str, dict]:
    """{metric key: {'label', 'unit'}} for every daily-log number, the derived ones, and your trackers."""
    cat = {k: {"label": v[0], "unit": v[1]} for k, v in db.NUMERIC_FIELDS.items()}
    cat["energy_avg"] = {"label": "Energy, day average", "unit": "1-5"}
    cat["caffeine_hour"] = {"label": "Last caffeine (hour of day)", "unit": "h"}
    cat["outside_food"] = {"label": "Outside / junk food", "unit": "yes=1"}
    if trackers is not None:
        for r in trackers.itertuples():
            cat[f"trk_{r.id}"] = {"label": r.name, "unit": r.unit or ("yes=1" if r.kind == "yesno" else "")}
    return cat


def _day_or_none(v) -> date | None:
    """An ISO date string -> date; None for anything else (the database hands back NaN for an empty text column)."""
    return date.fromisoformat(v) if isinstance(v, str) and v.strip() else None


def _window(df: pd.DataFrame, end: date, days: int) -> pd.DataFrame:
    return df[(df["date"] >= pd.Timestamp(end - timedelta(days=days - 1))) & (df["date"] <= pd.Timestamp(end))]


# ---------------------------------------------------------------- goals and streaks
def goal_days(df: pd.DataFrame, metric: str, direction: str, target: float) -> pd.Series:
    """1.0 on days the goal was met, 0.0 on days it was missed, NaN on days with no value. Indexed by date."""
    if metric not in df:
        return pd.Series(dtype=float)
    s = df.set_index("date")[metric].astype(float)
    hit = (s >= target) if direction == "at_least" else (s <= target)
    return hit.astype(float).where(s.notna())


def streak(hits: pd.Series, today: date) -> int:
    """Consecutive days the goal was met, counting back from today (or from yesterday if today has no value yet)."""
    seen = {d.date(): v for d, v in hits.items() if pd.notna(v)}
    d = today if today in seen else today - timedelta(days=1)
    n = 0
    while seen.get(d) == 1.0:
        n += 1
        d -= timedelta(days=1)
    return n


def best_streak(hits: pd.Series) -> int:
    """The longest run of consecutive days the goal was met."""
    seen = {d.date(): v for d, v in hits.items() if pd.notna(v)}
    best = run = 0
    last_hit = None
    for d in sorted(seen):
        if seen[d] == 1.0:
            run = run + 1 if last_hit is not None and (d - last_hit).days == 1 else 1
            last_hit = d
            best = max(best, run)
        else:
            last_hit = None
    return best


def fmt_value(v, unit: str = "") -> str:
    """A number for a card: 5,841 steps, 6.9 h, 20 min, 2.6 / 5 (no trailing .0, no decimals once past 100)."""
    if v is None or pd.isna(v):
        return "-"
    text = f"{v:,.0f}" if abs(v) >= 100 else f"{v:.1f}".rstrip("0").rstrip(".")
    if unit in ("1-5", "0-100"):
        return f"{text} / {unit.split('-')[1]}"
    return f"{text} {unit}".strip()


def fmt_delta(v) -> str | None:
    """A change for a card: +1,662 / -0.2; 'no change' when it rounds to nothing."""
    if v is None or pd.isna(v):
        return None
    if abs(v) < 0.05:
        return "no change"
    return f"{v:+,.0f}" if abs(v) >= 100 else f"{v:+.1f}"


def goal_text(metric: str, direction: str, target: float, cat: dict) -> str:
    info = cat.get(metric, {"label": metric, "unit": ""})
    if info["unit"] == "yes=1":                                       # a yes/no tracker
        return f"{info['label']}: {'done' if direction == 'at_least' else 'not done'}"        # the day you aim for
    word = "at least" if direction == "at_least" else "at most"
    return f"{info['label']}: {word} {target:g} {info['unit']}".strip()


def _between(series: pd.Series, lo: date, hi: date) -> pd.Series:
    """The non-empty values of a date-indexed series from lo to hi inclusive."""
    return series[(series.index >= pd.Timestamp(lo)) & (series.index <= pd.Timestamp(hi))].dropna()


def goal_summary(df: pd.DataFrame, goals: pd.DataFrame, cat: dict, today: date) -> pd.DataFrame:
    """One row per goal: hits in the last 7 days and in the 7 before, the current streak and the best streak."""
    rows = []
    this_week, last_week = (today - timedelta(days=6), today), (today - timedelta(days=13), today - timedelta(days=7))
    for g in goals.itertuples():
        hits = goal_days(df, g.metric, g.direction, g.target)
        if hits.empty:
            rows.append({"metric": g.metric, "goal": goal_text(g.metric, g.direction, g.target, cat), "hit": 0, "days": 0,
                         "prev_hit": 0, "prev_days": 0, "streak": 0, "best": 0, "rate": None, "prev_rate": None})
            continue
        a, b = _between(hits, *this_week), _between(hits, *last_week)
        rows.append({"metric": g.metric, "goal": goal_text(g.metric, g.direction, g.target, cat),
                     "hit": int(a.sum()), "days": len(a), "prev_hit": int(b.sum()), "prev_days": len(b),
                     "streak": streak(hits, today), "best": best_streak(hits),
                     "rate": a.mean() if len(a) else None, "prev_rate": b.mean() if len(b) else None})
    return pd.DataFrame(rows)


def week_compare(df: pd.DataFrame, metrics: list[str], cat: dict, today: date) -> pd.DataFrame:
    """Average of each metric over the last 7 days against the 7 days before."""
    this_w, last_w = _window(df, today, 7), _window(df, today - timedelta(days=7), 7)
    rows = []
    for m in metrics:
        if m not in df:
            continue
        a, b = this_w[m].dropna(), last_w[m].dropna()
        if a.empty and b.empty:
            continue
        rows.append({"metric": m, "label": cat.get(m, {}).get("label", m), "unit": cat.get(m, {}).get("unit", ""),
                     "this_week": a.mean() if len(a) else None, "last_week": b.mean() if len(b) else None,
                     "n_this": len(a), "n_last": len(b),
                     "change": (a.mean() - b.mean()) if len(a) and len(b) else None})
    return pd.DataFrame(rows)


def week_start(d: date) -> date:
    """The Monday of d's week."""
    return d - timedelta(days=d.weekday())


# ---------------------------------------------------------------- sleep: regularity, windows, debt
def sleep_windows(df: pd.DataFrame, days: int = 30, today: date | None = None) -> pd.DataFrame:
    """One row per night with a bedtime and wake time: `start_h`/`end_h` are hours after 18:00 (end > start)."""
    w = _window(df, today or date.today(), days) if today or days else df
    rows = []
    for r in w.itertuples():
        b, k = _minutes(getattr(r, "bedtime", None)), _minutes(getattr(r, "wake_time", None))
        if b is None or k is None:
            continue
        s, e = ((b - SLEEP_ANCHOR) % 1440) / 60, ((k - SLEEP_ANCHOR) % 1440) / 60
        rows.append({"date": r.date, "start_h": s, "end_h": e + 24 if e <= s else e})
    return pd.DataFrame(rows, columns=["date", "start_h", "end_h"])


def clock_text(hours_after_anchor: float) -> str:
    total = int(round(hours_after_anchor * 60 + SLEEP_ANCHOR)) % 1440
    return f"{total // 60:02d}:{total % 60:02d}"


def sleep_regularity(df: pd.DataFrame, days: int = 14, today: date | None = None, min_nights: int = 5) -> dict | None:
    """How steady your sleep times are: the spread (standard deviation) of bedtime and wake time, and 'social jetlag'
    (how much later your sleep midpoint is on weekends than on weekdays)."""
    w = sleep_windows(df, days, today or date.today())
    if len(w) < min_nights:
        return None
    mid = (w["start_h"] + w["end_h"]) / 2
    free = w["date"].dt.weekday >= 5                          # nights ending on Saturday or Sunday
    jet = None
    if free.sum() >= 2 and (~free).sum() >= 2:
        jet = float(mid[free].mean() - mid[~free].mean()) * 60
    bed_sd, wake_sd = float(w["start_h"].std(ddof=0) * 60), float((w["end_h"] % 24).std(ddof=0) * 60)
    label = "very regular" if bed_sd < 30 else "fairly regular" if bed_sd < 60 else "irregular"
    return {"nights": len(w), "bed_mean": clock_text(w["start_h"].mean()), "wake_mean": clock_text(w["end_h"].mean() % 24),
            "bed_sd_min": bed_sd, "wake_sd_min": wake_sd, "jetlag_min": jet, "label": label}


def sleep_debt(df: pd.DataFrame, need_hours: float, days: int = 7, today: date | None = None) -> dict | None:
    """Hours short of `need_hours` per night, added up over the last `days` nights that have a sleep value."""
    s = _window(df, today or date.today(), days)["sleep_hours"].dropna() if "sleep_hours" in df else pd.Series(dtype=float)
    if s.empty:
        return None
    return {"nights": len(s), "average": float(s.mean()), "debt": float((need_hours - s).clip(lower=0).sum()),
            "need": need_hours}


# ---------------------------------------------------------------- substances: dry days and weekly totals
def days_since(df: pd.DataFrame, col: str, today: date) -> int | None:
    """Days since the last day with a value above zero (None if there never was one, or no data)."""
    if col not in df or df[col].dropna().empty:
        return None
    hits = df[df[col] > 0]["date"]
    return None if hits.empty else (today - hits.max().date()).days


def weekly_totals(df: pd.DataFrame, col: str, weeks: int = 12, today: date | None = None) -> pd.DataFrame:
    """Total per Monday-start week for the last `weeks` weeks (weeks without any data are left out)."""
    today = today or date.today()
    if col not in df:
        return pd.DataFrame(columns=["week", "total", "days"])
    start = week_start(today) - timedelta(weeks=weeks - 1)
    w = df[(df["date"] >= pd.Timestamp(start)) & df[col].notna()].copy()
    if w.empty:
        return pd.DataFrame(columns=["week", "total", "days"])
    w["week"] = w["date"].dt.to_period("W-SUN").dt.start_time
    out = w.groupby("week")[col].agg(total="sum", days="count").reset_index()
    return out


# ---------------------------------------------------------------- your personal baselines
CONCERN = {"resting_hr": "high", "hr_avg": "high", "hrv_ms": "low", "spo2": "low", "respiration_avg": "high",
           "stress_avg": "high", "sleep_hours": "low", "body_battery_max": "low"}


def baseline(df: pd.DataFrame, col: str, window: int = 28, min_n: int = 10) -> dict | None:
    """Your latest value against YOUR usual range (mean and spread of the `window` days before it)."""
    if col not in df:
        return None
    s = df[["date", col]].dropna()
    if len(s) < min_n + 1:
        return None
    last = s.iloc[-1]
    prior = s[(s["date"] < last["date"]) & (s["date"] >= last["date"] - pd.Timedelta(days=window))][col]
    if len(prior) < min_n:
        return None
    mean = float(prior.mean())
    sd = max(float(prior.std(ddof=1)), 0.02 * abs(mean), 1e-9)
    z = (float(last[col]) - mean) / sd
    side = "high" if z >= 1.5 else "low" if z <= -1.5 else "normal"
    worrying = side != "normal" and CONCERN.get(col) == side
    return {"metric": col, "date": last["date"], "value": float(last[col]), "mean": mean, "sd": sd, "z": z, "n": len(prior),
            "status": side, "worrying": worrying, "lo": mean - sd, "hi": mean + sd}


def baseline_table(df: pd.DataFrame, cat: dict, window: int = 28) -> pd.DataFrame:
    rows = [b for b in (baseline(df, c, window) for c in CONCERN) if b]
    out = pd.DataFrame(rows)
    if not out.empty:
        out["label"] = out["metric"].map(lambda m: cat.get(m, {}).get("label", m))
    return out


def early_warning(table: pd.DataFrame, today: date) -> str | None:
    """If resting heart rate is well above YOUR normal while HRV is well below it, both within the last 2 days."""
    if table.empty:
        return None
    t = table.set_index("metric")
    if not {"resting_hr", "hrv_ms"} <= set(t.index):
        return None
    hr, hrv = t.loc["resting_hr"], t.loc["hrv_ms"]
    recent = all((today - r["date"].date()).days <= 2 for r in (hr, hrv))
    if recent and hr["z"] >= 1.5 and hrv["z"] <= -1.5:
        return ("Your resting heart rate is well above your usual and your HRV is well below it. That pattern often "
                "shows up when the body is fighting something off or is under strain. Consider an easier day, more "
                "sleep and water, and see a doctor if you feel unwell. This is a pattern in your numbers, not a diagnosis.")
    return None


def rolling_band(df: pd.DataFrame, col: str, window: int = 28) -> pd.DataFrame:
    """date, value, and the mean and +/- 1 spread of the `window` days before each point (for a 'normal range' chart)."""
    s = df[["date", col]].dropna().set_index("date")[col]
    prior = s.shift(1).rolling(f"{window}D", min_periods=7)
    out = pd.DataFrame({"value": s, "mean": prior.mean(), "sd": prior.std(ddof=1)}).dropna(subset=["mean", "sd"])
    out["lo"], out["hi"] = out["mean"] - out["sd"], out["mean"] + out["sd"]
    return out.reset_index()


# ---------------------------------------------------------------- what moves with what
def _ranks(a: np.ndarray) -> np.ndarray:
    return pd.Series(a).rank(method="average").to_numpy()


def spearman(x, y) -> float | None:
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if len(x) < 3 or np.ptp(x) == 0 or np.ptp(y) == 0:
        return None
    return float(np.corrcoef(_ranks(x), _ranks(y))[0, 1])


def perm_p(x, y, n_perm: int = 500, seed: int = 0) -> float | None:
    """Two-sided permutation p-value for the rank correlation: how often shuffled data correlates this strongly."""
    r = spearman(x, y)
    if r is None:
        return None
    rx, ry = _ranks(np.asarray(x, dtype=float)), _ranks(np.asarray(y, dtype=float))
    rng = np.random.default_rng(seed)
    hits = sum(abs(np.corrcoef(rx, rng.permutation(ry))[0, 1]) >= abs(r) - 1e-12 for _ in range(n_perm))
    return (hits + 1) / (n_perm + 1)


def pair(df: pd.DataFrame, predictor: str, outcome: str, lag: int = 0) -> pd.DataFrame:
    """The predictor on day D next to the outcome on day D + lag (rows where both exist)."""
    if predictor not in df or outcome not in df:
        return pd.DataFrame(columns=["date", "x", "y"])
    x = df.set_index("date")[predictor].astype(float)
    y = df.set_index("date")[outcome].astype(float)
    x = x.copy()
    x.index = x.index + pd.Timedelta(days=lag)               # the predictor of D now sits on D + lag
    both = pd.concat([x.rename("x"), y.rename("y")], axis=1, join="inner").dropna()
    return both.reset_index().rename(columns={"index": "date"})


def strength(r: float) -> str:
    a = abs(r)
    return "weak" if a < 0.2 else "mild" if a < 0.4 else "moderate" if a < 0.6 else "strong"


def correlations(df: pd.DataFrame, outcome: str, specs: list[tuple[str, int]], min_n: int = 14,
                 n_perm: int = 500, seed: int = 0) -> pd.DataFrame:
    """Rank correlation of each (predictor, lag) with the outcome. `significant` needs enough days, a real size
    (|r| >= 0.2) and a permutation p-value under 0.05; with many predictors some will pass by chance."""
    rows = []
    for col, lag in specs:
        p = pair(df, col, outcome, lag)
        if len(p) < min_n:
            continue
        r = spearman(p["x"], p["y"])
        if r is None:
            continue
        pv = perm_p(p["x"], p["y"], n_perm, seed)
        rows.append({"predictor": col, "lag": lag, "r": r, "n": len(p), "p": pv, "strength": strength(r),
                     "significant": bool(pv is not None and pv < 0.05 and abs(r) >= 0.2)})
    out = pd.DataFrame(rows, columns=["predictor", "lag", "r", "n", "p", "strength", "significant"])
    return out.reindex(out["r"].abs().sort_values(ascending=False).index).reset_index(drop=True) if not out.empty else out


def sentence(row, outcome_label: str, predictor_label: str, phrase: str | None = None) -> str:
    """A plain-language reading of one correlation row (never claims a cause). `phrase` replaces 'more <predictor>'
    when that reads badly (for example 'a later last coffee')."""
    direction = "higher" if row["r"] > 0 else "lower"
    more = phrase or f"more {predictor_label.lower()}"
    lead = (f"On days with {more}," if row["lag"] == 0 else
            f"After days with {more}, the next day" if row["lag"] == 1 else
            f"{row['lag']} days after {more},")
    return (f"{lead} your {outcome_label.lower()} tended to be {direction} "
            f"({row['strength']}, r = {row['r']:+.2f}, {row['n']} days).")


# ---------------------------------------------------------------- best days versus the rest
def day_score(df: pd.DataFrame) -> pd.Series:
    """How a day felt: the average energy rating, or the mood rating on days with no energy rating."""
    energy = df["energy_avg"] if "energy_avg" in df else pd.Series(np.nan, index=df.index)
    mood = df["mood"].astype(float) if "mood" in df else pd.Series(np.nan, index=df.index)
    return energy.fillna(mood)


def best_vs_worst(df: pd.DataFrame, predictors: list[str], frac: float = 0.3, min_days: int = 20) -> pd.DataFrame:
    """Average of each predictor on your best-feeling days against your worst-feeling days (effect size `d`)."""
    score = day_score(df)
    ok = df[score.notna()].assign(_score=score[score.notna()])
    if len(ok) < min_days:
        return pd.DataFrame()
    k = max(3, int(math.ceil(frac * len(ok))))
    ranked = ok.sort_values("_score", kind="mergesort")
    worst, best = ranked.head(k), ranked.tail(k)
    rows = []
    for col in predictors:
        if col not in df:
            continue
        a, b = best[col].dropna().astype(float), worst[col].dropna().astype(float)
        if len(a) < 5 or len(b) < 5:
            continue
        pooled = math.sqrt((a.var(ddof=1) + b.var(ddof=1)) / 2) if len(a) > 1 and len(b) > 1 else 0.0
        rows.append({"metric": col, "best": float(a.mean()), "worst": float(b.mean()), "diff": float(a.mean() - b.mean()),
                     "d": float((a.mean() - b.mean()) / pooled) if pooled > 0 else 0.0, "n_best": len(a), "n_worst": len(b)})
    out = pd.DataFrame(rows)
    return out.reindex(out["d"].abs().sort_values(ascending=False).index).reset_index(drop=True) if not out.empty else out


# ---------------------------------------------------------------- labs against habits
HABITS = ["steps", "exercise_min", "sleep_hours", "alcohol_units", "sugary_drinks", "water_l", "fruit_veg", "stress_avg"]


def lab_vs_habits(df: pd.DataFrame, flagged: pd.DataFrame, name: str, habits: list[str] | None = None,
                  window_days: int = 90, min_days: int = 10) -> pd.DataFrame:
    """For every result of one lab parameter: the average of each habit over the `window_days` before that test."""
    habits = [h for h in (habits or HABITS) if h in df]
    res = flagged[flagged["name"] == name].sort_values("test_date")
    rows = []
    for r in res.itertuples():
        before = df[(df["date"] < r.test_date) & (df["date"] >= r.test_date - pd.Timedelta(days=window_days))]
        row = {"test_date": r.test_date, "value": r.value, "flag": r.flag}
        for h in habits:
            v = before[h].dropna()
            row[h] = float(v.mean()) if len(v) >= min_days else None
        rows.append(row)
    return pd.DataFrame(rows)


def lab_habit_correlations(table: pd.DataFrame, min_tests: int = 5) -> pd.DataFrame:
    """Across the tests, how the parameter moved with each habit average (needs several tests; a rough guide only)."""
    if len(table) < min_tests:
        return pd.DataFrame(columns=["habit", "r", "n"])
    rows = []
    for h in [c for c in table.columns if c not in ("test_date", "value", "flag")]:
        pr = table[["value", h]].dropna()
        r = spearman(pr[h], pr["value"]) if len(pr) >= min_tests else None
        if r is not None:
            rows.append({"habit": h, "r": r, "n": len(pr)})
    out = pd.DataFrame(rows, columns=["habit", "r", "n"])
    return out.reindex(out["r"].abs().sort_values(ascending=False).index).reset_index(drop=True) if not out.empty else out


# ---------------------------------------------------------------- 14-day experiments
def perm_p_two_sample(a, b, n_perm: int = 1000, seed: int = 0) -> float | None:
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if len(a) < 3 or len(b) < 3:
        return None
    obs = abs(b.mean() - a.mean())
    pool, rng = np.concatenate([a, b]), np.random.default_rng(seed)
    hits = 0
    for _ in range(n_perm):
        rng.shuffle(pool)
        hits += abs(pool[len(a):].mean() - pool[:len(a)].mean()) >= obs - 1e-12
    return (hits + 1) / (n_perm + 1)


def evaluate_experiment(df: pd.DataFrame, exp: dict, today: date) -> dict:
    """Compare the metric during the experiment with the same number of days just before it started."""
    start = date.fromisoformat(exp["start_date"])
    days = int(exp["days"])
    end = start + timedelta(days=days - 1)
    stopped = _day_or_none(exp.get("stopped_on"))
    state = "stopped" if stopped else "running" if today <= end else "finished"
    trial_end = min(end, stopped or end, today)
    s = (df.set_index("date")[exp["metric"]].astype(float) if exp["metric"] in df
         else pd.Series(dtype=float, index=pd.DatetimeIndex([])))      # a metric that no longer exists: no readings
    base = s[(s.index >= pd.Timestamp(start - timedelta(days=days))) & (s.index < pd.Timestamp(start))].dropna()
    trial = s[(s.index >= pd.Timestamp(start)) & (s.index <= pd.Timestamp(trial_end))].dropna()
    out = {"state": state, "day": max(0, (min(today, end) - start).days + 1), "days": days, "n_base": len(base),
           "n_trial": len(trial), "base": float(base.mean()) if len(base) else None,
           "trial": float(trial.mean()) if len(trial) else None, "change": None, "pct": None, "p": None,
           "verdict": "Not enough readings yet."}
    if len(base) and len(trial):
        out["change"] = out["trial"] - out["base"]
        out["pct"] = 100 * out["change"] / abs(out["base"]) if out["base"] else None
    if state == "running" and len(trial):
        out["verdict"] = (f"In progress: day {out['day']} of {days}. Come back when it finishes for a fair comparison "
                          f"(so far {out['change']:+.2f} against the days before)." if out["change"] is not None
                          else f"In progress: day {out['day']} of {days}.")
    elif len(base) >= 5 and len(trial) >= 5:
        out["p"] = perm_p_two_sample(base, trial)
        if out["p"] is not None and out["p"] < 0.1:
            direction = "higher" if out["change"] > 0 else "lower"
            out["verdict"] = (f"It was {direction} during the experiment ({out['change']:+.2f}). That is a visible change, "
                              "though one short experiment cannot prove the cause.")
        else:
            out["verdict"] = "No clear change compared with the days before. It may need longer, or it may not matter for you."
    elif state != "running":
        out["verdict"] = f"Too few readings to compare ({len(base)} before, {len(trial)} during; at least 5 each)."
    return out


# ---------------------------------------------------------------- energy through the day
def energy_curve(df: pd.DataFrame, days: int = 30, today: date | None = None) -> pd.DataFrame:
    """Average energy rating for morning, afternoon and evening over the last `days` days."""
    w = _window(df, today or date.today(), days)
    rows = [{"part": PART_LABEL[c], "mean": float(w[c].mean()), "n": int(w[c].notna().sum())}
            for c in ENERGY_COLS if c in w and w[c].notna().any()]
    return pd.DataFrame(rows, columns=["part", "mean", "n"])


def energy_dip(curve: pd.DataFrame) -> str | None:
    if len(curve) < 2:
        return None
    low, high = curve.loc[curve["mean"].idxmin()], curve.loc[curve["mean"].idxmax()]
    if high["mean"] - low["mean"] < 0.4:
        return None
    return (f"Your energy is usually lowest in the {low['part'].lower()} ({low['mean']:.1f} of 5) and highest in the "
            f"{high['part'].lower()} ({high['mean']:.1f}).")


# what to look at for energy: (metric, lag in days). Sleep describes the night before the day it is stored on.
ENERGY_DRIVERS = [("sleep_hours", 0), ("sleep_quality", 0), ("sleep_deep_min", 0), ("hrv_ms", 0), ("stress", 0),
                  ("steps", 0), ("exercise_min", 0), ("water_l", 0), ("sun_min", 0), ("tea_coffee", 0),
                  ("caffeine_hour", 0), ("sugary_drinks", 0), ("fruit_veg", 0), ("nap_min", 0), ("outside_food", 0),
                  ("alcohol_units", 1)]


def _share(s: pd.Series, test) -> tuple[int, int]:
    s = s.dropna()
    return int(test(s).sum()), len(s)


def energy_boosters(df: pd.DataFrame, today: date, need_hours: float = 7.0, days: int = 14) -> list[dict]:
    """Suggestions built from YOUR last two weeks. Each says why it is shown and offers a 14-day experiment
    ({'experiment': {name, metric, change}}). Nothing here is medical advice."""
    w = _window(df, today, days)
    out: list[dict] = []

    def add(key, title, why, action, metric, change):
        out.append({"id": key, "title": title, "why": why, "action": action,
                    "experiment": {"name": title, "metric": metric, "change": change}})

    sl = w["sleep_hours"].dropna() if "sleep_hours" in w else pd.Series(dtype=float)
    if len(sl) >= 5 and sl.mean() < need_hours:
        add("sleep", "Sleep a little longer", f"You averaged {sl.mean():.1f} h over the last {len(sl)} nights (aiming for {need_hours:g}+).",
            "Go to bed 30 minutes earlier, with the same wake-up time.", "energy_am", "Bed 30 minutes earlier")
    reg = sleep_regularity(df, days, today)
    if reg and reg["bed_sd_min"] >= 60:
        add("regular", "Keep a steadier bedtime", f"Your bedtime varied by about {reg['bed_sd_min']:.0f} minutes ({reg['label']}).",
            "Pick a bedtime window and keep it within 30 minutes, weekends included.", "energy_am", "Bedtime within a 30-minute window")
    water = w["water_l"].dropna() if "water_l" in w else pd.Series(dtype=float)
    if len(water) >= 5 and water.mean() < 2.0:
        add("water", "Drink water earlier in the day", f"You averaged {water.mean():.1f} L a day.",
            "A glass of water when you wake up and one before each meal.", "energy_pm", "Water first thing and before meals")
    steps = w["steps"].dropna() if "steps" in w else pd.Series(dtype=float)
    if len(steps) >= 5 and steps.mean() < 6000:
        add("walk", "Add a 10-minute walk after lunch", f"You averaged {steps.mean():,.0f} steps a day.",
            "Walk for 10 minutes after your midday meal; it also softens the afternoon dip.", "energy_pm", "10-minute walk after lunch")
    sun = w["sun_min"].dropna() if "sun_min" in w else pd.Series(dtype=float)
    if len(sun) >= 5 and sun.mean() < 15:
        add("light", "Get morning daylight", f"You averaged {sun.mean():.0f} minutes of sun a day.",
            "10-20 minutes outside within an hour of waking helps set your body clock.", "energy_am", "10+ minutes of morning daylight")
    late, total = _share(w["caffeine_hour"], lambda s: s >= 14) if "caffeine_hour" in w else (0, 0)
    if total >= 5 and late / total > 0.4:
        add("caffeine", "Move your last coffee or tea earlier", f"Your last caffeine was after 2 pm on {late} of {total} days.",
            "Keep caffeine before 2 pm; it can linger for 6-8 hours.", "sleep_quality", "No caffeine after 2 pm")
    drinks, total = _share(w["alcohol_units"], lambda s: s > 0) if "alcohol_units" in w else (0, 0)
    if total >= 5 and drinks >= 3:
        add("alcohol", "Try alcohol-free weeknights", f"You had alcohol on {drinks} of {total} logged days.",
            "Alcohol fragments sleep even when you doze off quickly.", "hrv_ms", "No alcohol on weeknights")
    sugar, total = _share(w["sugary_drinks"], lambda s: s >= 1) if "sugary_drinks" in w else (0, 0)
    if total >= 5 and sugar >= 4:
        add("sugar", "Swap sugary drinks for water or tea", f"You had a sugary drink on {sugar} of {total} days.",
            "Sugar spikes are followed by dips; pair meals with protein and fibre.", "energy_pm", "No sugary drinks")
    naps = w["nap_min"].dropna() if "nap_min" in w else pd.Series(dtype=float)
    naps = naps[naps > 0]
    if len(naps) >= 3 and naps.mean() > 30:
        add("nap", "Keep naps to about 20 minutes", f"Your naps averaged {naps.mean():.0f} minutes.",
            "Short naps refresh you; long ones can leave you groggy and hurt night sleep.", "sleep_quality", "Naps of 20 minutes at most")
    stress, total = _share(w["stress"], lambda s: s >= 4) if "stress" in w else (0, 0)
    if total >= 5 and stress >= 4:
        add("stress", "Take a 5-minute breathing break", f"You rated stress 4 or 5 on {stress} of {total} days.",
            "Slow breathing (in 4 seconds, out 6) for 5 minutes, once or twice a day.", "stress", "5 minutes of slow breathing daily")
    am, pm = (w["energy_am"].dropna().mean() if "energy_am" in w else None), (w["energy_pm"].dropna().mean() if "energy_pm" in w else None)
    if am is not None and pm is not None and not (math.isnan(am) or math.isnan(pm)) and am - pm >= 0.7:
        add("dip", "Plan for the afternoon dip", f"Your afternoon energy ({pm:.1f}) runs below your morning ({am:.1f}).",
            "A lighter lunch with protein, water, and a short walk or daylight break around 2-3 pm.", "energy_pm", "Light lunch and a short afternoon walk")
    bb = w["body_battery_max"].dropna() if "body_battery_max" in w else pd.Series(dtype=float)
    if len(bb) >= 5 and bb.mean() < 60:
        add("recovery", "Make recovery a priority", f"Your Body Battery peaked at only {bb.mean():.0f} on average.",
            "An earlier night, an easier day, and no alcohol give your body a chance to recharge.", "body_battery_max", "An earlier night and an easier day")
    return out


DAILY_PLAN = [  # (time of day, what, why)
    ("On waking", "A glass of water, then 10 minutes of outdoor light", "Rehydrates you and sets your body clock."),
    ("Breakfast", "Protein and fibre (eggs, dal, curd, nuts) rather than only sweets or refined carbs", "Steadier energy than a sugar spike and dip."),
    ("Mid-morning", "Stand up and move for a couple of minutes every hour", "Breaks up sitting, which drags energy down."),
    ("Lunch", "A moderate meal, then a 10-minute walk", "Softens the post-lunch dip."),
    ("Early afternoon", "Last coffee or tea before 2 pm", "Caffeine can linger for 6-8 hours and cost you sleep."),
    ("Mid-afternoon", "Water, daylight, a short walk or a 20-minute nap at most", "The usual low point: a break works better than a snack."),
    ("Evening", "Dim the lights and put screens away 30-60 minutes before bed", "Helps you fall asleep and sleep deeper."),
    ("Night", "Bed within the same 30-minute window every night", "A steady rhythm is one of the strongest levers for daytime energy."),
]


def right_now(hour: int, today_row: dict | None, typical_bed: str | None = None) -> dict:
    """One thing worth doing at this time of day, using what is already logged today."""
    row = today_row or {}
    if hour < 10:
        if row.get("energy_am") is None:
            return {"title": "Check in: how is your energy this morning?", "text": "Rate it 1-5 below. Then get 10 minutes of outdoor light within an hour of waking."}
        return {"title": "Morning light", "text": "10-20 minutes outside early helps set your body clock and lifts alertness."}
    if hour < 13:
        if (row.get("water_l") or 0) < 0.8:
            return {"title": "Drink a glass of water", "text": "You are low on water for this time of day; mild dehydration shows up as tiredness."}
        return {"title": "Plan your lunch walk", "text": "A 10-minute walk after lunch softens the afternoon dip."}
    if hour < 17:
        return {"title": "The afternoon dip window", "text": "Water, daylight and a short walk beat another coffee. Keep caffeine before 2 pm so it does not cost you tonight's sleep."}
    if hour < 21:
        if row.get("energy_eve") is None:
            return {"title": "Check in: how is your energy this evening?", "text": "Rate it 1-5 below. Then start winding down: dim lights and ease off screens."}
        return {"title": "Wind down", "text": "Dim the lights and put screens away 30-60 minutes before bed."}
    bed = f" Your usual bedtime is around {typical_bed}." if typical_bed else ""
    return {"title": "Set up for sleep", "text": "A steady bedtime is the biggest lever for tomorrow's energy." + bed}


# ---------------------------------------------------------------- the care calendar
def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def checkups_table(checkups: pd.DataFrame, flagged: pd.DataFrame, today: date, soon_days: int = 30) -> pd.DataFrame:
    """Each check-up with when it was last done (a newer lab result of the linked parameter counts), when it is
    next due, and a status: overdue, due soon, ok, or never done."""
    newest = {}
    if not flagged.empty:
        newest = flagged.groupby("name")["test_date"].max().dt.date.to_dict()
    rows = []
    for c in checkups.itertuples():
        marked = _day_or_none(c.last_done)
        lab = newest.get(c.lab_name) if c.lab_name else None
        last = max([d for d in (marked, lab) if d], default=None)
        if last is None:
            rows.append({"id": c.id, "name": c.name, "every_months": c.every_months, "last_done": None, "next_due": None,
                         "days_left": None, "status": "never done", "source": "", "note": c.note})
            continue
        due = add_months(last, c.every_months)
        left = (due - today).days
        rows.append({"id": c.id, "name": c.name, "every_months": c.every_months, "last_done": last, "next_due": due,
                     "days_left": left, "status": "overdue" if left < 0 else "due soon" if left <= soon_days else "ok",
                     "source": "lab result" if last == lab else "marked done", "note": c.note})
    out = pd.DataFrame(rows)
    order = {"overdue": 0, "never done": 1, "due soon": 2, "ok": 3}
    return out.assign(_o=out["status"].map(order)).sort_values(["_o", "days_left"], na_position="first").drop(columns="_o").reset_index(drop=True) if not out.empty else out
