"""insights.py against data with a known answer: planted relationships, midnight wraps, edge cases."""
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

import insights as ins

TODAY = date(2026, 11, 20)


def frame(n=40, end=TODAY, **cols):
    """n consecutive days ending `end`; each column is a list, a scalar, or a function of the day index (0 = oldest)."""
    df = pd.DataFrame({"date": pd.date_range(end=pd.Timestamp(end), periods=n)})
    for k, v in cols.items():
        df[k] = [v(i) for i in range(n)] if callable(v) else (list(v) if isinstance(v, (list, tuple, np.ndarray)) else v)
    return ins.prepare(df)


# ---------- the frame ----------
def test_prepare_adds_energy_average_and_caffeine_hour():
    df = frame(3, energy_am=[4, None, None], energy_pm=[2, 3, None], energy_eve=[None, 5, None],
               last_caffeine=["14:30", "09:00", None])
    assert df["energy_avg"].iloc[0] == 3.0 and df["energy_avg"].iloc[1] == 4.0 and np.isnan(df["energy_avg"].iloc[2])
    assert df["caffeine_hour"].iloc[0] == 14.5 and df["caffeine_hour"].iloc[1] == 9.0 and np.isnan(df["caffeine_hour"].iloc[2])


def test_prepare_merges_tracker_columns_and_catalog_names_them():
    daily = pd.DataFrame({"date": pd.to_datetime(["2026-11-19", "2026-11-20"]), "steps": [5000, 6000]})
    wide = pd.DataFrame({"date": pd.to_datetime(["2026-11-20"]), "trk_1": [1.0]})
    df = ins.prepare(daily, wide)
    assert list(df["trk_1"].fillna(-1)) == [-1.0, 1.0]
    cat = ins.catalog(pd.DataFrame({"id": [1], "name": ["Meditation"], "kind": ["number"], "unit": ["min"]}))
    assert cat["trk_1"] == {"label": "Meditation", "unit": "min"} and cat["steps"]["label"] == "Steps"
    assert cat["energy_avg"]["label"] == "Energy, day average"


# ---------- goals and streaks ----------
def test_goal_days_marks_hits_misses_and_unknown_days():
    df = frame(4, steps=[9000, 5000, None, 8000], alcohol_units=[0, 2, None, 0])
    assert list(ins.goal_days(df, "steps", "at_least", 8000)) == [1.0, 0.0, pytest.approx(np.nan, nan_ok=True), 1.0]
    assert ins.goal_days(df, "alcohol_units", "at_most", 0).dropna().tolist() == [1.0, 0.0, 1.0]
    assert ins.goal_days(df, "not_a_column", "at_least", 1).empty


def hits(values, end=TODAY):
    idx = pd.date_range(end=pd.Timestamp(end), periods=len(values))
    return pd.Series(values, index=idx, dtype=float)


def test_streak_counts_back_from_today_or_from_yesterday_if_today_is_empty():
    assert ins.streak(hits([0, 1, 1, 1]), TODAY) == 3
    assert ins.streak(hits([1, 1, 1, np.nan]), TODAY) == 3                   # today not logged yet: the streak is alive
    assert ins.streak(hits([1, 1, 0, 1]), TODAY) == 1
    assert ins.streak(hits([1, 1, 1, 0]), TODAY) == 0
    assert ins.streak(hits([1, 1, np.nan, 1]), TODAY) == 1                   # a missing day breaks it
    assert ins.streak(hits([1, 1, 1], end=TODAY - timedelta(days=5)), TODAY) == 0    # it ended long ago
    assert ins.streak(pd.Series(dtype=float), TODAY) == 0


def test_best_streak():
    assert ins.best_streak(hits([1, 1, 0, 1, 1, 1, 0, 1])) == 3
    assert ins.best_streak(hits([1, np.nan, 1, 1])) == 2                     # the gap day breaks the first run
    assert ins.best_streak(hits([0, 0])) == 0 and ins.best_streak(pd.Series(dtype=float)) == 0


