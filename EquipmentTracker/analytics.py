"""Pure calculations for the Equipment Tracker (no database or Streamlit in here, so everything is easy to test)."""
from __future__ import annotations

import calendar
from datetime import date, timedelta

import numpy as np
import pandas as pd

import db

# Typical life in years when you have not set one for an item. These are rough rules of thumb: set the real
# expectation on the item once you know better.
LIFE_YEARS = {"Kitchen": 10, "Cleaning": 8, "Climate": 10, "Laundry": 10, "Electronics": 6, "Computing": 5,
              "Entertainment": 8, "Furniture": 12, "Tools": 10, "Health & Fitness": 8, "Water": 8,
              "Power Backup": 8, "Vehicle": 12, "Other": 8}
DEFAULT_LIFE = 8
REPAIR_RATIO = 0.5          # repairs reaching this share of the price = think about replacing
SOON_DAYS = 30              # "due soon" window for maintenance
WARRANTY_SOON_DAYS = 60
KM_SOON = 500
# Repair-or-replace rules (all looked at over the last 12 months unless said otherwise)
DEFAULT_RISE = 0.05         # yearly price rise used to guess what a new one costs today
RESALE_FACTOR = 0.5         # second-hand price = price x share of life left x this, unless you enter your own
TROUBLE_NOW = 6             # repair / parts visits in a year that mean "sell it, buy new"
TROUBLE_PLAN = 3            # ... that mean "start planning the replacement"
TROUBLE_WATCH = 2
DOWNTIME_PLAN = 14          # days out of use in a year that mean "plan the replacement"
PLAN_SHARE = 0.6            # repairs this year reaching this share of a new one's yearly cost = plan the replacement
PLAN_AHEAD_MONTHS = 12      # a "plan" item is budgeted within this many months
REVIEW_AFTER_YEARS = 0.5    # first "was it worth it?" prompt
REVIEW_EVERY_DAYS = 365

# Suggested recurring tasks per category: (task, kind, every N months, every N km, rough cost). Edit freely afterwards.
PRESETS = {
    "Climate": [("General service / filter clean", "Maintenance", 6, None, 800)],
    "Water": [("Filter / membrane change", "Consumable", 9, None, 1500), ("General service", "Maintenance", 12, None, 600)],
    "Laundry": [("Drum / tub clean", "Maintenance", 6, None, 0), ("General service", "Maintenance", 12, None, 700)],
    "Kitchen": [("Deep clean / descale", "Maintenance", 6, None, 0)],
    "Cleaning": [("Filter / brush replacement", "Consumable", 6, None, 500)],
    "Power Backup": [("Battery check / water top-up", "Maintenance", 6, None, 200),
                     ("Battery replacement", "Consumable", 48, None, 9000)],
    "Computing": [("Dust clean / thermal check", "Maintenance", 12, None, 500)],
    "Vehicle": [("Service", "Maintenance", 6, 5000, 4000), ("Insurance renewal", "Renewal", 12, None, 8000),
                ("Pollution (PUC) certificate", "Renewal", 6, None, 100),
                ("Tyre check / rotation", "Maintenance", 6, 10000, 800)],
}


def inr(x, dash="–") -> str:
    """Rupees with Indian digit grouping: 1234567 -> ₹12,34,567."""
    if x is None or x != x:
        return dash
    s = str(int(round(abs(x))))
    if len(s) > 3:
        head, tail, parts = s[:-3], s[-3:], []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        s = ",".join(([head] if head else []) + parts + [tail])
    return ("-" if x < 0 else "") + "₹" + s


def add_months(d: date, months: float) -> date:
    n = int(round(months))
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _d(v) -> date | None:
    if v is None or (isinstance(v, float) and np.isnan(v)) or v is pd.NaT:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _f(v, default=None):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return default if np.isnan(v) else v


def life_for(row) -> float:
    return _f(row.get("life_years")) or LIFE_YEARS.get(row.get("category"), DEFAULT_LIFE)


def uses_per_year(freq) -> float | None:
    return db.USE_FREQUENCY.get(freq) if isinstance(freq, str) else None


