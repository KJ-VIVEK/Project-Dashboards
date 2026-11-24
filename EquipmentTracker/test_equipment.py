"""Tests for the Equipment Tracker: data layer, attachments, backups, Expense Tracker link, analytics."""
import os
import sqlite3
from datetime import date, timedelta

import pandas as pd
import pytest

import analytics as an
import db
import expense_link as xl

TODAY = date(2026, 6, 15)


def ago(n):
    return TODAY - timedelta(days=n)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "equipment.db"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(db, "ATTACH_DIR", "")
    db.init_db()
    return tmp_path


def make(**kw):
    base = dict(name="Split AC", category="Climate", brand="CoolAir", purchase_date=ago(730), price=40000)
    return db.add_equipment(**{**base, **kw})


# ---------- equipment ----------
def test_add_and_clean(home):
    i = make(location="living ROOM", brand="  LG  ")
    e = db.get_one(i)
    assert e["location"] == "Living Room" and e["brand"] == "LG" and e["status"] == "Active"
    j = make(name="TV", brand="lg", location="LIVING room")
    assert db.get_one(j)["brand"] == "LG" and db.get_one(j)["location"] == "Living Room"   # same spelling re-used


def test_validation(home):
    with pytest.raises(ValueError, match="Name"):
        make(name=" ")
    with pytest.raises(ValueError, match="negative"):
        make(price=-1)
    with pytest.raises(ValueError, match="Warranty ends"):
        make(warranty_start=ago(10), warranty_end=ago(20))
    with pytest.raises(ValueError, match="future"):
        make(purchase_date=date.today() + timedelta(days=5))
    with pytest.raises(ValueError, match="1 to 5"):
        make(benefit_rating=9)


def test_blank_and_nan_become_null(home):
    i = make(model="", serial_no=float("nan"), seller=None)
    e = db.get_one(i)
    assert e["model"] is None and e["serial_no"] is None


def test_mark_gone_and_delete(home):
    i = make()
    db.mark_gone(i, "Sold", ago(1), 9000)
    assert db.get_one(i)["sold_value"] == 9000
    with pytest.raises(ValueError):
        db.mark_gone(i, "Active", ago(1))
    db.delete_equipment(i)
    assert db.get_one(i) is None and db.list_backups()      # a safety snapshot was taken


# ---------- services ----------
def test_service_amount_and_rules(home):
    i = make()
    s = db.add_service(equipment_id=i, date=ago(5), kind="Breakdown repair", parts_cost=1000, labour_cost=500)
    assert db.get_service(s)["amount"] == 1500
    with pytest.raises(ValueError, match="does not match"):
        db.add_service(equipment_id=i, date=ago(5), kind="Breakdown repair", parts_cost=1, labour_cost=1, amount=50)
    with pytest.raises(ValueError, match="Reimbursed"):
        db.add_service(equipment_id=i, date=ago(5), kind="Inspection", amount=100, reimbursed=500)
    with pytest.raises(ValueError, match="Pick the equipment"):
        db.add_service(equipment_id=999, date=ago(5), kind="Inspection", amount=1)
    free = db.add_service(equipment_id=i, date=ago(4), kind="Preventive service", amount=0, payment_method="Warranty (free)")
    assert db.get_service(free)["amount"] == 0


def test_service_completes_schedule_and_odometer(home):
    car = make(name="Car", category="Vehicle", odometer_km=1000)
    sc = db.add_schedule(equipment_id=car, task="Service", interval_months=6, interval_km=5000, last_done=ago(300), last_done_km=0)
    db.add_service(equipment_id=car, date=ago(2), kind="Preventive service", amount=4000, odometer_km=6200, schedule_id=sc)
    s = db.get_schedules().iloc[0]
    assert s["last_done"] == ago(2).isoformat() and s["last_done_km"] == 6200
    assert db.get_one(car)["odometer_km"] == 6200


def test_schedule_needs_interval(home):
    i = make()
    with pytest.raises(ValueError, match="interval"):
        db.add_schedule(equipment_id=i, task="Clean")


