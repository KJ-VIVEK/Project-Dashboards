"""Equipment Tracker Dashboard.  Run: streamlit run app.py"""
import os
from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import analytics as an
import db
import expense_link as xl

st.set_page_config(page_title="Equipment Tracker", page_icon=":material/home_repair_service:", layout="wide")

ss = st.session_state
MUTED, BLUE, GREEN, AMBER, RED, VIOLET = "#898781", "#2a78d6", "#1baf7a", "#eda100", "#d6403a", "#6250d6"
DATE_MIN, DATE_MAX = date(1990, 1, 1), date(2100, 12, 31)
PAGES = ["Overview", "Equipment", "Service log", "Maintenance", "Value & insights", "Plan", "Data"]
STAR = {None: "Not rated", **{i: "★" * i + "☆" * (5 - i) for i in range(1, 6)}}


# ------------------------------------------------------------------ helpers
inr = an.inr


def num(x, fmt_="{:.1f}", dash="–"):
    return dash if x is None or x != x else fmt_.format(x)


def flash(msg, kind="success"):
    ss["_flash"] = (kind, msg)


def show_flash():
    item = ss.pop("_flash", None)
    if item:
        {"success": st.success, "error": st.error, "warning": st.warning}[item[0]](item[1])


def fk(key):
    """A form's key with a version number. A form is reset after a *successful* save by bumping the version
    (clear_on_submit would also wipe what you typed when the save fails, e.g. a wrong PIN)."""
    return f"{key}~{ss.get('_form_ver', {}).get(key, 0)}"


def fresh(key):
    v = ss.setdefault("_form_ver", {})
    v[key] = v.get(key, 0) + 1


def goto(page, view=None, eid=None, tab=None):
    ss["_goto"] = (page, view, eid, tab)
    st.rerun()


def style(fig, title, height=320):
    fig.update_layout(title=dict(text=title, font=dict(size=14)), height=height, margin=dict(l=0, r=0, t=44, b=0),
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", font=dict(color=MUTED),
                      legend=dict(orientation="h", yanchor="bottom", y=1.0, x=0))
    fig.update_xaxes(showgrid=False, linecolor=MUTED)
    fig.update_yaxes(gridcolor="rgba(137,135,129,0.18)", zeroline=False)
    return fig


def bars(df, x, y, title, color=BLUE, horizontal=False, height=320):
    if df.empty:
        st.caption(f"{title}: nothing to show yet.")
        return
    fig = go.Figure(go.Bar(x=df[y] if horizontal else df[x], y=df[x] if horizontal else df[y], marker_color=color,
                           orientation="h" if horizontal else "v",
                           hovertemplate="%{y:,.0f}<extra></extra>" if not horizontal else "%{x:,.0f}<extra></extra>"))
    if horizontal:
        fig.update_yaxes(autorange="reversed")
    st.plotly_chart(style(fig, title, height), width="stretch")


def dpick(label, value=None, key=None, help=None):
    return st.date_input(label, value=value, min_value=DATE_MIN, max_value=DATE_MAX, key=key, format="DD/MM/YYYY", help=help)


def money_in(label, key, value=None, help=None):
    return st.number_input(label, min_value=0.0, value=value, step=100.0, key=key, help=help, format="%.2f")


def choose(label, options, key, index=None, placeholder="Pick or type a new one"):
    return st.selectbox(label, options, index=index, key=key, accept_new_options=True, placeholder=placeholder)


def eq_names(en):
    return {int(r["id"]): r["name"] + (f" ({r['brand']})" if r.get("brand") else "") for r in en.to_dict("records")} if len(en) else {}


_none = lambda v: None if v is None or v != v else float(v)
MONEY = lambda label: st.column_config.NumberColumn(label, format="₹%.0f")


# ------------------------------------------------------------------ Expense Tracker link
def expense_widget(key):
    """Form fields to also record a payment as an Expense Tracker expense. Returns None or {'user','pin'}."""
    people = xl.users()
    if not people:
        return None
    on = st.checkbox("Also record this payment in the Expense Tracker", key=f"{key}_xon",
                     help="Adds one expense (tag: Equipment) to that user's Expense Tracker. Nothing else there is touched.")
    names = {u["name"]: u for u in people}
    who = st.selectbox("Expense Tracker user", list(names), key=f"{key}_xwho")
    pin = st.text_input("PIN (only if that user has one)", type="password", key=f"{key}_xpin")
    return {"user": names[who], "pin": pin} if on else None


def expense_check(link):
    """Run before saving anything, so a wrong PIN never leaves a half-done entry behind."""
    if link and link["user"]["locked"] and not xl.check_pin(link["user"]["file"], link["pin"]):
        raise ValueError("Wrong PIN for that Expense Tracker user, so nothing was saved.")


def expense_push(link, when, amount, category, note, method):
    """Returns the fields to store on our record to remember the link ({} when not linked)."""
    if not link or not amount:
        return {}
    eid = xl.add_entry(link["user"]["file"], when, amount, category, note, method or "")
    return {"expense_db": link["user"]["file"], "expense_entry_id": eid}


def unlink_widget(row, key):
    """For a record being deleted: offer to remove the Expense Tracker entry made from it. Returns True/False + pin."""
    if not row.get("expense_entry_id"):
        return False, ""
    st.caption("This record was also added to the Expense Tracker.")
    drop = st.checkbox("Also remove that expense from the Expense Tracker", key=f"{key}_xdrop")
    pin = st.text_input("PIN (only if that user has one)", type="password", key=f"{key}_xdpin") if drop else ""
    return drop, pin


def unlink_apply(row, drop, pin):
    if drop and row.get("expense_entry_id"):
        if any(u["file"] == row["expense_db"] and u["locked"] for u in xl.users()) and not xl.check_pin(row["expense_db"], pin):
            raise ValueError("Wrong PIN, so nothing was deleted.")
        xl.delete_entry(row["expense_db"], row["expense_entry_id"])


def save_files(eid, files, kind, label="", service_id=None):
    problems = []
    for f in files or []:
        try:
            db.save_attachment(eid, f.getvalue(), f.name, kind, label, service_id)
        except ValueError as e:
            problems.append(f"{f.name}: {e}")
    return problems


# ------------------------------------------------------------------ data
db.init_db()
db.backup_if_stale()
today = date.today()
eq, sv, sch, amc, wish = db.get_equipment(), db.get_services(), db.get_schedules(), db.get_amc(), db.get_wishlist()
plans = db.get_plans()
en = an.enrich(eq, sv, today, ss.get("price_rise", an.DEFAULT_RISE * 100) / 100)
nxt = an.next_services(en, plans, today)
status = an.schedule_status(sch, eq, today)
names = eq_names(eq)
live = en[~en["gone"]] if len(en) else en

if "_goto" in ss:      # jumps (from a table row, after saving) must be applied before the widgets they set exist
    _page, _view, _eid, _tab = ss.pop("_goto")
    ss["nav"] = _page
    if _view:
        ss["eq_view"] = _view
    if _eid:
        ss["sel_eq"] = _eid
    if _tab:
        ss["detail_tab"] = _tab

with st.sidebar:
    st.title(":material/home_repair_service: Equipment")
    page = st.radio("Page", PAGES, key="nav", label_visibility="collapsed")
    st.divider()
    st.caption(f"{len(live)} items in the house · data in `{os.path.relpath(db.DB_PATH, db.BASE_DIR)}`")
    if not live.empty and (n := int((status["status"] == "Overdue").sum()) if len(status) else 0):
        st.warning(f"{n} maintenance task(s) overdue", icon=":material/warning:")
    if (n := int((nxt["status"] == "Overdue").sum()) if len(nxt) else 0):
        st.error(f"{n} service(s) past the due date", icon=":material/notifications_active:")