# ------------------------------------------------------------------ per-equipment picture
def warranty_info(row, today: date) -> tuple[str, int | None]:
    """('Active' | 'Expiring soon' | 'Expired' | 'None', days left). The later of the two end dates counts."""
    ends = [e for e in (_d(row.get("warranty_end")), _d(row.get("ext_warranty_end"))) if e]
    if not ends:
        return "None", None
    left = (max(ends) - today).days
    if left < 0:
        return "Expired", left
    return ("Expiring soon" if left <= WARRANTY_SOON_DAYS else "Active"), left


VERDICT_ORDER = {"Replace now": 0, "Plan replacement": 1, "Watch": 2, "Healthy": 3}


def enrich(eq: pd.DataFrame, services: pd.DataFrame, today: date | None = None, price_rise: float = DEFAULT_RISE) -> pd.DataFrame:
    """One row per equipment with age, service count/spend, cost of ownership, cost per use, life left, warranty
    status, the repair-or-replace decision and the review prompt. All derived: nothing here is stored.

    Repair or replace: a new one costs `replacement_cost` (yours, else the price you paid raised by `price_rise` a
    year) minus what you could sell this one for (`resale_estimate`, else a rough second-hand guess). Spread over a
    new one's life that is its yearly cost. If this year's breakdown repairs already cost more than that, or it keeps
    needing repair, selling and buying new is the cheaper way to live with it."""
    today = today or date.today()
    next_month = add_months(date(today.year, today.month, 1), 1)
    rows = []
    for e in eq.to_dict("records"):
        s = services[services["equipment_id"] == e["id"]] if len(services) else services
        gone = e["status"] in db.GONE
        bought, end = _d(e.get("purchase_date")), (_d(e.get("sold_date")) if gone else None) or today
        age = max((end - bought).days, 0) / 365.25 if bought else np.nan
        price = _f(e.get("price"), 0.0)
        gross = float(s["amount"].sum()) if len(s) else 0.0
        net = gross - (float(s["reimbursed"].fillna(0).sum()) if len(s) else 0.0)
        dates = sorted(pd.to_datetime(s["date"]).dt.date) if len(s) else []
        gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
        breakdowns = s[s["kind"] == "Breakdown repair"] if len(s) else s
        s12 = s[pd.to_datetime(s["date"]).dt.date >= today - timedelta(days=365)] if len(s) else s
        trouble = s12[s12["kind"] != "Preventive service"] if len(s12) else s12       # repairs, parts, inspections
        bd12 = s12[s12["kind"] == "Breakdown repair"] if len(s12) else s12
        trouble_12m = len(trouble)
        repair_12m = float((bd12["amount"] - bd12["reimbursed"].fillna(0)).sum()) if len(bd12) else 0.0
        down_12m = float(s12["downtime_days"].fillna(0).sum()) if len(s12) else 0.0
        tco = price + net - (_f(e.get("sold_value"), 0.0) if e["status"] == "Sold" else 0.0)
        per_year = uses_per_year(e.get("use_frequency"))
        uses = per_year * age if per_year and age == age else np.nan
        life = life_for(e)
        used_pct = age / life * 100 if age == age else np.nan
        w_status, w_days = warranty_info(e, today)
        remaining = max(0.0, 1 - used_pct / 100) if used_pct == used_pct else np.nan
        resale = _f(e.get("resale_estimate"))
        if resale is None and price > 0 and remaining == remaining:
            resale = price * remaining * RESALE_FACTOR
        repl = _f(e.get("replacement_cost"))
        if repl is None and price > 0 and age == age:
            repl = price * (1 + price_rise) ** age
        net_out = repl - (resale or 0.0) if repl is not None else np.nan
        new_annual = net_out / life if net_out == net_out and life > 0 else np.nan
        breakeven = net_out / (repair_12m / 12) if repair_12m > 0 and net_out == net_out else np.nan
        now_r, plan_r, watch_r = [], [], []
        verdict, replace_on, action = "Healthy", None, ""
        if not gone:
            ratio = net / price if price > 0 else 0.0
            if ratio >= REPAIR_RATIO:
                now_r.append(f"Repairs so far are {ratio:.0%} of what you paid")
            if new_annual == new_annual and new_annual > 0 and repair_12m >= new_annual:
                now_r.append(f"Repairs in the last year ({inr(repair_12m)}) cost more than a new one does per year ({inr(new_annual)})")
            if trouble_12m >= TROUBLE_NOW:
                now_r.append(f"Needed repair or parts {trouble_12m} times in the last year")
            elif trouble_12m >= TROUBLE_PLAN:
                plan_r.append(f"{trouble_12m} repair visits in the last year")
            elif trouble_12m >= TROUBLE_WATCH:
                watch_r.append(f"{trouble_12m} repair visits in the last year")
            if used_pct == used_pct and used_pct >= 100:
                plan_r.append("Past its expected life")
            elif used_pct == used_pct and used_pct >= 80:
                watch_r.append("Nearing the end of its expected life")
            if not now_r and new_annual == new_annual and new_annual > 0 and repair_12m >= PLAN_SHARE * new_annual:
                plan_r.append(f"Repairs this year are {repair_12m / new_annual:.0%} of what a new one costs per year")
            if down_12m >= DOWNTIME_PLAN:
                plan_r.append(f"Out of use for {down_12m:.0f} days in the last year")
            verdict = "Replace now" if now_r else "Plan replacement" if plan_r else "Watch" if watch_r else "Healthy"
            life_end = add_months(bought, life * 12) if bought else None
            if verdict == "Replace now":
                replace_on = next_month
            elif verdict == "Plan replacement":
                replace_on = max(next_month, min(life_end or add_months(next_month, PLAN_AHEAD_MONTHS), add_months(next_month, PLAN_AHEAD_MONTHS)))
            else:
                replace_on = max(life_end, next_month) if life_end else None
            if verdict == "Replace now":
                if repl is None:
                    action = "Sell it and buy a new one."
                elif resale and resale >= 1:
                    action = f"Sell it (about {inr(resale)}) and buy a new one (about {inr(repl)}): net cost {inr(net_out)}."
                else:
                    action = f"Replace it with a new one (about {inr(repl)}); it is worth little to sell."
                if breakeven == breakeven:
                    action += f" At this repair rate, keeping it costs as much as that in about {breakeven:.0f} months."
            elif verdict == "Plan replacement":
                action = (f"Start saving: replace around {replace_on:%b %Y} (about {inr(repl)}"
                          + (f", selling this for about {inr(resale)}" if resale else "") + "). Keep it serviced until then.")
            elif verdict == "Watch":
                action = "Keep it, and watch the repair costs. Plan its next service."
            else:
                action = "Keep it."
        rv = _d(e.get("last_review"))
        review_due = (not gone and age == age and age >= REVIEW_AFTER_YEARS
                      and (rv is None or (today - rv).days >= REVIEW_EVERY_DAYS))
        months_owned = age * 12 if age == age else np.nan
        value = _f(e.get("benefit_value_month"))
        rows.append({
            **e, "gone": gone, "age_years": age, "service_count": len(s), "breakdowns": len(breakdowns),
            "trouble_12m": trouble_12m, "repair_12m": repair_12m, "downtime_12m": down_12m,
            "repl_cost": repl if repl is not None else np.nan, "resale_value": resale if resale is not None else np.nan,
            "net_outlay": net_out, "new_annual_cost": new_annual, "breakeven_months": breakeven,
            "replace_on": replace_on.isoformat() if replace_on else None, "action": action,
            "service_spend": gross, "service_net": net, "last_service": dates[-1].isoformat() if dates else None,
            "avg_gap_days": float(np.mean(gaps)) if gaps else np.nan,
            "downtime_days": float(s["downtime_days"].fillna(0).sum()) if len(s) else 0.0,
            "avg_service_cost": gross / len(s) if len(s) else np.nan,
            "tco": tco, "cost_per_year": tco / max(age, 1 / 12) if age == age else np.nan,
            "cost_per_use": tco / uses if uses == uses and uses >= 1 else np.nan,
            "life": life, "life_used_pct": used_pct,
            "replace_by": add_months(bought, life * 12).isoformat() if bought else None,
            "warranty_status": w_status, "warranty_days": w_days, "signals": "; ".join(now_r + plan_r + watch_r), "verdict": verdict,
            "review_due": bool(review_due),
            "value_created": value * months_owned if value and months_owned == months_owned else np.nan,
            "net_benefit": value * months_owned - tco if value and months_owned == months_owned else np.nan,
        })
    out = pd.DataFrame(rows)
    return out if len(out) else pd.DataFrame(columns=["id", "name", "gone"])


