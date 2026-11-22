"""Fill a *separate* data folder with a made-up demo user, to try the app without touching your real data.

    python seed.py                     # creates the user "Demo" in demo_data/
    HEALTH_DATA_DIR=demo_data ../.venv/bin/streamlit run app.py

Everything here is invented (including the reference ranges). Never point it at your real data folder:
it refuses to overwrite an existing user unless you pass --reset.

A few patterns are planted on purpose so the insight pages have something real to find: energy follows sleep and a
walk after lunch, HRV dips the day after alcohol, and a late last coffee costs that night's sleep quality.
"""
import argparse
import os
import random
from datetime import date, timedelta

import db

# name, group, unit, low, high, then results oldest -> newest
LABS = [
    ("HbA1c", "Diabetes", "%", None, 5.6, [5.9, 5.8, 5.7, 5.6]),
    ("Fasting glucose", "Diabetes", "mg/dL", 70, 100, [104, 99, 101, 96]),
    ("LDL", "Lipids", "mg/dL", None, 130, [138, 126, 118, 109]),
    ("HDL", "Lipids", "mg/dL", 40, None, [36, 38, 41, 43]),
    ("Triglycerides", "Lipids", "mg/dL", None, 150, [210, 188, 164, 149]),
    ("ALT (SGPT)", "Liver", "U/L", 7, 56, [62, 55, 48, 44]),
    ("Creatinine", "Kidney", "mg/dL", 0.7, 1.3, [0.9, 0.95, 0.9, 1.0]),
    ("Uric acid", "Kidney", "mg/dL", 3.5, 7.2, [7.8, 7.4, 7.1, 6.8]),
    ("TSH", "Thyroid", "uIU/mL", 0.4, 4.0, [2.4, 2.9, 3.1, 2.7]),
    ("Haemoglobin", "Blood count", "g/dL", 13.5, 17.5, [14.8, 15.1, 14.9, 15.2]),
    ("Vitamin D (25-OH)", "Vitamins & minerals", "ng/mL", 30, 100, [14, 19, 27, 33]),
    ("Vitamin B12", "Vitamins & minerals", "pg/mL", 200, 900, [180, 240, 310, 420]),
]
MEALS = {
    "breakfast": ["Idli sambar", "Poha and tea", "Egg omelette and toast", "Oats with fruit", "Dosa chutney"],
    "lunch": ["Rice, dal, sabzi, curd", "Roti, paneer curry, salad", "Chicken curry and rice", "Office canteen thali"],
    "snack": ["Tea and biscuits", "Fruit", "Roasted chana", "Samosa", "Nuts"],
    "dinner": ["Roti and sabzi", "Khichdi", "Rice and fish curry", "Dosa", "Soup and salad"],
}


def clip(v, lo=1, hi=5):
    return int(max(lo, min(hi, round(v))))


