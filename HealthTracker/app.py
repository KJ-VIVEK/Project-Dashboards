"""Health Tracker.  Run: streamlit run app.py

A private, local health diary for one or more people: a daily personal log (body, food, sleep, supplements) and
lab results with their reference ranges. Each person has their own database file in data/ (named by a SHA-256
of their name) and can lock it with a PIN. Nothing leaves this machine, except when the one person who has Garmin
sync switched on presses Refresh (see garmin_sync).
"""
import os
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st

import analytics as an
import db
import garmin_sync
import insights as ins
import plots
import reload_guard
import report
import ui
import view_care
import view_energy
import view_insights
import view_review

st.set_page_config(page_title="Health Tracker", page_icon=":material/monitor_heart:", layout="wide")


@st.cache_resource
def _module_times() -> dict:
    return {}


# Reload the helper modules if one changed on disk (Streamlit's own watcher does not always notice).
reload_guard.refresh_stale([db, an, ins, plots, ui, report, garmin_sync, view_review, view_energy, view_insights, view_care], _module_times())

DOB_MIN, DOB_MAX = date(1966, 1, 1), date(2100, 12, 31)     # years offered by the Date of birth picker
MEAL_FIELDS = ["breakfast", "lunch", "snack", "dinner"]
PERIODS = {"30 days": 30, "90 days": 90, "6 months": 180, "1 year": 365, "All": None}
PAGES = {"Overview": ":material/dashboard:", "Daily log": ":material/edit_note:",
         "Weekly review": ":material/event_repeat:", "Energy": ":material/bolt:", "Insights": ":material/lightbulb:",
         "Lab results": ":material/biotech:", "Trends": ":material/show_chart:", "Care": ":material/health_and_safety:",
         "Summary & export": ":material/description:", "Setup": ":material/settings:"}
# which daily-log fields belong to which section (for the "what is logged" badges)
DAY_SECTIONS = {
    "Body & vitals": ["weight_kg", "waist_cm", "hip_cm", "neck_cm", "body_fat_pct", "muscle_mass_kg", "visceral_fat",
                      "bp_sys", "bp_dia", "resting_hr", "spo2", "temp_c", "fasting_glucose"],
    "Food & drink": MEAL_FIELDS + ["diet_tags", "outside_food", "water_l", "tea_coffee", "sugary_drinks",
                                   "fruit_veg", "alcohol_units", "smoking"],
    "Sleep & activity": ["bedtime", "wake_time", "sleep_hours", "sleep_quality", "snoring", "exercise_type",
                         "exercise_min", "steps", "sun_min"],
    "Energy": ["energy_am", "energy_pm", "energy_eve", "nap_min", "last_caffeine"],
    "Mind": ["stress", "mood"],
    "Supplements": ["items_taken"],
    "Custom": ["trackers_logged"],
    "Notes": ["symptoms", "notes"],
}


from ui import (BAD, BLUE, GOOD, VIOLET, WARN, flag_style, flash, goto_button, parse_number, pick_date,
                recent_charts, request_go, same, show_flash, ss)

# ================================================================ users and PIN lock
users = db.list_users()
ss.setdefault("unlocked", set())
ss.setdefault("page", "Overview")

with st.sidebar:
    st.markdown("### :material/monitor_heart: Health Tracker")
    # A widget's key can't be assigned after the widget exists, so other code leaves a request here
    # and it is applied before the selectbox below is created.
    if "_pick_user" in ss:
        wanted = ss.pop("_pick_user")
        if wanted:
            ss["who"] = wanted
        else:
            ss.pop("who", None)
    current = None
    if users:
        names = [u["name"] for u in users]
        who = st.selectbox("Who is this for?", names, key="who", label_visibility="collapsed",
                           help="Each person has a separate private database.")
        current = users[names.index(who)]
    with st.expander(":material/person_add: Add a person", expanded=not users):
        with st.form("new_user", clear_on_submit=True, border=False):
            nu = st.text_input("Name", placeholder="e.g. Vivek", key="new_name")
            pin = st.text_input("PIN (optional)", type="password", help="Stored only as a salted hash.", key="new_pin")
            legacy = db.legacy_path()
            adopt = st.checkbox("Move my earlier single-user data into this person", value=True) if legacy else False
            if st.form_submit_button("Create", width="stretch", icon=":material/check:"):
                try:
                    db.create_user(nu, pin, adopt_legacy=adopt)
                    ss["_pick_user"] = " ".join(nu.split())
                    st.rerun()
                except ValueError as e:
                    st.error(str(e))

if current is None:
    st.title("Welcome :material/waving_hand:")
    st.markdown("A private health diary that lives only on this computer.")
    st.markdown("- **Daily log**: weight, BP, meals, water, sleep, supplements\n"
                "- **Lab results**: your lab's values and reference ranges, with trends\n"
                "- **Summary**: a PDF for your doctor, or a Markdown file for Claude")
    st.info("Add the first person in the sidebar to begin. Everyone gets a separate private database, and a PIN is optional.",
            icon=":material/arrow_back:")
    st.stop()

if current["locked"] and current["path"] not in ss["unlocked"]:
    st.title(f"Hi {current['name']} :material/lock:")
    with st.form("unlock", border=True):
        p = st.text_input("PIN", type="password", key="unlock_pin")
        if st.form_submit_button("Unlock", type="primary", icon=":material/lock_open:"):
            if db.verify_pin(current["path"], p):
                ss["unlocked"].add(current["path"])
                st.rerun()
            else:
                st.error("Wrong PIN.")
    st.stop()

db.set_active(current["path"])
db.init()
if ss.get("active_path") != current["path"]:        # a different person: forget the last person's half-typed forms
    for k in [k for k in ss if k.startswith(("f_", "lab_", "flash_", "del_", "edit_", "trend_", "sum_", "range_", "garmin_", "setup_", "rev_",
                                      "energy_", "ins_", "care_"))
              or k in ("summary", "ed_n", "pe_n", "ie_n", "te_n", "care_n")]:
        ss.pop(k, None)
    ss["active_path"] = current["path"]
    ss["page"] = "Overview"
    db.backup()                                      # one automatic snapshot a day, per person
UID = os.path.splitext(os.path.basename(current["path"]))[0]   # the private file ID


# ---------------------------------------------------------------- daily log: save callback
DAILY_WIDGET_KEYS = ([f"f_{k}" for k in db.NUMERIC_FIELDS] + [f"f_{k}" for k in db.TEXT_FIELDS]
                     + [f"f_{k}" for k in db.FLAG_FIELDS] + ["f_items"])


def save_day() -> None:
    db.set_active(ss["active_path"])
    day = ss["log_date"].isoformat()
    vals = {k: ss.get(f"f_{k}") for k in db.NUMERIC_FIELDS}
    vals |= {k: ss.get(f"f_{k}") for k in db.TEXT_FIELDS if k not in ("diet_tags", "bedtime", "wake_time", "last_caffeine")}
    vals["diet_tags"] = ", ".join(ss.get("f_diet_tags") or [])
    for k in ("bedtime", "wake_time", "last_caffeine"):
        t = ss.get(f"f_{k}")
        vals[k] = t.strftime("%H:%M") if t else None
    for k in db.FLAG_FIELDS:
        vals[k] = {"Yes": 1, "No": 0}.get(ss.get(f"f_{k}"))
    if vals.get("sleep_hours") is None:
        vals["sleep_hours"] = an.sleep_hours_between(vals["bedtime"], vals["wake_time"])
    taken = ss.get("f_items") or []

    problems = []
    if (vals.get("bp_sys") is None) != (vals.get("bp_dia") is None):
        problems.append("Enter both blood-pressure numbers, or neither.")
    elif vals.get("bp_sys") is not None and vals["bp_sys"] <= vals["bp_dia"]:
        problems.append("Systolic (top) BP should be higher than diastolic (bottom).")
    if problems:
        flash("daily", "error", " ".join(problems))
        return
    tracker_values = {}
    for t in db.trackers_df(active_only=True).itertuples():
        v = ss.get(f"f_trk_{t.id}")
        tracker_values[t.id] = {"Yes": 1, "No": 0}.get(v) if t.kind == "yesno" else v
    n = db.save_daily(day, vals, taken) + db.save_tracker_values(day, tracker_values)
    if n == 0:
        flash("daily", "warning", "Nothing to save: every field was blank.")
        return
    for k in [k for k in ss if k in DAILY_WIDGET_KEYS or k.startswith("f_trk_")]:   # the form is emptied: the data now lives in the database
        ss.pop(k, None)
    flash("daily", "success", f"Saved {n} item{'s' if n != 1 else ''} for {ss['log_date']:%d %b %Y}.")


def num_widget(key: str):
    label, unit, lo, hi, step, kind = db.NUMERIC_FIELDS[key]
    last = LAST.get(key)
    hint = None if last is None else f"last: {last:g}"
    if kind == "int":
        return st.number_input(f"{label} ({unit})", min_value=int(lo), max_value=int(hi), value=None,
                               step=int(step), key=f"f_{key}", placeholder=hint)
    return st.number_input(f"{label} ({unit})", min_value=float(lo), max_value=float(hi), value=None,
                           step=float(step), key=f"f_{key}", placeholder=hint)


