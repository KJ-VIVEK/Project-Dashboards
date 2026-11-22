# 🩺 Health Tracker

> A private, local health diary for one or more people: a daily personal log plus lab results, with a summary file you can hand to a doctor or to Claude.

Built with Streamlit and SQLite. Your data stays in this project's `data/` folder and is never committed to git. The app makes no network calls, except when you press Refresh in the optional Garmin sync for one personal account.

---

## 🚀 Quick start

The virtual environment is shared by all dashboards and lives at the repo root (see the [root README](../README.md)).

```bash
# once, from Dashboards/
python -m venv .venv && .venv/bin/pip install -r requirements.txt

# then, from Dashboards/HealthTracker/  (Streamlit reads .streamlit/config.toml from here)
../.venv/bin/streamlit run app.py                 # opens at http://localhost:8504

../.venv/bin/python seed.py                       # optional: a FAKE user "Demo" in demo_data/ to try the app
HEALTH_DATA_DIR=demo_data ../.venv/bin/streamlit run app.py
../.venv/bin/python -m pytest -q                  # run the tests
```

## 👤 People and privacy

Like the Expense Tracker, every person gets **their own database file**, named by a SHA-256 of their name:
`data/<first 12 hex of sha256(lower-cased name)>.db` (for example `Asha Rao` becomes `data/fb7ca51d5c93.db`). Nothing is shared between people.

- Pick who you are in the sidebar, or add a person (name, and an optional **PIN**).
- A PIN is stored only as a salted PBKDF2-SHA256 hash. It stops someone using the app; it does not encrypt the file, so use disk encryption for that.
- Change or remove a PIN, or delete a person (a last backup is kept), under **Setup**.
- Switching person clears any half-typed forms, so nothing leaks from one person's screen to the next.
- **Upgrading from the single-user version?** Your old `data/health.db` is not lost. When you add your first person, leave **"Move my earlier single-user data into this person"** ticked and it becomes theirs.

## 📄 Pages

The sidebar has the person picker, the pages, and a note on whether today is logged.

| Page | What it is for |
|---|---|
| **Overview** | A "getting started" checklist, quick buttons, **metric cards with sparklines** (weight, BMI, BP, heart rate, sleep, water), **30-day charts**, and a **lab range plot** showing every latest result against its reference range |
| **Daily log** | One form per day, split into tabs. Saved into the database, then the form empties |
| **Weekly review** | This week against last, **goals and streaks** (with a 12-week calendar), sleep rhythm and sleep debt, dry days for alcohol, tobacco and sugary drinks, and a one-minute reflection |
| **Energy** | One-tap energy check-ins, your energy curve through the day and its dip, what your energy moves with, caffeine timing against your sleep, and suggestions built from **your own numbers**, each with a 14-day experiment |
| **Insights** | Your personal normal and an early warning, what affects what, best days against tougher ones, labs against habits, and your 14-day experiments |
| **Lab results** | Add a report, see every report side by side, and manage parameters and reference ranges |
| **Trends** | Charts of any metric over 30 days to all time, **sleep stages, intensity minutes, stress and Body Battery, heart rate, calories, HRV and VO₂ max**, the **heart rate through any day**, and each lab parameter against its range band |
| **Care** | A preventive-care calendar: check-ups and lab tests, when each was last done and is next due |
| **Summary & export** | Choose what to include, then generate a PDF (for doctors) and a Markdown file (for Claude or notes) |
| **Garmin** | *Only for the one personal account that has it switched on.* Save your Garmin personal API key and press Refresh to import steps, sleep, resting heart rate, SpO₂, weight and activities |
| **Setup** | Height and date of birth (Day / Month / Year dropdowns, years 1966 to 2100), Garmin on/off, supplements and medicines, PIN lock, CSV and database downloads (the database copy is built only when you click), backups, delete a person |

## 📈 Plots first

Numbers are shown as pictures wherever there is something to draw, and the table is one click away ("as a table" expanders):

- **Overview:** sparkline cards, 30-day mini charts, and a plot of each lab result against its range.
- **Daily log:** your last 30 days as charts (weight, blood pressure, sleep, water, steps, exercise).
- **Lab results > History:** one small chart per parameter, with its reference range as a band that follows range changes. Filter by group.
- **Trends:** the full set, including the whole-day heart rate curve.
- **Garmin:** a bar per metric showing on how many days data was found, and charts of what was just read.
- **Summary file:** the PDF has trend charts (personal log and labs, with the range band and the latest out-of-range result marked in red). The Markdown has a text sparkline and first/last/min/max for each, so it stays readable for Claude.

