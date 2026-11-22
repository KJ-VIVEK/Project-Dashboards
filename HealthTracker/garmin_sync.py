"""Optional import of your own Garmin data, through Garmin's official *Personal API*.

You create a personal API key on Garmin Connect (Settings > Personal API Key) and save it in the app. It is stored in
YOUR database (the `secrets` table), never in the repo, and is stripped from backups and downloads.

  * Nothing is fetched until you press Refresh. Saving a key makes no network call; opening a page makes none.
  * The key is exchanged for a 24-hour access token (kept in the database too). Garmin documents no refresh token,
    so a new one is requested when needed.
  * It only ever READS from Garmin, and only talks to personal.connectapi.garmin.com.
  * Imported values never replace something you typed by hand (see db.save_garmin_day).
  * Limited to a single personal account (see db.set_garmin_enabled).

Garmin documents the endpoint paths but not the response field names, so the parsers accept the field names Garmin
Connect is known to use and, when data comes back that they do not recognise, say so (listing field names and
types, never values).
The parsers are pure functions so they can be tested without a Garmin account.
"""
from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import db

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
REFRESH_WINDOW = 3600        # request a new access token when the cached one has less than an hour left
TIMEOUT = 30
MAX_DAYS = 366               # 'since last refresh' and the day presets never reach back further than this
CHUNK_PAUSE = 0.3            # seconds between 4-week blocks
HISTORY_START = date(2008, 1, 1)   # Garmin Connect launched in 2008: nothing earlier can exist
EMPTY_STOP_DAYS = 365        # 'earlier history' stops after this many days in a row with no data at all
DEFAULT_DAYS = 7
CHUNK_DAYS = 28              # range endpoints are asked for at most this many days at a time
SPO2_DAYS = 14               # per-day SpO2 / sleep-score fallbacks only for the most recent days
PER_DAY_LIMIT = 31           # per-day calls (heart rate through the day) only for the most recent days
ACTIVITY_PAGE = 50
DAY_PAUSE = 0.3              # seconds between per-day calls: be gentle with Garmin's servers
RETRY_DELAYS = (1.0, 3.0)    # seconds to wait before retrying a brief server error or network blip (2 retries)
RETRY_STATUSES = (500, 502, 503, 504)
COOLDOWN = 900               # pause refreshing this long (seconds) after Garmin says "too many requests"
MAX_COOLDOWN = 86400
KEY_URL = "https://connect.garmin.com/app/settings/personalApiToken"

# what is imported, and where it goes (shown to the user)
MAPPING = [
    ("Steps, distance, floors climbed", "Steps, Distance, Floors climbed", "daily summaries (steps also from the steps list)"),
    ("Calories (total, active)", "Calories, total / active", "daily summaries"),
    ("Intensity minutes", "Moderate intensity, Vigorous intensity", "daily summaries"),
    ("Resting heart rate", "Resting heart rate", "daily summaries, else the day's heart-rate record"),
    ("Heart rate through the day", "Average / min / max heart rate, plus the full day curve (Trends)", "daily heart rate (last 31 days)"),
    ("Sleep duration, start, end", "Sleep hours, Bedtime, Wake time (night ending that morning)", "sleep summaries"),
    ("Sleep stages", "Deep / Light / REM / Awake minutes", "sleep summaries"),
    ("Sleep score", "Sleep quality (1-5): 90+ = 5, 80+ = 4, 60+ = 3, 40+ = 2, else 1", "sleep summaries, else the day's sleep record"),
    ("Average SpO2, respiration", "SpO2, Respiration average", "sleep, else daily SpO2 (last 14 days)"),
    ("Weight, body fat %, muscle mass", "Weight, Body fat, Muscle mass", "weight range"),
    ("Hydration", "Water (L)", "daily hydration list"),
    ("Stress, daily average and max", "Stress, Garmin average / max (0-100)", "daily summaries, else the daily stress list. A through-the-day stress curve is not among Garmin's documented personal endpoints"),
    ("Body Battery", "Body Battery high / low", "body battery report"),
    ("HRV, overnight average", "HRV, overnight average (ms)", "daily HRV list"),
    ("VO2 max", "VO2 max", "VO2 max list"),
    ("Fitness age", "Fitness age (years), on the last day of the refresh", "fitness age"),
    ("Recorded activities", "Exercise type and minutes", "activity list"),
]
# (label on the report, daily-log field)
COVERAGE = [("Steps", "steps"), ("Distance", "distance_km"), ("Floors climbed", "floors"),
            ("Calories", "calories_total"), ("Intensity minutes", "intensity_moderate_min"),
            ("Resting heart rate", "resting_hr"), ("Heart rate (avg / min / max)", "hr_avg"),
            ("Sleep time", "sleep_hours"), ("Bedtime", "bedtime"), ("Wake-up time", "wake_time"),
            ("Deep sleep", "sleep_deep_min"), ("Light sleep", "sleep_light_min"), ("REM sleep", "sleep_rem_min"),
            ("Awake in sleep", "sleep_awake_min"), ("Sleep score", "sleep_quality"),
            ("SpO2", "spo2"), ("Respiration", "respiration_avg"), ("Weight", "weight_kg"),
            ("Hydration", "water_l"), ("Stress (daily average)", "stress_avg"), ("Body Battery", "body_battery_max"),
            ("HRV (overnight)", "hrv_ms"), ("VO2 max", "vo2max"), ("Fitness age", "fitness_age"),
            ("Activities", "exercise_min")]


class GarminError(Exception):
    """A problem with a message that is fine to show to the user (it never contains the API key)."""


class Fatal(GarminError):
    """Nothing else will work this time, so a refresh stops instead of trying the remaining calls."""


class RateLimited(Fatal):
    """Garmin says we have asked too often. `retry_after` is the delay it asked for, in seconds, if it said."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class KeyRejected(Fatal):
    """The API key is missing, expired or deleted."""


class Unreachable(Fatal):
    """Garmin could not be reached (no internet, DNS, timeout)."""


# ---------------------------------------------------------------- HTTP (one small function so tests can replace it)
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry the Authorization header to another host."""

    def redirect_request(self, *a, **kw):
        return None


def _retry_after(headers) -> float | None:
    try:
        v = float(headers.get("Retry-After"))
    except (TypeError, ValueError, AttributeError):
        return None                                        # absent, or an HTTP-date we do not parse
    return min(max(v, 0.0), MAX_COOLDOWN)