# ------------------------------------------------------------------ maintenance
def schedule_status(schedules: pd.DataFrame, eq: pd.DataFrame, today: date | None = None) -> pd.DataFrame:
    """Every active recurring task for items still in the house, with its next due date / km and a status."""
    today = today or date.today()
    cols = ["id", "equipment_id", "equipment", "task", "kind", "due_date", "days_left", "km_left", "status",
            "est_cost", "last_done", "interval_months"]
    if not len(schedules):
        return pd.DataFrame(columns=cols)
    by_id = {r["id"]: r for r in eq.to_dict("records")}
    rows = []
    for s in schedules.to_dict("records"):
        e = by_id.get(s["equipment_id"])
        if not e or not s["active"] or e["status"] in db.GONE:
            continue
        base = _d(s.get("last_done")) or _d(e.get("purchase_date"))
        months = _f(s.get("interval_months"))
        due = add_months(base, months) if base and months else None
        days_left = (due - today).days if due else None
        km_every, odo = _f(s.get("interval_km")), _f(e.get("odometer_km"))
        km_left = (_f(s.get("last_done_km"), 0.0) + km_every - odo) if km_every and odo is not None else None
        if (days_left is not None and days_left < 0) or (km_left is not None and km_left < 0):
            status = "Overdue"
        elif (days_left is not None and days_left <= SOON_DAYS) or (km_left is not None and km_left <= KM_SOON):
            status = "Due soon"
        elif due is None and km_left is None:
            status = "Set last done"
        else:
            status = "OK"
        rows.append({"id": s["id"], "equipment_id": s["equipment_id"], "equipment": s["equipment"], "task": s["task"],
                     "kind": s["kind"], "due_date": due.isoformat() if due else None, "days_left": days_left,
                     "km_left": km_left, "status": status, "est_cost": _f(s.get("est_cost")),
                     "last_done": s.get("last_done"), "interval_months": _f(s.get("interval_months"))})
    out = pd.DataFrame(rows, columns=cols)
    order = {"Overdue": 0, "Due soon": 1, "Set last done": 2, "OK": 3}
    return out.assign(_o=out["status"].map(order), _d=out["days_left"].fillna(9999)).sort_values(["_o", "_d"]).drop(columns=["_o", "_d"])