def seed(dest_dir: str, reset: bool = False, name: str = "Demo") -> str:
    db.DATA_DIR = dest_dir
    path = db.user_path(name)
    if os.path.exists(path):
        if not reset:
            raise SystemExit(f"{path} already exists; pass --reset to replace it (demo folders only!)")
        os.remove(path)
    db.create_user(name)
    rnd = random.Random(7)
    today = date.today()

    db.set_meta("dob", "1990-05-14", path)
    db.set_meta("height_cm", "174", path)
    db.add_item("Vitamin D3", "60000 IU weekly", "supplement", path)
    db.add_item("Omega-3", "1 capsule", "supplement", path)
    db.add_item("Vitamin B12", "1500 mcg", "supplement", path)
    db.add_item("Atorvastatin", "10 mg night", "medicine", path)
    items = list(db.items_df(path=path)["id"])

    pids = {}
    for pname, grp, unit, lo, hi, _ in LABS:
        pids[pname] = db.add_parameter(pname, grp, unit, lo, hi, path)
    # the lab tightened its LDL target 9 months ago: keep that as range history
    db.set_range(pids["LDL"], None, 100, (today - timedelta(days=270)).isoformat(), True, path)
    for i, d in enumerate(today - timedelta(days=n) for n in (540, 360, 180, 20)):
        db.save_report(d.isoformat(), {pids[n]: results[i] for n, _, _, _, _, results in LABS},
                       lab="Demo Diagnostics", fasting=True, path=path)

    for tname, kind, unit in (("Morning daylight (10+ min)", "yesno", ""), ("Walk after lunch", "yesno", ""),
                              ("Meditation or breathing", "number", "min")):
        db.add_tracker(tname, kind, unit, path)
    tids = dict(zip(("light", "walk", "med"), db.trackers_df(path=path)["id"]))

    weight, waist, prev_drinks, prev_late = 84.0, 96.0, 0, False
    for back in range(120, -1, -1):
        d = today - timedelta(days=back)
        weight += rnd.uniform(-0.25, 0.18)
        waist += rnd.uniform(-0.15, 0.1)
        weekend = d.weekday() >= 5
        sleep = round(rnd.uniform(5.5, 8.2), 1)
        steps = rnd.randint(3000, 12000)
        drinks = rnd.choice([0, 0, 0, 0, 2, 3])
        walked = rnd.random() < 0.55
        coffee = rnd.choice(["11:00", "13:30", "15:30", "17:45"])
        late = int(coffee[:2]) >= 15
        bed_h = rnd.choice([22.5, 23, 23.5, 24.5]) + (1.0 if weekend else 0)
        wake_h = 6.5 + (1.0 if weekend else 0) + rnd.uniform(-0.3, 0.3)
        vals = {
            "sleep_hours": sleep, "sleep_quality": clip(3 + (sleep - 7) - (0.8 if prev_late else 0) + rnd.gauss(0, 0.5)),
            "water_l": round(rnd.choice([1.5, 2, 2.5, 3]), 2), "steps": steps,
            "exercise_min": rnd.choice([0, 0, 20, 30, 45]), "fruit_veg": rnd.randint(1, 5),
            "tea_coffee": rnd.randint(1, 4), "sugary_drinks": rnd.choice([0, 0, 1]), "alcohol_units": drinks,
            "stress": rnd.randint(1, 5), "mood": rnd.randint(2, 5),
            "outside_food": rnd.choice([0, 0, 1]), "snoring": rnd.choice([0, 1]),
            "breakfast": rnd.choice(MEALS["breakfast"]), "lunch": rnd.choice(MEALS["lunch"]),
            "snack": rnd.choice(MEALS["snack"]), "dinner": rnd.choice(MEALS["dinner"]),
            "diet_tags": rnd.choice(["Home-cooked", "Vegetarian, Home-cooked", "Non-veg", "Fried, Outside food"]),
            "bedtime": f"{int(bed_h) % 24:02d}:{int(bed_h % 1 * 60):02d}",
            "wake_time": f"{int(wake_h):02d}:{int(wake_h % 1 * 60):02d}",
            "sun_min": rnd.choice([0, 5, 10, 20, 40]), "hrv_ms": round(58 - 6 * prev_drinks + rnd.gauss(0, 3)),
            "nap_min": rnd.choice([0, 0, 0, 20, 45]), "last_caffeine": coffee,
            "energy_am": clip(1.5 + (sleep - 5.5) * 0.9 + rnd.gauss(0, 0.5)),
            "energy_pm": clip(1.2 + steps / 6000 + (0.8 if walked else 0) + rnd.gauss(0, 0.5)),
            "energy_eve": clip(3 + rnd.gauss(0, 0.9)),
        }
        if back % 3 == 0:
            vals |= {"weight_kg": round(weight, 1), "bp_sys": rnd.randint(116, 142), "bp_dia": rnd.randint(74, 92),
                     "resting_hr": rnd.randint(62, 80)}
        if back % 14 == 0:
            vals |= {"waist_cm": round(waist, 1), "hip_cm": 99.0}
        if back % 20 == 0:
            vals["symptoms"] = rnd.choice(["Mild headache", "Acidity after dinner", "Lower back pain"])
        db.save_daily(d.isoformat(), vals, [i for i in items if rnd.random() < 0.8], path)
        db.save_tracker_values(d.isoformat(), {tids["light"]: int(vals["sun_min"] >= 20), tids["walk"]: int(walked),
                                               tids["med"]: rnd.choice([0, 0, 5, 10, 15])}, path)
        prev_drinks, prev_late = drinks, late                  # last night's sleep is recorded this morning

    db.add_suggested_goals(path)
    db.set_goal(f"trk_{tids['walk']}", "at_least", 1, path)
    db.add_suggested_checkups(35, path)
    for c in db.checkups_df(path=path).itertuples():              # some done recently, some long ago, some never
        if c.name.startswith(("Dental", "Flu")):
            db.mark_checkup_done(c.id, (today - timedelta(days=400)).isoformat(), path)
        elif c.name.startswith(("Eye", "Annual")):
            db.mark_checkup_done(c.id, (today - timedelta(days=100)).isoformat(), path)
    db.start_experiment("No coffee after 2 pm", "sleep_quality", "Last coffee before 14:00", 14,
                        (today - timedelta(days=35)).isoformat(), path)
    db.start_experiment("Walk after lunch", "energy_pm", "10 minutes after lunch", 14,
                        (today - timedelta(days=4)).isoformat(), path)
    week = today - timedelta(days=today.weekday())
    db.save_reflection((week - timedelta(days=7)).isoformat(), "Walked most days", "Go to bed before 23:00", path)
    return path


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.join(db.BASE_DIR, "demo_data"))
    ap.add_argument("--name", default="Demo")
    ap.add_argument("--reset", action="store_true")
    a = ap.parse_args()
    print("Demo user written to", seed(a.dir, a.reset, a.name))