def _http(method: str, url: str, headers: dict) -> tuple[int, str, float | None]:
    """One request. Returns (status, body, retry_after_seconds_or_None)."""
    if not url.startswith(BASE_URL + "/"):
        raise GarminError("Refusing to contact anything but Garmin's personal API.")
    req = urllib.request.Request(url, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=TIMEOUT) as r:
            return r.status, r.read().decode("utf-8", "replace"), None
    except urllib.error.HTTPError as e:                    # 3xx (unfollowed), 4xx, 5xx
        return e.code, e.read().decode("utf-8", "replace")[:500], _retry_after(e.headers)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise Unreachable(f"Could not reach Garmin ({type(e).__name__}). Check your internet connection.") from e


def _send(method: str, url: str, headers: dict) -> tuple[int, str, float | None]:
    """_http with a couple of patient retries for brief server errors and network blips (never for 429 or 4xx)."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            res = _http(method, url, headers)
            status, text, retry = res[0], res[1], (res[2] if len(res) > 2 else None)
        except Unreachable:
            if attempt == len(RETRY_DELAYS):
                raise
        else:
            if status not in RETRY_STATUSES or attempt == len(RETRY_DELAYS):
                return status, text, retry
        time.sleep(RETRY_DELAYS[attempt])
    raise AssertionError("unreachable")


def _too_many(retry_after) -> RateLimited:
    return RateLimited("Garmin is rate-limiting requests (too many requests). Wait a while and try again.",
                       retry_after)


# ---------------------------------------------------------------- key and access token
def jwt_expiry(token: str) -> float:
    """The `exp` claim of a JWT (seconds since 1970), read WITHOUT verifying the signature; 0 if unreadable."""
    try:
        part = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["exp"])
    except Exception:
        return 0.0


def save_key(key: str, path=None) -> None:
    """Save the personal API key in the database. No network call is made."""
    key = (key or "").strip()
    if not key or any(ch.isspace() for ch in key) or len(key) < 20:
        raise GarminError("That does not look like an API key. Paste the whole key exactly as Garmin showed it.")
    db.set_secret("garmin_api_key", key, path)
    db.delete_secret("garmin_access_token", path)          # a new key starts with a fresh token


def has_key(path=None) -> bool:
    return db.get_secret("garmin_api_key", path) is not None


def remove_key(path=None) -> None:
    for name in db.GARMIN_SECRETS:
        db.delete_secret(name, path)


# ---------------------------------------------------------------- cooldown after "too many requests"
def blocked_until(path=None, now: datetime | None = None) -> datetime | None:
    """When refreshing may resume, if Garmin recently told us to slow down; None if free to refresh."""
    raw = db.get_meta("garmin_blocked_until", None, path)
    try:
        until = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    return until if until > (now or datetime.now()) else None


def start_cooldown(seconds: float | None = None, path=None, now: datetime | None = None) -> datetime:
    secs = COOLDOWN if not seconds else min(max(float(seconds), 60.0), MAX_COOLDOWN)
    until = (now or datetime.now()) + timedelta(seconds=secs)
    db.set_meta("garmin_blocked_until", until.isoformat(timespec="seconds"), path)
    return until


def check_cooldown(path=None) -> None:
    """Refuse (before any network call) while Garmin's 'slow down' is still in force."""
    until = blocked_until(path)
    if until:
        raise RateLimited(f"Garmin asked us to slow down. Refresh is paused until {until:%H:%M}; "
                          "pressing it sooner would only make that longer.")


def access_token(path=None, force: bool = False, now: float | None = None) -> str:
    """A valid access token: the cached one if it has over an hour left, else a new one from the API key."""
    now = time.time() if now is None else now
    key = db.get_secret("garmin_api_key", path)
    if not key:
        raise KeyRejected("No Garmin API key is saved yet.")
    cached = db.get_secret("garmin_access_token", path)
    if cached and not force and jwt_expiry(cached) - now > REFRESH_WINDOW:
        return cached
    status, text, retry = _send("POST", BASE_URL + TOKEN_PATH,
                                {"Accept": "*/*", "Authorization": f"ApiKey {key}"})
    if status == 429:
        raise _too_many(retry)
    if status in (401, 403):
        raise KeyRejected("Garmin rejected the API key. It may have expired or been deleted: create a new key on "
                          "Garmin Connect and save it here.")
    token = text.strip().strip('"')
    if status != 200 or not token or token.startswith(("{", "<")):
        raise GarminError(f"Garmin did not return an access token (HTTP {status}).")
    db.set_secret("garmin_access_token", token, path)
    return token


class PersonalApi:
    """Read-only calls to the Personal API. `path` is the person's database (None = the signed-in person)."""

    def __init__(self, path=None):
        self.path = path

    def _get(self, endpoint: str, params: dict | None = None):
        url = BASE_URL + endpoint + ("?" + urllib.parse.urlencode(params) if params else "")
        for attempt in (1, 2):
            token = access_token(self.path, force=attempt == 2)
            status, text, retry = _send("GET", url, {"Accept": "application/json",
                                                     "Authorization": f"Bearer {token}"})
            if status == 401 and attempt == 1:
                continue                                   # token revoked or expired early: get a new one, once
            break
        if status == 429:
            raise _too_many(retry)
        if status in (401, 403):
            raise KeyRejected("Garmin rejected the request. The API key may have expired or been deleted.")
        if status == 204 or not text.strip():
            return None
        if not 200 <= status < 300:                        # 3xx too: redirects are never followed
            raise GarminError(f"Garmin returned HTTP {status} for {endpoint.split('/')[1]}.")
        try:
            return json.loads(text)
        except ValueError as e:
            raise GarminError(f"Garmin returned something that is not JSON for {endpoint.split('/')[1]}.") from e

    def daily_summaries(self, start: str, end: str):
        return self._get("/usersummary-service/v2/dailysummaries", {"startDate": start, "endDate": end})

    def sleep_summaries(self, start: str, end: str):
        return self._get("/sleep-service/sleep/dailySleepSummariesByDate", {"startDate": start, "endDate": end})

    def weight(self, start: str, end: str):
        return self._get(f"/weight-service/weight/range/{start}/{end}", {"includeAll": "true"})

    def steps_range(self, start: str, end: str):
        return self._get(f"/usersummary-service/stats/steps/daily/{start}/{end}")

    def hydration(self, start: str, end: str):
        return self._get(f"/usersummary-service/stats/hydration/daily/{start}/{end}")

    def stress_range(self, start: str, end: str):
        return self._get(f"/usersummary-service/stats/stress/daily/{start}/{end}")

    def hrv_range(self, start: str, end: str):
        return self._get(f"/hrv-service/hrv/daily/{start}/{end}")

    def body_battery(self, start: str, end: str):
        return self._get("/wellness-service/wellness/bodyBattery/reports/daily", {"startDate": start, "endDate": end})

    def vo2max(self, start: str, end: str):
        return self._get(f"/metrics-service/metrics/maxmet/daily/{start}/{end}")

    def heart_rate(self, day: str):
        return self._get("/wellness-service/wellness/dailyHeartRate", {"date": day})

    def sleep_day(self, day: str):
        return self._get("/sleep-service/sleep/dailySleep", {"date": day})

    def fitness_age(self, day: str):
        return self._get(f"/fitnessage-service/fitnessage/v2/{day}")

    def spo2(self, day: str):
        return self._get(f"/wellness-service/wellness/daily/spo2acclimation/{day}")

    def activities(self, start: str, end: str, offset: int = 0, limit: int = ACTIVITY_PAGE):
        return self._get("/activitylist-service/activities/search/activities",
                         {"start": offset, "limit": limit, "startDate": start, "endDate": end})


