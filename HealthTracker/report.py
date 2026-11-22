"""Build the health summary: one structured document, rendered as Markdown (for Claude / notes) or PDF (for doctors).

Nothing here touches the network or writes to disk: the app hands the returned text / bytes to a download button.
"""
from __future__ import annotations

import os
from datetime import date

import pandas as pd

import analytics as an
import db
import insights as ins

DISCLAIMER = ("Self-recorded data from the Health Tracker. Lab values were typed in from the original lab "
              "reports and reference ranges are the lab's own; check against the originals. "
              "This is a record for reference, not a diagnosis.")

LIFESTYLE_ROWS = [  # (column, label, unit, decimals)
    ("sleep_hours", "Sleep", "h / night", 1), ("sleep_quality", "Sleep quality", "/5", 1),
    ("water_l", "Water", "L / day", 1), ("steps", "Steps", "/ day", 0),
    ("exercise_min", "Exercise", "min / day", 0), ("sun_min", "Sun exposure", "min / day", 0),
    ("fruit_veg", "Fruit & vegetables", "servings / day", 1), ("tea_coffee", "Tea / coffee", "cups / day", 1),
    ("sugary_drinks", "Sugary drinks", "/ day", 1), ("alcohol_units", "Alcohol", "units / day", 1),
    ("smoking", "Cigarettes / tobacco", "/ day", 1), ("stress", "Stress", "/5", 1), ("mood", "Mood", "/5", 1),
    ("hr_avg", "Average heart rate (Garmin)", "bpm", 0), ("hrv_ms", "HRV, overnight average (Garmin)", "ms", 0),
    ("stress_avg", "Stress, daily average (Garmin)", "/100", 0),
    ("energy_am", "Energy, morning", "/5", 1), ("energy_pm", "Energy, afternoon", "/5", 1),
    ("energy_eve", "Energy, evening", "/5", 1), ("nap_min", "Nap", "min / day", 0),
]
BODY_ROWS = [  # (column, label, unit, decimals)
    ("weight_kg", "Weight", "kg", 1), ("waist_cm", "Waist", "cm", 1), ("hip_cm", "Hip", "cm", 1),
    ("neck_cm", "Neck", "cm", 1), ("body_fat_pct", "Body fat", "%", 1), ("muscle_mass_kg", "Muscle mass", "kg", 1),
    ("visceral_fat", "Visceral fat", "level", 0), ("resting_hr", "Resting heart rate", "bpm", 0),
    ("spo2", "SpO2", "%", 0), ("temp_c", "Body temperature", "°C", 1),
    ("fasting_glucose", "Fasting glucose (home meter)", "mg/dL", 0),
    ("fitness_age", "Fitness age (Garmin)", "years", 0),
]

SECTION_CHOICES = {"labs": "Lab results", "body": "Body & vitals", "charts": "Trend charts",
                   "lifestyle": "Lifestyle averages", "diet": "Diet & meals",
                   "supplements": "Supplements & medicines", "goals": "Goals & check-ups", "notes": "Symptoms & notes"}
# section title prefix -> SECTION_CHOICES key (first match wins, so the lab charts come before "Trend charts")
_ID_BY_TITLE = (("Trend charts: labs", "labs"), ("Trend charts", "charts"), ("Needs attention", "labs"),
                ("Latest lab", "labs"), ("Lab history", "labs"), ("Lab results", "labs"),
                ("Body measurements", "body"), ("Lifestyle", "lifestyle"), ("Diet pattern", "diet"),
                ("Recent meals", "diet"), ("Current supplements", "supplements"), ("Goals and streaks", "goals"),
                ("Check-ups", "goals"), ("Symptoms", "notes"),
                ("Personal notes", "notes"))


def _section_id(title: str) -> str | None:
    """Which user-selectable group a section belongs to (None = always included)."""
    return next((sid for prefix, sid in _ID_BY_TITLE if title.startswith(prefix)), None)


def _day(ts) -> str:
    return pd.Timestamp(ts).strftime("%d %b %Y")


def _num(v, nd=1) -> str:
    return an.fmt_num(float(v), nd) if v is not None and not pd.isna(v) else "-"


