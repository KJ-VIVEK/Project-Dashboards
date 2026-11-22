"""The weekly review, Energy, Insights and Care pages, and the new Daily log tabs, in the running app."""
from datetime import date

import pytest
from streamlit.testing.v1 import AppTest

import db
import insights as ins
import seed
from test_app_garmin import run
from test_app_pages import APP, charts, go

TODAY = date.today()


def button(at, label, form=None):
    found = [b for b in at.button if b.label == label and (form is None or b.proto.form_id == form)]
    assert found, f"no button {label!r}; have {[b.label for b in at.button]}"
    return found[0]


def click(at, label, form=None):
    button(at, label, form).click()
    return run(at)


def texts(at):
    return " ".join([m.value for m in at.markdown] + [c.value for c in at.caption] + [i.value for i in at.info]
                    + [s.value for s in at.success] + [w.value for w in at.warning])


@pytest.fixture
def demo(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    seed.seed(str(tmp_path / "data"), True)
    return db.user_path("Demo")


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    return db.create_user("Fresh")


def open_app():
    return run(AppTest.from_file(APP, default_timeout=90))


# ---------------------------------------------------------------- every page renders
def test_the_new_pages_render_with_data_and_lead_with_charts(demo):
    at = open_app()
    go(at, "Weekly review")
    assert charts(at) >= 3 and any("Goals and streaks" in s.value for s in at.subheader)
    go(at, "Energy")
    assert charts(at) >= 2 and any("Right now" in m.value for m in at.markdown)
    for section in ins_sections():
        go(at, "Insights")
        at.segmented_control(key="ins_section").set_value(section)
        run(at)
        assert not at.exception, section
    go(at, "Care")
    assert charts(at) >= 1


def ins_sections():
    import view_insights
    return view_insights.SECTIONS


def test_the_new_pages_render_for_a_person_with_no_data(fresh):
    at = open_app()
    for page in ("Weekly review", "Energy", "Insights", "Care"):
        go(at, page)
    go(at, "Insights")
    for section in ins_sections():
        at.segmented_control(key="ins_section").set_value(section)
        run(at)
    assert charts(at) == 0
    go(at, "Weekly review")
    assert any("Add suggested goals" == b.label for b in at.button)


# ---------------------------------------------------------------- weekly review
def test_goals_streaks_and_the_calendar(demo):
    at = open_app()
    go(at, "Weekly review")
    body = texts(at)
    assert "Steps: at least 8000" in body and "Streak:" in body and "best " in body
    assert at.selectbox(key="rev_cal_metric") is not None


def test_add_change_and_remove_a_goal(demo):
    at = open_app()
    go(at, "Weekly review")
    at.selectbox(key="rev_goal_metric").select("fruit_veg")
    at.segmented_control(key="rev_goal_dir").set_value("At least")
    at.number_input(key="rev_goal_target").set_value(5.0)
    click(at, "Save goal")
    goals = db.goals_df(demo).set_index("metric")
    assert goals.loc["fruit_veg", "direction"] == "at_least" and goals.loc["fruit_veg", "target"] == 5.0
    assert any("Goal saved" in s.value for s in at.success)
    at.selectbox(key="rev_goal_remove").select("fruit_veg")
    run(at)
    click(at, "Remove it")
    assert "fruit_veg" not in set(db.goals_df(demo)["metric"])


def test_a_goal_needs_a_target(demo):
    at = open_app()
    go(at, "Weekly review")
    at.selectbox(key="rev_goal_metric").select("steps")
    click(at, "Save goal")
    assert any("Enter the daily target" in e.value for e in at.error)


def test_suggested_goals_when_there_are_none(fresh):
    at = open_app()
    go(at, "Weekly review")
    click(at, "Add suggested goals")
    assert len(db.goals_df(fresh)) == len(db.SUGGESTED_GOALS)
    assert any("Added" in s.value for s in at.success)


def test_the_reflection_is_saved_and_last_weeks_intention_is_shown(demo):
    at = open_app()
    go(at, "Weekly review")
    assert any("Last week you wanted to" in i.value and "Go to bed before 23:00" in i.value for i in at.info)
    at.text_input(key="rev_win").input("Kept my streak")
    at.text_input(key="rev_change").input("Sleep earlier")
    click(at, "Save reflection")
    week = ins.week_start(TODAY).isoformat()
    row = db.reflections_df(demo).set_index("week_start").loc[week]
    assert row["win"] == "Kept my streak" and row["change"] == "Sleep earlier"


def test_sleep_rhythm_and_substances_sections(demo):
    at = open_app()
    go(at, "Weekly review")
    labels = [m.label for m in at.metric]
    assert {"Usual bedtime", "Regularity", "Sleep debt, 7 nights", "Alcohol"} <= set(labels)


# ---------------------------------------------------------------- energy
def test_one_tap_check_in_saves_the_chosen_part_of_the_day(demo):
    at = open_app()
    go(at, "Energy")
    at.segmented_control(key="energy_slot").set_value("Afternoon")
    run(at)
    click(at, "4  good")
    assert db.day_row(TODAY.isoformat(), demo)["energy_pm"] == 4
    assert any("afternoon energy 4 of 5" in s.value for s in at.success)
    at.segmented_control(key="energy_slot").set_value("Evening")
    run(at)
    click(at, "2  low")
    assert db.day_row(TODAY.isoformat(), demo)["energy_eve"] == 2


def test_a_check_in_on_a_fresh_person_creates_that_day(fresh):
    at = open_app()
    go(at, "Energy")
    at.segmented_control(key="energy_slot").set_value("Morning")
    run(at)
    click(at, "5  great")
    assert db.day_row(TODAY.isoformat(), fresh)["energy_am"] == 5


def test_the_energy_page_explains_what_energy_moves_with(demo):
    at = open_app()
    go(at, "Energy")
    body = texts(at)
    assert "What your energy moves with" in " ".join(s.value for s in at.subheader)
    assert "On days with more sleep," in body and "tended to be higher" in body        # the planted sleep pattern is found
    assert "not proof of cause" in body


def test_boosters_come_from_your_numbers_and_start_a_14_day_experiment(demo):
    at = open_app()
    go(at, "Energy")
    names = [b.label for b in at.button if b.key and b.key.startswith("energy_exp_")]
    assert names, "the demo person sleeps ~6.8 h and drinks coffee late: boosters expected"
    assert "Why you are seeing this" in texts(at)
    before = len(db.experiments_df(demo))
    at.button(key="energy_exp_sleep").click()
    run(at)
    e = db.experiments_df(demo)
    assert len(e) == before + 1 and e.iloc[0]["days"] == 14 and e.iloc[0]["metric"] == "energy_am"
    assert at.button(key="energy_exp_sleep").disabled and "is running" in at.button(key="energy_exp_sleep").label
    assert any("Started a 14-day experiment" in s.value for s in at.success)


def test_the_daily_plan_can_become_tick_boxes(fresh):
    at = open_app()
    go(at, "Energy")
    click(at, "Add these as daily tick-boxes")
    names = set(db.trackers_df(path=fresh)["name"])
    assert {"Morning daylight (10+ min)", "Water first thing", "Walk after lunch", "Caffeine cutoff kept"} <= names
    assert not [b for b in at.button if b.label == "Add these as daily tick-boxes"]


def test_caffeine_timing_is_compared_with_that_nights_sleep(demo):
    at = open_app()
    go(at, "Energy")
    body = texts(at)
    assert "Caffeine timing and your sleep that night" in " ".join(s.value for s in at.subheader)
    assert "After days with a later last coffee or tea" in body                        # the planted caffeine pattern


# ---------------------------------------------------------------- insights
def test_your_normal_shows_your_own_range(demo):
    at = open_app()
    go(at, "Insights")
    assert at.dataframe and any("usual" in c.value for c in at.caption)
    assert at.selectbox(key="ins_normal_metric") is not None


def test_what_affects_what_finds_the_planted_alcohol_effect_on_hrv(demo):
    at = open_app()
    go(at, "Insights")
    at.segmented_control(key="ins_section").set_value("What affects what")
    run(at)
    at.selectbox(key="ins_outcome").select("hrv_ms")
    run(at)
    assert "After days with more alcohol" in texts(at) and "lower" in texts(at)
    assert charts(at) >= 2                                                              # the bars and the scatter


def test_best_vs_tougher_days(demo):
    at = open_app()
    go(at, "Insights")
    at.segmented_control(key="ins_section").set_value("Best vs tougher days")
    run(at)
    assert "On your best-feeling days" in texts(at) and charts(at) >= 1


def test_labs_and_habits(demo):
    at = open_app()
    go(at, "Insights")
    at.segmented_control(key="ins_section").set_value("Labs and habits")
    run(at)
    at.selectbox(key="ins_lab_param").select("LDL")
    run(at)
    assert "Your habits in the 90 days before each LDL test" in texts(at)


def test_experiments_list_start_stop_and_delete(demo):
    at = open_app()
    go(at, "Insights")
    at.segmented_control(key="ins_section").set_value("Experiments")
    run(at)
    body = texts(at)
    assert "No coffee after 2 pm" in body and "Walk after lunch" in body
    assert "In progress: day 5 of 14" in body                                          # the 'Walk after lunch' one, started 4 days ago
    at.text_input(key="ins_exp_name").input("Screens off at 10 pm")
    at.selectbox(key="ins_exp_metric").select("sleep_quality")
    click(at, "Start the experiment")
    assert "Screens off at 10 pm" in set(db.experiments_df(demo)["name"])
    running = db.experiments_df(demo).set_index("name").loc["Screens off at 10 pm"]
    assert running["start_date"] == TODAY.isoformat() and running["days"] == 14
    stop = next(b for b in at.button if b.key and b.key.startswith("ins_stop_"))
    stop.click()
    run(at)
    assert db.experiments_df(demo)["stopped_on"].notna().sum() >= 1
    delete = next(b for b in at.button if b.key and b.key.startswith("ins_del_"))
    n = len(db.experiments_df(demo))
    delete.click()
    run(at)
    assert len(db.experiments_df(demo)) == n - 1


def test_an_experiment_needs_a_name(demo):
    at = open_app()
    go(at, "Insights")
    at.segmented_control(key="ins_section").set_value("Experiments")
    run(at)
    click(at, "Start the experiment")
    assert any("Give it a name" in e.value for e in at.error)


# ---------------------------------------------------------------- care
def test_the_care_calendar_shows_what_is_due(demo):
    at = open_app()
    go(at, "Care")
    counts = {m.label: m.value for m in at.metric}
    assert int(counts["Overdue"]) >= 2 and int(counts["Never done"]) >= 1            # dental and flu were done 400 days ago
    body = texts(at)
    assert "Dental check-up" in body or any("Dental" in m.value for m in at.markdown)
    assert any("lab result" in m.value for m in at.markdown)                          # HbA1c, LDL... counted from your labs


def test_done_today_moves_a_check_up_to_up_to_date(demo):
    at = open_app()
    go(at, "Care")
    dental = db.checkups_df(path=demo).query("name.str.startswith('Dental')").iloc[0]
    assert dental["last_done"] != TODAY.isoformat()
    at.button(key=f"care_done_{int(dental['id'])}").click()
    run(at)
    assert db.checkups_df(path=demo).query("name.str.startswith('Dental')").iloc[0]["last_done"] == TODAY.isoformat()
    assert any("Marked as done today" in s.value for s in at.success)


def test_add_your_own_check_up_and_suggested_ones(fresh):
    at = open_app()
    go(at, "Care")
    click(at, "Add suggested check-ups")
    assert len(db.checkups_df(path=fresh)) >= 10
    at.text_input(key="care_name").input("Skin check")
    at.number_input(key="care_months").set_value(6)
    click(at, "Add", form="care_add_form")
    assert "Skin check" in set(db.checkups_df(path=fresh)["name"])
    at.text_input(key="care_name").input("skin check")
    click(at, "Add", form="care_add_form")
    assert any("not already in the list" in e.value for e in at.error)


# ---------------------------------------------------------------- daily log: energy and custom tabs
def test_energy_and_custom_tabs_are_saved_with_the_day(demo):
    t_walk = int(db.trackers_df(path=demo).query("name == 'Walk after lunch'").iloc[0]["id"])
    t_med = int(db.trackers_df(path=demo).query("name == 'Meditation or breathing'").iloc[0]["id"])
    at = open_app()
    go(at, "Daily log")
    at.segmented_control(key="f_energy_am").set_value(3)
    at.segmented_control(key="f_energy_pm").set_value(2)
    at.number_input(key="f_nap_min").set_value(20)
    at.segmented_control(key=f"f_trk_{t_walk}").set_value("No")
    at.number_input(key=f"f_trk_{t_med}").set_value(12.0)
    click(at, "Save entry")                                                             # straight after filling the form
    row = db.day_row(TODAY.isoformat(), demo)
    assert (row["energy_am"], row["energy_pm"], row["nap_min"]) == (3, 2, 20)
    wide = db.tracker_wide(demo).set_index("date")
    assert wide.loc[pd_ts(TODAY), f"trk_{t_walk}"] == 0 and wide.loc[pd_ts(TODAY), f"trk_{t_med}"] == 12.0
    assert at.segmented_control(key=f"f_trk_{t_walk}").value is None                   # the form was emptied


def pd_ts(d):
    import pandas as pd
    return pd.Timestamp(d)


def test_a_day_with_only_a_tracker_value_is_saved(fresh):
    t = db.add_tracker("Walk", "yesno", "", fresh)
    at = open_app()
    go(at, "Daily log")
    at.segmented_control(key=f"f_trk_{t}").set_value("Yes")
    click(at, "Save entry")
    assert any("Saved 1 item" in s.value for s in at.success)
    assert not db.daily_df(fresh).empty and db.tracker_dates(fresh) == {TODAY.isoformat()}


def test_last_caffeine_time_is_saved_as_hh_mm(demo):
    import datetime
    at = open_app()
    go(at, "Daily log")
    at.time_input(key="f_last_caffeine").set_value(datetime.time(14, 30))
    click(at, "Save entry")
    assert db.day_row(TODAY.isoformat(), demo)["last_caffeine"] == "14:30"


# ---------------------------------------------------------------- setup: trackers
def test_add_and_edit_trackers_in_setup(fresh):
    at = open_app()
    go(at, "Setup")
    at.text_input(key="setup_tracker_name").input("Reading")
    at.segmented_control(key="setup_tracker_kind").set_value("A number")
    at.text_input(key="setup_tracker_unit").input("min")                                # never disabled: forms cannot react until submitted
    click(at, "Add tracker")
    t = db.trackers_df(path=fresh).iloc[0]
    assert (t["name"], t["kind"], t["unit"]) == ("Reading", "number", "min")
    at.text_input(key="setup_tracker_name").input("reading")
    click(at, "Add tracker")
    assert any("not already in the list" in e.value for e in at.error)
    at.pills(key="setup_tracker_starters").set_value(["Walk after lunch", "Water first thing"])
    run(at)
    click(at, "Add the ones I ticked")
    assert {"Walk after lunch", "Water first thing"} <= set(db.trackers_df(path=fresh)["name"])


# ---------------------------------------------------------------- overview and switching person
def test_overview_suggests_one_thing_for_right_now(demo):
    at = open_app()
    assert any("Right now:" in m.value for m in at.markdown)
    click(at, "Energy page")
    assert at.sidebar.radio(key="page").value.endswith("Energy")


def test_switching_person_clears_the_review_form(demo):
    db.create_user("Other")
    at = open_app()
    go(at, "Weekly review")
    at.text_input(key="rev_win").input("Something personal")
    run(at)
    at.sidebar.selectbox(key="who").select("Other")
    run(at)
    go(at, "Weekly review")
    assert at.text_input(key="rev_win").value == ""


# ---------------------------------------------------------------- no blood-pressure device
def test_without_bp_readings_overview_shows_energy_instead(fresh):
    db.save_daily(TODAY.isoformat(), {"weight_kg": 80, "energy_am": 4, "energy_pm": 3, "sleep_hours": 7}, path=fresh)
    at = open_app()
    labels = [m.label for m in at.metric]
    assert "Energy (7-day avg)" in labels and "Blood pressure" not in labels


def test_with_bp_readings_overview_still_shows_blood_pressure(fresh):
    db.save_daily(TODAY.isoformat(), {"weight_kg": 80, "bp_sys": 120, "bp_dia": 80}, path=fresh)
    at = open_app()
    labels = [m.label for m in at.metric]
    assert "Blood pressure" in labels and "Energy (7-day avg)" not in labels


def test_blood_pressure_inputs_move_into_the_fold_and_still_save(fresh):
    at = open_app()
    go(at, "Daily log")
    assert any("More measurements (blood pressure" in e.label for e in at.expander)
    at.number_input(key="f_bp_sys").set_value(122)
    at.number_input(key="f_bp_dia").set_value(81)
    click(at, "Save entry")
    row = db.day_row(TODAY.isoformat(), fresh)
    assert (row["bp_sys"], row["bp_dia"]) == (122, 81)