# ------------------------------------------------------------------ forms
def equipment_form(existing=None, key="eqf"):
    """The full equipment form. Returns (fields, extras) on submit, else None."""
    e = existing or {}
    d = lambda k: (date.fromisoformat(e[k]) if e.get(k) else None)
    n = lambda k: (float(e[k]) if e.get(k) is not None and e[k] == e[k] else None)
    with st.form(key):
        st.markdown("##### What is it")
        c = st.columns(3)
        name = c[0].text_input("Name *", e.get("name", ""), placeholder="e.g. Split AC, Bedroom")
        cats = db.categories()
        cat = c[1].selectbox("Category *", cats, index=cats.index(e["category"]) if e.get("category") in cats else None,
                             accept_new_options=True, placeholder="Pick or type")
        bl = db.brands()
        brand = c[2].selectbox("Brand", bl, index=bl.index(e["brand"]) if e.get("brand") in bl else None,
                               accept_new_options=True, placeholder="Pick or type")
        c = st.columns(3)
        model, serial = c[0].text_input("Model", e.get("model") or ""), c[1].text_input("Serial number", e.get("serial_no") or "")
        ll = db.locations()
        loc = c[2].selectbox("Room / location", ll, index=ll.index(e["location"]) if e.get("location") in ll else None,
                             accept_new_options=True, placeholder="Pick or type")
        status_ = None
        if existing:
            status_ = st.selectbox("Status", db.STATUSES, index=db.STATUSES.index(e.get("status", "Active")))

        st.markdown("##### Purchase")
        c = st.columns(4)
        pdate = dpick("Purchase date", d("purchase_date") or (None if existing else today), key=f"{key}_pd")
        price = money_in("Price paid (₹)", f"{key}_price", n("price"), help="What you actually paid. Use 0 for a gift.")
        seller = c[2].text_input("Bought from", e.get("seller") or "")
        pm_opts = db.payment_methods()
        pm = c[3].selectbox("Paid with", pm_opts, index=pm_opts.index(e["payment_method"]) if e.get("payment_method") in pm_opts else None,
                            accept_new_options=True, placeholder="Pick or type")
        c = st.columns(4)
        gift = c[0].checkbox("It was a gift", bool(e.get("is_gift")))
        emi_m = c[1].number_input("EMI months", min_value=0, value=int(e["emi_months"]) if e.get("emi_months") else None, step=1)
        emi_a = c[2].number_input("EMI per month (₹)", min_value=0.0, value=n("emi_amount"), step=100.0)

        st.markdown("##### Why you bought it")
        c = st.columns([1, 2])
        reason = c[0].selectbox("Main reason", db.BUY_REASONS, index=db.BUY_REASONS.index(e["buy_reason"]) if e.get("buy_reason") in db.BUY_REASONS else None)
        why = c[1].text_area("The problem it solves", e.get("buy_why") or "", height=80,
                             placeholder="What was the need? What was the situation before?")
        alts = st.text_input("What else you considered", e.get("alternatives") or "", placeholder="Other models or options you compared")

        st.markdown("##### Warranty, life and use")
        c = st.columns(3)
        w1 = c[0].date_input("Warranty starts", d("warranty_start"), min_value=DATE_MIN, max_value=DATE_MAX, format="DD/MM/YYYY", key=f"{key}_w1")
        w2 = c[1].date_input("Warranty ends", d("warranty_end"), min_value=DATE_MIN, max_value=DATE_MAX, format="DD/MM/YYYY", key=f"{key}_w2")
        w3 = c[2].date_input("Extended warranty ends", d("ext_warranty_end"), min_value=DATE_MIN, max_value=DATE_MAX, format="DD/MM/YYYY", key=f"{key}_w3")
        c = st.columns(3)
        life = c[0].number_input("Expected life (years)", min_value=0.0, value=n("life_years"), step=0.5,
                                 help="Leave empty to use the typical life for the category.")
        freq = c[1].selectbox("How often do you use it", list(db.USE_FREQUENCY),
                              index=list(db.USE_FREQUENCY).index(e["use_frequency"]) if e.get("use_frequency") in db.USE_FREQUENCY else None)

        st.markdown("##### What it gives you")
        c = st.columns([1, 2, 1])
        rating = c[0].selectbox("Benefit rating", [None, 1, 2, 3, 4, 5], index=[None, 1, 2, 3, 4, 5].index(e.get("benefit_rating")) if e.get("benefit_rating") else 0,
                                format_func=STAR.get)
        tags = c[1].multiselect("Benefit tags", db.BENEFIT_TAGS, [t for t in (e.get("benefit_tags") or "").split(", ") if t in db.BENEFIT_TAGS])
        bval = c[2].number_input("Worth per month (₹)", min_value=0.0, value=n("benefit_value_month"), step=100.0,
                                 help="Rough value it creates each month: eating out avoided, laundry saved, time you valued.")
        bnote = st.text_input("In what way it helps", e.get("benefit_note") or "", placeholder="e.g. saves about 40 minutes every day")

        with st.expander("Vehicle details (only for vehicles)"):
            c = st.columns(3)
            reg = c[0].text_input("Registration number", e.get("reg_no") or "")
            fuel = c[1].selectbox("Fuel", db.FUEL_TYPES, index=db.FUEL_TYPES.index(e["fuel_type"]) if e.get("fuel_type") in db.FUEL_TYPES else None)
            odo = c[2].number_input("Odometer now (km)", min_value=0.0, value=n("odometer_km"), step=100.0)
        with st.expander("Replacement planning (optional: better than the automatic guess)"):
            c = st.columns(2)
            repl = c[0].number_input("What a new one would cost today (₹)", min_value=0.0, value=n("replacement_cost"), step=500.0,
                                     help="Leave empty to use the price you paid, raised by the yearly price rise on the Plan page.")
            resale = c[1].number_input("What you could sell this one for (₹)", min_value=0.0, value=n("resale_estimate"), step=500.0,
                                       help="Leave empty for a rough second-hand guess based on its age and life.")
        notes = st.text_area("Notes", e.get("notes") or "", height=70)

        extras = {}
        if not existing:
            st.markdown("##### Optional extras")
            c = st.columns(2)
            extras["files"] = c[0].file_uploader("Invoice, warranty card, photos", accept_multiple_files=True,
                                                 type=[x.strip(".") for x in sorted(db.ATTACH_EXT)], key=f"{key}_files")
            extras["file_kind"] = c[1].selectbox("These files are", db.ATTACH_KINDS)
            extras["presets"] = c[1].checkbox("Add the suggested maintenance schedule for this category", True)
            extras["link"] = expense_widget(key)
        go_ = st.form_submit_button("Save changes" if existing else "Add equipment", type="primary")
    if not go_:
        return None
    fields = dict(name=name, category=cat, brand=brand, model=model, serial_no=serial, location=loc,
                  purchase_date=pdate, price=price, seller=seller, payment_method=pm, is_gift=gift,
                  emi_months=emi_m or None, emi_amount=emi_a, buy_reason=reason, buy_why=why, alternatives=alts,
                  warranty_start=w1, warranty_end=w2, ext_warranty_end=w3, life_years=life or None, use_frequency=freq,
                  benefit_rating=rating, benefit_tags=tags, benefit_note=bnote, benefit_value_month=bval,
                  reg_no=reg, fuel_type=fuel, odometer_km=odo, notes=notes, replacement_cost=repl, resale_estimate=resale)
    if status_:
        fields["status"] = status_
    return fields, extras


def add_equipment_flow():
    got = equipment_form(None, "eq_add")
    if not got:
        return
    fields, extras = got
    try:
        expense_check(extras["link"])
        new_id = db.add_equipment(**fields)
    except ValueError as err:
        st.error(str(err))
        return
    msgs = save_files(new_id, extras["files"], extras["file_kind"])
    if extras["presets"]:
        for task, kind, months, km, cost in an.PRESETS.get(db.get_one(new_id)["category"], []):
            base_km = (fields["odometer_km"] or 0) if km else None
            db.add_schedule(equipment_id=new_id, task=task, kind=kind, interval_months=months, interval_km=km,
                            last_done=fields["purchase_date"], last_done_km=base_km, est_cost=cost)
    try:
        link = expense_push(extras["link"], fields["purchase_date"] or today, fields["price"], "Equipment",
                            f"Bought {fields['name']}", fields["payment_method"])
        if link:
            db.update_equipment(new_id, **link)
    except ValueError as err:
        msgs.append(f"Expense Tracker: {err}")
    flash(f"Added {fields['name']}." + ("  Problems: " + "; ".join(msgs) if msgs else ""), "warning" if msgs else "success")
    goto("Equipment", "Detail", new_id, "Summary")