def next_services(en: pd.DataFrame, plans: pd.DataFrame, today: date | None = None) -> pd.DataFrame:
    """The next service you set for each item still in the house, with the things you planned to have done then.
    status: Overdue (date passed), Due soon (within SOON_DAYS), Upcoming. Most urgent first."""
    today = today or date.today()
    cols = ["equipment_id", "equipment", "due_date", "days_left", "status", "plan_count", "plan_items"]
    if not len(en) or "next_service_due" not in en:
        return pd.DataFrame(columns=cols)
    rows = []
    for e in en[(~en["gone"]) & en["next_service_due"].notna()].to_dict("records"):
        due = _d(e["next_service_due"])
        if not due:
            continue
        mine = plans[(plans["equipment_id"] == e["id"]) & (plans["done"] == 0)] if len(plans) else plans
        left = (due - today).days
        rows.append({"equipment_id": e["id"], "equipment": e["name"], "due_date": due.isoformat(), "days_left": left,
                     "status": "Overdue" if left < 0 else "Due soon" if left <= SOON_DAYS else "Upcoming",
                     "plan_count": len(mine), "plan_items": "; ".join(mine["item"]) if len(mine) else ""})
    return pd.DataFrame(rows, columns=cols).sort_values("days_left").reset_index(drop=True)


