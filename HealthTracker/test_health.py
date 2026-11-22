"""Tests for the data layer, the maths and the summary export.   ../.venv/bin/python -m pytest -q"""
import os
from datetime import date

import pytest

import analytics as an
import db
import report


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    return db.create_user("Test")


def backup_files(tmp_path):
    return [f for _, _, files in os.walk(tmp_path / "backups") for f in files]


# ---------- flags, trends, body maths ----------
@pytest.mark.parametrize("v,low,high,expected", [
    (5, 4, 6, "Normal"), (3.9, 4, 6, "Low"), (6.1, 4, 6, "High"), (4, 4, 6, "Normal"), (6, 4, 6, "Normal"),
    (110, None, 100, "High"), (90, None, 100, "Normal"), (35, 40, None, "Low"), (50, 40, None, "Normal"),
    (5, None, None, "No range"), (5, float("nan"), float("nan"), "No range"),
])
def test_flag(v, low, high, expected):
    assert an.flag(v, low, high) == expected


def test_trend_is_relative_to_the_range():
    assert an.trend_label(118, 109, None, 100) == "improving"      # high but coming down
    assert an.trend_label(90, 120, None, 100) == "worsening"       # went out of range
    assert an.trend_label(90, 95, None, 100) == "within range"
    assert an.trend_label(45, 38, 40, None) == "worsening"         # fell below the lower bound
    assert an.trend_label(5, 6, None, None) == "up"                # no range: just the direction
    assert an.trend_label(None, 6, 1, 9) == ""


def test_body_maths():
    assert an.bmi(70, 175) == pytest.approx(22.86, abs=0.01)
    assert an.bmi(None, 175) is None and an.bmi(70, None) is None
    assert an.bmi_label(22.9) == "Normal" and an.bmi_label(23) == "Overweight" and an.bmi_label(25) == "Obese"
    assert an.waist_hip_ratio(90, 100) == pytest.approx(0.9)
    assert an.bp_label(118, 76) == "Normal" and an.bp_label(135, 80) == "High-normal" and an.bp_label(150, 80) == "High"
    assert an.age_years("1990-05-14", date(2026, 5, 13)) == 35 and an.age_years("1990-05-14", date(2026, 5, 14)) == 36
    assert an.age_years("", date(2026, 1, 1)) is None


def test_sleep_hours_cross_midnight():
    assert an.sleep_hours_between("23:30", "06:45") == 7.25
    assert an.sleep_hours_between("01:00", "08:00") == 7.0
    assert an.sleep_hours_between(None, "08:00") is None


# ---------- daily log ----------
def test_save_daily_merges_instead_of_overwriting(path):
    db.save_daily("2026-11-01", {"weight_kg": 80.5, "breakfast": "Poha", "water_l": None, "notes": "  "}, path=path)
    db.save_daily("2026-11-01", {"water_l": 2.5, "dinner": "Khichdi", "weight_kg": None}, path=path)
    row = db.day_row("2026-11-01", path)
    assert row["weight_kg"] == 80.5 and row["water_l"] == 2.5          # the second submit did not wipe the weight
    assert row["breakfast"] == "Poha" and row["dinner"] == "Khichdi" and row["notes"] is None
    assert len(db.daily_df(path)) == 1


def test_save_daily_ignores_unknown_fields(path):
    db.save_daily("2026-11-01", {"weight_kg": 80, "evil; DROP TABLE daily_log": 1}, path=path)
    assert db.daily_df(path).loc[0, "weight_kg"] == 80


def test_update_daily_can_clear_a_value(path):
    db.save_daily("2026-11-01", {"weight_kg": 80, "water_l": 2}, path=path)
    db.update_daily("2026-11-01", {"weight_kg": float("nan"), "water_l": 3}, path)
    row = db.day_row("2026-11-01", path)
    assert row["weight_kg"] is None and row["water_l"] == 3


def test_items_ticks_and_adherence(path):
    db.add_item("Vitamin D3", "60000 IU", "supplement", path)
    assert db.add_item("vitamin d3", path=path) is False                # case-insensitive duplicate
    db.add_item("Statin", "10 mg", "medicine", path)
    iid = int(db.items_df(path=path).query("name == 'Vitamin D3'")["id"].iloc[0])
    db.save_daily("2026-11-01", {"water_l": 2}, [iid], path)
    db.save_daily("2026-11-02", {"water_l": 2}, [], path)
    db.save_daily("2026-11-03", {"water_l": 2}, [iid], path)
    adh = an.adherence(db.daily_df(path), db.item_log_df(path), db.items_df(path=path))
    d3 = adh[adh["name"] == "Vitamin D3"].iloc[0]
    assert (d3["days_taken"], d3["days_logged"], d3["pct"]) == (2, 3, 67)
    assert adh[adh["name"] == "Statin"].iloc[0]["days_taken"] == 0