def service_form(en_, key, fixed_id=None):
    base, key = key, fk(key)
    ids = list(names)
    with st.form(key):
        c = st.columns(3)
        eid = fixed_id if fixed_id else c[0].selectbox("Equipment *", ids, index=None, format_func=names.get, key=f"{key}_eq")
        when = dpick("Service date *", today, key=f"{key}_d")
        kind = c[2].selectbox("Kind *", db.SERVICE_KINDS)
        issue = st.text_input("What was wrong (if anything)", placeholder="e.g. not cooling, strange noise")
        work = st.text_area("What was done during this service", height=80, placeholder="e.g. gas refilled, filter cleaned, drain pipe flushed")
        c = st.columns(4)
        ptype = c[0].selectbox("Done by", db.PROVIDERS, index=None)
        pname = c[1].text_input("Service provider / technician")
        warranty = c[2].checkbox("Under warranty", help="Free or discounted because it was covered.")
        outcome = c[3].selectbox("Outcome", db.OUTCOMES, index=None)
        st.markdown("**How it was paid**")
        c = st.columns(5)
        parts = c[0].number_input("Parts (₹)", min_value=0.0, value=None, step=50.0)
        labour = c[1].number_input("Labour / visit (₹)", min_value=0.0, value=None, step=50.0)
        total = c[2].number_input("Total paid (₹)", min_value=0.0, value=None, step=50.0, help="Leave empty to use parts + labour. Use 0 if it was free.")
        pm_opts = db.payment_methods()
        pm = c[3].selectbox("Paid with", pm_opts, index=None, accept_new_options=True, placeholder="Pick or type")
        back = c[4].number_input("Reimbursed (₹)", min_value=0.0, value=None, step=50.0, help="Money you got back (insurance, claim, employer).")
        c = st.columns(3)
        down = c[0].number_input("Days without it", min_value=0.0, value=None, step=1.0)
        odo = c[1].number_input("Odometer (km, vehicles)", min_value=0.0, value=None, step=100.0)
        sched_opts = {int(r["id"]): f"{r['equipment']} — {r['task']}" for r in sch.to_dict("records")
                      if (not fixed_id or r["equipment_id"] == fixed_id)} if len(sch) else {}
        sid = c[2].selectbox("This completes the recurring task", list(sched_opts), index=None, format_func=sched_opts.get)
        st.markdown("**Next service**")
        c = st.columns(3)
        nx = c[0].date_input("Next service due", None, min_value=DATE_MIN, max_value=DATE_MAX, format="DD/MM/YYYY", key=f"{key}_nx",
                             help="You get a reminder whenever you open the app as it gets close.")
        open_plans = {int(r["id"]): (r["item"] if fixed_id else f"{r['equipment']} — {r['item']}") for r in plans.to_dict("records")
                      if r["done"] == 0 and (not fixed_id or r["equipment_id"] == fixed_id)} if len(plans) else {}
        covered = c[1].multiselect("Planned items taken care of now", list(open_plans), default=list(open_plans) if fixed_id else [],
                                   format_func=open_plans.get)
        newplans = c[2].text_area("Plans for the next service", height=80, placeholder="One per line, e.g. replace the gas pipe",
                                  help="You can keep adding to this list until the due date, on the item's Next service section.")
        notes = st.text_input("Notes")
        files = st.file_uploader("Service bill / photos", accept_multiple_files=True, key=f"{key}_f",
                                 type=[x.strip(".") for x in sorted(db.ATTACH_EXT)])
        link = expense_widget(key)
        go_ = st.form_submit_button("Add service", type="primary")
    if not go_:
        return
    try:
        if not eid:
            raise ValueError("Pick the equipment this service was for")
        if sid and sch[sch["id"] == sid].iloc[0]["equipment_id"] != eid:
            raise ValueError("That recurring task belongs to a different equipment")
        expense_check(link)
        new = db.add_service(equipment_id=eid, date=when, kind=kind, issue=issue, provider_type=ptype, provider_name=pname,
                             under_warranty=warranty, parts_cost=parts, labour_cost=labour, amount=total,
                             payment_method=pm, reimbursed=back, downtime_days=down, outcome=outcome, odometer_km=odo,
                             notes=notes, schedule_id=sid, work_done=work, next_due=nx, plan_ids=covered)
        problems = save_files(eid, files, "Service bill", issue or "", service_id=new)
        for line in newplans.splitlines():
            if line.strip():
                try:
                    db.add_plan(eid, line, when)
                except ValueError as err:
                    problems.append(f"Plan “{line.strip()}”: {err}")
        paid = db.get_service(new)["amount"]
        try:
            lk = expense_push(link, when, paid, "Equipment Service", f"{names.get(eid, 'Equipment')}: {work or issue or kind}", pm)
            if lk:
                db._update("services", db.SERVICE_COLS, new, lk, None)
        except ValueError as err:
            problems.append(f"Expense Tracker: {err}")
        flash(f"Service added ({inr(paid)})." + (" Problems: " + "; ".join(problems) if problems else ""),
              "warning" if problems else "success")
        fresh(base)
        st.rerun()
    except ValueError as err:
        st.error(str(err))


def schedule_form(key, fixed_id=None):
    base, key = key, fk(key)
    with st.form(key):
        c = st.columns(3)
        eid = fixed_id if fixed_id else c[0].selectbox("Equipment *", list(names), index=None, format_func=names.get, key=f"{key}_eq")
        task = c[1].text_input("Task *", placeholder="e.g. AC general service, change RO filter")
        kind = c[2].selectbox("Kind", db.SCHEDULE_KINDS)
        c = st.columns(5)
        months = c[0].number_input("Repeat every (months)", min_value=0.0, value=None, step=1.0)
        kms = c[1].number_input("or every (km)", min_value=0.0, value=None, step=500.0, help="For vehicles. Needs the odometer reading on the item.")
        last = c[2].date_input("Last done", None, min_value=DATE_MIN, max_value=DATE_MAX, format="DD/MM/YYYY", key=f"{key}_ld",
                               help="Empty = counted from the purchase date.")
        lastkm = c[3].number_input("Odometer then (km)", min_value=0.0, value=None, step=500.0)
        cost = c[4].number_input("Usual cost (₹)", min_value=0.0, value=None, step=100.0, help="Used in the budget forecast.")
        go_ = st.form_submit_button("Add recurring task", type="primary")
    if go_:
        try:
            db.add_schedule(equipment_id=eid, task=task, kind=kind, interval_months=months, interval_km=kms,
                            last_done=last, last_done_km=lastkm, est_cost=cost)
            flash("Recurring task added.")
            fresh(base)
            st.rerun()
        except ValueError as err:
            st.error(str(err))


def amc_form(key, fixed_id=None):
    base, key = key, fk(key)
    with st.form(key):
        c = st.columns(3)
        eid = fixed_id if fixed_id else c[0].selectbox("Equipment *", list(names), index=None, format_func=names.get, key=f"{key}_eq")
        prov = c[1].text_input("Provider")
        cost = c[2].number_input("Contract cost (₹) *", min_value=0.0, value=None, step=100.0)
        c = st.columns(4)
        s = dpick("Starts *", today, key=f"{key}_s")
        e_ = dpick("Ends *", today + timedelta(days=365), key=f"{key}_e")
        visits = c[2].number_input("Visits per year", min_value=0, value=None, step=1)
        pm = c[3].selectbox("Paid with", db.payment_methods(), index=None, accept_new_options=True, placeholder="Pick or type")
        covers = st.text_input("What it covers", placeholder="Parts, labour, gas refill…")
        link = expense_widget(key)
        go_ = st.form_submit_button("Add contract", type="primary")
    if go_:
        try:
            expense_check(link)
            new = db.add_amc(equipment_id=eid, provider=prov, start_date=s, end_date=e_, cost=cost, payment_method=pm,
                             visits_per_year=visits, covers=covers)
            lk = expense_push(link, s, cost, "Equipment Service", f"AMC: {names.get(eid, '')}", pm)
            if lk:
                db._update("amc", db.AMC_COLS, new, lk, None)
            flash("Contract added.")
            fresh(base)
            st.rerun()
        except ValueError as err:
            st.error(str(err))


def review_form(eid, key):
    base, key = key, fk(key)
    with st.form(key):
        c = st.columns([1, 1, 3])
        rating = c[0].selectbox("Rating now", [5, 4, 3, 2, 1], format_func=STAR.get)
        worth = c[1].selectbox("Was it worth it?", ["Yes", "Mostly", "Not sure", "No"])
        note = c[2].text_input("What changed or what you learned")
        go_ = st.form_submit_button("Save review", type="primary")
    if go_:
        db.add_review(eid, rating, worth, note)
        flash("Review saved.")
        fresh(base)
        st.rerun()