def shift_day(delta: int | None) -> None:
    """Date buttons: -1 / +1 day, None = today."""
    ss["log_date"] = date.today() if delta is None else min(date.today(), ss["log_date"] + timedelta(days=delta))


def num_grid(keys, ncols=4):
    cols = st.columns(ncols)
    for i, k in enumerate(keys):
        with cols[i % ncols]:
            num_widget(k)


# ---------------------------------------------------------------- lab: save callback
def save_lab() -> None:
    db.set_active(ss["active_path"])
    day = ss["lab_date"].isoformat()
    params = db.parameters_df(active_only=True)
    values, bad = {}, []
    for r in params.itertuples():
        try:
            v = parse_number(ss.get(f"lab_{r.id}"))
        except ValueError:
            bad.append(r.name)
            continue
        if v is not None:
            values[int(r.id)] = v
    if bad:
        flash("lab", "error", "These values are not numbers: " + ", ".join(bad))
        return
    fasting = {"Fasting": True, "Not fasting": False}.get(ss.get("lab_fasting"))
    if not values:
        flash("lab", "warning", "Nothing to save: every value was blank.")
        return
    db.save_report(day, values, lab=ss.get("lab_name", ""), fasting=fasting, notes=ss.get("lab_notes", ""))
    fl = an.labs_flagged()
    out = fl[(fl["test_date"] == pd.Timestamp(day)) & fl["flag"].isin([an.LOW, an.HIGH])]
    msg = f"Saved {len(values)} result{'s' if len(values) != 1 else ''} for {ss['lab_date']:%d %b %Y}."
    if not out.empty:
        msg += " Outside range: " + ", ".join(f"{r.name} {r.value:g} ({r.flag.lower()})" for r in out.itertuples()) + "."
    for r in params.itertuples():
        ss.pop(f"lab_{r.id}", None)
    ss.pop("lab_notes", None)
    flash("lab", "success", msg)


def garmin_refresh(start: date, end: date, overwrite: bool, stop_after_empty: int | None = None) -> None:
    """The ONLY place the app fetches from Garmin. Called from a Refresh button click, never on page load.
    Each 4-week block is saved as soon as it is read. Raises GarminError only when nothing could be read."""
    with st.status(f"Reading Garmin from {start:%d %b %Y} to {end:%d %b %Y}...", expanded=True) as status:
        bar = st.progress(0.0)
        try:
            result = garmin_sync.run_sync(
                garmin_sync.PersonalApi(), start, end, overwrite,
                progress=lambda i, n, d: bar.progress(i / n, text=f"{d}  (block {i} of {n}, newest first)"),
                stop_after_empty_days=stop_after_empty)
        except Exception:
            status.update(label="Stopped", state="error")
            raise
        status.update(label="Stopped early" if result["stopped"] else "Finished",
                      state="error" if result["stopped"] else "complete")
    ss["garmin_result"] = result
    kept = f"; kept {result['kept']} you had already entered" if result["kept"] else ""
    if result["stopped"]:
        until = garmin_sync.blocked_until()
        flash("garmin", "warning", f"Garmin stopped the refresh early. Saved {result['written']} values read before "
              f"that{kept}." + (f" Refreshing is paused until {until:%H:%M}." if until else " Try again later."))
    elif result.get("empty_end"):
        flash("garmin", "success", f"Saved {result['written']} values{kept}. No Garmin data exists before "
              f"{result['empty_end']}, so the search stopped there.")
    else:
        flash("garmin", "success", f"Saved {result['written']} values from Garmin{kept}.")


def garmin_refresh_clicked(start: date, end: date, overwrite: bool, stop_after_empty: int | None = None) -> None:
    """Run a refresh from a button. Any failure becomes a plain message shown after the page is redrawn (so buttons
    reflect a new pause straight away). The caller reruns the page afterwards."""
    try:
        garmin_refresh(start, end, overwrite, stop_after_empty)
    except garmin_sync.GarminError as e:
        msg = str(e)
        until = garmin_sync.blocked_until() if isinstance(e, garmin_sync.RateLimited) else None
        if until and "paused until" not in msg:
            msg += f" Refreshing is paused until {until:%H:%M}."
        flash("garmin", "error", msg)
    except Exception as e:                                     # a bug or an odd reply: no traceback for the user
        flash("garmin", "error", f"Something unexpected went wrong while reading Garmin ({type(e).__name__}). Values "
              "saved before the problem are kept and nothing was deleted. If it keeps happening, tell me what you "
              "were doing.")


# ---------------------------------------------------------------- data (small, so read fresh each run)
daily = db.daily_df()
logged = an.logged_days(daily)                    # days you entered something (a Garmin-only day does not count)
flagged = an.labs_flagged()
latest = an.latest_labs(flagged)
profile = db.get_profile()
height = profile["height_cm"]
params_all = db.parameters_df()
items_all = db.items_df()
today = date.today()
today_row = db.day_row(today.isoformat())
trackers = db.trackers_df()
frame = ins.prepare(daily, db.tracker_wide())      # the daily log (plus trackers) with energy_avg, for the insight pages
cat = ins.catalog(trackers)
today_logged = not logged.empty and bool((logged["date"] == pd.Timestamp(today)).any())
LAST = {k: an.latest_value(daily, k)[0] for k in db.NUMERIC_FIELDS}   # "last: 81.2" hints in the form


def lock() -> None:
    ss["unlocked"].discard(current["path"])


if "_goto" in ss:                                    # must happen before the nav widgets are created
    _p, _sec = ss.pop("_goto")
    ss["page"] = _p
    if _sec:
        ss["lab_section"] = _sec

garmin_on = db.garmin_enabled()
pages = dict(PAGES)
if garmin_on:                                          # the Garmin page exists only for the one personal account
    pages = {**{k: v for k, v in PAGES.items() if k != "Setup"}, "Garmin": ":material/watch:", "Setup": PAGES["Setup"]}
if ss["page"] not in pages:
    ss["page"] = "Overview"

with st.sidebar:
    page = st.radio("Go to", list(pages), format_func=lambda p: f"{pages[p]} {p}", key="page",
                    label_visibility="collapsed")
    st.divider()
    if today_logged:
        st.caption(":material/check_circle: Today is logged")
    else:
        st.caption(":material/radio_button_unchecked: Nothing logged today yet")
    st.caption(f"Signed in as **{current['name']}**")
    if current["locked"]:
        st.button("Lock", icon=":material/lock:", on_click=lock, width="stretch")

st.header(f"{pages[page]} {page}")