## 📝 The daily log

Pick a date, fill in whatever you have, press **Save entry**. The form is then cleared, because the data now lives in the database.

- **Only days you logged count.** "Today is logged", "N of the last 30 days logged" and supplement adherence count a day only when you entered something (or ticked a supplement). A day that holds nothing but values imported from Garmin does not, so a Garmin refresh never makes it look as if you had logged. Saving a completely blank form creates no day at all.
- **Move between days** with Previous, Next and Today. Badges show which sections already have something saved for that day.
- Each number box hints at your **last value** (for example "last: 81.2"), so a quick glance tells you what you usually enter.
- **Blank fields are ignored.** Log sleep in the morning and meals through the day: each save is merged into that day's row and never wipes what is already stored.
- Tabs: *Body & vitals*, *Food & drink*, *Sleep & activity*, *Mind*, *Supplements*, *Notes*. Fields: weight, waist, hip, neck, body fat, muscle mass, visceral fat, BP, resting heart rate, SpO₂, temperature, home fasting glucose; meals as **free text** (breakfast, lunch, snack, dinner) with diet tags and an outside/junk-food flag; water, tea/coffee, sugary drinks, fruit and vegetables, alcohol, smoking; bedtime, wake time, sleep hours (worked out from the times if left empty), sleep quality, snoring; exercise type, minutes, steps, sun exposure; stress and mood; supplements and medicines taken; symptoms and notes.
- **Correct or delete entries** (under the form) edits any cell or removes a day. A backup is taken before any delete.

## 🧪 Lab results and ranges

You use one lab, so you define each parameter once: **name, group, unit and the lab's low/high range**. Either add them one by one, or press **Load the common panel** for about 40 usual tests (names and units only; ranges are left for you to copy from your report).

- A range can have only a low (for example HDL 40 and above) or only a high (LDL up to 100).
- **When the lab changes a range**, edit it in *Parameters & ranges* and keep **"keep the old range for older results"** ticked. The new range applies from the date you choose, and older results are still judged by the range they were reported with. Untick it to correct a typo in place.
- Every result is flagged **Low / Normal / High**. The trend (*improving*, *worsening*, *within range*) is judged against the range: a high value coming down is improving.
- Entering a report for a date that already exists adds or replaces values; blanks are kept.

## ⌚ Garmin sync (personal account only)

Optional, and limited to **one person**: in **Setup**, *Switch on Garmin sync for this person*. Nobody else sees the Garmin page, and a second person cannot switch it on while it is on for the first.

It uses Garmin's official **Personal API**. Create a personal API key on Garmin Connect (web) under **Settings > Personal API Key**, copy it (Garmin shows it once; it expires after 30 days to a year, as you choose), and paste it on the **Garmin** page.

- **Nothing is fetched until you press Refresh.** Saving the key, opening a page, switching person and starting the app make no network call. The only buttons that contact Garmin are **Refresh from Garmin** (on the Garmin page, and as a shortcut on Overview), and **Fetch this range** (for older data).
- **The key is stored in your database** (a `secrets` table in `data/<id>.db`), never in the repo. It is left out of backups and out of the *Whole database* download, is shown only as its last four characters, and is deleted when you remove it, switch Garmin off, or delete the person. The database file is made owner-only (`0600`).
- **Refresh reads only what is new.** The first Refresh reads the last 7 days. Every one after that reads from the day of the previous refresh (re-reading the last day or two, because they were still filling up) up to today, so a daily refresh is about 20 requests, not hundreds. The page says exactly which days the next Refresh will read and roughly how many requests that is. The "last refresh day" is remembered even for refreshes made before this was tracked (it falls back to your newest Garmin-imported day). A refresh that Garmin cut short does not move that day, so the next one covers the same days and nothing is skipped. If the last refresh was over a year ago, it reads the latest 366 days and tells you the older gap can be filled with *Fetch a specific range*.
- **The key is exchanged for a 24-hour access token** (also kept in the database); Garmin has no refresh token, so a new one is requested when needed.
- **It only reads**, and only talks to `personal.connectapi.garmin.com` over https. It never follows redirects, so the key cannot be sent elsewhere.
- **Your typing always wins.** A value you entered by hand is never replaced (unless you tick *Also replace values I typed by hand*). Values an earlier refresh wrote are updated, so today's steps keep growing. Imported values are marked in the Daily log; type over one and it becomes yours.