# ------------------------------------------------------------------ pages
def page_overview():
    if en.empty:
        st.info("No equipment yet. Open **Equipment → Add** to record your first item, or run `python seed.py` for a demo.")
        return
    spent_buy = live.loc[pd.to_datetime(live["purchase_date"]) >= pd.Timestamp(today - timedelta(days=365)), "price"].sum() if len(live) else 0
    sv12 = sv[pd.to_datetime(sv["date"]) >= pd.Timestamp(today - timedelta(days=365))] if len(sv) else sv
    spent_sv = float((sv12["amount"] - sv12["reimbursed"].fillna(0)).sum()) if len(sv12) else 0.0
    attention = (int(status["status"].isin(["Overdue", "Due soon"]).sum()) if len(status) else 0) \
        + (int(nxt["status"].isin(["Overdue", "Due soon"]).sum()) if len(nxt) else 0)
    c = st.columns(5)
    c[0].metric("Items in the house", len(live))
    c[1].metric("Bought for", inr(live["price"].sum()))
    c[2].metric("Spent on service (all time)", inr(live["service_net"].sum()))
    c[3].metric("Spent in last 12 months", inr(spent_buy + spent_sv), help="Purchases plus service, net of reimbursements.")
    c[4].metric("Need attention", attention + len(live[live["verdict"].isin(["Replace now", "Plan replacement"])]))

    st.subheader("Needs your attention")
    shown = False
    for r in (nxt[nxt["status"].isin(["Overdue", "Due soon"])] if len(nxt) else nxt).to_dict("records"):
        when = (f"{-r['days_left']} days overdue" if r["days_left"] < 0 else "today" if r["days_left"] == 0 else f"in {r['days_left']} days")
        plan = f" Planned: {r['plan_items']}." if r["plan_items"] else ""
        (st.error if r["status"] == "Overdue" else st.warning)(f"**{r['equipment']}** — service due {r['due_date']} ({when}).{plan}",
                                                              icon=":material/notifications_active:")
        shown = True
    if len(status):
        due = status[status["status"].isin(["Overdue", "Due soon"])]
        for r in due.head(8).to_dict("records"):
            left = (f"{abs(r['days_left'])} days overdue" if r["days_left"] is not None and r["days_left"] < 0
                    else f"in {r['days_left']} days" if r["days_left"] is not None else f"{num(r['km_left'], '{:,.0f}')} km")
            (st.error if r["status"] == "Overdue" else st.warning)(f"**{r['equipment']}** — {r['task']}: {left}", icon=":material/build:")
            shown = True
    for r in an.warranty_alerts(en).to_dict("records"):
        st.warning(f"**{r['name']}** warranty ends in {r['warranty_days']} days — get any issue checked now.", icon=":material/verified_user:")
        shown = True
    for r in live[live["verdict"] != "Healthy"].sort_values("verdict", key=lambda v: v.map(an.VERDICT_ORDER)).to_dict("records"):
        (st.error if r["verdict"] == "Replace now" else st.warning if r["verdict"] == "Plan replacement" else st.info)(
            f"**{r['name']}** — {r['verdict'].lower()}: {r['signals']}. {r['action']}", icon=":material/autorenew:")
        shown = True
    for r in live[live["review_due"]].head(5).to_dict("records"):
        st.info(f"**{r['name']}** — time for a “was it worth it?” review (Value & insights).", icon=":material/rate_review:")
        shown = True
    soon = wish[(wish["status"] == "Planned") & (wish["target_month"].fillna("9999") <= (today.replace(day=1) + timedelta(days=62)).strftime("%Y-%m"))] if len(wish) else wish
    for r in soon.to_dict("records"):
        st.info(f"Planned purchase: **{r['name']}** around {r['target_month']} ({inr(r['target_price'])}).", icon=":material/shopping_cart:")
        shown = True
    if not shown:
        st.success("Nothing needs attention right now.")

    c = st.columns(2)
    with c[0]:
        bars(an.purchase_spend(live, "category"), "category", "spend", "Money tied up in equipment, by category", horizontal=True)
    with c[1]:
        m = an.service_spend(sv[pd.to_datetime(sv["date"]) >= pd.Timestamp(today - timedelta(days=730))] if len(sv) else sv, "month")
        bars(m.sort_values("month") if len(m) else m, "month", "spend", "Service spend per month (last 24 months)", AMBER)


def page_equipment():
    view = st.radio("View", ["Browse", "Detail", "Add"], horizontal=True, key="eq_view", label_visibility="collapsed")
    if view == "Add":
        add_equipment_flow()
    elif view == "Browse":
        browse()
    else:
        detail()


def browse():
    if en.empty:
        st.info("Nothing here yet: use **Add**.")
        return
    c = st.columns([2, 2, 2, 2])
    q = c[0].text_input("Search", placeholder="name, brand, model…")
    cat = c[1].multiselect("Category", sorted(en["category"].unique()))
    loc = c[2].multiselect("Room", sorted(en["location"].dropna().unique()))
    stt = c[3].multiselect("Status", db.STATUSES, default=["Active", "In repair", "Stored"])
    d = en
    if q:
        hay = d[["name", "brand", "model", "serial_no"]].fillna("").agg(" ".join, axis=1).str.lower()
        d = d[hay.str.contains(q.lower(), regex=False)]
    if cat:
        d = d[d["category"].isin(cat)]
    if loc:
        d = d[d["location"].isin(loc)]
    if stt:
        d = d[d["status"].isin(stt)]
    view = d[["id", "name", "category", "brand", "location", "status", "purchase_date", "price", "age_years", "service_count",
              "service_net", "tco", "cost_per_year", "warranty_status", "verdict"]].rename(columns={
        "service_count": "services", "service_net": "service spend", "tco": "total cost", "cost_per_year": "cost / year",
        "warranty_status": "warranty", "age_years": "age (yrs)", "purchase_date": "bought"})
    st.caption("Click a row to open it.")
    sel = st.dataframe(view, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row", key="browse_tbl",
                       column_config={"id": None, "price": MONEY("price"), "service spend": MONEY("service spend"),
                                      "total cost": MONEY("total cost"), "cost / year": MONEY("cost / year"),
                                      "age (yrs)": st.column_config.NumberColumn(format="%.1f")})
    rows = [i for i in sel.selection.rows if i < len(view)]
    if rows:
        goto("Equipment", "Detail", int(view.iloc[rows[0]]["id"]), "Summary")


def detail():
    if en.empty:
        st.info("Nothing here yet: use **Add**.")
        return
    ids = list(names)
    if ss.get("sel_eq") not in ids:
        ss["sel_eq"] = ids[0]
    eid = st.selectbox("Equipment", ids, format_func=names.get, key="sel_eq")
    row = {k: (None if isinstance(v, float) and v != v else v) for k, v in en[en["id"] == eid].iloc[0].to_dict().items()}   # NaN -> None
    tab = st.radio("Section", ["Summary", "Services", "Next service", "Maintenance", "AMC", "Files", "Value", "Edit"], horizontal=True,
                   key="detail_tab", label_visibility="collapsed")
    {"Summary": tab_summary, "Services": tab_services, "Next service": tab_next_service, "Maintenance": tab_maintenance, "AMC": tab_amc,
     "Files": tab_files, "Value": tab_value, "Edit": tab_edit}[tab](eid, row)


def tab_summary(eid, r):
    st.subheader(f"{r['name']}  ·  {r['status']}")
    st.caption(" · ".join(x for x in [r["category"], r.get("brand"), r.get("model"), r.get("location")] if x))
    c = st.columns(5)
    c[0].metric("Bought", r["purchase_date"] or "–", help=r.get("seller") or None)
    c[1].metric("Price paid", inr(r["price"]), help=f"Paid with {r['payment_method']}" if r.get("payment_method") else None)
    c[2].metric("Age", f"{num(r['age_years'])} yrs")
    c[3].metric("Services", f"{r['service_count']} ({inr(r['service_net'])})")
    c[4].metric("Total cost to own", inr(r["tco"]))
    c = st.columns(5)
    c[0].metric("Cost per year", inr(r["cost_per_year"]))
    c[1].metric("Cost per use", inr(r["cost_per_use"]), help="Needs a purchase date and a usage frequency.")
    c[2].metric("Warranty", r["warranty_status"], help=f"{r['warranty_days']} days left" if r["warranty_days"] is not None else None)
    c[3].metric("Replace around", r["replace_on"] or "–", help=f"Expected life {num(r['life'])} years; see the Plan page")
    c[4].metric("Verdict", r["verdict"], help=r["signals"] or None)
    if r["verdict"] != "Healthy" and not r["gone"]:
        (st.error if r["verdict"] == "Replace now" else st.warning if r["verdict"] == "Plan replacement" else st.info)(
            f"**{r['verdict']}.** {r['signals']}. {r['action']}", icon=":material/autorenew:")
        if st.button("Open in the Plan page", key=f"toplan_{eid}"):
            ss["plan_item"] = eid
            goto("Plan")
    n_ = nxt[nxt["equipment_id"] == eid] if len(nxt) else nxt
    if len(n_):
        x = n_.iloc[0]
        st.info(f"Next service due **{x['due_date']}** ({x['status'].lower()}, {x['days_left']} days)"
                + (f" · {x['plan_count']} planned: {x['plan_items']}" if x["plan_count"] else ""), icon=":material/event:")
    st.markdown("**Why it was bought**")
    st.write(" — ".join(x for x in [r.get("buy_reason"), r.get("buy_why")] if x) or "_Not recorded._")
    if r.get("alternatives"):
        st.caption(f"Also considered: {r['alternatives']}")
    st.markdown("**What it gives you**")
    st.write(f"{STAR[int(r['benefit_rating'])] if r.get('benefit_rating') == r.get('benefit_rating') and r.get('benefit_rating') else 'Not rated'}"
             + (f"  ·  {r['benefit_tags']}" if r.get("benefit_tags") else "")
             + (f"  ·  uses it {r['use_frequency'].lower()}" if r.get("use_frequency") else "")
             + (f"  ·  worth about {inr(r['benefit_value_month'])} a month" if r.get("benefit_value_month") else ""))
    if r.get("benefit_note"):
        st.caption(r["benefit_note"])
    if r.get("category") == "Vehicle" or r.get("reg_no"):
        st.caption(f"Vehicle: {r.get('reg_no') or '–'} · {r.get('fuel_type') or '–'} · {num(r.get('odometer_km'), '{:,.0f}')} km")
    if r.get("notes"):
        st.caption(r["notes"])

    st.divider()
    if r["gone"]:
        st.info(f"{r['status']} on {r['sold_date'] or '–'}" + (f" for {inr(r['sold_value'])}" if r.get("sold_value") else ""))
        if st.button("Put it back in the house"):
            db.update_equipment(eid, status="Active", sold_date=None, sold_value=None)
            st.rerun()
    else:
        with st.expander("Sold, discarded or given away"):
            with st.form(f"gone_{eid}"):
                c = st.columns(3)
                how = c[0].selectbox("What happened", db.GONE)
                when = dpick("On", today, key=f"gone_d_{eid}")
                val = c[2].number_input("Sold for (₹)", min_value=0.0, value=None, step=100.0)
                if st.form_submit_button("Save"):
                    try:
                        db.mark_gone(eid, how, when, val)
                        flash(f"Marked as {how.lower()}.")
                        st.rerun()
                    except ValueError as err:
                        st.error(str(err))
    with st.expander("Delete this equipment", icon=":material/delete:"):
        st.caption("Removes the item with all its services, schedules, contracts, reviews and files. A backup is taken first.")
        stored = db.get_one(eid)
        drop, pin = unlink_widget(stored, f"del_eq_{eid}")
        if st.checkbox("Yes, delete it for good", key=f"delok_{eid}") and st.button("Delete equipment", type="primary", key=f"delbtn_{eid}"):
            try:
                unlink_apply(stored, drop, pin)
                db.delete_equipment(eid)
                flash(f"Deleted {r['name']}.")
                goto("Equipment", "Browse")
            except ValueError as err:
                st.error(str(err))