# ================================================================ OVERVIEW
if page == "Overview":
    show_flash("garmin")
    first = current["name"].split()[0]
    hour = datetime.now().hour
    st.markdown(f"#### Good {'morning' if hour < 12 else 'afternoon' if hour < 17 else 'evening'}, {first}")

    steps = [
        ("Set your height and date of birth", bool(height) and bool(profile["dob"]), "Setup", None),
        ("Add your supplements or medicines (skip if you take none)", not items_all.empty, "Setup", None),
        ("Log your first day", not daily.empty, "Daily log", None),
        ("Add your lab's parameters and reference ranges", not params_all.empty, "Lab results",
         "Parameters & ranges"),
        ("Enter your first lab report", not flagged.empty, "Lab results", "Add results"),
    ]
    n_done = sum(1 for s_ in steps if s_[1])
    if n_done < len(steps):
        with st.container(border=True):
            st.progress(n_done / len(steps), text=f"Getting started: {n_done} of {len(steps)} done")
            for label, done, _, _ in steps:
                st.markdown(f":green[:material/check_circle:] ~~{label}~~" if done else
                            f":gray[:material/radio_button_unchecked:] {label}")
            nxt = next(s_ for s_ in steps if not s_[1])
            goto_button(f"Next: {nxt[0].split(' (')[0].lower()}", nxt[2], nxt[3], icon=":material/arrow_forward:",
                        type="primary", key="next_step")

    tip = ins.right_now(datetime.now().hour, today_row, None)
    with st.container(border=True):
        t1, t2 = st.columns([4, 1], vertical_alignment="center")
        t1.markdown(f"**:material/bolt: Right now: {tip['title']}**  \n{tip['text']}")
        with t2:
            goto_button("Energy page", "Energy", icon=":material/arrow_forward:", width="stretch", key="q_energy")

    q = st.columns(4 if garmin_on else 3)
    if garmin_on:
        with q[3]:
            if garmin_sync.has_key():
                paused = garmin_sync.blocked_until()
                if st.button("Refresh from Garmin", icon=":material/refresh:", width="stretch", key="q_garmin",
                             disabled=paused is not None,
                             help=None if not paused else f"Garmin asked us to slow down: paused until {paused:%H:%M}"):
                    garmin_refresh_clicked(*garmin_sync.incremental_window()[:2], False)
                    st.rerun()
            else:
                goto_button("Set up Garmin", "Garmin", icon=":material/watch:", width="stretch", key="q_garmin")
    with q[0]:
        goto_button("Log today", "Daily log", icon=":material/edit_note:", width="stretch", key="q_log")
    with q[1]:
        goto_button("Add a lab report", "Lab results", "Add results", icon=":material/biotech:", width="stretch",
                    key="q_lab")
    with q[2]:
        goto_button("Make a summary", "Summary & export", icon=":material/description:", width="stretch",
                    key="q_sum")

    if not daily.empty:
        def spark(col, n=30):
            v = an.window(frame, n)[col].dropna()
            return list(v) if len(v) >= 2 else None

        weights = spark("weight_kg", 90)
        w, w_date = an.latest_value(daily, "weight_kg")
        prev_w = an.previous_value(daily, "weight_kg")
        recent = an.window(daily, 7)
        bp = daily.dropna(subset=["bp_sys", "bp_dia"])
        hr, _ = an.latest_value(daily, "resting_hr")
        b = an.bmi(w, height)
        c = st.columns(6)
        c[0].metric("Weight", "-" if w is None else f"{w:.1f} kg", None if prev_w is None or w is None else
                    f"{w - prev_w:+.1f} kg", delta_color="off", border=True, chart_data=weights,
                    help=None if w_date is None else f"Last weighed {w_date:%d %b %Y}")
        c[1].metric("BMI", "-" if b is None else f"{b:.1f}", None if b is None else an.bmi_label(b),
                    delta_color="off", border=True,
                    chart_data=[an.bmi(x, height) for x in weights] if weights and height else None,
                    help="Asian-Indian cut-offs: overweight from 23, obese from 25. Needs your height in Setup.")
        if bp.empty:                              # no BP device: show how you feel instead of an empty card
            energy_ = an.window(frame, 7)["energy_avg"].dropna()
            c[2].metric("Energy (7-day avg)", ins.fmt_value(energy_.mean() if len(energy_) else None, "1-5"),
                        border=True, chart_data=spark("energy_avg", 30) if "energy_avg" in frame else None,
                        help="Rate your energy on the Energy page or in the Daily log.")
        else:
            c[2].metric("Blood pressure", f"{bp.iloc[-1]['bp_sys']:.0f}/{bp.iloc[-1]['bp_dia']:.0f}",
                        an.bp_label(bp.iloc[-1]["bp_sys"], bp.iloc[-1]["bp_dia"]),
                        delta_color="off", border=True, chart_data=spark("bp_sys", 90))
        c[3].metric("Resting heart rate", "-" if hr is None else f"{hr:.0f} bpm", border=True,
                    chart_data=spark("resting_hr"))
        c[4].metric("Sleep (7-day avg)", "-" if recent["sleep_hours"].dropna().empty else
                    f"{recent['sleep_hours'].mean():.1f} h", border=True, chart_data=spark("sleep_hours"),
                    chart_type="bar")
        c[5].metric("Water (7-day avg)", "-" if recent["water_l"].dropna().empty else
                    f"{recent['water_l'].mean():.1f} L", border=True, chart_data=spark("water_l"), chart_type="bar")
        st.caption(f"{len(an.window(logged, 30))} of the last 30 days logged by you. "
                   "Cards show the last 30-90 days.")

        charts_ = recent_charts(an.window(frame, 30), 150)
        minis = [(t, charts_[t]) for t in ("Weight (kg)", "Blood pressure (mmHg)" if not bp.empty else "Energy (1-5)",
                                           "Sleep (h)", "Steps")]
        for col, (title, chart) in zip(st.columns(len(minis)), minis):
            with col:
                st.caption(f"**{title}**, last 30 days")
                if chart is None:
                    st.caption("No data yet.")
                else:
                    st.altair_chart(chart, width="stretch", alt=f"{title} over the last 30 days")

    if not latest.empty:
        st.subheader("Latest lab results")
        counts = latest["flag"].value_counts()
        st.caption(f"Latest report {latest['test_date'].max():%d %b %Y}  |  "
                   f"{counts.get(an.NORMAL, 0)} in range, {counts.get(an.HIGH, 0)} high, "
                   f"{counts.get(an.LOW, 0)} low, {counts.get(an.NO_RANGE, 0)} without a range")
        bad = latest[latest["flag"].isin([an.LOW, an.HIGH])]
        if bad.empty:
            st.success("Every latest result that has a reference range is within range.", icon=":material/check_circle:")
        else:
            st.warning(f"{len(bad)} parameter{'s' if len(bad) != 1 else ''} outside the reference range.",
                       icon=":material/error:")
        rp = plots.range_position(latest)
        if rp is not None:
            st.altair_chart(rp, width="stretch", alt="Latest lab results against their reference ranges")
        if not bad.empty:
            with st.expander("Results outside the range, as a table"):
                view = bad[["name", "value", "unit", "range", "flag", "prev_value", "trend", "test_date"]].rename(columns={
                    "name": "Parameter", "value": "Result", "unit": "Unit", "range": "Range", "flag": "Flag",
                    "prev_value": "Previous", "trend": "Trend", "test_date": "Date"})
                st.dataframe(view.style.map(flag_style, subset=["Flag"]).format({"Date": lambda d: f"{d:%d %b %Y}"}),
                             hide_index=True, width="stretch", alt="Latest lab results outside the reference range")


