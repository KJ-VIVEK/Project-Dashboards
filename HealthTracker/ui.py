"""Pieces shared by every Streamlit screen: colours, flash messages, jumps between pages, the Day/Month/Year picker,
and the standard 30-day charts."""
from __future__ import annotations

import calendar
from datetime import date

import pandas as pd
import streamlit as st

import analytics as an
import plots

ss = st.session_state
GOOD, WARN, BAD, BLUE, VIOLET = "#1baf7a", "#eda100", "#d6453a", plots.BLUE, "#6250d6"


def flash(scope: str, kind: str, message: str) -> None:
    ss[f"flash_{scope}"] = (kind, message)


def show_flash(scope: str) -> None:
    item = ss.pop(f"flash_{scope}", None)
    if item:
        kind, message = item
        {"success": st.success, "error": st.error, "warning": st.warning}[kind](message)


def same(a, b) -> bool:
    if pd.isna(a) and pd.isna(b):
        return True
    return a == b


def flag_style(flag: str) -> str:
    c = {an.HIGH: BAD, an.LOW: WARN}.get(flag)
    return f"color: {c}; font-weight: 600" if c else ""


MONTH_NAMES = list(calendar.month_name)[1:]


def pick_date(label: str, value: date | None, min_value: date, max_value: date, key: str):
    """Day / Month / Year dropdowns, for dates far from today (a date of birth, years of Garmin history).

    Streamlit's calendar widget lists only about 20 years around the selected date and ignores min/max for that list
    (with nothing selected it offers just today minus 10 years onwards), so here the Year list runs from min_value's
    year to max_value's year. Returns (date or None, problem or None): None with no problem = nothing chosen."""
    lo_y = min(min_value.year, value.year) if value else min_value.year
    hi_y = max(max_value.year, value.year) if value else max_value.year
    st.markdown(f"**{label}**")
    c = st.columns([1, 2, 1.4, 3])
    d = c[0].selectbox("Day", list(range(1, 32)), index=None if value is None else value.day - 1,
                       key=f"{key}_d", placeholder="Day", label_visibility="collapsed")
    m = c[1].selectbox("Month", MONTH_NAMES, index=None if value is None else value.month - 1,
                       key=f"{key}_m", placeholder="Month", label_visibility="collapsed")
    years = list(range(lo_y, hi_y + 1))
    y = c[2].selectbox("Year", years, index=None if value is None else years.index(value.year),
                       key=f"{key}_y", placeholder="Year", label_visibility="collapsed")
    chosen = [d is not None, m is not None, y is not None]
    if not any(chosen):
        return None, None
    if not all(chosen):
        return None, f"{label}: choose the day, month and year."
    month = MONTH_NAMES.index(m) + 1
    if d > calendar.monthrange(y, month)[1]:
        return None, f"{label}: {m} {y} has no day {d}."
    out = date(y, month, d)
    if out < min_value or out > max_value:
        return None, f"{label}: choose a date from {min_value:%d %b %Y} to {max_value:%d %b %Y}."
    return out, None


def parse_number(text) -> float | None:
    """'5,8' / ' 5.8 ' -> 5.8 ; blank -> None ; anything else raises ValueError."""
    t = (text or "").strip().replace(",", ".")
    if not t:
        return None
    return float(t)


def recent_charts(last30: pd.DataFrame, height: int) -> dict:
    """The standard 30-day charts as {title: chart or None}; Overview shows four of them, Daily log all six."""
    return {
        "Weight (kg)": plots.line(last30, "date", "weight_kg", None, "kg", GOOD, height, average=7),
        "Blood pressure (mmHg)": plots.multi_line(last30, "date", {"bp_sys": ("Systolic", BAD),
                                                                   "bp_dia": ("Diastolic", BLUE)}, None, "", height),
        "Energy (1-5)": plots.line(last30, "date", "energy_avg", None, "", GOOD, height, average=7)
        if "energy_avg" in last30 else None,
        "Sleep (h)": plots.bars(last30, "date", "sleep_hours", None, "", GOOD, height),
        "Water (L)": plots.bars(last30, "date", "water_l", None, "", BLUE, height),
        "Steps": plots.bars(last30, "date", "steps", None, "", VIOLET, height),
        "Exercise (min)": plots.bars(last30, "date", "exercise_min", None, "", WARN, height),
    }


def go(page: str, lab_section: str | None = None) -> None:
    """Button callback: jump to a page (and a section of the Lab page)."""
    ss["page"] = page
    if lab_section:
        ss["lab_section"] = lab_section


def request_go(page: str, lab_section: str | None = None) -> None:
    """Jump from the middle of a run (after the nav widgets exist): applied at the top of the next run."""
    ss["_goto"] = (page, lab_section)


def goto_button(label: str, page: str, lab_section: str | None = None, icon: str | None = None, **kw):
    return st.button(label, on_click=go, args=(page, lab_section), icon=icon, **kw)
