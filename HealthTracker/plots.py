"""Chart builders for the Health Tracker. Pure: a DataFrame in, an Altair chart out (None when there is nothing to draw).

Every number the app shows is also available as a plot built here, so the screens can lead with pictures and keep
the table one click away.
"""
from __future__ import annotations

import altair as alt
import pandas as pd

GOOD, WARN, BAD, MUTED, BLUE = "#1baf7a", "#eda100", "#d6453a", "#898781", "#2a78d6"
FLAG_COLOR = {"Normal": GOOD, "High": BAD, "Low": WARN, "No range": MUTED}


def _clean(df: pd.DataFrame, x: str, *ys: str) -> pd.DataFrame:
    return df.dropna(subset=[x, *ys], how="any") if not df.empty else df


def line(df: pd.DataFrame, x: str, y: str, title: str | None = None, unit: str = "", color: str = GOOD,
         height: int = 180, average: int | None = None) -> alt.Chart | None:
    """A line with points; `average` adds a dashed rolling mean over that many readings."""
    d = _clean(df, x, y)[[x, y]].copy()
    if d.empty:
        return None
    base = alt.Chart(d).encode(x=alt.X(f"{x}:T", title=None))
    main = base.mark_line(point=True, color=color).encode(
        y=alt.Y(f"{y}:Q", title=unit or None, scale=alt.Scale(zero=False)), tooltip=[f"{x}:T", f"{y}:Q"])
    chart = main
    if average and len(d) >= 3:
        d["avg"] = d[y].rolling(average, min_periods=3).mean()
        chart = main + alt.Chart(d).mark_line(color=MUTED, strokeDash=[4, 4]).encode(
            x=alt.X(f"{x}:T"), y=alt.Y("avg:Q"))
    return chart.properties(title=title, height=height) if title else chart.properties(height=height)


def bars(df: pd.DataFrame, x: str, y: str, title: str | None = None, unit: str = "", color: str = BLUE,
         height: int = 180) -> alt.Chart | None:
    d = _clean(df, x, y)[[x, y]]
    if d.empty:
        return None
    c = alt.Chart(d).mark_bar(color=color).encode(
        x=alt.X(f"{x}:T", title=None), y=alt.Y(f"{y}:Q", title=unit or None), tooltip=[f"{x}:T", f"{y}:Q"])
    return c.properties(title=title, height=height) if title else c.properties(height=height)


def multi_line(df: pd.DataFrame, x: str, series: dict[str, tuple[str, str]], title: str | None = None,
               unit: str = "", height: int = 180) -> alt.Chart | None:
    """Several lines on one chart. series = {column: (label, colour)}."""
    cols = [c for c in series if c in df and df[c].notna().any()]
    if not cols:
        return None
    long = df[[x, *cols]].melt(x, var_name="col", value_name="value").dropna()
    long["series"] = long["col"].map(lambda c: series[c][0])
    chart = alt.Chart(long).mark_line(point=True).encode(
        x=alt.X(f"{x}:T", title=None), y=alt.Y("value:Q", title=unit or None, scale=alt.Scale(zero=False)),
        color=alt.Color("series:N", scale=alt.Scale(domain=[series[c][0] for c in cols],
                                                    range=[series[c][1] for c in cols]),
                        legend=alt.Legend(title=None, orient="bottom")),
        tooltip=[f"{x}:T", "series:N", "value:Q"])
    return chart.properties(title=title, height=height) if title else chart.properties(height=height)


def stacked_bars(df: pd.DataFrame, x: str, parts: dict[str, tuple[str, str]], title: str | None = None,
                 unit: str = "", height: int = 200) -> alt.Chart | None:
    """Stacked bars per day. parts = {column: (label, colour)} in stacking order."""
    cols = [c for c in parts if c in df and df[c].notna().any()]
    if not cols:
        return None
    long = df[[x, *cols]].melt(x, var_name="col", value_name="value").dropna()
    long["part"] = long["col"].map(lambda c: parts[c][0])
    chart = alt.Chart(long).mark_bar().encode(
        x=alt.X(f"{x}:T", title=None), y=alt.Y("value:Q", title=unit or None, stack="zero"),
        color=alt.Color("part:N", scale=alt.Scale(domain=[parts[c][0] for c in cols], range=[parts[c][1] for c in cols]),
                        legend=alt.Legend(title=None, orient="bottom")),
        tooltip=[f"{x}:T", "part:N", "value:Q"])
    return chart.properties(title=title, height=height) if title else chart.properties(height=height)