# ================================================================ DAILY LOG
elif page == "Daily log":
    show_flash("daily")
    ss.setdefault("log_date", today)
    d0, d1, d2, d3 = st.columns([1, 2, 1, 1], vertical_alignment="bottom")
    d0.button("Previous", icon=":material/chevron_left:", on_click=shift_day, args=(-1,), width="stretch",
              key="day_prev")
    day = d1.date_input("Date", max_value=today, key="log_date", format="DD/MM/YYYY")
    d2.button("Next", icon=":material/chevron_right:", on_click=shift_day, args=(1,), width="stretch",
              disabled=day >= today, key="day_next")
    d3.button("Today", icon=":material/today:", on_click=shift_day, args=(None,), width="stretch",
              disabled=day == today, key="day_today")

    existing = db.day_row(day.isoformat())
    if existing:
        with st.container(horizontal=True):
            for label, keys in DAY_SECTIONS.items():
                done = any(existing.get(k) not in (None, "", []) for k in keys)
                st.badge(label, icon=":material/check:" if done else None, color="green" if done else "gray")
        st.caption("Green sections already have something saved for this day. Fields you leave blank are kept "
                   "as they are, so you can log in pieces through the day.")
        from_garmin = db.garmin_fields_for(day.isoformat())
        if from_garmin:
            names_ = [db.NUMERIC_FIELDS[k][0] if k in db.NUMERIC_FIELDS else k.replace("_", " ").capitalize()
                      for k in from_garmin]
            st.caption(":material/watch: Imported from Garmin: " + ", ".join(names_) + ". Type over any of these "
                       "and the value becomes yours; later syncs will leave it alone.")
    else:
        st.caption("Nothing saved for this day yet. Fill in whatever you have; every field is optional.")
    items = db.items_df(active_only=True)

    with st.form("daily_form", border=True):
        t_body, t_food, t_sleep, t_energy, t_mind, t_supp, t_custom, t_notes = st.tabs(
            [":material/monitor_weight: Body & vitals", ":material/restaurant: Food & drink",
             ":material/bedtime: Sleep & activity", ":material/bolt: Energy", ":material/mood: Mind",
             ":material/medication: Supplements", ":material/checklist: Custom", ":material/sticky_note_2: Notes"])
        with t_body:
            num_grid(["weight_kg", "waist_cm", "hip_cm", "neck_cm"])
            num_grid(["resting_hr", "spo2"])
            with st.expander("More measurements (blood pressure, body fat, temperature...)"):
                num_grid(["bp_sys", "bp_dia", "body_fat_pct", "muscle_mass_kg"])
                num_grid(["visceral_fat", "temp_c", "fasting_glucose"])
        with t_food:
            m = st.columns(2)
            for i, k in enumerate(MEAL_FIELDS):
                m[i % 2].text_input(k.capitalize(), key=f"f_{k}", placeholder="What did you have?")
            f1, f2 = st.columns([3, 1])
            f1.multiselect("Diet tags", db.DIET_TAGS, key="f_diet_tags", accept_new_options=True,
                           placeholder="Pick or type a tag")
            f2.segmented_control("Outside / junk food today?", ["Yes", "No"], key="f_outside_food")
            num_grid(["water_l", "tea_coffee", "sugary_drinks", "fruit_veg"])
            num_grid(["alcohol_units", "smoking"])
        with t_sleep:
            s_ = st.columns(4)
            s_[0].time_input("Bedtime", value=None, key="f_bedtime", step=300)
            s_[1].time_input("Wake time", value=None, key="f_wake_time", step=300)
            with s_[2]:
                num_widget("sleep_hours")
            with s_[3]:
                st.segmented_control("Sleep quality (1-5)", [1, 2, 3, 4, 5], key="f_sleep_quality")
            st.caption("Leave sleep hours empty and it is worked out from bedtime and wake time.")
            a = st.columns(4)
            a[0].text_input("Exercise type", key="f_exercise_type", placeholder="Walk, gym, cricket...")
            with a[1]:
                num_widget("exercise_min")
            with a[2]:
                num_widget("steps")
            with a[3]:
                num_widget("sun_min")
            st.segmented_control("Snoring last night?", ["Yes", "No"], key="f_snoring")
        with t_energy:
            e1, e2, e3 = st.columns(3)
            e1.segmented_control("Morning energy (1 flat - 5 great)", [1, 2, 3, 4, 5], key="f_energy_am")
            e2.segmented_control("Afternoon energy", [1, 2, 3, 4, 5], key="f_energy_pm")
            e3.segmented_control("Evening energy", [1, 2, 3, 4, 5], key="f_energy_eve")
            n1, n2 = st.columns(2)
            with n1:
                num_widget("nap_min")
            n2.time_input("Last coffee / tea / caffeine", value=None, key="f_last_caffeine", step=900,
                          help="The time of your last caffeinated drink today. The Energy page shows how it affects your sleep.")
        with t_mind:
            k1, k2 = st.columns(2)
            k1.segmented_control("Stress (1 calm - 5 high)", [1, 2, 3, 4, 5], key="f_stress")
            k2.segmented_control("Mood (1 low - 5 great)", [1, 2, 3, 4, 5], key="f_mood")
        with t_supp:
            if items.empty:
                st.caption("Add your supplements and medicines in Setup to tick them here.")
            else:
                labels = {int(r.id): f"{r.name}" + (f" ({r.dose})" if r.dose else "") for r in items.itertuples()}
                st.pills("Taken today", list(labels), format_func=labels.get, selection_mode="multi",
                         key="f_items")
        with t_custom:
            active_trackers = trackers[trackers["active"] == 1]
            if active_trackers.empty:
                st.caption("Add your own yes/no or number items (daylight, a walk after lunch, meditation minutes...) in "
                           "Setup, or from the Energy page.")
            for cols_, t in zip(st.columns(3) * 99, active_trackers.itertuples()):
                with cols_:
                    if t.kind == "yesno":
                        st.segmented_control(t.name, ["Yes", "No"], key=f"f_trk_{t.id}")
                    else:
                        st.number_input(f"{t.name} ({t.unit})" if t.unit else t.name, value=None, step=1.0, min_value=0.0,
                                        key=f"f_trk_{t.id}")
        with t_notes:
            st.text_input("Symptoms", key="f_symptoms", placeholder="Headache, acidity, back pain...")
            st.text_input("Notes", key="f_notes", placeholder="Anything worth remembering")
        st.caption("All tabs are saved together with one button.")
        st.form_submit_button("Save entry", type="primary", icon=":material/save:", on_click=save_day)

    if not daily.empty:
        st.subheader("Recent entries")
        grid = recent_charts(an.window(frame, 30), 160)
        shown = [(t, c) for t, c in grid.items() if c is not None]
        for row in range(0, len(shown), 3):
            for col, (title, chart) in zip(st.columns(3), shown[row:row + 3]):
                with col:
                    st.caption(f"**{title}**, last 30 days")
                    st.altair_chart(chart, width="stretch", alt=f"{title} over the last 30 days")
        if not shown:
            st.caption("Charts appear once a few days have weight, blood pressure, sleep, water, steps or exercise.")

        with st.expander("Recent entries as a table"):
            recent = daily.sort_values("date", ascending=False).head(14).copy()
            recent["BP"] = [f"{s_:.0f}/{d_:.0f}" if pd.notna(s_) and pd.notna(d_) else "" for s_, d_ in
                            zip(recent["bp_sys"], recent["bp_dia"])]
            view = recent[["date", "weight_kg", "BP", "sleep_hours", "water_l", "steps", "exercise_min",
                           "breakfast", "lunch", "dinner"]].rename(columns={
                "date": "Date", "weight_kg": "Weight", "sleep_hours": "Sleep (h)", "water_l": "Water (L)",
                "steps": "Steps", "exercise_min": "Exercise (min)", "breakfast": "Breakfast", "lunch": "Lunch",
                "dinner": "Dinner"})
            st.dataframe(view, hide_index=True, width="stretch", alt="The last 14 daily entries",
                         column_config={"Date": st.column_config.DateColumn(format="DD MMM YYYY")})

        with st.expander("Correct or delete entries"):
            span = st.segmented_control("Show", ["Last 30 days", "Last 90 days", "All"], default="Last 30 days",
                                        key="edit_span")
            rows = {"Last 30 days": 30, "Last 90 days": 90}.get(span)
            src = daily.sort_values("date", ascending=False)
            src = src.head(rows) if rows else src
            edit_view = src.assign(date=src["date"].dt.strftime("%Y-%m-%d")).set_index("date")[db.DAILY_COLUMNS]
            ed_key = f"daily_editor_{ss.get('ed_n', 0)}"
            cfg = {k: st.column_config.NumberColumn(f"{v[0]} ({v[1]})", min_value=v[2], max_value=v[3])
                   for k, v in db.NUMERIC_FIELDS.items()}
            st.data_editor(edit_view, num_rows="delete", key=ed_key, column_config=cfg, width="stretch",
                           alt="Editable table of daily entries")
            st.caption("Edit a cell, or select rows and press Delete. Clear a cell to remove that value. "
                       "A backup is taken before any delete. Outside / junk food and snoring: 1 = yes, 0 = no.")
            if st.button("Save corrections", icon=":material/done_all:", key="save_corrections"):
                state = ss[ed_key]
                gone = [edit_view.index[p] for p in state["deleted_rows"]]
                for pos, change in state["edited_rows"].items():
                    if pos not in state["deleted_rows"]:
                        db.update_daily(edit_view.index[pos], change)
                db.delete_days(gone)
                ss["ed_n"] = ss.get("ed_n", 0) + 1
                flash("daily", "success", f"Corrections saved ({len(gone)} day(s) deleted).")
                st.rerun()


# ================================================================ WEEKLY REVIEW, ENERGY, INSIGHTS, CARE
elif page == "Weekly review":
    view_review.render(frame, cat, today)

elif page == "Energy":
    _goals = db.goals_df()
    _need = _goals[(_goals["metric"] == "sleep_hours") & (_goals["direction"] == "at_least")]
    view_energy.render(frame, cat, today, today_row, float(_need.iloc[0]["target"]) if not _need.empty else 7.0)

elif page == "Insights":
    view_insights.render(frame, cat, flagged, today)

elif page == "Care":
    view_care.render(flagged, profile, today)


