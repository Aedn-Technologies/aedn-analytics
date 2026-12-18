"""Budget by region - entered by finance (OPERA has no budget). Paid room nights per month per region.

    python budget_region.py --template          # makes config\\budget_region.csv for this fiscal year (blank)
    python budget_region.py --template --fy 2027  # fiscal year starting in 2027 (month: setup step 6)
    python budget_region.py --load              # checks the file and loads it

The file opens in Excel: one row per month, one column per region (USA, Canada, Europe, Jamaica, Other).
Leave a cell empty when there is no budget; type whole room nights only. Loading replaces the budget for
the months in the file and leaves other months alone. Reports show budget columns blank until loaded.
"""
import argparse
import csv
import os
import sys
from datetime import date
import settings as APPSET  # v9: fiscal year from config/settings.json

from common import BASE_DIR, get_logger, pg_connect

log = get_logger("budget_region")
REGIONS = ["USA", "Canada", "Europe", "Jamaica", "Other"]
import settings as APPSET  # v9
RESORT = os.getenv("OPERA_RESORT_RUN") or APPSET.default_code()   # run_etl sets it for each property
FILE = BASE_DIR / "config" / "budget_region.csv"


def fy_start(d: date) -> date:
    return APPSET.fy_start(d)


def template(fy: int | None):
    start = date(fy, APPSET.fiscal_start_month(), 1) if fy else fy_start(date.today())
    months = [date(start.year + (start.month + i - 1) // 12, (start.month + i - 1) % 12 + 1, 1) for i in range(12)]
    FILE.parent.mkdir(parents=True, exist_ok=True)
    existing = {}
    if FILE.exists():   # keep what finance already typed
        with FILE.open(newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                existing[row.get("Month", "").strip()] = row
    with FILE.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Month"] + REGIONS)
        for m in months:
            key = m.strftime("%Y-%m")
            old = existing.get(key, {})
            w.writerow([key] + [old.get(r, "") for r in REGIONS])
    print(f"Saved {FILE} - open it in Excel, type the budgeted paid room nights, save as CSV, then run --load.")


def parse_month(txt):
    """Accept 2026-06, 2026-06-01, 6/1/2026, Jun-26, Jun 2026 (Excel may rewrite the month when saving)."""
    from datetime import datetime
    for fmt in ("%Y-%m", "%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%b-%y", "%b %Y", "%B %Y", "%b-%Y", "%Y/%m"):
        try:
            d = datetime.strptime(txt.strip(), fmt)
            return date(d.year, d.month, 1)
        except ValueError:
            pass
    return None


def load():
    if not FILE.exists():
        sys.exit(f"{FILE} not found - run with --template first.")
    rows, problems = [], []
    with FILE.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [c for c in ["Month"] + REGIONS if c not in (reader.fieldnames or [])]
        if missing:
            sys.exit(f"Columns missing in {FILE.name}: {', '.join(missing)}. Expected: Month, {', '.join(REGIONS)}")
        for n, row in enumerate(reader, start=2):
            txt = (row["Month"] or "").strip()
            if not txt:
                continue
            month = parse_month(txt)
            if month is None:
                problems.append(f"line {n}: month '{txt}' is not like 2026-06")
                continue
            for r in REGIONS:
                v = (row[r] or "").strip().replace(",", "")
                if v == "":
                    rows.append((month, r, None))
                    continue
                try:
                    num = float(v)
                    if num < 0 or num != int(num):
                        raise ValueError
                    rows.append((month, r, int(num)))
                except ValueError:
                    problems.append(f"line {n}, {r}: '{row[r]}' is not a whole number of room nights")
    if problems:
        sys.exit("Nothing loaded - please fix:\n  " + "\n  ".join(problems))
    months = sorted({m for m, _r, _v in rows})
    with pg_connect() as pg, pg.cursor() as c:
        c.execute("DELETE FROM hotel.budget_region_monthly WHERE resort = %s AND month = ANY(%s)", (RESORT, months))
        c.executemany("INSERT INTO hotel.budget_region_monthly (resort, month, region, budget_paid_room_nights) "
                      "VALUES (%s, %s, %s, %s)", [(RESORT, m, r, v) for m, r, v in rows if v is not None])
        pg.commit()
    total = sum(v for _m, _r, v in rows if v)
    print(f"Loaded budget for {len(months)} months ({months[0]:%b %Y} - {months[-1]:%b %Y}), "
          f"{total:,} paid room nights in all.")
    log.info("budget by region loaded: %d months", len(months))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--template", action="store_true")
    ap.add_argument("--load", action="store_true")
    ap.add_argument("--fy", type=int, help="year the fiscal year starts in (start month: setup step 6); default: current fiscal year")
    a = ap.parse_args()
    if a.template:
        template(a.fy)
    if a.load:
        load()
    if not (a.template or a.load):
        ap.print_help()


if __name__ == "__main__":
    main()
