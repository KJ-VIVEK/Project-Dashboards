"""The weekly review page: this week against last, goals and streaks, sleep regularity, dry days, a short reflection."""
from __future__ import annotations

from datetime import timedelta

import pandas as pd
import streamlit as st

import db
import insights as ins
import plots
from ui import BAD, WARN, flash, show_flash

WEEK_METRICS = ["sleep_hours", "steps", "water_l", "exercise_min", "energy_avg", "alcohol_units"]
LOWER_IS_BETTER = {"alcohol_units", "smoking", "sugary_drinks", "stress", "resting_hr"}
GOAL_METRICS = ["steps", "sleep_hours", "water_l", "exercise_min", "sun_min", "fruit_veg", "alcohol_units", "smoking",
                "sugary_drinks", "tea_coffee", "nap_min", "stress", "energy_avg", "hrv_ms", "body_battery_max",
                "intensity_moderate_min", "distance_km", "floors"]
SUBSTANCES = [("alcohol_units", "Alcohol", "units", BAD), ("smoking", "Tobacco", "count", BAD),
              ("sugary_drinks", "Sugary drinks", "glasses", WARN)]
DEFAULT_SLEEP_NEED = 7.5


def _sleep_need(goals: pd.DataFrame) -> float:
    """Hours of sleep you aim for: your sleep goal if you set one, else a sensible default."""
    g = goals[(goals["metric"] == "sleep_hours") & (goals["direction"] == "at_least")]
    return float(g.iloc[0]["target"]) if not g.empty else DEFAULT_SLEEP_NEED


def _week_cards(frame, cat, today) -> None:
    wk = ins.week_compare(frame, WEEK_METRICS, cat, today)
    st.subheader("This week against last week")
    if wk.empty:
        st.info("Log a few days (or import them from Garmin) and this page compares each week with the one before.",
                icon=":material/event_repeat:")
        return
    recent = ins.prepare(frame) if "energy_avg" not in frame else frame
    for row in range(0, len(wk), 3):
        for col, r in zip(st.columns(3), wk.iloc[row:row + 3].itertuples()):
            series = recent[recent["date"] >= pd.Timestamp(today - timedelta(days=13))][r.metric].dropna()
            col.metric(r.label, ins.fmt_value(r.this_week, r.unit), ins.fmt_delta(r.change), border=True,
                       delta_color="inverse" if r.metric in LOWER_IS_BETTER else "normal",
                       chart_data=list(series) if len(series) >= 2 else None,
                       help=f"Average of the last 7 days ({r.n_this} days with data) against "
                            f"{ins.fmt_value(r.last_week, r.unit)} the week before ({r.n_last} days).")


def _goal_editor(cat, goals) -> None:
    with st.expander("Add, change or remove a goal"):
        options = [m for m in GOAL_METRICS if m in cat] + [k for k in cat if k.startswith("trk_")]
        with st.form("rev_goal_form", border=False, clear_on_submit=True):
            c1, c2, c3 = st.columns([3, 2, 2], vertical_alignment="bottom")
            metric = c1.selectbox("What", options, format_func=lambda m: cat[m]["label"], key="rev_goal_metric")
            direction = c2.segmented_control("Aim to be", ["At least", "At most"], default="At least", key="rev_goal_dir",
                                             required=True)
            target = c3.number_input("Per day", value=None, step=0.5, key="rev_goal_target",
                                     help="For a yes/no tracker use 1 with 'At least'.")
            if st.form_submit_button("Save goal", icon=":material/flag:"):
                if target is None:
                    st.error("Enter the daily target.")
                else:
                    db.set_goal(metric, "at_least" if direction == "At least" else "at_most", target)
                    flash("rev", "success", f"Goal saved: {ins.goal_text(metric, 'at_least' if direction == 'At least' else 'at_most', target, cat)}.")
                    st.rerun()
        if not goals.empty:
            gone = st.selectbox("Remove a goal", goals["metric"], format_func=lambda m: cat.get(m, {}).get("label", m),
                                key="rev_goal_remove", index=None, placeholder="Pick one")
            if gone and st.button("Remove it", icon=":material/delete:", key="rev_goal_remove_btn"):
                db.delete_goal(gone)
                flash("rev", "success", "Goal removed.")
                st.rerun()


def _goals(frame, cat, today) -> pd.DataFrame:
    st.subheader("Goals and streaks")
    goals = db.goals_df()
    if goals.empty:
        st.info("Small daily goals (steps, sleep, water, dry days...) turn into streaks you can see. "
                "Start with a few suggestions and change them to suit you.", icon=":material/flag:")
        if st.button("Add suggested goals", type="primary", icon=":material/playlist_add:", key="rev_add_goals"):
            flash("rev", "success", f"Added {db.add_suggested_goals()} goals. Change any of them below.")
            st.rerun()
    else:
        summary = ins.goal_summary(frame, goals, cat, today)
        for r in summary.itertuples():
            with st.container(border=True):
                left, right = st.columns([3, 2], vertical_alignment="center")
                left.markdown(f"**{r.goal}**")
                if r.days:
                    left.progress(r.hit / r.days, text=f"{r.hit} of {r.days} days in the last week")
                else:
                    left.caption("No data in the last 7 days.")
                right.markdown(f"Streak: **{r.streak}** day{'s' if r.streak != 1 else ''}  |  best {r.best}")
                right.caption(f"The week before: {r.prev_hit} of {r.prev_days} days" if r.prev_days else
                              "The week before: no data")
        pick = st.selectbox("Calendar for", list(summary["metric"]), key="rev_cal_metric",
                            format_func=lambda m: cat.get(m, {}).get("label", m))
        g = goals[goals["metric"] == pick].iloc[0]
        cal = plots.hit_calendar(ins.goal_days(frame, pick, g["direction"], g["target"]), 12, today)
        if cal is None:
            st.caption("No data for this goal yet.")
        else:
            st.altair_chart(cal, width="stretch", alt=f"The last 12 weeks: days the goal for {cat.get(pick, {}).get('label', pick)} was met")
    _goal_editor(cat, goals)
    return goals