def day_curve(df: pd.DataFrame, title: str | None = None, unit: str = "bpm", rule: float | None = None,
              color: str = BAD, height: int = 260) -> alt.Chart | None:
    """A curve through one day: df has 'time' (local clock) and 'value'. `rule` draws a dashed reference line."""
    if df.empty:
        return None
    layers = [alt.Chart(df).mark_line(color=color).encode(
        x=alt.X("time:T", title=None, axis=alt.Axis(format="%H:%M")),
        y=alt.Y("value:Q", title=unit, scale=alt.Scale(zero=False)), tooltip=["time:T", "value:Q"])]
    if rule is not None:
        layers.append(alt.Chart(pd.DataFrame({"r": [float(rule)]})).mark_rule(color=MUTED, strokeDash=[4, 4]).encode(y="r:Q"))
    chart = alt.layer(*layers)
    return chart.properties(title=title, height=height) if title else chart.properties(height=height)


# ---------------------------------------------------------------- labs
def _position(value: float, low, high):
    """Where a value sits against its range, as (position, band_start, band_end or None for 'open ended').
    Two-sided range: 0 is the low limit and 1 the high limit. One-sided: the value as a multiple of the limit."""
    lo = None if low is None or pd.isna(low) else float(low)
    hi = None if high is None or pd.isna(high) else float(high)
    if lo is not None and hi is not None and hi > lo:
        return (value - lo) / (hi - lo), 0.0, 1.0
    if hi is not None and hi > 0:
        return value / hi, 0.0, 1.0
    if lo is not None and lo > 0:
        return value / lo, 1.0, None
    return None


def range_position(latest: pd.DataFrame, only_outside: bool = False) -> alt.Chart | None:
    """One row per lab parameter: a dot for the latest result against the shaded in-range band."""
    rows = []
    for r in latest.itertuples():
        pos = _position(r.value, getattr(r, "low", None), getattr(r, "high", None))
        if pos is None or (only_outside and r.flag not in ("Low", "High")):
            continue
        rows.append({"name": r.name, "pos": pos[0], "b0": pos[1], "b1": pos[2], "flag": r.flag,
                     "result": f"{r.value:g} {r.unit}".strip(), "range": getattr(r, "range", "")})
    if not rows:
        return None
    d = pd.DataFrame(rows)
    xmax = max(1.5, float(d["pos"].max()) * 1.05)
    xmin = min(0.0, float(d["pos"].min()) * 1.05)
    d["b1"] = d["b1"].fillna(xmax)
    order = list(d.assign(k=d["flag"].map({"High": 0, "Low": 0}).fillna(1)).sort_values(["k", "name"])["name"])
    scale = alt.Scale(domain=[xmin, xmax])
    y = alt.Y("name:N", sort=order, title=None, axis=alt.Axis(labelOverlap=False, labelLimit=280))
    band = alt.Chart(d).mark_rect(color=GOOD, opacity=0.18).encode(
        x=alt.X("b0:Q", scale=scale, title=None), x2="b1:Q", y=y)
    dots = alt.Chart(d).mark_point(filled=True, size=130, opacity=1).encode(
        x=alt.X("pos:Q", scale=scale, title="Latest result against its range (green band = in range)",
                axis=alt.Axis(format="%")),
        y=y, color=alt.Color("flag:N", scale=alt.Scale(domain=list(FLAG_COLOR), range=list(FLAG_COLOR.values())),
                             legend=alt.Legend(title=None, orient="bottom")),
        tooltip=["name:N", "result:N", "range:N", "flag:N"])
    return alt.layer(band, dots).properties(height=max(90, 30 * len(d) + 50))


