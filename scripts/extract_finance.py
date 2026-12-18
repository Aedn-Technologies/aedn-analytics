"""Daily revenue and payment TOTALS per transaction code, for the live Manager Flash.

Source (read-only): OPERA.TRX$_CODES, OPERA.FINANCIAL_TRANSACTIONS, OPERA.FINANCIAL_TRANSACTIONS_JRNL
Targets: staging.opera_trx_codes, staging.opera_fin_daily
Only sums per day per code are copied - no folios, guests, remarks, cheque or card data.

Until it is known which amount OPERA's Financial Department Codes report adds up, several are
taken (net, gross, transaction, posted amount; by business date and by transaction date) and
reconcile_flash.py compares each with OPERA's exported report. After that only the matching
source is read (setting flash_fin_basis).

    python extract_finance.py                    # last 7 days (daily run)
    python extract_finance.py --from 2025-01-01  # history needed for year-to-date and last year (one time)
"""
import argparse
import os
from datetime import date, timedelta

from common import ORACLE_SCHEMA, ensure_audit_table, finish_run, get_logger, oracle_connect, pg_connect, start_run

log = get_logger("extract_finance")
import settings as APPSET  # v9
RESORT = os.getenv("OPERA_RESORT_RUN") or APPSET.default_code()   # run_etl sets it for each property
# source key -> (table, date column)
SOURCES = {"FT_BD": ("FINANCIAL_TRANSACTIONS", "BUSINESS_DATE"),
           "FT_TD": ("FINANCIAL_TRANSACTIONS", "TRX_DATE"),
           "JR_BD": ("FINANCIAL_TRANSACTIONS_JRNL", "BUSINESS_DATE")}
AMOUNTS = {"net_amount": "NET_AMOUNT", "gross_amount": "GROSS_AMOUNT", "trx_amount": "TRX_AMOUNT",
           "posted_amount": "POSTED_AMOUNT"}
TRX_COLS = ["TRX_CODE", "DESCRIPTION", "TC_GROUP", "TC_SUBGROUP", "TC_TRANSACTION_TYPE", "IND_REVENUE_GP", "IND_CASH",
            "IND_DEPOSIT_YN", "ADJ_TRX_CODE", "TRX_CODE_TYPE", "IND_BILLING", "IND_AR"]

DDL = """
CREATE TABLE IF NOT EXISTS staging.opera_trx_codes (
  resort TEXT, trx_code TEXT, description TEXT, tc_group TEXT, tc_subgroup TEXT, tc_transaction_type TEXT,
  ind_revenue_gp TEXT, ind_cash TEXT, ind_deposit_yn TEXT, adj_trx_code TEXT, trx_code_type TEXT, ind_billing TEXT,
  ind_ar TEXT, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_fin_daily (
  resort TEXT NOT NULL, src TEXT NOT NULL, business_date DATE NOT NULL, trx_code TEXT NOT NULL,
  net_amount NUMERIC, gross_amount NUMERIC, trx_amount NUMERIC, posted_amount NUMERIC, debit_less_credit NUMERIC,
  n BIGINT, loaded_at TIMESTAMP DEFAULT now(), PRIMARY KEY (resort, src, business_date, trx_code));
"""


def columns(ora, table):
    with ora.cursor() as c:
        c.execute("SELECT column_name FROM all_tab_columns WHERE owner = :o AND table_name = :t", o=ORACLE_SCHEMA, t=table)
        return {r[0] for r in c.fetchall()}


def text(v):
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return None if v is None else str(v).strip()


def month_windows(d_from, d_to):
    start = d_from
    while start <= d_to:
        end = min((start.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1), d_to)
        yield start, end
        start = end + timedelta(days=1)


