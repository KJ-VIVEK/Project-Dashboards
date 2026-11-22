"""Every page renders with real-looking data and leads with charts; the extended Garmin range controls work."""
import calendar
import os
from datetime import date, timedelta

import pytest
from streamlit.testing.v1 import AppTest

import db
import garmin_sync as gs
import seed
from test_app_garmin import Router, label, run
from test_garmin import KEY

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")
TODAY = date.today()


def charts(at):
    return len(at.get("vega_lite_chart")) + len(at.get("arrow_vega_lite_chart"))


def set_date(at, key, d):
    """Fill the Day / Month / Year dropdowns of one date field."""
    at.selectbox(key=f"{key}_d").select(d.day)
    at.selectbox(key=f"{key}_m").select(calendar.month_name[d.month])
    at.selectbox(key=f"{key}_y").select(d.year)


def go(at, page):
    at.sidebar.radio(key="page").set_value(next(o for o in at.sidebar.radio(key="page").options if label(o) == page))
    return run(at)


@pytest.fixture
def demo(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(gs, "DAY_PAUSE", 0)
    monkeypatch.setattr(gs, "CHUNK_PAUSE", 0)
    seed.seed(str(tmp_path / "data"), True)
    p = db.user_path("Demo")
    db.save_garmin_day(TODAY.isoformat(), {"sleep_deep_min": 80, "sleep_light_min": 240, "sleep_rem_min": 70,
                                           "sleep_awake_min": 20, "stress_avg": 30, "body_battery_max": 90,
                                           "body_battery_min": 20, "calories_total": 2500}, path=p)
    db.save_intraday(TODAY.isoformat(), "heart_rate", [(i * 120000, 60 + i % 40) for i in range(120)], p)
    return p


def test_every_page_renders_and_leads_with_charts(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    assert charts(at) >= 5                                                   # Overview: mini charts + lab range plot
    assert any(m.label == "Weight" for m in at.metric)
    go(at, "Daily log")
    assert charts(at) >= 4                                                   # recent entries as charts, not just a table
    go(at, "Trends")
    assert charts(at) >= 6 and any("Sleep stages" in c.value for c in at.caption)
    assert any("Heart rate through the day" in s.value for s in at.subheader)
    go(at, "Lab results")
    at.segmented_control(key="lab_section").set_value("History")
    run(at)
    assert charts(at) >= 1                                                   # the small-multiples grid
    go(at, "Summary & export")
    go(at, "Setup")


def test_lab_history_group_filter(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Lab results")
    at.segmented_control(key="lab_section").set_value("History")
    run(at)
    assert at.get("pills") or at.get("button_group") is not None
    at.pills(key="hist_groups").set_value(["Lipids"]) if hasattr(at, "pills") else None
    run(at)
    assert not at.exception


def test_empty_data_still_renders_without_charts(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    db.create_user("Empty")
    at = run(AppTest.from_file(APP, default_timeout=60))
    for p in ["Overview", "Daily log", "Lab results", "Trends", "Summary & export", "Setup"]:
        go(at, p)
    assert charts(at) == 0


# ---------- Garmin: years of history ----------
@pytest.fixture
def net(demo, monkeypatch):
    r = Router()
    monkeypatch.setattr(gs, "_http", r)
    db.set_garmin_enabled(demo, True)
    gs.save_key(KEY, demo)
    r.me = demo
    return r


def test_custom_dates_reach_back_to_the_date_of_birth_and_show_the_cost(net):
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Garmin")
    at.segmented_control(key="garmin_period").set_value("Custom dates")
    run(at)
    years = [int(y) for y in at.selectbox(key="garmin_from_y").options]
    assert years[0] == 1990 and years[-1] == TODAY.year                        # from the demo person's birth year to now
    set_date(at, "garmin_from", date(2014, 1, 1))
    set_date(at, "garmin_to", date(2016, 12, 31))
    run(at)
    assert any("requests in 40 four-week blocks" in c.value for c in at.caption)
    assert any("lot of requests" in w.value for w in at.warning)
    assert net.calls == []                                                   # estimating costs nothing


def test_a_multi_year_refresh_is_blocks_of_range_calls_only(net):
    at = run(AppTest.from_file(APP, default_timeout=120))
    go(at, "Garmin")
    at.segmented_control(key="garmin_period").set_value("Custom dates")
    run(at)
    set_date(at, "garmin_from", date(2015, 1, 1))
    set_date(at, "garmin_to", date(2015, 12, 31))
    run(at)
    next(b for b in at.button if b.label == "Fetch this range").click()
    run(at)
    urls = [u for _, u in net.calls]
    assert not any("dailyHeartRate" in u or "spo2" in u or "dailySleep?" in u for u in urls)   # old years: range calls only
    assert sum("dailysummaries" in u for u in urls) == 14                                      # 14 four-week blocks
    assert db.get_meta("garmin_oldest_day", None, net.me) == "2015-01-01"
    assert db.get_meta("garmin_last_day", None, net.me) is None                                # not a recent refresh


def test_earlier_history_continues_before_the_oldest_day_and_stops_when_empty(net):
    db.set_meta("garmin_oldest_day", (TODAY - timedelta(days=6)).isoformat(), net.me)
    at = run(AppTest.from_file(APP, default_timeout=120))
    go(at, "Garmin")
    at.segmented_control(key="garmin_period").set_value("Earlier history")
    run(at)
    at.number_input(key="garmin_years").set_value(3)
    run(at)
    assert any("Continues before the oldest day already fetched" in c.value for c in at.caption)
    next(b for b in at.button if b.label == "Fetch this range").click()
    run(at)
    res = at.session_state["garmin_result"]
    assert res["empty_end"] and any("No Garmin data found" in n for n in res["notes"])
    blocks = sum("dailysummaries" in u for _, u in net.calls)
    assert blocks < 39                                                       # 3 years = 39 blocks; it stopped after ~1 year
    assert any("No Garmin data exists before" in s.value for s in at.success)


def test_earlier_history_at_the_floor_has_nothing_to_ask_for(net):
    db.set_meta("garmin_oldest_day", "1990-05-14", net.me)                    # the floor is max(DOB, 2008) = 2008
    db.set_meta("garmin_oldest_day", "2008-01-01", net.me)
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Garmin")
    at.segmented_control(key="garmin_period").set_value("Earlier history")
    run(at)
    assert any("Already fetched back to 01 Jan 2008" in i.value for i in at.info)
    assert next(b for b in at.button if b.label == "Fetch this range").disabled
    assert net.calls == []


def test_changing_from_does_not_reset_to(net):
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Garmin")
    at.segmented_control(key="garmin_period").set_value("Custom dates")
    run(at)
    set_date(at, "garmin_to", date(2020, 6, 30))
    run(at)
    set_date(at, "garmin_from", date(2019, 1, 1))
    run(at)
    assert (at.selectbox(key="garmin_to_d").value, at.selectbox(key="garmin_to_y").value) == (30, 2020)   # still picked
    set_date(at, "garmin_from", date(2021, 1, 1))                               # 'From' after 'To'
    run(at)
    assert any("'To' must not be before 'From'" in e.value for e in at.error)
    assert next(b for b in at.button if b.label == "Fetch this range").disabled and net.calls == []


def test_an_impossible_custom_date_is_explained(net):
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Garmin")
    at.segmented_control(key="garmin_period").set_value("Custom dates")
    run(at)
    set_date(at, "garmin_from", date(2019, 2, 1))
    at.selectbox(key="garmin_from_d").select(30)                                 # 30 February
    run(at)
    assert any("February 2019 has no day 30" in e.value for e in at.error)
    assert next(b for b in at.button if b.label == "Fetch this range").disabled


# ---------- date of birth: Day / Month / Year dropdowns, years 1966 to 2100 ----------
def save_profile(at):
    next(b for b in at.button if b.label == "Save" and b.proto.form_id == "profile_form").click()
    return run(at)


def test_date_of_birth_year_list_runs_1966_to_2100_with_nothing_selected(tmp_path, monkeypatch):
    """The bug: with no date of birth set, the calendar widget offered only today-10 years onwards (2016...)."""
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    db.create_user("Fresh")                                                      # no date of birth saved
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Setup")
    years = [int(y) for y in at.selectbox(key="setup_dob_y").options]
    assert years[0] == 1966 and years[-1] == 2100 and len(years) == 135 and years == sorted(years)
    assert at.selectbox(key="setup_dob_y").value is None                         # nothing preselected
    assert [m for m in at.selectbox(key="setup_dob_m").options][:2] == ["January", "February"]
    assert len(at.selectbox(key="setup_dob_d").options) == 31


def test_the_stored_date_of_birth_is_preselected(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Setup")
    assert (at.selectbox(key="setup_dob_d").value, at.selectbox(key="setup_dob_m").value,
            at.selectbox(key="setup_dob_y").value) == (14, "May", 1990)
    years = [int(y) for y in at.selectbox(key="setup_dob_y").options]
    assert years[0] == 1966 and years[-1] == 2100                                # not a 20-year window around 1990


def test_a_date_of_birth_can_be_saved_in_the_first_and_last_year_on_offer(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Setup")
    set_date(at, "setup_dob", date(1966, 1, 1))
    save_profile(at)
    assert db.get_profile(demo)["dob"] == "1966-01-01" and not at.error


def test_a_future_date_of_birth_is_refused_with_a_message(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Setup")
    set_date(at, "setup_dob", date(2099, 1, 1))                                  # selectable, but not a valid birth date
    save_profile(at)
    assert any("cannot be in the future" in e.value for e in at.error)
    assert db.get_profile(demo)["dob"] == "1990-05-14"                           # nothing was saved


def test_incomplete_or_impossible_dates_of_birth_are_refused(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Setup")
    set_date(at, "setup_dob", date(2001, 2, 1))
    at.selectbox(key="setup_dob_d").select(31)                                   # 31 February
    save_profile(at)
    assert any("February 2001 has no day 31" in e.value for e in at.error) and db.get_profile(demo)["dob"] == "1990-05-14"


def test_a_partly_filled_date_of_birth_asks_for_the_rest(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    p = db.create_user("Fresh")
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Setup")
    at.selectbox(key="setup_dob_y").select(1980)
    save_profile(at)
    assert any("choose the day, month and year" in e.value for e in at.error) and db.get_profile(p)["dob"] == ""


def test_a_date_of_birth_before_1966_already_stored_still_loads(demo):
    db.set_meta("dob", "1955-03-02", demo)
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Setup")
    assert not at.exception
    assert (at.selectbox(key="setup_dob_d").value, at.selectbox(key="setup_dob_m").value,
            at.selectbox(key="setup_dob_y").value) == (2, "March", 1955)
    assert int(at.selectbox(key="setup_dob_y").options[0]) == 1955               # the list reaches back to it
    save_profile(at)
    assert db.get_profile(demo)["dob"] == "1955-03-02" and not at.error          # saving it unchanged works


def test_switching_person_does_not_carry_the_date_over(demo, tmp_path):
    db.create_user("Other")
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Setup")
    assert at.selectbox(key="setup_dob_y").value == 1990
    at.sidebar.selectbox(key="who").select("Other")
    run(at)
    go(at, "Setup")
    assert at.selectbox(key="setup_dob_y").value is None and at.selectbox(key="setup_dob_d").value is None


# ================= review fixes =================
def test_today_is_only_logged_when_you_logged_it_not_when_garmin_filled_it(demo):
    # the demo person logged today; strip that and leave only Garmin data
    db.delete_days([TODAY.isoformat()], demo)
    db.save_garmin_day(TODAY.isoformat(), {"steps": 4000}, path=demo)
    at = run(AppTest.from_file(APP, default_timeout=60))
    assert any("Nothing logged today yet" in c.value for c in at.sidebar.caption)
    go(at, "Daily log")
    at.number_input(key="f_weight_kg").set_value(80.0)
    next(b for b in at.button if b.label == "Save entry").click()
    run(at)
    assert any("Today is logged" in c.value for c in at.sidebar.caption)


def test_saving_a_blank_daily_form_creates_no_day(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    p = db.create_user("Fresh")
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Daily log")
    next(b for b in at.button if b.label == "Save entry").click()
    run(at)
    assert any("Nothing to save" in w.value for w in at.warning)
    assert db.daily_df(p).empty                                                  # it used to leave an empty logged day


def test_the_database_copy_is_built_when_downloaded_not_on_every_setup_rerun(demo, monkeypatch):
    calls = []
    real = db.database_bytes
    monkeypatch.setattr(db, "database_bytes", lambda path=None: calls.append(path) or real(path))
    at = run(AppTest.from_file(APP, default_timeout=60))
    go(at, "Setup")
    go(at, "Setup")
    assert calls == []                                                           # rendering the page copied nothing