def lab_grid(flagged: pd.DataFrame, columns: int = 3, width: int = 230, height: int = 120,
             names: list[str] | None = None) -> alt.Chart | None:
    """Small multiples: every parameter over time with its reference range as a band (following range changes)."""
    if flagged.empty:
        return None
    charts = []
    for name, g in flagged.sort_values("test_date").groupby("name", sort=True):
        if names is not None and name not in names:
            continue
        vals = g["value"].astype(float)
        bounds = [v for v in list(g["low"]) + list(g["high"]) if pd.notna(v)]
        lo_all, hi_all = min([*vals, *bounds]), max([*vals, *bounds])
        pad = (hi_all - lo_all) * 0.12 or abs(hi_all) * 0.1 or 1.0
        lo_axis, hi_axis = lo_all - pad, hi_all + pad
        d = g[["test_date", "value", "low", "high", "flag"]].copy()
        d["band_lo"] = d["low"].fillna(lo_axis).astype(float)
        d["band_hi"] = d["high"].fillna(hi_axis).astype(float)
        band_rows = d[["test_date", "band_lo", "band_hi"]]
        if len(band_rows) == 1:                                   # a lone result still gets a visible band
            extra = band_rows.copy()
            extra["test_date"] = extra["test_date"] + pd.Timedelta(days=30)
            band_rows = pd.concat([band_rows, extra])
        unit = g["unit"].iloc[-1]
        title = f"{name} ({unit})" if unit else name
        y = alt.Y("value:Q", title=None, scale=alt.Scale(domain=[lo_axis, hi_axis]))
        x = alt.X("test_date:T", title=None, axis=alt.Axis(format="%b %y", labelAngle=0, tickCount=3))
        band = alt.Chart(band_rows).mark_area(color=GOOD, opacity=0.16, interpolate="step-after").encode(
            x=alt.X("test_date:T"), y=alt.Y("band_lo:Q", scale=alt.Scale(domain=[lo_axis, hi_axis])), y2="band_hi:Q")
        pts = alt.Chart(d).encode(x=x, y=y, tooltip=["test_date:T", "value:Q", "flag:N"])
        dots = pts.mark_point(filled=True, size=60).encode(color=alt.Color(
            "flag:N", scale=alt.Scale(domain=list(FLAG_COLOR), range=list(FLAG_COLOR.values())), legend=None))
        charts.append(alt.layer(band, pts.mark_line(color=MUTED), dots).properties(
            title=alt.TitleParams(title, fontSize=12, anchor="start"), width=width, height=height))
    if not charts:
        return None
    return alt.concat(*charts, columns=columns).resolve_scale(y="independent", x="independent")


def lab_trend(results: pd.DataFrame, ranges: pd.DataFrame, height: int = 320) -> alt.Chart | None:
    """One lab parameter in full size: its results over time, coloured by flag, on top of the reference range band.
    `results` has test_date, value, unit, range, flag for ONE parameter; `ranges` has that parameter's range history
    (effective_from, low, high). The band follows range changes; an open-ended range runs to the edge of the chart."""
    if results.empty:
        return None
    g = results.sort_values("test_date")
    bounds = [x for x in list(g["low"]) + list(g["high"]) + list(ranges["low"]) + list(ranges["high"]) if pd.notna(x)]
    lo_all, hi_all = min([*g["value"], *bounds]), max([*g["value"], *bounds])    # results AND both range limits
    pad = (hi_all - lo_all) * 0.12 or abs(hi_all) * 0.1 or 1.0
    lo_axis, hi_axis = lo_all - pad, hi_all + pad
    span_days = max((g["test_date"].max() - g["test_date"].min()).days, 30)
    pad = pd.Timedelta(days=max(15, int(span_days * 0.08)))
    t_min, t_max = g["test_date"].min() - pad, g["test_date"].max() + pad
    domain_y, domain_x = alt.Scale(domain=[lo_axis, hi_axis]), alt.Scale(domain=[t_min, t_max])
    layers = []
    rng = ranges.sort_values("effective_from")
    if not rng.empty:
        seg = pd.DataFrame({"start": pd.to_datetime(rng["effective_from"].replace("1900-01-01", t_min.strftime("%Y-%m-%d"))),
                            "low": rng["low"].fillna(lo_axis), "high": rng["high"].fillna(hi_axis)})
        seg["start"] = seg["start"].clip(lower=t_min)
        seg["end"] = list(seg["start"].iloc[1:]) + [t_max]
        layers.append(alt.Chart(seg).mark_rect(color=GOOD, opacity=0.14).encode(
            x=alt.X("start:T", scale=domain_x), x2="end:T", y=alt.Y("low:Q", scale=domain_y), y2="high:Q"))
    pts = alt.Chart(g).encode(x=alt.X("test_date:T", title=None, scale=domain_x),
                              y=alt.Y("value:Q", title=g["unit"].iloc[0] or "value", scale=domain_y),
                              tooltip=["test_date:T", "value:Q", "range:N", "flag:N"])
    layers.append(pts.mark_line(color=MUTED))
    layers.append(pts.mark_point(filled=True, size=90).encode(color=alt.Color(
        "flag:N", scale=alt.Scale(domain=list(FLAG_COLOR), range=list(FLAG_COLOR.values())),
        legend=alt.Legend(title=None, orient="bottom"))))
    return alt.layer(*layers).properties(height=height)