CHART_SERIES = [  # (title, unit, [(column, label)]): drawn when there are at least 3 readings
    ("Weight", "kg", [("weight_kg", "Weight")]),
    ("Blood pressure", "mmHg", [("bp_sys", "Systolic"), ("bp_dia", "Diastolic")]),
    ("Resting heart rate", "bpm", [("resting_hr", "Resting")]),
    ("Sleep", "h", [("sleep_hours", "Sleep")]),
    ("Steps", "", [("steps", "Steps")]),
    ("Water", "L", [("water_l", "Water")]),
    ("HRV, overnight average", "ms", [("hrv_ms", "HRV")]),
    ("Stress, Garmin average", "/100", [("stress_avg", "Stress")]),
]
SPARKS = "\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"


def spark(values) -> str:
    """A text sparkline, e.g. '\u2581\u2583\u2585\u2587': readable by people and by Claude."""
    v = [float(x) for x in values if x is not None and not pd.isna(x)]
    if not v:
        return ""
    lo, hi = min(v), max(v)
    if hi == lo:
        return SPARKS[3] * min(len(v), 40)
    step = max(1, -(-len(v) // 40))                         # at most 40 characters
    return "".join(SPARKS[min(7, int((x - lo) / (hi - lo) * 8))] for x in v[::step])


def _points(df: pd.DataFrame, col: str, limit: int = 120) -> list:
    s = df[["date", col]].dropna() if col in df else df.iloc[0:0]
    pts = [(r.date, float(getattr(r, col))) for r in s.itertuples()]
    if len(pts) > limit:                                    # keep the picture light: evenly thinned
        step = -(-len(pts) // limit)
        pts = pts[::step] + ([pts[-1]] if pts[-1] not in pts[::step] else [])
    return pts


def personal_charts(daily: pd.DataFrame) -> list[dict]:
    out = []
    for title, unit, cols in CHART_SERIES:
        series = [{"name": label, "points": _points(daily, col)} for col, label in cols]
        series = [s for s in series if len(s["points"]) >= 1]
        if series and max(len(s["points"]) for s in series) >= 3:
            out.append({"title": title, "unit": unit, "series": series, "band": None, "flag": None})
    return out


def lab_charts(flagged: pd.DataFrame, limit: int = 12) -> list[dict]:
    """One chart per lab parameter with at least two results, out-of-range ones first, with the range as a band."""
    out = []
    for _, g in flagged.sort_values("test_date").groupby("parameter_id", sort=False):
        if len(g) < 2:
            continue
        last = g.iloc[-1]
        lo = None if pd.isna(last["low"]) else float(last["low"])
        hi = None if pd.isna(last["high"]) else float(last["high"])
        out.append({"title": last["name"], "unit": last["unit"],
                    "series": [{"name": last["name"], "points": [(r.test_date, float(r.value)) for r in g.itertuples()]}],
                    "band": (lo, hi) if (lo is not None or hi is not None) else None, "flag": last["flag"]})
    out.sort(key=lambda c: (c["flag"] not in (an.LOW, an.HIGH), c["title"].casefold()))
    return out[:limit]


# ---------------------------------------------------------------- build
def build_summary(path=None, days: int | None = 90, include_name: bool = False, doctor_notes: str = "",
                  today: date | None = None, include=None) -> dict:
    """Return {'title', 'subtitle', 'sections': [...]} where a section is
    {'title', 'kind': 'text'|'table'|'charts', 'lines': [...], 'headers': [...], 'rows': [[...]], 'widths': [...],
    'charts': [...]} (only the keys of its kind).

    `include` is a collection of SECTION_CHOICES keys to keep (None = all). Overview and doctor notes always stay."""
    today = today or date.today()
    profile = db.get_profile(path)
    daily_all = db.daily_df(path)
    daily = an.window(daily_all, days, today)
    mine = an.logged_days(daily, path)                     # days YOU logged (a Garmin-only day is not one)
    flagged = an.labs_flagged(path)
    latest = an.latest_labs(flagged)
    items = db.items_df(path=path)
    items_taken = db.item_log_df(path)
    period = f"last {days} days" if days else "all recorded days"
    sections: list[dict] = []

    # --- overview
    age = an.age_years(profile["dob"], today)
    lines = []
    if include_name and profile["name"]:
        lines.append(f"Name: {profile['name']}")
    if age is not None:
        lines.append(f"Age: {age} years")
    if profile["height_cm"]:
        lines.append(f"Height: {_num(profile['height_cm'])} cm")
    lines.append(f"Personal-log period: {period}: {len(mine)} days you logged, {len(daily)} days with any data "
                 "(the rest are from Garmin only)" if len(daily) != len(mine) else
                 f"Personal-log period: {period}: {len(daily)} days logged")
    if not latest.empty:
        lines.append(f"Lab reports on file: {flagged['test_date'].nunique()} "
                     f"(latest {_day(flagged['test_date'].max())}, "
                     f"{', '.join(sorted(flagged[flagged['test_date'] == flagged['test_date'].max()]['lab'].replace('', pd.NA).dropna().unique())) or 'lab not recorded'})")
    sections.append({"title": "Overview", "kind": "text", "lines": lines})

    # --- labs needing attention
    if not latest.empty:
        bad = latest[latest["flag"].isin([an.LOW, an.HIGH])]
        if bad.empty:
            sections.append({"title": "Needs attention", "kind": "text",
                             "lines": ["All latest lab results with a reference range are within range."]})
        else:
            sections.append({
                "title": "Needs attention (latest labs outside the reference range)", "kind": "table",
                "headers": ["Parameter", "Result", "Unit", "Range", "Flag", "Previous", "Trend"],
                "widths": [3, 1.3, 1.3, 1.6, 1, 1.6, 1.4],
                "rows": [[r.name, _num(r.value, 2), r.unit, r.range, r.flag,
                          "-" if r.prev_value is None else f"{_num(r.prev_value, 2)} ({_day(r.prev_date)})", r.trend or "-"]
                         for r in bad.itertuples()]})

        # --- all latest labs
        rows = []
        for r in latest.itertuples():
            rows.append([r.grp, r.name, f"{_num(r.value, 2)} {r.unit}".strip(), r.range, r.flag, _day(r.test_date),
                         "-" if r.prev_value is None else _num(r.prev_value, 2), r.trend or "-"])
        sections.append({"title": "Latest lab results", "kind": "table",
                         "headers": ["Group", "Parameter", "Result", "Range", "Flag", "Date", "Previous", "Trend"],
                         "widths": [2, 3, 2, 1.8, 1.1, 1.8, 1.2, 1.4], "rows": rows})

        lc = lab_charts(flagged)
        if lc:
            sections.append({"title": "Trend charts: labs (green band = reference range)", "kind": "charts", "charts": lc})

        # --- history
        hist = []
        for _, g in flagged.sort_values("test_date").groupby("parameter_id", sort=False):
            if len(g) < 2:
                continue
            g = g.tail(6)
            hist.append([g.iloc[-1]["name"], g.iloc[-1]["unit"],
                         "; ".join(f"{pd.Timestamp(r.test_date).strftime('%b %Y')}: {_num(r.value, 2)}"
                                   f"{'*' if r.flag in (an.LOW, an.HIGH) else ''}" for r in g.itertuples())])
        if hist:
            sections.append({"title": "Lab history (oldest to newest, * = outside range at that time)", "kind": "table",
                             "headers": ["Parameter", "Unit", "Values"], "widths": [3, 1.5, 9],
                             "rows": sorted(hist, key=lambda x: x[0].casefold())})
    else:
        sections.append({"title": "Lab results", "kind": "text", "lines": ["No lab results recorded yet."]})

    # --- body & vitals
    body_rows = []
    h = profile["height_cm"]
    for col, label, unit, nd in BODY_ROWS:
        val, when = an.latest_value(daily_all, col)
        if val is None:
            continue
        w = daily[col].dropna() if col in daily else pd.Series(dtype=float)
        avg = _num(w.mean(), nd) if len(w) else "-"
        change = "-"
        if len(w) > 1:
            d = w.iloc[-1] - w.iloc[0]
            change = f"{'+' if d > 0 else ''}{_num(d, max(nd, 1))} over {len(w)} readings"
        body_rows.append([label, f"{_num(val, nd)} {unit}", _day(when), avg, change])
    s_val, s_date = an.latest_value(daily_all.dropna(subset=["bp_sys", "bp_dia"]), "bp_sys")
    if s_val is not None:
        row = daily_all[daily_all["date"] == s_date].iloc[-1]
        wbp = daily.dropna(subset=["bp_sys", "bp_dia"])
        avg = f"{_num(wbp['bp_sys'].mean(), 0)}/{_num(wbp['bp_dia'].mean(), 0)}" if len(wbp) else "-"
        body_rows.insert(1, ["Blood pressure",
                             f"{_num(row['bp_sys'], 0)}/{_num(row['bp_dia'], 0)} mmHg ({an.bp_label(row['bp_sys'], row['bp_dia'])})",
                             _day(s_date), avg, f"{len(wbp)} readings in period"])
    w_val, w_date = an.latest_value(daily_all, "weight_kg")
    b = an.bmi(w_val, h)
    if b is not None:
        body_rows.insert(1, ["BMI (calculated)", f"{b:.1f} ({an.bmi_label(b)}; Asian cut-offs)", _day(w_date), "-", "-"])
    wh = daily_all.dropna(subset=["waist_cm", "hip_cm"])
    if not wh.empty:
        ratio = an.waist_hip_ratio(wh.iloc[-1]["waist_cm"], wh.iloc[-1]["hip_cm"])
        body_rows.append(["Waist-to-hip ratio (calculated)", f"{ratio:.2f}", _day(wh.iloc[-1]["date"]), "-", "-"])
    if body_rows:
        sections.append({"title": "Body measurements & vitals", "kind": "table",
                         "headers": ["Measure", "Latest", "Date", f"Average ({period})", "Change in period"],
                         "widths": [3.2, 3.6, 1.8, 2, 3], "rows": body_rows})

    pc = personal_charts(daily)
    if pc:
        sections.append({"title": "Trend charts: personal log", "kind": "charts", "charts": pc})

    # --- lifestyle averages
    life = []
    for col, label, unit, nd in LIFESTYLE_ROWS:
        s = daily[col].dropna() if col in daily else pd.Series(dtype=float)
        if len(s):
            life.append([label, _num(s.mean(), nd), unit, str(len(s))])
    if "outside_food" in daily and daily["outside_food"].notna().any():
        s = daily["outside_food"].dropna()
        life.append(["Days with outside / junk food", f"{100 * s.mean():.0f}%", "of logged days", str(len(s))])
    if "snoring" in daily and daily["snoring"].notna().any():
        s = daily["snoring"].dropna()
        life.append(["Nights with snoring", f"{100 * s.mean():.0f}%", "of logged nights", str(len(s))])
    if life:
        sections.append({"title": f"Lifestyle averages ({period})", "kind": "table",
                         "headers": ["Item", "Average", "Unit", "Days with data"], "widths": [4, 2, 3, 2], "rows": life})

    # --- diet pattern
    diet_lines = []
    tags = an.tag_counts(daily)
    if tags:
        diet_lines.append("Diet tags (days): " + ", ".join(f"{t} {n}" for t, n in tags.items()))
    meals = daily.dropna(subset=["breakfast", "lunch", "snack", "dinner"], how="all").tail(7)
    if diet_lines:
        sections.append({"title": "Diet pattern", "kind": "text", "lines": diet_lines})
    if not meals.empty:
        sections.append({"title": "Recent meals (last 7 logged days)", "kind": "table",
                         "headers": ["Date", "Breakfast", "Lunch", "Snack", "Dinner"], "widths": [1.6, 3, 3, 2.4, 3],
                         "rows": [[_day(r.date), r.breakfast or "-", r.lunch or "-", r.snack or "-", r.dinner or "-"]
                                  for r in meals.itertuples()]})

    # --- supplements & medicines
    adh = an.adherence(mine, items_taken, items)
    if not adh.empty:
        sections.append({"title": "Current supplements & medicines", "kind": "table",
                         "headers": ["Name", "Type", "Dose", f"Taken ({period})"], "widths": [3.5, 2, 2.5, 3.5],
                         "rows": [[r.name, r.kind, r.dose or "-", f"{r.days_taken} of {r.days_logged} logged days ({r.pct:.0f}%)"]
                                  for r in adh.itertuples()]})

    # --- goals and streaks, and check-ups that need attention
    frame, cat = ins.prepare(daily_all, db.tracker_wide(path)), ins.catalog(db.trackers_df(path=path))
    goals = db.goals_df(path)
    if not goals.empty:
        gs = ins.goal_summary(frame, goals, cat, today)
        gs = gs[(gs["days"] > 0) | (gs["prev_days"] > 0)]
        if not gs.empty:
            sections.append({"title": "Goals and streaks (last 7 days)", "kind": "table",
                             "headers": ["Goal", "Last 7 days", "The 7 days before", "Current streak"],
                             "widths": [5, 2, 2.4, 2],
                             "rows": [[g.goal, f"{g.hit} of {g.days} days" if g.days else "-",
                                       f"{g.prev_hit} of {g.prev_days} days" if g.prev_days else "-",
                                       f"{g.streak} day{'s' if g.streak != 1 else ''}"] for g in gs.itertuples()]})
    due = ins.checkups_table(db.checkups_df(path=path), flagged, today)
    attention = due[due["status"].isin(["overdue", "due soon", "never done"])] if not due.empty else due
    if not attention.empty:
        sections.append({"title": "Check-ups needing attention", "kind": "table",
                         "headers": ["Check-up", "Status", "Last done", "Next due"], "widths": [6, 1.6, 2, 2],
                         "rows": [[c.name, c.status, "-" if c.last_done is None else _day(c.last_done),
                                   "-" if c.next_due is None else _day(c.next_due)] for c in attention.itertuples()]})

    # --- symptoms / notes
    sym = daily.dropna(subset=["symptoms"]).tail(15)
    if not sym.empty:
        sections.append({"title": "Symptoms noted", "kind": "text",
                         "lines": [f"{_day(r.date)}: {r.symptoms}" for r in sym.itertuples()]})
    notes = daily.dropna(subset=["notes"]).tail(10)
    if not notes.empty:
        sections.append({"title": "Personal notes", "kind": "text",
                         "lines": [f"{_day(r.date)}: {r.notes}" for r in notes.itertuples()]})

    if (doctor_notes or "").strip():
        sections.append({"title": "Questions / notes for the doctor", "kind": "text",
                         "lines": [ln for ln in doctor_notes.strip().splitlines() if ln.strip()]})

    if include is not None:
        sections = [x for x in sections if _section_id(x["title"]) in (None, *include)]

    return {"title": "Health summary", "subtitle": f"Generated {_day(today)} | {period}",
            "sections": sections, "footer": DISCLAIMER}


# ---------------------------------------------------------------- markdown
def _cell(v) -> str:
    return str(v).replace("|", "/").replace("\n", " ").strip()


def to_markdown(summary: dict) -> str:
    out = [f"# {summary['title']}", "", f"_{summary['subtitle']}_", "", f"> {summary['footer']}", ""]
    for s in summary["sections"]:
        out += [f"## {s['title']}", ""]
        if s["kind"] == "text":
            out += [f"- {_cell(ln)}" for ln in s["lines"]]
        elif s["kind"] == "charts":
            for ch in s["charts"]:
                for se in ch["series"]:
                    vals = [v for _, v in se["points"]]
                    first, last = (pd.Timestamp(se["points"][i][0]) for i in (0, -1))
                    name = ch["title"] if len(ch["series"]) == 1 else f"{ch['title']}, {se['name']}"
                    unit = f" ({ch['unit']})" if ch["unit"] else ""
                    band = f"; reference range {an.range_text(*ch['band'])}" if ch.get("band") else ""
                    latest = f"; latest {ch['flag']}" if ch.get("flag") in (an.HIGH, an.LOW) else ""
                    out.append(f"- **{name}**{unit}: {spark(vals)}  {vals[0]:g} to {vals[-1]:g} "
                               f"(min {min(vals):g}, max {max(vals):g}, {len(vals)} readings, "
                               f"{first:%d %b %Y} to {last:%d %b %Y}){band}{latest}")
        else:
            out.append("| " + " | ".join(s["headers"]) + " |")
            out.append("|" + "|".join("---" for _ in s["headers"]) + "|")
            out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in s["rows"]]
        out.append("")
    return "\n".join(out).rstrip() + "\n"


# ---------------------------------------------------------------- pdf
_FONT_CANDIDATES = [  # (regular, bold)
    ("/usr/share/fonts/liberation-sans-fonts/LiberationSans-Regular.ttf", "/usr/share/fonts/liberation-sans-fonts/LiberationSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf", "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/google-noto/NotoSans-Regular.ttf", "/usr/share/fonts/google-noto/NotoSans-Bold.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
]


_LINE_COLORS = [(27, 175, 122), (214, 69, 58), (42, 120, 214), (237, 161, 0)]


def _axis(v: float) -> str:
    return f"{v:,.0f}" if abs(v) >= 1000 else f"{v:.4g}"


def _pdf_charts(pdf, charts: list[dict], family: str, t) -> None:
    """Small line charts, two per row, drawn with plain PDF lines: no image library needed."""
    gap, h = 6, 40
    w = (pdf.w - pdf.l_margin - pdf.r_margin - gap) / 2
    for i in range(0, len(charts), 2):
        if pdf.get_y() + h + 2 > pdf.h - pdf.b_margin:
            pdf.add_page()
        y0 = pdf.get_y() + 1
        for k, ch in enumerate(charts[i:i + 2]):
            _pdf_chart(pdf, pdf.l_margin + k * (w + gap), y0, w, h, ch, family, t)
        pdf.set_y(y0 + h + 2)


def _pdf_chart(pdf, x, y, w, h, ch, family, t) -> None:
    pts = [p for s in ch["series"] for p in s["points"]]
    vals = [v for _, v in pts]
    band = ch.get("band")
    lo = min(vals + [b for b in (band or ()) if b is not None])
    hi = max(vals + [b for b in (band or ()) if b is not None])
    pad = (hi - lo) * 0.1 or abs(hi) * 0.1 or 1.0
    lo, hi = lo - pad, hi + pad
    times = [pd.Timestamp(d).value for d, _ in pts]
    t0, t1 = min(times), max(times)
    px, py, pw, ph = x + 11, y + 6, w - 13, h - 14

    def X(d):
        return px + (pw / 2 if t1 == t0 else (pd.Timestamp(d).value - t0) / (t1 - t0) * pw)

    def Y(v):
        return py + ph - (v - lo) / (hi - lo) * ph

    title = ch["title"] + (f" ({ch['unit']})" if ch["unit"] else "")
    pdf.set_font(family, "B", 8)
    pdf.set_text_color(40, 40, 40)
    pdf.text(x, y + 3.5, t(title if len(title) < 46 else title[:44] + "..."))
    if band:                                                   # the reference range, as a shaded band
        b_lo = lo if band[0] is None else band[0]
        b_hi = hi if band[1] is None else band[1]
        pdf.set_fill_color(214, 240, 228)
        pdf.rect(px, Y(min(b_hi, hi)), pw, max(0.2, Y(max(b_lo, lo)) - Y(min(b_hi, hi))), style="F")
    pdf.set_draw_color(190, 190, 190)
    pdf.set_line_width(0.2)
    pdf.rect(px, py, pw, ph)
    for si, se in enumerate(ch["series"]):
        color = _LINE_COLORS[si % len(_LINE_COLORS)]
        pdf.set_draw_color(*color)
        pdf.set_fill_color(*color)
        pdf.set_line_width(0.45)
        p = se["points"]
        for (d1, v1), (d2, v2) in zip(p, p[1:]):
            pdf.line(X(d1), Y(v1), X(d2), Y(v2))
        if len(p) <= 40:
            for d, v in p:
                pdf.ellipse(X(d) - 0.55, Y(v) - 0.55, 1.1, 1.1, style="F")
    if ch.get("flag") in ("High", "Low") and ch["series"][0]["points"]:     # last result outside its range: red dot
        d, v = ch["series"][0]["points"][-1]
        pdf.set_fill_color(190, 30, 30)
        pdf.ellipse(X(d) - 1, Y(v) - 1, 2, 2, style="F")
    pdf.set_font(family, "", 6.5)
    pdf.set_text_color(110, 110, 110)
    pdf.text(x, py + 2, _axis(hi))
    pdf.text(x, py + ph, _axis(lo))
    pdf.text(px, py + ph + 3.5, f"{pd.Timestamp(min(d for d, _ in pts)):%d %b %y}")
    end_label = f"{pd.Timestamp(max(d for d, _ in pts)):%d %b %y}"
    pdf.text(px + pw - pdf.get_string_width(end_label), py + ph + 3.5, end_label)
    if len(ch["series"]) > 1:                                  # legend, in each line's colour, right-aligned
        pdf.set_font(family, "B", 6.5)
        names = [se["name"] for se in ch["series"]]
        total = sum(pdf.get_string_width(n) for n in names) + 3 * (len(names) - 1)
        lx = x + w - total
        for si, name in enumerate(names):
            pdf.set_text_color(*_LINE_COLORS[si % len(_LINE_COLORS)])
            pdf.text(lx, y + 3.5, t(name))
            lx += pdf.get_string_width(name) + 3
    pdf.set_text_color(0, 0, 0)
    pdf.set_draw_color(0, 0, 0)
    pdf.set_fill_color(255, 255, 255)                          # do not leak the band colour into the tables below
    pdf.set_line_width(0.2)


def to_pdf(summary: dict) -> bytes:
    from fpdf import FPDF
    from fpdf.fonts import FontFace

    pdf = FPDF(format="A4")
    pdf.set_margins(12, 12, 12)
    pdf.set_auto_page_break(True, margin=14)
    family, unicode_ok = "Helvetica", False
    for reg, bold in _FONT_CANDIDATES:
        if os.path.exists(reg):
            try:
                pdf.add_font("Body", "", reg)
                pdf.add_font("Body", "B", bold if os.path.exists(bold) else reg)
                family, unicode_ok = "Body", True
                break
            except Exception:   # unreadable font file: try the next one
                continue

    def t(s) -> str:   # the built-in fonts only know latin-1
        s = str(s)
        return s if unicode_ok else s.replace("°", " deg").encode("latin-1", "replace").decode("latin-1")

    pdf.add_page()
    pdf.set_font(family, "B", 18)
    pdf.cell(0, 9, t(summary["title"]), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(family, "", 9)
    pdf.set_text_color(90, 90, 90)
    pdf.cell(0, 5, t(summary["subtitle"]), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(family, "", 8)
    pdf.multi_cell(0, 4, t(summary["footer"]), new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)
    pdf.ln(2)

    red = FontFace(color=(190, 30, 30), emphasis="BOLD")
    for s in summary["sections"]:
        if s["kind"] == "charts":
            pdf.ln(2)
            pdf.set_font(family, "B", 11.5)
            pdf.set_x(pdf.l_margin)
            pdf.cell(0, 7, t(s["title"]), new_x="LMARGIN", new_y="NEXT")
            _pdf_charts(pdf, s["charts"], family, t)
            continue
        pdf.ln(2)
        pdf.set_font(family, "B", 11.5)
        pdf.set_x(pdf.l_margin)
        pdf.cell(0, 7, t(s["title"]), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(family, "", 9)
        if s["kind"] == "text":
            for ln in s["lines"]:
                pdf.set_x(pdf.l_margin)
                pdf.multi_cell(0, 4.8, t("-  " + ln), new_x="LMARGIN", new_y="NEXT")
            continue
        pdf.set_font(family, "", 8)
        with pdf.table(col_widths=s["widths"], line_height=4.4, text_align="LEFT",
                       headings_style=FontFace(emphasis="BOLD", fill_color=(232, 236, 241)),
                       borders_layout="HORIZONTAL_LINES", padding=1) as table:
            head = table.row()
            for h in s["headers"]:
                head.cell(t(h))
            for r in s["rows"]:
                row = table.row()
                for c in r:
                    row.cell(t(c), style=red if str(c) in (an.LOW, an.HIGH) else None)
    return bytes(pdf.output())
