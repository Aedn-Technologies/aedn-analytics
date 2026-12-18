"""Step 4 check: OPERA_ANALYTICS_RO can read the granted tables and can write nothing.

Run AFTER the DBA has applied dba_kit/02_grants_and_views.sql.
"""
from common import ORACLE_SCHEMA, oracle_connect

WRITE_PRIVS = ("INSERT", "UPDATE", "DELETE", "ALTER", "DEBUG", "INDEX", "REFERENCES", "EXECUTE")

with oracle_connect() as ora, ora.cursor() as cur:
    cur.execute("SELECT USER, SYS_CONTEXT('USERENV','DB_NAME'), SYS_CONTEXT('USERENV','SERVICE_NAME') FROM dual")
    print("Connected as %s to %s (%s)" % cur.fetchone())

    cur.execute("SELECT privilege FROM session_privs ORDER BY 1")
    sys_privs = [r[0] for r in cur.fetchall()]
    print("\nSystem privileges:", ", ".join(sys_privs))
    risky = [p for p in sys_privs if " ANY " in f" {p} " or p in ("DBA", "CREATE TABLE")]
    print("  RESULT:", "FAIL - remove: " + ", ".join(risky) if risky else "OK (no ANY/DBA privileges)")

    cur.execute("SELECT role FROM session_roles ORDER BY 1")
    print("Roles:", ", ".join(r[0] for r in cur.fetchall()) or "(none)")

    cur.execute("""SELECT table_name, privilege FROM user_tab_privs
                   WHERE owner = :o AND grantee = USER ORDER BY table_name""", o=ORACLE_SCHEMA)
    grants = cur.fetchall()
    bad = [g for g in grants if g[1] in WRITE_PRIVS]
    print(f"\nObject grants on {ORACLE_SCHEMA}: {len(grants)}")
    print("  RESULT:", "FAIL - write grants found: " + str(bad) if bad else "OK (SELECT only)")

    print("\nRead test (first row only, no data printed):")
    for table in sorted({g[0] for g in grants if g[1] in ("SELECT", "READ")}):
        try:
            cur.execute(f'SELECT COUNT(*) FROM (SELECT 1 FROM {ORACLE_SCHEMA}."{table}" WHERE ROWNUM = 1)')
            print(f"  {table:<34} {'readable' if cur.fetchone()[0] else 'readable, EMPTY'}")
        except Exception as e:  # noqa: BLE001
            print(f"  {table:<34} ERROR {e}")

    try:
        cur.execute(f"SELECT resort, business_date FROM {ORACLE_SCHEMA}.businessdate WHERE state = 'OPEN'")
        for resort, bd in cur.fetchall():
            print(f"\nOPERA business date for {resort}: {bd:%Y-%m-%d}")
    except Exception as e:  # noqa: BLE001
        print(f"\nBusiness date not readable ({e}). Grant SELECT on BUSINESSDATE if it exists.")