# ---------------------------------------------------------------- sleep, baselines, patterns
def sleep_window_chart(w: pd.DataFrame, height: int = 280) -> alt.Chart | None:
    """One bar per night from bedtime to wake-up. `w` has date, start_h, end_h (hours after 18:00; see insights)."""
    if w.empty:
        return None
    d = w.assign(night=w["date"].dt.strftime("%d %b"))
    top = max(24.0, float(d["end_h"].max()))
    hours = [h for h in range(0, int(top) + 1, 3)]
    label = "(datum.value + 18) % 24 < 10 ? '0' + ((datum.value + 18) % 24) + ':00' : ((datum.value + 18) % 24) + ':00'"
    return alt.Chart(d).mark_bar(cornerRadius=3, color=BLUE, opacity=0.85).encode(
        y=alt.Y("night:N", sort=list(d.sort_values("date")["night"]), title=None),
        x=alt.X("start_h:Q", title=None, scale=alt.Scale(domain=[0, top]), axis=alt.Axis(values=hours, labelExpr=label)),
        x2="end_h:Q", tooltip=["night:N"]).properties(height=height)


def weekly_bars(totals: pd.DataFrame, unit: str = "", color: str = BLUE, height: int = 160) -> alt.Chart | None:
    """Totals per week (columns week, total, days)."""
    if totals.empty:
        return None
    return alt.Chart(totals).mark_bar(color=color).encode(
        x=alt.X("week:T", title=None, axis=alt.Axis(format="%d %b")),
        y=alt.Y("total:Q", title=unit or None), tooltip=["week:T", "total:Q", "days:Q"]).properties(height=height)


def baseline_chart(band: pd.DataFrame, unit: str = "", height: int = 200) -> alt.Chart | None:
    """A metric over time with YOUR usual range (rolling mean +/- 1 spread) as a band. `band` from insights.rolling_band."""
    if band.empty:
        return None
    base = alt.Chart(band).encode(x=alt.X("date:T", title=None))
    area = base.mark_area(color=GOOD, opacity=0.16).encode(y=alt.Y("lo:Q", title=unit or None, scale=alt.Scale(zero=False)), y2="hi:Q")
    mean = base.mark_line(color=MUTED, strokeDash=[4, 4]).encode(y="mean:Q")
    line = base.mark_line(point=True, color=BLUE).encode(y="value:Q", tooltip=["date:T", "value:Q", "mean:Q"])
    return alt.layer(area, mean, line).properties(height=height)