# ---------------------------------------------------------------- parsers (pure, tolerant of shape differences)
def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if v != v else v          # NaN


def _find(obj, *names, depth: int = 4):
    """First value for any of `names`, searching the record and then nested dicts, shallowest level first."""
    level = [obj]
    for _ in range(depth):
        nxt = []
        for o in level:
            if isinstance(o, dict):
                for n in names:
                    if o.get(n) is not None:
                        return o[n]
                nxt += [v for v in o.values() if isinstance(v, dict)]
        level = nxt
    return None


def _flat(obj, depth: int = 6) -> dict[str, object]:
    """Every number inside a record as {'movement.steps': 8421, ...} (lower-case dotted paths). Lists are skipped."""
    out: dict[str, object] = {}

    def walk(o, prefix, d):
        if d > depth or not isinstance(o, dict):
            return
        for k, v in o.items():
            path = f"{prefix}.{k}".lower() if prefix else str(k).lower()
            if isinstance(v, dict):
                walk(v, path, d + 1)
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                out[path] = v

    walk(obj, "", 0)
    return out


def _match_item(flat: dict, include: str, exclude: str = "", lo: float | None = None, hi: float | None = None):
    """(path, number) at the shallowest path matching `include` (a regex on the lower-case dotted path) and not
    `exclude`, within [lo, hi]; (None, None) if there is none."""
    inc, exc = re.compile(include), re.compile(exclude) if exclude else None
    best = None
    for path, v in flat.items():
        if not inc.search(path) or (exc and exc.search(path)):
            continue
        n = _num(v)
        if n is None or (lo is not None and n < lo) or (hi is not None and n > hi):
            continue
        key = (path.count("."), len(path))
        if best is None or key < best[0]:
            best = (key, path, n)
    return (None, None) if best is None else (best[1], best[2])


def _match(flat: dict, include: str, exclude: str = "", lo: float | None = None, hi: float | None = None):
    """The number at the shallowest path that matches `include` and not `exclude`, within [lo, hi]. This finds a
    value whatever the group it sits in (movement.steps, steps.total ...)."""
    return _match_item(flat, include, exclude, lo, hi)[1]


def _records(obj, *keys) -> list[dict]:
    """The list of per-day records inside a response: the list itself, or the list under a known key."""
    if isinstance(obj, list):
        return [r for r in obj if isinstance(r, dict)]
    if isinstance(obj, dict):
        for k in (*keys, "data", "dailySummaries", "individualStats", "dateWeightList", "activityList",
                  "hrvSummaries", "values", "sleepSummaries", "dailySleepSummaries"):
            if isinstance(obj.get(k), list):
                return [r for r in obj[k] if isinstance(r, dict)]
        if any(k in obj for k in ("calendarDate", "date", "dailySleepDTO", "hrvSummary")):
            return [obj]
    return []


def _day(rec) -> str | None:
    for name in ("calendarDate", "date", "summaryDate"):
        v = _find(rec, name)
        if v is not None and len(str(v)) >= 10 and str(v)[4] == "-":
            return str(v)[:10]
    return None


def _clock(v) -> str | None:
    """'...Local' timestamps are epoch milliseconds of the local wall-clock time stored as if it were UTC;
    some responses use an ISO string instead."""
    if v is None:
        return None
    n = _num(v)
    if n is not None:
        return datetime.fromtimestamp(n / 1000, tz=timezone.utc).strftime("%H:%M")
    s = str(v)
    return s[11:16] if len(s) >= 16 and s[13] == ":" else None


def describe(obj, prefix: str = "", out: list | None = None, limit: int = 60, depth: int = 0) -> list[str]:
    """The structure of a response as 'path: type' lines. Names and types ONLY - never a value."""
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if depth > 6:
        out.append(f"{prefix}: ...")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            describe(v, f"{prefix}.{k}" if prefix else str(k), out, limit, depth + 1)
    elif isinstance(obj, list):
        if obj:
            describe(obj[0], prefix + "[]", out, limit, depth + 1)
        else:
            out.append(f"{prefix}[]: empty")
    else:
        out.append(f"{prefix}: {type(obj).__name__}")
    return out


def shape_hint(obj) -> str:
    """The layout of the first record as 'path: type' names (never values), for 'I got data I could not read' notes."""
    recs = _records(obj)
    first = recs[0] if recs else obj
    return "; ".join(describe(first, limit=45)) if isinstance(first, (dict, list)) else ""


def _per_day(obj, make, *keys) -> dict[str, dict]:
    out = {}
    for r in _records(obj, *keys):
        day = _day(r)
        if day:
            out[day] = make(r)
    return out


_GOAL = r"goal|target|avg|average|min|max|length|pace|last|week"


