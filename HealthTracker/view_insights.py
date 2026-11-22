"""The Insights page: your personal normal, what moves with what, best versus tougher days, labs against habits,
and 14-day experiments. All of it is computed on your computer from your own entries."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st

import db
import insights as ins
import plots
from ui import flash, show_flash, ss

SECTIONS = ["Your normal", "What affects what", "Best vs tougher days", "Labs and habits", "Experiments"]
OUTCOMES = ["sleep_hours", "sleep_quality", "hrv_ms", "resting_hr", "energy_avg", "mood", "stress", "stress_avg",
            "body_battery_max", "sleep_deep_min"]
PREDICTORS = ["steps", "exercise_min", "water_l", "tea_coffee", "caffeine_hour", "sugary_drinks", "alcohol_units",
              "fruit_veg", "sun_min", "nap_min", "stress", "mood", "energy_avg", "sleep_hours", "sleep_quality", "hrv_ms",
              "resting_hr", "outside_food", "calories_total", "intensity_moderate_min", "distance_km"]
CAVEAT = ("These are patterns in your own entries, not proof of cause. A few weeks of data can mislead, and with many "
          "things compared, a few will look linked by chance.")


def _label(cat, key) -> str:
    return cat.get(key, {}).get("label", key)


def _available(frame, keys, cat) -> list[str]:
    return [k for k in keys if k in frame and frame[k].notna().sum() >= 5 and k in cat]


# ---------------------------------------------------------------- your normal
def _normal(frame, cat, today) -> None:
    table = ins.baseline_table(frame, cat)
    if table.empty:
        st.info("This needs about two weeks of Garmin or logged data for resting heart rate, HRV, sleep and similar "
                "measures. Then it shows what is normal for YOU and flags days that are not.", icon=":material/monitor_heart:")
        return
    warning = ins.early_warning(table, today)
    if warning:
        st.warning(warning, icon=":material/health_and_safety:")
    view = table.assign(**{"Latest": [f"{v:.1f}" for v in table["value"]], "Your usual": [f"{m:.1f} +/- {s:.1f}" for m, s in zip(table["mean"], table["sd"])],
                           "Compared with usual": [("well above" if s == "high" else "well below" if s == "low" else "within the usual")
                                                   + (" (the worrying direction)" if w else "") for s, w in zip(table["status"], table["worrying"])],
                           "Date": [d.strftime("%d %b") for d in table["date"]]})
    st.dataframe(view[["label", "Date", "Latest", "Your usual", "Compared with usual"]].rename(columns={"label": "Measure"}),
                 hide_index=True, width="stretch", alt="Your latest values against your own usual range")
    st.caption("'Usual' is the average and spread of your own previous 28 days, so it adapts as you get fitter or your "
               "routine changes. Well above or below means more than 1.5 spreads away.")
    pick = st.selectbox("Show the chart for", list(table["metric"]), key="ins_normal_metric", format_func=lambda m: _label(cat, m))
    chart = plots.baseline_chart(ins.rolling_band(frame, pick), cat[pick]["unit"])
    if chart is not None:
        st.altair_chart(chart, width="stretch", alt=f"{_label(cat, pick)} against your usual range")
        st.caption("The green band is your usual range; the dashed line is your average.")


# ---------------------------------------------------------------- what affects what
def _affects(frame, cat) -> None:
    outcomes = _available(frame, OUTCOMES, cat)
    if not outcomes:
        st.info("Needs a few weeks of data. Garmin supplies sleep, HRV and heart rate; you add energy, mood and habits.",
                icon=":material/query_stats:")
        return
    c1, c2 = st.columns([3, 2], vertical_alignment="bottom")
    outcome = c1.selectbox("What do you want to understand?", outcomes, key="ins_outcome", format_func=lambda m: _label(cat, m),
                           help="For example: why do some nights give more sleep, or some days more energy?")
    next_day = c2.segmented_control("Compare with", ["The same day", "The day before"],
                                    default="The day before" if outcome in ("sleep_hours", "sleep_quality", "hrv_ms", "resting_hr", "sleep_deep_min") else "The same day",
                                    key=f"ins_lag_{outcome}", required=True,
                                    help="Sleep and HRV are recorded on the morning after, so they reflect the day before.")
    lag = 1 if next_day == "The day before" else 0
    preds = [p for p in _available(frame, PREDICTORS, cat) if p != outcome] + [k for k in cat if k.startswith("trk_") and k in frame]
    corr = ins.correlations(frame, outcome, [(p, lag) for p in preds], n_perm=300)
    if corr.empty:
        st.caption("Not enough overlapping days yet (at least 14 are needed for each comparison).")
        return
    corr = corr.assign(label=[_label(cat, p) for p in corr["predictor"]])
    st.altair_chart(plots.corr_bars(corr.head(12)), width="stretch", alt=f"What moves with {_label(cat, outcome)}")
    clear = corr[corr["significant"]].head(5)
    if clear.empty:
        st.info("No clear pattern yet.", icon=":material/search:")
    for r in clear.itertuples():
        st.markdown("- " + ins.sentence(r._asdict(), _label(cat, outcome), r.label))
    st.caption(CAVEAT)
    pick = st.selectbox("Look at one closely", list(corr["predictor"]), key=f"ins_scatter_{outcome}", format_func=lambda m: _label(cat, m))
    pairs = ins.pair(frame, pick, outcome, lag)
    chart = plots.scatter_trend(pairs, _label(cat, pick), _label(cat, outcome))
    if chart is not None:
        st.altair_chart(chart, width="stretch", alt=f"{_label(cat, outcome)} against {_label(cat, pick)}, one dot per day")


# ---------------------------------------------------------------- best vs tougher days
def _best_worst(frame, cat) -> None:
    scored = int(ins.day_score(frame).notna().sum())
    if scored < 20:
        st.progress(scored / 20, text=f"{scored} of 20 days rated. Rate your energy (or mood) on about 20 days and this "
                                      "compares your best days with your toughest ones.")
        return
    table = ins.best_vs_worst(frame, [p for p in _available(frame, PREDICTORS + ["sleep_deep_min", "body_battery_max"], cat) if p not in ("energy_avg", "mood")])
    if table.empty:
        st.caption("Not enough readings on those days to compare.")
        return
    table = table.assign(label=[_label(cat, m) for m in table["metric"]])
    st.altair_chart(plots.best_worst_bars(table.head(10)), width="stretch", alt="How your best days differ from your toughest")
    top = table.iloc[0]
    st.markdown(f"On your best-feeling days, **{top['label'].lower()}** averaged {top['best']:.1f}, against {top['worst']:.1f} "
                f"on your toughest ({top['n_best']} and {top['n_worst']} days).")
    st.dataframe(table[["label", "best", "worst", "diff", "d"]].rename(columns={"label": "Measure", "best": "Best days", "worst": "Tough days",
                                                                                 "diff": "Difference", "d": "Effect size"}).round(2),
                 hide_index=True, width="stretch", alt="Average of each measure on best and toughest days")
    st.caption("Best and toughest are your top and bottom 30% by energy (or mood). Same-day habits may follow how you "
               "feel as much as shape it. " + CAVEAT)


# ---------------------------------------------------------------- labs against habits
def _labs(frame, flagged, cat) -> None:
    names = [n for n, g in flagged.groupby("name") if len(g) >= 2] if not flagged.empty else []
    if not names:
        st.info("Needs a lab parameter with at least two results. Then this shows what you were doing in the 90 days "
                "before each test.", icon=":material/biotech:")
        return
    name = st.selectbox("Lab parameter", names, key="ins_lab_param")
    table = ins.lab_vs_habits(frame, flagged, name)
    habits = [c for c in table.columns if c not in ("test_date", "value", "flag")]
    view = table.assign(test_date=table["test_date"].dt.strftime("%d %b %Y")).rename(
        columns={"test_date": "Test date", "value": name, "flag": "Flag", **{h: _label(cat, h) for h in habits}})
    st.markdown(f"**Your habits in the 90 days before each {name} test** (averages per day)")
    st.dataframe(view.round(1), hide_index=True, width="stretch", alt=f"Habit averages before each {name} result")
    corr = ins.lab_habit_correlations(table)
    if corr.empty:
        st.caption("With fewer than 5 results there is no pattern to compute, but the table shows what changed between tests.")
    else:
        corr = corr.assign(label=[_label(cat, h) for h in corr["habit"]], significant=False, p=float("nan"))
        st.altair_chart(plots.corr_bars(corr), width="stretch", alt=f"How {name} moved with your habits across tests")
        st.caption("Each point is one test, so this is a rough guide at best. " + CAVEAT)


# ---------------------------------------------------------------- experiments
def _stop(eid: int) -> None:
    db.set_active(ss["active_path"])
    db.stop_experiment(eid)
    flash("ins", "success", "Experiment stopped. Its results so far stay below.")


def _delete(eid: int) -> None:
    db.set_active(ss["active_path"])
    db.delete_experiment(eid)
    flash("ins", "success", "Experiment deleted.")


def _experiments(frame, cat, today) -> None:
    st.markdown("Change one thing for a couple of weeks and compare the measure you care about with the two weeks "
                "before. It is the fairest way to find out what works for *you*.")
    options = [k for k in cat if k in frame and frame[k].notna().sum() >= 3]
    with st.form("ins_exp_form", border=True, clear_on_submit=True):
        name = st.text_input("What will you try?", placeholder="No screens after 10 pm", key="ins_exp_name")
        c1, c2 = st.columns([3, 1])
        metric = c1.selectbox("Which measure should it change?", options, key="ins_exp_metric",
                              index=options.index("energy_avg") if "energy_avg" in options else 0 if options else None,
                              format_func=lambda m: _label(cat, m))
        days = c2.number_input("Days", min_value=7, max_value=60, value=14, step=1, key="ins_exp_days")
        detail = st.text_input("Detail (optional)", placeholder="Phone charges in the other room", key="ins_exp_detail")
        if st.form_submit_button("Start the experiment", type="primary", icon=":material/science:"):
            if not name.strip() or not metric:
                st.error("Give it a name and pick a measure (log a few days of data first if the list is empty).")
            else:
                db.start_experiment(name, metric, detail, int(days))
                flash("ins", "success", f"Started: {name}. It begins today.")
                st.rerun()
    exps = db.experiments_df()
    if exps.empty:
        st.caption("No experiments yet. The Energy page suggests some based on your own numbers.")
        return
    for e in exps.to_dict("records"):
        r = ins.evaluate_experiment(frame, e, today)
        with st.container(border=True):
            st.markdown(f"**{e['name']}**  :gray[{_label(cat, e['metric'])}, {e['days']} days from {e['start_date']}]")
            if e["change"]:
                st.caption(e["change"])
            st.progress(min(1.0, r["day"] / r["days"]), text=f"{r['state'].capitalize()}: day {min(r['day'], r['days'])} of {r['days']}")
            if r["base"] is not None and r["trial"] is not None:
                a, b, c = st.columns(3)
                a.metric("Before", f"{r['base']:.2f}", help=f"{r['n_base']} days")
                b.metric("During", f"{r['trial']:.2f}", f"{r['change']:+.2f}", border=False, help=f"{r['n_trial']} days")
                c.metric("Change", "-" if r["pct"] is None else f"{r['pct']:+.0f}%")
            st.markdown(r["verdict"])
            start = date.fromisoformat(e["start_date"])
            series = frame[["date", e["metric"]]].rename(columns={e["metric"]: "value"}) if e["metric"] in frame else pd.DataFrame()
            chart = plots.experiment_chart(series, start - timedelta(days=e["days"]), start, start + timedelta(days=e["days"] - 1)) if not series.empty else None
            if chart is not None:
                st.altair_chart(chart, width="stretch", alt=f"{e['name']}: {_label(cat, e['metric'])} before and during")
            k1, k2, _ = st.columns([1, 1, 4])
            if r["state"] == "running":
                k1.button("Stop", key=f"ins_stop_{e['id']}", on_click=_stop, args=(e["id"],), icon=":material/stop_circle:")
            k2.button("Delete", key=f"ins_del_{e['id']}", on_click=_delete, args=(e["id"],), icon=":material/delete:")


def render(frame, cat, flagged, today) -> None:
    show_flash("ins")
    st.caption("Patterns in your own numbers. Not medical advice, and not proof of cause.")
    section = st.segmented_control("Insights", SECTIONS, default=SECTIONS[0], key="ins_section", required=True,
                                   label_visibility="collapsed")
    if section == "Your normal":
        _normal(frame, cat, today)
    elif section == "What affects what":
        _affects(frame, cat)
    elif section == "Best vs tougher days":
        _best_worst(frame, cat)
    elif section == "Labs and habits":
        _labs(frame, flagged, cat)
    else:
        _experiments(frame, cat, today)
