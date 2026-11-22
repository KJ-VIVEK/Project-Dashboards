"""The Energy page: a quick check-in, your energy through the day, what it moves with, and suggestions drawn from
your own numbers, each with a 14-day experiment to find out whether it really works for you."""
from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import streamlit as st

import db
import insights as ins
import plots
from ui import BLUE, GOOD, flash, show_flash, ss

SLOT_COL = {"Morning": "energy_am", "Afternoon": "energy_pm", "Evening": "energy_eve"}
RATING = {1: "1  flat", 2: "2  low", 3: "3  okay", 4: "4  good", 5: "5  great"}
CAVEAT = ("These are patterns in your own entries, not proof of cause. A few weeks of data can mislead, and with many "
          "things compared, a few will look linked by chance.")


def quick_energy(value: int) -> None:
    """Button callback: save today's energy rating for the chosen part of the day."""
    db.set_active(ss["active_path"])
    slot = ss.get("energy_slot") or "Morning"
    db.save_daily(date.today().isoformat(), {SLOT_COL[slot]: value})
    flash("energy", "success", f"Saved: {slot.lower()} energy {value} of 5.")


def start_experiment(booster: dict) -> None:
    db.set_active(ss["active_path"])
    e = booster["experiment"]
    db.start_experiment(e["name"], e["metric"], e["change"], 14)
    flash("energy", "success", f"Started a 14-day experiment: {e['name']}. Follow it under Insights > Experiments.")


def _label(cat, key, lag=0) -> str:
    return cat.get(key, {}).get("label", key) + (" (the day before)" if lag == 1 else "")


def _check_in(today_row, hour) -> None:
    st.subheader("Check in")
    default = "Morning" if hour < 12 else "Afternoon" if hour < 17 else "Evening"
    st.segmented_control("How is your energy this", list(SLOT_COL), default=default, key="energy_slot", required=True)
    for col, v in zip(st.columns(5), RATING):
        col.button(RATING[v], key=f"energy_btn_{v}", on_click=quick_energy, args=(v,), width="stretch")
    have = {p: (today_row or {}).get(c) for p, c in SLOT_COL.items()}
    done = [f"{p.lower()} {int(v)}" for p, v in have.items() if v is not None and not pd.isna(v)]
    st.caption("Rated today: " + (", ".join(done) if done else "nothing yet") +
               ". One tap a few times a day is all it takes; it builds the picture below.")


def _curve_and_trend(frame, cat, today) -> None:
    st.subheader("Your energy through the day")
    curve = ins.energy_curve(frame, 30, today)
    if curve.empty or curve["n"].sum() < 5:
        st.info("Rate your energy a few times (above, or in the Daily log's Energy tab) and your daily curve appears here.",
                icon=":material/bolt:")
        return
    left, right = st.columns(2)
    with left:
        st.altair_chart(plots.energy_curve_chart(curve), width="stretch", alt="Average energy for morning, afternoon and evening")
        dip = ins.energy_dip(curve)
        st.caption(dip or "Your energy is fairly even through the day.")
    with right:
        over = plots.line(frame, "date", "energy_avg", None, "1-5", GOOD, 220, average=7)
        if over is not None:
            st.altair_chart(over, width="stretch", alt="Average daily energy over time")
        bb = plots.multi_line(frame[frame["date"] >= pd.Timestamp(today - pd.Timedelta(days=59))], "date",
                              {"body_battery_max": ("Body Battery high", GOOD), "body_battery_min": ("Body Battery low", BLUE)},
                              None, "0-100", 200)
        if bb is not None:
            st.caption("**Garmin Body Battery**, last 60 days: does it match how you feel?")
            st.altair_chart(bb, width="stretch", alt="Body Battery high and low over the last 60 days")


def _linked(frame, cat) -> None:
    st.subheader("What your energy moves with")
    rated = int(frame["energy_avg"].notna().sum()) if "energy_avg" in frame else 0
    if rated < 14:
        st.progress(rated / 14, text=f"{rated} of 14 days rated. After 14 days this compares your energy with your sleep, "
                                     "movement, caffeine, water and more.")
        return
    specs = [(c, lag) for c, lag in ins.ENERGY_DRIVERS if c in frame]
    corr = ins.correlations(frame, "energy_avg", specs, n_perm=300)
    if corr.empty:
        st.caption("Not enough overlapping days yet to compare anything.")
        return
    corr = corr.assign(label=[_label(cat, p, lag) for p, lag in zip(corr["predictor"], corr["lag"])])
    chart = plots.corr_bars(corr.head(12))
    st.altair_chart(chart, width="stretch", alt="How strongly each habit moves with your energy")
    clear = corr[corr["significant"]].head(5)
    if clear.empty:
        st.info("No clear pattern yet. That is a result too: nothing you track strongly predicts your energy so far.",
                icon=":material/search:")
    for r in clear.itertuples():
        st.markdown("- " + ins.sentence(r._asdict(), "energy", cat.get(r.predictor, {}).get("label", r.predictor)))
    st.caption(CAVEAT)