def services_table(d, key):
    cols = ["id", "date", "equipment", "kind", "issue", "work_done", "provider_name", "under_warranty", "amount", "reimbursed",
            "payment_method", "downtime_days", "outcome"]
    d = d[[c for c in cols if c in d.columns]].rename(columns={"provider_name": "by", "payment_method": "paid with", "issue": "what was wrong", "work_done": "what was done",
                                                                "downtime_days": "days down", "under_warranty": "warranty"})
    d["warranty"] = d["warranty"].astype(bool)
    return st.dataframe(d, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row", key=key,
                        column_config={"id": None, "amount": MONEY("paid"), "reimbursed": MONEY("reimbursed")}), d


def service_detail(sel, d):
    rows = [i for i in sel.selection.rows if i < len(d)]
    if not rows:
        return
    sid = int(d.iloc[rows[0]]["id"])
    row = db.get_service(sid)
    with st.container(border=True):
        st.markdown(f"**Service on {row['date']}** — {row['kind']}")
        if row.get("issue"):
            st.write(f"**What was wrong:** {row['issue']}")
        if row.get("work_done"):
            st.write(f"**What was done:** {row['work_done']}")
        done_here = plans[plans["service_id"] == sid] if len(plans) else plans
        if len(done_here):
            st.write("**Planned items done:** " + "; ".join(done_here["item"]))
        files = db.get_attachments(row["equipment_id"], service_id=sid)
        show_files(files, f"svcf_{sid}")
        drop, pin = unlink_widget(row, f"svc_{sid}")
        if st.checkbox("Delete this service", key=f"svcdelok_{sid}") and st.button("Delete service", key=f"svcdel_{sid}"):
            try:
                db.backup()
                unlink_apply(row, drop, pin)
                db.delete_service(sid)
                flash("Service deleted.")
                st.rerun()
            except ValueError as err:
                st.error(str(err))


def tab_services(eid, r):
    d = sv[sv["equipment_id"] == eid] if len(sv) else sv
    c = st.columns(4)
    c[0].metric("Services", len(d))
    c[1].metric("Total paid", inr(d["amount"].sum() if len(d) else 0))
    c[2].metric("Average per visit", inr(r["avg_service_cost"]))
    c[3].metric("Typical gap", f"{num(r['avg_gap_days'], '{:.0f}')} days")
    if len(d):
        sel, view = services_table(d, f"svc_tbl_eq_{eid}")
        service_detail(sel, view)
    else:
        st.caption("No services recorded yet.")
    with st.expander("Add a service", expanded=not len(d)):
        service_form(en, f"svc_add_eq_{eid}", fixed_id=eid)


def tab_next_service(eid, r):
    cur = date.fromisoformat(r["next_service_due"]) if r.get("next_service_due") else None
    if cur:
        left = (cur - today).days
        (st.error if left < 0 else st.warning if left <= an.SOON_DAYS else st.info)(
            f"Next service due **{cur:%d %b %Y}** — " + (f"{-left} days overdue" if left < 0 else "today" if left == 0 else f"in {left} days"),
            icon=":material/event:")
    else:
        st.caption("No next service date set.")
    with st.form(f"nxt_{eid}"):
        c = st.columns([2, 1, 1], vertical_alignment="bottom")
        new = c[0].date_input("Next service due", cur, min_value=DATE_MIN, max_value=DATE_MAX, format="DD/MM/YYYY", key=f"nxt_d_{eid}")
        if c[1].form_submit_button("Save date", type="primary"):
            db.set_next_service(eid, new)
            flash("Next service date saved." if new else "Next service date cleared.")
            st.rerun()
        if c[2].form_submit_button("Clear date"):
            db.set_next_service(eid, None)
            st.rerun()
    st.markdown("**Plans for the next service**")
    st.caption("Keep adding what you want done. When you log the service you can tick these off.")
    open_ = plans[(plans["equipment_id"] == eid) & (plans["done"] == 0)] if len(plans) else plans
    for p_ in open_.to_dict("records"):
        c = st.columns([6, 1], vertical_alignment="center")
        c[0].markdown(f"• {p_['item']}  <span style='color:{MUTED}'>added {p_['added']}</span>", unsafe_allow_html=True)
        if c[1].button("Remove", key=f"plan_rm_{p_['id']}"):
            db.delete_plan(p_["id"])
            st.rerun()
    if open_.empty:
        st.caption("Nothing planned yet.")
    with st.form(fk(f"plan_add_{eid}")):
        c = st.columns([5, 1], vertical_alignment="bottom")
        item = c[0].text_input("Add to the plan", placeholder="e.g. replace the drain pipe, ask about the noise")
        if c[1].form_submit_button("Add", type="primary"):
            try:
                db.add_plan(eid, item)
                fresh(f"plan_add_{eid}")
                st.rerun()
            except ValueError as err:
                st.error(str(err))
    done = plans[(plans["equipment_id"] == eid) & (plans["done"] == 1)] if len(plans) else plans
    if len(done):
        with st.expander(f"Done in earlier services ({len(done)})"):
            when = sv.set_index("id")["date"] if len(sv) else pd.Series(dtype=str)
            st.dataframe(pd.DataFrame({"planned": done["item"], "done on": done["service_id"].map(when)}), hide_index=True, width="stretch")


def tab_maintenance(eid, r):
    mine = status[status["equipment_id"] == eid] if len(status) else status
    if len(mine):
        st.dataframe(mine[["task", "kind", "last_done", "due_date", "days_left", "km_left", "status", "est_cost"]], hide_index=True,
                     width="stretch", column_config={"est_cost": MONEY("usual cost"), "km_left": st.column_config.NumberColumn("km left", format="%.0f")})
        with st.form(f"done_{eid}", clear_on_submit=True):
            c = st.columns(4)
            opts = {int(x["id"]): x["task"] for x in mine.to_dict("records")}
            sid = c[0].selectbox("Mark as done", list(opts), format_func=opts.get)
            when = dpick("Done on", today, key=f"done_d_{eid}")
            km = c[2].number_input("Odometer (km)", min_value=0.0, value=None, step=500.0)
            if st.form_submit_button("Mark done"):
                db.mark_done(sid, when, km)
                if km and km > (r.get("odometer_km") or 0):
                    db.update_equipment(eid, odometer_km=km)
                flash("Marked as done. Log the visit under Services if you paid for it.")
                st.rerun()
    else:
        st.caption("No recurring tasks yet.")
    with st.expander("Add a recurring task"):
        schedule_form(f"sch_add_{eid}", fixed_id=eid)
        presets = an.PRESETS.get(r["category"], [])
        if presets and st.button("Add the suggested tasks for " + r["category"], key=f"preset_{eid}"):
            have = set(sch[sch["equipment_id"] == eid]["task"]) if len(sch) else set()
            for task, kind, months, km, cost in presets:
                if task not in have:
                    db.add_schedule(equipment_id=eid, task=task, kind=kind, interval_months=months, interval_km=km,
                                    last_done=r["purchase_date"], last_done_km=(r.get("odometer_km") or 0) if km else None, est_cost=cost)
            st.rerun()
    own = sch[sch["equipment_id"] == eid] if len(sch) else sch
    if len(own):
        with st.expander("Pause or delete a recurring task"):
            opts = {int(x["id"]): x["task"] for x in own.to_dict("records")}
            sid = st.selectbox("Task", list(opts), format_func=opts.get, key=f"sch_pick_{eid}")
            c = st.columns(2)
            cur = bool(own[own["id"] == sid].iloc[0]["active"])
            if c[0].button("Pause" if cur else "Resume", key=f"sch_tog_{eid}"):
                db.update_schedule(sid, active=0 if cur else 1)
                st.rerun()
            if c[1].button("Delete task", key=f"sch_del_{eid}"):
                db.delete_schedule(sid)
                st.rerun()