| From Garmin | Goes to |
|---|---|
| Steps, distance, floors climbed | Steps, Distance, Floors climbed |
| Calories (total, active) | Calories, total / active |
| Intensity minutes | Moderate intensity, Vigorous intensity |
| Resting heart rate | Resting heart rate |
| Heart rate through the day | Average, min and max heart rate, and the whole-day curve (**Trends**), for the last 31 days |
| Sleep duration, start, end | Sleep hours, Bedtime, Wake time (the night ending that morning) |
| Sleep stages | Deep, Light, REM and Awake minutes |
| Sleep score | Sleep quality (90+ = 5, 80+ = 4, 60+ = 3, 40+ = 2, else 1); if the sleep list has no score, the day's own sleep record is asked |
| Average SpO₂, respiration | SpO₂, Respiration average |
| Weight, body fat, muscle mass | Weight, Body fat, Muscle mass |
| Hydration | Water (L) |
| Stress, daily average and max | Stress, Garmin average / max (0-100) |
| Body Battery | Body Battery high / low |
| HRV, overnight average | HRV, overnight average (ms) |
| VO₂ max | VO₂ max |
| Fitness age | Fitness age, on the last day of the refresh |
| Recorded activities | Exercise type and minutes |

### Years of history

Open **Fetch a specific range** on the Garmin page: the last 7, 30 or 90 days, **Earlier history**, or **Custom dates** (Day / Month / Year dropdowns whose year list reaches back to your date of birth; Streamlit's calendar widget would offer only a 20-year window).

- **Block by block, newest first.** Years are read in 4-week blocks and **each block is saved as soon as it is read**, so a rate limit or a closed browser loses at most one block, and the newest data is always there first.
- **Earlier history** carries on from the oldest day already fetched ("Fetched back to" on the page), for as many years as you choose. It stops by itself after a year in a row with no Garmin data, so you never wait on the years before you owned the watch, and it never goes before Garmin Connect existed (2008) or your date of birth.
- **Resumable.** If Garmin pauses you part-way, press Refresh again later and use *Earlier history* to continue from where it stopped.
- **Cost shown up front:** the page tells you roughly how many requests a range needs (about 10 per 4-week block: one per kind of data, plus the activity list) and warns over 300. Per-day extras (heart rate curve, SpO₂ and sleep-score fallbacks) are only fetched for the most recent days, so old years are cheap.

Stress **through the day** is not among the endpoints Garmin documents for the personal API (only a daily stress list is), so only the daily average is imported. If a day's stress record happens to carry a curve, say so and it can be added.

**After every Refresh the page tells you what happened, metric by metric:** a table of how many days Garmin returned data for each metric, a warning for anything it could not read, and a list of the **field names and types Garmin actually sent** (never values). That list is how a "nothing found" gets fixed: it shows the real layout.

**If Garmin stops responding or says "too many requests":**

- **Nothing read is lost.** If Garmin cuts a refresh short, everything read up to that point is saved, and the page says it stopped early.
- **Refresh pauses itself.** After a "too many requests" answer, the Refresh buttons are disabled for the time Garmin asked for (15 minutes if it gave none), so you cannot make the wait longer by pressing again. The pause survives restarting the app. While it lasts, no request is sent at all.
- **Brief hiccups are retried.** Server errors (500, 502, 503, 504) and network blips are retried twice with a short wait. A rate limit is never retried, and neither is a rejected key.
- **The next refresh picks up where this one stopped,** because a cut-short refresh does not move the "since last refresh" marker.
- **A rejected or expired key, or no internet,** stops the refresh with a plain message; neither starts a pause.
- **An unexpected problem** (a reply in a layout the parser did not expect) never shows a traceback: that metric is reported as unreadable, the others still import, and the message names only the kind of error, never your data.

**Sleep is read part by part.** Sleep time, bedtime, wake-up time, deep, light, REM and awake minutes, and the score are each found on their own, in whatever layout and unit Garmin uses (seconds, minutes or milliseconds; local or GMT times; flat or nested), so one missing field never discards the rest of the night. If part of a night is missing, the refresh report names it ("no deep sleep was found in them") and lists the field names Garmin sent. Each part has its own row in the per-metric chart.

**Know before you rely on it:** Garmin documents the endpoint paths but **not the response field names**, so the importer searches each record (including nested ones) for the field names Garmin Connect is known to use. This could not be checked against a live account when it was written, so treat the first Refresh as the real test. If Garmin sends data it does not recognise, the page says so and lists the key names (never values) so the parser can be fixed. A metric Garmin has no data for (no scale, watch not synced to the Garmin Connect app) is skipped, and the page says what was unavailable. Start with *Last 7 days*. Garmin's personal key is intended for your own use, not for serving other people.

## 🔋 Energy, goals and understanding yourself

Everything below is computed on your computer from your own entries. These are **patterns in your numbers, not medical findings**: a correlation is not a cause, a few weeks of data can mislead, and when many things are compared a few will look linked by chance. The pages say so, and use a permutation test to avoid calling noise a pattern.

### Energy (new daily numbers)
- **Rate your energy 1-5** for the morning, afternoon and evening: in the Daily log's *Energy* tab, or with **one tap** on the Energy page (it saves into the part of the day you pick, defaulting to the time now). Also log naps and your **last coffee or tea** time.
- **Your energy curve** shows the average for each part of the day and where your dip is. Garmin **Body Battery** is shown next to how you feel.
- **What your energy moves with** compares your energy with sleep, deep sleep, HRV, stress, steps, exercise, water, daylight, caffeine, naps, sugary drinks, fruit and vegetables, and last night's alcohol. It needs 14 rated days.
- **Caffeine timing** compares your last caffeine time with that night's sleep quality, deep sleep and HRV.
- **Suggestions come from your own last two weeks**, never a generic list: for example "you averaged 6.2 h of sleep", "your last caffeine was after 2 pm on 6 of 12 days", "your afternoon energy runs 1.1 below your morning". Each says *why you are seeing it* and offers **"Try it for 14 days and measure"**, which starts an experiment on the measure it names.
- **A "right now" tip** for the time of day, using what you have already logged (it also appears on Overview), and **a day of steady energy**: the basics, which you can turn into daily tick-boxes in one click.

### Weekly review
- **This week against last week** for sleep, steps, water, exercise, energy and alcohol.
- **Goals and streaks:** one daily goal per measure ("at least 8000 steps", "at most 0 alcohol"). Start from suggested goals. Only days with data count, a streak survives a not-yet-logged today, and a 12-week calendar shows met, missed and no-data days. Goals work for your own trackers too.
- **Sleep rhythm:** your usual bedtime and wake-up with their spread, a regularity label, **social jetlag** (how much later your sleep is on weekends), **sleep debt** against your sleep goal (a long night does not cancel a short one), and a bar-per-night chart. Midnight is handled properly (23:30 and 00:30 are an hour apart, not 23 hours).
- **Dry days:** days since your last alcohol, tobacco or sugary drink, the streak at zero, and weekly totals.
- **Reflection:** one win and one thing to do differently, saved per week; next week it reminds you what you meant to change.

### Your own trackers
Anything you want to tick or count: daylight, a walk after lunch, meditation minutes, screen time. Add them in **Setup** (or from the Energy page) and fill them in on the Daily log's *Custom* tab. They feed goals, experiments and the insights. A day with only tracker values still counts as a day you logged.

### Insights
- **Your normal:** your latest resting heart rate, HRV, sleep, SpO₂, respiration, stress and Body Battery against the average and spread of **your own previous 28 days**, with a chart of your usual band. If resting heart rate is well above your usual *and* HRV well below it, an early-warning note appears (often a sign of strain or of fighting something off; not a diagnosis).
- **What affects what:** pick an outcome (sleep, HRV, energy, mood, stress...) and see what moves with it, by rank correlation, with the previous day as the comparison for sleep and HRV. Clear patterns are written out in plain words, and any one factor can be inspected as a scatter plot.
- **Best vs tougher days:** your top and bottom 30% of days by energy (or mood) compared on everything you track.
- **Labs and habits:** for a lab parameter, what you were doing in the 90 days before each test, and (with five or more results) how it moved with each habit.
- **Experiments:** change one thing for 14 days (or longer), and it compares the measure you chose with the same number of days before. It gives no verdict while it is still running, says "no clear change" when there is none, and never claims one experiment proves a cause.

### Care calendar
Preventive check-ups and lab tests with an interval each: *overdue*, *due soon* (30 days), *never done*, *up to date*. A new lab result for a linked parameter (HbA1c, LDL, vitamin D, TSH...) counts as the test being done. Start from suggestions (the age-specific one appears only when your date of birth shows you are old enough), edit the intervals, or add your own. They are common starting points; your doctor may suggest different ones. The summary file lists the ones needing attention.

## 📄 The summary file

**Summary & export** builds one file from your data. It is made in memory and handed to your browser; the app never saves it or sends it anywhere.

| Format | Best for | Contents |
|---|---|---|
| **PDF** | A doctor, printing | Same content, laid out as tables, out-of-range values in red |
| **Markdown** | Pasting or uploading into Claude, notes | Plain text with tables |

It contains: age and height, **labs needing attention**, all latest labs with range, flag, previous value and trend, lab history, body measurements and vitals (with calculated BMI and waist-to-hip ratio), lifestyle averages for the period you pick (30 days to all), diet tags and the last 7 days of meals, supplements and medicines with how often you took them, symptoms, and your own questions for the doctor.

Pick which groups to **include** (lab results, body and vitals, trend charts, lifestyle, diet and meals, supplements, goals and check-ups, symptoms and notes), so you can leave out anything you would rather not share. Your name is left out unless you switch **Include my name** on.

## 🔐 Privacy

- Each person's data is one SQLite file in `data/`. `data/`, `backups/` and `demo_data/` are git-ignored.
- The app makes **no network calls**, except when you press **Refresh** in the optional [Garmin sync](#-garmin-sync-personal-account-only), which talks to Garmin and nothing else. API keys live only in your database and are stripped from backups and downloads. `.streamlit/config.toml` turns Streamlit's usage statistics off.
- No AI tool can see your data unless **you** open a file or paste or upload a summary into it. In Claude Code, `Read` of `data/`, `backups/` and `demo_data/` is denied in `.claude/settings.local.json`. That rule only stops Claude Code's file-read tool, so keep real data out of any folder you point an AI tool at.
- Downloads (PDF, Markdown, CSV, the whole database) are produced on request and go to your browser's download folder. Treat those files as private too. File names carry the private ID, not the name.
- Backups are owner-only (`0600`, in a `0700` folder), like the database. If an API key could not be stripped from a copy, the copy is deleted rather than kept.
- Snapshots go to `backups/<id>/`: one a day, one before any delete or person removal. The newest 30 daily and manual ones are kept; before-delete copies are never pruned. Set `HEALTH_BACKUP_DIR` to put them on a synced or external drive.
- `./push.sh` (repo root) also runs `backup.py` for every person and refuses to push if a data file is tracked.

## 🗂️ Files

```
HealthTracker/
├── app.py            the Streamlit app
├── db.py             users and PINs, SQLite schema, reads/writes (daily log, items, lab parameters, ranges, reports)
├── analytics.py      flags, range lookup by date, trends, BMI, which days you logged
├── insights.py       goals and streaks, sleep regularity, baselines, correlations, experiments, energy, care due dates
├── plots.py          every chart (Altair); the screens only place them
├── ui.py             shared pieces of the screens (colours, messages, page jumps, the Day/Month/Year picker)
├── view_review.py    the Weekly review page
├── view_energy.py    the Energy page
├── view_insights.py  the Insights page
├── view_care.py      the Care calendar page
├── report.py         summary builder, Markdown and PDF renderers
├── reload_guard.py   reloads helper modules when their files change, so an edit never needs a restart
├── garmin_sync.py    optional Garmin import via the Personal API (key, token, parsers, fetch) for one personal account
├── seed.py           fake demo user (writes to demo_data/, never to data/)
├── backup.py         snapshot every person's database
├── test_health.py    tests: data layer, maths, users, summary
├── test_garmin.py    tests: Garmin parsers, key and token handling, merge rules (faked HTTP)
├── test_app_garmin.py  tests: Garmin pages in the running app; no fetch without Refresh (faked HTTP)
├── test_app_pages.py   tests: every page renders with data, the date pickers, the review fixes
├── test_plots.py     tests: every chart builds, including awkward data
├── test_insights.py  tests: the calculations, against planted patterns and edge cases
├── test_app_insights.py  tests: the new pages and the Energy / Custom tabs in the running app
├── test_reload_guard.py  tests: the helper-module reload guard
└── data/ backups/    your data (git-ignored)
```

## ⚠️ Not medical advice

This is a record-keeping tool. Reference ranges come from your lab and the BMI and BP labels use common cut-offs (Asian-Indian BMI, 130/85 and 140/90 for BP). Ask your doctor what your own targets should be.
