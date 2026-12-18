"""How OPERA builds package postings (e.g. code 9800 Package Rate) - read-only, no guest data.

The Manager Flash report splits package postings into room charge and room tax. This shows, for one
business date, every 9800 posting and the rows linked to it (codes, flags and amounts only - no names,
card numbers, remarks or references), so the live flash can split packages the same way.

    python diagnose_package.py --date 2026-11-25
    python diagnose_package.py --date 2026-11-25 --code 9800
Output: C:\\OperaAnalytics\\exports\\package_check_<date>.txt  (send this file)
"""
import argparse
import re
from datetime import date, datetime, timedelta

from common import BASE_DIR, ORACLE_SCHEMA as S, oracle_connect
from live_reports import RESORT

KEEP = re.compile(r"CODE|TYPE|_YN$|FLAG|TRX_NO|AMOUNT|DEBIT|CREDIT|QUANTITY|PRICE|TAX|NET|GROSS|PACKAGE|ARRANG|PRODUCT|"
                  r"ROUTING|WINDOW|DATE|POSTING|RHYTHM|ALLOW|PROFIT|LOSS|SOURCE|GENERAT|INCLUS|ORIG|HEADER|ADJ", re.I)
DROP = re.compile(r"NAME|CARD|CC_|CHEQUE|CHECK_NO|REMARK|REFERENCE|SUPPLEMENT|PASSPORT|PHONE|EMAIL|ADDRESS|COMMENT|"
                  r"EXP|APPROVAL|AUTH|USER|CASHIER|TERMINAL|DESCRIPTION|TEXT|FOLIO", re.I)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", required=True, type=date.fromisoformat)
    ap.add_argument("--code", default="9800")
    a = ap.parse_args()
    out = []
    p = out.append
    with oracle_connect() as ora, ora.cursor() as c:
        c.execute("SELECT column_name, data_type FROM all_tab_columns WHERE owner = :o AND table_name = 'FINANCIAL_TRANSACTIONS' "
                  "ORDER BY column_id", o=S)
        cols = [n for n, t in c.fetchall() if KEEP.search(n) and not DROP.search(n) and t in ("NUMBER", "DATE", "VARCHAR2", "CHAR")]
        if "TRX_CODE" not in cols:
            cols.insert(0, "TRX_CODE")
        links = [x for x in cols if x != "TRX_NO" and "TRX_NO" in x]
        sel = ", ".join(cols)
        c.execute(f"SELECT {sel} FROM {S}.FINANCIAL_TRANSACTIONS WHERE RESORT = :r AND TRX_CODE = :code "
                  f"AND BUSINESS_DATE >= :d AND BUSINESS_DATE < :d2", r=RESORT, code=a.code, d=a.date, d2=a.date + timedelta(days=1))
        rows = c.fetchall()
        print(f"Step 1 of 3 done ({len(rows)} postings) - looking for linked rows...", flush=True)
        p(f"Package postings check {datetime.now():%Y-%m-%d %H:%M} - code {a.code}, business date {a.date} - {len(rows)} rows\n")
        used = [i for i, _ in enumerate(cols) if any(r[i] is not None for r in rows)]
        p("1. THE POSTINGS (columns that are filled)")
        p("   " + " | ".join(cols[i] for i in used))
        for r in rows:
            p("   " + " | ".join("" if r[i] is None else str(r[i])[:19] for i in used))

        trx = [r[cols.index("TRX_NO")] for r in rows if "TRX_NO" in cols and r[cols.index("TRX_NO")] is not None]
        if trx and links:
            p(f"\n2. ROWS LINKED TO THESE POSTINGS (by {', '.join(links)})")
            cond = " OR ".join(f"{x} IN ({', '.join(':t' + str(i) for i in range(len(trx)))})" for x in links)
            binds = {f"t{i}": v for i, v in enumerate(trx)}
            near = "BUSINESS_DATE >= :n1 AND BUSINESS_DATE < :n2"      # same day +-1: uses OPERA's date index (fast)
            win = {"n1": a.date - timedelta(days=1), "n2": a.date + timedelta(days=2)}
            c.execute(f"SELECT {sel} FROM {S}.FINANCIAL_TRANSACTIONS WHERE RESORT = :r AND {near} AND ({cond})",
                      r=RESORT, **binds, **win)
            lrows = c.fetchall()
            used2 = [i for i, _ in enumerate(cols) if any(r[i] is not None for r in lrows)]
            p(f"   {len(lrows)} rows")
            p("   " + " | ".join(cols[i] for i in used2))
            for r in lrows:
                p("   " + " | ".join("" if r[i] is None else str(r[i])[:19] for i in used2))
            c.execute(f"SELECT TRX_CODE, COUNT(*), SUM(NVL(GUEST_ACCOUNT_DEBIT,0) - NVL(GUEST_ACCOUNT_CREDIT,0)), "
                      f"SUM(TRX_AMOUNT) FROM {S}.FINANCIAL_TRANSACTIONS WHERE RESORT = :r AND {near} AND ({cond}) "
                      f"GROUP BY TRX_CODE", r=RESORT, **binds, **win)
            p("\n   Linked rows by code: code, rows, folio amount, transaction amount")
            for row in c.fetchall():
                p(f"   {row[0]:<8}{row[1]:>5}{float(row[2] or 0):>14,.2f}{float(row[3] or 0):>14,.2f}")

        print("Step 2 of 3 done - comparing all codes that day...", flush=True)
        p("\n3. ALL CODES THAT DAY: folio amount vs transaction amount (where they differ)")
        c.execute(f"""SELECT TRX_CODE, COUNT(*), SUM(NVL(GUEST_ACCOUNT_DEBIT,0) - NVL(GUEST_ACCOUNT_CREDIT,0)), SUM(TRX_AMOUNT)
                      FROM {S}.FINANCIAL_TRANSACTIONS WHERE RESORT = :r AND BUSINESS_DATE >= :d AND BUSINESS_DATE < :d2
                      GROUP BY TRX_CODE
                      HAVING ABS(SUM(NVL(GUEST_ACCOUNT_DEBIT,0) - NVL(GUEST_ACCOUNT_CREDIT,0)) - SUM(NVL(TRX_AMOUNT,0))) > 0.01
                      ORDER BY 1""", r=RESORT, d=a.date, d2=a.date + timedelta(days=1))
        for row in c.fetchall():
            p(f"   {row[0]:<8}{row[1]:>5}{float(row[2] or 0):>14,.2f}{float(row[3] or 0):>14,.2f}")
    text = "\n".join(out)
    f = BASE_DIR / "exports" / f"package_check_{a.date}.txt"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    print(text)
    print(f"\nSaved to {f} - send this file.")


if __name__ == "__main__":
    main()
