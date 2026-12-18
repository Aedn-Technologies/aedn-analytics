"""Step 7 test: does the warehouse match OPERA?

Check 1 (automatic): OPERA source totals vs PostgreSQL staging totals, per business date.
Check 2 (manual):    prints the warehouse KPIs so you can compare them with OPERA's
                     Manager Report / History & Forecast for the same dates.

    python reconcile_kpis.py --dates 2026-11-20 2026-11-21 2026-11-22
"""
import argparse
import os
from datetime import date, timedelta
from decimal import Decimal

from common import ORACLE_SCHEMA, oracle_connect, pg_connect

MEASURES = ["NIGHTS", "ROOM_REVENUE", "ARR_ROOMS", "DEP_ROOMS", "CANCELLED_ROOMS", "NO_SHOW_ROOMS"]
TARGET_SCHEMA, TARGET_TABLE = "staging", "opera_reservation_stat_daily"

ap = argparse.ArgumentParser()
ap.add_argument("--dates", nargs="+", type=date.fromisoformat, required=True)
ap.add_argument("--resort", default=os.getenv("OPERA_RESORT_RUN") or __import__("settings").default_code())
ap.add_argument("--source", default="RESERVATION_STAT_DAILY")
a = ap.parse_args()
if a.resort and a.resort.upper() == "ALL":
    a.resort = None

with pg_connect() as pg, pg.cursor() as pc, oracle_connect() as ora, ora.cursor() as oc:
    pc.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s",
               (TARGET_SCHEMA, TARGET_TABLE))
    have = {r[0].upper() for r in pc.fetchall()}
    measures = [m for m in MEASURES if m in have]
    if not measures:
        raise SystemExit("Staging table not found or has none of the KPI columns - run extract_stat_daily.py first.")

    all_ok = True
    print("CHECK 1 - OPERA source vs warehouse (must match exactly)\n")
    for d in a.dates:
        o_sql = (f"SELECT COUNT(*), {', '.join(f'NVL(SUM({m}),0)' for m in measures)} "
                 f"FROM {ORACLE_SCHEMA}.{a.source} WHERE business_date >= :d1 AND business_date < :d2")
        p_sql = (f"SELECT COUNT(*), {', '.join(f'COALESCE(SUM({m.lower()}),0)' for m in measures)} "
                 f"FROM {TARGET_SCHEMA}.{TARGET_TABLE} WHERE business_date >= %s AND business_date < %s")
        ob = {"d1": d, "d2": d + timedelta(days=1)}
        pb = [d, d + timedelta(days=1)]
        if a.resort:
            o_sql += " AND resort = :r"
            ob["r"] = a.resort
            p_sql += " AND resort = %s"
            pb.append(a.resort)
        oc.execute(o_sql, ob)
        o = [Decimal(str(x)) for x in oc.fetchone()]
        pc.execute(p_sql, pb)
        p = [Decimal(str(x)) for x in pc.fetchone()]
        ok = o == p
        all_ok &= ok
        print(f"{d}  {'MATCH' if ok else 'MISMATCH'}")
        for name, ov, pv in zip(["ROWS"] + measures, o, p):
            flag = "" if ov == pv else "   <-- differs"
            print(f"    {name:<16} OPERA {ov:>14}   warehouse {pv:>14}{flag}")

    print("\nCHECK 2 - compare these with OPERA's Manager Report for the same dates\n")
    try:
        pc.execute("SELECT * FROM reporting.v_daily_kpi WHERE business_date = ANY(%s) ORDER BY resort, business_date",
                   (a.dates,))
        hdr = [d.name for d in pc.description]
        for row in pc.fetchall():
            print("  " + " | ".join(f"{h}={v}" for h, v in zip(hdr, row)))
    except Exception as e:  # noqa: BLE001
        pg.rollback()
        print(f"  reporting.v_daily_kpi not available yet ({e.__class__.__name__}). Run sql/04 first.")

    print("\nRESULT:", "SOURCE AND WAREHOUSE MATCH" if all_ok else "INVESTIGATE MISMATCHES (re-run extract for those dates)")