def tab_amc(eid, r):
    mine = amc[amc["equipment_id"] == eid] if len(amc) else amc
    if len(mine):
        st.dataframe(mine[["provider", "start_date", "end_date", "cost", "visits_per_year", "payment_method", "covers"]],
                     hide_index=True, width="stretch", column_config={"cost": MONEY("cost")})
        cmp_ = an.amc_compare(mine, sv, en, today)
        for x in cmp_.to_dict("records"):
            st.info(f"{x['provider'] or 'Contract'}: {inr(x['cost_per_year'])}/year vs {inr(x['adhoc_per_year'])}/year paying per visit "
                    f"— **{x['verdict']}**.")
        opts = {int(x["id"]): f"{x['provider'] or 'Contract'} {x['start_date']}" for x in mine.to_dict("records")}
        pick = st.selectbox("Delete a contract", list(opts), index=None, format_func=opts.get, key=f"amc_pick_{eid}")
        if pick and st.button("Delete contract", key=f"amc_del_{eid}"):
            db.backup()
            db.delete_amc(pick)
            st.rerun()
    else:
        st.caption("No annual maintenance contract recorded.")
    with st.expander("Add an annual maintenance contract"):
        amc_form(f"amc_add_{eid}", fixed_id=eid)


def show_files(files, key):
    if files.empty:
        st.caption("No files.")
        return
    for a in files.to_dict("records"):
        path = db.attachment_file(a)
        c = st.columns([4, 1, 1], vertical_alignment="center")
        c[0].markdown(f"**{a['label'] or a['orig_name']}** · {a['kind']} · {a['size'] / 1024:,.0f} KB")
        if not os.path.exists(path):
            c[1].caption("file missing")
        else:
            with open(path, "rb") as fh:
                c[1].download_button("Download", fh.read(), a["orig_name"], key=f"{key}_dl{a['id']}")
            if os.path.splitext(path)[1].lower() in db.IMAGE_EXT:
                with c[0].expander("Preview"):
                    st.image(path)
        if c[2].button("Remove", key=f"{key}_rm{a['id']}"):
            db.delete_attachment(a["id"])
            st.rerun()


def tab_files(eid, r):
    show_files(db.get_attachments(eid), f"files_{eid}")
    with st.form(f"upl_{eid}", clear_on_submit=True):
        c = st.columns([2, 1, 2])
        files = c[0].file_uploader("Add files", accept_multiple_files=True, type=[x.strip(".") for x in sorted(db.ATTACH_EXT)])
        kind = c[1].selectbox("Type", db.ATTACH_KINDS)
        label = c[2].text_input("Label (optional)")
        if st.form_submit_button("Upload", type="primary"):
            problems = save_files(eid, files, kind, label)
            flash("; ".join(problems) if problems else f"Uploaded {len(files)} file(s).", "warning" if problems else "success")
            st.rerun()
    st.caption(f"Files are kept on this computer in `{os.path.relpath(db._attach_root(), db.BASE_DIR)}/{eid}/` and copied into every backup.")


def tab_value(eid, r):
    st.write(f"Rating: **{STAR[int(r['benefit_rating'])] if r.get('benefit_rating') == r.get('benefit_rating') and r.get('benefit_rating') else 'Not rated'}**"
             f"  ·  value created so far {inr(r['value_created'])}  ·  total cost {inr(r['tco'])}  ·  net {inr(r['net_benefit'])}")
    if r["review_due"]:
        st.info("This item is due for a review: has it been worth it?")
    review_form(eid, f"rev_{eid}")
    rv = db.get_reviews()
    rv = rv[rv["equipment_id"] == eid] if len(rv) else rv
    if len(rv):
        st.dataframe(rv[["date", "rating", "worth_it", "note"]], hide_index=True, width="stretch")
    st.caption("Change the benefit tags, value per month or usage frequency under **Edit**.")


def tab_edit(eid, r):
    got = equipment_form(db.get_one(eid), f"eq_edit_{eid}")
    if got:
        try:
            db.update_equipment(eid, **got[0])
            flash("Saved.")
            st.rerun()
        except ValueError as err:
            st.error(str(err))


def page_services():
    if en.empty:
        st.info("Add equipment first.")
        return
    d = sv
    cat = st.multiselect("Equipment", list(names), format_func=names.get)
    yrs = sorted(pd.to_datetime(sv["date"]).dt.year.unique(), reverse=True) if len(sv) else []
    yr = st.multiselect("Year", yrs)
    if len(d) and cat:
        d = d[d["equipment_id"].isin(cat)]
    if len(d) and yr:
        d = d[pd.to_datetime(d["date"]).dt.year.isin(yr)]
    c = st.columns(4)
    c[0].metric("Services", len(d))
    c[1].metric("Paid", inr(d["amount"].sum() if len(d) else 0))
    c[2].metric("Reimbursed or free", inr(d["reimbursed"].fillna(0).sum() if len(d) else 0))
    c[3].metric("Average per visit", inr(d["amount"].mean() if len(d) else None))
    if len(d):
        sel, view = services_table(d, "svc_tbl_all")
        service_detail(sel, view)
        bars(an.service_spend(d, "equipment").head(10), "equipment", "spend", "Where service money went (top 10)", AMBER, horizontal=True)
    else:
        st.caption("No services match.")
    with st.expander("Add a service", expanded=sv.empty):
        service_form(en, "svc_add_all")


def page_maintenance():
    if en.empty:
        st.info("Add equipment first.")
        return
    if len(nxt):
        st.subheader("Next services")
        st.dataframe(nxt[["equipment", "due_date", "days_left", "status", "plan_items"]].rename(columns={"days_left": "days left", "plan_items": "planned"}),
                     hide_index=True, width="stretch")
    if status.empty:
        st.info("No recurring tasks yet. Add them on an item's **Maintenance** section, or use the form below.")
    else:
        c = st.columns(4)
        for col, s in zip(c, ["Overdue", "Due soon", "OK", "Set last done"]):
            col.metric(s, int((status["status"] == s).sum()))
        pick = st.multiselect("Show", ["Overdue", "Due soon", "OK", "Set last done"], default=["Overdue", "Due soon", "Set last done"])
        d = status[status["status"].isin(pick)] if pick else status
        st.dataframe(d[["equipment", "task", "kind", "last_done", "due_date", "days_left", "km_left", "status", "est_cost"]],
                     hide_index=True, width="stretch",
                     column_config={"est_cost": MONEY("usual cost"), "km_left": st.column_config.NumberColumn("km left", format="%.0f")})
        due = status[status["days_left"].notna()].copy()
        due["bucket"] = pd.cut(due["days_left"], [-10**6, -1, 30, 60, 90, 10**6], labels=["Overdue", "Next 30 days", "31–60 days", "61–90 days", "Later"])
        g = due.groupby("bucket", observed=False)["est_cost"].agg(["count", "sum"]).reset_index()
        st.caption("Workload and expected cost by window")
        st.dataframe(g.rename(columns={"bucket": "When", "count": "Tasks", "sum": "Usual cost"}), hide_index=True,
                     column_config={"Usual cost": MONEY("Usual cost")})
        with st.form("quickdone", clear_on_submit=True):
            c = st.columns(4)
            opts = {int(r["id"]): f"{r['equipment']} — {r['task']}" for r in status.to_dict("records")}
            sid = c[0].selectbox("Mark a task done", list(opts), index=None, format_func=opts.get)
            when = dpick("Done on", today, key="qd_d")
            km = c[2].number_input("Odometer (km)", min_value=0.0, value=None, step=500.0)
            if st.form_submit_button("Mark done") and sid:
                db.mark_done(sid, when, km)
                flash("Marked as done. Log the visit under Service log if you paid for it.")
                st.rerun()
    with st.expander("Add a recurring task"):
        schedule_form("sch_add_all")
    st.subheader("Annual maintenance contracts")
    if len(amc):
        st.dataframe(an.amc_compare(amc, sv, en, today), hide_index=True, width="stretch",
                     column_config={"id": None, "cost_per_year": MONEY("AMC / year"), "adhoc_per_year": MONEY("Per-visit / year")})
    with st.expander("Add a contract"):
        amc_form("amc_add_all")