def parse_daily_summaries(obj) -> dict[str, dict]:
    """Garmin groups the day: movement{...}, calories{...}, heartRate{...}, intensityMinutes{...}, stress{...}.
    Fields are found by path (movement.steps, steps.total, totalSteps ...), so the exact layout matters little."""
    def make(r):
        f = _flat(r)
        dist = _match(f, r"(^|\.)(total)?distance(inmeters|meters|m|km)?(\.(total|value))?$", r"goal|stride|step|avg|average")
        return {
            "steps": _match(f, r"(^|\.)(total)?(steps|stepcount)(count|total)?$|steps\.(total|value|count|sum)$", _GOAL + r"|floor|distance", 0, 200000),
            "distance_km": None if dist is None else round(dist / 1000 if dist > 400 else dist, 2),
            "floors": _match(f, r"floors?(climbed|ascended)?(\.(total|value))?$", r"goal|descend|avg|average", 0, 500),
            "calories_total": _match(f, r"calories\.(total|burned|kilocalories|totalkilocalories)$|(^|\.)totalkilocalories$|(^|\.)caloriestotal$", r"goal|bmr|active|consumed|remaining"),
            "calories_active": _match(f, r"calories\.active(kilocalories)?$|(^|\.)activekilocalories$|(^|\.)caloriesactive$", r"goal|bmr"),
            "intensity_moderate_min": _match(f, r"moderate(intensity)?(minutes)?$", r"goal|week|vigorous"),
            "intensity_vigorous_min": _match(f, r"vigorous(intensity)?(minutes)?$", r"goal|week|moderate"),
            "resting_hr": _match(f, r"resting", r"min|max|avg|average|7day|sevenday|lastseven|weekly|week", 25, 150),
            "hr_avg": _match(f, r"heartrate\.(avg|average|averageheartrate|averagehr|mean)$|(^|\.)averageheartrate$", "resting", 25, 220),
            "hr_max": _match(f, r"heartrate\.(max|maximum|maxheartrate|highest)$|(^|\.)maxheartrate$", "resting|zone", 25, 260),
            "hr_min": _match(f, r"heartrate\.(min|minimum|minheartrate|lowest)$|(^|\.)minheartrate$", "resting|zone", 20, 220),
            "stress_avg": _match(f, r"stress\.(avg|average|overall|averagestresslevel|avgstresslevel|overallstresslevel|stresslevel)$|(^|\.)(average|overall)stresslevel$", "rest|duration|percent", 0, 100),
            "stress_max": _match(f, r"stress\.(max|maximum|maxstresslevel|highest)$|(^|\.)maxstresslevel$", "rest|duration|percent", 0, 100)}
    return _per_day(obj, make)


def parse_steps_range(obj) -> dict[str, dict]:
    return _per_day(obj, lambda r: {"steps": _num(_find(r, "totalSteps", "steps", "value"))})


def parse_hydration(obj) -> dict[str, dict]:
    def make(r):
        v = _num(_find(r, "valueInML", "intakeInML", "hydrationIntakeInML", "totalIntakeInML", "value"))
        return {"water_l": None if v is None else round(v / 1000 if v > 30 else v, 2)}   # Garmin sends millilitres
    return _per_day(obj, make)


def parse_stress_range(obj) -> dict[str, dict]:
    return _per_day(obj, lambda r: {"stress_avg": _num(_find(
        r, "overallStressLevel", "avgStressLevel", "averageStressLevel", "stressLevel", "value"))})


def parse_hrv_range(obj) -> dict[str, dict]:
    return _per_day(obj, lambda r: {"hrv_ms": _num(_find(
        r, "lastNightAvg", "lastNightAverage", "avgOvernightHrv", "overnightAvg", "weeklyAvg"))}, "hrvSummaries")


def parse_fitness_age(obj) -> dict:
    return {"fitness_age": _num(_find(obj, "fitnessAge", "fitness_age"))}


def parse_heart_rate(obj) -> tuple[dict, list]:
    """(day values, [(local_ms, bpm), ...]) from one day's heart-rate record."""
    if not isinstance(obj, dict):
        return {}, []
    offset = 0.0
    loc, gmt = _num(_find(obj, "startTimestampLocal")), _num(_find(obj, "startTimestampGMT"))
    if loc is not None and gmt is not None:
        offset = loc - gmt                                   # shift GMT stamps onto the local wall clock
    series = []
    for pair in _find(obj, "heartRateValues") or []:
        if isinstance(pair, (list, tuple)) and len(pair) >= 2 and _num(pair[0]) is not None and _num(pair[1]):
            series.append((int(_num(pair[0]) + offset), _num(pair[1])))
    bpm = [b for _, b in series]
    vals = {"resting_hr": _num(_find(obj, "restingHeartRate", "restingHeartRateValue")),
            "hr_max": _num(_find(obj, "maxHeartRate")) or (max(bpm) if bpm else None),
            "hr_min": _num(_find(obj, "minHeartRate")) or (min(bpm) if bpm else None),
            "hr_avg": round(sum(bpm) / len(bpm)) if bpm else None}
    return vals, series


def sleep_quality_from_score(score) -> int | None:
    s = _num(score)
    if s is None:
        return None
    return 5 if s >= 90 else 4 if s >= 80 else 3 if s >= 60 else 2 if s >= 40 else 1


_STAGES = ("deep", "light", "rem", "awake")
_STAGE_UNIT = r"(sleep|time|duration|seconds|minutes|inseconds|inminutes|millis|ms|total|value)*"
_NOT_A_DURATION = r"percent|pct|avg|average|score|goal|quality|baseline|feedback|insight|count|segments"
_SLEEP_TOTAL = ("sleepTimeSeconds", "sleepDurationInSeconds", "durationInSeconds", "totalSleepSeconds",
                "totalSleepTimeInSeconds", "sleepTimeInSeconds", "totalSleepDuration", "totalSleepTime", "sleepDuration")
_START_LOCAL = ("sleepStartTimestampLocal", "sleepStartLocal", "startTimeLocal", "sleepStartTimeLocal", "bedtimeLocal")
_START_GMT = ("sleepStartTimestampGMT", "sleepStartGMT", "startTimeGMT", "sleepStartTime", "sleepStart", "bedTime")
_END_LOCAL = ("sleepEndTimestampLocal", "sleepEndLocal", "endTimeLocal", "sleepEndTimeLocal", "wakeTimeLocal")
_END_GMT = ("sleepEndTimestampGMT", "sleepEndGMT", "endTimeGMT", "sleepEndTime", "sleepEnd", "wakeTime")