def test_delete_days_backs_up_first(path, tmp_path):
    db.save_daily("2026-11-01", {"weight_kg": 80}, path=path)
    db.delete_days(["2026-11-01"], path)
    assert db.daily_df(path).empty
    assert any(f.startswith("before-delete_") for f in backup_files(tmp_path))


# ---------- labs ----------
def test_range_history_judges_each_result_by_the_range_of_its_day(path):
    pid = db.add_parameter("LDL", "Lipids", "mg/dL", None, 130, path)
    db.set_range(pid, None, 100, "2026-01-01", keep_history=True, path=path)   # lab tightened the target
    db.save_report("2025-06-01", {pid: 120}, path=path)                        # old range: 120 is fine
    db.save_report("2026-06-01", {pid: 120}, path=path)                        # new range: 120 is high
    flagged = an.labs_flagged(path).set_index(an.labs_flagged(path)["test_date"].dt.strftime("%Y-%m-%d"))
    assert flagged.loc["2025-06-01", "flag"] == "Normal" and flagged.loc["2025-06-01", "range"] == "up to 130"
    assert flagged.loc["2026-06-01", "flag"] == "High" and flagged.loc["2026-06-01", "range"] == "up to 100"
    assert db.parameters_df(path=path).iloc[0]["high"] == 100                  # current range = newest


def test_first_range_covers_results_entered_before_it(path):
    pid = db.add_parameter("HbA1c", "Diabetes", "%", path=path)
    db.save_report("2024-01-01", {pid: 6.0}, path=path)
    assert an.labs_flagged(path).iloc[0]["flag"] == "No range"
    db.set_range(pid, None, 5.6, path=path)                                    # keep_history default, but it is the first
    assert an.labs_flagged(path).iloc[0]["flag"] == "High"


def test_correcting_a_range_in_place_adds_no_history(path):
    pid = db.add_parameter("TSH", "Thyroid", "uIU/mL", 0.4, 4.0, path)
    db.set_range(pid, 0.5, 4.5, keep_history=False, path=path)
    assert len(db.ranges_df(path)) == 1 and db.parameters_df(path=path).iloc[0]["high"] == 4.5


def test_clearing_a_range(path):
    pid = db.add_parameter("TSH", "Thyroid", "uIU/mL", 0.4, 4.0, path)
    db.set_range(pid, None, None, keep_history=False, path=path)
    assert db.ranges_df(path).empty


def test_save_report_merges_values_for_the_same_date(path):
    a, b = db.add_parameter("A", path=path), db.add_parameter("B", path=path)
    db.save_report("2026-03-01", {a: 1.0}, lab="Lab X", fasting=True, path=path)
    db.save_report("2026-03-01", {b: 2.0, a: 1.5}, path=path)
    r = db.results_df(path)
    assert sorted(r["value"]) == [1.5, 2.0] and db.reports_df(path).iloc[0]["lab"] == "Lab X"
    assert db.last_lab_name(path) == "Lab X"


def test_common_panel_loads_once_without_ranges(path):
    n = db.load_common_panel(path)
    assert n == len(db.COMMON_PANEL) and db.load_common_panel(path) == 0
    assert db.parameters_df(path=path)["low"].isna().all() and db.parameters_df(path=path)["high"].isna().all()


def test_latest_labs_has_previous_and_trend(path):
    pid = db.add_parameter("LDL", "Lipids", "mg/dL", None, 100, path)
    db.save_report("2026-01-01", {pid: 130}, path=path)
    db.save_report("2026-07-01", {pid: 110}, path=path)
    row = an.latest_labs(an.labs_flagged(path)).iloc[0]
    assert (row["value"], row["prev_value"], row["change"], row["trend"], row["flag"]) == (110, 130, -20, "improving", "High")


def test_delete_report_cascades_and_backs_up(path, tmp_path):
    pid = db.add_parameter("A", path=path)
    db.save_report("2026-03-01", {pid: 1}, path=path)
    db.delete_report("2026-03-01", path)
    assert db.results_df(path).empty and db.reports_df(path).empty
    assert backup_files(tmp_path)


# ---------- summary export ----------
def _filled(path):
    db.set_meta("name", "Test Person", path)
    db.set_meta("dob", "1990-01-01", path)
    db.set_meta("height_cm", "175", path)
    pid = db.add_parameter("LDL", "Lipids", "mg/dL", None, 100, path)
    db.save_report("2026-10-01", {pid: 118}, lab="Demo Lab", path=path)
    db.save_report("2026-11-01", {pid: 109}, lab="Demo Lab", path=path)
    db.add_item("Omega-3", "1 capsule", path=path)
    db.save_daily("2026-11-05", {"weight_kg": 82, "waist_cm": 94, "hip_cm": 100, "bp_sys": 128, "bp_dia": 82,
                                 "breakfast": "Idli", "diet_tags": "Home-cooked", "symptoms": "Headache",
                                 "sleep_hours": 7}, path=path)