def page_insights():
    if live.empty:
        st.info("Add equipment first.")
        return
    t = st.tabs(["Cost of ownership", "Repair or replace", "Benefits & reviews", "Reliability", "Spend"])
    with t[0]:
        d = live.sort_values("cost_per_year", ascending=False)
        st.dataframe(d[["name", "category", "age_years", "price", "service_net", "tco", "cost_per_year", "use_frequency", "cost_per_use"]]
                     .rename(columns={"service_net": "service spend", "tco": "total cost", "cost_per_year": "cost / year",
                                      "cost_per_use": "cost / use", "age_years": "age (yrs)", "use_frequency": "used"}),
                     hide_index=True, width="stretch",
                     column_config={"price": MONEY("price"), "service spend": MONEY("service spend"), "total cost": MONEY("total cost"),
                                    "cost / year": MONEY("cost / year"), "cost / use": st.column_config.NumberColumn(format="₹%.1f"),
                                    "age (yrs)": st.column_config.NumberColumn(format="%.1f")})
        st.caption("Total cost = price + service spend (after reimbursements). Cost per use needs a usage frequency.")
        bars(d.head(10), "name", "cost_per_year", "Most expensive to own, per year (top 10)", VIOLET, horizontal=True)
    with t[1]:
        st.caption("The full decision (sell and buy new, or keep) is on the **Plan** page. Flagged items:")
        d = live[live["verdict"] != "Healthy"].sort_values("verdict", key=lambda v: v.map(an.VERDICT_ORDER))
        if d.empty:
            st.success("Everything is healthy.")
        else:
            st.dataframe(d[["name", "verdict", "signals", "age_years", "life", "price", "service_net", "replace_by"]]
                         .rename(columns={"service_net": "service spend", "age_years": "age (yrs)", "life": "life (yrs)", "replace_by": "life ends"}),
                         hide_index=True, width="stretch",
                         column_config={"price": MONEY("price"), "service spend": MONEY("service spend"),
                                        "age (yrs)": st.column_config.NumberColumn(format="%.1f"), "life (yrs)": st.column_config.NumberColumn(format="%.1f")})
        d = live.dropna(subset=["life_used_pct"]).sort_values("life_used_pct", ascending=False).head(12)
        if len(d):
            fig = go.Figure(go.Bar(x=d["life_used_pct"], y=d["name"], orientation="h",
                                   marker_color=[RED if v >= 100 else AMBER if v >= 80 else BLUE for v in d["life_used_pct"]]))
            fig.update_yaxes(autorange="reversed")
            st.plotly_chart(style(fig, "Share of expected life used (%)"), width="stretch")
    with t[2]:
        d = live[["name", "benefit_rating", "benefit_tags", "use_frequency", "benefit_value_month", "value_created", "tco", "net_benefit", "review_due"]].copy()
        d["benefit_rating"] = d["benefit_rating"].map(lambda v: STAR[int(v)] if v == v and v else "Not rated")
        st.dataframe(d.rename(columns={"benefit_rating": "rating", "benefit_tags": "helps with", "use_frequency": "used",
                                       "benefit_value_month": "worth / month", "value_created": "value so far", "tco": "total cost",
                                       "net_benefit": "net", "review_due": "review due"}),
                     hide_index=True, width="stretch",
                     column_config={"worth / month": MONEY("worth / month"), "value so far": MONEY("value so far"),
                                    "total cost": MONEY("total cost"), "net": MONEY("net")})
        low = live[(live["benefit_rating"].fillna(5) <= 2) & (live["tco"] > 0)]
        for r in low.to_dict("records"):
            st.warning(f"**{r['name']}** is rated {int(r['benefit_rating'])}/5 but has cost {inr(r['tco'])}: consider selling it.")
        due = live[live["review_due"]]
        st.subheader(f"Reviews due ({len(due)})")
        if due.empty:
            st.caption("No review is due. Items get a prompt after 6 months, then every year.")
        else:
            opts = {int(r["id"]): r["name"] for r in due.to_dict("records")}
            pick = st.selectbox("Review", list(opts), format_func=opts.get, key="rev_pick")
            review_form(pick, "rev_insights")
    with t[3]:
        b = an.brand_reliability(live)
        if b.empty:
            st.caption("Fill in brands on your equipment to compare them.")
        else:
            st.dataframe(b.rename(columns={"item_years": "item-years", "breakdowns_per_item_year": "breakdowns / item-year",
                                           "service_spend": "service spend", "avg_service_cost": "avg per visit"}),
                         hide_index=True, width="stretch",
                         column_config={"service spend": MONEY("service spend"), "avg per visit": MONEY("avg per visit"),
                                        "item-years": st.column_config.NumberColumn(format="%.1f"),
                                        "breakdowns / item-year": st.column_config.NumberColumn(format="%.2f")})
            st.caption("Small numbers of items say little: treat this as a hint, not a verdict.")
    with t[4]:
        c = st.columns(2)
        with c[0]:
            bars(an.purchase_spend(en, "year").sort_values("year"), "year", "spend", "Purchases per year")
            bars(an.purchase_spend(en, "category"), "category", "spend", "Purchases by category", horizontal=True)
        with c[1]:
            bars(an.service_spend(sv, "year").sort_values("year") if len(sv) else sv, "year", "spend", "Service spend per year", AMBER)
            bars(an.purchase_spend(en, "location"), "location", "spend", "Purchases by room", horizontal=True)


def _set_rise():
    ss["price_rise"] = ss["pr_widget"]