def _minutes(path: str, v: float) -> int:
    """A sleep duration as whole minutes, whatever unit the field name says (seconds unless it says minutes / ms)."""
    if "minute" in path:
        return round(v)
    if "milli" in path or path.endswith("ms"):
        return round(v / 60000)
    return round(v / 60)


def _stage_minutes(f: dict, word: str) -> int | None:
    """Minutes in a sleep stage: deepSleepSeconds, deepSleepDuration, sleepLevels.deep.seconds, stages.deep.minutes ..."""
    inc = rf"(^|\.|sleep|levels|stages){word}{_STAGE_UNIT}(\.(seconds|minutes|duration|total|value|time))?$"
    path, v = _match_item(f, inc, _NOT_A_DURATION, 0)
    return None if path is None else _minutes(path, v)


def _sleep_time(r, local_names, gmt_names) -> tuple[float | str | None, bool]:
    """(raw timestamp, was_gmt): local-clock fields are preferred; GMT ones are converted to this computer's clock."""
    for names, gmt in ((local_names, False), (gmt_names, True)):
        for n in names:
            v = _find(r, n)
            if v is not None:
                return v, gmt
    return None, False


def _clock_of(v, gmt: bool) -> str | None:
    n = _num(v)
    if n is not None and gmt:
        return datetime.fromtimestamp(n / 1000).strftime("%H:%M")
    return _clock(v)


def _sleep_seconds(r, stages_min: dict, start, end) -> float | None:
    """Sleep time in seconds: a total field if there is one, else deep+light+REM, else the gap between the times."""
    secs = _num(_find(r, *_SLEEP_TOTAL))
    if secs and secs > 86400 * 2:                              # milliseconds
        secs /= 1000
    if secs and secs > 0:
        return secs
    parts = [stages_min.get(k) for k in ("deep", "light", "rem")]
    if any(p for p in parts):
        return sum(p or 0 for p in parts) * 60
    a, b = _num(start), _num(end)
    if a is not None and b is not None and b > a:
        return (b - a) / 1000 - (stages_min.get("awake") or 0) * 60
    return None


def _sleep_extras(r) -> tuple[dict, dict]:
    """(daily-log fields for the stages and respiration, minutes per stage keyed by 'deep'/'light'/'rem'/'awake')."""
    f = _flat(r)
    mins = {w: _stage_minutes(f, w) for w in _STAGES}
    return ({"sleep_deep_min": mins["deep"], "sleep_light_min": mins["light"], "sleep_rem_min": mins["rem"],
             "sleep_awake_min": mins["awake"],
             "respiration_avg": _match(f, r"(average|avg)respiration(value|rate)?$", "", 4, 60)}, mins)


def parse_sleep_summaries(obj) -> dict[str, dict]:
    """One record per night (keyed by the morning it ended). Each part is found on its own, so a missing duration
    field no longer throws away the stages, the times or the score."""
    out = {}
    for r in _records(obj):
        day = _day(r)
        if not day:
            continue
        extras, stages = _sleep_extras(r)
        s_raw, s_gmt = _sleep_time(r, _START_LOCAL, _START_GMT)
        e_raw, e_gmt = _sleep_time(r, _END_LOCAL, _END_GMT)
        secs = _sleep_seconds(r, stages, s_raw, e_raw)
        score = _find(r, "overallScore", "sleepScore", "overallSleepScore", "score")
        if isinstance(score, dict):
            score = score.get("value")
        if score is None:
            scores = _find(r, "sleepScores") or {}
            score = ((scores.get("overall") or {}).get("value")) if isinstance(scores, dict) else None
        rec = {"sleep_hours": round(secs / 3600, 2) if secs and secs > 0 else None,
               "bedtime": _clock_of(s_raw, s_gmt), "wake_time": _clock_of(e_raw, e_gmt),
               "sleep_quality": sleep_quality_from_score(score),
               "spo2": _num(_find(r, "averageSpO2", "avgSpO2", "averageSpo2")), **extras}
        if any(v is not None for v in rec.values()):
            out[day] = rec
    return out


def parse_body_battery(obj) -> dict[str, dict]:
    """High and low Body Battery of the day, from the day's readings [[time, level], ...] or from high/low fields."""
    out = {}
    for r in _records(obj, "bodyBattery"):
        day = _day(r)
        if not day:
            continue
        levels = []
        for row in _find(r, "bodyBatteryValuesArray", "bodyBatteryValues") or []:
            if isinstance(row, (list, tuple)) and row:
                v = _num(row[-1] if len(row) == 2 else (row[2] if len(row) > 2 else None))
                if v is not None and 0 <= v <= 100:
                    levels.append(v)
        f = _flat(r)
        hi = max(levels) if levels else _match(f, r"(highest|high|max)(bodybattery)?(level)?$", "", 0, 100)
        lo = min(levels) if levels else _match(f, r"(lowest|low|min)(bodybattery)?(level)?$", "", 0, 100)
        out[day] = {"body_battery_max": hi, "body_battery_min": lo}
    return out


def parse_vo2max(obj) -> dict[str, dict]:
    return _per_day(obj, lambda r: {"vo2max": _match(
        _flat(r), r"vo2max(precise)?value$|(^|\.)vo2max(precise)?$|(^|\.)maxmet$", "", 10, 100)})


def parse_spo2(obj) -> dict:
    return {"spo2": _num(_find(obj, "averageSpO2", "avgSpO2", "averageSpo2"))}


def parse_weight(obj) -> dict[str, dict]:
    """{'2026-11-10': {'weight_kg', 'body_fat_pct', 'muscle_mass_kg'}}. Garmin sends weight in grams."""
    out = {}
    flat = []
    for r in _records(obj, "dailyWeightSummaries"):          # some shapes nest the weigh-ins under 'allWeightMetrics'
        flat += [x for x in r.get("allWeightMetrics", []) if isinstance(x, dict)] or [r]
    for r in sorted(flat, key=lambda e: _num(e.get("date", e.get("timestampGMT"))) or 0):
        day = _day(r)
        w = _num(r.get("weight"))
        if not day or not w:
            continue
        m = _num(r.get("muscleMass"))
        out[day] = {"weight_kg": round(w / 1000 if w > 400 else w, 1),    # later weigh-in of the day wins
                    "body_fat_pct": _num(r.get("bodyFat")),
                    "muscle_mass_kg": None if not m else round(m / 1000 if m > 200 else m, 1)}
    return out