# ================================================================ LAB RESULTS
elif page == "Lab results":
    ss.setdefault("lab_section", "Add results")
    section = st.segmented_control("Lab section", ["Add results", "History", "Parameters & ranges"],
                                   key="lab_section", label_visibility="collapsed") or "Add results"
    params = params_all[params_all["active"] == 1]

    if section == "Add results":
        show_flash("lab")
        if params.empty:
            st.info("No lab parameters yet. Add the tests your lab reports, with their reference ranges. "
                    "The common panel is a quick start.", icon=":material/biotech:")
            if st.button("Load the common panel (names and units, no ranges)", icon=":material/playlist_add:",
                         type="primary"):
                n = db.load_common_panel()
                flash("lab", "success", f"Added {n} parameters. Now fill in your lab's reference ranges.")
                request_go("Lab results", "Parameters & ranges")
                st.rerun()
            goto_button("Add parameters one by one", "Lab results", "Parameters & ranges",
                        icon=":material/arrow_forward:", key="to_params")
        else:
            h1, h2, h3 = st.columns([1, 2, 1], vertical_alignment="bottom")
            test_day = h1.date_input("Test date", value=today, max_value=today, key="lab_date", format="DD/MM/YYYY")
            h2.text_input("Lab", value=db.last_lab_name(), key="lab_name", placeholder="Name of the lab")
            h3.segmented_control("Sample", ["Fasting", "Not fasting"], key="lab_fasting")
            if (db.reports_df()["test_date"] == test_day.isoformat()).any():
                st.caption("A report already exists for this date. Values you enter replace the stored ones; "
                           "blanks are kept.")
            st.caption("Type values as printed on the report. The grey hint in each box is the current reference "
                       "range. Tests you did not take can stay empty.")
            with st.form("lab_form", border=True):
                groups = [g for g, _ in params.groupby("grp", sort=True)]
                for tab, grp in zip(st.tabs([f"{g} ({(params['grp'] == g).sum()})" for g in groups]), groups):
                    with tab:
                        cols = st.columns(3)
                        for i, r in enumerate(params[params["grp"] == grp].itertuples()):
                            cols[i % 3].text_input(f"{r.name}" + (f" ({r.unit})" if r.unit else ""),
                                                   key=f"lab_{r.id}", placeholder=an.range_text(r.low, r.high))
                st.text_input("Notes for this report", key="lab_notes", placeholder="On medication, unwell, etc.")
                st.form_submit_button("Save results", type="primary", icon=":material/save:", on_click=save_lab)

    elif section == "History":
        if flagged.empty:
            st.info("No lab results yet.", icon=":material/biotech:")
            goto_button("Add your first report", "Lab results", "Add results", icon=":material/add:", key="h_add")
        else:
            groups_ = sorted(flagged["grp"].unique())
            picked = st.pills("Groups", groups_, default=groups_, selection_mode="multi", key="hist_groups") or groups_
            names_ = list(flagged[flagged["grp"].isin(picked)]["name"].unique())
            grid_ = plots.lab_grid(flagged, names=names_)
            if grid_ is not None:
                st.altair_chart(grid_, width="stretch", alt="Every lab parameter over time against its reference range")
            st.caption("Green band = the reference range that applied at the time (it follows range changes). "
                       "Red dot = high, amber = low.")
            with st.expander("All results as a table"):
                fl = flagged.assign(col=flagged["test_date"].dt.strftime("%d %b %Y"))
                order = list(fl.sort_values("test_date")["col"].unique())
                keys = ["grp", "name", "unit"]
                vals = fl.pivot_table(index=keys, columns="col", values="value", aggfunc="last")[order]
                flg = fl.pivot_table(index=keys, columns="col", values="flag", aggfunc="last")[order]
                cur = params_all.set_index(["grp", "name", "unit"])
                vals.insert(0, "Range now", [an.range_text(cur.loc[i, "low"], cur.loc[i, "high"]) if i in cur.index
                                             else "-" for i in vals.index])
                flg = flg.reindex(index=vals.index)
                vals = vals.reset_index().rename(columns={"grp": "Group", "name": "Parameter", "unit": "Unit"})
                css = pd.DataFrame("", index=vals.index, columns=vals.columns)
                for c in order:
                    css[c] = [flag_style(f) if isinstance(f, str) else "" for f in flg[c]]
                st.dataframe(vals.style.apply(lambda _: css, axis=None).format({c: "{:g}" for c in order}, na_rep=""),
                             hide_index=True, width="stretch", alt="Lab results by parameter and test date")
                st.caption("Red = high, amber = low, judged against the range that applied on that test date.")

            with st.expander("Remove a result or a whole report"):
                dates = db.reports_df()["test_date"].tolist()[::-1]
                d = st.selectbox("Report date", dates, key="del_report_date")
                rows_d = flagged[flagged["test_date"] == pd.Timestamp(d)]
                p = st.selectbox("Single result (optional)", ["- whole report -"] + list(rows_d["name"]),
                                 key="del_result_name")
                ok = st.checkbox("Yes, delete it (a backup is taken first)", key="del_lab_confirm")
                if st.button("Delete", disabled=not ok, icon=":material/delete:", key="del_lab_btn"):
                    if p == "- whole report -":
                        db.delete_report(d)
                    else:
                        db.delete_result(d, int(rows_d[rows_d["name"] == p]["parameter_id"].iloc[0]))
                    flash("lab", "success", "Deleted.")
                    st.rerun()

    else:  # Parameters & ranges
        show_flash("lab")
        st.caption("Your lab's name, unit and reference range for each test. When the lab changes a range, edit it "
                   "here and keep the history, so older results are still judged by the range they were reported with.")
        with st.form("add_param", border=True, clear_on_submit=True):
            st.markdown("**Add a parameter**")
            a1, a2, a3 = st.columns([2, 2, 1])
            n_ = a1.text_input("Name", placeholder="e.g. Vitamin D (25-OH)")
            groups = sorted(set(params_all["grp"]) | {"Other"})
            g_ = a2.selectbox("Group", groups, accept_new_options=True, index=groups.index("Other"))
            u_ = a3.text_input("Unit", placeholder="ng/mL")
            b1, b2 = st.columns(2)
            lo_ = b1.number_input("Low (leave empty if none)", value=None, step=0.1, format="%g")
            hi_ = b2.number_input("High (leave empty if none)", value=None, step=0.1, format="%g")
            if st.form_submit_button("Add parameter", icon=":material/add:"):
                if db.add_parameter(n_, g_, u_, lo_, hi_) is None:
                    st.error("Give it a name that is not already in the list.")
                else:
                    flash("lab", "success", f"Added {n_}.")
                    st.rerun()
        if st.button("Load the common panel (names and units, no ranges)", icon=":material/playlist_add:",
                     help="Adds about 40 usual tests (diabetes, lipids, liver, kidney, thyroid, blood count, vitamins). "
                          "Existing ones are skipped. Ranges are left empty for you to copy from your lab report."):
            flash("lab", "success", f"Added {db.load_common_panel()} parameters.")
            st.rerun()

        if not params_all.empty:
            st.markdown("**Edit parameters and ranges**")
            ed_view = params_all.set_index("id")[["grp", "name", "unit", "low", "high", "active", "range_since"]]
            ed_view["active"] = ed_view["active"].astype(bool)
            rkey = f"param_editor_{ss.get('pe_n', 0)}"
            edited = st.data_editor(
                ed_view, key=rkey, width="stretch", alt="Editable table of lab parameters and reference ranges",
                disabled=["range_since"], column_config={
                    "grp": st.column_config.TextColumn("Group"), "name": st.column_config.TextColumn("Parameter"),
                    "unit": st.column_config.TextColumn("Unit"),
                    "low": st.column_config.NumberColumn("Low", format="%g"),
                    "high": st.column_config.NumberColumn("High", format="%g"),
                    "active": st.column_config.CheckboxColumn("Active", help="Untick to hide it from the entry form. History is kept."),
                    "range_since": st.column_config.TextColumn("Range since")})
            hist = st.toggle("The lab changed a range: keep the old range for older results", value=True,
                             key="range_hist")
            eff = st.date_input("New range applies from", value=today, max_value=today,
                                key="range_from", format="DD/MM/YYYY", disabled=not hist)
            if st.button("Save changes", type="primary", icon=":material/save:", key="save_params"):
                changed, failed = 0, []
                for pid, row in edited.iterrows():
                    o = ed_view.loc[pid]
                    if any(not same(row[c], o[c]) for c in ("grp", "name", "unit", "active")):
                        if db.update_parameter(pid, row["name"], row["grp"], row["unit"], bool(row["active"])):
                            changed += 1
                        else:
                            failed.append(str(o["name"]))
                    if not same(row["low"], o["low"]) or not same(row["high"], o["high"]):
                        db.set_range(pid, row["low"], row["high"], eff.isoformat(), keep_history=hist)
                        changed += 1
                ss["pe_n"] = ss.get("pe_n", 0) + 1
                done = f"Saved {changed} change{'s' if changed != 1 else ''}."
                if failed:
                    flash("lab", "warning", done + " Not saved, because the new name is empty or already used: "
                          + ", ".join(failed) + ".")
                else:
                    flash("lab", "success", done)
                st.rerun()
            with st.expander("Range history"):
                rh = db.ranges_df()
                if rh.empty:
                    st.caption("No ranges yet.")
                else:
                    rh = rh.assign(effective_from=rh["effective_from"].replace(db.EPOCH, "start"))
                    st.dataframe(rh[["name", "effective_from", "low", "high"]].rename(columns={
                        "name": "Parameter", "effective_from": "From", "low": "Low", "high": "High"}),
                        hide_index=True, width="stretch", alt="History of reference ranges")