def _sleep(frame, today, goals) -> None:
    st.subheader("Sleep rhythm")
    need = _sleep_need(goals)
    reg, debt = ins.sleep_regularity(frame, 14, today), ins.sleep_debt(frame, need, 7, today)
    if reg is None and debt is None:
        st.caption("Add bedtime and wake time in the Daily log (Garmin fills them in too) to see how steady your sleep is.")
        return
    cols = st.columns(5)
    if reg:
        cols[0].metric("Usual bedtime", reg["bed_mean"], f"+/- {reg['bed_sd_min']:.0f} min", delta_color="off", border=True,
                       help=f"Over the last {reg['nights']} nights with times.")
        cols[1].metric("Usual wake-up", reg["wake_mean"], f"+/- {reg['wake_sd_min']:.0f} min", delta_color="off", border=True)
        cols[2].metric("Regularity", reg["label"].capitalize(), border=True,
                       help="Bedtime spread under 30 min is very regular; over an hour is irregular.")
        cols[3].metric("Weekend shift", "-" if reg["jetlag_min"] is None else f"{reg['jetlag_min']:+.0f} min", border=True,
                       help="How much later the middle of your sleep is on weekends than on weekdays ('social jetlag').")
    if debt:
        cols[4].metric("Sleep debt, 7 nights", f"{debt['debt']:.1f} h", border=True,
                       help=f"Hours short of {need:g} h a night, added up over {debt['nights']} nights. A long night "
                            "does not cancel a short one.")
    chart = plots.sleep_window_chart(ins.sleep_windows(frame, 21, today))
    if chart is not None:
        st.altair_chart(chart, width="stretch", alt="Bedtime to wake-up for each of the last 21 nights")
        st.caption("Each bar is one night. Bars that start and end at the same place every night are what a steady "
                   "body clock looks like.")


def _substances(frame, today) -> None:
    shown = [s for s in SUBSTANCES if s[0] in frame and frame[s[0]].notna().any()]
    if not shown:
        return
    st.subheader("Alcohol, tobacco and sugary drinks")
    for col, (key, label, unit, color) in zip(st.columns(len(shown)), shown):
        with col, st.container(border=True):
            since = ins.days_since(frame, key, today)
            dry = ins.streak(ins.goal_days(frame, key, "at_most", 0), today)
            st.metric(label, "None logged" if since is None else f"{since} day{'s' if since != 1 else ''}",
                      f"{dry}-day streak at zero" if dry else None, delta_color="off",
                      help="Days since the last day with any.")
            chart = plots.weekly_bars(ins.weekly_totals(frame, key, 12, today), unit, color, 130)
            if chart is not None:
                st.altair_chart(chart, width="stretch", alt=f"{label} per week over the last 12 weeks")


def _reflection(today) -> None:
    st.subheader("Reflection")
    ws = ins.week_start(today)
    refl = db.reflections_df()
    last = refl[refl["week_start"] == (ws - timedelta(days=7)).isoformat()]
    if not last.empty and isinstance(last.iloc[0]["change"], str) and last.iloc[0]["change"]:
        st.info(f"Last week you wanted to: **{last.iloc[0]['change']}**. How did that go?", icon=":material/psychology:")
    now = refl[refl["week_start"] == ws.isoformat()]
    cur = {c: (now.iloc[0][c] if not now.empty and isinstance(now.iloc[0][c], str) else "") for c in ("win", "change")}
    with st.form("rev_reflection", border=True):
        win = st.text_input("One win this week", value=cur["win"], key="rev_win", placeholder="Something that went well")
        change = st.text_input("One thing to do differently next week", value=cur["change"], key="rev_change",
                               placeholder="Small and specific")
        if st.form_submit_button("Save reflection", icon=":material/save:"):
            db.save_reflection(ws.isoformat(), win, change)
            flash("rev", "success", "Reflection saved.")
            st.rerun()
    older = refl[refl["week_start"] < ws.isoformat()].head(8)
    if not older.empty:
        with st.expander("Earlier reflections"):
            st.dataframe(older.rename(columns={"week_start": "Week of", "win": "Win", "change": "To change"}),
                         hide_index=True, width="stretch", alt="Your earlier weekly reflections")


def render(frame, cat, today) -> None:
    show_flash("rev")
    st.caption(f"The week ending {today:%A %d %b}: the last 7 days against the 7 before. Everything here is computed "
               "on your computer from your own entries.")
    _week_cards(frame, cat, today)
    goals = _goals(frame, cat, today)
    _sleep(frame, today, goals)
    _substances(frame, today)
    _reflection(today)
