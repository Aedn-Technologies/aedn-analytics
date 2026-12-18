"""Load the monthly budget into hotel.budget_monthly (enables budget columns everywhere).

Fill in config\\budget.csv (template: docs\\budget_template.csv - copy it to config the first time) - one row per month:
    month,paid_room_nights,comp_hu_pct,room_revenue,adr,total_revenue
    2026-06,4500,4.0,2300000,511.11,2600000
Blank cells are allowed. Re-running replaces those months.

    python load_budget.py                       # reads C:\\OperaAnalytics\\config\\budget.csv
    python load_budget.py --file D:\\budget.csv
"""
import argparse
import csv
import os
from datetime import date

from common import BASE_DIR, pg_connect

import settings as APPSET  # v9
RESORT = APPSET.default_code()


def val(x):
    x = (x or "").replace(",", "").replace("$", "").replace("%", "").strip()
    return float(x) if x else None


ap = argparse.ArgumentParser()
ap.add_argument("--file", default=str(BASE_DIR / "config" / "budget.csv"))
a = ap.parse_args()
rows = []
with open(a.file, newline="", encoding="utf-8-sig") as f:
    for r in csv.DictReader(f):
        if not (r.get("month") or "").strip():
            continue
        y, m = map(int, r["month"].strip()[:7].split("-"))
        rows.append((RESORT, date(y, m, 1), val(r.get("paid_room_nights")), val(r.get("comp_hu_pct")),
                     val(r.get("room_revenue")), val(r.get("adr")), val(r.get("total_revenue"))))
with pg_connect() as pg, pg.cursor() as c:
    for r in rows:
        c.execute("""INSERT INTO hotel.budget_monthly (resort, month, budget_paid_room_nights, budget_comp_hu_pct,
                       budget_room_revenue, budget_adr, budget_total_revenue)
                     VALUES (%s, %s, %s, %s, %s, %s, %s)
                     ON CONFLICT (resort, month) DO UPDATE SET budget_paid_room_nights = EXCLUDED.budget_paid_room_nights,
                       budget_comp_hu_pct = EXCLUDED.budget_comp_hu_pct, budget_room_revenue = EXCLUDED.budget_room_revenue,
                       budget_adr = EXCLUDED.budget_adr, budget_total_revenue = EXCLUDED.budget_total_revenue""", r)
    pg.commit()
print(f"Loaded {len(rows)} budget months for {RESORT}.")