def test_goal_summary_counts_this_week_and_last_week():
    steps = [9000] * 7 + [9000, 9000, 5000, 9000, 9000, 9000, 9000]          # prev week all hits; this week 6 of 7... see below
    steps = [9000, 9000, 5000, 5000, 5000, 5000, 5000] + [9000, 9000, 9000, 9000, 9000, 9000, 5000]
    df = frame(14, steps=steps)
    goals = pd.DataFrame({"metric": ["steps"], "direction": ["at_least"], "target": [8000.0]})
    row = ins.goal_summary(df, goals, ins.catalog(), TODAY).iloc[0]
    assert (row["hit"], row["days"], row["prev_hit"], row["prev_days"]) == (6, 7, 2, 7)
    assert row["streak"] == 0 and row["best"] == 6 and row["rate"] == pytest.approx(6 / 7)
    assert "at least 8000" in row["goal"] and "Steps" in row["goal"]


def test_goal_summary_with_no_data_for_the_metric():
    goals = pd.DataFrame({"metric": ["smoking"], "direction": ["at_most"], "target": [0.0]})
    row = ins.goal_summary(frame(5, steps=1), goals, ins.catalog(), TODAY).iloc[0]
    assert row["days"] == 0 and row["rate"] is None and row["streak"] == 0


def test_week_compare_and_week_start():
    df = frame(14, sleep_hours=[6] * 7 + [7.5] * 7, steps=None)
    t = ins.week_compare(df, ["sleep_hours", "steps", "missing"], ins.catalog(), TODAY).set_index("metric")
    assert t.loc["sleep_hours", "this_week"] == 7.5 and t.loc["sleep_hours", "last_week"] == 6
    assert t.loc["sleep_hours", "change"] == 1.5 and list(t.index) == ["sleep_hours"]       # empty / unknown metrics skipped
    assert ins.week_start(date(2026, 11, 20)) == date(2026, 11, 16) and ins.week_start(date(2026, 11, 16)) == date(2026, 11, 16)


# ---------- sleep ----------
def test_sleep_windows_cross_midnight_correctly():
    df = frame(3, bedtime=["23:30", "00:30", "22:00"], wake_time=["06:45", "08:00", "06:00"])
    w = ins.sleep_windows(df, 30, TODAY)
    assert w["start_h"].round(2).tolist() == [5.5, 6.5, 4.0] and w["end_h"].round(2).tolist() == [12.75, 14.0, 12.0]
    assert (w["end_h"] > w["start_h"]).all()
    assert ins.clock_text(5.5) == "23:30" and ins.clock_text(12.75) == "06:45" and ins.clock_text(6.5) == "00:30"
    assert ins.sleep_windows(frame(2, bedtime=None, wake_time="07:00"), 30, TODAY).empty


def test_sleep_regularity_is_not_fooled_by_midnight():
    steady = frame(10, bedtime="23:00", wake_time="07:00")
    r = ins.sleep_regularity(steady, 14, TODAY)
    assert r["bed_sd_min"] == 0 and r["label"] == "very regular" and r["bed_mean"] == "23:00" and r["wake_mean"] == "07:00"
    straddle = frame(10, bedtime=["23:30", "00:30"] * 5, wake_time="07:00")              # 30 minutes either side of midnight
    assert ins.sleep_regularity(straddle, 14, TODAY)["bed_sd_min"] == pytest.approx(30, abs=0.1)   # not ~11 hours
    wild = frame(10, bedtime=["22:00", "02:00"] * 5, wake_time="07:00")
    assert ins.sleep_regularity(wild, 14, TODAY)["label"] == "irregular"
    assert ins.sleep_regularity(frame(3, bedtime="23:00", wake_time="07:00"), 14, TODAY) is None   # too few nights


def test_social_jetlag_is_the_later_weekend_midpoint():
    days = pd.date_range(end=pd.Timestamp(TODAY), periods=14)
    bed = ["01:00" if d.weekday() >= 5 else "23:00" for d in days]                        # 2 hours later on weekends
    wake = ["09:00" if d.weekday() >= 5 else "07:00" for d in days]
    r = ins.sleep_regularity(frame(14, bedtime=bed, wake_time=wake), 14, TODAY)
    assert r["jetlag_min"] == pytest.approx(120, abs=0.1)
    mon_fri = date(2026, 11, 13)                                                          # five weekdays, no weekend yet
    assert ins.sleep_regularity(frame(5, end=mon_fri, bedtime="23:00", wake_time="07:00"), 14, mon_fri)["jetlag_min"] is None