# ================================================================ TRENDS
elif page == "Trends":
    st.subheader("Personal log")
    pick_metrics = {"Blood pressure": ("bp", "mmHg")}
    for k in ["weight_kg", "waist_cm", "resting_hr", "body_fat_pct", "sleep_hours", "water_l", "steps",
              "exercise_min", "alcohol_units", "stress", "mood", "fasting_glucose", "muscle_mass_kg",
              "fruit_veg", "sun_min", "hr_avg", "hrv_ms", "stress_avg", "fitness_age", "vo2max", "calories_total",
              "distance_km", "floors", "respiration_avg", "body_battery_max", "intensity_moderate_min"]:
        if k in daily and daily[k].notna().any():
            pick_metrics[f"{db.NUMERIC_FIELDS[k][0]} ({db.NUMERIC_FIELDS[k][1]})"] = (k, db.NUMERIC_FIELDS[k][1])
    if "bp_sys" not in daily or daily["bp_sys"].dropna().empty:
        pick_metrics.pop("Blood pressure")
    if not pick_metrics:
        st.info("Charts appear once you have logged a few days.", icon=":material/show_chart:")
        goto_button("Log today", "Daily log", icon=":material/edit_note:", key="t_log")
    else:
        t1, t2 = st.columns([2, 3], vertical_alignment="bottom")
        metric = t1.selectbox("Metric", list(pick_metrics), key="trend_metric")
        span = t2.segmented_control("Period", list(PERIODS), default="90 days", key="trend_period") or "90 days"
        win = an.window(daily, PERIODS[span])
        key_, unit_ = pick_metrics[metric]
        if key_ == "bp":
            chart = plots.multi_line(win, "date", {"bp_sys": ("Systolic", BAD), "bp_dia": ("Diastolic", BLUE)},
                                     None, unit_, 320)
        else:
            chart = plots.line(win, "date", key_, None, unit_, GOOD, 320, average=7)
        if chart is None:
            st.caption("No readings in this period.")
        else:
            st.altair_chart(chart, width="stretch", alt=f"{metric} over time")
            if key_ != "bp":
                readings = win[key_].dropna()
                st.caption(f"{len(readings)} readings  |  min {readings.min():g}  |  average {readings.mean():.1f}  |  "
                           f"max {readings.max():g}  |  dashed line = rolling average of 7 readings")

    ext = an.window(daily, PERIODS.get(ss.get("trend_period") or "90 days", 90))
    extras = [
        ("Sleep stages (minutes)", plots.stacked_bars(ext, "date", {
            "sleep_deep_min": ("Deep", VIOLET), "sleep_light_min": ("Light", BLUE),
            "sleep_rem_min": ("REM", GOOD), "sleep_awake_min": ("Awake", BAD)}, None, "min", 220)),
        ("Intensity minutes", plots.stacked_bars(ext, "date", {
            "intensity_moderate_min": ("Moderate", WARN), "intensity_vigorous_min": ("Vigorous", BAD)}, None, "min", 220)),
        ("Stress and Body Battery (0-100)", plots.multi_line(ext, "date", {
            "stress_avg": ("Stress average", BAD), "stress_max": ("Stress max", WARN),
            "body_battery_max": ("Body Battery high", GOOD), "body_battery_min": ("Body Battery low", BLUE)},
            None, "", 220)),
        ("Heart rate: resting, average, max (bpm)", plots.multi_line(ext, "date", {
            "resting_hr": ("Resting", GOOD), "hr_avg": ("Average", BLUE), "hr_max": ("Max", BAD)}, None, "", 220)),
        ("Calories (kcal)", plots.multi_line(ext, "date", {
            "calories_total": ("Total", WARN), "calories_active": ("Active", BAD)}, None, "", 220)),
        ("HRV and fitness (overnight HRV ms, VO2 max)", plots.multi_line(ext, "date", {
            "hrv_ms": ("HRV", VIOLET), "vo2max": ("VO2 max", GOOD)}, None, "", 220)),
    ]
    extras = [(t, c) for t, c in extras if c is not None]
    if extras:
        st.subheader("Sleep, activity and Garmin metrics")
        for row in range(0, len(extras), 2):
            for col, (title, chart) in zip(st.columns(2), extras[row:row + 2]):
                with col:
                    st.caption(f"**{title}**")
                    st.altair_chart(chart, width="stretch", alt=title)

    hr_days = db.intraday_days("heart_rate")
    if hr_days:
        st.subheader("Heart rate through the day")
        pick_day = st.selectbox("Day", hr_days, key="trend_hr_day")
        curve = db.intraday_df(pick_day, "heart_rate")
        rest = daily.loc[daily["date"] == pd.Timestamp(pick_day), "resting_hr"].dropna()
        st.altair_chart(plots.day_curve(curve, None, "bpm", None if rest.empty else float(rest.iloc[0]), BAD, 280),
                        width="stretch", alt=f"Heart rate through {pick_day}")
        st.caption(f"min {curve['value'].min():.0f}  |  average {curve['value'].mean():.0f}  |  "
                   f"max {curve['value'].max():.0f} bpm" + ("  |  dashed line = resting heart rate" if not rest.empty else ""))

    st.subheader("Lab parameters")
    if flagged.empty:
        st.info("Lab charts appear once you have saved a report.", icon=":material/biotech:")
        goto_button("Add a lab report", "Lab results", "Add results", icon=":material/biotech:", key="t_lab")
    else:
        names = list(flagged.drop_duplicates("parameter_id").sort_values(["grp", "name"])["name"])
        pname = st.selectbox("Parameter", names, key="trend_lab")
        g = flagged[flagged["name"] == pname].sort_values("test_date")
        rng = db.ranges_df()
        rng = rng[rng["parameter_id"] == int(g["parameter_id"].iloc[0])]
        st.altair_chart(plots.lab_trend(g, rng), width="stretch",
                        alt=f"{pname} results over time against the reference range")
        st.caption("Green band = reference range (follows range changes over time).")
        st.dataframe(g[["test_date", "value", "range", "flag"]].rename(columns={
            "test_date": "Date", "value": "Result", "range": "Range", "flag": "Flag"}).sort_values("Date", ascending=False)
            .style.map(flag_style, subset=["Flag"]).format({"Date": lambda d: f"{d:%d %b %Y}"}),
            hide_index=True, width="stretch", alt=f"{pname} results")


# ================================================================ SUMMARY & EXPORT
elif page == "Summary & export":
    st.markdown("One file with your latest labs, trends, lifestyle averages and current supplements. "
                "Give the **PDF** to a doctor; the **Markdown** is plain text that is easy to paste or upload "
                "into a chat with Claude.")
    c1, c2 = st.columns([1, 3], vertical_alignment="bottom")
    p_ = c1.selectbox("Personal log period", list(PERIODS), index=1, key="sum_period")
    inc_ = c2.pills("Include", list(report.SECTION_CHOICES), default=list(report.SECTION_CHOICES),
                    format_func=report.SECTION_CHOICES.get, selection_mode="multi", key="sum_include",
                    help="Untick anything you would rather not share. Overview and your notes always stay.")
    inc_name = st.toggle("Include my name", value=False, key="sum_name",
                         help="Off by default, so a file you share carries no name.")
    notes_ = st.text_area("Questions or notes for the doctor (optional)", key="sum_notes",
                          placeholder="One per line, e.g. Is my LDL target still right?")
    if st.button("Generate summary", type="primary", icon=":material/description:", key="sum_go"):
        s_ = report.build_summary(days=PERIODS[p_], include_name=inc_name, doctor_notes=notes_, include=inc_ or [])
        ss["summary"] = {"md": report.to_markdown(s_), "pdf": report.to_pdf(s_),
                         "stamp": datetime.now().strftime("%Y-%m-%d")}
    out = ss.get("summary")
    if out:
        d1, d2, _ = st.columns([1, 1, 3])
        d1.download_button("Download PDF", out["pdf"], f"health-summary-{out['stamp']}.pdf", "application/pdf",
                           icon=":material/picture_as_pdf:", on_click="ignore", key="dl_pdf", width="stretch")
        d2.download_button("Download Markdown", out["md"], f"health-summary-{out['stamp']}.md", "text/markdown",
                           icon=":material/markdown:", on_click="ignore", key="dl_md", width="stretch")
        st.caption("Made in memory and handed to your browser; nothing is saved by the app or sent anywhere. "
                   "If you give the file to Claude or anyone else, that is you choosing to share it.")
        with st.expander("Preview", expanded=True):
            st.markdown(out["md"])


