"""Every chart builder compiles to a valid Vega-Lite spec, including on awkward data."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

import analytics as an
import db
import plots


def days(n=10, **cols):
    d = pd.DataFrame({"date": pd.date_range("2026-11-01", periods=n)})
    for k, v in cols.items():
        d[k] = v if not callable(v) else [v(i) for i in range(n)]
    return d


def spec(chart):
    return chart.to_dict()                      # raises if the spec is invalid


def test_line_bars_and_average():
    d = days(weight=lambda i: 80 + i * 0.1)
    assert spec(plots.line(d, "date", "weight", "Weight", "kg", average=7))["layer"]
    assert spec(plots.line(d, "date", "weight"))                              # no average, no title
    assert spec(plots.bars(d, "date", "weight", "Weight", "kg"))
    assert plots.line(d.assign(weight=np.nan), "date", "weight") is None       # nothing to draw
    assert plots.bars(d.iloc[0:0], "date", "weight") is None
    assert spec(plots.line(d.iloc[:1], "date", "weight", average=7))           # a single reading is fine


def test_multi_line_and_stacked():
    d = days(sys=lambda i: 120 + i, dia=lambda i: 80 + i)
    c = plots.multi_line(d, "date", {"sys": ("Systolic", plots.BAD), "dia": ("Diastolic", plots.BLUE), "gone": ("x", "#000")},
                         "Blood pressure", "mmHg")
    assert spec(c)
    assert plots.multi_line(d, "date", {"gone": ("x", "#000")}) is None
    s = days(deep=lambda i: 80, light=lambda i: 240, rem=lambda i: 70, awake=lambda i: np.nan)
    assert spec(plots.stacked_bars(s, "date", {"deep": ("Deep", "#1"), "light": ("Light", "#2"), "rem": ("REM", "#3"),
                                               "awake": ("Awake", "#4")}, "Sleep stages", "min"))
    assert plots.stacked_bars(s, "date", {"nothing": ("n", "#0")}) is None


def test_day_curve():
    d = pd.DataFrame({"time": pd.date_range("2026-11-10 06:00", periods=30, freq="2min"), "value": np.linspace(55, 120, 30)})
    assert len(spec(plots.day_curve(d, "HR", rule=58))["layer"]) == 2
    assert spec(plots.day_curve(d))
    assert plots.day_curve(d.iloc[0:0]) is None


@pytest.fixture
def labs(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    p = db.create_user("Me")
    ldl = db.add_parameter("LDL", "Lipids", "mg/dL", None, 100, p)              # one-sided: up to
    hdl = db.add_parameter("HDL", "Lipids", "mg/dL", 40, None, p)               # one-sided: and above
    tsh = db.add_parameter("TSH", "Thyroid", "uIU/mL", 0.4, 4.0, p)             # two-sided
    none = db.add_parameter("Mystery", "Other", "x", path=p)                    # no range at all
    db.set_range(ldl, None, 130, "1900-01-01", False, p)
    db.set_range(ldl, None, 100, "2026-01-01", True, p)                         # range history
    db.save_report("2025-06-01", {ldl: 120, hdl: 38, tsh: 2.4, none: 5}, path=p)
    db.save_report("2026-06-01", {ldl: 120, hdl: 45, tsh: 5.1, none: 6}, path=p)
    return an.labs_flagged(p)


def test_range_position_covers_one_sided_two_sided_and_no_range(labs):
    latest = an.latest_labs(labs)
    c = plots.range_position(latest)
    d = spec(c)
    rows = [r for r in d["datasets"].values()][0]
    assert {r["name"] for r in rows} == {"LDL", "HDL", "TSH"}                    # the parameter with no range is left out
    by = {r["name"]: r for r in rows}
    assert by["TSH"]["pos"] == pytest.approx((5.1 - 0.4) / 3.6) and by["TSH"]["flag"] == "High"
    assert by["LDL"]["pos"] == pytest.approx(1.2) and by["HDL"]["pos"] == pytest.approx(45 / 40)
    assert by["HDL"]["b0"] == 1.0                                                  # 'and above': the band starts at the limit
    only = plots.range_position(latest, only_outside=True)
    assert {r["name"] for r in list(spec(only)["datasets"].values())[0]} == {"LDL", "TSH"}
    assert plots.range_position(latest[latest["name"] == "Mystery"]) is None


def test_position_maths():
    assert plots._position(5, 0, 10) == (0.5, 0.0, 1.0)
    assert plots._position(150, None, 100) == (1.5, 0.0, 1.0)
    assert plots._position(30, 40, None) == (0.75, 1.0, None)
    assert plots._position(5, None, None) is None and plots._position(5, float("nan"), float("nan")) is None


def test_lab_grid_small_multiples_follow_range_history(labs):
    c = plots.lab_grid(labs)
    d = spec(c)
    assert len(d["concat"]) == 4 and d["columns"] == 3                              # one small chart per parameter
    only = plots.lab_grid(labs, names=["LDL"])
    ldl = spec(only)["concat"][0]
    assert "layer" in ldl                                                            # band + line + dots
    assert plots.lab_grid(labs.iloc[0:0]) is None
    assert plots.lab_grid(labs, names=["nope"]) is None


def test_a_single_result_still_draws(labs):
    one = labs[labs["test_date"] == labs["test_date"].min()]
    assert spec(plots.lab_grid(one))


def test_coverage_chart():
    cov = pd.DataFrame([{"Metric": "Steps", "Days with data": 6, "Of": 7}, {"Metric": "HRV", "Days with data": 0, "Of": 7}])
    assert spec(plots.coverage(cov))
    assert plots.coverage(cov.iloc[0:0]) is None


# ---------- lab_trend (the full-size chart that used to be built by hand in app.py) ----------
def test_lab_trend_draws_results_and_the_range_band(labs):
    ldl = labs[labs["name"] == "LDL"]
    ranges = pd.DataFrame({"effective_from": ["1900-01-01", "2026-01-01"], "low": [np.nan, np.nan], "high": [130.0, 100.0]})
    d = spec(plots.lab_trend(ldl, ranges))
    assert len(d["layer"]) == 3                                                    # band, line, dots
    datasets = list(d["datasets"].values())
    band = next(rows for rows in datasets if rows and "end" in rows[0])            # the range band: one segment per range
    assert [r["high"] for r in band] == [130.0, 100.0]                              # it follows the range change
    assert band[0]["end"].startswith(band[1]["start"][:10])                         # ...the first runs up to the second
    assert all(r["low"] < r["high"] for r in band)                                  # the band is never upside down
    assert all(r["low"] < 100 for r in band)                                        # an open lower bound reaches the axis


def test_lab_trend_edge_cases(labs):
    one = labs[(labs["name"] == "TSH") & (labs["test_date"] == labs["test_date"].min())]
    assert spec(plots.lab_trend(one, pd.DataFrame({"effective_from": ["1900-01-01"], "low": [0.4], "high": [4.0]})))
    assert spec(plots.lab_trend(one, pd.DataFrame(columns=["effective_from", "low", "high"])))   # no range: still plots
    assert plots.lab_trend(labs.iloc[0:0], pd.DataFrame(columns=["effective_from", "low", "high"])) is None
    open_ended = pd.DataFrame({"effective_from": ["1900-01-01"], "low": [40.0], "high": [np.nan]})
    assert spec(plots.lab_trend(labs[labs["name"] == "HDL"], open_ended))


def test_lab_trend_band_is_never_inverted_whatever_the_results_and_limits():
    """The bug: results above 'up to 100' made the axis start above the limit, so the band came out upside down."""
    base = {"unit": "u", "range": "r", "flag": "x"}
    cases = [([120, 125], [(np.nan, 100.0)]), ([5, 6], [(10.0, np.nan)]), ([50, 55], [(40.0, 60.0)]),
             ([1, 2], [(40.0, 60.0)]), ([200, 210], [(40.0, 60.0)]), ([0.2, 0.3], [(np.nan, 0.1)])]
    for values, limits in cases:
        g = pd.DataFrame({"test_date": pd.to_datetime(["2025-06-01", "2026-06-01"]), "value": values,
                          "low": limits[0][0], "high": limits[0][1], **base})
        r = pd.DataFrame({"effective_from": ["1900-01-01"], "low": [limits[0][0]], "high": [limits[0][1]]})
        band = next(rows for rows in spec(plots.lab_trend(g, r))["datasets"].values() if rows and "end" in rows[0])
        assert all(seg["low"] < seg["high"] for seg in band), (values, limits, band)


# ================= charts for the weekly review, insights, energy and care pages =================
def test_sleep_window_chart():
    w = pd.DataFrame({"date": pd.date_range("2026-11-10", periods=5), "start_h": [5.5, 6.5, 5.0, 6.0, 5.5], "end_h": [12.75, 14.0, 12.0, 13.0, 12.5]})
    d = spec(plots.sleep_window_chart(w))
    assert "labelExpr" in str(d) and d["encoding"]["x2"]["field"] == "end_h"
    assert plots.sleep_window_chart(w.iloc[0:0]) is None
    late = w.assign(end_h=[30.0] * 5)                                                    # a sleep running past 24 hours still fits
    assert spec(plots.sleep_window_chart(late))["encoding"]["x"]["scale"]["domain"][1] == 30.0


def test_weekly_baseline_and_scatter_charts():
    totals = pd.DataFrame({"week": pd.date_range("2026-10-05", periods=4, freq="7D"), "total": [3, 0, 7, 2], "days": [7, 7, 7, 5]})
    assert spec(plots.weekly_bars(totals, "units")) and plots.weekly_bars(totals.iloc[0:0]) is None
    band = pd.DataFrame({"date": pd.date_range("2026-10-01", periods=20), "value": np.linspace(55, 65, 20), "mean": 60.0,
                         "sd": 2.0, "lo": 58.0, "hi": 62.0})
    assert len(spec(plots.baseline_chart(band, "bpm"))["layer"]) == 3 and plots.baseline_chart(band.iloc[0:0]) is None
    pairs = pd.DataFrame({"x": np.arange(30.0), "y": np.arange(30.0) * 2 + 1})
    assert spec(plots.scatter_trend(pairs, "Steps", "Sleep")) and plots.scatter_trend(pairs.head(2), "a", "b") is None


def test_correlation_and_best_worst_charts():
    c = pd.DataFrame({"label": ["Steps", "Alcohol", "Water"], "r": [0.5, -0.4, 0.05], "significant": [True, True, False],
                      "n": [40, 40, 40], "p": [0.001, 0.01, 0.8]})
    d = spec(plots.corr_bars(c))
    assert d["encoding"]["x"]["scale"]["domain"] == [-1, 1]
    kinds = {r["kind"] for r in next(iter(d["datasets"].values()))}
    assert kinds == {"clear, same direction", "clear, opposite", "not clear"}
    assert plots.corr_bars(c.iloc[0:0]) is None
    t = pd.DataFrame({"label": ["Steps", "Alcohol"], "d": [1.2, -0.8], "best": [9000, 1], "worst": [4000, 3]})
    assert spec(plots.best_worst_bars(t)) and plots.best_worst_bars(t.iloc[0:0]) is None


def test_energy_curve_and_hit_calendar_and_due_chart():
    curve = pd.DataFrame({"part": ["Morning", "Afternoon", "Evening"], "mean": [4.0, 2.5, 3.0], "n": [20, 20, 18]})
    assert len(spec(plots.energy_curve_chart(curve))["layer"]) == 2 and plots.energy_curve_chart(curve.iloc[0:0]) is None
    hits = pd.Series([1.0, 0.0, np.nan, 1.0], index=pd.date_range("2026-11-17", periods=4))
    d = spec(plots.hit_calendar(hits, 12, date(2026, 11, 20)))
    statuses = {r["status"] for r in next(iter(d["datasets"].values()))}
    assert statuses == {"met", "missed", "no data"}
    assert plots.hit_calendar(pd.Series(dtype=float), 12, date(2026, 11, 20)) is None
    t = pd.DataFrame({"name": ["Eye", "Dental", "New"], "days_left": [-30, 10, None], "status": ["overdue", "due soon", "never done"],
                      "next_due": ["2026-10-21", "2026-12-01", None]})
    due = spec(plots.due_chart(t))
    assert len(due["layer"]) == 2 and len(next(iter(due["datasets"].values()))) == 2           # the never-done row is left out
    assert plots.due_chart(t.iloc[[2]]) is None and plots.due_chart(t.iloc[0:0]) is None


def test_experiment_chart_shades_before_and_during():
    s = pd.DataFrame({"date": pd.date_range("2026-10-23", periods=28), "value": [2.5] * 14 + [3.4] * 14})
    d = spec(plots.experiment_chart(s, "2026-10-23", "2026-11-06", "2026-11-19"))
    assert len(d["layer"]) == 3
    datasets = list(d["datasets"].values())
    means = next(rows for rows in datasets if rows and "mean" in rows[0])
    assert [round(m["mean"], 1) for m in means] == [2.5, 3.4]                                  # one average per period
    assert plots.experiment_chart(s.assign(value=np.nan), "2026-10-23", "2026-11-06", "2026-11-19") is None


def test_every_category_label_is_shown_not_every_other_one():
    """The correlation chart used to drop alternate labels, hiding which bar was which."""
    c = pd.DataFrame({"label": [f"Metric {i}" for i in range(12)], "r": np.linspace(0.5, -0.5, 12),
                      "significant": [True] * 12, "n": 40, "p": 0.01})
    assert spec(plots.corr_bars(c))["encoding"]["y"]["axis"]["labelOverlap"] is False
    t = pd.DataFrame({"label": ["A", "B"], "d": [1.0, -1.0], "best": [1, 2], "worst": [2, 1]})
    assert spec(plots.best_worst_bars(t))["encoding"]["y"]["axis"]["labelOverlap"] is False
    due = pd.DataFrame({"name": ["Eye"], "days_left": [-3], "status": ["overdue"], "next_due": ["2026-11-01"]})
    assert spec(plots.due_chart(due))["layer"][0]["encoding"]["y"]["axis"]["labelOverlap"] is False
    cov = pd.DataFrame([{"Metric": "Steps", "Days with data": 3, "Of": 7}])
    assert spec(plots.coverage(cov))["encoding"]["y"]["axis"]["labelOverlap"] is False
    curve = pd.DataFrame({"part": ["Morning", "Afternoon", "Evening"], "mean": [4.0, 2.5, 3.0], "n": [20, 20, 18]})
    assert spec(plots.energy_curve_chart(curve))["layer"][0]["encoding"]["x"]["axis"]["labelAngle"] == 0     # horizontal labels