def test_sleep_debt():
    d = ins.sleep_debt(frame(3, sleep_hours=[6, 7, 9]), 8, 7, TODAY)
    assert d["debt"] == 3 and d["nights"] == 3 and d["average"] == pytest.approx(22 / 3)       # a long night does not pay it off
    assert ins.sleep_debt(frame(3, sleep_hours=None), 8, 7, TODAY) is None


# ---------- substances ----------
def test_days_since_and_weekly_totals():
    df = frame(10, alcohol_units=[0, 0, 3, 0, 0, 0, 0, 0, 0, 0])
    assert ins.days_since(df, "alcohol_units", TODAY) == 7
    assert ins.days_since(frame(5, alcohol_units=0), "alcohol_units", TODAY) is None          # never
    assert ins.days_since(frame(5, steps=1), "alcohol_units", TODAY) is None
    df2 = frame(14, alcohol_units=[1] * 14)
    w = ins.weekly_totals(df2, "alcohol_units", 4, TODAY)
    assert w["total"].sum() == 14 and (w["week"].dt.weekday == 0).all()                       # weeks start on Monday
    assert ins.weekly_totals(df2, "nothing", 4, TODAY).empty


# ---------- baselines ----------
def test_baseline_flags_a_value_outside_your_own_normal():
    rng = np.random.default_rng(3)
    normal = list(60 + rng.normal(0, 2, 29))
    for latest, status, worrying in ((72, "high", True), (48, "low", False), (60.5, "normal", False)):
        b = ins.baseline(frame(30, resting_hr=normal + [latest]), "resting_hr")
        assert b["status"] == status and b["worrying"] is worrying
        assert b["n"] == 28 and b["lo"] < b["mean"] < b["hi"]                       # the 28 days before the latest value
    flat = ins.baseline(frame(30, hrv_ms=[50.0] * 29 + [30.0]), "hrv_ms")                          # a perfectly constant history
    assert np.isfinite(flat["z"]) and flat["sd"] > 0 and flat["status"] == "low"                  # no divide-by-zero
    low_hrv = ins.baseline(frame(30, hrv_ms=list(50 + rng.normal(0, 2, 29)) + [38.0]), "hrv_ms")
    assert low_hrv["status"] == "low" and low_hrv["worrying"] is True                              # low HRV is the worrying side


def test_baseline_needs_enough_history():
    assert ins.baseline(frame(8, resting_hr=60), "resting_hr") is None
    assert ins.baseline(frame(30, other=1), "resting_hr") is None


def test_the_early_warning_needs_both_signs_and_recent_data():
    rng = np.random.default_rng(4)
    hr = list(60 + rng.normal(0, 1.5, 29)) + [70]
    hrv = list(55 + rng.normal(0, 2, 29)) + [38]
    both = ins.baseline_table(frame(30, resting_hr=hr, hrv_ms=hrv), ins.catalog())
    assert "resting heart rate is well above" in ins.early_warning(both, TODAY)
    assert "not a diagnosis" in ins.early_warning(both, TODAY)
    only_hr = ins.baseline_table(frame(30, resting_hr=hr, hrv_ms=[55.0] * 30), ins.catalog())
    assert ins.early_warning(only_hr, TODAY) is None
    assert ins.early_warning(both, TODAY + timedelta(days=10)) is None                             # data too old to act on
    assert ins.early_warning(pd.DataFrame(), TODAY) is None


def test_rolling_band_columns():
    b = ins.rolling_band(frame(40, resting_hr=lambda i: 60 + i % 3), "resting_hr")
    assert {"date", "value", "mean", "lo", "hi"} <= set(b.columns) and (b["lo"] < b["hi"]).all()


# ---------- correlations ----------
def test_spearman_and_permutation_p():
    x = np.arange(40)
    assert ins.spearman(x, x * 2 + 1) == pytest.approx(1.0) and ins.spearman(x, -x) == pytest.approx(-1.0)
    assert ins.spearman([1, 1, 1, 1], [1, 2, 3, 4]) is None and ins.spearman([1, 2], [1, 2]) is None
    assert ins.perm_p(x, x * 2) < 0.01
    assert ins.perm_p(x, x * 2, seed=7) == ins.perm_p(x, x * 2, seed=7)                              # reproducible
    assert ins.perm_p([1, 1, 1], [1, 2, 3]) is None