def test_cascade_delete(home):
    i = make()
    db.add_service(equipment_id=i, date=ago(5), kind="Inspection", amount=10)
    db.add_schedule(equipment_id=i, task="x", interval_months=3)
    db.add_amc(equipment_id=i, start_date=ago(100), end_date=ago(-100), cost=1000)
    db.add_review(i, 4, "Yes")
    db.delete_equipment(i)
    for t in ("services", "schedules", "amc", "reviews"):
        with db.connect() as c:
            assert c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0


# ---------- wishlist ----------
def test_wishlist_buy(home):
    old = make(name="Old WM")
    w = db.add_wish(name="New WM", category="Laundry", target_price=30000, target_month="2026-09", replaces_id=old, reason="breaks")
    with pytest.raises(ValueError, match="Target month"):
        db.add_wish(name="x", target_month="Sept")
    new = db.buy_wish(w, purchase_date=ago(1), price=31000)
    e = db.get_one(new)
    assert e["name"] == "New WM" and e["price"] == 31000 and e["buy_why"] == "breaks"
    row = db.get_wishlist().iloc[0]
    assert row["status"] == "Bought" and row["converted_id"] == new
    assert "Replaced by New WM" in db.get_one(old)["notes"]
    with pytest.raises(ValueError):
        db.buy_wish(w)


# ---------- attachments ----------
def test_attachments(home):
    i = make()
    a = db.save_attachment(i, b"%PDF-1.4 hi", "../../evil name.pdf", "Invoice / receipt", "Bill")
    row = db.get_attachments(i).iloc[0]
    path = db.attachment_file(row)
    assert os.path.exists(path) and os.path.dirname(path) == str(home / "attachments" / str(i))
    assert row["orig_name"] == "evil name.pdf"
    with pytest.raises(ValueError, match="allowed"):
        db.save_attachment(i, b"x", "run.exe")
    with pytest.raises(ValueError, match="empty"):
        db.save_attachment(i, b"", "a.pdf")
    db.backup()
    db.delete_attachment(a)
    assert not os.path.exists(path)
    assert os.path.exists(os.path.join(db.BACKUP_DIR, "equipment-files", str(i), row["filename"]))   # mirror keeps it


def test_restore_brings_back_files(home):
    i = make()
    db.save_attachment(i, b"hello", "note.txt")
    snap = db.backup()
    row = db.get_attachments(i).iloc[0]
    os.remove(db.attachment_file(row))
    db.restore(snap)
    assert os.path.exists(db.attachment_file(row))


def test_restore_roundtrip(home):
    i = make()
    snap = db.backup()
    db.update_equipment(i, name="Changed")
    safety = db.restore(snap)
    assert db.get_one(i)["name"] == "Split AC" and os.path.exists(safety)
    bad = home / "bad.db"
    bad.write_bytes(b"not sqlite" * 100)
    with pytest.raises(Exception):
        db.restore(str(bad))
    assert db.get_one(i)["name"] == "Split AC"


# ---------- Expense Tracker link ----------
@pytest.fixture
def expense(tmp_path, monkeypatch):
    d = tmp_path / "exp"
    d.mkdir()
    monkeypatch.setattr(xl, "EXPENSE_DATA_DIR", str(d))
    con = sqlite3.connect(d / "abc.db")
    con.executescript("""CREATE TABLE entries (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, type TEXT NOT NULL,
        category TEXT NOT NULL, amount REAL NOT NULL, note TEXT DEFAULT '', tag TEXT DEFAULT '', fixed_item_id INTEGER, method TEXT DEFAULT '');
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO meta VALUES ('name','Asha');
        INSERT INTO entries(date,type,category,amount) VALUES ('2026-01-01','variable','Equipment',5);""")
    con.commit()
    con.close()
    return "abc.db"


def test_expense_add_and_delete(expense):
    assert xl.users() == [{"file": "abc.db", "name": "Asha", "locked": False}]
    n = xl.add_entry(expense, ago(1), 1500, "equipment service", "AC visit", "upi")
    con = sqlite3.connect(os.path.join(xl.EXPENSE_DATA_DIR, expense))
    row = con.execute("SELECT category,amount,tag,type,method FROM entries WHERE id=?", (n,)).fetchone()
    assert row == ("Equipment Service", 1500.0, "Equipment", "variable", "Upi")
    assert xl.delete_entry(expense, n) and not xl.delete_entry(expense, n)
    assert con.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 1       # the other entry untouched
    con.execute("UPDATE entries SET tag='' WHERE id=1")
    con.commit()
    assert not xl.delete_entry(expense, 1)                                       # not ours (no Equipment tag)