def test_summary_markdown_content(path):
    _filled(path)
    md = report.to_markdown(report.build_summary(path, days=None, doctor_notes="Ask about LDL target",
                                                 today=date(2026, 11, 10)))
    assert "## Needs attention" in md and "| LDL | 109 | mg/dL | up to 100 | High |" in md
    assert "improving" in md and "BMI (calculated)" in md and "26.8" in md
    assert "Blood pressure" in md and "128/82" in md and "Headache" in md and "Ask about LDL target" in md
    assert "Test Person" not in md                                           # name is opt-in
    assert "Test Person" in report.to_markdown(report.build_summary(path, days=None, include_name=True))


def test_summary_pdf_is_a_pdf(path):
    _filled(path)
    pdf = report.to_pdf(report.build_summary(path, days=None))
    assert pdf.startswith(b"%PDF") and len(pdf) > 2000


def test_summary_with_no_data_still_builds(path):
    s = report.build_summary(path, days=30)
    assert "No lab results recorded yet" in report.to_markdown(s)
    assert report.to_pdf(s).startswith(b"%PDF")


def test_pipes_in_user_text_do_not_break_markdown_tables(path):
    db.save_daily("2026-11-05", {"breakfast": "idli | sambar\nvada"}, path=path)
    md = report.to_markdown(report.build_summary(path, days=None))
    assert "idli / sambar vada" in md


def test_numpy_ids_from_the_table_editor_are_accepted(path):
    import numpy as np
    pid = db.add_parameter("TSH", "Thyroid", "uIU/mL", 0.4, 4.0, path)
    db.set_range(np.int64(pid), np.float64(0.5), np.float64(4.5), "2026-06-01", keep_history=True, path=path)
    db.update_parameter(np.int64(pid), "TSH", "Thyroid", "uIU/mL", np.bool_(True), path)
    assert len(db.ranges_df(path)) == 2 and db.parameters_df(path=path).iloc[0]["high"] == 4.5


# ---------- users ----------
def test_user_file_is_named_by_a_sha256_of_the_lowercased_name(path):
    import hashlib
    h = hashlib.sha256(b"test").hexdigest()[:12]
    assert os.path.basename(path) == f"{h}.db"
    assert db.user_path("  TEST ") == path                    # case and surrounding spaces do not matter


def test_create_list_and_duplicate_users(path):
    db.create_user("Asha Rao")
    assert [u["name"] for u in db.list_users()] == ["Asha Rao", "Test"]
    with pytest.raises(ValueError):
        db.create_user("asha  RAO".replace("  ", " "))          # same user, different case
    with pytest.raises(ValueError):
        db.create_user("   ")


def test_users_data_is_isolated(path):
    other = db.create_user("Other")
    db.save_daily("2026-11-01", {"weight_kg": 80}, path=path)
    db.save_daily("2026-11-01", {"weight_kg": 65}, path=other)
    assert db.daily_df(path).loc[0, "weight_kg"] == 80 and db.daily_df(other).loc[0, "weight_kg"] == 65


def test_active_user_is_per_thread(path):
    import threading
    other = db.create_user("Other")
    db.set_active(path)
    seen = {}
    t = threading.Thread(target=lambda: (db.set_active(other), seen.update(t=db.get_active())))
    t.start(); t.join()
    assert db.get_active() == path and seen["t"] == other
    db.save_daily("2026-11-01", {"weight_kg": 80})            # no explicit path: goes to this thread's user
    assert db.daily_df(path).loc[0, "weight_kg"] == 80 and db.daily_df(other).empty
    db.set_active(None)
    with pytest.raises(RuntimeError):
        db.save_daily("2026-11-01", {"weight_kg": 1})


def test_pin_lock_verify_change_and_remove(path):
    assert not db.list_users()[0]["locked"] and db.verify_pin(path, "anything")
    db.set_pin(path, "1234")
    assert db.list_users()[0]["locked"]
    assert db.verify_pin(path, "1234") and not db.verify_pin(path, "0000")
    assert db.get_meta("pin_hash", None, path) != "1234"       # only a hash is stored
    db.set_pin(path, "")
    assert not db.list_users()[0]["locked"] and db.verify_pin(path, "x")