# ================================================================ GARMIN (personal account only)
elif page == "Garmin":
    show_flash("garmin")
    key_hint = db.secret_hint("garmin_api_key")
    st.info("**Nothing is fetched until you press Refresh.** Saving a key and opening this page make no network call. "
            "Refresh reads your own data from Garmin's official Personal API, read-only. Your API key is stored in "
            "your database in `data/` (never in the repo) and is left out of backups and downloads.",
            icon=":material/cloud:")

    if key_hint is None:
        st.subheader("Save your Garmin personal API key")
        st.markdown("Create one on Garmin Connect (web) under **Settings > Personal API Key** "
                    f"([open it]({garmin_sync.KEY_URL})). Garmin shows the key **once**, and it expires after the "
                    "period you choose (30 days to a year), so save it here straight away.")
        with st.form("garmin_key_form", border=True, clear_on_submit=True):
            new_key = st.text_input("Personal API key", type="password", key="garmin_key_input", autocomplete="off")
            if st.form_submit_button("Save key", type="primary", icon=":material/key:"):
                try:
                    garmin_sync.save_key(new_key)
                    flash("garmin", "success", "Key saved. Press Refresh to fetch your data.")
                    st.rerun()
                except garmin_sync.GarminError as e:
                    st.error(str(e))
    else:
        last = db.get_meta("garmin_last_sync")
        oldest = db.get_meta("garmin_oldest_day")
        c1, c2, c3 = st.columns(3)
        c1.metric("API key", f"saved ({key_hint})", border=True)
        c2.metric("Last refresh", "never" if not last else f"{datetime.fromisoformat(last):%d %b %H:%M}", border=True)
        c3.metric("Fetched back to", "-" if not oldest else f"{date.fromisoformat(oldest):%d %b %Y}", border=True,
                  help="The oldest day already read from Garmin. 'Earlier history' continues before it.")

        paused = garmin_sync.blocked_until()
        inc_start, inc_end, last_day, capped = garmin_sync.incremental_window()
        _, inc_reqs = garmin_sync.estimate_requests(inc_start, inc_end)
        if last_day:
            st.caption(f"**Refresh reads only what is new.** The last refresh read up to {last_day:%d %b %Y}, so this one "
                       f"reads {inc_start:%d %b} to {inc_end:%d %b} ({(inc_end - inc_start).days + 1} days, about "
                       f"{inc_reqs} requests). The last day or two are read again because they were still filling up.")
        else:
            st.caption("**Nothing has been refreshed yet,** so the first Refresh reads the last 7 days (about "
                       f"{inc_reqs} requests). After that, each Refresh reads only what is new. For older data use "
                       "'Fetch a specific range' below.")
        if capped:
            st.warning(f"The last refresh was more than {garmin_sync.MAX_DAYS} days ago, so this one reads only the "
                       f"latest {garmin_sync.MAX_DAYS} days. The older gap can be filled with 'Fetch a specific range'.",
                       icon=":material/history:")
        overwrite = st.toggle("Also replace values I typed by hand", value=False, key="garmin_overwrite",
                              help="Off by default: a value you typed is never replaced. Values an earlier "
                                   "Garmin refresh wrote are always updated.")
        if paused:
            st.warning(f"Garmin asked us to slow down (too many requests). Refresh is paused until {paused:%H:%M}; "
                       "pressing it sooner would only make the wait longer. Nothing is lost.", icon=":material/timer:")
        if st.button("Refresh from Garmin", type="primary", icon=":material/refresh:", key="garmin_refresh_btn",
                     disabled=paused is not None):
            garmin_refresh_clicked(inc_start, inc_end, overwrite)
            st.rerun()

        with st.expander("Fetch a specific range (older data, or to read some days again)"):
            opts = ["Last 7 days", "Last 30 days", "Last 90 days", "Earlier history", "Custom dates"]
            choice = st.segmented_control("Range", opts, default="Last 30 days", key="garmin_period", required=True)
            floor = garmin_sync.history_floor(profile["dob"])
            r_start = r_end = stop_empty = None
            if choice in ("Last 7 days", "Last 30 days", "Last 90 days"):
                r_start, r_end = garmin_sync.window(int(choice.split()[1]), None)
            elif choice == "Earlier history":
                years = st.number_input("How many years further back?", min_value=1, max_value=40, value=1, step=1,
                                        key="garmin_years")
                w_ = garmin_sync.earlier_window(oldest, years, floor)
                if w_ is None:
                    st.info(f"Already fetched back to {floor:%d %b %Y}, the earliest day worth asking for "
                            f"({'your date of birth' if profile['dob'] and floor.isoformat() == profile['dob'] else 'Garmin Connect started in 2008'}).",
                            icon=":material/history:")
                else:
                    r_start, r_end = w_
                    stop_empty = garmin_sync.EMPTY_STOP_DAYS
                    st.caption(f"Continues before the oldest day already fetched ({oldest or 'today'}), "
                               f"back to {floor:%d %b %Y} at most. It stops by itself after a year in a row with no "
                               "Garmin data, so you never wait on years from before you owned the watch.")
            else:                                               # Custom dates
                lo_ = profile["dob"] and date.fromisoformat(profile["dob"]) or date(1950, 1, 1)
                f_, pf_ = pick_date("From", max(lo_, today - timedelta(days=30)), lo_, today, "garmin_from")
                t_, pt_ = pick_date("To", today, lo_, today, "garmin_to")
                for problem in (pf_, pt_):
                    if problem:
                        st.error(problem)
                if f_ and t_ and t_ < f_:
                    st.error("'To' must not be before 'From'.")
                elif f_ and t_:
                    r_start, r_end = f_, t_
            if r_start is not None:
                blocks_, reqs_ = garmin_sync.estimate_requests(r_start, r_end)
                st.caption(f"{r_start:%d %b %Y} to {r_end:%d %b %Y}: {(r_end - r_start).days + 1} days, about {reqs_} "
                           f"requests in {blocks_} four-week blocks. Each block is saved as soon as it is read, newest "
                           "first, so a pause or a closed browser loses at most one block.")
                if reqs_ > 300:
                    st.warning("That is a lot of requests for Garmin. It works, but may take several minutes and may "
                               "hit Garmin's limit. If it does, the app pauses by itself: press Refresh again later and "
                               "use 'Earlier history' to carry on from where it stopped.", icon=":material/hourglass_top:")
            if st.button("Fetch this range", icon=":material/download:", key="garmin_range_btn",
                         disabled=paused is not None or r_start is None):
                garmin_refresh_clicked(r_start, r_end, overwrite, stop_empty)
                st.rerun()

        res = ss.get("garmin_result")
        if res:
            st.subheader("Last refresh")
            cov = pd.DataFrame(res["coverage"])
            cc = plots.coverage(cov)
            if cc is not None:
                st.altair_chart(cc, width="stretch", alt="Per metric: on how many days Garmin returned data")
            for n_ in res["notes"]:
                st.warning(n_, icon=":material/info:")
            if any(not r["Days with data"] for r in res["coverage"]):
                st.caption("**Red bars** mean Garmin returned no data for that metric, or returned it in a layout "
                           "this app does not recognise. The warnings above say which, and the list below shows the "
                           "field names Garmin actually sent.")
            rows_df = pd.DataFrame(res["rows"])
            if not rows_df.empty:
                rows_df["Date"] = pd.to_datetime(rows_df["Date"])
                shown_ = [(t_, c_) for t_, c_ in [
                    ("Steps", plots.bars(rows_df, "Date", "steps", None, "", VIOLET, 150)),
                    ("Sleep (h)", plots.bars(rows_df, "Date", "sleep_hours", None, "", GOOD, 150)),
                    ("Resting heart rate (bpm)", plots.line(rows_df, "Date", "resting_hr", None, "", BAD, 150)),
                    ("Calories", plots.bars(rows_df, "Date", "calories_total", None, "", WARN, 150))] if c_ is not None]
                for col, (t_, c_) in zip(st.columns(max(1, len(shown_))), shown_):
                    with col:
                        st.caption(f"**{t_}**, as just read")
                        st.altair_chart(c_, width="stretch", alt=f"{t_} read in the last refresh")
            with st.expander("What Garmin sent (field names and types only, never values)"):
                if res["shapes"]:
                    for endpoint, paths in res["shapes"].items():
                        st.markdown(f"**{endpoint}**")
                        st.code("\n".join(paths), language=None)
                else:
                    st.caption("Garmin returned nothing to describe.")
            with st.expander("Counts and values, as a table"):
                st.dataframe(cov, hide_index=True, width="stretch", alt="Per metric: on how many days Garmin returned data")
                st.dataframe(pd.DataFrame(res["rows"]).rename(columns={
                    "steps": "Steps", "sleep_hours": "Sleep (h)", "resting_hr": "Resting HR", "weight_kg": "Weight",
                    "spo2": "SpO2", "exercise_min": "Exercise (min)", "calories_total": "Calories",
                    "Saved": "Values saved"}),
                    hide_index=True, width="stretch", alt="What the last Garmin refresh read, by day")

        with st.expander("Replace or remove the API key"):
            with st.form("garmin_key_replace", border=False, clear_on_submit=True):
                new_key = st.text_input("New personal API key", type="password", key="garmin_key_replace_input",
                                        autocomplete="off")
                if st.form_submit_button("Replace key", icon=":material/key:"):
                    try:
                        garmin_sync.save_key(new_key)
                        flash("garmin", "success", "Key replaced.")
                        st.rerun()
                    except garmin_sync.GarminError as e:
                        st.error(str(e))
            if st.button("Remove the key from this database", icon=":material/key_off:", key="garmin_key_remove"):
                garmin_sync.remove_key()
                ss.pop("garmin_result", None)
                flash("garmin", "success", "The API key was removed.")
                st.rerun()

    with st.expander("What is imported, and where it goes"):
        st.table(pd.DataFrame(garmin_sync.MAPPING, columns=["From Garmin", "Goes to", "Source"]))
        st.caption("Imported values are marked in the Daily log. Anything you type over becomes yours and later "
                   "refreshes leave it alone.")


