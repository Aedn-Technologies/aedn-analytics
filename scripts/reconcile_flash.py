"""Check the LIVE Manager Flash against OPERA's own exported report, line by line.

Needs at least one date for which OPERA's Manager Report + Financial Department Codes XML files
were loaded (load_flash_xml.py), and the finance history (extract_finance.py --from 2025-01-01).

1. Works out which OPERA amount the revenue lines add up (net / gross / ...; by business or
   transaction date) by comparing every transaction code with OPERA's report, and saves it.
2. Builds the live flash for those dates and lists every line that does not match.
Writes C:\\OperaAnalytics\\exports\\flash_check_<date-time>.txt - send that file to support.
No guest data in the file (codes, line names and totals only).

    python reconcile_flash.py
"""
import contextlib
import io
from datetime import datetime

from common import BASE_DIR, pg_connect


def q(c, sql, args=()):
    c.execute(sql, args)
    return c.fetchall()


def main():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), pg_connect() as pg, pg.cursor() as c:
        print(f"Live Manager Flash check - {datetime.now():%Y-%m-%d %H:%M}\n")
        if not q(c, "SELECT to_regclass('hotel.v_fin_basis_match') IS NOT NULL")[0][0]:
            raise SystemExit("The live-flash SQL is not applied yet. Run:  python build_forecast.py   then run this again.")
        dates = [r[0] for r in q(c, "SELECT DISTINCT business_date FROM hotel.flash_mgr ORDER BY 1")]
        fin = q(c, "SELECT src, MIN(business_date), MAX(business_date), COUNT(*) FROM staging.opera_fin_daily GROUP BY src ORDER BY src")
        print("OPERA report dates loaded:", ", ".join(str(d) for d in dates) or "none")
        print("Finance totals loaded:", "; ".join(f"{s} {a} to {b} ({n} code-days)" for s, a, b, n in fin) or "none")
        if not dates:
            print("\nLoad at least one day of OPERA's two XML reports first (imports\\flash, then load_flash_xml.py).")
        if not fin:
            print("\nRun: python extract_finance.py --from 2025-01-01")
        if dates and fin:
            print("\n1. WHICH OPERA AMOUNT MATCHES THE REPORT (per transaction code, DAY column)")
            rows = q(c, "SELECT basis, codes_compared, exact, exact_opposite_sign, pct_exact FROM hotel.v_fin_basis_match "
                        "ORDER BY exact DESC, basis")
            print(f"   {'source:amount':<28}{'codes':>7}{'exact':>7}{'opp.sign':>9}{'%':>7}")
            for b, n, e, o, p in rows:
                print(f"   {b:<28}{n:>7}{e:>7}{o:>9}{(p or 0):>7}")
            best = q(c, "SELECT hotel.fin_basis()")[0][0]
            setting = q(c, "SELECT value FROM hotel.forecast_settings WHERE setting = 'flash_fin_basis'")
            print(f"   Chosen: {best}   (setting flash_fin_basis = {setting[0][0] if setting else 'auto'})")
            if rows and rows[0][2] and rows[0][2] == rows[0][1]:
                c.execute("UPDATE hotel.forecast_settings SET value = %s WHERE setting = 'flash_fin_basis'", (best,))
                pg.commit()
                print("   Every code matched - saved as the permanent setting; the daily run now reads only this source.")

            print("\n2. BUILD LIVE FLASH FOR THOSE DATES")
            print("  ", q(c, "SELECT hotel.build_live_flash(%s, %s)", (dates[0], dates[-1]))[0][0])
            pg.commit()

            print("\n3. LINES - live vs OPERA report (all periods: day, MTD, YTD, this and last year)")
            summ = q(c, """SELECT result, COUNT(*) FROM reporting.v_flash_live_summary WHERE line_order < 900 GROUP BY 1 ORDER BY 1""")
            print("   " + "   ".join(f"{r}: {n}" for r, n in summ))
            for d in dates:
                print(f"\n   {d}: lines that do not match")
                rows = q(c, """SELECT line, code, period, year, opera_report, live, difference
                               FROM reporting.v_flash_live_check
                               WHERE business_date = %s AND line_order < 900 AND result <> 'Match'
                               ORDER BY line_order, code, year DESC, period""", (d,))
                for line, code, per, yr, x, v, diff in rows:
                    print(f"     {str(line)[:42]:<43}{code:<28}{per:<4} {yr:<10}{x if x is not None else '':>16}"
                          f"{v if v is not None else '-':>16}{diff if diff is not None else '':>14}")
                if not rows:
                    print("     none - every statistics line matches")

            print("\n4. TRANSACTION CODES that differ (DAY and MTD, this year)")
            rows = q(c, """SELECT business_date, line, period, opera_report, live, difference FROM reporting.v_flash_live_check
                           WHERE line_order = 900 AND result <> 'Match' AND year = 'This year' AND period IN ('DAY', 'MTD')
                           ORDER BY business_date, ABS(difference) DESC LIMIT 60""")
            for d, line, per, x, v, diff in rows:
                print(f"   {d} {line[:50]:<51}{per:<4}{x:>14}{v if v is not None else '-':>14}{diff:>12}")
            if not rows:
                print("   none")

            print("\n5. TRANSACTION TYPES in OPERA's code table vs the report")
            for tt, xt, n in q(c, """SELECT COALESCE(t.tc_transaction_type, '-'), COALESCE(x.trx_type, '-'), COUNT(*)
                                     FROM staging.opera_trx_codes t
                                     LEFT JOIN (SELECT DISTINCT trx_code, trx_type FROM hotel.flash_fin) x ON x.trx_code = t.trx_code
                                     GROUP BY 1, 2 ORDER BY 1, 2"""):
                print(f"   code table type {tt:<12} report type {xt:<12} {n} codes")
    text = buf.getvalue()
    out = BASE_DIR / "exports" / f"flash_check_{datetime.now():%Y%m%d_%H%M}.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"Saved to {out} - send this file back.")


if __name__ == "__main__":
    main()