def test_expense_guards(expense, tmp_path):
    with pytest.raises(ValueError, match="zero"):
        xl.add_entry(expense, ago(1), 0, "x", "y")
    with pytest.raises(ValueError, match="not found"):
        xl.add_entry("../etc.db", ago(1), 5, "x", "y")
    bad = os.path.join(xl.EXPENSE_DATA_DIR, "odd.db")
    sqlite3.connect(bad).executescript("CREATE TABLE entries (id INTEGER PRIMARY KEY, foo TEXT);")
    with pytest.raises(ValueError, match="does not look as expected"):
        xl.add_entry("odd.db", ago(1), 5, "x", "y")


def test_expense_pin(expense):
    import hashlib
    salt = "00" * 16
    h = hashlib.pbkdf2_hmac("sha256", b"1234", bytes.fromhex(salt), 100_000).hex()
    con = sqlite3.connect(os.path.join(xl.EXPENSE_DATA_DIR, expense))
    con.executemany("INSERT INTO meta VALUES (?,?)", [("pin_salt", salt), ("pin_hash", h)])
    con.commit()
    assert xl.users()[0]["locked"] and xl.check_pin(expense, "1234") and not xl.check_pin(expense, "0000")


# ---------- analytics ----------
def frames(**kw):
    i = make(**kw)
    return i, db.get_equipment()


def test_enrich_costs(home):
    i = make(price=40000, use_frequency="Weekly", warranty_end=ago(-30))
    db.add_service(equipment_id=i, date=ago(100), kind="Breakdown repair", amount=3000, reimbursed=1000)
    db.add_service(equipment_id=i, date=ago(40), kind="Preventive service", amount=1000)
    en = an.enrich(db.get_equipment(), db.get_services(), TODAY)
    r = en.iloc[0]
    assert r["service_count"] == 2 and r["service_spend"] == 4000 and r["service_net"] == 3000
    assert r["tco"] == 43000 and r["breakdowns"] == 1
    assert r["avg_gap_days"] == 60
    assert r["age_years"] == pytest.approx(730 / 365.25)
    assert r["cost_per_use"] == pytest.approx(43000 / (52 * 730 / 365.25))
    assert r["warranty_status"] == "Expiring soon" and r["warranty_days"] == 30


def test_verdicts(home):
    a = make(name="A", price=10000)
    db.add_service(equipment_id=a, date=ago(10), kind="Breakdown repair", amount=6000)
    old = make(name="B", purchase_date=ago(365 * 11), price=1000, category="Kitchen")
    ok = make(name="C")
    bd = make(name="D", price=100000)
    for n in (30, 60, 90):
        db.add_service(equipment_id=bd, date=ago(n), kind="Breakdown repair", amount=10)
    en = an.enrich(db.get_equipment(), db.get_services(), TODAY).set_index("name")
    assert en.loc["A", "verdict"] == "Replace now" and "60%" in en.loc["A", "signals"]
    assert en.loc["B", "verdict"] == "Plan replacement" and "Past" in en.loc["B", "signals"]
    assert en.loc["C", "verdict"] == "Healthy"
    assert en.loc["D", "verdict"] == "Plan replacement" and "3 repair visits" in en.loc["D", "signals"]


def test_gone_items_have_no_verdict_and_sale_reduces_cost(home):
    i = make(price=10000)
    db.mark_gone(i, "Sold", ago(30), 4000)
    r = an.enrich(db.get_equipment(), db.get_services(), TODAY).iloc[0]
    assert r["verdict"] == "Healthy" and r["tco"] == 6000 and r["gone"]
    assert r["age_years"] == pytest.approx((730 - 30) / 365.25)   # ownership stops when it left


