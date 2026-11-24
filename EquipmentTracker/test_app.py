"""Run the real Streamlit app on the demo data and make sure every page and tab renders without an error."""
import os
from datetime import date, timedelta

import pytest
from streamlit.testing.v1 import AppTest

import db
import expense_link as xl
import seed

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")


@pytest.fixture
def demo(tmp_path, monkeypatch):
    monkeypatch.setattr(xl, "EXPENSE_DATA_DIR", str(tmp_path / "no-expense"))
    seed.seed(str(tmp_path / "demo" / "equipment.db"))          # also points db.DB_PATH / BACKUP_DIR at the demo folder
    monkeypatch.setattr(db, "ATTACH_DIR", "")
    return tmp_path


def run(at):
    at.run(timeout=60)
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_every_page_renders(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    for page in ["Overview", "Equipment", "Service log", "Maintenance", "Value & insights", "Plan", "Data"]:
        at.radio(key="nav").set_value(page)
        run(at)


def test_every_equipment_section_renders(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    at.radio(key="nav").set_value("Equipment")
    run(at)
    for view in ["Browse", "Add", "Detail"]:
        at.radio(key="eq_view").set_value(view)
        run(at)
    for ident in db.get_equipment()["id"]:
        at.selectbox(key="sel_eq").set_value(int(ident))
        for tab in ["Summary", "Services", "Next service", "Maintenance", "AMC", "Files", "Value", "Edit"]:
            at.radio(key="detail_tab").set_value(tab)
            run(at)


def test_empty_database_renders(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "e" / "equipment.db"))
    monkeypatch.setattr(db, "BACKUP_DIR", str(tmp_path / "b"))
    monkeypatch.setattr(db, "ATTACH_DIR", "")
    monkeypatch.setattr(xl, "EXPENSE_DATA_DIR", str(tmp_path / "none"))
    at = run(AppTest.from_file(APP, default_timeout=60))
    for page in ["Overview", "Equipment", "Service log", "Maintenance", "Value & insights", "Plan", "Data"]:
        at.radio(key="nav").set_value(page)
        run(at)
    at.radio(key="nav").set_value("Equipment")
    run(at)
    for view in ["Add", "Detail", "Browse"]:
        at.radio(key="eq_view").set_value(view)
        run(at)


def test_add_equipment_through_the_form(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    at.radio(key="nav").set_value("Equipment")
    run(at)
    at.radio(key="eq_view").set_value("Add")
    run(at)
    form = [t for t in at.text_input if t.label == "Name *"][0]
    form.set_value("Test Heater")
    [s for s in at.selectbox if s.label == "Category *"][0].set_value("Climate")
    at.number_input(key="eq_add_price").set_value(5000.0)
    [b for b in at.button if b.label == "Add equipment"][0].click()
    run(at)
    names = db.get_equipment()["name"].tolist()
    assert "Test Heater" in names
    new = db.get_equipment().query("name == 'Test Heater'").iloc[0]
    assert new["price"] == 5000 and not db.get_schedules().query(f"equipment_id == {new['id']}").empty   # category preset added
    assert at.radio(key="eq_view").value == "Detail"


def _expense_db(path):
    import sqlite3
    d = path / "exp"
    d.mkdir()
    con = sqlite3.connect(d / "abc.db")
    con.executescript("""CREATE TABLE entries (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, type TEXT NOT NULL,
        category TEXT NOT NULL, amount REAL NOT NULL, note TEXT DEFAULT '', tag TEXT DEFAULT '', fixed_item_id INTEGER, method TEXT DEFAULT '');
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT); INSERT INTO meta VALUES ('name','Asha');""")
    con.commit()
    con.close()
    return str(d), str(d / "abc.db")


def _submit(at, label):
    [b for b in at.button if b.label == label][0].click()
    run(at)


def test_service_with_expense_link_and_file(demo, monkeypatch):
    import sqlite3
    folder, file = _expense_db(demo)
    monkeypatch.setattr(xl, "EXPENSE_DATA_DIR", folder)
    at = run(AppTest.from_file(APP, default_timeout=60))
    at.radio(key="nav").set_value("Service log")
    run(at)
    at.selectbox(key="svc_add_all~0_eq").set_value(int(db.get_equipment().query("name == 'Work Laptop'").iloc[0]["id"]))
    at.number_input[[n.label for n in at.number_input].index("Parts (₹)")].set_value(1200.0)
    at.number_input[[n.label for n in at.number_input].index("Labour / visit (₹)")].set_value(300.0)
    at.checkbox(key="svc_add_all~0_xon").set_value(True)
    before = len(db.get_services())
    _submit(at, "Add service")
    assert len(db.get_services()) == before + 1
    s = db.get_services().iloc[0]
    assert s["amount"] == 1500 and s["expense_entry_id"] and s["expense_db"] == "abc.db"
    row = sqlite3.connect(file).execute("SELECT category,amount,tag,type FROM entries").fetchall()
    assert row == [("Equipment Service", 1500.0, "Equipment", "variable")]


def test_wrong_pin_saves_nothing(demo, monkeypatch):
    import hashlib
    import sqlite3
    folder, file = _expense_db(demo)
    salt = "11" * 16
    con = sqlite3.connect(file)
    con.executemany("INSERT INTO meta VALUES (?,?)", [("pin_salt", salt), ("pin_hash", hashlib.pbkdf2_hmac("sha256", b"1234", bytes.fromhex(salt), 100_000).hex())])
    con.commit()
    con.close()
    monkeypatch.setattr(xl, "EXPENSE_DATA_DIR", folder)
    at = run(AppTest.from_file(APP, default_timeout=60))
    at.radio(key="nav").set_value("Service log")
    run(at)
    at.selectbox(key="svc_add_all~0_eq").set_value(int(db.get_equipment().iloc[0]["id"]))
    at.number_input[[n.label for n in at.number_input].index("Total paid (₹)")].set_value(500.0)
    at.checkbox(key="svc_add_all~0_xon").set_value(True)
    at.text_input(key="svc_add_all~0_xpin").set_value("0000")
    before = len(db.get_services())
    _submit(at, "Add service")
    assert len(db.get_services()) == before and any("Wrong PIN" in e.value for e in at.error)
    assert sqlite3.connect(file).execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 0
    at.text_input(key="svc_add_all~0_xpin").set_value("1234")
    _submit(at, "Add service")
    assert len(db.get_services()) == before + 1
    assert sqlite3.connect(file).execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 1


def test_buy_a_wishlist_item(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    at.radio(key="nav").set_value("Plan")
    run(at)
    wishes = db.get_wishlist()
    pick = int(wishes[wishes["name"] == "Robot Vacuum"].iloc[0]["id"])
    at.selectbox(key="wish_pick").set_value(pick)
    run(at)
    _submit(at, "Move to my equipment")
    assert db.get_wishlist().query("name == 'Robot Vacuum'").iloc[0]["status"] == "Bought"
    assert db.get_equipment().query("name == 'Robot Vacuum'").iloc[0]["price"] == 22000
    assert at.radio(key="nav").value == "Equipment" and at.radio(key="detail_tab").value == "Edit"


def test_delete_equipment_from_the_app(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    at.radio(key="nav").set_value("Equipment")
    run(at)
    at.radio(key="eq_view").set_value("Detail")
    run(at)
    eid = int(at.selectbox(key="sel_eq").value)
    at.checkbox(key=f"delok_{eid}").set_value(True)
    run(at)
    n = len(db.get_equipment())
    [b for b in at.button if b.label == "Delete equipment"][0].click()
    run(at)
    assert len(db.get_equipment()) == n - 1 and at.radio(key="eq_view").value == "Browse"


def test_service_form_saves_work_next_date_and_plans(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    at.radio(key="nav").set_value("Equipment")
    run(at)
    ac = int(db.get_equipment().query("name == 'Split AC, Bedroom'").iloc[0]["id"])
    at.radio(key="eq_view").set_value("Detail")
    run(at)
    at.selectbox(key="sel_eq").set_value(ac)
    at.radio(key="detail_tab").set_value("Services")
    run(at)
    key = f"svc_add_eq_{ac}~0"
    [t_ for t_ in at.text_area if t_.label == "What was done during this service"][0].set_value("Pipe replaced, filter cleaned")
    [t_ for t_ in at.text_area if t_.label == "Plans for the next service"][0].set_value("Check the gas level\nClean the outdoor unit")
    at.date_input(key=f"{key}_nx").set_value(date.today() + timedelta(days=180))
    at.number_input[[n.label for n in at.number_input].index("Total paid (₹)")].set_value(900.0)
    _submit(at, "Add service")
    s = db.get_services().iloc[0]
    assert s["work_done"] == "Pipe replaced, filter cleaned"
    open_ = db.get_plans(equipment_id=ac, open_only=True)["item"].tolist()
    assert open_ == ["Check the gas level", "Clean the outdoor unit"]                    # the two demo plans were ticked off
    assert db.get_one(ac)["next_service_due"] == (date.today() + timedelta(days=180)).isoformat()
    assert len(db.get_plans(equipment_id=ac)) == 4 and (db.get_plans(equipment_id=ac)["service_id"] == s["id"]).sum() == 2


def test_reminders_show_on_open(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    text = " ".join(w.value for w in at.error) + " " + " ".join(w.value for w in at.warning)
    assert "Top-load Washing Machine" in text and "5 days overdue" in text and "Get the drum bearing" in text   # Overview list
    assert "Split AC, Bedroom" in text and "in 12 days" in text and "Replace the drain pipe" in text
    at.radio(key="nav").set_value("Service log")
    run(at)
    banner = " ".join(w.value for w in at.warning)
    assert "Service due" in banner and "Top-load Washing Machine" in banner and "5 days overdue" in banner


def test_plans_can_be_added_until_the_due_date(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    at.radio(key="nav").set_value("Equipment")
    run(at)
    at.radio(key="eq_view").set_value("Detail")
    run(at)
    ac = int(db.get_equipment().query("name == 'Split AC, Bedroom'").iloc[0]["id"])
    at.selectbox(key="sel_eq").set_value(ac)
    at.radio(key="detail_tab").set_value("Next service")
    run(at)
    [t_ for t_ in at.text_input if t_.label == "Add to the plan"][0].set_value("Look at the water leak")
    _submit(at, "Add")
    assert "Look at the water leak" in db.get_plans(equipment_id=ac, open_only=True)["item"].tolist()


def _plan_page(at, item=None):
    at.radio(key="nav").set_value("Plan")
    run(at)
    if item:
        at.selectbox(key="plan_item").set_value(int(db.get_equipment().query(f"name == '{item}'").iloc[0]["id"]))
        run(at)
    return at


def test_plan_page_says_sell_and_buy_new_for_the_repeat_offender(demo):
    at = _plan_page(run(AppTest.from_file(APP, default_timeout=60)))
    washer = int(db.get_equipment().query("name == 'Top-load Washing Machine'").iloc[0]["id"])
    assert at.selectbox(key="plan_item").value == washer                   # most urgent item first (biggest repair bill)
    at = _plan_page(at, "Water Pump")
    text = " ".join(e.value for e in at.error)
    assert "Replace now" in text and "Sell it" in text and "7 times" in text
    at = _plan_page(at, "Mixer Grinder")
    assert any("Keep it" in s.value for s in at.success)


def test_plan_page_adds_the_replacement_to_the_wishlist(demo):
    at = _plan_page(run(AppTest.from_file(APP, default_timeout=60)), "Water Pump")
    pump = int(db.get_equipment().query("name == 'Water Pump'").iloc[0]["id"])
    before = len(db.get_wishlist())
    _submit(at, "Add its replacement to the wishlist")
    w = db.get_wishlist().query("name == 'New Water Pump'")
    assert len(db.get_wishlist()) == before + 1 and w.iloc[0]["replaces_id"] == pump and w.iloc[0]["priority"] == "High"
    assert w.iloc[0]["target_price"] > 6500 and w.iloc[0]["status"] == "Planned"
    btn = [b for b in at.button if b.label == "Add its replacement to the wishlist"][0]
    assert btn.disabled                                                    # no duplicates
    at = _plan_page(at, "Top-load Washing Machine")                        # this one already has a planned replacement
    assert [b for b in at.button if b.label == "Add its replacement to the wishlist"][0].disabled


def test_plan_page_estimates_change_the_decision(demo):
    at = _plan_page(run(AppTest.from_file(APP, default_timeout=60)), "Water Pump")
    pump = int(db.get_equipment().query("name == 'Water Pump'").iloc[0]["id"])
    [n for n in at.number_input if n.label == "A new one costs today (₹)"][0].set_value(5000.0)
    [n for n in at.number_input if n.label == "I could sell this for (₹)"][0].set_value(1000.0)
    _submit(at, "Save estimates")
    e = db.get_one(pump)
    assert e["replacement_cost"] == 5000 and e["resale_estimate"] == 1000
    at = _plan_page(run(AppTest.from_file(APP, default_timeout=60)), "Water Pump")
    assert "₹4,000" in [m.value for m in at.metric]                        # net cost to swap = 5,000 - 1,000


def test_price_rise_is_remembered_across_pages(demo):
    at = _plan_page(run(AppTest.from_file(APP, default_timeout=60)))
    at.number_input(key="pr_widget").set_value(12.0)
    run(at)
    at.radio(key="nav").set_value("Overview")
    run(at)
    assert at.session_state["price_rise"] == 12.0


def test_summary_shows_the_recommendation(demo):
    at = run(AppTest.from_file(APP, default_timeout=60))
    at.radio(key="nav").set_value("Equipment")
    run(at)
    at.radio(key="eq_view").set_value("Detail")
    run(at)
    at.selectbox(key="sel_eq").set_value(int(db.get_equipment().query("name == 'Water Pump'").iloc[0]["id"]))
    run(at)
    assert any("Replace now" in e.value and "Sell it" in e.value for e in at.error)
    _submit(at, "Open in the Plan page")
    assert at.radio(key="nav").value == "Plan"