def scatter_trend(pairs: pd.DataFrame, xlabel: str, ylabel: str, height: int = 280) -> alt.Chart | None:
    """Each day as a dot (x = predictor, y = outcome) with a straight trend line. `pairs` has x and y."""
    if len(pairs) < 3:
        return None
    base = alt.Chart(pairs[["x", "y"]])
    dots = base.mark_circle(size=60, opacity=0.6, color=BLUE).encode(
        x=alt.X("x:Q", title=xlabel, scale=alt.Scale(zero=False)), y=alt.Y("y:Q", title=ylabel, scale=alt.Scale(zero=False)),
        tooltip=["x:Q", "y:Q"])
    trend = base.transform_regression("x", "y").mark_line(color=BAD)
    return (dots + trend).properties(height=height)


def corr_bars(c: pd.DataFrame, height: int | None = None) -> alt.Chart | None:
    """Correlation of each predictor with an outcome. `c` has label, r, significant. Clear ones are coloured."""
    if c.empty:
        return None
    d = c.assign(kind=[("clear, same direction" if r > 0 else "clear, opposite") if s else "not clear"
                       for r, s in zip(c["r"], c["significant"])])
    return alt.Chart(d).mark_bar().encode(
        y=alt.Y("label:N", sort=list(d["label"]), title=None, axis=alt.Axis(labelOverlap=False, labelLimit=280)),
        x=alt.X("r:Q", title="rank correlation (-1 to +1)", scale=alt.Scale(domain=[-1, 1])),
        color=alt.Color("kind:N", scale=alt.Scale(domain=["clear, same direction", "clear, opposite", "not clear"],
                                                  range=[GOOD, BAD, MUTED]), legend=alt.Legend(title=None, orient="bottom")),
        tooltip=["label:N", "r:Q", "n:Q", "p:Q"]).properties(height=height or max(120, 28 * len(d) + 40))


def best_worst_bars(t: pd.DataFrame) -> alt.Chart | None:
    """Best days against worst days: effect size per metric (columns label, d, best, worst)."""
    if t.empty:
        return None
    return alt.Chart(t).mark_bar().encode(
        y=alt.Y("label:N", sort=list(t["label"]), title=None, axis=alt.Axis(labelOverlap=False, labelLimit=280)),
        x=alt.X("d:Q", title="higher on best days  (effect size)"),
        color=alt.condition(alt.datum.d > 0, alt.value(GOOD), alt.value(BAD)),
        tooltip=["label:N", "best:Q", "worst:Q", "d:Q"]).properties(height=max(120, 28 * len(t) + 40))


def energy_curve_chart(curve: pd.DataFrame, height: int = 220) -> alt.Chart | None:
    """Average energy for morning, afternoon and evening (columns part, mean, n)."""
    if curve.empty:
        return None
    base = alt.Chart(curve).encode(x=alt.X("part:N", sort=["Morning", "Afternoon", "Evening"], title=None,
                                           axis=alt.Axis(labelAngle=0)))
    line = base.mark_line(point=alt.OverlayMarkDef(size=120), color=GOOD).encode(
        y=alt.Y("mean:Q", scale=alt.Scale(domain=[1, 5]), title="energy (1-5)"), tooltip=["part:N", "mean:Q", "n:Q"])
    text = base.mark_text(dy=-14, fontWeight="bold").encode(y="mean:Q", text=alt.Text("mean:Q", format=".1f"))
    return (line + text).properties(height=height)


def hit_calendar(hits: pd.Series, weeks: int = 12, today=None) -> alt.Chart | None:
    """A weekly grid (like a contribution calendar): green = goal met, red = missed, grey = no data."""
    from datetime import date as _date, timedelta
    today = today or _date.today()
    start = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks - 1)
    seen = {d.date(): v for d, v in hits.items()}
    rows = []
    for i in range((today - start).days + 1):
        d = start + timedelta(days=i)
        v = seen.get(d)
        rows.append({"week": (d - timedelta(days=d.weekday())).isoformat(), "day": d.strftime("%a"), "date": d.isoformat(),
                     "status": "no data" if v is None or pd.isna(v) else "met" if v == 1 else "missed"})
    d = pd.DataFrame(rows)
    if (d["status"] == "no data").all():
        return None
    return alt.Chart(d).mark_rect(cornerRadius=3, stroke="white", strokeWidth=2).encode(
        x=alt.X("week:O", title=None, axis=alt.Axis(labelAngle=0, labelExpr="timeFormat(toDate(datum.value), '%d %b')",
                                                    labelOverlap=True)),
        y=alt.Y("day:O", sort=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], title=None),
        color=alt.Color("status:N", scale=alt.Scale(domain=["met", "missed", "no data"], range=[GOOD, BAD, "#e6e4df"]),
                        legend=alt.Legend(title=None, orient="bottom")),
        tooltip=["date:N", "status:N"]).properties(height=170)


