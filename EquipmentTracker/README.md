# 🛠️ Equipment Tracker

Everything you own that needs buying, servicing or replacing: AC, washing machine, laptop, water purifier, even the car.
For each item it records **why you bought it, what it cost, every service and how it was paid, and what it gives you**,
then uses that to tell you what to service next and what to budget for.

One household database (no users, no PIN), a folder of attached bills, and a Streamlit app.

## 🚀 Run

```bash
cd EquipmentTracker
../.venv/bin/streamlit run app.py        # http://localhost:8505
```

Try it with made-up data first (it never touches your real data):

```bash
../.venv/bin/python seed.py              # creates demo_data/equipment.db
EQUIPMENT_DB=demo_data/equipment.db ../.venv/bin/streamlit run app.py
```

## 📑 Pages

| Page | What it does |
|---|---|
| **Overview** | Items, money tied up, spend in the last 12 months, and one list of what needs attention: overdue or due maintenance, warranties ending, items to replace, reviews due, planned purchases |
| **Equipment** | Browse and filter everything; open an item to see its summary, services, recurring tasks, AMC, files, value and to edit it |
| **Service log** | Every service across all items, filtered by item or year, with spend charts |
| **Maintenance** | Next services with their plans, overdue / due soon / OK, workload and cost by window, mark tasks done, annual maintenance contracts |
| **Value & insights** | Cost of ownership, repair-or-replace, benefit ratings and reviews, brand reliability, spend by year / category / room |
| **Plan** | **Repair, or sell and buy new?** for every item, with the numbers behind the answer and one-click actions; then a month-by-month forecast of replacements, wishlist and maintenance, a "set aside per month" figure, and the wishlist |
| **Data** | Back up now, restore, export CSV |

## 🧾 What is recorded

- **The item:** name, category, brand, model, serial, room, status (Active, In repair, Stored, Sold, Discarded, Gifted).
- **Purchase:** date, price, seller, how paid (credit/debit card, UPI, cash, net banking, EMI, cheque, wallet, trade-in, gift), EMI months and amount.
- **Why:** the main reason, the problem it solves, what else you considered.
- **Warranty:** start, end, extended warranty end.
- **Service (many per item):** date, kind (preventive, breakdown, part/consumable, inspection), what was done, who did it, under warranty or not, parts and labour, total paid, how paid, reimbursed, days without it, outcome, odometer, bill files.
- **Next service:** each item can have a *next service due* date and a list of *plans for the next service* ("replace the drain pipe", "ask about the noise"). Keep adding to the list on the item's **Next service** section until the date arrives. When you log the service, tick off the plans it covered; the ones you did not tick stay on the list. A service also records *what was wrong* and *what was done* separately.
- **Recurring tasks:** "AC service every 6 months", "service every 5,000 km", "insurance renewal every year", with the usual cost. Suggested tasks are added per category and you can edit them.
- **Annual maintenance contracts**, compared with paying per visit.
- **What it gives you:** a 1–5 rating, benefit tags, how often you use it (daily, alternate days, twice a week, weekly, bi-weekly, monthly, a few times a year), a rough rupee value per month and a note. Periodic "was it worth it?" reviews are kept as history.
- **Vehicles:** registration, fuel, odometer. Recurring tasks can repeat by months, by km, or both.

## 🔔 Reminders

A service is **Due soon** within 30 days of its due date and **Overdue** after it. You are reminded every time you open the app: a banner on every page, the full list (with the planned items) on **Overview**, and a red note in the sidebar once one is overdue. Logging the service that was due (within 14 days of the date, or after it) closes the reminder, unless you set a new next-service date in the same form. An extra visit well before the date does not close it. Deleting a service re-opens the plan items it had ticked off.

## 🧮 How the numbers work

- **Total cost to own** = price + service spend (after reimbursements) − sale value if sold. **Cost per year** divides that by the years owned; **cost per use** uses the usage frequency.
- **Repair or replace** (Plan page). A new one costs `what a new one costs today − what you could sell this one for`; spread over its expected life, that is **its yearly cost**. "A new one costs today" is your own estimate if you gave one, otherwise the price you paid raised by the yearly price rise (set on the Plan page, default 5%). "Sell for" is your own estimate, otherwise a rough guess: price × share of life left × 50%. Then, looking at the last 12 months only:
  - **Replace now (sell and buy new):** breakdown repairs cost more than that yearly cost; or it needed repair or parts **6+ times** (a monthly-repair item); or repairs so far are 50% of the price.
  - **Plan replacement (start saving):** 3+ repair visits; 14+ days out of use; repairs at 60% of the yearly cost of a new one; or past its expected life. It is budgeted within a year, or at the end of its life if that comes first.
  - **Watch:** 2 repair visits, or within 20% of the end of its life.
  - Routine **preventive services do not count** as trouble: a car serviced every 6 months stays healthy. Repairs older than a year are ignored for the rules but still count in the total cost.
  - The page also shows **months to break even**: how long, at this year's repair spending, until keeping it has cost as much as swapping it.
- **Maintenance** is due from the last time it was done (or the purchase date if never). Within 30 days or 500 km is "due soon".
- **Forecast:** each item is replaced when the rules above say so (**Replace now** next month, **Plan replacement** within a year, otherwise at the end of its life) at what a new one costs today plus the yearly price rise; plus the wishlist in its target month and every recurring task's usual cost. Money from selling the old one is not subtracted.
- **Review:** the first "was it worth it?" prompt comes at 6 months, then yearly.

Every number is derived; nothing is stored twice.

## 📎 Attached files

Bills, warranty cards, photos and manuals (PDF, images, Office files, up to 25 MB each) are stored on disk in `data/attachments/<item id>/`. The database keeps only the file name. Removing an item removes its files, after a backup.

## 🔗 Expense Tracker link (optional)

When you add equipment, a service or a contract, tick **Also record this payment in the Expense Tracker** and pick the user. One expense is added to that user's Expense Tracker (type: variable, tag `Equipment`, category `Equipment` or `Equipment Service`, same payment method). It only adds a row to the existing `entries` table: nothing else there is changed. If that user has a PIN, you are asked for it each time (it is checked, never stored). Deleting the record offers to remove the linked expense, but only entries that still carry the `Equipment` tag. The Expense Tracker folder is read from `../ExpenseTracker/data`; set `EXPENSE_DATA_DIR` if yours is elsewhere. An EMI purchase records the full price once on the purchase date.

## 💾 Backups

A snapshot is taken once a day and before every delete (`backups/equipment/`). Attached files are copied to `backups/equipment-files/` and never removed from there, so a restore brings back files you deleted by mistake. Restoring first backs up the current data. `python backup.py` backs up on demand, and `../push.sh` calls it.

Settings through environment variables: `EQUIPMENT_DB`, `EQUIPMENT_BACKUP_DIR`, `EQUIPMENT_ATTACH_DIR`, `EXPENSE_DATA_DIR`.

## 🧪 Tests

```bash
cd .. && .venv/bin/python -m pytest EquipmentTracker -q
```

`test_equipment.py` covers the data layer, files, backups, the Expense Tracker link and every calculation; `test_app.py` drives the real app on the demo data, including the forms.

## 📁 Files

```
app.py            the Streamlit app
db.py             database, files, backups
analytics.py      cost of ownership, verdicts, maintenance, forecast
expense_link.py   optional bridge to the Expense Tracker
seed.py           made-up demo data
backup.py         snapshot from the command line
```