def test_review_prompt(home):
    new, old, reviewed = make(name="new", purchase_date=ago(60)), make(name="old"), make(name="rev", last_review=ago(100))
    en = an.enrich(db.get_equipment(), db.get_services(), TODAY).set_index("name")
    assert not en.loc["new", "review_due"] and en.loc["old", "review_due"] and not en.loc["rev", "review_due"]


def test_schedule_status(home):
    i = make(purchase_date=ago(400))
    car = make(name="Car", category="Vehicle", odometer_km=10400)
    db.add_schedule(equipment_id=i, task="late", interval_months=6, last_done=ago(250))      # due 70 days ago
    db.add_schedule(equipment_id=i, task="soon", interval_months=6, last_done=ago(160))      # due in ~20 days
    db.add_schedule(equipment_id=i, task="fine", interval_months=12, last_done=ago(10))
    db.add_schedule(equipment_id=i, task="from-purchase", interval_months=24)                # 400 days + 24 months => later
    db.add_schedule(equipment_id=car, task="km", interval_months=None, interval_km=5000, last_done_km=5800)
    db.add_schedule(equipment_id=car, task="paused", interval_months=1, active=0)
    st = an.schedule_status(db.get_schedules(), db.get_equipment(), TODAY).set_index("task")
    assert st.loc["late", "status"] == "Overdue" and st.loc["soon", "status"] == "Due soon"
    assert st.loc["fine", "status"] == "OK" and st.loc["from-purchase", "status"] == "OK"
    assert st.loc["km", "km_left"] == 400 and st.loc["km", "status"] == "Due soon"
    assert "paused" not in st.index
    assert list(st.index)[0] == "late"                                                      # overdue first
    db.mark_gone(i, "Sold", ago(1))
    assert "late" not in an.schedule_status(db.get_schedules(), db.get_equipment(), TODAY)["task"].tolist()


def test_add_months_end_of_month():
    assert an.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert an.add_months(date(2026, 11, 30), 3) == date(2027, 2, 28)


def test_forecast(home):
    old = make(name="Old", purchase_date=ago(365 * 12), price=20000, category="Kitchen", life_years=10)     # past life
    later = make(name="Later", purchase_date=ago(365 * 4), price=50000, life_years=5)                      # ~1 year left
    db.add_schedule(equipment_id=later, task="service", interval_months=6, last_done=ago(30), est_cost=1000)
    db.add_wish(name="Fan", target_price=3000, target_month="2026-08")
    db.add_wish(name="No date", target_price=999)
    en = an.enrich(db.get_equipment(), db.get_services(), TODAY, price_rise=0)
    status = an.schedule_status(db.get_schedules(), db.get_equipment(), TODAY)
    t, detail = an.forecast(en, db.get_wishlist(), status, TODAY, months=24)
    t = t.set_index("month")
    assert t.loc["2026-07", "replacements"] == 20000          # past life -> next month
    assert t.loc["2026-08", "wishlist"] == 3000 and t["wishlist"].sum() == 3000
    assert t["maintenance"].sum() == 4000                      # every 6 months over 24 months, 4 times
    assert len(detail) == 2 and t["total"].sum() == t[["replacements", "wishlist", "maintenance"]].sum().sum()
    t2, _ = an.forecast(en, db.get_wishlist(), status, TODAY, months=24, inflation=0.10)
    assert t2["replacements"].sum() > t["replacements"].sum()
    assert an.sinking_fund(t, 12) == pytest.approx(t["total"].head(12).sum() / 12)


def test_amc_compare(home):
    i = make(purchase_date=ago(1095))
    db.add_amc(equipment_id=i, provider="P", start_date=ago(365), end_date=ago(1), cost=3000)
    db.add_service(equipment_id=i, date=ago(900), kind="Breakdown repair", amount=4000)      # outside the contract
    db.add_service(equipment_id=i, date=ago(100), kind="Preventive service", amount=500)     # inside: not counted
    en = an.enrich(db.get_equipment(), db.get_services(), TODAY)
    r = an.amc_compare(db.get_amc(), db.get_services(), en, TODAY).iloc[0]
    assert r["adhoc_per_year"] == pytest.approx(4000 / ((1095 - 364) / 365.25))
    assert r["verdict"] == "Paying per visit is cheaper"        # ~Rs 2,000 a year per visit vs ~Rs 3,000 for the contract
    assert r["cost_per_year"] == pytest.approx(3000 / (364 / 365.25))


