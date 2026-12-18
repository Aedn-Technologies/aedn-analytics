"""OPERA's own nightly Manager Report figures, for the statistics lines of the live Manager Flash.

Source (read-only): OPERA.REP_MANAGER (saved by OPERA at night audit, one row per business date and room
class) and OPERA.REP_MANAGER_SETUP (which column each Manager Report line uses). DBA script: dba_kit/02_grants_and_views.sql.
Target: staging.opera_rep_manager (business date, column, value - summed over room classes) and
staging.opera_rep_manager_setup. Only counts and amounts are copied: no names, birth dates or card data
(BIRTHDAYS is a count).

    python extract_rep_manager.py                      # last 7 days (daily run)
    python extract_rep_manager.py --from 2024-01-01    # history for month / year to date and last year (one time)
"""
import argparse
import os
from datetime import date, timedelta

from common import ORACLE_SCHEMA, ensure_audit_table, finish_run, get_logger, oracle_connect, pg_connect, start_run

log = get_logger("extract_rep_manager")
import settings as APPSET  # v9
RESORT = os.getenv("OPERA_RESORT_RUN") or APPSET.default_code()   # run_etl sets it for each property
SKIP = {"BUSINESS_DATE", "RESORT", "ROOM_CLASS", "CENTRAL_EXCHANGE_RATE"}

DDL = """
CREATE TABLE IF NOT EXISTS staging.opera_rep_manager (
  resort TEXT NOT NULL, business_date DATE NOT NULL, col TEXT NOT NULL, value NUMERIC, room_classes INT,
  loaded_at TIMESTAMP DEFAULT now(), PRIMARY KEY (resort, business_date, col));
CREATE TABLE IF NOT EXISTS staging.opera_rep_manager_setup (
  resort TEXT NOT NULL, item_name TEXT NOT NULL, rep_column TEXT, format_type TEXT, active_yn TEXT,
  udf_item_yn TEXT, loaded_at TIMESTAMP DEFAULT now(), PRIMARY KEY (resort, item_name));
"""


def month_windows(d_from, d_to):
    start = d_from
    while start <= d_to:
        end = min((start.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1), d_to)
        yield start, end
        start = end + timedelta(days=1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="d_from", type=date.fromisoformat)
    ap.add_argument("--to", dest="d_to", type=date.fromisoformat)
    ap.add_argument("--days", type=int, default=7)
    a = ap.parse_args()
    d_to = a.d_to or date.today()
    d_from = a.d_from or d_to - timedelta(days=a.days)

    with oracle_connect() as ora, pg_connect() as pg:
        ensure_audit_table(pg)
        with pg.cursor() as c:
            c.execute(DDL)
        pg.commit()
        run_id = start_run(pg, "extract_rep_manager", d_from, d_to)
        total = 0
        try:
            with ora.cursor() as oc:
                oc.execute("SELECT column_name, data_type FROM all_tab_columns WHERE owner = :o AND table_name = 'REP_MANAGER'",
                           o=ORACLE_SCHEMA)
                cols = [n for n, t in oc.fetchall() if t == "NUMBER" and n not in SKIP]
            if not cols:
                raise SystemExit("OPERA.REP_MANAGER is not readable - the DBA runs dba_kit/02_grants_and_views.sql")

            # 1. which column each Manager Report line uses
            with ora.cursor() as oc:
                oc.execute(f"SELECT ITEM_NAME, REP_MGR_CORRESPONDING_COLUMN, AMOUNT_FORMAT_TYPE, ACTIVE_YN, UDF_ITEM_YN "
                           f"FROM {ORACLE_SCHEMA}.REP_MANAGER_SETUP WHERE RESORT = :r", r=RESORT)
                setup = oc.fetchall()
            with pg.cursor() as pc:
                pc.execute("DELETE FROM staging.opera_rep_manager_setup WHERE resort = %s", (RESORT,))
                with pc.copy("COPY staging.opera_rep_manager_setup (resort, item_name, rep_column, format_type, active_yn, "
                             "udf_item_yn) FROM STDIN") as cp:
                    for r in setup:
                        cp.write_row((RESORT, *[None if v is None else str(v).strip() for v in r]))
            pg.commit()
            log.info("REP_MANAGER_SETUP: %d lines", len(setup))

            # 2. nightly figures, summed over room classes
            sums = ", ".join(f"SUM({c})" for c in cols)
            sql = (f"SELECT TRUNC(BUSINESS_DATE), COUNT(*), {sums} FROM {ORACLE_SCHEMA}.REP_MANAGER "
                   f"WHERE RESORT = :r AND BUSINESS_DATE >= :d1 AND BUSINESS_DATE < :d2 GROUP BY TRUNC(BUSINESS_DATE)")
            for w1, w2 in month_windows(d_from, d_to):
                with ora.cursor() as oc:
                    oc.execute(sql, r=RESORT, d1=w1, d2=w2 + timedelta(days=1))
                    rows = oc.fetchall()
                with pg.cursor() as pc:
                    pc.execute("DELETE FROM staging.opera_rep_manager WHERE resort = %s AND business_date BETWEEN %s AND %s",
                               (RESORT, w1, w2))
                    with pc.copy("COPY staging.opera_rep_manager (resort, business_date, col, value, room_classes) "
                                 "FROM STDIN") as cp:
                        for r in rows:
                            d = r[0].date() if hasattr(r[0], "date") else r[0]
                            for c, v in zip(cols, r[2:]):   # OPERA leaves quiet nights empty: store 0
                                cp.write_row((RESORT, d, c, 0 if v is None else v, r[1]))
                pg.commit()
                total += len(rows)
                log.info("  REP_MANAGER %s to %s: %d nights", w1, w2, len(rows))
            finish_run(pg, run_id, "success", total)
        except BaseException as e:
            pg.rollback()
            finish_run(pg, run_id, "failed", total, repr(e))
            log.error("Run %s failed: %r", run_id, e)
            raise


if __name__ == "__main__":
    main()