def parse_activities(obj) -> dict[str, dict]:
    """Group recorded activities by day: 'Running 35 min, Walking 20 min' and the total minutes."""
    by_day: dict[str, list] = {}
    for a in _records(obj, "activityList", "activities"):
        day = str(a.get("startTimeLocal") or "")[:10]
        secs = _num(a.get("duration"))
        if len(day) != 10 or not secs:
            continue
        kind = (a.get("activityType") or {}).get("typeKey") or a.get("activityName") or "activity"
        by_day.setdefault(day, []).append((str(kind).replace("_", " ").capitalize(), round(secs / 60)))
    return {d: {"exercise_type": ", ".join(f"{k} {m} min" for k, m in acts),
                "exercise_min": sum(m for _, m in acts)} for d, acts in by_day.items()}


def sanitize(vals: dict) -> dict:
    """Drop anything the daily log would not accept (Garmin uses 0 / -1 for 'no data')."""
    out = {}
    for k, v in vals.items():
        if v is None:
            continue
        spec = db.NUMERIC_FIELDS.get(k)
        if spec:
            v = _num(v)
            if v is None or v < spec[2] or v > spec[3]:
                continue
            if k in ("steps", "sleep_hours", "hr_avg", "hr_max", "hr_min", "hrv_ms", "fitness_age", "vo2max",
                     "calories_total", "respiration_avg", "sleep_deep_min") and v <= 0:
                continue
            v = int(round(v)) if spec[5] == "int" else v
        out[k] = v
    if not out.get("sleep_hours") and not any(out.get(k) for k in ("sleep_deep_min", "sleep_light_min", "sleep_rem_min")):
        out.pop("bedtime", None)                   # times are meaningless without any sign of a sleep
        out.pop("wake_time", None)
    return out


# ---------------------------------------------------------------- fetching (only ever called from the Refresh button)
def _chunks(start: date, end: date, size: int = CHUNK_DAYS):
    cur = start
    while cur <= end:
        stop = min(cur + timedelta(days=size - 1), end)
        yield cur.isoformat(), stop.isoformat()
        cur = stop + timedelta(days=1)


# (name on the report, PersonalApi method, parser function name). Each is asked once per 4-week block.
RANGE_ENDPOINTS = [
    ("Daily summaries", "daily_summaries", "parse_daily_summaries"),
    ("Steps list", "steps_range", "parse_steps_range"),
    ("Sleep", "sleep_summaries", "parse_sleep_summaries"),
    ("Weight", "weight", "parse_weight"),
    ("Hydration", "hydration", "parse_hydration"),
    ("Stress", "stress_range", "parse_stress_range"),
    ("HRV", "hrv_range", "parse_hrv_range"),
    ("Body Battery", "body_battery", "parse_body_battery"),
    ("VO2 max", "vo2max", "parse_vo2max"),
]


REQUESTS_PER_BLOCK = len(RANGE_ENDPOINTS) + 1     # one call per range endpoint, plus one page of activities

# parts of a record worth warning about when the rest of it was understood: {endpoint: [(field, what), ...]}
EXPECTED = {"Sleep": [("sleep_hours", "sleep duration"), ("sleep_deep_min", "deep sleep"),
                      ("sleep_rem_min", "REM sleep"), ("wake_time", "wake-up time"), ("bedtime", "bedtime"),
                      ("sleep_quality", "sleep score")]}


