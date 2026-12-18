"""Compare the new monthly reports with the hand-built workbooks for one month (default October 2026).

    python check_monthly.py                 # October 2026, against the figures in your workbooks
    python check_monthly.py --month 2026-09 # any month: prints our figures only

Reads the warehouse only (night-audit figures). Prints each figure next to the workbook's and the difference.
Any difference is listed so it can be explained before the reports replace the workbooks.
"""
import argparse
from datetime import date

from common import pg_connect

# From "Paid Room Nights by Region", "Paid Occupancy by Source Analysis", "Room Category Report" and
# "LATAM Region Report" for October 2026 (as sent on 27 Nov 2026).
WORKBOOK_OCT_2026 = {
    "Paid room nights - total": 6134, "Available room nights": 8680,
    "Region USA": 5308, "Region Canada": 484, "Region Europe": 158, "Region Jamaica": 80, "Region Other": 104,
    "LATAM countries - total": 32,
    "Room type GVR": 1601, "Room type OVR": 1257, "Room type GVN": 848, "Room type OVN": 661, "Room type GVX": 407,
    "Room type GVNS": 203, "Room type OVNP": 444, "Room type NBJP": 414, "Room type NBJ": 136, "Room type PBJ": 54,
    "Room type GVNP": 42, "Room type GNJP": 34, "Room type PBJP": 21, "Room type OVRP": 12,
    "US guests - total": 5308,
    "True revenue - total": 3493987,
}
# Our figures are OPERA's own. A difference shows where a workbook was edited after export.


def figures(month: date):
    out = {}
    with pg_connect() as pg, pg.cursor() as c:
        c.execute("SELECT SUM(paid_room_nights) FROM reporting.rpt_monthly_mix WHERE month = %s", (month,))
        out["Paid room nights - total"] = c.fetchone()[0]
        c.execute("SELECT available_room_nights FROM reporting.v_rpt_month_capacity WHERE month = %s", (month,))
        r = c.fetchone()
        out["Available room nights"] = r[0] if r else None
        c.execute("SELECT region, SUM(paid_room_nights) FROM reporting.rpt_monthly_mix WHERE month = %s GROUP BY 1", (month,))
        for reg, v in c.fetchall():
            out[f"Region {reg}"] = v
        c.execute("""SELECT SUM(x.paid_room_nights) FROM reporting.rpt_monthly_mix x
                     JOIN hotel.country_group g ON g.country_code = x.country AND g.group_name = 'LATAM'
                     WHERE x.month = %s""", (month,))
        out["LATAM countries - total"] = c.fetchone()[0]
        c.execute("SELECT room_type, SUM(paid_room_nights) FROM reporting.rpt_monthly_mix WHERE month = %s GROUP BY 1",
                  (month,))
        for rt, v in c.fetchall():
            out[f"Room type {rt.strip()}"] = v
        c.execute("SELECT SUM(paid_room_nights) FROM reporting.rpt_monthly_mix WHERE month = %s AND country IN ('US','USA')",
                  (month,))
        out["US guests - total"] = c.fetchone()[0]
        c.execute("SELECT SUM(true_revenue) FROM reporting.rpt_monthly_mix WHERE month = %s", (month,))
        out["True revenue - total"] = c.fetchone()[0]
        c.execute("SELECT category, SUM(paid_room_nights) FROM reporting.rpt_monthly_mix WHERE month = %s GROUP BY 1 "
                  "ORDER BY 2 DESC", (month,))
        out["_types"] = c.fetchall()
        c.execute("SELECT COUNT(*) FILTER (WHERE state IS NOT NULL), COUNT(*) FROM reporting.rpt_monthly_mix "
                  "WHERE month = %s AND country IN ('US','USA')", (month,))
        out["_state_fill"] = c.fetchone()
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month", default="2026-10")
    a = ap.parse_args()
    y, m = (int(x) for x in a.month.split("-")[:2])
    month = date(y, m, 1)
    ours = figures(month)
    book = WORKBOOK_OCT_2026 if month == date(2026, 10, 1) else {}
    keys = list(book) or [k for k in ours if not k.startswith("_")]
    diffs = 0
    print(f"\nMonthly figures for {month:%B %Y}  (paid room nights; complimentary and house use excluded)\n")
    print(f"{'Figure':<30}{'Ours':>10}{'Workbook':>11}{'Difference':>12}")
    for k in keys:
        o = ours.get(k)
        o = int(o) if o is not None else None
        b = book.get(k)
        d = (o or 0) - b if b is not None else None
        if d:
            diffs += 1
        print(f"{k:<30}{'' if o is None else f'{o:,}':>10}{'' if b is None else f'{b:,}':>11}"
              f"{'' if d is None else (f'{d:+,}' if d else 'same'):>12}")
    print("\nBy booking type (ours):")
    for t, v in ours["_types"]:
        print(f"  {t:<34}{int(v or 0):>8,}")
    filled, rows = ours["_state_fill"]
    print(f"\nUS rows with a state recorded: {filled} of {rows}"
          + ("  <- reload statistics history to fill the state" if rows and filled == 0 else ""))
    if book:
        print(f"\n{diffs} figure(s) differ from the workbooks." if diffs else "\nAll figures match the workbooks.")


if __name__ == "__main__":
    main()
