"""UI tests of the Garmin page with Streamlit's AppTest. HTTP is replaced by a router: no account, no network.

The point of these tests: Garmin is contacted ONLY when a Refresh button is pressed, never on opening a page,
saving a key, or switching person; and the API key is never shown on screen.
"""
import json
import os
import urllib.parse
import re
import time
from datetime import date, datetime, timedelta

import pytest
from streamlit.testing.v1 import AppTest

import db
import garmin_sync as gs
from test_garmin import KEY, jwt

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")
TODAY = date.today().isoformat()


class Router:
    """Fake Garmin. Records every request; answers the token and data endpoints."""

    def __init__(self):
        self.calls = []
        self.token_status = 200
        self.limit_on = set()                      # URL fragments that answer "429 Too Many Requests"

    def __call__(self, method, url, headers):
        self.calls.append((method, url))
        if any(frag in url for frag in self.limit_on):
            return 429, "", 120.0
        if url.endswith(gs.TOKEN_PATH):
            return self.token_status, jwt(time.time() + 86400)
        if "dailysummaries" in url:
            return 200, json.dumps({"data": [{"calendarDate": TODAY, "totalSteps": 9000, "restingHeartRate": 57}]})
        if "dailySleepSummariesByDate" in url:
            return 200, json.dumps([{"calendarDate": TODAY, "sleepTimeSeconds": 25200, "averageSpO2": 95}])
        if "weight/range" in url:
            return 200, json.dumps({"dateWeightList": [{"calendarDate": TODAY, "date": 1, "weight": 80900.0}]})
        if "activities/search" in url:
            return 200, "[]"
        if "dailyHeartRate" in url:
            g0 = int(time.time() // 86400 * 86400 * 1000)
            return 200, json.dumps({"restingHeartRate": 57, "heartRateValues": [[g0 + i * 120000, 60 + i % 30] for i in range(60)]})
        if "hydration" in url:
            return 200, json.dumps([{"calendarDate": TODAY, "valueInML": 1800}])
        return 204, ""


@pytest.fixture
def net(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(gs, "DAY_PAUSE", 0)
    r = Router()
    monkeypatch.setattr(gs, "_http", r)
    r.me, r.other = db.create_user("Me"), db.create_user("Other")
    return r


def label(option: str) -> str:                       # ":material/watch: Garmin" -> "Garmin"
    return re.sub(r"^:material/\w+: ", "", option)


def run(at):
    at.run(timeout=30)
    assert not at.exception, [e.value for e in at.exception]
    return at


def pages(at):
    return [label(o) for o in at.sidebar.radio(key="page").options]


def go(at, page):
    at.sidebar.radio(key="page").set_value(next(o for o in at.sidebar.radio(key="page").options if label(o) == page))
    return run(at)


def click(at, text):
    b = [b for b in at.button if b.label == text]
    assert b, f"no button {text!r}; have {[x.label for x in at.button]}"
    b[0].click()
    return run(at)


def start(net, key=True):
    db.set_garmin_enabled(net.me, True)
    if key:
        gs.save_key(KEY, net.me)
    return run(AppTest.from_file(APP, default_timeout=30))


def test_garmin_page_exists_only_for_the_one_enabled_person(net):
    at = run(AppTest.from_file(APP, default_timeout=30))
    assert at.sidebar.selectbox(key="who").value == "Me" and "Garmin" not in pages(at)
    go(at, "Setup")
    click(at, "Switch on Garmin sync for this person")
    assert "Garmin" in pages(at) and label(at.sidebar.radio(key="page").value) == "Garmin"
    assert db.garmin_enabled(net.me)

    at.sidebar.selectbox(key="who").select("Other")
    run(at)
    assert "Garmin" not in pages(at)
    go(at, "Setup")
    assert not [b for b in at.button if b.label == "Switch on Garmin sync for this person"]
    assert any("switched on for **Me**" in i.value for i in at.info)
    assert net.calls == []


def test_nothing_is_fetched_on_opening_pages_or_switching_person(net):
    at = start(net)
    for p in pages(at):
        go(at, p)
    at.sidebar.selectbox(key="who").select("Other")
    run(at)
    at.sidebar.selectbox(key="who").select("Me")
    run(at)
    assert net.calls == []


def test_saving_the_key_makes_no_network_call_and_never_shows_it(net):
    at = start(net, key=False)
    go(at, "Garmin")
    at.text_input(key="garmin_key_input").input(KEY)
    click(at, "Save key")
    assert db.get_secret("garmin_api_key", net.me) == KEY
    assert net.calls == []
    assert any(b.label == "Refresh from Garmin" for b in at.button)
    assert KEY not in repr(at) and ("..." + KEY[-4:]) in repr(at)         # only the last 4 characters are shown


def test_bad_key_is_refused_without_saving(net):
    at = start(net, key=False)
    go(at, "Garmin")
    at.text_input(key="garmin_key_input").input("short")
    click(at, "Save key")
    assert any("does not look like" in e.value for e in at.error) and db.get_secret("garmin_api_key", net.me) is None


def test_refresh_button_is_the_only_thing_that_fetches(net):
    me = net.me
    db.save_daily(TODAY, {"weight_kg": 79.0}, path=me)                     # typed by hand: Garmin must not replace it
    at = start(net)
    go(at, "Garmin")
    assert net.calls == []
    at.segmented_control(key="garmin_period").set_value("Last 7 days")
    click(at, "Refresh from Garmin")
    assert net.calls and net.calls[0][0] == "POST" and net.calls[0][1].endswith(gs.TOKEN_PATH)
    assert all(u.startswith(gs.BASE_URL) for _, u in net.calls)
    row = db.day_row(TODAY, me)
    assert row["steps"] == 9000 and row["resting_hr"] == 57 and row["sleep_hours"] == 7.0
    assert row["weight_kg"] == 79.0                                        # your value survived
    assert any("Saved" in s.value and "kept" in s.value for s in at.success), [s.value for s in at.success]
    assert KEY not in repr(at)

    n = len(net.calls)
    run(at)                                                                 # a plain rerun fetches nothing more
    go(at, "Overview")
    assert len(net.calls) == n


def test_overview_refresh_button(net):
    at = start(net)
    go(at, "Overview")
    assert net.calls == []
    click(at, "Refresh from Garmin")
    assert net.calls and db.day_row(TODAY, net.me)["steps"] == 9000
    assert any("Saved" in s.value for s in at.success)


def test_overview_offers_setup_when_there_is_no_key(net):
    at = start(net, key=False)
    go(at, "Overview")
    assert [b.label for b in at.button if "Garmin" in b.label] == ["Set up Garmin"] and net.calls == []


def test_rejected_key_gives_a_clear_message_and_keeps_your_data(net):
    net.token_status = 401
    at = start(net)
    go(at, "Garmin")
    click(at, "Refresh from Garmin")
    assert any("rejected the API key" in e.value for e in at.error)
    assert KEY not in repr(at) and db.daily_df(net.me).empty


def test_replace_and_remove_the_key(net):
    at = start(net)
    go(at, "Garmin")
    at.text_input(key="garmin_key_replace_input").input("NEW" + KEY)
    click(at, "Replace key")
    assert db.get_secret("garmin_api_key", net.me) == "NEW" + KEY
    click(at, "Remove the key from this database")
    assert db.get_secret("garmin_api_key", net.me) is None and net.calls == []
    assert any(w.label == "Personal API key" for w in at.text_input)


def test_switching_off_deletes_the_key(net):
    at = start(net)
    go(at, "Setup")
    click(at, "Switch off and delete the saved API key")
    assert not db.garmin_enabled(net.me) and db.get_secret("garmin_api_key", net.me) is None
    assert "Garmin" not in pages(at)


def test_the_other_person_never_gets_the_key(net):
    at = start(net)
    at.sidebar.selectbox(key="who").select("Other")
    run(at)
    assert db.get_secret("garmin_api_key", net.other) is None and "Garmin" not in pages(at)


def test_refresh_reports_every_metric_and_shows_the_heart_rate_curve(net):
    at = start(net)
    go(at, "Trends")
    assert not [s for s in at.subheader if "Heart rate through the day" in s.value]       # nothing stored yet
    go(at, "Garmin")
    at.segmented_control(key="garmin_period").set_value("Last 7 days")
    click(at, "Refresh from Garmin")
    res = at.session_state["garmin_result"]
    cov = {r["Metric"]: r["Days with data"] for r in res["coverage"]}
    assert cov["Steps"] == 1 and cov["Hydration"] == 1 and cov["Heart rate curve (whole day)"] == 7                  # the fake sends a curve for each of the 7 days
    assert cov["HRV (overnight)"] == 0 and cov["Fitness age"] == 0                           # Garmin sent none: shown as 0
    assert any("What Garmin sent" in e.label for e in at.expander)
    assert "Daily summaries" in res["shapes"] and "1800" not in "".join(sum(res["shapes"].values(), []))
    row = db.day_row(TODAY, net.me)
    assert row["water_l"] == 1.8 and row["hr_avg"] and len(db.intraday_df(TODAY, "heart_rate", net.me)) == 60

    go(at, "Trends")
    assert [s for s in at.subheader if "Heart rate through the day" in s.value]
    assert KEY not in repr(at)


# ---------- when Garmin refuses: no crash, no lost work, no hammering ----------
def refresh_button(at, key="garmin_refresh_btn"):
    return at.button(key=key)


def test_rate_limit_from_the_start_shows_a_clear_message_and_pauses_refresh(net):
    net.limit_on = {gs.TOKEN_PATH}
    at = start(net)
    go(at, "Garmin")
    click(at, "Refresh from Garmin")
    assert any("rate-limiting" in e.value and "paused until" in e.value for e in at.error), [e.value for e in at.error]
    assert gs.blocked_until(net.me) is not None
    assert refresh_button(at).disabled                                  # cannot be pressed again right now
    assert any("slow down" in w.value for w in at.warning)
    n = len(net.calls)
    run(at)
    go(at, "Overview")
    assert at.button(key="q_garmin").disabled and len(net.calls) == n   # Overview shortcut paused too; no new calls
    assert KEY not in repr(at)


def test_rate_limit_mid_refresh_keeps_what_was_read(net):
    net.limit_on = {"dailyHeartRate"}                                   # summaries etc. work, then Garmin says stop
    at = start(net)
    go(at, "Garmin")
    at.segmented_control(key="garmin_period").set_value("Last 7 days")
    click(at, "Refresh from Garmin")
    assert not at.exception
    assert any("stopped the refresh early" in w.value and "Saved" in w.value for w in at.warning), \
        [w.value for w in at.warning]
    row = db.day_row(TODAY, net.me)
    assert row["steps"] == 9000 and row["water_l"] == 1.8                # the data read before the limit was saved
    assert gs.blocked_until(net.me) is not None and refresh_button(at).disabled
    res = at.session_state["garmin_result"]
    assert res["stopped"] and res["notes"][0].startswith("Stopped early")
    assert db.get_meta("garmin_last_day", None, net.me) is None          # the same days are retried later


def test_refresh_is_refused_without_any_network_while_paused(net):
    gs.start_cooldown(600, net.me)
    at = start(net)
    go(at, "Garmin")
    assert refresh_button(at).disabled
    assert net.calls == []


def test_the_pause_ends_by_itself(net):
    gs.start_cooldown(600, net.me, now=datetime.now() - timedelta(hours=1))    # a pause that already expired
    at = start(net)
    go(at, "Garmin")
    assert not refresh_button(at).disabled


def test_an_unexpected_crash_shows_a_friendly_message_not_a_traceback(net, monkeypatch):
    def broken(*a, **k):
        raise KeyError("private detail")

    monkeypatch.setattr(gs, "run_sync", broken)
    at = start(net)
    go(at, "Garmin")
    at.run(timeout=30)
    at.button(key="garmin_refresh_btn").click()
    at.run(timeout=30)
    assert not at.exception, "the crash escaped as a traceback"
    assert any("Something unexpected went wrong" in e.value and "KeyError" in e.value for e in at.error)
    assert not any("private detail" in e.value for e in at.error)


def test_no_internet_is_explained(net, monkeypatch):
    def offline(method, url, headers):
        raise gs.Unreachable("Could not reach Garmin (URLError). Check your internet connection.")

    monkeypatch.setattr(gs, "_http", offline)
    at = start(net)
    go(at, "Garmin")
    click(at, "Refresh from Garmin")
    assert any("Could not reach Garmin" in e.value for e in at.error)
    assert gs.blocked_until(net.me) is None and not refresh_button(at).disabled      # an outage is not a rate limit


# ---------- Refresh reads only what is new ----------
def summary_ranges(net):
    """(startDate, endDate) of every daily-summaries request made so far."""
    out = []
    for _, u in net.calls:
        if "dailysummaries" in u:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
            out.append((q["startDate"][0], q["endDate"][0]))
    return out


def caption_text(at):
    return " ".join(c.value for c in at.caption)


def test_the_first_refresh_reads_a_week_and_says_so(net):
    at = start(net)
    go(at, "Garmin")
    assert "Nothing has been refreshed yet" in caption_text(at) and "last 7 days" in caption_text(at)
    click(at, "Refresh from Garmin")
    assert summary_ranges(net) == [((date.today() - timedelta(days=6)).isoformat(), TODAY)]


def test_every_refresh_after_that_reads_only_since_the_last_one(net):
    at = start(net)
    go(at, "Garmin")
    click(at, "Refresh from Garmin")
    first_calls = len(net.calls)
    assert db.get_meta("garmin_last_day", None, net.me) == TODAY
    # the page now explains exactly what the next refresh will read
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    text = caption_text(at)
    assert "Refresh reads only what is new" in text and f"{date.fromisoformat(TODAY):%d %b %Y}" in text
    assert "(2 days" in text
    click(at, "Refresh from Garmin")
    assert summary_ranges(net)[-1] == (yesterday, TODAY)                          # two days, not the whole week again
    assert len(net.calls) - first_calls < first_calls                             # and far fewer requests
    click(at, "Refresh from Garmin")
    assert summary_ranges(net)[-1] == (yesterday, TODAY)


def test_the_overview_shortcut_is_incremental_too(net):
    at = start(net)
    go(at, "Overview")
    click(at, "Refresh from Garmin")
    assert summary_ranges(net) == [((date.today() - timedelta(days=6)).isoformat(), TODAY)]
    click(at, "Refresh from Garmin")
    assert summary_ranges(net)[-1] == ((date.today() - timedelta(days=1)).isoformat(), TODAY)


def test_garmin_data_from_before_the_marker_existed_still_gives_an_incremental_start(net):
    d = date.today() - timedelta(days=5)
    db.save_garmin_day(d.isoformat(), {"steps": 4000}, path=net.me)                # an older refresh, no marker saved
    at = start(net)
    go(at, "Garmin")
    assert f"read up to {d:%d %b %Y}" in caption_text(at)
    click(at, "Refresh from Garmin")
    assert summary_ranges(net) == [((d - timedelta(days=1)).isoformat(), TODAY)]


def test_a_cut_short_refresh_is_retried_from_the_same_place(net):
    db.set_meta("garmin_last_day", (date.today() - timedelta(days=3)).isoformat(), net.me)
    net.limit_on = {"dailyHeartRate"}
    at = start(net)
    go(at, "Garmin")
    click(at, "Refresh from Garmin")
    assert any("stopped the refresh early" in w.value for w in at.warning)
    assert db.get_meta("garmin_last_day", None, net.me) == (date.today() - timedelta(days=3)).isoformat()   # not advanced


def test_a_gap_of_over_a_year_is_capped_and_explained(net):
    db.set_meta("garmin_last_day", (date.today() - timedelta(days=500)).isoformat(), net.me)
    at = start(net)
    go(at, "Garmin")
    assert any("more than 366 days ago" in w.value for w in at.warning)
    click(at, "Refresh from Garmin")
    ranges = summary_ranges(net)
    assert min(a for a, _ in ranges) == (date.today() - timedelta(days=365)).isoformat()     # the latest 366 days...
    assert max(b for _, b in ranges) == TODAY
    assert all((date.fromisoformat(b) - date.fromisoformat(a)).days + 1 <= 28 for a, b in ranges)   # ...in 4-week blocks
    assert len(ranges) == 14


def test_choosing_a_specific_range_has_its_own_button_and_leaves_the_incremental_marker_alone(net):
    db.set_meta("garmin_last_day", TODAY, net.me)
    at = start(net)
    go(at, "Garmin")
    at.segmented_control(key="garmin_period").set_value("Last 90 days")
    run(at)
    assert net.calls == []                                                          # choosing a range fetches nothing
    click(at, "Fetch this range")
    ranges = summary_ranges(net)
    assert min(a for a, _ in ranges) == (date.today() - timedelta(days=89)).isoformat() and len(ranges) == 4   # 90 days
    assert db.get_meta("garmin_last_day", None, net.me) == TODAY
    n = len(net.calls)
    click(at, "Refresh from Garmin")                                                # and plain Refresh is still just 2 days
    assert summary_ranges(net)[-1] == ((date.today() - timedelta(days=1)).isoformat(), TODAY)
    assert len(net.calls) - n < n