def chosen_sources(pg):
    with pg.cursor() as c:
        c.execute("SELECT to_regclass('hotel.forecast_settings') IS NOT NULL")
        if not c.fetchone()[0]:
            return list(SOURCES)
        c.execute("SELECT value FROM hotel.forecast_settings WHERE setting = 'flash_fin_basis'")
        r = c.fetchone()
    basis = (r[0] if r else "auto") or "auto"
    src = basis.split(":")[0]
    return [src] if src in SOURCES else list(SOURCES)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="d_from", type=date.fromisoformat)
    ap.add_argument("--to", dest="d_to", type=date.fromisoformat)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--all-sources", action="store_true", help="read every candidate source again (re-check)")
    a = ap.parse_args()
    d_to = a.d_to or date.today()
    d_from = a.d_from or d_to - timedelta(days=a.days)

    with oracle_connect() as ora, pg_connect() as pg:
        ensure_audit_table(pg)
        with pg.cursor() as c:
            c.execute(DDL)
        pg.commit()
        run_id = start_run(pg, "extract_finance", d_from, d_to)
        total = 0
        try:
            # 1. transaction codes
            have = columns(ora, "TRX$_CODES")
            use = [c for c in TRX_COLS if c in have]
            if "TRX_CODE" not in use:
                raise SystemExit("OPERA.TRX$_CODES is not readable - the DBA runs dba_kit/02_grants_and_views.sql")
            where = " WHERE RESORT = :r" if "RESORT" in have else ""
            with ora.cursor() as oc:
                oc.execute(f"SELECT {', '.join(use)} FROM {ORACLE_SCHEMA}.TRX$_CODES{where}", {"r": RESORT} if where else {})
                rows = oc.fetchall()
            with pg.cursor() as pc:
                pc.execute("DELETE FROM staging.opera_trx_codes WHERE resort = %s", (RESORT,))   # not TRUNCATE: readers are never locked out
                with pc.copy(f"COPY staging.opera_trx_codes (resort, {', '.join(c.lower() for c in use)}) FROM STDIN") as cp:
                    for r in rows:
                        cp.write_row((RESORT, *[text(v) for v in r]))
            pg.commit()
            log.info("TRX$_CODES: %d codes", len(rows))

            # 2. daily totals per code
            for key in (list(SOURCES) if a.all_sources else chosen_sources(pg)):
                table, dcol = SOURCES[key]
                have = columns(ora, table)
                if not {"TRX_CODE", dcol} <= have:
                    log.warning("%s.%s not readable or lacks %s - skipped", ORACLE_SCHEMA, table, dcol)
                    continue
                sums = [f"SUM({col})" if col in have else "NULL" for col in AMOUNTS.values()]
                # guest folios + the deposit ledger: deposits received count as payments (as on OPERA's report),
                # and "Deposit Transfer at Check In" nets to zero (folio credit = deposit ledger debit)
                dep = (" + NVL(DEP_LED_DEBIT, 0) - NVL(DEP_LED_CREDIT, 0)"
                       if {"DEP_LED_DEBIT", "DEP_LED_CREDIT"} <= have else "")
                folio = f"NVL(GUEST_ACCOUNT_DEBIT, 0) - NVL(GUEST_ACCOUNT_CREDIT, 0){dep}"
                # As OPERA's Financial Department Codes report counts it (checked 25 Nov 2026, package check):
                #  - package wrapper rows (FT_SUBTYPE 'PK', e.g. 9800 Package Rate) count 0 - their parts are posted
                #    separately as 1000 Room Charge and 8112 Hotel Room Tax;
                #  - tax-inclusive rows count their NET amount (room charge without the $4 GCT); the tax itself
                #    is its own 8112 row (net 4.00);
                #  - everything else: folio + deposit ledger.
                if {"TAX_INCLUSIVE_YN", "NET_AMOUNT", "FT_SUBTYPE"} <= have:
                    rule = (f"CASE WHEN TRIM(FT_SUBTYPE) = 'PK' THEN 0 "
                            f"WHEN TAX_INCLUSIVE_YN = 'Y' THEN NVL(NET_AMOUNT, 0) ELSE {folio} END")
                else:
                    rule = folio
                dlc = (f"SUM({rule})" if {"GUEST_ACCOUNT_DEBIT", "GUEST_ACCOUNT_CREDIT"} <= have else "NULL")
                rfilter = "RESORT = :r AND " if "RESORT" in have else ""
                sql = (f"SELECT TRUNC({dcol}), TRX_CODE, {', '.join(sums)}, {dlc}, COUNT(*) FROM {ORACLE_SCHEMA}.{table} "
                       f"WHERE {rfilter}{dcol} >= :d1 AND {dcol} < :d2 GROUP BY TRUNC({dcol}), TRX_CODE")
                for w1, w2 in month_windows(d_from, d_to):
                    binds = {"d1": w1, "d2": w2 + timedelta(days=1)}
                    if rfilter:
                        binds["r"] = RESORT
                    with ora.cursor() as oc:
                        oc.arraysize = 5000
                        oc.execute(sql, binds)
                        rows = oc.fetchall()
                    with pg.cursor() as pc:
                        pc.execute("DELETE FROM staging.opera_fin_daily WHERE resort = %s AND src = %s "
                                   "AND business_date BETWEEN %s AND %s", (RESORT, key, w1, w2))
                        with pc.copy("COPY staging.opera_fin_daily (resort, src, business_date, trx_code, net_amount, "
                                     "gross_amount, trx_amount, posted_amount, debit_less_credit, n) FROM STDIN") as cp:
                            for r in rows:
                                d = r[0].date() if hasattr(r[0], "date") else r[0]
                                cp.write_row((RESORT, key, d, text(r[1]), *r[2:]))
                    pg.commit()
                    total += len(rows)
                    log.info("  %s %s to %s: %d code-days", key, w1, w2, len(rows))
            finish_run(pg, run_id, "success", total)
        except BaseException as e:
            pg.rollback()
            finish_run(pg, run_id, "failed", total, repr(e))
            log.error("Run %s failed: %r", run_id, e)
            raise


if __name__ == "__main__":
    main()
