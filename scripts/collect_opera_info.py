"""ONE script to run: collects what is needed to read the Manager Flash figures live from OPERA
and to add out-of-order rooms, housekeeping status and room-type inventory.

METADATA ONLY - table and column names and which tables this account can read.
No guest data, no amounts, nothing is changed in OPERA.

    cd C:\\OperaAnalytics\\scripts ; ..\\venv\\Scripts\\Activate.ps1
    python collect_opera_info.py

Writes C:\\OperaAnalytics\\exports\\opera_info_<date-time>.txt - send that file back.
"""
import contextlib
import io
from datetime import datetime

from common import BASE_DIR, ORACLE_SCHEMA, oracle_connect
import find_flash_sources

LOOKUP_TABLES = ["ROOM", "ROOM_REPAIRS", "ROOM_CATEGORY_TEMPLATE", "RESORT_ROOM_CATEGORY", "MARKET_CODES_TEMPLATE",
                 "BUSINESSDATE", "RESERVATION_STAT_DAILY", "RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS",
                 "RESERVATION_DAILY_ELEMENT_NAME"]


def lookup_columns(ora):
    with ora.cursor() as c:
        for t in LOOKUP_TABLES:
            c.execute("""SELECT column_name, data_type FROM all_tab_columns
                         WHERE owner = :o AND table_name = :t ORDER BY column_id""", o=ORACLE_SCHEMA, t=t)
            cols = c.fetchall()
            print(f"\n{t} ({len(cols)} columns)")
            print("  " + ", ".join(n for n, _ in cols) if cols else "  (not visible)")


def my_access(ora):
    with ora.cursor() as c:
        c.execute("SELECT USER FROM dual")
        print(f"\nConnected as: {c.fetchone()[0]}")
        c.execute("""SELECT table_name FROM all_tab_privs
                     WHERE table_schema = :o AND grantee = USER AND privilege = 'SELECT' ORDER BY table_name""",
                  o=ORACLE_SCHEMA)
        print("SELECT granted on: " + ", ".join(r[0] for r in c.fetchall()))
        c.execute("SELECT granted_role FROM user_role_privs ORDER BY 1")
        print("Roles: " + ", ".join(r[0] for r in c.fetchall()))
        c.execute("SELECT * FROM v$version WHERE ROWNUM = 1")
        r = c.fetchone()
        print(f"Database: {r[0] if r else '?'}")


FINANCE_TABLES = ["TRX$_CODES", "FINANCIAL_TRANSACTIONS", "FINANCIAL_TRANSACTIONS_JRNL", "FINANCIAL_STAT_DAILY",
                  "TRX$_CODES_GROUPS", "TRX$_CODES_SUBGROUPS", "TRIAL_BALANCE"]
FINANCE_PATTERNS = ["%TURNAWAY%", "%TRIAL%BAL%", "%TRX$%", "%TC_GROUP%", "%TC_SUBGROUP%", "%FIN%STAT%", "%MANAGER%",
                    "%DEPT%CODE%", "%REVENUE%BUCKET%", "%HK%ROOM%STAT%", "%DAILY%SUMMARY%"]


def finance_catalog(ora):
    """Uses the data dictionary (SELECT_CATALOG_ROLE): names and row counts of tables this account cannot read yet."""
    with ora.cursor() as c:
        names = set(FINANCE_TABLES)
        for pat in FINANCE_PATTERNS:
            c.execute("SELECT table_name FROM dba_tables WHERE owner = :o AND table_name LIKE :p", o=ORACLE_SCHEMA, p=pat)
            names |= {r[0] for r in c.fetchall()}
        for t in sorted(names):
            c.execute("SELECT num_rows, last_analyzed FROM dba_tables WHERE owner = :o AND table_name = :t", o=ORACLE_SCHEMA, t=t)
            meta = c.fetchone()
            if not meta:
                continue
            c.execute("""SELECT column_name, data_type FROM dba_tab_columns WHERE owner = :o AND table_name = :t
                         ORDER BY column_id""", o=ORACLE_SCHEMA, t=t)
            cols = c.fetchall()
            c.execute("""SELECT COUNT(*) FROM all_tab_privs WHERE table_schema = :o AND table_name = :t
                         AND grantee = USER AND privilege = 'SELECT'""", o=ORACLE_SCHEMA, t=t)
            granted = c.fetchone()[0] > 0
            print(f"\n{t}  ({meta[0] or 0} rows, analyzed {meta[1]:%Y-%m-%d})" if meta[1] else f"\n{t}  ({meta[0] or 0} rows)",
                  "- SELECT granted" if granted else "- no access yet")
            print("  " + ", ".join(f"{n}" for n, _ in cols))


def main():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        print(f"OPERA info collected {datetime.now():%Y-%m-%d %H:%M}  (metadata only)")
        with oracle_connect() as ora:
            for title, fn in [("ACCESS", my_access), ("LOOKUP TABLE COLUMNS", lookup_columns),
                              ("FINANCE AND FLASH TABLES (data dictionary - names only)", finance_catalog)]:
                print(f"\n===== {title} =====")
                try:
                    fn(ora)
                except Exception as e:
                    print(f"  could not read: {e}")
        print("\n===== MANAGER FLASH SOURCE TABLES =====")
        try:
            find_flash_sources.main()
        except Exception as e:
            print(f"  could not read: {e}")
    text = buf.getvalue()
    out_dir = BASE_DIR / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"opera_info_{datetime.now():%Y%m%d_%H%M}.txt"
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"\nSaved to {out} - send this file back.")


if __name__ == "__main__":
    main()