def warranty_alerts(en: pd.DataFrame) -> pd.DataFrame:
    if not len(en) or "warranty_status" not in en:
        return pd.DataFrame()
    live = en[(~en["gone"]) & en["warranty_status"].eq("Expiring soon")]
    return live.sort_values("warranty_days")[["id", "name", "warranty_days"]]


# ------------------------------------------------------------------ AMC vs paying per visit
def amc_compare(amc: pd.DataFrame, services: pd.DataFrame, eq: pd.DataFrame, today: date | None = None) -> pd.DataFrame:
    """For each contract: its cost per year against what the same item cost per year when paid for visit by visit
    (services outside every contract period, spread over the years not covered by a contract)."""
    today = today or date.today()
    cols = ["id", "equipment", "provider", "start_date", "end_date", "cost_per_year", "adhoc_per_year", "verdict"]
    if not len(amc):
        return pd.DataFrame(columns=cols)
    rows = []
    for a in amc.to_dict("records"):
        eid = a["equipment_id"]
        mine = amc[amc["equipment_id"] == eid]
        spans = [(date.fromisoformat(r["start_date"]), date.fromisoformat(r["end_date"])) for r in mine.to_dict("records")]
        years = max((date.fromisoformat(a["end_date"]) - date.fromisoformat(a["start_date"])).days / 365.25, 1 / 12)
        e = eq[eq["id"] == eid]
        bought = _d(e.iloc[0]["purchase_date"]) if len(e) else None
        owned_days = (today - bought).days if bought else 0
        covered = sum(max((min(b, today) - a_).days, 0) for a_, b in spans)
        free_years = (owned_days - covered) / 365.25
        s = services[services["equipment_id"] == eid] if len(services) else services
        adhoc_spend = 0.0
        for r in s.to_dict("records"):
            d_ = date.fromisoformat(r["date"])
            if not any(a_ <= d_ <= b for a_, b in spans):
                adhoc_spend += (r["amount"] or 0) - (r["reimbursed"] or 0 if r["reimbursed"] == r["reimbursed"] else 0)
        adhoc = adhoc_spend / free_years if free_years >= 0.25 else np.nan
        cpy = a["cost"] / years
        verdict = ("Not enough history without a contract" if adhoc != adhoc
                   else "AMC is cheaper" if cpy < adhoc else "Paying per visit is cheaper")
        rows.append({"id": a["id"], "equipment": a["equipment"], "provider": a["provider"], "start_date": a["start_date"],
                     "end_date": a["end_date"], "cost_per_year": cpy, "adhoc_per_year": adhoc, "verdict": verdict})
    return pd.DataFrame(rows, columns=cols)


# ------------------------------------------------------------------ spend and reliability
def purchase_spend(en: pd.DataFrame, by="category") -> pd.DataFrame:
    """Purchase spend grouped by 'category', 'location' or 'year'."""
    if not len(en):
        return pd.DataFrame(columns=[by, "spend"])
    d = en[en["price"].notna()].copy()
    d["year"] = pd.to_datetime(d["purchase_date"]).dt.year.astype("Int64").astype(str).replace("<NA>", "Unknown")
    d[by] = d[by].fillna("Not set")
    return d.groupby(by, as_index=False)["price"].sum().rename(columns={"price": "spend"}).sort_values("spend", ascending=False)


def service_spend(services: pd.DataFrame, by="category") -> pd.DataFrame:
    if not len(services):
        return pd.DataFrame(columns=[by, "spend"])
    d = services.copy()
    d["net"] = d["amount"] - d["reimbursed"].fillna(0)
    d["year"] = pd.to_datetime(d["date"]).dt.year.astype(str)
    d["month"] = pd.to_datetime(d["date"]).dt.strftime("%Y-%m")
    return d.groupby(by, as_index=False)["net"].sum().rename(columns={"net": "spend"}).sort_values("spend", ascending=False)