def test_a_planted_relationship_is_found_and_noise_is_not():
    rng = np.random.default_rng(1)
    steps = rng.uniform(2000, 12000, 80)
    df = frame(80, steps=steps, sleep_hours=steps / 3000 + rng.normal(0, 0.3, 80), noise=rng.normal(0, 1, 80))
    got = ins.correlations(df, "sleep_hours", [("steps", 0), ("noise", 0)]).set_index("predictor")
    assert got.loc["steps", "r"] > 0.8 and bool(got.loc["steps", "significant"]) and got.loc["steps", "strength"] == "strong"
    assert not bool(got.loc["noise", "significant"]) and abs(got.loc["noise", "r"]) < 0.3
    assert list(ins.correlations(df, "sleep_hours", [("noise", 0), ("steps", 0)])["predictor"]) == ["steps", "noise"]   # strongest first


def test_lag_means_the_predictor_of_yesterday():
    rng = np.random.default_rng(2)
    drinks = rng.integers(0, 4, 80).astype(float)
    hrv = np.concatenate([[50], 60 - 5 * drinks[:-1]]) + rng.normal(0, 1, 80)         # HRV falls the day AFTER drinking
    df = frame(80, alcohol_units=drinks, hrv_ms=hrv)
    lag1 = ins.correlations(df, "hrv_ms", [("alcohol_units", 1)]).iloc[0]
    lag0 = ins.correlations(df, "hrv_ms", [("alcohol_units", 0)]).iloc[0]
    assert lag1["r"] < -0.8 and lag1["significant"] and abs(lag0["r"]) < 0.3
    assert "After days with more alcohol" in ins.sentence(lag1, "HRV", "Alcohol") and "lower" in ins.sentence(lag1, "HRV", "Alcohol")


def test_too_few_days_or_constant_columns_are_skipped():
    df = frame(10, steps=lambda i: i, sleep_hours=lambda i: i)
    assert ins.correlations(df, "sleep_hours", [("steps", 0)]).empty                              # fewer than 14 days
    df2 = frame(30, steps=5000, sleep_hours=lambda i: i % 5)
    assert ins.correlations(df2, "sleep_hours", [("steps", 0)]).empty                             # nothing varies
    assert ins.correlations(df2, "sleep_hours", [("missing", 0)]).empty


def test_correlation_wording():
    row = {"r": 0.42, "n": 38, "lag": 0, "strength": "moderate"}
    s = ins.sentence(row, "Sleep", "Steps")
    assert s.startswith("On days with more steps") and "higher" in s and "+0.42" in s and "38 days" in s
    assert "lower" in ins.sentence({**row, "r": -0.5}, "Sleep", "Alcohol")
    late = ins.sentence({**row, "r": -0.4, "lag": 1}, "Sleep quality", "", phrase="a later last coffee or tea")
    assert late.startswith("After days with a later last coffee or tea, the next day your sleep quality tended to be lower")
    assert [ins.strength(r) for r in (0.1, 0.3, -0.5, 0.9)] == ["weak", "mild", "moderate", "strong"]


# ---------- best days versus the rest ----------
def test_best_days_differ_from_worst_days_in_the_planted_way():
    rng = np.random.default_rng(5)
    steps = rng.uniform(2000, 12000, 60)
    df = frame(60, steps=steps, energy_pm=np.clip(np.round(steps / 3000 + rng.normal(0, 0.4, 60)), 1, 5), noise=rng.normal(0, 1, 60))
    t = ins.best_vs_worst(df, ["steps", "noise"]).set_index("metric")
    assert t.loc["steps", "best"] > t.loc["steps", "worst"] + 3000 and t.loc["steps", "d"] > 1.5
    assert abs(t.loc["noise", "d"]) < 1.0 and list(ins.best_vs_worst(df, ["noise", "steps"])["metric"])[0] == "steps"


def test_best_vs_worst_falls_back_to_mood_and_needs_enough_days():
    rng = np.random.default_rng(6)
    steps = rng.uniform(2000, 12000, 40)
    mood = np.clip(np.round(steps / 3000), 1, 5)
    assert not ins.best_vs_worst(frame(40, steps=steps, mood=mood), ["steps"]).empty               # no energy ratings: mood is used
    assert ins.best_vs_worst(frame(12, steps=1, mood=3), ["steps"]).empty