def test_brand_reliability(home):
    a = make(name="a", brand="X", purchase_date=ago(730))
    make(name="b", brand="Y", purchase_date=ago(730))
    db.add_service(equipment_id=a, date=ago(5), kind="Breakdown repair", amount=100)
    en = an.enrich(db.get_equipment(), db.get_services(), TODAY)
    b = an.brand_reliability(en).set_index("brand")
    assert b.loc["X", "breakdowns"] == 1 and b.loc["Y", "breakdowns"] == 0
    assert b.loc["X", "breakdowns_per_item_year"] > b.loc["Y", "breakdowns_per_item_year"]


def test_empty_database_is_safe(home):
    en = an.enrich(db.get_equipment(), db.get_services(), TODAY)
    assert en.empty
    assert an.schedule_status(db.get_schedules(), db.get_equipment(), TODAY).empty
    assert an.amc_compare(db.get_amc(), db.get_services(), en, TODAY).empty
    t, d = an.forecast(en, db.get_wishlist(), pd.DataFrame(), TODAY)
    assert t["total"].sum() == 0 and d.empty
    assert an.brand_reliability(en).empty and an.purchase_spend(en).empty and an.service_spend(db.get_services()).empty


def test_spend_groups(home):
    make(name="a", price=100, category="Kitchen", purchase_date=date(2024, 3, 1))
    make(name="b", price=300, category="Kitchen", purchase_date=date(2025, 3, 1))
    en = an.enrich(db.get_equipment(), db.get_services(), TODAY)
    assert an.purchase_spend(en, "category").iloc[0]["spend"] == 400
    y = an.purchase_spend(en, "year").set_index("year")["spend"]
    assert y["2024"] == 100 and y["2025"] == 300


# ---------- next service: due date, plans, work done ----------
def test_work_done_is_stored(home):
    i = make()
    s = db.add_service(equipment_id=i, date=ago(2), kind="Preventive service", issue="noisy", work_done="Cleaned fan", amount=500)
    r = db.get_service(s)
    assert r["issue"] == "noisy" and r["work_done"] == "Cleaned fan"


def test_next_due_set_and_validated(home):
    i = make()
    with pytest.raises(ValueError, match="after this one"):
        db.add_service(equipment_id=i, date=ago(2), kind="Preventive service", amount=1, next_due=ago(5))
    db.add_service(equipment_id=i, date=ago(2), kind="Preventive service", amount=1, next_due=ago(-180))
    assert db.get_one(i)["next_service_due"] == ago(-180).isoformat()


def test_service_on_the_due_date_clears_it_but_an_early_visit_does_not(home):
    i = make()
    db.set_next_service(i, TODAY + timedelta(days=60))
    db.add_service(equipment_id=i, date=TODAY - timedelta(days=1), kind="Breakdown repair", amount=1)    # extra visit, 61 days early
    assert db.get_one(i)["next_service_due"] == (TODAY + timedelta(days=60)).isoformat()
    db.add_service(equipment_id=i, date=TODAY + timedelta(days=55), kind="Preventive service", amount=1)  # within 14 days of due
    assert db.get_one(i)["next_service_due"] is None
    db.set_next_service(i, TODAY + timedelta(days=300))
    db.add_service(equipment_id=i, date=TODAY + timedelta(days=299), kind="Preventive service", amount=1, next_due=TODAY + timedelta(days=480))
    assert db.get_one(i)["next_service_due"] == (TODAY + timedelta(days=480)).isoformat()                # a new date replaces it