def due_chart(t: pd.DataFrame) -> alt.Chart | None:
    """Days until each check-up is due (left of zero = overdue). Rows without a due date are skipped."""
    d = t.dropna(subset=["days_left"]) if not t.empty else t
    if d.empty:
        return None
    colours = {"overdue": BAD, "due soon": WARN, "ok": GOOD}
    bars = alt.Chart(d).mark_bar().encode(
        y=alt.Y("name:N", sort=list(d["name"]), title=None, axis=alt.Axis(labelOverlap=False, labelLimit=280)), x=alt.X("days_left:Q", title="days until due (negative = overdue)"),
        color=alt.Color("status:N", scale=alt.Scale(domain=list(colours), range=list(colours.values())),
                        legend=alt.Legend(title=None, orient="bottom")), tooltip=["name:N", "next_due:N", "days_left:Q", "status:N"])
    zero = alt.Chart(pd.DataFrame({"z": [0]})).mark_rule(color=MUTED).encode(x="z:Q")
    return (bars + zero).properties(height=max(120, 30 * len(d) + 40))


def experiment_chart(series: pd.DataFrame, base_start, trial_start, trial_end, height: int = 240) -> alt.Chart | None:
    """A metric before and during an experiment: points, the two periods shaded, and each period's average."""
    d = series.dropna()
    if d.empty:
        return None
    d = d.assign(phase=["during" if pd.Timestamp(trial_start) <= t <= pd.Timestamp(trial_end) else "before"
                        for t in d["date"]])
    spans = pd.DataFrame({"start": [pd.Timestamp(base_start), pd.Timestamp(trial_start)],
                          "end": [pd.Timestamp(trial_start), pd.Timestamp(trial_end) + pd.Timedelta(days=1)],
                          "phase": ["before", "during"]})
    means = spans.assign(mean=[d[d["phase"] == p]["value"].mean() for p in spans["phase"]]).dropna()
    colour = alt.Scale(domain=["before", "during"], range=[MUTED, GOOD])
    shade = alt.Chart(spans).mark_rect(opacity=0.10).encode(x="start:T", x2="end:T", color=alt.Color("phase:N", scale=colour, legend=None))
    pts = alt.Chart(d).mark_line(point=True).encode(
        x=alt.X("date:T", title=None), y=alt.Y("value:Q", scale=alt.Scale(zero=False), title=None),
        color=alt.Color("phase:N", scale=colour, legend=alt.Legend(title=None, orient="bottom")), tooltip=["date:T", "value:Q"])
    avg = alt.Chart(means).mark_rule(strokeDash=[5, 3], size=2).encode(
        x="start:T", x2="end:T", y="mean:Q", color=alt.Color("phase:N", scale=colour, legend=None))
    return alt.layer(shade, pts, avg).properties(height=height)


def coverage(cov: pd.DataFrame) -> alt.Chart | None:
    """How many days each metric was found for (a refresh report)."""
    if cov.empty:
        return None
    n = int(cov["Of"].max()) or 1
    d = cov.assign(found=cov["Days with data"] > 0)
    return alt.Chart(d).mark_bar().encode(
        y=alt.Y("Metric:N", sort=None, title=None, axis=alt.Axis(labelOverlap=False, labelLimit=280)),
        x=alt.X("Days with data:Q", scale=alt.Scale(domain=[0, n]), title=f"days with data (of {n})"),
        color=alt.condition(alt.datum.found, alt.value(GOOD), alt.value(BAD)),
        tooltip=["Metric:N", "Days with data:Q"]).properties(height=max(120, 22 * len(d)))
