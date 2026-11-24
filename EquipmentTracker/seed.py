"""Fill a *separate* demo database with made-up equipment, to try the app without touching your real data.

    python seed.py                      # creates demo_data/equipment.db
    EQUIPMENT_DB=demo_data/equipment.db ../.venv/bin/streamlit run app.py

Everything is invented. It refuses to overwrite an existing database unless you pass --reset.
Dates are relative to today, so the demo always has something due, overdue and expiring.
"""
import argparse
import os
from datetime import date, timedelta

import db


def ago(days):
    return date.today() - timedelta(days=days)


def seed(dest_db: str, reset: bool = False) -> str:
    if os.path.exists(dest_db):
        if not reset:
            raise SystemExit(f"{dest_db} already exists: pass --reset to replace it (demo data only!)")
        os.remove(dest_db)
    db.DB_PATH = dest_db
    db.BACKUP_DIR = os.path.join(os.path.dirname(dest_db), "backups")
    db.init_db()
    ac = db.add_equipment(name="Split AC, Bedroom", category="Climate", brand="CoolAir", model="CA-18", location="Bedroom",
                          purchase_date=ago(1500), price=42000, seller="Metro Electronics", payment_method="Credit Card",
                          buy_reason="Replacement (old one broke)", buy_why="Bedroom was unbearable in summer; the old window AC died.",
                          alternatives="Two other brands, a cooler", warranty_start=ago(1500), warranty_end=ago(1500 - 365 * 5),
                          use_frequency="Daily", benefit_rating=5, benefit_tags=["Comfort", "Health"],
                          benefit_value_month=1500, benefit_note="Sleep is much better in summer", last_review=ago(100))
    ro = db.add_equipment(name="RO Water Purifier", category="Water", brand="PureFlow", location="Kitchen", purchase_date=ago(900),
                          price=14500, payment_method="UPI", buy_reason="Health", buy_why="Hard water, stomach trouble.",
                          warranty_end=ago(900 - 365), ext_warranty_end=date.today() + timedelta(days=40), use_frequency="Daily",
                          benefit_rating=5, benefit_tags=["Health", "Money saved"], benefit_value_month=600)
    wm = db.add_equipment(name="Top-load Washing Machine", category="Laundry", brand="WashWell", location="Utility", purchase_date=ago(3300),
                          price=21000, payment_method="Cash", buy_reason="New need", use_frequency="Alternate days",
                          benefit_rating=4, benefit_tags=["Time saved"], benefit_value_month=1200, life_years=9)
    lap = db.add_equipment(name="Work Laptop", category="Computing", brand="Compute", model="C14", location="Study", purchase_date=ago(1000),
                           price=78000, payment_method="EMI", emi_months=12, emi_amount=6800, buy_reason="Upgrade",
                           buy_why="Old laptop was too slow for work.", warranty_end=ago(1000 - 365), use_frequency="Daily",
                           benefit_rating=5, benefit_tags=["Productivity"], benefit_value_month=8000)
    mixer = db.add_equipment(name="Mixer Grinder", category="Kitchen", brand="Whirl", location="Kitchen", purchase_date=ago(2100), price=4200,
                             payment_method="Debit Card", use_frequency="Daily", benefit_rating=4, benefit_tags=["Time saved"])
    car = db.add_equipment(name="Hatchback", category="Vehicle", brand="Zippo", model="Z1", location="Parking", purchase_date=ago(1400),
                           price=640000, payment_method="Net Banking", reg_no="KA 01 AB 1234", fuel_type="Petrol", odometer_km=31200,
                           buy_reason="New need", buy_why="Commute and family trips.", use_frequency="Daily", benefit_rating=4,
                           benefit_tags=["Convenience", "Time saved"], benefit_value_month=9000, warranty_end=ago(1400 - 365 * 3))
    db.add_equipment(name="Old Mixie", category="Kitchen", brand="Whirl", purchase_date=ago(3600), price=2500, status="Discarded",
                     sold_date=ago(2100), payment_method="Cash")
    for task, kind, months, km, cost in [("General service / filter clean", "Maintenance", 6, None, 900)]:
        db.add_schedule(equipment_id=ac, task=task, kind=kind, interval_months=months, interval_km=km,
                        last_done=ago(200), est_cost=cost)
    db.add_schedule(equipment_id=ro, task="Filter / membrane change", kind="Consumable", interval_months=9, last_done=ago(250), est_cost=1500)
    db.add_schedule(equipment_id=wm, task="Drum clean", kind="Maintenance", interval_months=6, last_done=ago(120), est_cost=0)
    db.add_schedule(equipment_id=car, task="Service", kind="Maintenance", interval_months=6, interval_km=5000, last_done=ago(150),
                    last_done_km=27000, est_cost=4500)
    db.add_schedule(equipment_id=car, task="Insurance renewal", kind="Renewal", interval_months=12, last_done=ago(340), est_cost=11000)
    for eid, days, kind, issue, parts, labour, tot, pm, back, down, outcome, who in [
        (ac, 1100, "Preventive service", "Yearly service", 0, 700, None, "UPI", None, 0, "Fixed", "Company service centre"),
        (ac, 700, "Breakdown repair", "Not cooling", 1800, 500, None, "Cash", None, 2, "Fixed", "Local technician"),
        (ac, 200, "Preventive service", "Filter clean", 0, 900, None, "UPI", None, 0, "Fixed", "Company service centre"),
        (ro, 600, "Part / consumable replacement", "Filters changed", 1100, 300, None, "UPI", None, 0, "Fixed", "Local technician"),
        (ro, 250, "Part / consumable replacement", "Membrane changed", 1500, 0, None, "UPI", None, 0, "Fixed", "Company service centre"),
        (wm, 2600, "Breakdown repair", "Drain pump", 1400, 500, None, "Cash", None, 3, "Fixed", "Local technician"),
        (wm, 1700, "Breakdown repair", "Motor coupler", 2200, 600, None, "Cash", None, 4, "Fixed", "Local technician"),
        (wm, 800, "Breakdown repair", "Control board", 4800, 900, None, "UPI", None, 6, "Fixed", "Company service centre"),
        (wm, 200, "Breakdown repair", "Drum bearing noise", 3100, 1200, None, "Cash", None, 5, "Partly fixed", "Local technician"),
        (lap, 400, "Breakdown repair", "Battery swell", 0, 0, 0, "Warranty (free)", None, 6, "Fixed", "Company service centre"),
        (car, 1000, "Preventive service", "First free service", 0, 0, 0, "Warranty (free)", None, 1, "Fixed", "Company service centre"),
        (car, 500, "Preventive service", "10k km service", 2800, 1100, None, "Credit Card", None, 1, "Fixed", "Company service centre"),
        (car, 150, "Preventive service", "Regular service", 3300, 1200, None, "Credit Card", None, 1, "Fixed", "Company service centre"),
    ]:
        db.add_service(equipment_id=eid, date=ago(days), kind=kind, issue=issue, parts_cost=parts, labour_cost=labour, amount=tot,
                       payment_method=pm, reimbursed=back, downtime_days=down, outcome=outcome, provider_type=who,
                       odometer_km=27000 if eid == car and days == 150 else None)
    db.set_next_service(ac, date.today() + timedelta(days=12))
    for item in ("Replace the drain pipe", "Ask why the remote beeps twice"):
        db.add_plan(ac, item, ago(30))
    db.set_next_service(wm, date.today() - timedelta(days=5))
    db.add_plan(wm, "Get the drum bearing replaced properly", ago(150))
    pump = db.add_equipment(name="Water Pump", category="Water", brand="HydroMax", location="Terrace", purchase_date=ago(800),
                            price=6500, payment_method="Cash", buy_reason="New need", use_frequency="Daily", benefit_rating=3,
                            buy_why="Overhead tank needed filling every day.")
    for n in range(7):
        db.add_service(equipment_id=pump, date=ago(15 + 45 * n), kind="Breakdown repair", issue="Stopped pumping",
                       work_done="Re-wound / cleaned and refitted", amount=450, parts_cost=250, labour_cost=200,
                       payment_method="Cash", downtime_days=2, outcome="Fixed", provider_type="Local technician")
    db.add_amc(equipment_id=ac, provider="CoolAir Care", start_date=ago(1000), end_date=ago(635), cost=2400,
               payment_method="UPI", visits_per_year=2, covers="Two services and labour")
    db.add_review(ac, 5, "Yes", "Best purchase for sleep", when=ago(100))
    nxt = (date.today().replace(day=1) + timedelta(days=75)).strftime("%Y-%m")
    db.add_wish(name="Front-load Washing Machine", category="Laundry", target_price=38000, priority="High", target_month=nxt,
                reason="The old one keeps breaking", replaces_id=wm)
    db.add_wish(name="Robot Vacuum", category="Cleaning", target_price=22000, priority="Low", reason="Save weekend time")
    return dest_db


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--dest", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "demo_data", "equipment.db"))
    a = ap.parse_args()
    print("Demo database:", seed(a.dest, a.reset))