# ================================================================ SETUP
elif page == "Setup":
    show_flash("setup")
    st.subheader("About you")
    st.caption(f"**{current['name']}**  |  private file ID `{UID}` (first 12 characters of the SHA-256 of the name)")
    with st.form("profile_form", border=True):
        try:
            dob0 = datetime.strptime(profile["dob"], "%Y-%m-%d").date() if profile["dob"] else None
        except ValueError:
            dob0 = None
        dob_, dob_problem = pick_date("Date of birth", dob0, min(DOB_MIN, dob0) if dob0 else DOB_MIN, DOB_MAX,
                                      "setup_dob")           # an earlier stored date still loads
        h_ = st.number_input("Height (cm)", value=height, min_value=100.0, max_value=250.0, step=0.5)
        if st.form_submit_button("Save", icon=":material/save:"):
            if dob_problem:
                st.error(dob_problem + " Nothing was saved.")
            elif dob_ and dob_ > today:
                st.error("The date of birth cannot be in the future: age, BMI and the Garmin history range are "
                         "worked out from it. Nothing was saved.")
            else:
                db.set_meta("dob", dob_.isoformat() if dob_ else None)
                db.set_meta("height_cm", h_)
                flash("setup", "success", "Saved.")
                st.rerun()

    st.subheader("Supplements & medicines")
    st.caption("These appear as tick-boxes in the daily log and in the summary.")
    with st.form("add_item", border=True, clear_on_submit=True):
        i1, i2, i3 = st.columns([2, 2, 1], vertical_alignment="bottom")
        in_ = i1.text_input("Name", placeholder="Vitamin D3")
        id_ = i2.text_input("Dose", placeholder="60000 IU weekly")
        ik_ = i3.selectbox("Type", db.ITEM_KINDS)
        if st.form_submit_button("Add", icon=":material/add:"):
            if db.add_item(in_, id_, ik_):
                flash("setup", "success", f"Added {in_}.")
                st.rerun()
            else:
                st.error("Give it a name that is not already in the list.")
    if not items_all.empty:
        iv = items_all.set_index("id")[["name", "dose", "kind", "active"]]
        iv["active"] = iv["active"].astype(bool)
        ikey = f"item_editor_{ss.get('ie_n', 0)}"
        edited_i = st.data_editor(iv, key=ikey, width="stretch", disabled=["kind"],
                                  alt="Editable list of supplements and medicines",
                                  column_config={"name": "Name", "dose": "Dose", "kind": "Type",
                                                 "active": st.column_config.CheckboxColumn(
                                                     "Active", help="Untick when you stop taking it. History is kept.")})
        if st.button("Save supplements", icon=":material/save:", key="save_items"):
            failed = []
            for iid, row in edited_i.iterrows():
                if any(not same(row[c], iv.loc[iid, c]) for c in ("name", "dose", "active")):
                    if not db.update_item(iid, row["name"], row["dose"], bool(row["active"])):
                        failed.append(str(iv.loc[iid, "name"]))
            ss["ie_n"] = ss.get("ie_n", 0) + 1
            if failed:
                flash("setup", "warning", "Not saved, because the new name is empty or already used: "
                      + ", ".join(failed) + ".")
            else:
                flash("setup", "success", "Saved.")
            st.rerun()

    st.subheader("Your own trackers")
    st.caption("Anything you want to tick or count each day: daylight, a walk after lunch, meditation minutes, screen "
               "time. They appear in the Daily log's Custom tab and can be goals, experiments and insights.")
    with st.form("add_tracker", border=True, clear_on_submit=True):
        r1, r2, r3 = st.columns([3, 2, 1], vertical_alignment="bottom")
        tn_ = r1.text_input("Name", placeholder="Meditation", key="setup_tracker_name")
        tk_ = r2.segmented_control("Kind", ["Yes / no", "A number"], default="Yes / no", key="setup_tracker_kind", required=True)
        tu_ = r3.text_input("Unit (numbers)", placeholder="min", key="setup_tracker_unit")   # not disabled: a form cannot react until submitted
        if st.form_submit_button("Add tracker", icon=":material/add:"):
            if db.add_tracker(tn_, "yesno" if tk_ == "Yes / no" else "number", tu_ if tk_ != "Yes / no" else "") is None:
                st.error("Give it a name that is not already in the list.")
            else:
                flash("setup", "success", f"Added {tn_}.")
                st.rerun()
    have_ = set(trackers["name"])
    starters_ = [n for n, _, _ in db.SUGGESTED_TRACKERS if n not in have_]
    if starters_:
        picked_ = st.pills("Quick start", starters_, selection_mode="multi", key="setup_tracker_starters")
        if picked_ and st.button("Add the ones I ticked", icon=":material/playlist_add:", key="setup_tracker_add_starters"):
            flash("setup", "success", f"Added {db.add_suggested_trackers(picked_)} trackers.")
            st.rerun()
    if not trackers.empty:
        tv = trackers.set_index("id")[["name", "unit", "kind", "active"]]
        tv["active"] = tv["active"].astype(bool)
        tkey = f"tracker_editor_{ss.get('te_n', 0)}"
        edited_t = st.data_editor(tv, key=tkey, width="stretch", disabled=["kind"], alt="Editable list of your trackers",
                                  column_config={"name": "Name", "unit": "Unit", "kind": "Kind",
                                                 "active": st.column_config.CheckboxColumn("Active", help="Untick to hide it from the Daily log. History is kept.")})
        if st.button("Save trackers", icon=":material/save:", key="save_trackers"):
            failed = []
            for tid, row in edited_t.iterrows():
                if any(not same(row[c], tv.loc[tid, c]) for c in ("name", "unit", "active")):
                    if not db.update_tracker(tid, row["name"], row["unit"] if isinstance(row["unit"], str) else "", bool(row["active"])):
                        failed.append(str(tv.loc[tid, "name"]))
            ss["te_n"] = ss.get("te_n", 0) + 1
            flash("setup", "warning" if failed else "success",
                  ("Not saved, because the new name is empty or already used: " + ", ".join(failed) + ".") if failed else "Saved.")
            st.rerun()

    st.subheader("Garmin sync")
    g_owner = db.garmin_owner()
    if garmin_on:
        st.success("Garmin sync is on for this person. Use the **Garmin** page in the sidebar.",
                   icon=":material/watch:")
        if st.button("Switch off and delete the saved API key", icon=":material/link_off:", key="garmin_off"):
            db.set_garmin_enabled(current["path"], False)          # also deletes the saved API key and token
            flash("setup", "success", "Garmin sync is off and the saved API key was deleted.")
            st.rerun()
    elif g_owner:
        st.info(f"Garmin sync is switched on for **{g_owner['name']}**. It is limited to one personal account.",
                icon=":material/watch:")
    else:
        st.caption("Optionally import steps, sleep, heart rate, HRV, stress, Body Battery, weight, activities and "
                   "more from your Garmin watch. It is the only feature that goes online, and it is limited to one "
                   "personal account.")
        if st.button("Switch on Garmin sync for this person", icon=":material/watch:", key="garmin_on_btn"):
            db.set_garmin_enabled(current["path"], True)
            request_go("Garmin")
            st.rerun()

    st.subheader("PIN lock")
    st.caption("Locks this person's data behind a PIN each time the app is opened. It stops someone using the app, "
               "not someone opening the file directly: for that, use disk encryption.")
    with st.form("pin_form", border=True, clear_on_submit=True):
        q1, q2 = st.columns(2)
        old_pin = q1.text_input("Current PIN", type="password", disabled=not current["locked"], key="pin_old")
        new_pin = q2.text_input("New PIN (leave empty to remove the lock)", type="password", key="pin_new")
        if st.form_submit_button("Change PIN" if current["locked"] else "Set PIN", icon=":material/key:"):
            if current["locked"] and not db.verify_pin(current["path"], old_pin):
                st.error("The current PIN is wrong.")
            else:
                db.set_pin(current["path"], new_pin)
                flash("setup", "success", "PIN set." if new_pin else "Lock removed.")
                st.rerun()

    st.subheader("Your data")
    st.markdown("Everything is in one file on this computer. These downloads are made on the spot and go only to "
                "your browser.")
    e1, e2, e3 = st.columns(3)
    e1.download_button("Daily log (CSV)", daily.to_csv(index=False), f"health-daily-log-{UID}.csv", "text/csv",
                       icon=":material/download:", on_click="ignore", key="dl_daily", disabled=daily.empty,
                       width="stretch")
    lab_csv = flagged[["test_date", "lab", "grp", "name", "unit", "value", "low", "high", "flag"]].to_csv(index=False) \
        if not flagged.empty else ""
    e2.download_button("Lab results (CSV)", lab_csv, f"health-lab-results-{UID}.csv", "text/csv",
                       icon=":material/download:", on_click="ignore", key="dl_labs", disabled=flagged.empty,
                       width="stretch")
    db_path = current["path"]
    e3.download_button("Whole database", lambda: db.database_bytes(db_path),      # built when clicked, not on every rerun
                       f"health-{UID}-{today.isoformat()}.db",
                       "application/octet-stream", icon=":material/database:", on_click="ignore", key="dl_db",
                       width="stretch", help="A complete copy you can keep or restore by putting it back in data/.")
    b1, b2 = st.columns([1, 3], vertical_alignment="center")
    if b1.button("Back up now", icon=":material/backup:", key="backup_now"):
        db.backup(reason="manual")
        flash("setup", "success", "Backed up.")
        st.rerun()
    b2.caption(f"Automatic: one snapshot a day and one before any delete, in `{db.BACKUP_DIR}/{UID}/`. "
               f"The newest 30 are kept. {len(db.list_backups())} backup(s) for {current['name']}.")
    st.info("**Privacy.** The app makes no network calls, except the optional Garmin sync for one personal account. "
            "`data/` and `backups/` are git-ignored, and no AI tool can see your data unless you open a file or paste "
            "a summary into it yourself.",
            icon=":material/lock:")

    with st.expander(":material/delete_forever: Delete this person"):
        st.warning(f"This removes **{current['name']}** and all their data from the app. A last backup is kept in "
                   f"`backups/{UID}/`.")
        typed = st.text_input("Type the name to confirm", key="del_user_name")
        if st.button("Delete this person", icon=":material/delete_forever:", type="primary", key="del_user_btn",
                     disabled=typed.strip().lower() != current["name"].strip().lower()):
            db.delete_user(current["path"])
            ss["unlocked"].discard(current["path"])
            ss.pop("active_path", None)
            ss["_pick_user"] = None
            st.rerun()
