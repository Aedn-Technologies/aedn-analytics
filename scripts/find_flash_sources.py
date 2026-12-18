"""Find the OPERA tables behind the Manager Report and Financial Department Codes reports
(metadata only - table and column NAMES; no data is read). Send the output to the analytics team.

Used to plan phase 2 of the Manager Flash: reading the figures straight from OPERA instead of
from exported XML files.

    python find_flash_sources.py
"""
from common import ORACLE_SCHEMA, oracle_connect

PATTERNS = ["%TRX%CODE%", "%TRX$%", "%FINANCIAL_TRANS%", "%TRIAL%BAL%", "%TURNAWAY%", "%ROOM_STATUS%",
            "%HK%STATUS%", "%MANAGER%", "%REVENUE%STAT%", "%DEPT%CODE%", "%TC_GROUP%", "%TC_SUBGROUP%",
            "%ROOM_REPAIR%", "%OUT_OF_ORDER%", "%BUSINESSDATE%", "%NIGHT_AUDIT%", "%STAT_DAILY%", "%STATISTIC%"]
KEY_COLUMNS = ["TRX_CODE", "TC_GROUP", "TC_SUBGROUP", "TRX_AMOUNT", "NET_AMOUNT", "TRX_DATE", "BUSINESS_DATE",
               "HK_STATUS", "ROOM_STATUS", "TURNAWAY_CODE"]


def main():
    with oracle_connect() as ora, ora.cursor() as c:
        print(f"Tables in {ORACLE_SCHEMA} whose names match the flash report sources\n")
        seen = set()
        for pat in PATTERNS:
            c.execute("""SELECT object_name, object_type FROM all_objects
                         WHERE owner = :o AND object_type IN ('TABLE', 'VIEW') AND object_name LIKE :p
                         ORDER BY object_name""", o=ORACLE_SCHEMA, p=pat)
            for name, typ in c.fetchall():
                if name in seen:
                    continue
                seen.add(name)
                c2 = ora.cursor()
                c2.execute("""SELECT column_name FROM all_tab_columns WHERE owner = :o AND table_name = :t
                              ORDER BY column_id""", o=ORACLE_SCHEMA, t=name)
                cols = [r[0] for r in c2.fetchall()]
                c2.execute("""SELECT COUNT(*) FROM all_tab_privs WHERE table_schema = :o AND table_name = :t
                              AND grantee = USER AND privilege = 'SELECT'""", o=ORACLE_SCHEMA, t=name)
                granted = c2.fetchone()[0] > 0
                print(f"{typ:<5} {name:<40} {'SELECT granted' if granted else 'no access':<14} {len(cols)} cols: "
                      f"{', '.join(cols[:40])}{' ...' if len(cols) > 40 else ''}")
        print("\nOther tables carrying the key flash columns:")
        c.execute(f"""SELECT table_name, LISTAGG(column_name, ', ') WITHIN GROUP (ORDER BY column_name)
                      FROM all_tab_columns WHERE owner = :o AND column_name IN ({", ".join("'" + k + "'" for k in KEY_COLUMNS)})
                      GROUP BY table_name HAVING COUNT(*) >= 2 ORDER BY table_name""", o=ORACLE_SCHEMA)
        for t, cols in c.fetchall():
            if t not in seen:
                print(f"  {t:<40} {cols}")


if __name__ == "__main__":
    main()