def test_plans_grow_then_close_with_the_service(home):
    i, other = make(), make(name="Other")
    a = db.add_plan(i, "  replace   the pipe ")
    b = db.add_plan(i, "ask about noise")
    c = db.add_plan(other, "unrelated")
    with pytest.raises(ValueError, match="already"):
        db.add_plan(i, "Replace the pipe")
    with pytest.raises(ValueError, match="Write what"):
        db.add_plan(i, "  ")
    assert db.get_plans(equipment_id=i, open_only=True)["item"].tolist() == ["replace the pipe", "ask about noise"]
    with pytest.raises(ValueError, match="does not belong"):
        db.add_service(equipment_id=i, date=ago(1), kind="Inspection", amount=1, plan_ids=[c])
    s = db.add_service(equipment_id=i, date=ago(1), kind="Inspection", amount=1, plan_ids=[a])
    assert db.get_plans(equipment_id=i, open_only=True)["item"].tolist() == ["ask about noise"]
    assert db.get_plans(equipment_id=i).query("done == 1").iloc[0]["service_id"] == s
    db.delete_service(s)                                                       # deleting the service re-opens its items
    assert len(db.get_plans(equipment_id=i, open_only=True)) == 2
    db.delete_plan(b)
    assert db.get_plans(equipment_id=i, open_only=True)["item"].tolist() == ["replace the pipe"]


def test_next_services_status(home):
    a, b, c, d = make(name="late"), make(name="soon"), make(name="later"), make(name="none")
    gone = make(name="gone")
    for eid, days in ((a, -3), (b, 10), (c, 90), (gone, 5)):
        db.set_next_service(eid, TODAY + timedelta(days=days))
    db.mark_gone(gone, "Sold", ago(1))
    db.add_plan(a, "one")
    db.add_plan(a, "two")
    en = an.enrich(db.get_equipment(), db.get_services(), TODAY)
    n = an.next_services(en, db.get_plans(), TODAY).set_index("equipment")
    assert list(n.index) == ["late", "soon", "later"]                          # most urgent first, sold item and 'none' left out
    assert n.loc["late", "status"] == "Overdue" and n.loc["late", "days_left"] == -3
    assert n.loc["soon", "status"] == "Due soon" and n.loc["later", "status"] == "Upcoming"
    assert n.loc["late", "plan_count"] == 2 and n.loc["late", "plan_items"] == "one; two" and n.loc["soon", "plan_items"] == ""


def test_next_services_empty(home):
    assert an.next_services(an.enrich(db.get_equipment(), db.get_services(), TODAY), db.get_plans(), TODAY).empty


def test_old_database_is_migrated(tmp_path, monkeypatch):
    old = tmp_path / "old.db"
    con = sqlite3.connect(old)
    con.executescript("""CREATE TABLE equipment (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, category TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Active', is_gift INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE services (id INTEGER PRIMARY KEY AUTOINCREMENT, equipment_id INTEGER NOT NULL, date TEXT NOT NULL,
        kind TEXT NOT NULL, issue TEXT, amount REAL NOT NULL DEFAULT 0, under_warranty INTEGER NOT NULL DEFAULT 0);
        INSERT INTO equipment(name,category) VALUES ('Old AC','Climate');
        INSERT INTO services(equipment_id,date,kind,issue,amount) VALUES (1,'2025-01-01','Inspection','x',10);""")
    con.commit()
    con.close()
    monkeypatch.setattr(db, "DB_PATH", str(old))
    db.init_db()
    db.init_db()                                                               # idempotent
    db.set_next_service(1, date(2030, 1, 1))
    assert db.get_one(1)["next_service_due"] == "2030-01-01"
    assert db.get_services().iloc[0]["work_done"] is None


# ---------- repair or replace ----------
def one(name="X", **kw):
    i = make(name=name, **kw)
    return i


def row(name, rise=0.05):
    return an.enrich(db.get_equipment(), db.get_services(), TODAY, rise).set_index("name").loc[name]


def visit(i, days_ago, kind="Breakdown repair", amount=100, **kw):
    return db.add_service(equipment_id=i, date=ago(days_ago), kind=kind, amount=amount, **kw)


def test_monthly_repairs_mean_sell_and_buy_new(home):
    i = one("Pump", price=6000, purchase_date=ago(730), category="Water")
    for n in range(6):
        visit(i, 20 + 50 * n, amount=100)                    # six repair visits in a year, each cheap
    r = row("Pump")
    assert r["trouble_12m"] == 6 and r["verdict"] == "Replace now"
    assert "6 times" in r["signals"] and r["action"].startswith("Sell it")
    assert r["replace_on"] == "2026-07-01"                   # next month