# ---------- labs against habits ----------
def flagged_for(name, dates, values):
    return pd.DataFrame({"name": name, "test_date": pd.to_datetime(dates), "value": values, "flag": "Normal"})


def test_lab_vs_habits_averages_the_90_days_before_each_test():
    df = frame(200, end=date(2026, 11, 20), steps=lambda i: 4000 if i < 100 else 9000)
    fl = flagged_for("LDL", ["2026-06-01", "2026-11-15"], [130, 100])
    t = ins.lab_vs_habits(df, fl, "LDL", ["steps"], window_days=90)
    assert t["steps"].round().tolist() == [4000, 9000] and t["value"].tolist() == [130, 100]
    assert ins.lab_vs_habits(df.iloc[150:], fl, "LDL", ["steps"], min_days=40)["steps"].isna().iloc[0]    # too few days before test 1
    assert ins.lab_vs_habits(df, fl, "Other", ["steps"]).empty


def test_lab_habit_correlation_needs_several_tests():
    t = pd.DataFrame({"test_date": pd.date_range("2024-01-01", periods=6, freq="120D"), "value": [140, 135, 128, 120, 111, 100],
                      "flag": "x", "steps": [3000, 4000, 5000, 6000, 8000, 9500]})
    c = ins.lab_habit_correlations(t)
    assert c.iloc[0]["habit"] == "steps" and c.iloc[0]["r"] == pytest.approx(-1.0)
    assert ins.lab_habit_correlations(t.head(4)).empty


# ---------- experiments ----------
def exp(**kw):
    return {"start_date": "2026-11-06", "days": 14, "metric": "energy_pm", "stopped_on": None, **kw}


def test_a_finished_experiment_with_a_real_change():
    rng = np.random.default_rng(7)
    vals = list(2.5 + rng.normal(0, 0.2, 14)) + list(3.4 + rng.normal(0, 0.2, 14))       # 14 days before, 14 during
    df = frame(28, end=date(2026, 11, 19), energy_pm=vals)                                # 23 Oct - 19 Nov
    r = ins.evaluate_experiment(df, exp(), date(2026, 11, 25))
    assert r["state"] == "finished" and r["n_base"] == 14 and r["n_trial"] == 14
    assert r["change"] == pytest.approx(0.9, abs=0.25) and r["p"] < 0.05 and "higher" in r["verdict"]
    assert "cannot prove" in r["verdict"]


def test_an_experiment_with_no_change_says_so():
    rng = np.random.default_rng(8)
    df = frame(28, end=date(2026, 11, 19), energy_pm=list(3 + rng.normal(0, 0.3, 28)))
    r = ins.evaluate_experiment(df, exp(), date(2026, 11, 25))
    assert r["p"] > 0.1 and r["verdict"].startswith("No clear change")


def test_a_running_experiment_reports_progress_and_waits_for_data():
    df = frame(20, energy_pm=3.0)
    r = ins.evaluate_experiment(df, exp(start_date="2026-11-16", days=14), TODAY)           # day 5 of 14
    assert r["state"] == "running" and r["day"] == 5 and r["p"] is None                       # no verdict while it is running
    assert r["verdict"].startswith("In progress: day 5 of 14") and "fair comparison" in r["verdict"]
    nothing = ins.evaluate_experiment(frame(20, energy_pm=None), exp(start_date="2026-11-16", days=14), TODAY)
    assert nothing["verdict"] == "Not enough readings yet."


def test_a_stopped_experiment_and_an_unknown_metric():
    df = frame(28, end=date(2026, 11, 19), energy_pm=3.0)
    assert ins.evaluate_experiment(df, exp(stopped_on="2026-11-10"), date(2026, 11, 25))["state"] == "stopped"
    assert ins.evaluate_experiment(df, exp(stopped_on="2026-11-10"), date(2026, 11, 25))["n_trial"] == 5   # 6-10 Nov
    assert ins.evaluate_experiment(df, exp(stopped_on=float("nan")), date(2026, 11, 25))["state"] == "finished"   # NaN = not stopped
    r = ins.evaluate_experiment(df, exp(metric="nope"), date(2026, 11, 25))
    assert r["n_base"] == 0 and r["change"] is None
    assert ins.perm_p_two_sample([1, 2], [3, 4]) is None


