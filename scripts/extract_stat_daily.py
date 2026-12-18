"""Step 6: first extraction - OPERA daily reservation statistics -> PostgreSQL staging.

Source:  OPERA.RESERVATION_STAT_DAILY (night-audit statistics; override with --source)
Target:  staging.opera_reservation_stat_daily   (created automatically on first run)

Refresh is "delete the date window, reload it" inside one transaction, so re-running is safe
and late corrections in OPERA are picked up. Guest-identifying columns are never extracted.

Examples (PowerShell, venv active, in C:\\OperaAnalytics\\scripts):
    python extract_stat_daily.py                         # last 7 business dates
    python extract_stat_daily.py --from 2026-10-01 --to 2026-10-31
    python extract_stat_daily.py --from 2024-01-01 --to 2026-11-25   # backfill, month by month
"""
import argparse
import os
from datetime import date, timedelta

from common import (ORACLE_SCHEMA, ensure_audit_table, finish_run, get_logger, oracle_connect,
                    pg_connect, start_run)

TARGET = "staging.opera_reservation_stat_daily"
REQUIRED = ["RESORT", "BUSINESS_DATE"]

# Analytics columns we want if they exist on this install. No names, birth dates, addresses,
# membership numbers or contact ids.
WANTED = REQUIRED + """
RESV_NAME_ID ROOM_CATEGORY BOOKED_ROOM_CATEGORY ROOM_CLASS ROOM RATE_CODE RATE_AMOUNT MARKET_CODE
MARKET_MAIN_GROUP SOURCE_CODE CHANNEL COMPANY_ID AGENT_ID SOURCE_PROF_ID GROUP_ID PARENT_COMPANY_ID VIP_STATUS
ALLOTMENT_HEADER_ID PROMOTION_CODE TRUNC_BEGIN_DATE TRUNC_END_DATE ORIGINAL_END_DATE INSERT_DATE
BUSINESS_DATE_CREATED CANCELLATION_DATE QUANTITY ADULTS CHILDREN NIGHTS NO_OF_STAYS
STAY_ROOMS STAY_PERSONS STAY_ADULTS STAY_CHILDREN ARR_ROOMS ARR_PERSONS DEP_ROOMS DEP_PERSONS
DAY_USE_ROOMS DAY_USE_PERSONS DAY_USE_RESERVATIONS CANCELLED_ROOMS CANCELLED_PERSONS
CANCELLED_RESERVATIONS NO_SHOW_ROOMS NO_SHOW_PERSONS NO_SHOW_RESERVATIONS RESERVATION_NIGHTS
RESERVATION_ARRIVALS RESERVATION_NO_OF_STAYS SINGLE_OCCUPANCY MULTIPLE_OCCUPANCY CRIBS EXTRA_BEDS
ROOM_REVENUE FOOD_REVENUE OTHER_REVENUE TOTAL_REVENUE PACKAGE_ROOM_REVENUE PACKAGE_FOOD_REVENUE
PACKAGE_OTHER_REVENUE TOTAL_PACKAGE_REVENUE NON_REVENUE PACKAGE_NON_REVENUE TOTAL_ROOM_TAX
TOTAL_FOOD_TAX TOTAL_OTHER_TAX TOTAL_NON_REVENUE_TAX TOTAL_TAX CASH_ROOM_NTS COMP_ROOM_NTS
CASH_ROOM_REVENUE COMP_ROOM_REVENUE HOUSE_USE_YN COMPLIMENTARY_YN DUE_OUT_YN WALKIN_YN
COUNTRY NATIONALITY REGION_CODE COUNTRY_MAIN_GROUP CURRENCY_CODE STATE
""".split()

log = get_logger("extract_stat_daily")


def pg_type(data_type, precision, scale):
    if data_type == "NUMBER":
        if scale == 0 and precision is not None and precision <= 18:
            return "BIGINT"
        return "NUMERIC"
    if data_type == "DATE" or data_type.startswith("TIMESTAMP"):
        return "TIMESTAMP"
    return "TEXT"


def source_columns(ora, source):
    with ora.cursor() as cur:
        cur.execute(
            """SELECT column_name, data_type, data_precision, data_scale FROM all_tab_columns
               WHERE owner = :o AND table_name = :t ORDER BY column_id""",
            o=ORACLE_SCHEMA, t=source)
        cols = {r[0]: r[1:] for r in cur.fetchall()}
    if not cols:
        raise SystemExit(f"{ORACLE_SCHEMA}.{source} not visible - ask the DBA to GRANT SELECT on it "
                         f"to OPERA_ANALYTICS_RO (dba_kit/02_grants_and_views.sql).")
    missing = [c for c in REQUIRED if c not in cols]
    if missing:
        raise SystemExit(f"{source} lacks required columns {missing}; use --source to pick another table.")
    picked = [c for c in WANTED if c in cols]
    log.info("%s: %d columns available, %d extracted (not present: %s)", source, len(cols), len(picked),
             ", ".join(c for c in WANTED if c not in cols) or "none")
    return picked, cols