def page_plan():
    c = st.columns([1, 1, 2], vertical_alignment="bottom")
    c[0].number_input("Price rise per year (%)", 0.0, 30.0, float(ss.get("price_rise", an.DEFAULT_RISE * 100)), 0.5, key="pr_widget",
                      on_change=_set_rise, help="Used to guess what a new one costs today, and how prices grow in the forecast.")
    months = c[1].slider("Forecast months", 12, 60, 36, 6)

    st.subheader("Repair, or sell and buy new?")
    if live.empty:
        st.info("Add equipment first.")
    else:
        st.caption(f"A new one costs its price today minus what you could sell this one for; spread over its life, that is its yearly cost. "
                   f"If this year's breakdown repairs already cost more than that, or it needed repair or parts {an.TROUBLE_NOW}+ times in the year, "
                   f"it is cheaper to sell it and buy new. {an.TROUBLE_PLAN}+ repair visits, 2 weeks out of use, or the end of its life mean: start planning.")
        order = live.assign(_o=live["verdict"].map(an.VERDICT_ORDER)).sort_values(["_o", "repair_12m"], ascending=[True, False])
        view = order[["id", "name", "verdict", "signals", "trouble_12m", "repair_12m", "new_annual_cost", "resale_value", "repl_cost",
                      "net_outlay", "breakeven_months", "replace_on"]].rename(columns={
            "trouble_12m": "repair visits (12m)", "repair_12m": "repairs (12m)", "new_annual_cost": "new one per year",
            "resale_value": "sell for", "repl_cost": "new one costs", "net_outlay": "net cost to swap",
            "breakeven_months": "months to break even", "replace_on": "swap by", "signals": "why"})
        st.dataframe(view, hide_index=True, width="stretch", column_config={
            "id": None, "repairs (12m)": MONEY("repairs (12m)"), "new one per year": MONEY("new one per year"), "sell for": MONEY("sell for"),
            "new one costs": MONEY("new one costs"), "net cost to swap": MONEY("net cost to swap"),
            "months to break even": st.column_config.NumberColumn(format="%.0f")})
        ids = [int(i) for i in order["id"]]
        if ss.get("plan_item") not in ids:
            ss["plan_item"] = ids[0]
        eid = st.selectbox("Look at one item", ids, format_func=lambda i: f"{names[i]} — {order[order['id'] == i].iloc[0]['verdict']}", key="plan_item")
        r = order[order["id"] == eid].iloc[0].to_dict()
        {"Replace now": st.error, "Plan replacement": st.warning, "Watch": st.info, "Healthy": st.success}[r["verdict"]](
            f"**{r['verdict']}.** " + (f"{r['signals']}. " if r["signals"] else "") + r["action"])
        m = st.columns(5)
        m[0].metric("Repair visits, last 12 months", int(r["trouble_12m"]))
        m[1].metric("Spent on repairs, last 12 months", inr(r["repair_12m"]))
        m[2].metric("New one, per year", inr(r["new_annual_cost"]), help="(cost of a new one − what you'd sell this for) ÷ its life")
        m[3].metric("Sell this for about", inr(r["resale_value"]), help="Your estimate if you gave one, otherwise a rough guess from its age")
        m[4].metric("Net cost to swap", inr(r["net_outlay"]))
        with st.expander("Correct the estimates for this item"):
            with st.form(f"est_{eid}"):
                c = st.columns(3)
                nc = c[0].number_input("A new one costs today (₹)", min_value=0.0, value=_none(r.get("replacement_cost")), step=500.0)
                rs = c[1].number_input("I could sell this for (₹)", min_value=0.0, value=_none(r.get("resale_estimate")), step=500.0)
                if c[2].form_submit_button("Save estimates", type="primary"):
                    db.update_equipment(eid, replacement_cost=nc, resale_estimate=rs)
                    flash("Estimates saved.")
                    st.rerun()
        c = st.columns(3)
        has_wish = len(wish) and bool(((wish["replaces_id"] == eid) & (wish["status"] == "Planned")).any())
        if c[0].button("Add its replacement to the wishlist", disabled=has_wish, icon=":material/add_shopping_cart:",
                       help="Already on the wishlist" if has_wish else None):
            when = r["replace_on"] or (today.replace(day=1) + timedelta(days=32)).isoformat()
            db.add_wish(name=f"New {names[eid].split(' (')[0]}", category=r["category"], target_price=_none(r["repl_cost"]),
                        priority="High" if r["verdict"] == "Replace now" else "Medium", reason=r["signals"] or "Replacement",
                        target_month=when[:7], replaces_id=eid)
            flash("Added to the wishlist below.")
            st.rerun()
        if c[1].button("Sell or discard it", icon=":material/sell:"):
            goto("Equipment", "Detail", eid, "Summary")
        if c[2].button("Plan its next service", icon=":material/event:"):
            goto("Equipment", "Detail", eid, "Next service")

    st.subheader("Money to plan for")
    table, detail_ = an.forecast(en, wish, status, today, months, ss.get("price_rise", an.DEFAULT_RISE * 100) / 100)
    c = st.columns(3)
    c[0].metric("Set aside per month (next 12)", inr(an.sinking_fund(table, 12)),
                help="Replacements, planned purchases and routine maintenance in the next 12 months, divided by 12.")
    c[1].metric("Replacing in the next 12 months", inr(table["replacements"].head(12).sum()))
    c[2].metric("Maintenance in the next 12 months", inr(table["maintenance"].head(12).sum()))
    if table["total"].sum() == 0:
        st.info("Nothing forecast yet: it fills in as you add purchase dates, recurring tasks and wishlist items.")
    else:
        fig = go.Figure()
        for col, colour, label in [("replacements", RED, "Replacing old items"), ("wishlist", BLUE, "Wishlist"), ("maintenance", AMBER, "Maintenance")]:
            fig.add_bar(x=table["month"], y=table[col], name=label, marker_color=colour)
        fig.update_layout(barmode="stack")
        st.plotly_chart(style(fig, f"Expected spend, next {months} months"), width="stretch")
        yr = table.assign(year=table["month"].str[:4]).groupby("year")[["replacements", "wishlist", "maintenance", "total"]].sum().reset_index()
        st.dataframe(yr, hide_index=True, width="stretch",
                     column_config={k: MONEY(k) for k in ["replacements", "wishlist", "maintenance", "total"]})
        st.caption("A replacement is budgeted when the rules above say so (now, within a year, or at the end of its life) at its cost today "
                   "plus the yearly price rise. Money from selling the old one is not subtracted here.")
    if len(detail_):
        with st.expander(f"Replacements expected ({len(detail_)})"):
            st.dataframe(detail_.sort_values("replace_by"), hide_index=True, width="stretch",
                         column_config={"estimated_cost": MONEY("estimated cost"), "sell_for": MONEY("sell for")})

    st.subheader("Wishlist")
    with st.form(fk("wish_add")):
        c = st.columns(4)
        name = c[0].text_input("What do you want to buy *")
        cats = db.categories()
        cat = c[1].selectbox("Category", cats, index=None, accept_new_options=True, placeholder="Pick or type")
        price = c[2].number_input("Target price (₹)", min_value=0.0, value=None, step=500.0)
        prio = c[3].selectbox("Priority", db.PRIORITIES, index=1)
        c = st.columns([1, 1, 2])
        months_list = [""] + [(today.replace(day=1) + timedelta(days=31 * i)).strftime("%Y-%m") for i in range(61)]
        months_list = ["No date"] + list(dict.fromkeys(m for m in months_list if m))
        tm = c[0].selectbox("Target month", months_list)
        repl_opts = {int(r["id"]): names.get(int(r["id"])) for r in live.to_dict("records")} if len(live) else {}
        repl = c[1].selectbox("Replaces", list(repl_opts), index=None, format_func=repl_opts.get)
        why = c[2].text_input("Why")
        if st.form_submit_button("Add to wishlist", type="primary"):
            try:
                db.add_wish(name=name, category=cat, target_price=price, priority=prio, reason=why,
                            target_month=None if tm == "No date" else tm, replaces_id=repl)
                flash("Added to the wishlist.")
                fresh("wish_add")
                st.rerun()
            except ValueError as err:
                st.error(str(err))
    if len(wish):
        w = wish.copy()
        w["replaces"] = w["replaces_id"].map(lambda i: names.get(int(i)) if i == i and i else None)
        st.dataframe(w[["name", "category", "target_price", "priority", "target_month", "replaces", "reason", "status"]], hide_index=True,
                     width="stretch", column_config={"target_price": MONEY("target price")})
        planned = wish[wish["status"] == "Planned"]
        if len(planned):
            opts = {int(r["id"]): r["name"] for r in planned.to_dict("records")}
            pick = st.selectbox("Act on a planned item", list(opts), index=None, format_func=opts.get, key="wish_pick")
            if pick:
                w1 = planned[planned["id"] == pick].iloc[0]
                with st.form(f"buy_{pick}"):
                    st.markdown(f"**I bought it:** {w1['name']}")
                    c = st.columns(4)
                    pd_ = dpick("Purchase date", today, key=f"buy_d_{pick}")
                    pr = c[1].number_input("Price paid (₹)", min_value=0.0, value=float(w1["target_price"]) if w1["target_price"] == w1["target_price"] and w1["target_price"] else None, step=100.0)
                    pm = c[2].selectbox("Paid with", db.payment_methods(), index=None, accept_new_options=True, placeholder="Pick or type")
                    seller = c[3].text_input("Bought from")
                    link = expense_widget(f"buy_{pick}")
                    if st.form_submit_button("Move to my equipment", type="primary"):
                        try:
                            expense_check(link)
                            new_id = db.buy_wish(pick, purchase_date=pd_, price=pr, payment_method=pm, seller=seller)
                            lk = expense_push(link, pd_, pr, "Equipment", f"Bought {w1['name']}", pm)
                            if lk:
                                db.update_equipment(new_id, **lk)
                            flash(f"{w1['name']} is now in your equipment. Add the brand, warranty and a rating there.")
                            goto("Equipment", "Detail", new_id, "Edit")
                        except ValueError as err:
                            st.error(str(err))
                c = st.columns(2)
                if c[0].button("Drop it", key=f"wdrop_{pick}"):
                    db.update_wish(pick, status="Dropped")
                    st.rerun()
                if c[1].button("Delete", key=f"wdel_{pick}"):
                    db.delete_wish(pick)
                    st.rerun()


def page_data():
    c = st.columns(3)
    c[0].metric("Database", f"{os.path.getsize(db.DB_PATH) / 1024:,.0f} KB" if os.path.exists(db.DB_PATH) else "–")
    files = db.get_attachments()
    c[1].metric("Attached files", len(files))
    c[2].metric("Files size", f"{files['size'].sum() / 1024 / 1024:,.1f} MB" if len(files) else "0 MB")
    if st.button("Back up now", icon=":material/backup:"):
        flash(f"Backed up to {os.path.relpath(db.backup(), db.BASE_DIR)}")
        st.rerun()
    st.caption("A snapshot is taken automatically once a day and before every delete. Attached files are copied into "
               f"`{os.path.relpath(db.BACKUP_DIR, db.BASE_DIR)}/` too, and are never removed from there.")
    snaps = db.list_backups()
    with st.expander(f"Restore from a backup ({len(snaps)} available)"):
        if not snaps:
            st.caption("No backups yet.")
        else:
            opts = {s["file"]: f"{s['taken']:%d %b %Y, %H:%M}  ·  {s['size'] / 1024:,.0f} KB" for s in snaps}
            pick = st.selectbox("Backup", list(opts), format_func=opts.get)
            if st.checkbox("Replace the current data with this backup (the current data is backed up first)") and st.button("Restore", type="primary"):
                try:
                    safety = db.restore(pick)
                    flash(f"Restored. Your previous data is saved as {os.path.basename(safety)}.")
                    st.rerun()
                except ValueError as err:
                    st.error(str(err))
    st.subheader("Export")
    c = st.columns(4)
    for col, (label, frame) in zip(c, [("Equipment", eq), ("Services", sv), ("Maintenance tasks", sch), ("Wishlist", wish)]):
        col.download_button(f"{label} (CSV)", frame.to_csv(index=False).encode(), f"{label.lower().replace(' ', '_')}.csv",
                            disabled=frame.empty, key=f"exp_{label}")
    st.caption("Exports are plain files with your own data: keep them private.")


def reminder_banner():
    """On every page except Overview (which lists them in full): the services that are due or overdue."""
    d = nxt[nxt["status"].isin(["Overdue", "Due soon"])] if len(nxt) else nxt
    if d.empty:
        return
    bits = [f"**{r['equipment']}** " + (f"{-r['days_left']} days overdue" if r["days_left"] < 0 else "today" if r["days_left"] == 0
                                        else f"in {r['days_left']} days") + (f" ({r['plan_count']} planned)" if r["plan_count"] else "")
            for r in d.to_dict("records")]
    st.warning("Service due: " + " · ".join(bits), icon=":material/notifications_active:")


show_flash()
if page != "Overview":
    reminder_banner()
{"Overview": page_overview, "Equipment": page_equipment, "Service log": page_services, "Maintenance": page_maintenance,
 "Value & insights": page_insights, "Plan": page_plan, "Data": page_data}[page]()