class Fetcher:
    """Reads Garmin one 4-week block at a time. A Fatal error (rate limit, rejected key, no connection) sets
    `stopped`; after that no further request is made, and everything already read is still usable."""

    def __init__(self, client, today: date | None = None, pause: float | None = None):
        self.client, self.today = client, today or date.today()
        self.pause = DAY_PAUSE if pause is None else pause
        self.failures: Counter = Counter()
        self.shapes: dict[str, list] = {}
        self.stopped: Fatal | None = None
        self.intraday: dict[str, dict] = {}

    def attempt(self, name, fn, *args):
        if self.stopped:
            return None                                        # no more network calls once Garmin said stop
        try:
            raw = fn(*args)
        except Fatal as e:
            self.stopped = e
            return None
        except GarminError as e:
            self.failures[(name, str(e))] += 1
            return None
        except Exception as e:                                 # a bug or an odd reply must not lose the run
            self.failures[(name, f"unexpected {type(e).__name__}")] += 1
            return None
        if raw not in (None, [], {}) and name not in self.shapes:
            self.shapes[name] = describe(raw)                  # names and types only
        return raw

    def parse(self, name, parser, raw):
        try:
            return parser(raw)
        except Exception as e:                                 # one metric's parser failing keeps the others
            self.failures[(name, f"could not read the reply ({type(e).__name__})")] += 1
            return {}

    def chunk(self, a: date, b: date) -> dict[str, dict]:
        """Everything the range endpoints give for [a, b]: {'YYYY-MM-DD': {field: value}} for every day in it."""
        by_name: dict[str, dict] = {}
        for name, method, parser_name in RANGE_ENDPOINTS:
            raw = self.attempt(name, getattr(self.client, method), a.isoformat(), b.isoformat())
            got = self.parse(name, globals()[parser_name], raw)
            useful = any(v is not None for rec in got.values() for v in rec.values())
            if raw and not useful and _records(raw):
                self.failures[(name, f"data came back but no known fields. Garmin sent: {shape_hint(raw)}")] += 1
            elif raw and name in EXPECTED and _records(raw):   # some parts found, others not: say which
                for fld, what in EXPECTED[name]:
                    if not any(rec.get(fld) is not None for rec in got.values()):
                        self.failures[(name, f"{len(_records(raw))} records came back but no {what} was found in "
                                             f"them. Garmin sent: {shape_hint(raw)}")] += 1
            by_name[name] = got
        acts: dict = {}
        offset = 0
        while offset < 10 * ACTIVITY_PAGE:                     # at most 10 pages
            raw = self.attempt("Activities", self.client.activities, a.isoformat(), b.isoformat(), offset)
            page = _records(raw, "activityList", "activities")
            for day, v in self.parse("Activities", parse_activities, page).items():
                if day in acts:                                # a page boundary split a day: combine
                    acts[day] = {"exercise_type": acts[day]["exercise_type"] + ", " + v["exercise_type"],
                                 "exercise_min": acts[day]["exercise_min"] + v["exercise_min"]}
                else:
                    acts[day] = v
            if len(page) < ACTIVITY_PAGE:
                break
            offset += ACTIVITY_PAGE
        by_name["Activities"] = acts
        order = ["Steps list", "Daily summaries", "Sleep", "Weight", "Hydration", "Stress", "HRV", "Body Battery",
                 "VO2 max", "Activities"]
        days: dict[str, dict] = {}                              # later sources win; the steps list ranks below the summaries
        for i in range((b - a).days + 1):
            iso = (a + timedelta(days=i)).isoformat()
            vals: dict = {}
            for n in order:
                vals.update({k: v for k, v in by_name[n].get(iso, {}).items() if v is not None})
            days[iso] = vals
        return days

    def per_day(self, days: dict[str, dict]) -> None:
        """Calls that are per day, for recent days only: the heart-rate curve, and fallbacks for sleep score / SpO2."""
        for iso in sorted(days):
            if self.stopped:
                return
            vals, age = days[iso], (self.today - date.fromisoformat(iso)).days
            if 0 <= age < PER_DAY_LIMIT:
                raw = self.attempt("Heart rate", self.client.heart_rate, iso)
                hv, series = self.parse("Heart rate", parse_heart_rate, raw) or ({}, [])
                for k, v in hv.items():
                    if v is not None:
                        vals.setdefault(k, v)
                if series:
                    self.intraday[iso] = {"heart_rate": series}
                self._pause(raw)
            if 0 <= age < SPO2_DAYS:
                if any(k not in vals for k in ("sleep_hours", "sleep_quality", "sleep_deep_min")):   # ask for the day's record
                    raw = self.attempt("Sleep (day)", self.client.sleep_day, iso)
                    for k, v in self.parse("Sleep (day)", parse_sleep_summaries, raw).get(iso, {}).items():
                        if v is not None:
                            vals.setdefault(k, v)
                    self._pause(raw)
                if "spo2" not in vals:
                    raw = self.attempt("SpO2", self.client.spo2, iso)
                    for k, v in self.parse("SpO2", parse_spo2, raw).items():
                        if v is not None:
                            vals.setdefault(k, v)
                    self._pause(raw)

    def fitness_age(self, day: date) -> int | None:
        raw = self.attempt("Fitness age", self.client.fitness_age, day.isoformat())
        return (self.parse("Fitness age", parse_fitness_age, raw) or {}).get("fitness_age")

    def _pause(self, raw) -> None:
        if self.pause and raw is not None:
            time.sleep(self.pause)

    def notes(self, total_days: int = 0) -> list[str]:
        out = dict(self.failures)
        if total_days > PER_DAY_LIMIT:
            out[("Heart rate", f"the day curve is fetched for the last {PER_DAY_LIMIT} days only")] = 1
        return [f"{name}: {why}" + (f" ({n}x)" if n > 1 else "") for (name, why), n in out.items()]


def fetch_range(client, start: date, end: date, progress=None, pause: float | None = None, today: date | None = None):
    """Read [start, end] from Garmin without storing anything (the tests, and simple callers, use this).

    Returns (days, notes, extra): days = {'YYYY-MM-DD': {field: value}}; notes = what was unavailable;
    extra = {'intraday': {day: {'heart_rate': [(ms, bpm)]}}, 'shapes': {endpoint: ['path: type', ...]},
             'stopped': the Fatal error (rate limit, rejected key, no connection) that ended it early, or None}.
    A Fatal error stops further network calls but everything read before it is still returned."""
    f = Fetcher(client, today, pause)
    days: dict[str, dict] = {}
    blocks = list(_chunks(start, end))
    for i, (a, b) in enumerate(blocks):
        days.update(f.chunk(date.fromisoformat(a), date.fromisoformat(b)))
        if progress:
            progress(i + 1, len(blocks), b)
    f.per_day(days)
    fa = f.fitness_age(end)
    if fa is not None:
        days[end.isoformat()]["fitness_age"] = fa
    days = {k: sanitize(v) for k, v in days.items()}
    return days, f.notes((end - start).days + 1), {"intraday": f.intraday, "shapes": f.shapes, "stopped": f.stopped}


# ---------------------------------------------------------------- date windows
def window(days: int | None, last_day: str | None, today: date | None = None) -> tuple[date, date]:
    """The date range to fetch. days=None means 'since the last refresh' (re-reading the last two days, which were partial)."""
    today = today or date.today()
    if days is None:
        try:
            start = datetime.strptime(last_day, "%Y-%m-%d").date() - timedelta(days=1)
        except (TypeError, ValueError):
            start = today - timedelta(days=DEFAULT_DAYS - 1)
    else:
        start = today - timedelta(days=days - 1)
    return max(start, today - timedelta(days=MAX_DAYS - 1)), today


def last_refresh_day(path=None) -> date | None:
    """The day the last complete refresh read up to. That is the marker a finished refresh saves; if there is none
    (the refresh was cut short, or predates the marker), the newest day that already holds Garmin data."""
    for raw in (db.get_meta("garmin_last_day", None, path), db.garmin_latest_day(path)):
        try:
            return datetime.strptime(raw, "%Y-%m-%d").date()
        except (TypeError, ValueError):
            continue
    return None


def incremental_window(path=None, today: date | None = None) -> tuple[date, date, date | None, bool]:
    """What a plain Refresh reads: only what is new since the last refresh.

    Returns (start, end, last_refresh_day, capped). The last day or two before the previous refresh are read again
    because they were still filling up (steps, sleep). With no previous refresh it reads the last week. `capped` is
    True when the gap is longer than MAX_DAYS and the oldest part of it is left for 'Fetch a specific range'."""
    today = today or date.today()
    last = last_refresh_day(path)
    start, end = window(None, last.isoformat() if last else None, today)
    capped = bool(last) and (last - timedelta(days=1)) < start
    return start, end, last, capped


def history_floor(dob: str | None) -> date:
    """The earliest day worth asking for: your date of birth, but never before Garmin Connect existed."""
    try:
        return max(datetime.strptime(dob, "%Y-%m-%d").date(), HISTORY_START)
    except (TypeError, ValueError):
        return HISTORY_START