# ---------- energy ----------
def test_energy_curve_and_dip():
    df = frame(20, energy_am=4, energy_pm=2, energy_eve=3)
    c = ins.energy_curve(df, 30, TODAY)
    assert c["part"].tolist() == ["Morning", "Afternoon", "Evening"] and c["mean"].tolist() == [4, 2, 3] and c["n"].tolist() == [20] * 3
    msg = ins.energy_dip(c)
    assert "lowest in the afternoon" in msg and "highest in the morning" in msg
    assert ins.energy_dip(ins.energy_curve(frame(20, energy_am=3, energy_pm=3, energy_eve=3.2), 30, TODAY)) is None   # flat
    assert ins.energy_dip(pd.DataFrame(columns=["part", "mean", "n"])) is None
    assert ins.energy_curve(frame(5, steps=1), 30, TODAY).empty


def ids(df, today=TODAY, **kw):
    return {b["id"] for b in ins.energy_boosters(ins.prepare(df), today, **kw)}


def test_each_booster_appears_only_when_your_numbers_call_for_it():
    n = 14
    good = dict(sleep_hours=8.0, water_l=2.5, steps=9000, sun_min=30, alcohol_units=0, sugary_drinks=0, stress=2,
                energy_am=4, energy_pm=4, bedtime="23:00", wake_time="07:00", last_caffeine="11:00", nap_min=0)
    assert ids(frame(n, **good)) == set()                                                   # nothing to suggest
    cases = {"sleep": dict(sleep_hours=6.0), "water": dict(water_l=1.2), "walk": dict(steps=3500),
             "light": dict(sun_min=3), "caffeine": dict(last_caffeine="17:30"), "alcohol": dict(alcohol_units=2),
             "sugar": dict(sugary_drinks=2), "nap": dict(nap_min=60), "stress": dict(stress=5),
             "dip": dict(energy_am=5, energy_pm=3), "recovery": dict(body_battery_max=40),
             "regular": dict(bedtime=["21:30", "01:30"] * 7)}
    for key, change in cases.items():
        assert key in ids(frame(n, **{**good, **change})), key


def test_boosters_explain_themselves_and_offer_an_experiment():
    b = ins.energy_boosters(frame(14, sleep_hours=6.0, water_l=2.5, steps=9000), TODAY)
    sleep = next(x for x in b if x["id"] == "sleep")
    assert "6.0 h" in sleep["why"] and sleep["action"]
    assert sleep["experiment"] == {"name": "Sleep a little longer", "metric": "energy_am", "change": "Bed 30 minutes earlier"}
    assert ins.energy_boosters(frame(3, sleep_hours=5.0), TODAY) == []                       # too little data to say anything


def test_right_now_follows_the_clock_and_what_is_logged():
    assert "morning" in ins.right_now(8, {})["title"] and "morning" in ins.right_now(8, {"energy_am": None})["title"]
    assert ins.right_now(8, {"energy_am": 4})["title"] == "Morning light"
    assert ins.right_now(11, {"water_l": 0.2})["title"] == "Drink a glass of water"
    assert ins.right_now(11, {"water_l": 1.5})["title"] == "Plan your lunch walk"
    assert "dip" in ins.right_now(15, None)["title"]
    assert "evening" in ins.right_now(19, {})["title"] and ins.right_now(19, {"energy_eve": 3})["title"] == "Wind down"
    assert "23:00" in ins.right_now(22, None, "23:00")["text"]
    assert len(ins.DAILY_PLAN) >= 6 and all(len(x) == 3 for x in ins.DAILY_PLAN)


# ---------- the care calendar ----------
def test_add_months_clamps_to_the_end_of_the_month():
    assert ins.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert ins.add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert ins.add_months(date(2026, 11, 20), 6) == date(2027, 5, 20) and ins.add_months(date(2026, 3, 15), 12) == date(2027, 3, 15)