def ensure_target(pg, picked, cols):
    with pg.cursor() as cur:
        defs = ",\n  ".join(f"{c.lower()} {pg_type(*cols[c])}" for c in picked)
        cur.execute(f"CREATE TABLE IF NOT EXISTS {TARGET} (\n  {defs},\n"
                    f"  etl_run_id BIGINT,\n  loaded_at TIMESTAMP DEFAULT now()\n)")
        cur.execute(f"CREATE INDEX IF NOT EXISTS ix_stat_daily_resort_date ON {TARGET} (resort, business_date)")
        # Only load columns the target already has (a later OPERA upgrade may add columns).
        schema, table = TARGET.split(".")
        cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s",
                    (schema, table))
        existing = {r[0] for r in cur.fetchall()}
        # Columns added to the wanted list after the table was first created (e.g. AGENT_ID)
        added = [c for c in picked if c.lower() not in existing]
        for c in added:
            cur.execute(f"ALTER TABLE {TARGET} ADD COLUMN IF NOT EXISTS {c.lower()} {pg_type(*cols[c])}")
            existing.add(c.lower())
        if added:
            log.warning("New columns added: %s. Older dates are empty in these columns until history is "
                        "reloaded: python extract_stat_daily.py --from 2022-01-01", ", ".join(added).lower())
    pg.commit()
    return [c for c in picked if c.lower() in existing]


def month_windows(d_from, d_to):
    start = d_from
    while start <= d_to:
        nxt = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
        end = min(nxt - timedelta(days=1), d_to)
        yield start, end
        start = end + timedelta(days=1)


def load_window(ora, pg, source, cols, d_from, d_to, resort, run_id):
    select_list = ", ".join(cols)
    where = "business_date >= :d1 AND business_date < :d2"
    binds = {"d1": d_from, "d2": d_to + timedelta(days=1)}
    if resort:
        where += " AND resort = :r"
        binds["r"] = resort
    rows = 0
    with ora.cursor() as ocur, pg.cursor() as pcur:
        ocur.arraysize = 5000
        ocur.prefetchrows = 5001
        ocur.execute(f"SELECT {select_list} FROM {ORACLE_SCHEMA}.{source} WHERE {where}", binds)
        del_sql = f"DELETE FROM {TARGET} WHERE business_date >= %s AND business_date < %s"
        del_args = [d_from, d_to + timedelta(days=1)]
        if resort:
            del_sql += " AND resort = %s"
            del_args.append(resort)
        pcur.execute(del_sql, del_args)
        deleted = pcur.rowcount
        target_cols = ", ".join(c.lower() for c in cols) + ", etl_run_id"
        with pcur.copy(f"COPY {TARGET} ({target_cols}) FROM STDIN") as copy:
            while True:
                batch = ocur.fetchmany()
                if not batch:
                    break
                for r in batch:
                    copy.write_row((*r, run_id))
                rows += len(batch)
    pg.commit()  # delete + reload commit together
    log.info("  %s to %s: replaced %d rows with %d rows", d_from, d_to, deleted, rows)
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="d_from", type=date.fromisoformat)
    ap.add_argument("--to", dest="d_to", type=date.fromisoformat)
    ap.add_argument("--days", type=int, default=7, help="window when --from is not given (default 7)")
    ap.add_argument("--resort", default=os.getenv("OPERA_RESORT_RUN") or __import__("settings").default_code(),
                    help="OPERA resort code (default: OPERA_RESORT in .env; use --resort ALL for every resort)")
    ap.add_argument("--source", default="RESERVATION_STAT_DAILY")
    a = ap.parse_args()

    if a.resort and a.resort.upper() == "ALL":
        a.resort = None
    d_to = a.d_to or date.today()
    d_from = a.d_from or d_to - timedelta(days=a.days)
    if d_from > d_to:
        raise SystemExit("--from is after --to")

    with oracle_connect() as ora, pg_connect() as pg:
        ensure_audit_table(pg)
        run_id = start_run(pg, f"extract_{a.source.lower()}", d_from, d_to)
        total = 0
        try:
            picked, meta = source_columns(ora, a.source.upper())
            cols = ensure_target(pg, picked, meta)
            log.info("Run %s: %s %s to %s%s", run_id, a.source, d_from, d_to,
                     f" resort {a.resort}" if a.resort else "")
            for w_from, w_to in month_windows(d_from, d_to):
                total += load_window(ora, pg, a.source.upper(), cols, w_from, w_to, a.resort, run_id)
            finish_run(pg, run_id, "success", total)
            log.info("Run %s finished: %d rows loaded", run_id, total)
        except BaseException as e:
            pg.rollback()
            finish_run(pg, run_id, "failed", total, repr(e))
            log.error("Run %s failed after %d rows: %r", run_id, total, e)
            raise


if __name__ == "__main__":
    main()