def _caffeine(frame, cat) -> None:
    if "caffeine_hour" not in frame or frame["caffeine_hour"].notna().sum() < 10:
        st.caption("Tip: log your *last caffeine time* in the Daily log's Energy tab for 10+ days and this page shows how "
                   "it affects that night's sleep.")
        return
    st.subheader("Caffeine timing and your sleep that night")
    rows = []
    for outcome in ("sleep_quality", "sleep_deep_min", "hrv_ms"):
        got = ins.correlations(frame, outcome, [("caffeine_hour", 1)], min_n=10, n_perm=300)
        if not got.empty:
            r = got.iloc[0].to_dict()
            rows.append((cat[outcome]["label"], r))
    if not rows:
        st.caption("Not enough nights with both a caffeine time and a sleep value yet.")
        return
    for label, r in rows:
        mark = ":material/check_circle:" if r["significant"] else ":material/remove:"
        reading = (ins.sentence(r, label, "", phrase="a later last coffee or tea") if r["significant"]
                   else f"no clear link (r = {r['r']:+.2f}, {r['n']} nights).")
        st.markdown(f"{mark} **{label}**: {reading}")
    st.caption(CAVEAT)


def _boosters(frame, today, need) -> None:
    st.subheader("Ways to boost your energy, from your own numbers")
    boosters = ins.energy_boosters(frame, today, need)
    running = {e["name"] for e in db.experiments_df().to_dict("records")
               if not isinstance(e["stopped_on"], str) and date.fromisoformat(e["start_date"]).toordinal() + e["days"] > today.toordinal()}
    if not boosters:
        st.success("Nothing stands out in your last two weeks that calls for a change. The daily plan below keeps the "
                   "basics in place.", icon=":material/check_circle:")
    for b in boosters:
        with st.container(border=True):
            st.markdown(f"**{b['title']}**")
            st.caption(f"Why you are seeing this: {b['why']}")
            st.markdown(b["action"])
            busy = b["experiment"]["name"] in running
            st.button("A 14-day experiment is running" if busy else "Try it for 14 days and measure", key=f"energy_exp_{b['id']}",
                      on_click=start_experiment, args=(b,), disabled=busy, icon=":material/science:")
    st.caption("The experiment compares the two weeks it runs against the two weeks before, on the measure it names. "
               "These are general habits, not medical advice.")


def _plan() -> None:
    with st.expander("A day of steady energy: the basics"):
        st.dataframe(pd.DataFrame(ins.DAILY_PLAN, columns=["When", "What", "Why"]), hide_index=True, width="stretch",
                     alt="A daily routine for steady energy")
        starter = [n for n, _, _ in db.SUGGESTED_TRACKERS[:4]]
        have = set(db.trackers_df()["name"])
        todo = [n for n in starter if n not in have]
        if todo and st.button("Add these as daily tick-boxes", icon=":material/playlist_add:", key="energy_add_trackers",
                              help="Daylight, water first thing, a walk after lunch, a caffeine cut-off. They appear in the "
                                   "Daily log's Custom tab and can become goals."):
            flash("energy", "success", f"Added {db.add_suggested_trackers(starter)} tick-boxes to your Daily log (Custom tab).")
            st.rerun()
        elif not todo:
            st.caption("These four tick-boxes are already in your Daily log's Custom tab.")


def render(frame, cat, today, today_row, need_hours: float) -> None:
    show_flash("energy")
    hour = datetime.now().hour
    typical = None
    reg = ins.sleep_regularity(frame, 14, today)
    if reg:
        typical = reg["bed_mean"]
    tip = ins.right_now(hour, today_row, typical)
    with st.container(border=True):
        st.markdown(f"#### :material/bolt: Right now: {tip['title']}")
        st.markdown(tip["text"])
    _check_in(today_row, hour)
    _curve_and_trend(frame, cat, today)
    _linked(frame, cat)
    _caffeine(frame, cat)
    _boosters(frame, today, need_hours)
    _plan()