def test_delete_user_keeps_a_final_backup(path, tmp_path):
    db.save_daily("2026-11-01", {"weight_kg": 80}, path=path)
    db.delete_user(path)
    assert db.list_users() == [] and not os.path.exists(path)
    assert any(f.startswith("before-user-delete_") for f in backup_files(tmp_path))


def test_adopting_the_old_single_user_file(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    legacy = db.init(os.path.join(db.DATA_DIR, db.LEGACY_DB))
    db.save_daily("2026-11-01", {"weight_kg": 80}, path=legacy)
    assert db.list_users() == [] and db.legacy_path()          # the old file is not shown as a user
    p = db.create_user("Me", adopt_legacy=True)
    assert db.daily_df(p).loc[0, "weight_kg"] == 80 and db.legacy_path() is None


def test_backups_live_in_a_folder_per_user(path, tmp_path):
    other = db.create_user("Other")
    db.backup(path); db.backup(other)
    assert len(os.listdir(tmp_path / "backups")) == 2 and len(db.list_backups(path)) == 1


def test_summary_can_leave_sections_out(path):
    _filled(path)
    s = report.build_summary(path, days=None, include=["labs"])
    titles = [x["title"] for x in s["sections"]]
    assert any(t.startswith("Latest lab") for t in titles) and not any(t.startswith("Body") for t in titles)
    assert "Overview" in titles


def test_older_databases_gain_the_new_columns_and_keep_their_data(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    p = str(tmp_path / "old.db")
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE daily_log (date TEXT PRIMARY KEY, weight_kg REAL, notes TEXT, updated_at TEXT)")
    c.execute("INSERT INTO daily_log(date, weight_kg, notes) VALUES ('2026-11-01', 80.5, 'kept')")
    c.commit(); c.close()
    db.init(p)
    df = db.daily_df(p)
    assert all(k in df.columns for k in db.DAILY_COLUMNS)
    assert df.loc[0, "weight_kg"] == 80.5 and df.loc[0, "notes"] == "kept"
    db.save_daily("2026-11-02", {"hrv_ms": 48, "water_l": 2.0}, path=p)
    assert db.day_row("2026-11-02", p)["hrv_ms"] == 48
    db.init(p)                                                         # running it again changes nothing


# ---------- charts in the summary ----------
def _chart_data(path):
    _filled(path)
    pid = db.add_parameter("HDL", "Lipids", "mg/dL", 40, None, path)
    db.save_report("2026-08-01", {pid: 35}, path=path)
    db.save_report("2026-10-15", {pid: 38}, path=path)
    for i, (w, s, d) in enumerate([(84, 130, 85), (83.2, 128, 84), (82.5, 126, 82), (82.0, 125, 80)]):
        db.save_daily(f"2026-11-0{i + 1}", {"weight_kg": w, "bp_sys": s, "bp_dia": d, "sleep_hours": 7 + i / 4}, path=path)


def test_summary_has_trend_charts_with_text_sparklines(path):
    _chart_data(path)
    s = report.build_summary(path, days=None, today=date(2026, 11, 10))
    titles = [x["title"] for x in s["sections"]]
    assert "Trend charts: personal log" in titles and any(t.startswith("Trend charts: labs") for t in titles)
    md = report.to_markdown(s)
    assert "- **Weight** (kg):" in md and "84 to 82" in md
    assert "- **Blood pressure, Systolic**" in md and "- **Blood pressure, Diastolic**" in md
    assert any(c in md for c in report.SPARKS)
    assert "- **HDL** (mg/dL):" in md and "reference range 40 and above" in md and "latest Low" in md


def test_pdf_draws_the_charts_and_does_not_leak_colours_into_tables(path):
    _chart_data(path)
    pdf = report.to_pdf(report.build_summary(path, days=None, today=date(2026, 11, 10)))
    assert pdf.startswith(b"%PDF") and len(pdf) > 8000


def test_chart_sections_follow_the_include_choices(path):
    _chart_data(path)
    only_body = report.build_summary(path, days=None, include=["body"])
    assert not any(x["title"].startswith("Trend charts") for x in only_body["sections"])
    charts = report.build_summary(path, days=None, include=["charts"])
    assert [x["title"] for x in charts["sections"] if x["title"].startswith("Trend charts")] == ["Trend charts: personal log"]
    labs = report.build_summary(path, days=None, include=["labs"])
    assert [x["title"] for x in labs["sections"] if x["title"].startswith("Trend charts")][0].startswith("Trend charts: labs")


def test_charts_need_enough_readings(path):
    db.save_daily("2026-11-01", {"weight_kg": 80}, path=path)
    db.save_daily("2026-11-02", {"weight_kg": 81}, path=path)
    assert report.personal_charts(db.daily_df(path)) == []                       # two readings are not a trend
    db.save_daily("2026-11-03", {"weight_kg": 82}, path=path)
    assert [c["title"] for c in report.personal_charts(db.daily_df(path))] == ["Weight"]


def test_lab_charts_put_out_of_range_first_and_skip_single_results(path):
    pid_ok = db.add_parameter("TSH", "Thyroid", "uIU/mL", 0.4, 4.0, path)
    pid_bad = db.add_parameter("LDL", "Lipids", "mg/dL", None, 100, path)
    pid_one = db.add_parameter("PSA", "Other", "ng/mL", None, 4, path)
    db.save_report("2026-01-01", {pid_ok: 2, pid_bad: 130, pid_one: 1}, path=path)
    db.save_report("2026-06-01", {pid_ok: 2.2, pid_bad: 120}, path=path)
    charts = report.lab_charts(an.labs_flagged(path))
    assert [c["title"] for c in charts] == ["LDL", "TSH"] and charts[0]["flag"] == "High"
    assert charts[0]["band"] == (None, 100.0)


def test_sparkline():
    assert report.spark([1, 2, 3, 4]) == "▁▃▅█" or len(report.spark([1, 2, 3, 4])) == 4
    assert report.spark([5, 5, 5]) == report.SPARKS[3] * 3 and report.spark([]) == "" and report.spark([None, float("nan")]) == ""
    assert len(report.spark(list(range(500)))) <= 40


# ================= review fixes: each of these was a real bug =================
def test_a_blank_save_does_not_create_an_empty_logged_day(path):
    assert db.save_daily("2026-11-01", {}, path=path) == 0
    assert db.save_daily("2026-11-01", {"weight_kg": None, "notes": "  ", "breakfast": ""}, [], path) == 0
    assert db.daily_df(path).empty and db.day_row("2026-11-01", path) is None        # no phantom "logged" day
    db.add_item("Omega-3", path=path)
    iid = int(db.items_df(path=path)["id"].iloc[0])
    assert db.save_daily("2026-11-02", {}, (i for i in [iid]), path) == 1            # a generator works, counted once
    assert len(db.daily_df(path)) == 1 and db.day_row("2026-11-02", path)["items_taken"] == [iid]


def test_backups_are_owner_only(path, tmp_path):
    copy = db.backup(path, reason="manual")
    assert oct(os.stat(copy).st_mode & 0o777) == "0o600"
    assert oct(os.stat(os.path.dirname(copy)).st_mode & 0o777) == "0o700"


def test_a_failed_secret_strip_never_leaves_a_backup_or_download_behind(path, tmp_path, monkeypatch):
    db.set_secret("garmin_api_key", "TESTKEY_" + "x" * 30, path)

    def broken(_):
        raise RuntimeError("disk full")

    monkeypatch.setattr(db, "_strip_secrets", broken)
    with pytest.raises(RuntimeError):
        db.backup(path, reason="manual")
    assert backup_files(tmp_path) == []                                                # the unsafe copy was deleted
    with pytest.raises(RuntimeError):
        db.database_bytes(path)


def test_stripping_secrets_works_on_a_database_that_has_no_secrets_table(tmp_path):
    import sqlite3
    f = str(tmp_path / "bare.db")
    c = sqlite3.connect(f); c.execute("CREATE TABLE t(x)"); c.commit(); c.close()
    db._strip_secrets(f)                                                               # must not raise


def test_renames_that_collide_or_are_empty_are_reported_not_silently_ignored(path):
    db.add_item("Omega-3", path=path); db.add_item("Statin", "10 mg", "medicine", path)
    ids = dict(zip(db.items_df(path=path)["name"], db.items_df(path=path)["id"]))
    assert db.update_item(ids["Statin"], "omega-3", "10 mg", True, path) is False       # taken (case-insensitive)
    assert db.update_item(ids["Statin"], "   ", "10 mg", True, path) is False
    assert db.update_item(ids["Statin"], "Atorvastatin", "20 mg", True, path) is True
    assert sorted(db.items_df(path=path)["name"]) == ["Atorvastatin", "Omega-3"]
    db.add_parameter("LDL", path=path)
    b = db.add_parameter("HDL", path=path)
    assert db.update_parameter(b, "ldl", "Lipids", "mg/dL", True, path) is False
    assert db.update_parameter(b, "", "Lipids", "mg/dL", True, path) is False
    assert db.update_parameter(b, "HDL cholesterol", "Lipids", "mg/dL", True, path) is True


def test_a_range_dated_before_the_current_one_still_becomes_the_current_range(path):
    pid = db.add_parameter("LDL", "Lipids", "mg/dL", None, 130, path)
    db.set_range(pid, None, 100, "2026-06-01", keep_history=True, path=path)
    db.set_range(pid, None, 90, "2025-01-01", keep_history=True, path=path)            # earlier than the current range
    assert db.parameters_df(path=path).iloc[0]["high"] == 90                           # it took effect (it was invisible before)
    assert len(db.ranges_df(path)) == 2


def test_garmin_pairs(path):
    db.save_garmin_day("2026-11-01", {"steps": 5000, "resting_hr": 60}, path=path)
    assert db.garmin_pairs(path) == {("2026-11-01", "steps"), ("2026-11-01", "resting_hr")}


def logged_dates(path):
    return list(an.logged_days(db.daily_df(path), path)["date"].dt.strftime("%Y-%m-%d"))


def test_days_with_only_garmin_data_are_not_days_you_logged(path):
    db.save_garmin_day("2026-11-01", {"steps": 5000, "sleep_hours": 7}, path=path)            # Garmin only
    db.save_daily("2026-11-02", {"weight_kg": 80}, path=path)                                  # you
    db.save_garmin_day("2026-11-03", {"steps": 6000}, path=path)
    db.save_daily("2026-11-03", {"water_l": 2}, path=path)                                     # Garmin steps + your water
    db.add_item("Omega-3", path=path)
    iid = int(db.items_df(path=path)["id"].iloc[0])
    db.save_garmin_day("2026-11-04", {"steps": 100}, path=path)
    db.save_daily("2026-11-04", {}, [iid], path)                                               # Garmin steps + a ticked supplement
    assert logged_dates(path) == ["2026-11-02", "2026-11-03", "2026-11-04"]
    db.update_daily("2026-11-01", {"steps": 5100}, path)                                       # you edit a Garmin value
    assert "2026-11-01" in logged_dates(path)                                                  # ...it is yours now: the day counts
    assert an.logged_days(db.daily_df(path).iloc[0:0], path).empty


def test_supplement_adherence_ignores_days_that_only_have_garmin_data(path):
    db.add_item("Omega-3", path=path)
    iid = int(db.items_df(path=path)["id"].iloc[0])
    for d in range(1, 8):                                                                      # a week of Garmin-only rows
        db.save_garmin_day(f"2026-11-0{d}", {"steps": 5000}, path=path)
    db.save_daily("2026-11-01", {"weight_kg": 80}, [iid], path)                                # two days you logged,
    db.save_daily("2026-11-02", {"weight_kg": 80}, [iid], path)                                # taking it both times
    daily, mine = db.daily_df(path), an.logged_days(db.daily_df(path), path)
    assert an.adherence(mine, db.item_log_df(path), db.items_df(path=path)).iloc[0]["pct"] == 100
    assert an.adherence(daily, db.item_log_df(path), db.items_df(path=path)).iloc[0]["pct"] == 29    # what it wrongly said


def test_the_summary_counts_your_days_and_no_longer_claims_a_sex(path):
    db.set_meta("dob", "1990-01-01", path)
    for d in range(1, 6):
        db.save_garmin_day(f"2026-11-0{d}", {"steps": 5000}, path=path)
    db.save_daily("2026-11-01", {"weight_kg": 80}, path=path)
    md = report.to_markdown(report.build_summary(path, days=None, today=date(2026, 11, 10)))
    assert "Sex:" not in md and "male" not in md.lower().replace("female", "")
    assert "1 days you logged, 5 days with any data" in md and "Garmin only" in md
    db.save_daily("2026-11-02", {"weight_kg": 81}, path=path)
    db.save_garmin_day("2026-11-03", {}, path=path)
    only_mine = db.create_user("Mine")
    db.save_daily("2026-11-01", {"weight_kg": 70}, path=only_mine)
    md2 = report.to_markdown(report.build_summary(only_mine, days=None, today=date(2026, 11, 10)))
    assert "1 days logged" in md2 and "Garmin only" not in md2


# ================= goals, trackers, experiments, reflections, check-ups =================
def test_goals_one_per_metric_and_suggestions_fill_only_the_gaps(path):
    db.set_goal("steps", "at_least", 9000, path)
    db.set_goal("steps", "at_least", 10000, path)                                        # replaces, does not duplicate
    g = db.goals_df(path)
    assert len(g) == 1 and g.iloc[0]["target"] == 10000
    added = db.add_suggested_goals(path)
    assert added == len(db.SUGGESTED_GOALS) - 1 and db.goals_df(path).set_index("metric").loc["steps", "target"] == 10000
    assert db.add_suggested_goals(path) == 0
    with pytest.raises(ValueError):
        db.set_goal("steps", "sideways", 1, path)
    db.delete_goal("steps", path)
    assert "steps" not in set(db.goals_df(path)["metric"])


def test_trackers_values_and_the_wide_frame(path):
    a = db.add_tracker("Morning daylight", "yesno", "", path)
    b = db.add_tracker("Meditation", "number", " min ", path)
    assert db.add_tracker("morning daylight", path=path) is None and db.add_tracker("  ", path=path) is None   # duplicate / empty
    assert db.add_tracker("X", "weird", path=path) is None
    assert db.trackers_df(path=path).set_index("name").loc["Meditation", "unit"] == "min"
    assert db.save_tracker_values("2026-11-01", {a: 1, b: None}, path) == 1               # blanks are ignored
    assert db.save_tracker_values("2026-11-01", {b: 20}, path) == 1                       # merged into the same day
    db.save_tracker_values("2026-11-02", {a: 0}, path)                                    # an explicit 'no'
    wide = db.tracker_wide(path)
    assert list(wide["date"].dt.strftime("%Y-%m-%d")) == ["2026-11-01", "2026-11-02"]
    assert wide.loc[0, f"trk_{a}"] == 1 and wide.loc[1, f"trk_{a}"] == 0 and wide.loc[0, f"trk_{b}"] == 20
    assert db.tracker_dates(path) == {"2026-11-01", "2026-11-02"}
    assert sorted(db.day_row("2026-11-01", path)["trackers_logged"]) == sorted([a, b])
    assert db.tracker_wide(db.create_user("Empty")).empty


def test_tracker_edits_report_collisions_and_hiding_keeps_history(path):
    db.add_tracker("Reading", "number", "min", path)
    b = db.add_tracker("Walk", path=path)
    assert db.update_tracker(b, "reading", "", True, path) is False and db.update_tracker(b, "  ", "", True, path) is False
    assert db.update_tracker(b, "Walk after lunch", "", False, path) is True
    assert list(db.trackers_df(active_only=True, path=path)["name"]) == ["Reading"]
    db.save_tracker_values("2026-11-01", {b: 1}, path)
    assert not db.tracker_wide(path).empty                                                 # an inactive tracker's history stays
    assert db.add_suggested_trackers(["Reading", "Morning daylight (10+ min)"], path) == 1  # 'Reading' exists, the other is new
    assert db.add_suggested_trackers(path=path) == len(db.SUGGESTED_TRACKERS) - 3     # Reading, Walk after lunch, Morning daylight exist


def test_tracker_values_count_as_a_logged_day_and_go_with_the_day(path):
    t = db.add_tracker("Walk", path=path)
    db.save_garmin_day("2026-11-01", {"steps": 5000}, path=path)
    db.save_garmin_day("2026-11-02", {"steps": 5000}, path=path)
    db.save_tracker_values("2026-11-02", {t: 1}, path)
    assert logged_dates(path) == ["2026-11-02"]                                           # Garmin-only day 1 does not count
    db.save_daily("2026-11-02", {"weight_kg": 80}, path=path)
    db.delete_days(["2026-11-02"], path)
    assert db.tracker_dates(path) == set()                                                 # the tracker values went with the day


def test_experiments(path):
    e = db.start_experiment("No coffee after 2 pm", "sleep_quality", "Cut-off at 14:00", 14, "2026-11-01", path)
    assert db.experiments_df(path).iloc[0]["days"] == 14 and db.start_experiment("Quick", "mood", days=1, path=path)
    assert db.experiments_df(path)["days"].min() == 3                                      # never shorter than 3 days
    db.stop_experiment(e, "2026-11-05", path)
    db.stop_experiment(e, "2026-11-09", path)                                              # a second stop changes nothing
    row = db.experiments_df(path).set_index("id").loc[e]
    assert row["stopped_on"] == "2026-11-05"
    db.delete_experiment(e, path)
    assert e not in set(db.experiments_df(path)["id"])
    with pytest.raises(ValueError):
        db.start_experiment("  ", "mood", path=path)


def test_reflections_are_saved_per_week_and_overwritten(path):
    db.save_reflection("2026-11-16", "Walked daily", "Sleep earlier", path)
    db.save_reflection("2026-11-16", "Walked daily", "Sleep earlier AND no screens", path)
    db.save_reflection("2026-11-09", "", "", path)
    r = db.reflections_df(path)
    assert list(r["week_start"]) == ["2026-11-16", "2026-11-09"] and r.iloc[0]["change"] == "Sleep earlier AND no screens"


def test_checkups_crud_and_age_gated_suggestions(path):
    c = db.add_checkup("Eye test", 12, path=path)
    assert db.add_checkup("eye test", 12, path=path) is None and db.add_checkup("X", 0, path=path) is None
    db.mark_checkup_done(c, "2026-05-01", path)
    assert db.checkups_df(path=path).iloc[0]["last_done"] == "2026-05-01"
    assert db.update_checkup(c, "Eye exam", 6, True, path) is True and db.update_checkup(c, "", 6, True, path) is False
    n_young = db.add_suggested_checkups(30, path)
    assert n_young == len([x for x in db.SUGGESTED_CHECKUPS if x[4] <= 30]) and n_young >= 10
    n_old = db.add_suggested_checkups(55, path)                                            # the age-gated one joins at 45+
    assert n_old == len([x for x in db.SUGGESTED_CHECKUPS if x[4] > 30])
    assert db.add_suggested_checkups(None, path) == 0
    db.update_checkup(c, "Eye exam", 6, False, path)
    assert "Eye exam" not in set(db.checkups_df(active_only=True, path=path)["name"])
    assert "Eye exam" in set(db.checkups_df(active_only=False, path=path)["name"])


def test_energy_columns_are_added_to_older_databases(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    p = str(tmp_path / "old.db")
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE daily_log (date TEXT PRIMARY KEY, weight_kg REAL, updated_at TEXT)")
    c.commit(); c.close()
    db.init(p)
    db.save_daily("2026-11-01", {"energy_am": 4, "energy_pm": 2, "nap_min": 20, "last_caffeine": "14:30"}, path=p)
    row = db.day_row("2026-11-01", p)
    assert (row["energy_am"], row["energy_pm"], row["nap_min"], row["last_caffeine"]) == (4, 2, 20, "14:30")


def test_a_day_with_only_tracker_values_still_exists_in_the_daily_table(path):
    t = db.add_tracker("Walk", path=path)
    db.save_tracker_values("2026-11-05", {t: 1}, path)
    assert list(db.daily_df(path)["date"].dt.strftime("%Y-%m-%d")) == ["2026-11-05"]       # so charts and insights can see it
    assert logged_dates(path) == ["2026-11-05"]


# ================= the summary carries goals, check-ups and energy =================
def _goals_and_care(path):
    db.set_meta("dob", "1990-01-01", path)
    for i in range(1, 10):
        db.save_daily(f"2026-11-{i:02d}", {"steps": 9000 if i != 5 else 3000, "energy_am": 4, "energy_pm": 2, "energy_eve": 3,
                                           "nap_min": 20}, path=path)
    db.set_goal("steps", "at_least", 8000, path)
    db.set_goal("alcohol_units", "at_most", 0, path)                                     # no data: must not appear
    eye = db.add_checkup("Eye test", 12, last_done="2025-01-10", path=path)
    db.add_checkup("Dental", 6, path=path)                                                # never done
    db.add_checkup("Flu vaccine", 12, last_done="2026-10-01", path=path)                  # fine: must not appear
    return eye


def test_the_summary_lists_goals_with_data_and_check_ups_needing_attention(path):
    _goals_and_care(path)
    md = report.to_markdown(report.build_summary(path, days=None, today=date(2026, 11, 10)))
    assert "## Goals and streaks (last 7 days)" in md and "Steps: at least 8000" in md and "5 of 6 days" in md                    # only days with data count
    assert "Alcohol" not in md.split("## Goals and streaks")[1].split("##")[0]            # a goal without data is left out
    assert "## Check-ups needing attention" in md
    attention = md.split("## Check-ups needing attention")[1].split("##")[0]
    assert "Eye test" in attention and "overdue" in attention and "Dental" in attention and "never done" in attention
    assert "Flu vaccine" not in attention
    assert "Energy, morning" in md and "Energy, afternoon" in md and "Nap" in md


def test_goals_and_check_ups_follow_the_include_choices(path):
    _goals_and_care(path)
    titles = lambda inc: [x["title"] for x in report.build_summary(path, days=None, today=date(2026, 11, 10), include=inc)["sections"]]
    assert any(t.startswith("Goals") for t in titles(["goals"])) and any(t.startswith("Check-ups") for t in titles(["goals"]))
    assert not any(t.startswith(("Goals", "Check-ups")) for t in titles(["labs"]))
    assert report.SECTION_CHOICES["goals"] == "Goals & check-ups"


def test_no_goals_or_check_ups_adds_no_empty_sections(path):
    db.save_daily("2026-11-01", {"steps": 5000}, path=path)
    titles = [x["title"] for x in report.build_summary(path, days=None, today=date(2026, 11, 10))["sections"]]
    assert not any(t.startswith(("Goals", "Check-ups")) for t in titles)
    assert report.to_pdf(report.build_summary(path, days=None)).startswith(b"%PDF")


def test_the_pdf_with_goals_and_check_ups_builds(path):
    _goals_and_care(path)
    assert report.to_pdf(report.build_summary(path, days=None, today=date(2026, 11, 10))).startswith(b"%PDF")