def test_routine_preventive_servicing_is_not_trouble(home):
    i = one("Car", price=600000, category="Vehicle", purchase_date=ago(730))
    for n in range(8):
        visit(i, 20 + 40 * n, kind="Preventive service", amount=3000)
    r = row("Car")
    assert r["trouble_12m"] == 0 and r["verdict"] == "Healthy" and r["action"] == "Keep it."


def test_repairs_costing_more_than_a_new_one_per_year(home):
    # price 20000, 2 years old, life 10 -> new costs 22,050, resale guess 20000*0.8*0.5 = 8,000, net 14,050 -> 1,405 a year
    i = one("Fridge", price=20000, purchase_date=ago(730), category="Kitchen")
    r = row("Fridge")
    assert r["repl_cost"] == pytest.approx(20000 * 1.05 ** (730 / 365.25))
    assert r["resale_value"] == pytest.approx(20000 * (1 - 730 / 365.25 / 10) * 0.5)
    assert r["new_annual_cost"] == pytest.approx((r["repl_cost"] - r["resale_value"]) / 10)
    visit(i, 30, amount=0.7 * r["new_annual_cost"])
    r = row("Fridge")
    assert r["verdict"] == "Plan replacement" and "of what a new one costs per year" in r["signals"]
    visit(i, 20, amount=0.5 * r["new_annual_cost"])
    r = row("Fridge")
    assert r["verdict"] == "Replace now" and "cost more than a new one does per year" in r["signals"]
    assert r["breakeven_months"] == pytest.approx(r["net_outlay"] / (r["repair_12m"] / 12))


def test_your_own_estimates_override_the_guesses(home):
    i = one("TV", price=30000, purchase_date=ago(730), category="Entertainment", replacement_cost=20000, resale_estimate=15000)
    r = row("TV")
    assert r["repl_cost"] == 20000 and r["resale_value"] == 15000 and r["net_outlay"] == 5000 and r["new_annual_cost"] == 5000 / 8
    visit(i, 10, amount=700)                                  # 700 >= 625 a year
    assert row("TV")["verdict"] == "Replace now"


def test_old_repairs_do_not_count_toward_this_year(home):
    i = one("Old", price=10000, purchase_date=ago(2000), category="Kitchen")
    for n in range(5):
        visit(i, 500 + n, amount=10)
    r = row("Old")
    assert r["trouble_12m"] == 0 and r["repair_12m"] == 0 and r["service_count"] == 5


def test_downtime_and_rise(home):
    i = one("Washer", price=20000, purchase_date=ago(365), category="Laundry")
    visit(i, 30, downtime_days=15, amount=10)
    assert row("Washer")["verdict"] == "Plan replacement" and "15 days" in row("Washer")["signals"]
    assert row("Washer", rise=0.20)["repl_cost"] > row("Washer", rise=0.0)["repl_cost"]


def test_replacement_is_budgeted_when_the_rules_say_so(home):
    i = one("Pump", price=6000, purchase_date=ago(730), category="Water")
    for n in range(6):
        visit(i, 20 + 50 * n, amount=100)
    en = an.enrich(db.get_equipment(), db.get_services(), TODAY, 0)
    t, d = an.forecast(en, db.get_wishlist(), pd.DataFrame(), TODAY, months=12)
    assert t.set_index("month").loc["2026-07", "replacements"] == 6000       # next month, not at the end of its life
    assert d.iloc[0]["verdict"] == "Replace now" and d.iloc[0]["sell_for"] > 0


def test_plan_replacement_lands_within_a_year(home):
    one("Ancient", price=1000, purchase_date=ago(365 * 20), category="Kitchen")             # past life, works fine
    r = row("Ancient")
    assert r["verdict"] == "Plan replacement" and r["replace_on"] == "2026-07-01"
    one("Mid", price=1000, purchase_date=ago(365 * 4 + 90), category="Computing")                # life 5 -> ~1 year left: Watch
    m = row("Mid")
    assert m["verdict"] == "Watch" and m["replace_on"] > "2026-07-01"


def test_inr_grouping():
    assert an.inr(1234567) == "₹12,34,567" and an.inr(950) == "₹950" and an.inr(None) == "–" and an.inr(-1500) == "-₹1,500"
