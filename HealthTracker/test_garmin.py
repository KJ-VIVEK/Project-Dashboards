"""Garmin import tests. No Garmin account and no network: HTTP is replaced by a recorder that fails if it is not scripted."""
import base64
import json
import os
import sqlite3
import time
from datetime import date, datetime, timezone

import pytest

import db
import garmin_sync as gs

KEY = "TESTKEY_" + "x" * 30                    # an obviously fake key: the real one never goes in the repo


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(gs, "DAY_PAUSE", 0)
    monkeypatch.setattr(gs, "RETRY_DELAYS", (0.0, 0.0))        # retries happen, without the waiting
    return db.create_user("Me")


def ms(h, m, day=(2026, 11, 10)):            # Garmin "local" timestamps: wall-clock stored as UTC
    return int(datetime(*day, h, m, tzinfo=timezone.utc).timestamp() * 1000)


def jwt(exp: float) -> str:
    enc = lambda o: base64.urlsafe_b64encode(json.dumps(o).encode()).decode().rstrip("=")
    return f"{enc({'alg': 'none'})}.{enc({'exp': exp})}.sig"


SUMMARIES = {"data": [{"calendarDate": "2026-11-10", "totalSteps": 8421, "restingHeartRate": 58}]}
SLEEPS = [{"calendarDate": "2026-11-10", "sleepTimeSeconds": 26100, "sleepStartTimestampLocal": ms(23, 30, (2026, 11, 9)),
           "sleepEndTimestampLocal": ms(6, 45), "overallScore": 82, "averageSpO2": 95.4,
           "deepSleepSeconds": 5400, "lightSleepSeconds": 14400, "remSleepSeconds": 4200, "awakeSleepSeconds": 1200}]
WEIGHT = {"dateWeightList": [{"calendarDate": "2026-11-10", "date": 1, "weight": 81200.0, "bodyFat": 22.14,
                              "muscleMass": 35100.0},
                             {"calendarDate": "2026-11-10", "date": 2, "weight": 80900.0, "bodyFat": None,
                              "muscleMass": None}]}
ACTS = [{"startTimeLocal": "2026-11-10 06:50:00", "duration": 2100.0, "activityType": {"typeKey": "running"}},
        {"startTimeLocal": "2026-11-10 18:00:00", "duration": 1200.0, "activityType": {"typeKey": "walking"}},
        {"startTimeLocal": "2026-11-09 07:00:00", "duration": 0, "activityType": {"typeKey": "yoga"}}]


G0 = int(datetime(2026, 11, 10, 6, 0, tzinfo=timezone.utc).timestamp() * 1000)      # a GMT epoch in ms
HEART = {"restingHeartRate": 58, "maxHeartRate": 150, "minHeartRate": 50, "startTimestampGMT": G0,
         "startTimestampLocal": G0 + 19800000,                                          # +05:30
         "heartRateValues": [[G0, 60], [G0 + 120000, 64], [G0 + 240000, None], [G0 + 360000, 100]]}
DAY_SLEEP = {"dailySleepDTO": {"calendarDate": "2026-11-10", "sleepTimeSeconds": 26100,
                               "sleepScores": {"overall": {"value": 92}}}}


class FakeClient:
    """Same methods as PersonalApi, with data only for 2026-11-10. `override` replaces a response by call name."""

    def __init__(self, fail=(), **override):
        self.fail, self.calls, self.override = set(fail), [], override

    def _go(self, name, value, *a):
        self.calls.append((name, *a))
        if name in self.fail:
            raise gs.GarminError(f"{name} failed")
        return self.override.get(name, value)

    def _one(self, d, value): return value if d == "2026-11-10" else {}

    def daily_summaries(self, a, b): return self._go("summaries", SUMMARIES, a, b)
    def steps_range(self, a, b): return self._go("steps", [{"calendarDate": "2026-11-10", "totalSteps": 8400}], a, b)
    def sleep_summaries(self, a, b): return self._go("sleep", SLEEPS, a, b)
    def weight(self, a, b): return self._go("weight", WEIGHT, a, b)
    def hydration(self, a, b): return self._go("water", [{"calendarDate": "2026-11-10", "valueInML": 2250}], a, b)
    def stress_range(self, a, b): return self._go("stress", [{"calendarDate": "2026-11-10", "overallStressLevel": 34}], a, b)
    def body_battery(self, a, b): return self._go("battery", [{"date": "2026-11-10", "bodyBatteryValuesArray": [[1, 80], [2, 35], [3, 61]]}], a, b)
    def vo2max(self, a, b): return self._go("vo2", [{"generic": {"calendarDate": "2026-11-10", "vo2MaxPreciseValue": 47.6}}], a, b)
    def hrv_range(self, a, b): return self._go("hrv", {"hrvSummaries": [{"calendarDate": "2026-11-10", "lastNightAvg": 48, "weeklyAvg": 50}]}, a, b)
    def activities(self, a, b, offset=0): return self._go("acts", ACTS if offset == 0 else [], a, b, offset)
    def heart_rate(self, d): return self._go("hr", self._one(d, HEART), d)
    def sleep_day(self, d): return self._go("sleepday", self._one(d, DAY_SLEEP), d)
    def spo2(self, d): return self._go("spo2", self._one(d, {"averageSpO2": 96}), d)
    def fitness_age(self, d): return self._go("fitage", {"fitnessAge": 34.4, "chronologicalAge": 36}, d)