def brand_reliability(en: pd.DataFrame) -> pd.DataFrame:
    """Per brand: how many items, how many breakdowns per item-year, and the average cost of a service visit."""
    cols = ["brand", "items", "item_years", "breakdowns", "breakdowns_per_item_year", "service_spend", "avg_service_cost"]
    if not len(en):
        return pd.DataFrame(columns=cols)
    d = en[en["brand"].notna()].copy()
    d["age_years"] = d["age_years"].fillna(0)
    g = d.groupby("brand").agg(items=("id", "count"), item_years=("age_years", "sum"), breakdowns=("breakdowns", "sum"),
                               service_spend=("service_net", "sum"), visits=("service_count", "sum")).reset_index()
    g["breakdowns_per_item_year"] = np.where(g["item_years"] >= 0.25, g["breakdowns"] / g["item_years"].clip(lower=0.25), np.nan)
    g["avg_service_cost"] = np.where(g["visits"] > 0, g["service_spend"] / g["visits"].replace(0, np.nan), np.nan)
    return g[cols].sort_values("breakdowns_per_item_year", ascending=False, na_position="last")


# ------------------------------------------------------------------ the plan: replacements, wishlist, maintenance
def forecast(en: pd.DataFrame, wishlist: pd.DataFrame, sched: pd.DataFrame, today: date | None = None,
             months: int = 36, inflation: float = 0.0) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Month-by-month money you should expect to need. Returns (monthly table, replacement detail).

    Replacements: each item still in the house is replaced when the repair-or-replace rules say so (now, soon, or at
    the end of its expected life), costing its replacement cost today grown by `inflation` a year until then. Wishlist: planned items in their
    target month. Maintenance: the estimated cost of each recurring task every time it falls due."""
    today = today or date.today()
    first = date(today.year, today.month, 1)
    keys = [add_months(first, i).strftime("%Y-%m") for i in range(months)]
    table = pd.DataFrame({"month": keys, "replacements": 0.0, "wishlist": 0.0, "maintenance": 0.0})
    idx = {k: i for i, k in enumerate(keys)}
    detail = []
    for e in en.to_dict("records") if len(en) else []:
        if e["gone"] or not _f(e.get("repl_cost")) or not e.get("replace_on"):
            continue
        when = max(date.fromisoformat(e["replace_on"]), add_months(first, 1))
        cost = e["repl_cost"] * (1 + inflation) ** max((when - today).days / 365.25, 0)
        k = when.strftime("%Y-%m")
        if k in idx:
            table.loc[idx[k], "replacements"] += cost
            detail.append({"equipment": e["name"], "category": e["category"], "replace_by": when.isoformat(),
                           "estimated_cost": cost, "sell_for": _f(e.get("resale_value")), "verdict": e["verdict"]})
    for w in wishlist.to_dict("records") if len(wishlist) else []:
        if w["status"] == "Planned" and w.get("target_month") in idx and _f(w.get("target_price")):
            table.loc[idx[w["target_month"]], "wishlist"] += w["target_price"]
    for s in sched.to_dict("records") if len(sched) else []:
        step = _f(s.get("interval_months"))
        if not s.get("est_cost") or not step or not s.get("due_date"):
            continue
        due = max(date.fromisoformat(s["due_date"]), first)
        while due < add_months(first, months):
            k = due.strftime("%Y-%m")
            if k in idx:
                table.loc[idx[k], "maintenance"] += s["est_cost"]
            due = add_months(due, step)
    table["total"] = table[["replacements", "wishlist", "maintenance"]].sum(axis=1)
    return table, pd.DataFrame(detail, columns=["equipment", "category", "replace_by", "estimated_cost", "sell_for", "verdict"])


def sinking_fund(table: pd.DataFrame, months: int) -> float:
    """Monthly saving that covers the first `months` months of forecast spending."""
    return float(table["total"].head(months).sum()) / months if months else 0.0
