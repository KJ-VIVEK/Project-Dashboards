"""The Care page: preventive check-ups and lab tests, when each was last done and when it is next due."""
from __future__ import annotations

from datetime import date

import streamlit as st

import analytics as an
import db
import insights as ins
import plots
from ui import flash, show_flash, ss

ICON = {"overdue": ":red[:material/error:]", "never done": ":gray[:material/help:]",
        "due soon": ":orange[:material/schedule:]", "ok": ":green[:material/check_circle:]"}


def _done_today(cid: int) -> None:
    db.set_active(ss["active_path"])
    db.mark_checkup_done(cid, date.today().isoformat())
    flash("care", "success", "Marked as done today.")


def render(flagged, profile, today) -> None:
    show_flash("care")
    st.caption("Preventive care you want to keep on track. The intervals are common starting points: your doctor may "
               "suggest different ones for you. A lab test counts as done when you enter its result.")
    checkups = db.checkups_df()
    age = an.age_years(profile["dob"], today)
    if checkups.empty:
        st.info("Add the usual check-ups and lab tests, then edit the intervals to suit you.", icon=":material/health_and_safety:")
    if st.button("Add suggested check-ups" if checkups.empty else "Add any missing suggested check-ups", key="care_add",
                 type="primary" if checkups.empty else "secondary", icon=":material/playlist_add:",
                 help="Age-specific ones appear once your date of birth in Setup shows you are old enough."):
        flash("care", "success", f"Added {db.add_suggested_checkups(age)} check-ups.")
        st.rerun()
    table = ins.checkups_table(db.checkups_df(), flagged, today)
    if table.empty:
        return
    counts = table["status"].value_counts()
    c = st.columns(4)
    c[0].metric("Overdue", int(counts.get("overdue", 0)), border=True)
    c[1].metric("Due within 30 days", int(counts.get("due soon", 0)), border=True)
    c[2].metric("Never done", int(counts.get("never done", 0)), border=True)
    c[3].metric("Up to date", int(counts.get("ok", 0)), border=True)
    chart = plots.due_chart(table)
    if chart is not None:
        st.altair_chart(chart, width="stretch", alt="Days until each check-up is due; left of the line means overdue")
    for r in table.itertuples():
        with st.container(border=True):
            left, right = st.columns([4, 1], vertical_alignment="center")
            detail = ("never done" if r.last_done is None else
                      f"last {r.last_done:%d %b %Y} ({r.source}), next due {r.next_due:%d %b %Y}")
            left.markdown(f"{ICON[r.status]} **{r.name}**  :gray[every {r.every_months} months, {detail}]")
            if isinstance(r.note, str) and r.note:
                left.caption(r.note)
            right.button("Done today", key=f"care_done_{r.id}", on_click=_done_today, args=(r.id,), icon=":material/check:",
                         width="stretch")

    with st.expander("Add your own, or change intervals"):
        labs = [""] + sorted(db.parameters_df()["name"])
        with st.form("care_add_form", border=False, clear_on_submit=True):
            a, b = st.columns([3, 1])
            name = a.text_input("Check-up or test", key="care_name", placeholder="Skin check")
            months = b.number_input("Every (months)", min_value=1, max_value=120, value=12, step=1, key="care_months")
            lab = st.selectbox("Linked lab parameter (optional)", labs, key="care_lab",
                               help="If set, a new result for this parameter counts as the check-up being done.")
            note = st.text_input("Note (optional)", key="care_note")
            if st.form_submit_button("Add", icon=":material/add:"):
                if db.add_checkup(name, months, lab, note) is None:
                    st.error("Give it a name that is not already in the list.")
                else:
                    flash("care", "success", f"Added {name}.")
                    st.rerun()
        full = db.checkups_df(active_only=False).set_index("id")[["name", "every_months", "active"]]
        full["active"] = full["active"].astype(bool)
        key = f"care_editor_{ss.get('care_n', 0)}"
        edited = st.data_editor(full, key=key, width="stretch", alt="Editable list of check-ups and their intervals",
                                column_config={"name": "Check-up", "every_months": st.column_config.NumberColumn("Every (months)", min_value=1, step=1),
                                               "active": st.column_config.CheckboxColumn("Active", help="Untick to hide it. History is kept.")})
        if st.button("Save changes", key="care_save", icon=":material/save:"):
            failed = []
            for cid, row in edited.iterrows():
                o = full.loc[cid]
                if any(row[k] != o[k] for k in ("name", "every_months", "active")):
                    if not db.update_checkup(cid, row["name"], int(row["every_months"]), bool(row["active"])):
                        failed.append(str(o["name"]))
            ss["care_n"] = ss.get("care_n", 0) + 1
            flash("care", "warning" if failed else "success",
                  "Not saved, because the new name is empty or already used: " + ", ".join(failed) + "." if failed else "Saved.")
            st.rerun()