def nn(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


# ---------- parsers ----------
def test_parsers():
    assert nn(gs.parse_daily_summaries(SUMMARIES)["2026-11-10"]) == {"steps": 8421.0, "resting_hr": 58.0}
    s = gs.parse_sleep_summaries(SLEEPS)["2026-11-10"]
    assert s["sleep_hours"] == 7.25 and s["bedtime"] == "23:30" and s["wake_time"] == "06:45"
    assert s["sleep_quality"] == 4 and s["spo2"] == 95.4
    assert gs.parse_sleep_summaries([]) == {} and gs.parse_sleep_summaries(
        [{"calendarDate": "2026-11-10", "sleepTimeSeconds": 0}]) == {}
    assert gs.parse_weight(WEIGHT)["2026-11-10"]["weight_kg"] == 80.9      # the later weigh-in of the day
    a = gs.parse_activities(ACTS)
    assert a["2026-11-10"] == {"exercise_type": "Running 35 min, Walking 20 min", "exercise_min": 55}
    assert "2026-11-09" not in a                                           # zero-length activity ignored


def test_parsers_tolerate_other_response_shapes():
    nested = {"data": [{"calendarDate": "2026-11-10", "dailySleepDTO": {
        "sleepTimeSeconds": 25200, "sleepStartTimestampLocal": "2026-11-09T23:00:00.0",
        "sleepEndTimestampLocal": "2026-11-10T06:00:00.0", "sleepScores": {"overall": {"value": 91}}}}]}
    s = gs.parse_sleep_summaries(nested)["2026-11-10"]
    assert (s["sleep_hours"], s["bedtime"], s["wake_time"], s["sleep_quality"]) == (7.0, "23:00", "06:00", 5)
    flat = [{"calendarDate": "2026-11-10", "steps": 5000, "restingHeartRateValue": 61}]
    assert nn(gs.parse_daily_summaries(flat)["2026-11-10"]) == {"steps": 5000.0, "resting_hr": 61.0}
    summaries = {"dailyWeightSummaries": [{"calendarDate": "2026-11-10", "allWeightMetrics": [
        {"calendarDate": "2026-11-10", "weight": 80500, "bodyFat": 21.0, "date": 5}]}]}
    assert gs.parse_weight(summaries)["2026-11-10"]["weight_kg"] == 80.5
    assert gs.parse_weight({"dateWeightList": [{"calendarDate": "2026-11-10", "weight": 80.5}]})["2026-11-10"]["weight_kg"] == 80.5
    assert gs.parse_spo2({"x": {"avgSpO2": 94}}) == {"spo2": 94.0}
    assert gs.parse_activities({"activityList": ACTS})["2026-11-10"]["exercise_min"] == 55
    assert gs.parse_daily_summaries(None) == {} and gs.parse_weight("junk") == {}


@pytest.mark.parametrize("score,q", [(95, 5), (90, 5), (85, 4), (65, 3), (45, 2), (10, 1), (None, None)])
def test_sleep_score_to_quality(score, q):
    assert gs.sleep_quality_from_score(score) == q


def test_sanitize_drops_garmin_no_data_values():
    out = gs.sanitize({"steps": 0, "resting_hr": 0, "weight_kg": 0, "spo2": 140, "sleep_hours": 0,
                       "bedtime": "23:00", "wake_time": "07:00", "exercise_min": 40})
    assert out == {"exercise_min": 40}
    assert gs.sanitize({"steps": 8421.4, "resting_hr": 57.6}) == {"steps": 8421, "resting_hr": 58}


# ---------- fetching ----------
def test_fetch_range_combines_everything_per_day():
    days, notes, extra = gs.fetch_range(FakeClient(), date(2026, 11, 9), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert days["2026-11-09"] == {}
    d = days["2026-11-10"]
    assert d["steps"] == 8421 and d["resting_hr"] == 58 and d["sleep_hours"] == 7.25 and d["spo2"] == 95   # 95.4 -> int
    assert d["weight_kg"] == 80.9 and d["exercise_min"] == 55 and "Running" in d["exercise_type"]
    assert d["water_l"] == 2.25 and d["stress_avg"] == 34 and d["hrv_ms"] == 48 and d["fitness_age"] == 34
    assert d["hr_avg"] == 75 and d["hr_max"] == 150 and d["hr_min"] == 50
    assert "fitness_age" not in days["2026-11-09"]                  # fitness age lands on the last day only
    assert notes == []


def test_spo2_per_day_only_for_recent_days_that_lack_it():
    c = FakeClient(sleep=[])                                       # no sleep record, so no SpO2 from it
    days, _, _ = gs.fetch_range(c, date(2026, 11, 1), date(2026, 11, 30), pause=0, today=date(2026, 11, 30))
    asked = [call[1] for call in c.calls if call[0] == "spo2"]
    assert len(asked) == gs.SPO2_DAYS and asked[0] == "2026-11-17" and asked[-1] == "2026-11-30"
    c2 = FakeClient()
    gs.fetch_range(c2, date(2026, 11, 10), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert not [x for x in c2.calls if x[0] == "spo2"]             # sleep already had it


def test_long_ranges_are_chunked():
    c = FakeClient()
    gs.fetch_range(c, date(2026, 8, 24), date(2026, 11, 20), pause=0, today=date(2026, 11, 20))   # 89 days
    calls = [x for x in c.calls if x[0] == "summaries"]
    assert len(calls) == 4 and calls[0][1:] == ("2026-08-24", "2026-09-20") and calls[-1][2] == "2026-11-20"
    for _, a, b in calls:
        assert (date.fromisoformat(b) - date.fromisoformat(a)).days < gs.CHUNK_DAYS


def test_activity_paging_and_day_split_across_pages():
    page1 = [{"startTimeLocal": "2026-11-10 06:00:00", "duration": 600, "activityType": {"typeKey": "walking"}}] \
        + [{"startTimeLocal": "2026-11-09 06:00:00", "duration": 60, "activityType": {"typeKey": "yoga"}}] * (gs.ACTIVITY_PAGE - 1)
    page2 = [{"startTimeLocal": "2026-11-10 20:00:00", "duration": 1800, "activityType": {"typeKey": "running"}}]

    class Paged(FakeClient):
        def activities(self, a, b, offset=0):
            return page1 if offset == 0 else page2

    days, _, _ = gs.fetch_range(Paged(), date(2026, 11, 9), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert days["2026-11-10"]["exercise_min"] == 40 and "Running 30 min" in days["2026-11-10"]["exercise_type"]
    assert days["2026-11-09"]["exercise_min"] == gs.ACTIVITY_PAGE - 1


def test_one_failing_endpoint_does_not_lose_the_rest():
    days, notes, extra = gs.fetch_range(FakeClient(fail=["sleep", "sleepday"]), date(2026, 11, 10),
                                        date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert days["2026-11-10"]["steps"] == 8421 and "sleep_hours" not in days["2026-11-10"]
    assert any(n.startswith("Sleep") for n in notes)
    # ...and with only the list failing, the day's own sleep record fills the gap
    days2, _, _ = gs.fetch_range(FakeClient(fail=["sleep"]), date(2026, 11, 10), date(2026, 11, 10), pause=0,
                                 today=date(2026, 11, 10))
    assert days2["2026-11-10"]["sleep_hours"] == 7.25


def test_unrecognised_data_is_reported_by_key_names_only():
    odd = {"data": [{"calendarDate": "2026-11-10", "mystery": 12345, "other": "secret-value"}]}
    days, notes, extra = gs.fetch_range(FakeClient(summaries=odd), date(2026, 11, 10), date(2026, 11, 10), pause=0,
                                 today=date(2026, 11, 10))
    note = next(n for n in notes if n.startswith("Daily summaries"))
    assert "no known fields" in note and "mystery" in note and "12345" not in note and "secret-value" not in note


@pytest.mark.parametrize("exc", [gs.RateLimited("Garmin is rate-limiting requests.", 120), gs.KeyRejected("Garmin rejected the API key."),
                                 gs.Unreachable("Could not reach Garmin (URLError).")])
def test_a_fatal_error_stops_further_calls_but_keeps_what_was_read(exc):
    class Boom(FakeClient):
        def sleep_summaries(self, a, b): raise exc
    c = Boom()
    days, notes, extra = gs.fetch_range(c, date(2026, 11, 10), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert extra["stopped"] is exc
    assert days["2026-11-10"]["steps"] == 8421                               # read before the stop: kept
    names = [x[0] for x in c.calls]
    assert names == ["summaries", "steps"]                                    # nothing after the stop touched the network


def test_window():
    t = date(2026, 11, 20)
    assert gs.window(7, None, t) == (date(2026, 11, 14), t)
    assert gs.window(None, None, t) == (date(2026, 11, 14), t)                        # never refreshed: last week
    assert gs.window(None, "2026-11-18", t) == (date(2026, 11, 17), t)                # re-reads the last two days
    assert gs.window(None, "2020-01-01", t)[0] == date(2025, 11, 20)                  # capped at 366 days
    assert gs.window(999, None, t)[0] == date(2025, 11, 20)


# ---------- storing: your typing is never replaced ----------
def test_garmin_never_overwrites_hand_entered_values(path):
    db.save_daily("2026-11-10", {"weight_kg": 79.0, "steps": 1000}, path=path)
    done = db.save_garmin_day("2026-11-10", {"weight_kg": 80.9, "steps": 8421, "resting_hr": 58}, path=path)
    assert sorted(done) == ["resting_hr"]
    row = db.day_row("2026-11-10", path)
    assert row["weight_kg"] == 79.0 and row["steps"] == 1000 and row["resting_hr"] == 58


def test_garmin_can_refresh_its_own_earlier_values(path):
    db.save_garmin_day("2026-11-10", {"steps": 3000}, path=path)
    db.save_garmin_day("2026-11-10", {"steps": 9000}, path=path)
    assert db.day_row("2026-11-10", path)["steps"] == 9000
    assert db.garmin_fields_for("2026-11-10", path) == ["steps"]


def test_editing_a_garmin_value_by_hand_makes_it_yours(path):
    db.save_garmin_day("2026-11-10", {"steps": 3000}, path=path)
    db.update_daily("2026-11-10", {"steps": 3100}, path)
    assert db.garmin_fields_for("2026-11-10", path) == []
    db.save_garmin_day("2026-11-10", {"steps": 9000}, path=path)
    assert db.day_row("2026-11-10", path)["steps"] == 3100
    db.save_garmin_day("2026-11-11", {"steps": 5}, path=path)
    db.save_daily("2026-11-11", {"steps": 6}, path=path)
    assert db.garmin_fields_for("2026-11-11", path) == []


def test_overwrite_option_replaces_manual_values(path):
    db.save_daily("2026-11-10", {"weight_kg": 79.0}, path=path)
    assert db.save_garmin_day("2026-11-10", {"weight_kg": 80.9}, overwrite_manual=True, path=path) == ["weight_kg"]
    assert db.day_row("2026-11-10", path)["weight_kg"] == 80.9


def test_empty_import_creates_no_row(path):
    assert db.save_garmin_day("2026-11-10", {}, path=path) == [] and db.daily_df(path).empty


def test_run_sync_end_to_end(path):
    seen = []
    out = gs.run_sync(FakeClient(), date(2026, 11, 9), date(2026, 11, 10), progress=lambda i, n, d: seen.append(i),
                      pause=0, path=path, today=date(2026, 11, 10))
    assert seen == [1] and out["written"] >= 7 and out["notes"] == []
    assert db.get_meta("garmin_last_day", None, path) == "2026-11-10" and db.get_meta("garmin_last_sync", None, path)
    assert len(db.daily_df(path)) == 1                                                # the empty day made no row


def test_nothing_returned_is_explained(path):
    c = FakeClient(summaries=None, steps=None, sleep=None, weight=None, water=None, stress=None, hrv=None, acts=[],
                   hr={}, sleepday={}, spo2={}, fitage={}, battery=None, vo2=None)
    out = gs.run_sync(c, date(2026, 11, 10), date(2026, 11, 10), pause=0, path=path)
    assert out["written"] == 0 and any("no usable data" in n for n in out["notes"])


# ---------- one personal account only ----------
def test_garmin_is_limited_to_one_person(path):
    other = db.create_user("Other")
    assert db.garmin_owner() is None and not db.garmin_enabled(path)
    db.set_garmin_enabled(path, True)
    assert db.garmin_enabled(path) and db.garmin_owner()["name"] == "Me"
    with pytest.raises(ValueError, match="already switched on for Me"):
        db.set_garmin_enabled(other, True)
    db.set_garmin_enabled(path, True)
    db.set_garmin_enabled(path, False)
    db.set_garmin_enabled(other, True)
    assert db.garmin_owner()["name"] == "Other"


# ---------- the API key lives in the person's database, and only there ----------
def test_secrets_roundtrip_and_hint(path):
    assert db.get_secret("garmin_api_key", path) is None and db.secret_hint("garmin_api_key", path) is None
    db.set_secret("garmin_api_key", f"  {KEY}\n", path)
    assert db.get_secret("garmin_api_key", path) == KEY
    assert db.secret_hint("garmin_api_key", path) == "..." + KEY[-4:]
    db.set_secret("garmin_api_key", "NEW" + KEY, path)
    assert db.get_secret("garmin_api_key", path) == "NEW" + KEY
    with pytest.raises(ValueError):
        db.set_secret("garmin_api_key", "   ", path)


def test_secrets_are_per_person(path):
    other = db.create_user("Other")
    db.set_secret("garmin_api_key", KEY, path)
    assert db.get_secret("garmin_api_key", other) is None


def has_secrets(db_file) -> bool:
    c = sqlite3.connect(db_file)
    try:
        return c.execute("SELECT COUNT(*) FROM secrets").fetchone()[0] > 0
    finally:
        c.close()


def test_backups_and_downloads_never_contain_the_key(path, tmp_path):
    db.set_secret("garmin_api_key", KEY, path)
    db.set_secret("garmin_access_token", "tok", path)
    for reason in ("daily", "manual", "before-delete"):
        copy = db.backup(path, reason=reason)
        assert not has_secrets(copy)
        assert KEY.encode() not in open(copy, "rb").read()                     # not even in free pages
    out = tmp_path / "download.db"
    out.write_bytes(db.database_bytes(path))
    assert not has_secrets(out) and KEY.encode() not in out.read_bytes()
    assert db.get_secret("garmin_api_key", path) == KEY                         # the real database keeps it


def test_database_file_is_owner_only(path):
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"


def test_switching_garmin_off_deletes_the_key(path):
    db.set_garmin_enabled(path, True)
    db.set_secret("garmin_api_key", KEY, path)
    db.set_secret("garmin_access_token", "tok", path)
    db.set_garmin_enabled(path, False)
    assert db.get_secret("garmin_api_key", path) is None and db.get_secret("garmin_access_token", path) is None


def test_the_key_is_not_written_anywhere_in_the_repo():
    here = os.path.dirname(os.path.abspath(__file__))
    secret_shapes = ("GCDC_",)                                                  # the prefix of a real personal key
    for root, dirs, files in os.walk(here):
        dirs[:] = [d for d in dirs if d not in ("data", "backups", "demo_data", "__pycache__", ".pytest_cache")]
        for f in files:
            if f.endswith((".py", ".md", ".toml", ".txt")) and f != os.path.basename(__file__):
                text = open(os.path.join(root, f), encoding="utf-8", errors="ignore").read()
                assert not any(s in text for s in secret_shapes), f"possible API key in {f}"


# ---------- save_key, access token, HTTP ----------
class Net:
    """Scripted HTTP: a list of (status, text) answers, and a record of every call. No answers left = test failure."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, method, url, headers):
        self.calls.append((method, url, dict(headers)))
        assert self.answers, f"unexpected network call: {method} {url}"
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def test_saving_a_key_makes_no_network_call(path, monkeypatch):
    net = Net()
    monkeypatch.setattr(gs, "_http", net)
    gs.save_key(f"  {KEY} ", path)
    assert net.calls == [] and gs.has_key(path) and db.get_secret("garmin_api_key", path) == KEY


@pytest.mark.parametrize("bad", ["", "   ", "short", "has a space in it " * 3])
def test_save_key_rejects_obvious_mistakes(path, bad):
    with pytest.raises(gs.GarminError, match="does not look like"):
        gs.save_key(bad, path)
    assert not gs.has_key(path)


def test_saving_a_new_key_discards_the_old_token(path):
    db.set_secret("garmin_access_token", "old", path)
    gs.save_key(KEY, path)
    assert db.get_secret("garmin_access_token", path) is None


def test_access_token_is_requested_with_the_key_then_cached(path, monkeypatch):
    gs.save_key(KEY, path)
    token = jwt(time.time() + 86400)
    net = Net((200, token + "\n"))
    monkeypatch.setattr(gs, "_http", net)
    assert gs.access_token(path) == token
    m, url, h = net.calls[0]
    assert m == "POST" and url == gs.BASE_URL + gs.TOKEN_PATH and h["Authorization"] == f"ApiKey {KEY}"
    assert gs.access_token(path) == token and len(net.calls) == 1               # cached: no second call
    assert db.get_secret("garmin_access_token", path) == token


def test_access_token_is_renewed_when_it_has_under_an_hour_left(path, monkeypatch):
    gs.save_key(KEY, path)
    db.set_secret("garmin_access_token", jwt(time.time() + 600), path)
    fresh = jwt(time.time() + 86400)
    monkeypatch.setattr(gs, "_http", Net((200, fresh)))
    assert gs.access_token(path) == fresh


def test_unreadable_cached_token_is_replaced(path, monkeypatch):
    gs.save_key(KEY, path)
    db.set_secret("garmin_access_token", "not-a-jwt", path)
    fresh = jwt(time.time() + 86400)
    monkeypatch.setattr(gs, "_http", Net((200, fresh)))
    assert gs.access_token(path) == fresh


def test_jwt_expiry_helper():
    assert gs.jwt_expiry(jwt(1234567890)) == 1234567890 and gs.jwt_expiry("junk") == 0 and gs.jwt_expiry("") == 0


@pytest.mark.parametrize("answer,text", [((401, "no"), "rejected the API key"), ((403, "no"), "rejected the API key"),
                                         ((200, '{"error": 1}'), "did not return an access token"),
                                         ((200, ""), "did not return an access token"),
                                         ((500, "oops"), "did not return an access token")])
def test_token_errors_are_clear_and_never_contain_the_key(path, monkeypatch, answer, text):
    gs.save_key(KEY, path)
    monkeypatch.setattr(gs, "_http", Net(*([answer] * 3 if answer[0] >= 500 else [answer])))   # 5xx is retried twice
    with pytest.raises(gs.GarminError, match=text) as e:
        gs.access_token(path)
    assert KEY not in str(e.value)


def test_no_key_means_no_network(path, monkeypatch):
    monkeypatch.setattr(gs, "_http", Net())
    with pytest.raises(gs.GarminError, match="No Garmin API key"):
        gs.access_token(path)


def test_api_call_sends_the_bearer_token_and_parses_json(path, monkeypatch):
    gs.save_key(KEY, path)
    token = jwt(time.time() + 86400)
    net = Net((200, token), (200, json.dumps(SUMMARIES)))
    monkeypatch.setattr(gs, "_http", net)
    out = gs.PersonalApi(path).daily_summaries("2026-11-10", "2026-11-10")
    assert out == SUMMARIES
    m, url, h = net.calls[1]
    assert m == "GET" and h["Authorization"] == f"Bearer {token}"
    assert url == gs.BASE_URL + "/usersummary-service/v2/dailysummaries?startDate=2026-11-10&endDate=2026-11-10"


def test_a_401_gets_one_fresh_token_and_one_retry(path, monkeypatch):
    gs.save_key(KEY, path)
    t1, t2 = jwt(time.time() + 86400), jwt(time.time() + 86500)
    net = Net((200, t1), (401, "expired"), (200, t2), (200, "[]"))
    monkeypatch.setattr(gs, "_http", net)
    assert gs.PersonalApi(path).weight("2026-11-10", "2026-11-10") == []
    assert net.calls[3][2]["Authorization"] == f"Bearer {t2}"
    net2 = Net((200, t2), (401, "x"), (200, t2), (401, "x"))                  # still 401 after the retry: give up
    db.delete_secret("garmin_access_token", path)
    monkeypatch.setattr(gs, "_http", net2)
    with pytest.raises(gs.GarminError, match="rejected"):
        gs.PersonalApi(path).weight("2026-11-10", "2026-11-10")


@pytest.mark.parametrize("answer,text", [((429, ""), "rate-limiting"), ((500, "x"), "HTTP 500"),
                                         ((200, "<html>"), "not JSON")])
def test_api_errors(path, monkeypatch, answer, text):
    gs.save_key(KEY, path)
    monkeypatch.setattr(gs, "_http", Net((200, jwt(time.time() + 86400)), *([answer] * 3 if answer[0] >= 500 else [answer])))
    with pytest.raises(gs.GarminError, match=text):
        gs.PersonalApi(path).sleep_summaries("2026-11-10", "2026-11-10")


def test_empty_answers_mean_no_data(path, monkeypatch):
    gs.save_key(KEY, path)
    monkeypatch.setattr(gs, "_http", Net((200, jwt(time.time() + 86400)), (204, "")))
    assert gs.PersonalApi(path).spo2("2026-11-10") is None


def test_http_only_talks_to_garmin_and_never_follows_redirects():
    with pytest.raises(gs.GarminError, match="Refusing"):
        gs._http("GET", "https://evil.example.com/x", {"Authorization": "Bearer t"})
    with pytest.raises(gs.GarminError, match="Refusing"):
        gs._http("GET", "http://personal.connectapi.garmin.com/x", {})          # not https
    assert gs._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example.com") is None


def test_network_failure_is_explained(path, monkeypatch):
    gs.save_key(KEY, path)
    boom = gs.Unreachable("Could not reach Garmin (URLError). Check your internet connection.")
    monkeypatch.setattr(gs, "_http", Net(boom, boom, boom))                    # the blip lasts through every retry
    with pytest.raises(gs.Unreachable, match="Could not reach"):
        gs.access_token(path)


# ---------- the new metrics ----------
def test_new_parsers():
    assert gs.parse_hydration([{"calendarDate": "2026-11-10", "valueInML": 2250}])["2026-11-10"] == {"water_l": 2.25}
    assert gs.parse_hydration([{"calendarDate": "2026-11-10", "value": 2}])["2026-11-10"] == {"water_l": 2.0}   # already litres
    assert gs.parse_stress_range({"values": [{"calendarDate": "2026-11-10", "values": {"overallStressLevel": 41}}]}
                                 )["2026-11-10"] == {"stress_avg": 41.0}
    assert gs.parse_hrv_range({"hrvSummaries": [{"calendarDate": "2026-11-10", "weeklyAvg": 50, "lastNightAvg": 47}]}
                              )["2026-11-10"] == {"hrv_ms": 47.0}
    assert gs.parse_hrv_range([{"calendarDate": "2026-11-10", "hrvSummary": {"lastNightAvg": 44}}])["2026-11-10"]["hrv_ms"] == 44
    assert gs.parse_steps_range([{"calendarDate": "2026-11-10", "totalSteps": 123}])["2026-11-10"] == {"steps": 123.0}
    assert gs.parse_fitness_age({"fitnessAge": 34.4})["fitness_age"] == 34.4 and gs.parse_fitness_age(None) == {"fitness_age": None}
    assert gs.parse_steps_range({"data": [{"calendarDate": "2026-11-10", "movement": {"steps": 99}}]}
                                )["2026-11-10"]["steps"] == 99                   # the nested layout seen in Garmin's own test


def test_heart_rate_curve_uses_the_local_clock_and_skips_gaps():
    vals, series = gs.parse_heart_rate(HEART)
    assert [b for _, b in series] == [60.0, 64.0, 100.0]                          # the None reading is dropped
    first = datetime.fromtimestamp(series[0][0] / 1000, tz=timezone.utc)
    assert first.strftime("%H:%M") == "11:30"                                      # 06:00 GMT is 11:30 in +05:30
    assert vals == {"resting_hr": 58.0, "hr_max": 150.0, "hr_min": 50.0, "hr_avg": 75}
    bare = {"heartRateValues": [[G0, 70], [G0 + 1000, 90]]}
    assert gs.parse_heart_rate(bare)[0] == {"resting_hr": None, "hr_max": 90, "hr_min": 70, "hr_avg": 80}
    assert gs.parse_heart_rate(None) == ({}, [])


def test_sleep_score_falls_back_to_the_days_own_record():
    no_score = [{"calendarDate": "2026-11-10", "sleepTimeSeconds": 26100}]
    c = FakeClient(sleep=no_score)
    days, _, _ = gs.fetch_range(c, date(2026, 11, 10), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert days["2026-11-10"]["sleep_quality"] == 5 and any(x[0] == "sleepday" for x in c.calls)
    c2 = FakeClient()
    gs.fetch_range(c2, date(2026, 11, 10), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert not any(x[0] == "sleepday" for x in c2.calls)                           # the list had a score already


def test_steps_come_from_the_steps_list_when_summaries_lack_them():
    c = FakeClient(summaries={"data": [{"calendarDate": "2026-11-10", "restingHeartRate": 58}]})
    days, _, _ = gs.fetch_range(c, date(2026, 11, 10), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert days["2026-11-10"]["steps"] == 8400 and days["2026-11-10"]["resting_hr"] == 58


def test_heart_rate_curve_is_fetched_only_for_recent_days():
    c = FakeClient()
    days, notes, extra = gs.fetch_range(c, date(2026, 8, 24), date(2026, 11, 20), pause=0, today=date(2026, 11, 20))
    asked = [x[1] for x in c.calls if x[0] == "hr"]
    assert len(asked) == gs.PER_DAY_LIMIT and asked[0] == "2026-10-21" and asked[-1] == "2026-11-20"
    assert any("last 31 days only" in n for n in notes)


def test_extra_carries_curves_and_field_shapes_without_values():
    odd = {"data": [{"calendarDate": "2026-11-10", "movement": {"steps": 8421}, "owner": "Mr Private"}]}
    days, notes, extra = gs.fetch_range(FakeClient(summaries=odd), date(2026, 11, 10), date(2026, 11, 10), pause=0,
                                        today=date(2026, 11, 10))
    assert len(extra["intraday"]["2026-11-10"]["heart_rate"]) == 3
    shape = "\n".join(extra["shapes"]["Daily summaries"])
    assert "data[].movement.steps: int" in shape and "data[].owner: str" in shape
    assert "8421" not in shape and "Mr Private" not in shape                       # names and types only
    assert days["2026-11-10"]["steps"] == 8421                                      # found inside 'movement'


def test_describe_limits_and_handles_odd_input():
    assert gs.describe({"a": [], "b": [[1, 2]], "c": {"d": None}}) == ["a[]: empty", "b[][]: int", "c.d: NoneType"]
    assert len(gs.describe({str(i): i for i in range(500)})) == 60
    assert gs.describe("text") == [": str"]


def test_run_sync_reports_what_was_found_per_metric(path):
    out = gs.run_sync(FakeClient(), date(2026, 11, 9), date(2026, 11, 10), pause=0, path=path)
    cov = {r["Metric"]: r["Days with data"] for r in out["coverage"]}
    assert cov["Steps"] == 1 and cov["Hydration"] == 1 and cov["HRV (overnight)"] == 1 and cov["Fitness age"] == 1
    assert cov["Heart rate curve (whole day)"] == 1 and all(r["Of"] == 2 for r in out["coverage"])
    assert "Daily summaries" in out["shapes"]
    row = db.day_row("2026-11-10", path)
    assert row["water_l"] == 2.25 and row["hrv_ms"] == 48 and row["stress_avg"] == 34 and row["hr_avg"] == 75


def test_a_metric_garmin_does_not_send_shows_zero_days(path):
    out = gs.run_sync(FakeClient(water=None, hrv=None), date(2026, 11, 10), date(2026, 11, 10), pause=0, path=path)
    cov = {r["Metric"]: r["Days with data"] for r in out["coverage"]}
    assert cov["Hydration"] == 0 and cov["HRV (overnight)"] == 0 and cov["Steps"] == 1


# ---------- the heart-rate curve in the database ----------
def test_intraday_is_replaced_per_day_and_deleted_with_the_day(path):
    db.save_daily("2026-11-10", {"weight_kg": 80}, path=path)
    assert db.save_intraday("2026-11-10", "heart_rate", [(1000, 60), (2000, 70), (3000, None)], path) == 2
    assert db.intraday_days("heart_rate", path) == ["2026-11-10"]
    db.save_intraday("2026-11-10", "heart_rate", [(5000, 80)], path)               # a later refresh replaces the curve
    df = db.intraday_df("2026-11-10", "heart_rate", path)
    assert list(df["value"]) == [80.0] and df["time"].iloc[0].year == 1970
    db.delete_days(["2026-11-10"], path)
    assert db.intraday_days("heart_rate", path) == []


# ---------- when Garmin says "too many requests", or is flaky ----------
def good_token():
    return jwt(time.time() + 86400)


def test_429_is_not_retried_and_carries_retry_after(path, monkeypatch):
    gs.save_key(KEY, path)
    net = Net((200, good_token(), None), (429, "", 120.0))
    monkeypatch.setattr(gs, "_http", net)
    with pytest.raises(gs.RateLimited, match="rate-limiting") as e:
        gs.PersonalApi(path).weight("2026-11-10", "2026-11-10")
    assert e.value.retry_after == 120.0 and len(net.calls) == 2                 # token + ONE data call: no retry


def test_429_on_the_token_request_is_also_a_rate_limit(path, monkeypatch):
    gs.save_key(KEY, path)
    monkeypatch.setattr(gs, "_http", Net((429, "", None)))
    with pytest.raises(gs.RateLimited):
        gs.access_token(path)


def test_brief_server_errors_are_retried_then_succeed(path, monkeypatch):
    gs.save_key(KEY, path)
    net = Net((503, "busy"), (502, "bad gateway"), (200, good_token()))
    monkeypatch.setattr(gs, "_http", net)
    gs.access_token(path)
    assert len(net.calls) == 3


def test_a_network_blip_is_retried_then_succeeds(path, monkeypatch):
    gs.save_key(KEY, path)
    net = Net(gs.Unreachable("Could not reach Garmin (TimeoutError)."), (200, good_token()))
    monkeypatch.setattr(gs, "_http", net)
    gs.access_token(path)
    assert len(net.calls) == 2


def test_client_errors_are_not_retried(path, monkeypatch):
    gs.save_key(KEY, path)
    net = Net((200, good_token()), (404, "nope"))
    monkeypatch.setattr(gs, "_http", net)
    with pytest.raises(gs.GarminError, match="HTTP 404"):
        gs.PersonalApi(path).weight("2026-11-10", "2026-11-10")
    assert len(net.calls) == 2


def test_retry_after_header_parsing():
    assert gs._retry_after({"Retry-After": "120"}) == 120.0
    assert gs._retry_after({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}) is None
    assert gs._retry_after({}) is None and gs._retry_after(None) is None
    assert gs._retry_after({"Retry-After": "999999999"}) == gs.MAX_COOLDOWN
    assert gs._retry_after({"Retry-After": "-5"}) == 0.0


def test_cooldown_lifecycle(path):
    now = datetime(2026, 11, 20, 12, 0)
    assert gs.blocked_until(path, now) is None
    until = gs.start_cooldown(None, path, now)
    assert until == now + __import__("datetime").timedelta(seconds=gs.COOLDOWN)
    assert gs.blocked_until(path, now) == until
    assert gs.blocked_until(path, until + __import__("datetime").timedelta(seconds=1)) is None     # expired
    until2 = gs.start_cooldown(5, path, now)                                      # absurdly short asks are raised to 60 s
    assert (until2 - now).total_seconds() == 60
    assert (gs.start_cooldown(10 ** 9, path, now) - now).total_seconds() == gs.MAX_COOLDOWN


def test_nothing_is_fetched_while_cooling_down(path):
    gs.start_cooldown(600, path)
    c = FakeClient()
    with pytest.raises(gs.RateLimited, match="paused until"):
        gs.run_sync(c, date(2026, 11, 10), date(2026, 11, 10), pause=0, path=path)
    assert c.calls == []                                                            # not a single call


def test_a_rate_limit_mid_refresh_saves_what_was_read_and_pauses(path):
    class Limited(FakeClient):
        def heart_rate(self, d):
            if d == "2026-11-11":
                raise gs.RateLimited("Garmin is rate-limiting requests.", 120)
            return super().heart_rate(d)

    out = gs.run_sync(Limited(), date(2026, 11, 10), date(2026, 11, 11), pause=0, path=path)
    assert out["stopped"] and out["notes"][0].startswith("Stopped early") and "paused until" in out["notes"][0]
    row = db.day_row("2026-11-10", path)
    assert row["steps"] == 8421 and row["hr_avg"] == 75                              # the first day was saved in full
    assert db.get_meta("garmin_last_day", None, path) is None                        # so the same days are retried later
    assert gs.blocked_until(path) is not None and out["written"] >= 8
    assert len(db.intraday_days("heart_rate", path)) == 1
    with pytest.raises(gs.RateLimited):                                              # and it will not hammer Garmin again
        gs.run_sync(FakeClient(), date(2026, 11, 10), date(2026, 11, 10), pause=0, path=path)


def test_a_rate_limit_before_anything_is_read_raises_and_still_pauses(path):
    class Limited(FakeClient):
        def daily_summaries(self, a, b): raise gs.RateLimited("Garmin is rate-limiting requests.", None)

    c = Limited()
    with pytest.raises(gs.RateLimited):
        gs.run_sync(c, date(2026, 11, 10), date(2026, 11, 10), pause=0, path=path)
    assert gs.blocked_until(path) is not None and db.daily_df(path).empty
    assert [x[0] for x in c.calls] == []                                             # stopped at the very first call


def test_a_rejected_key_raises_without_a_cooldown(path):
    class Rejected(FakeClient):
        def daily_summaries(self, a, b): raise gs.KeyRejected("Garmin rejected the API key.")

    with pytest.raises(gs.KeyRejected):
        gs.run_sync(Rejected(), date(2026, 11, 10), date(2026, 11, 10), pause=0, path=path)
    assert gs.blocked_until(path) is None


def test_a_successful_refresh_advances_the_window_only_when_complete(path):
    gs.run_sync(FakeClient(), date(2026, 11, 10), date(2026, 11, 10), pause=0, path=path, today=date(2026, 11, 10))
    assert db.get_meta("garmin_last_day", None, path) == "2026-11-10"


def test_an_unexpected_error_in_one_call_does_not_lose_the_rest():
    class Odd(FakeClient):
        def hydration(self, a, b): raise KeyError("surprise")

    days, notes, extra = gs.fetch_range(Odd(), date(2026, 11, 10), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert days["2026-11-10"]["steps"] == 8421 and "water_l" not in days["2026-11-10"]
    assert any("unexpected KeyError" in n for n in notes) and extra["stopped"] is None
    assert not any("surprise" in n for n in notes)                                   # no values or details leak into notes


def test_a_parser_crash_keeps_the_other_metrics(monkeypatch):
    def broken(obj): raise ValueError("boom with private detail")

    monkeypatch.setattr(gs, "parse_hydration", broken)
    days, notes, _ = gs.fetch_range(FakeClient(), date(2026, 11, 10), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert days["2026-11-10"]["steps"] == 8421 and "water_l" not in days["2026-11-10"]
    assert any("Hydration" in n and "could not read the reply (ValueError)" in n for n in notes)
    assert not any("private detail" in n for n in notes)


def test_http_is_the_only_place_that_touches_the_network(monkeypatch):
    import urllib.request

    def boom(*a, **k): raise AssertionError("urllib was used outside _http")

    monkeypatch.setattr(urllib.request, "build_opener", boom)
    # parsers, fetch_range with a fake client, cooldown and key handling never open a connection
    gs.fetch_range(FakeClient(), date(2026, 11, 10), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))


# ---------- Garmin's real daily-summary layout: grouped, not flat ----------
REAL_LAYOUT = {"data": [{
    "uuid": "u-1", "userProfilePk": 42, "calendarDate": "2026-11-10", "source": "garmin",
    "includesWellnessData": True, "includesActivityData": True, "wellnessChronology": [{"x": 1}],
    "movement": {"steps": 8421, "stepGoal": 7500, "distance": 6420.5, "floorsClimbed": 12, "floorGoal": 10},
    "calories": {"total": 2650, "active": 640, "bmr": 2010},
    "heartRate": {"resting": 58, "average": 71, "max": 152, "min": 49},
    "intensityMinutes": {"moderate": 35, "vigorous": 12, "weeklyGoal": 150},
    "stress": {"average": 34, "max": 88, "restDuration": 1200}}]}


def test_the_layout_garmin_actually_sends_is_understood():
    d = gs.parse_daily_summaries(REAL_LAYOUT)["2026-11-10"]
    assert d["steps"] == 8421 and d["floors"] == 12 and d["distance_km"] == 6.42
    assert d["calories_total"] == 2650 and d["calories_active"] == 640
    assert d["resting_hr"] == 58 and d["hr_avg"] == 71 and d["hr_max"] == 152 and d["hr_min"] == 49
    assert d["intensity_moderate_min"] == 35 and d["intensity_vigorous_min"] == 12
    assert d["stress_avg"] == 34 and d["stress_max"] == 88


@pytest.mark.parametrize("movement,steps", [({"steps": 100}, 100), ({"totalSteps": 200}, 200),
                                            ({"steps": {"total": 300, "goal": 1}}, 300), ({"stepCount": 400}, 400),
                                            ({"steps": 500, "stepGoal": 9999}, 500), ({"stepGoal": 9999}, None)])
def test_steps_are_found_in_several_nestings_and_the_goal_is_never_mistaken_for_them(movement, steps):
    rec = {"data": [{"calendarDate": "2026-11-10", "movement": movement}]}
    assert gs.parse_daily_summaries(rec)["2026-11-10"]["steps"] == steps


def test_distance_is_converted_from_metres_and_goals_are_ignored():
    f = lambda movement: gs.parse_daily_summaries({"data": [{"calendarDate": "2026-11-10", "movement": movement}]})["2026-11-10"]["distance_km"]
    assert f({"distance": 6420}) == 6.42 and f({"distanceInMeters": 10000}) == 10.0 and f({"distance": 6.4}) == 6.4
    assert f({"distanceGoal": 5000}) is None


def test_the_unrecognised_note_now_lists_nested_field_paths_and_no_values():
    odd = {"data": [{"calendarDate": "2026-11-10", "movement": {"mystery": 12345}, "owner": "Mr Private"}]}
    days, notes, _ = gs.fetch_range(FakeClient(summaries=odd), date(2026, 11, 10), date(2026, 11, 10), pause=0,
                                    today=date(2026, 11, 10))
    note = next(n for n in notes if n.startswith("Daily summaries"))
    assert "movement.mystery: int" in note and "owner: str" in note
    assert "12345" not in note and "Mr Private" not in note


def test_sleep_stages_respiration_battery_and_vo2():
    nested = {"data": [{"calendarDate": "2026-11-10", "dailySleepDTO": {
        "sleepTimeSeconds": 25200, "deepSleepSeconds": 5400, "lightSleepSeconds": 14400, "remSleepSeconds": 4200,
        "awakeSleepSeconds": 1200, "averageRespirationValue": 14.5}}]}
    s = gs.parse_sleep_summaries(nested)["2026-11-10"]
    assert (s["sleep_deep_min"], s["sleep_light_min"], s["sleep_rem_min"], s["sleep_awake_min"]) == (90, 240, 70, 20)
    assert s["respiration_avg"] == 14.5
    assert gs.parse_body_battery([{"date": "2026-11-10", "bodyBatteryValuesArray": [[1, 80], [2, 35], [3, 61]]}]
                                 )["2026-11-10"] == {"body_battery_max": 80, "body_battery_min": 35}
    assert gs.parse_body_battery([{"calendarDate": "2026-11-10", "highest": 90, "lowest": 20}]
                                 )["2026-11-10"] == {"body_battery_max": 90.0, "body_battery_min": 20.0}
    assert gs.parse_vo2max([{"generic": {"calendarDate": "2026-11-10", "vo2MaxPreciseValue": 47.6}}]
                           )["2026-11-10"]["vo2max"] == 47.6


def test_everything_lands_in_the_daily_log(path):
    out = gs.run_sync(FakeClient(summaries=REAL_LAYOUT), date(2026, 11, 10), date(2026, 11, 10), pause=0, path=path,
                      today=date(2026, 11, 10))
    row = db.day_row("2026-11-10", path)
    for k, v in {"steps": 8421, "calories_total": 2650, "intensity_vigorous_min": 12, "stress_max": 88,
                 "body_battery_max": 80, "body_battery_min": 35, "vo2max": 47.6, "floors": 12}.items():
        assert row[k] == v, k
    cov = {r["Metric"]: r["Days with data"] for r in out["coverage"]}
    assert cov["Calories"] == 1 and cov["Body Battery"] == 1 and cov["VO2 max"] == 1


# ---------- years of history: windows, blocks, resuming ----------
def test_history_floor_and_earlier_window():
    assert gs.history_floor("1990-05-14") == date(2008, 1, 1)               # Garmin Connect did not exist before 2008
    assert gs.history_floor("2012-03-01") == date(2012, 3, 1) and gs.history_floor(None) == date(2008, 1, 1)
    t, floor = date(2026, 11, 20), date(2008, 1, 1)
    assert gs.earlier_window(None, 1, floor, t) == (date(2025, 11, 21), t)              # nothing fetched yet: back from today
    assert gs.earlier_window("2025-11-21", 2, floor, t) == (date(2023, 11, 22), date(2025, 11, 20))
    assert gs.earlier_window("2008-03-01", 5, floor, t) == (floor, date(2008, 2, 29))   # clipped at the floor
    assert gs.earlier_window("2008-01-01", 1, floor, t) is None                          # nothing left to ask for


def test_the_cost_estimate():
    blocks, reqs = gs.estimate_requests(date(2026, 11, 1), date(2026, 11, 20), date(2026, 11, 20))
    assert blocks == 1 and reqs == 1 * gs.REQUESTS_PER_BLOCK + 20 * 2 + 1
    blocks, reqs = gs.estimate_requests(date(2020, 1, 1), date(2020, 12, 31), date(2026, 11, 20))
    assert blocks == 14 and reqs == 14 * gs.REQUESTS_PER_BLOCK + 1                       # old years: range calls only


def test_blocks_are_saved_newest_first_and_the_oldest_day_is_remembered(path):
    order = []

    class Spy(FakeClient):
        def daily_summaries(self, a, b):
            order.append(a)
            return super().daily_summaries(a, b)

    gs.run_sync(Spy(), date(2026, 8, 24), date(2026, 11, 20), pause=0, path=path, today=date(2026, 11, 20))
    assert order == sorted(order, reverse=True) and len(order) == 4                        # newest block first
    assert db.get_meta("garmin_oldest_day", None, path) == "2026-08-24"
    assert db.get_meta("garmin_last_day", None, path) == "2026-11-20"


def test_each_block_is_saved_as_soon_as_it_is_read(path):
    """A rate limit part-way through years of history keeps every block already read."""
    class Limited(FakeClient):
        def daily_summaries(self, a, b):
            if a < "2026-10-01":
                raise gs.RateLimited("Garmin is rate-limiting requests.", 120)
            return {"data": [{"calendarDate": a, "totalSteps": 1000}]}

    out = gs.run_sync(Limited(), date(2026, 8, 24), date(2026, 11, 20), pause=0, path=path, today=date(2026, 11, 20))
    assert out["stopped"] and out["blocks"][0] >= 1 and out["blocks"][0] < out["blocks"][1]
    assert not db.daily_df(path).empty                                                       # the newer blocks are in
    assert db.get_meta("garmin_oldest_day", None, path) >= "2026-10-01"                      # oldest = where it got to
    assert db.get_meta("garmin_last_day", None, path) is None                                # not a complete refresh
    assert gs.blocked_until(path) is not None


def test_earlier_history_stops_after_a_run_of_empty_days(path):
    class Nothing(FakeClient):
        def __init__(self): super().__init__(summaries=None, steps=None, sleep=None, weight=None, water=None, stress=None,
                                             hrv=None, acts=[], hr={}, sleepday={}, spo2={}, fitage={}, battery=None, vo2=None)
    c = Nothing()
    out = gs.run_sync(c, date(2008, 1, 1), date(2010, 12, 31), pause=0, path=path, today=date(2026, 11, 20),
                      stop_after_empty_days=gs.EMPTY_STOP_DAYS)
    asked = len([x for x in c.calls if x[0] == "summaries"])
    assert 13 <= asked <= 14 and asked < len(list(gs._chunks(date(2008, 1, 1), date(2010, 12, 31))))   # ~1 year, not 3
    assert out["empty_end"] and any("No Garmin data found" in n for n in out["notes"])


def test_a_long_range_makes_only_range_calls_for_old_years(path):
    c = FakeClient()
    gs.run_sync(c, date(2019, 1, 1), date(2019, 12, 31), pause=0, path=path, today=date(2026, 11, 20))
    names = {x[0] for x in c.calls}
    assert "hr" not in names and "spo2" not in names and "sleepday" not in names       # per-day calls: recent days only


# ---------- sleep: every part is found on its own ----------
def night(**fields):
    return [{"calendarDate": "2026-11-10", **fields}]


def test_a_missing_duration_field_no_longer_throws_away_the_rest_of_the_night():
    """The old parser needed one of four exact duration names, or dropped deep sleep, REM, times and score too."""
    s = gs.parse_sleep_summaries(night(deepSleepSeconds=5400, lightSleepSeconds=14400, remSleepSeconds=4200,
                                       awakeSleepSeconds=1200, sleepStartTimestampLocal=ms(23, 30, (2026, 11, 9)),
                                       sleepEndTimestampLocal=ms(6, 45), overallScore=82))["2026-11-10"]
    assert s["sleep_hours"] == pytest.approx(400 / 60, abs=0.01)                  # deep 90 + light 240 + REM 70 minutes
    assert (s["sleep_deep_min"], s["sleep_light_min"], s["sleep_rem_min"], s["sleep_awake_min"]) == (90, 240, 70, 20)
    assert s["bedtime"] == "23:30" and s["wake_time"] == "06:45" and s["sleep_quality"] == 4


@pytest.mark.parametrize("layout", [
    {"sleepLevels": {"deep": {"seconds": 5400}, "light": {"seconds": 14400}, "rem": {"seconds": 4200}, "awake": {"seconds": 1200}}},
    {"stages": {"deep": {"minutes": 90}, "light": {"minutes": 240}, "rem": {"minutes": 70}, "awake": {"minutes": 20}}},
    {"dailySleepDTO": {"deepSleepDuration": 5400, "lightSleepDuration": 14400, "remSleepDuration": 4200, "awakeSleepDuration": 1200}},
    {"deepSleepDurationInSeconds": 5400, "lightSleepDurationInSeconds": 14400, "remSleepDurationInSeconds": 4200,
     "awakeSleepDurationInSeconds": 1200},
    {"sleepStages": {"deepSleepMillis": 5400000, "lightSleepMillis": 14400000, "remSleepMillis": 4200000, "awakeSleepMillis": 1200000}},
])
def test_stages_are_found_in_several_layouts_and_units(layout):
    s = gs.parse_sleep_summaries(night(**layout))["2026-11-10"]
    assert (s["sleep_deep_min"], s["sleep_light_min"], s["sleep_rem_min"], s["sleep_awake_min"]) == (90, 240, 70, 20)


def test_percentages_scores_and_goals_are_not_mistaken_for_durations():
    s = gs.parse_sleep_summaries(night(sleepTimeSeconds=25200, deepSleepPercent=22, deepSleepScore=80, remSleepGoal=5000,
                                       deepSleepSeconds=5400))["2026-11-10"]
    assert s["sleep_deep_min"] == 90 and s["sleep_rem_min"] is None


@pytest.mark.parametrize("field,value", [("sleepTimeSeconds", 25200), ("durationInSeconds", 25200),
                                         ("totalSleepTimeInSeconds", 25200), ("sleepDuration", 25200),
                                         ("sleepTimeSeconds", 25200000)])                      # the last one in milliseconds
def test_sleep_duration_names_and_units(field, value):
    assert gs.parse_sleep_summaries(night(**{field: value}))["2026-11-10"]["sleep_hours"] == 7.0


def test_duration_from_the_gap_between_bedtime_and_wake_time_when_nothing_else_is_given():
    s = gs.parse_sleep_summaries(night(sleepStartTimestampLocal=ms(23, 0, (2026, 11, 9)),
                                       sleepEndTimestampLocal=ms(7, 0)))["2026-11-10"]
    assert s["sleep_hours"] == 8.0 and s["bedtime"] == "23:00" and s["wake_time"] == "07:00"


def test_gmt_only_times_are_converted_to_this_computers_clock(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        gmt_start = int(datetime(2026, 11, 9, 18, 0, tzinfo=timezone.utc).timestamp() * 1000)    # 23:30 in Kolkata
        gmt_end = int(datetime(2026, 11, 10, 1, 15, tzinfo=timezone.utc).timestamp() * 1000)     # 06:45 in Kolkata
        s = gs.parse_sleep_summaries(night(sleepTimeSeconds=26100, sleepStartTimestampGMT=gmt_start,
                                           sleepEndTimestampGMT=gmt_end))["2026-11-10"]
        assert (s["bedtime"], s["wake_time"]) == ("23:30", "06:45")
    finally:
        monkeypatch.undo()
        time.tzset()


def test_local_times_win_over_gmt_ones():
    s = gs.parse_sleep_summaries(night(sleepTimeSeconds=1, sleepStartTimestampLocal=ms(23, 30, (2026, 11, 9)),
                                       sleepStartTimestampGMT=ms(1, 0), sleepEndTimestampLocal=ms(6, 45),
                                       sleepEndTimestampGMT=ms(2, 0)))["2026-11-10"]
    assert (s["bedtime"], s["wake_time"]) == ("23:30", "06:45")


def test_a_record_with_nothing_sleep_like_is_still_skipped():
    assert gs.parse_sleep_summaries(night(somethingElse=5)) == {}


def test_the_report_says_exactly_which_part_of_sleep_is_missing_and_what_garmin_sent():
    only_hours = night(sleepTimeSeconds=25200, mystery={"x": 1})
    days, notes, _ = gs.fetch_range(FakeClient(sleep=only_hours), date(2026, 11, 10), date(2026, 11, 10), pause=0,
                                    today=date(2026, 11, 10))
    assert days["2026-11-10"]["sleep_hours"] == 7.0                                 # the duration WAS understood
    for what in ("deep sleep", "REM sleep", "wake-up time", "bedtime", "sleep score"):
        assert any(n.startswith("Sleep:") and f"no {what} was found" in n for n in notes), what
    sample = next(n for n in notes if "no deep sleep" in n)
    assert "sleepTimeSeconds: int" in sample and "mystery.x: int" in sample             # the layout, never values
    assert "25200" not in sample
    assert not any("no sleep duration" in n for n in notes)                             # that part WAS found


def test_complete_sleep_raises_no_sleep_warnings():
    days, notes, _ = gs.fetch_range(FakeClient(), date(2026, 11, 10), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert not [n for n in notes if n.startswith("Sleep")]


def test_every_part_of_sleep_has_its_own_coverage_row(path):
    out = gs.run_sync(FakeClient(), date(2026, 11, 10), date(2026, 11, 10), pause=0, path=path, today=date(2026, 11, 10))
    cov = {r["Metric"]: r["Days with data"] for r in out["coverage"]}
    for metric in ("Sleep time", "Bedtime", "Wake-up time", "Deep sleep", "Light sleep", "REM sleep", "Awake in sleep",
                   "Sleep score"):
        assert cov[metric] == 1, metric
    row = db.day_row("2026-11-10", path)
    assert (row["sleep_hours"], row["bedtime"], row["wake_time"], row["sleep_deep_min"], row["sleep_rem_min"],
            row["sleep_quality"]) == (7.25, "23:30", "06:45", 90, 70, 4)


def test_the_days_own_sleep_record_is_asked_when_the_list_lacks_stages_or_duration():
    c = FakeClient(sleep=night(overallScore=82))                                          # a score, but no duration or stages
    days, _, _ = gs.fetch_range(c, date(2026, 11, 10), date(2026, 11, 10), pause=0, today=date(2026, 11, 10))
    assert any(x[0] == "sleepday" for x in c.calls) and days["2026-11-10"]["sleep_hours"] == 7.25


# ---------- Refresh reads only what is new ----------
def test_last_refresh_day_prefers_the_saved_marker_then_falls_back_to_garmin_data(path):
    assert gs.last_refresh_day(path) is None                                          # never refreshed
    db.save_daily("2026-11-18", {"weight_kg": 80}, path=path)                         # typed by hand: not a refresh
    assert gs.last_refresh_day(path) is None
    db.save_garmin_day("2026-11-12", {"steps": 5000}, path=path)                      # a refresh that predates the marker
    assert gs.last_refresh_day(path) == date(2026, 11, 12)
    db.set_meta("garmin_last_day", "2026-11-19", path)
    assert gs.last_refresh_day(path) == date(2026, 11, 19)                            # the marker wins
    db.set_meta("garmin_last_day", "not a date", path)
    assert gs.last_refresh_day(path) == date(2026, 11, 12)                            # a broken marker is ignored


def test_incremental_window(path):
    t = date(2026, 11, 20)
    assert gs.incremental_window(path, t) == (date(2026, 11, 14), t, None, False)     # first time: the last week
    db.set_meta("garmin_last_day", "2026-11-17", path)
    assert gs.incremental_window(path, t) == (date(2026, 11, 16), t, date(2026, 11, 17), False)   # 3 new days + 1 re-read
    db.set_meta("garmin_last_day", "2026-11-20", path)
    assert gs.incremental_window(path, t)[:2] == (date(2026, 11, 19), t)               # refreshed today: just 2 days
    db.set_meta("garmin_last_day", "2025-01-01", path)
    start, end, last, capped = gs.incremental_window(path, t)
    assert capped and start == date(2025, 11, 20) and (end - start).days + 1 == gs.MAX_DAYS and last == date(2025, 1, 1)


def requested(client, name):
    return [(c[1], c[2]) for c in client.calls if c[0] == name]


def test_the_second_refresh_reads_far_less_than_the_first(path):
    t = date(2026, 11, 20)
    c1 = FakeClient()
    s1, e1, *_ = gs.incremental_window(path, t)
    gs.run_sync(c1, s1, e1, pause=0, path=path, today=t)
    assert requested(c1, "summaries") == [("2026-11-14", "2026-11-20")]                # the first one: a week
    assert gs.last_refresh_day(path) == t
    c2 = FakeClient()
    s2, e2, *_ = gs.incremental_window(path, t)
    gs.run_sync(c2, s2, e2, pause=0, path=path, today=t)
    assert requested(c2, "summaries") == [("2026-11-19", "2026-11-20")]                # the second: two days
    assert len(c2.calls) < len(c1.calls)
    assert len([c for c in c2.calls if c[0] == "hr"]) == 2 and len([c for c in c1.calls if c[0] == "hr"]) == 7


def test_a_refresh_with_nothing_new_still_costs_only_a_couple_of_days(path):
    t = date(2026, 11, 20)
    gs.run_sync(FakeClient(), *gs.incremental_window(path, t)[:2], pause=0, path=path, today=t)
    again = FakeClient()
    gs.run_sync(again, *gs.incremental_window(path, t)[:2], pause=0, path=path, today=t)
    assert [c[0] for c in again.calls].count("summaries") == 1 and len(again.calls) <= 20


def test_a_cut_short_refresh_does_not_move_the_marker_so_the_next_one_covers_the_same_days(path):
    t = date(2026, 11, 10)                                                              # the fake has data on 10 Nov
    gs.run_sync(FakeClient(), *gs.incremental_window(path, t)[:2], pause=0, path=path, today=t)
    t2 = date(2026, 11, 11)
    before = gs.incremental_window(path, t2)
    assert before[:2] == (date(2026, 11, 9), t2)

    class Limited(FakeClient):
        def heart_rate(self, d): raise gs.RateLimited("Garmin is rate-limiting requests.", 120)

    out = gs.run_sync(Limited(), *before[:2], pause=0, path=path, today=t2)
    assert out["stopped"] and gs.last_refresh_day(path) == t                            # the marker stayed where it was
    db.set_meta("garmin_blocked_until", None, path)                                     # (the pause is over)
    assert gs.incremental_window(path, t2)[:2] == before[:2]                            # so nothing is skipped next time


def test_fetching_an_old_range_does_not_move_the_incremental_marker(path):
    t = date(2026, 11, 20)
    gs.run_sync(FakeClient(), *gs.incremental_window(path, t)[:2], pause=0, path=path, today=t)
    gs.run_sync(FakeClient(), date(2020, 1, 1), date(2020, 3, 31), pause=0, path=path, today=t)
    assert gs.last_refresh_day(path) == t and db.get_meta("garmin_last_day", None, path) == "2026-11-20"
    assert db.get_meta("garmin_oldest_day", None, path) == "2020-01-01"                 # a separate marker for the past


# ================= review fixes: each of these was a real bug =================
def test_a_range_that_skips_days_does_not_move_the_incremental_marker(path):
    """The marker used to jump to 'today' after ANY range that ended today, hiding the gap behind it."""
    t = date(2026, 11, 20)
    db.set_meta("garmin_last_day", "2026-10-01", path)                       # last refresh: 50 days ago
    gs.run_sync(FakeClient(), date(2026, 11, 14), t, pause=0, path=path, today=t)       # 'last 7 days': leaves 2 Oct-13 Nov unread
    assert gs.last_refresh_day(path) == date(2026, 10, 1)                    # so the next plain Refresh still starts there
    assert gs.incremental_window(path, t)[0] == date(2026, 9, 30)
    gs.run_sync(FakeClient(), *gs.incremental_window(path, t)[:2], pause=0, path=path, today=t)   # reaches back: gap-free
    assert gs.last_refresh_day(path) == t


def test_a_range_that_touches_the_previous_refresh_is_gap_free(path):
    t = date(2026, 11, 20)
    db.set_meta("garmin_last_day", "2026-11-15", path)
    gs.run_sync(FakeClient(), date(2026, 11, 16), t, pause=0, path=path, today=t)       # starts the day after the marker
    assert gs.last_refresh_day(path) == t


def test_any_non_2xx_answer_is_an_error_naming_the_service(path, monkeypatch):
    gs.save_key(KEY, path)
    for status in (302, 404, 500):
        monkeypatch.setattr(gs, "_http", Net((200, jwt(time.time() + 86400)), *([(status, "x")] * 3)))
        db.delete_secret("garmin_access_token", path)
        with pytest.raises(gs.GarminError, match=f"HTTP {status} for weight-service"):
            gs.PersonalApi(path).weight("2026-11-10", "2026-11-10")


def test_the_request_estimate_counts_the_calls_a_block_really_makes(path):
    assert gs.REQUESTS_PER_BLOCK == len(gs.RANGE_ENDPOINTS) + 1
    c = FakeClient()
    gs.run_sync(c, date(2019, 1, 1), date(2019, 1, 28), pause=0, path=path, today=date(2026, 11, 20))
    made = len([x for x in c.calls if x[0] != "fitage"])
    blocks, estimate = gs.estimate_requests(date(2019, 1, 1), date(2019, 1, 28), date(2026, 11, 20))
    assert made == gs.REQUESTS_PER_BLOCK and estimate == made + 1                      # +1 for fitness age


def test_an_impossible_fitness_age_is_neither_saved_nor_counted(path):
    t = date(2026, 11, 10)
    out = gs.run_sync(FakeClient(fitage={"fitnessAge": 5}), t, t, pause=0, path=path, today=t)
    assert db.day_row("2026-11-10", path)["fitness_age"] is None
    assert {r["Metric"]: r["Days with data"] for r in out["coverage"]}["Fitness age"] == 0


def test_sleep_extras_return_the_fields_and_the_stage_minutes():
    fields, mins = gs._sleep_extras({"deepSleepSeconds": 5400, "remSleepSeconds": 4200, "averageRespirationValue": 14.5})
    assert fields["sleep_deep_min"] == 90 and fields["sleep_rem_min"] == 70 and fields["respiration_avg"] == 14.5
    assert mins == {"deep": 90, "light": None, "rem": 70, "awake": None}