def earlier_window(oldest_day: str | None, years: int, floor: date, today: date | None = None):
    """The next `years` years BEFORE the oldest day already fetched (or before today if none), or None at the floor."""
    today = today or date.today()
    try:
        end = datetime.strptime(oldest_day, "%Y-%m-%d").date() - timedelta(days=1)
    except (TypeError, ValueError):
        end = today
    if end < floor:
        return None
    return max(floor, end - timedelta(days=365 * max(1, int(years)) - 1)), end


def estimate_requests(start: date, end: date, today: date | None = None) -> tuple[int, int]:
    """(4-week blocks, rough number of requests) a refresh of [start, end] will make: for the cost warning."""
    today = today or date.today()
    blocks = len(list(_chunks(start, end)))
    first_recent = max(start, today - timedelta(days=PER_DAY_LIMIT - 1))
    recent = max(0, (min(end, today) - first_recent).days + 1)           # days that also get per-day calls
    return blocks, blocks * REQUESTS_PER_BLOCK + recent * 2 + 1


# ---------------------------------------------------------------- fetch AND store, block by block
def run_sync(client, start: date, end: date, overwrite_manual: bool = False, progress=None,
             pause: float | None = None, path=None, today: date | None = None,
             stop_after_empty_days: int | None = None) -> dict:
    """Fetch and store, newest 4-week block first, saving each block as soon as it is read. So a rate limit (or a
    closed browser) loses at most the block in progress, and years of history can be fetched safely.

    Returns what the screen shows: rows per day, counts, notes, per-metric coverage, field shapes, and 'stopped'
    (a message) when Garmin cut the run short. Raises RateLimited / KeyRejected / Unreachable only when nothing at all
    could be read. stop_after_empty_days ends an 'earlier history' run after that many days with no data at all."""
    check_cooldown(path)                                       # still told to slow down: no network call at all
    previous_day = last_refresh_day(path)                      # read BEFORE saving anything new
    f = Fetcher(client, today, pause)
    pause = f.pause
    blocks = list(_chunks(start, end))[::-1]
    all_days: dict[str, dict] = {}
    rows, written, kept, curves, done_blocks, empty_run, hit_empty_end = [], 0, 0, 0, 0, 0, None
    for i, (a, b) in enumerate(blocks):
        if f.stopped:
            break
        da, db_ = date.fromisoformat(a), date.fromisoformat(b)
        days = f.chunk(da, db_)
        f.per_day(days)
        days = {k: sanitize(v) for k, v in days.items()}
        if f.stopped and not any(days.values()):
            break                                              # the block in progress yielded nothing: do not mark it done
        for iso, vals in sorted(days.items()):
            done = db.save_garmin_day(iso, vals, overwrite_manual, path)
            written += len(done)
            kept += len(vals) - len(done)
            rows.append({"Date": iso, **{k: vals.get(k) for k in ("steps", "sleep_hours", "resting_hr", "weight_kg",
                                                                     "spo2", "exercise_min", "calories_total")},
                         "Saved": len(done)})
        for iso, series in f.intraday.items():
            for metric, points in series.items():
                curves += bool(db.save_intraday(iso, metric, points, path))
        f.intraday = {}
        all_days.update(days)
        if not f.stopped:                                      # a fully read block: remember how far back we are
            done_blocks += 1
            oldest = db.get_meta("garmin_oldest_day", None, path)
            if not oldest or a < oldest:
                db.set_meta("garmin_oldest_day", a, path)
        empty_run = empty_run + (db_ - da).days + 1 if not any(days.values()) else 0
        if progress:
            progress(i + 1, len(blocks), f"{a} to {b}")
        if stop_after_empty_days and empty_run >= stop_after_empty_days:
            hit_empty_end = a
            break
        if pause and i < len(blocks) - 1 and not f.stopped:
            time.sleep(min(pause, CHUNK_PAUSE))

    fa = None if f.stopped else f.fitness_age(end)
    clean_age = sanitize({"fitness_age": fa}) if fa is not None else {}
    if clean_age:
        written += len(db.save_garmin_day(end.isoformat(), clean_age, overwrite_manual, path))
        all_days.setdefault(end.isoformat(), {}).update(clean_age)

    stopped = f.stopped
    if isinstance(stopped, RateLimited):
        start_cooldown(stopped.retry_after, path)
    if stopped and not any(all_days.values()) and not curves:
        raise stopped
    db.set_meta("garmin_last_sync", datetime.now().isoformat(timespec="seconds"), path)
    reaches_now = end >= (today or date.today()) - timedelta(days=1)
    no_gap = previous_day is None or start <= previous_day + timedelta(days=1)
    if not stopped and reaches_now and no_gap:                 # only a complete, gap-free run moves the marker
        db.set_meta("garmin_last_day", end.isoformat(), path)  # (a cut-short run, or one that skips days, retries them)
    n = len(all_days)
    coverage = [{"Metric": label, "Days with data": sum(1 for v in all_days.values() if v.get(fld) is not None), "Of": n}
                for label, fld in COVERAGE]
    coverage.insert(next(i for i, r in enumerate(coverage) if r["Metric"].startswith("Sleep")),
                    {"Metric": "Heart rate curve (whole day)", "Days with data": curves, "Of": n})
    notes = f.notes((end - start).days + 1)
    if hit_empty_end:
        notes.insert(0, f"No Garmin data found for {stop_after_empty_days} days in a row before {hit_empty_end}, so the "
                        "search stopped there. Earlier years are almost certainly empty.")
    if stopped:
        until = blocked_until(path)
        notes.insert(0, f"Stopped early: {stopped} Everything read before that was saved ({done_blocks} of "
                        f"{len(blocks)} blocks)" + (f"; refreshing is paused until {until:%H:%M}." if until else "."))
    elif not any(all_days.values()):
        notes.append("Garmin returned no usable data for these days. Has the watch synced to the Garmin Connect app?")
    return {"rows": sorted(rows, key=lambda r: r["Date"]), "written": written, "kept": kept, "notes": notes,
            "coverage": coverage, "shapes": f.shapes, "stopped": str(stopped) if stopped else None,
            "blocks": (done_blocks, len(blocks)), "empty_end": hit_empty_end}