def test_checkup_statuses_and_sorting():
    cks = pd.DataFrame({"id": [1, 2, 3, 4, 5], "name": ["Eye", "Dental", "Flu", "HbA1c", "Check-up"],
                        "every_months": [12, 6, 12, 12, 12],
                        "last_done": ["2025-01-10", "2026-06-01", "2025-12-05", None, None],
                        "lab_name": ["", "", "", "HbA1c", ""], "note": ["", "", "", "", ""], "active": 1})
    fl = pd.DataFrame({"name": ["HbA1c"], "test_date": pd.to_datetime(["2026-11-01"])})
    t = ins.checkups_table(cks, fl, TODAY).set_index("name")
    assert t.loc["Eye", "status"] == "overdue" and t.loc["Eye", "days_left"] < 0
    assert t.loc["Flu", "status"] == "due soon" and t.loc["Flu", "next_due"] == date(2026, 12, 5)
    assert t.loc["Dental", "status"] == "due soon" and t.loc["Dental", "next_due"] == date(2026, 12, 1)       # 11 days away
    assert t.loc["HbA1c", "status"] == "ok" and t.loc["HbA1c", "source"] == "lab result" and t.loc["HbA1c", "last_done"] == date(2026, 11, 1)
    assert t.loc["Check-up", "status"] == "never done" and t.loc["Check-up", "last_done"] is None
    order = list(ins.checkups_table(cks, fl, TODAY)["status"])
    assert order == ["overdue", "never done", "due soon", "due soon", "ok"]


def test_a_newer_lab_result_beats_an_older_marked_date():
    cks = pd.DataFrame({"id": [1], "name": ["Lipids"], "every_months": [12], "last_done": ["2024-01-01"],
                        "lab_name": ["LDL"], "note": [""], "active": 1})
    fl = pd.DataFrame({"name": ["LDL"], "test_date": pd.to_datetime(["2026-09-01"])})
    t = ins.checkups_table(cks, fl, TODAY).iloc[0]
    assert t["last_done"] == date(2026, 9, 1) and t["status"] == "ok"
    marked_newer = cks.assign(last_done="2026-10-15")
    assert ins.checkups_table(marked_newer, fl, TODAY).iloc[0]["source"] == "marked done"
    assert ins.checkups_table(cks.iloc[0:0], fl, TODAY).empty


def test_empty_database_text_columns_come_back_as_nan_and_must_not_crash():
    """pandas hands back NaN, not None, for an empty text column: last_done and stopped_on are exactly that."""
    cks = pd.DataFrame({"id": [1], "name": ["Eye"], "every_months": [12], "last_done": [float("nan")], "lab_name": [""],
                        "note": [""], "active": 1})
    assert ins.checkups_table(cks, pd.DataFrame(), TODAY).iloc[0]["status"] == "never done"
    assert ins._day_or_none(float("nan")) is None and ins._day_or_none("") is None and ins._day_or_none(None) is None
    assert ins._day_or_none("2026-11-20") == date(2026, 11, 20)


# ---------- readable numbers and goal wording ----------
def test_card_numbers_are_readable():
    assert ins.fmt_value(5841.0, "steps") == "5,841 steps" and ins.fmt_value(6.9, "h") == "6.9 h"
    assert ins.fmt_value(20.0, "min") == "20 min" and ins.fmt_value(2.6, "1-5") == "2.6 / 5" and ins.fmt_value(58, "0-100") == "58 / 100"
    assert ins.fmt_value(None) == "-" and ins.fmt_value(float("nan"), "kg") == "-" and ins.fmt_value(2.0, "") == "2"
    assert ins.fmt_delta(-1662.4) == "-1,662" and ins.fmt_delta(2.14) == "+2.1" and ins.fmt_delta(-0.2) == "-0.2"
    assert ins.fmt_delta(0.01) == "no change" and ins.fmt_delta(None) is None and ins.fmt_delta(float("nan")) is None


def test_goal_wording_for_trackers_and_numbers():
    cat = ins.catalog(pd.DataFrame({"id": [1], "name": ["Walk after lunch"], "kind": ["yesno"], "unit": [""]}))
    assert ins.goal_text("trk_1", "at_least", 1, cat) == "Walk after lunch: done"
    assert ins.goal_text("trk_1", "at_most", 0, cat) == "Walk after lunch: not done"       # the goal is to NOT do it
    assert ins.goal_text("steps", "at_least", 8000, cat) == "Steps: at least 8000 steps"
    assert ins.goal_text("alcohol_units", "at_most", 0, cat) == "Alcohol: at most 0 units"
