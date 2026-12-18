"""ONE script to run for the next reports: Group Blocks, AR Aging, Changes Log, guest alerts / traces /
notes / preferences, room maintenance, plus a check that guest names are filled on reservations.
python collect_reports_info.py --only 8.x  (cashier, trial balance, night audit, comp, housekeeping
attendants, accompanying guests, room keys, upgrades, currency, repeat stays).
8.x (after DBA script 03i): python collect_reports_info.py --only 8.x
python collect_reports_info.py --only 8.x    (group charges and payments, TA rate pricing)
python collect_reports_info.py --only 8.x   (door-lock format, room-type change labels, accompanying guests)

METADATA AND COUNTS ONLY - table names, column names, row counts, and how many of the next week's
arrivals have a name filled in (a number, never a name). Nothing is changed in OPERA.

    cd C:\\OperaAnalytics\\scripts ; ..\\venv\\Scripts\\Activate.ps1
    python collect_reports_info.py

Writes C:\\OperaAnalytics\\exports\\reports_info_<date-time>.txt - send that file back.
"""
import contextlib
import io
import re
from datetime import datetime

from common import BASE_DIR, ORACLE_SCHEMA, oracle_connect
import live_reports as L

GROUPS = {
    "Group blocks": ["ALLOTMENT%", "%BLOCK%HEADER%", "%BLOCK%DETAIL%", "%BLOCK%GRID%", "GEM$%"],
    "Accounts receivable (AR aging)": ["AR\\_%", "AR$%", "%AGING%", "%INVOICE%"],
    "Deposits": ["%DEPOSIT%"],
    "Travel agent commission (net rate after commission)": ["%COMMISSION%", "%COMM\\_%"],
    "Changes log / user activity": ["%ACTIVITY%LOG%", "%USER%LOG%", "%CHANGE%LOG%", "%AUDIT%TRAIL%",
                                    "RESERVATION_ACTION%", "%\\_ACTION", "ACTION\\_%", "%ACTION_INSTANCE%",
                                    "APPLICATION$USER%", "APP$_USER%", "%USERS", "RESERVATION$\\_HISTORY%",
                                    "RESERVATION%JRNL%", "%ACTIVITY%", "USER\\_LOG%", "%\\_LOG\\_DETAIL%"],
    "Guest alerts, traces, notes, preferences, requests": ["%ALERT%", "%TRACE%", "RESERVATION_COMMENT%", "%RESV%COMMENT%",
                                                          "%PREFERENCE%", "%SPECIAL%REQ%", "%SERVICE%REQ%"],
    "Room maintenance": ["%MAINT%", "%WORK%ORDER%", "%REPAIR%"],
    "Guest profile (for VIP code)": ["NAME"],
    "Manager Flash statistics (turnaways, demand, housekeeping, cancellations, birthdays)": [
        "%TURNAWAY%", "%REGRET%", "%DEMAND%", "%MANAGER%", "%MGR%", "%STATISTIC%", "%STAT\\_DAILY%", "%STAT\\_SUMMARY%",
        "%HK\\_%", "%HOUSEKEEP%", "%ROOM%STATUS%", "%NIGHT%AUDIT%", "%END%OF%DAY%", "%EOD%", "%CANCELL%",
        "%RESV%STAT%", "%INVENTORY%", "%DAILY%SUMMARY%"],
    # ---- 8.x reports (run: python collect_reports_info.py --only 8.x) ----
    "v8.4 cashier and trial balance": ["CASHIER%", "%CASHIER%", "%SHIFT%", "%TRIAL%", "%LEDGER%", "FINANCIAL_STAT_DAILY",
                                       "%BALANCE%", "%END\\_OF\\_DAY%"],
    "v8.4 night audit close": ["NIGHT\\_AUDIT%", "%NIGHT%AUDIT%", "BUSINESSDATE%", "%EOD%"],
    "v8.4 comp accounting": ["COMP\\_%", "%\\_COMP\\_%", "%\\_COMP", "%COMPLIMENT%", "%ROUTING%", "%AUTHORIZER%"],
    "v8.4 housekeeping attendants": ["HK\\_%", "RESORT\\_HK%", "%ATTENDANT%", "%TASK%SHEET%", "%HSK%"],
    "v8.4 accompanying guests": ["%ACCOMP%", "RESERVATION\\_GUEST%", "%RESV%GUEST%", "%ADDITIONAL%NAME%", "%SHARE%"],
    "v8.4 room keys": ["%KEY%", "IFC%", "%\\_IFC%", "%INTERFACE%", "%LOCK%", "%ENCOD%", "%DOOR%", "%WORKSTATION%",
                       "%TERMINAL%"],
    "v8.4 room upgrades": ["%UPSELL%", "%UPGRADE%"],
    "v8.4 resort setup (currency)": ["RESORT", "%CURRENC%"],
    "v8.4 repeat guests and stays": ["%STAY%HIST%", "NAME$\\_STAY%", "%STAY%RECORD%", "%PROFILE%STAT%"],
}
# For the Manager Flash group: also list tables and views by the columns they hold
FLASH_COLUMNS = ["%TURNAWAY%", "%REGRET%", "%DEMAND%", "%BIRTH%", "%HK\\_STATUS%", "%ROOM\\_STATUS%", "%FO\\_STATUS%",
                 "%CLEAN%", "%DIRTY%", "%CANCELLATION\\_DATE%", "%LATE\\_CANC%", "%EXTEN%", "%BEDS%", "%NO\\_OF\\_BEDS%"]
# For the 8.x groups: tables and views by the columns they hold
V84_COLUMNS = ["%ACCOMPAN%", "%ENCODER%", "%KEY\\_%", "%\\_KEY", "%WORKSTATION%", "%CASHIER\\_ID%", "%SHIFT%",
               "%COMP\\_TYPE%", "%COMP\\_%YN%", "%AUTHORIZER%", "%ATTENDANT%", "%BASE\\_CURRENCY%", "%STAY\\_NO%",
               "%LAST\\_STAY%", "%NO\\_OF\\_STAYS%"]
SKIP = ("$BKP", "_BKP", "_OLD", "_TMP", "_TEMP", "_ARC", "_HIST")


def catalog(c, patterns):
    names = set()
    for pat in patterns:
        c.execute("SELECT table_name FROM dba_tables WHERE owner = :o AND table_name LIKE :p ESCAPE '\\'",
                  o=ORACLE_SCHEMA, p=pat)
        names |= {r[0] for r in c.fetchall() if not r[0].endswith(SKIP)}
    rows = []
    for t in sorted(names):
        c.execute("SELECT NVL(num_rows, 0) FROM dba_tables WHERE owner = :o AND table_name = :t", o=ORACLE_SCHEMA, t=t)
        n = c.fetchone()[0]
        c.execute("SELECT column_name || ':' || data_type FROM dba_tab_columns WHERE owner = :o AND table_name = :t "
                  "ORDER BY column_id", o=ORACLE_SCHEMA, t=t)
        cols = [r[0] for r in c.fetchall()]
        c.execute("SELECT COUNT(*) FROM all_tab_privs WHERE table_schema = :o AND table_name = :t AND grantee = USER "
                  "AND privilege = 'SELECT'", o=ORACLE_SCHEMA, t=t)
        rows.append((n, t, c.fetchone()[0] > 0, cols))
    return sorted(rows, key=lambda r: (-r[0], r[1]))


def name_fill(ora):
    """How many arrivals in the next 7 days have a guest name on the reservation (counts only)."""
    rn = L.Probe(ora).cols.get("RESERVATION_NAME", {})
    parts = [f"SUM(CASE WHEN {c} IS NOT NULL THEN 1 ELSE 0 END) AS {c}"
             for c in ("GUEST_LAST_NAME", "GUEST_FIRST_NAME", "SGUEST_NAME", "ARRIVAL_ESTIMATE_TIME") if c in rn]
    with ora.cursor() as c:
        c.execute(f"""SELECT COUNT(*) AS ARRIVALS, {', '.join(parts)}
                      FROM {ORACLE_SCHEMA}.RESERVATION_NAME
                      WHERE RESORT = :r AND BEGIN_DATE >= TRUNC(SYSDATE) AND BEGIN_DATE < TRUNC(SYSDATE) + 7
                        AND RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW')""", r=L.RESORT)
        names = [d[0] for d in c.description]
        for k, v in zip(names, c.fetchone()):
            print(f"  {k:<24} {v}")
        print("\n  Deposit ledger columns on FINANCIAL_TRANSACTIONS: " +
              (", ".join(x for x in L.Probe(ora).cols.get("FINANCIAL_TRANSACTIONS", {}) if "DEP" in x) or "none found"))


def v84_extras(c):
    """Column search plus the kinds of activity OPERA logs (codes and counts only, never descriptions)."""
    print("\n===== V8.4: TABLES AND VIEWS BY COLUMN NAME =====")
    for pat in V84_COLUMNS:
        try:
            c.execute("""SELECT col.table_name, col.column_name, col.data_type, NVL(t.num_rows, 0)
                         FROM dba_tab_columns col
                         LEFT JOIN dba_tables t ON t.owner = col.owner AND t.table_name = col.table_name
                         WHERE col.owner = :o AND col.column_name LIKE :p ESCAPE '\\'
                         ORDER BY 4 DESC, 1""", o=ORACLE_SCHEMA, p=pat)
            hits = [r for r in c.fetchall() if not r[0].endswith(SKIP) and r[3] > 0]
            print(f"\n  columns like {pat.replace(chr(92), '')} (tables with rows): {len(hits)}")
            for t, col, typ, n in hits[:30]:
                print(f"    {t}.{col} ({typ}, {n:,} rows)")
        except Exception as e:  # noqa: BLE001
            print(f"  could not read: {e}")
    print("\n===== V8.4: KINDS OF ACTIVITY LOGGED, LAST 180 DAYS (codes and counts only) =====")
    for title, sql in [
            ("Reservation activity types", f"SELECT ACTION_TYPE, MODULE, COUNT(*), "
             f"SUM(CASE WHEN MACHINE IS NOT NULL THEN 1 ELSE 0 END), SUM(CASE WHEN TERMINAL IS NOT NULL THEN 1 ELSE 0 END) "
             f"FROM {ORACLE_SCHEMA}.RESERVATION_ACTION WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 180 "
             f"GROUP BY ACTION_TYPE, MODULE ORDER BY 3 DESC"),
            ("Financial activity types", f"SELECT FIN_ACTION_TYPE, FIN_ACTION_EVENT, COUNT(*), "
             f"SUM(CASE WHEN MACHINE IS NOT NULL THEN 1 ELSE 0 END), SUM(CASE WHEN REASON_CODE IS NOT NULL THEN 1 ELSE 0 END) "
             f"FROM {ORACLE_SCHEMA}.FIN$_TRAN_ACTION WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 180 "
             f"GROUP BY FIN_ACTION_TYPE, FIN_ACTION_EVENT ORDER BY 3 DESC"),
            ("Comp type codes on reservations", f"SELECT COMP_TYPE_CODE, RESV_STATUS, COUNT(*), 0, 0 "
             f"FROM {ORACLE_SCHEMA}.RESERVATION_NAME WHERE RESORT = :r AND BEGIN_DATE >= TRUNC(SYSDATE) - 180 "
             f"AND COMP_TYPE_CODE IS NOT NULL GROUP BY COMP_TYPE_CODE, RESV_STATUS ORDER BY 3 DESC"),
            ("Cancellation reason codes", f"SELECT CANCELLATION_REASON_CODE, RESV_STATUS, COUNT(*), 0, 0 "
             f"FROM {ORACLE_SCHEMA}.RESERVATION_NAME WHERE RESORT = :r AND CANCELLATION_DATE >= TRUNC(SYSDATE) - 180 "
             f"GROUP BY CANCELLATION_REASON_CODE, RESV_STATUS ORDER BY 3 DESC")]:
        print(f"\n  {title}  (code | sub-code | rows | with machine | with terminal/reason)")
        try:
            c.execute(sql, r=L.RESORT)
            rows = c.fetchall()
            for a, b, n, m, t in rows[:80]:
                print(f"    {a} | {b} | {n:,} | {m:,} | {t:,}")
            if not rows:
                print("    (none)")
        except Exception as e:  # noqa: BLE001
            print(f"    could not read: {e}")


SHAPE_FROM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
SHAPE_TO = "9" * 10 + "A" * 26 + "a" * 26


def _q(c, title, sql, head, limit=60, **binds):
    print(f"\n  {title}  ({head})")
    try:
        c.execute(sql, **binds)
        rows = c.fetchall()
        for r in rows[:limit]:
            print("    " + " | ".join("" if v is None else str(v) for v in r))
        if not rows:
            print("    (none)")
    except Exception as e:  # noqa: BLE001
        print(f"    could not read: {e}")


def v84b_checks(c):
    """Second 8.x check, after the DBA has applied 03i. Codes, counts and value SHAPES only:
    in a shape every digit becomes 9 and every letter A/a, so formats show but no content does."""
    S, R = ORACLE_SCHEMA, L.RESORT
    shape = lambda col: f"SUBSTR(TRANSLATE({col}, '{SHAPE_FROM}', '{SHAPE_TO}'), 1, 32)"  # noqa: E731
    print("\n===== V8.4B: ROOM KEYS (IFC_ACT_TABLE) =====")
    _q(c, "Interface commands", f"SELECT COMMAND, RESULT, COUNT(*) FROM {S}.IFC_ACT_TABLE WHERE RESORT = :r "
       "GROUP BY COMMAND, RESULT ORDER BY 3 DESC", "command | result | rows", 40, r=R)
    try:
        c.execute(f"SELECT COMMAND FROM {S}.IFC_ACT_TABLE WHERE RESORT = :r GROUP BY COMMAND ORDER BY COUNT(*) DESC", r=R)
        cmds = [x[0] for x in c.fetchall()][:8]
    except Exception:  # noqa: BLE001
        cmds = []
    cols = ["EVENT_ID", "ROOM_NUM", "REGISTER", "REGISTER2", "GUEST_NUM", "PARAM1", "PARAM2", "PARAM3", "PARAM4",
            "PARAM5", "PARAM6", "PARAM7", "P_STATION", "LOGIN_NAME"]
    for cmd in cmds:
        for col in cols:
            _q(c, f"command {cmd}: {col} shapes (most common 3, from up to 20,000 rows)",
               f"SELECT * FROM (SELECT {shape(col)} AS shp, COUNT(*) AS n FROM (SELECT {col} FROM {S}.IFC_ACT_TABLE "
               f"WHERE RESORT = :r AND COMMAND = :cmd AND ROWNUM <= 20000) GROUP BY {shape(col)} ORDER BY 2 DESC) "
               "WHERE ROWNUM <= 3", "shape | rows", 3, r=R, cmd=cmd)
    _q(c, "Interface errors by action (last 90 days)", f"SELECT ACTION_NAME, COUNT(*), MIN(INSERT_DATE), MAX(INSERT_DATE) "
       f"FROM {S}.IFC_ERRORS WHERE RESORT = :r AND INSERT_DATE >= SYSDATE - 90 GROUP BY ACTION_NAME ORDER BY 2 DESC",
       "action | rows | first | last", 20, r=R)

    print("\n===== V8.4B: ROOM TYPE CHANGES IN OPERA'S ACTIVITY LOG (last 180 days) =====")
    _q(c, "Wording of room type changes (the room-type part of the description only)",
       f"SELECT * FROM (SELECT REGEXP_SUBSTR(ACTION_DESCRIPTION, 'ROOM ?(TYPE|CATEGORY|CLASS)[^,;]{{0,50}}', 1, 1, 'i') "
       f"AS part, COUNT(*) FROM {S}.RESERVATION_ACTION WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 180 "
       "AND REGEXP_LIKE(ACTION_DESCRIPTION, 'ROOM ?(TYPE|CATEGORY|CLASS)', 'i') "
       "GROUP BY REGEXP_SUBSTR(ACTION_DESCRIPTION, 'ROOM ?(TYPE|CATEGORY|CLASS)[^,;]{0,50}', 1, 1, 'i') "
       "ORDER BY 2 DESC) WHERE ROWNUM <= 15", "part | rows", 15, r=R)
    _q(c, "Room type changes by activity type and module", f"SELECT ACTION_TYPE, MODULE, COUNT(*) FROM {S}.RESERVATION_ACTION "
       "WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 180 AND REGEXP_LIKE(ACTION_DESCRIPTION, "
       "'ROOM ?(TYPE|CATEGORY|CLASS)', 'i') GROUP BY ACTION_TYPE, MODULE ORDER BY 3 DESC", "type | module | rows", 15, r=R)
    _q(c, "Descriptions mentioning UPGRADE or CANCEL (counts)", f"SELECT ACTION_TYPE, "
       "SUM(CASE WHEN UPPER(ACTION_DESCRIPTION) LIKE '%UPGRADE%' THEN 1 ELSE 0 END), "
       "SUM(CASE WHEN UPPER(ACTION_DESCRIPTION) LIKE '%CANCEL%' THEN 1 ELSE 0 END) "
       f"FROM {S}.RESERVATION_ACTION WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 180 "
       "GROUP BY ACTION_TYPE HAVING SUM(CASE WHEN UPPER(ACTION_DESCRIPTION) LIKE '%UPGRADE%' "
       "OR UPPER(ACTION_DESCRIPTION) LIKE '%CANCEL%' THEN 1 ELSE 0 END) > 0 ORDER BY 3 DESC",
       "type | upgrade | cancel", 15, r=R)

    print("\n===== V8.4B: ACCOMPANYING GUESTS (how OPERA stores them - dictionary only) =====")
    _q(c, "Views and tables with ACCOMP in a name or column", "SELECT DISTINCT table_name, column_name FROM dba_tab_columns "
       "WHERE owner = :o AND (table_name LIKE '%ACCOMP%' OR column_name LIKE '%ACCOMP%') ORDER BY 1, 2",
       "object | column", 40, o=S)
    try:
        c.execute("SELECT view_name, text FROM dba_views WHERE owner = :o AND view_name LIKE '%ACCOMP%'", o=S)
        for name, text in c.fetchall():
            print(f"\n  definition of {name} (first 3,000 characters):")
            print("    " + (text or "")[:3000].replace("\n", "\n    "))
    except Exception as e:  # noqa: BLE001
        print(f"  could not read view text: {e}")

    print("\n===== V8.4B: FINANCE CODES (last 30 days, codes and counts only) =====")
    _q(c, "Posting subtype x transaction type", f"SELECT ft.FT_SUBTYPE, tc.TC_TRANSACTION_TYPE, COUNT(*), "
       f"ROUND(SUM(ft.TRX_AMOUNT)) FROM {S}.FINANCIAL_TRANSACTIONS ft JOIN {S}.TRX$_CODES tc ON tc.RESORT = ft.RESORT "
       f"AND tc.TRX_CODE = ft.TRX_CODE WHERE ft.RESORT = :r AND ft.BUSINESS_DATE >= TRUNC(SYSDATE) - 30 "
       "GROUP BY ft.FT_SUBTYPE, tc.TC_TRANSACTION_TYPE ORDER BY 3 DESC", "subtype | type | rows | amount", 30, r=R)
    _q(c, "Comp transaction codes (TRX$_CODES.COMP_YN = 'Y') and postings in the last 180 days",
       f"SELECT tc.TRX_CODE, tc.DESCRIPTION, tc.TC_GROUP, COUNT(ft.TRX_NO), ROUND(SUM(ft.TRX_AMOUNT)) "
       f"FROM {S}.TRX$_CODES tc LEFT JOIN {S}.FINANCIAL_TRANSACTIONS ft ON ft.RESORT = tc.RESORT AND ft.TRX_CODE = tc.TRX_CODE "
       "AND ft.BUSINESS_DATE >= TRUNC(SYSDATE) - 180 WHERE tc.RESORT = :r AND tc.COMP_YN = 'Y' "
       "GROUP BY tc.TRX_CODE, tc.DESCRIPTION, tc.TC_GROUP ORDER BY 4 DESC", "code | description | group | rows | amount",
       40, r=R)
    _q(c, "Postings with a comp type or an authoriser (last 180 days)", f"SELECT COUNT(*), "
       "SUM(CASE WHEN COMP_TYPE_CODE IS NOT NULL THEN 1 ELSE 0 END), SUM(CASE WHEN AUTHORIZER_ID IS NOT NULL THEN 1 ELSE 0 END) "
       f"FROM {S}.FINANCIAL_TRANSACTIONS WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 180",
       "rows | with comp type | with authoriser", 1, r=R)
    _q(c, "Comp routing instructions (last 365 days)", f"SELECT ROUTING_TYPE, COMP_TYPE_CODE, COUNT(*), "
       "SUM(CASE WHEN AUTHORIZER_ID IS NOT NULL THEN 1 ELSE 0 END) "
       f"FROM {S}.TRX_ROUTING_INSTRUCTIONS WHERE RESORT = :r AND INSERT_DATE >= SYSDATE - 365 "
       "GROUP BY ROUTING_TYPE, COMP_TYPE_CODE ORDER BY 3 DESC", "routing type | comp type | rows | with authoriser", 20, r=R)

    print("\n===== V8.4B: NIGHT AUDIT, TRIAL BALANCE, HOUSEKEEPING (codes and counts) =====")
    _q(c, "Night audit steps (last 30 days)", f"SELECT JOB_NAME, STATUS, COUNT(*), ROUND(AVG((END_TIME - START_TIME) * 1440), 1) "
       f"FROM {S}.NIGHT_AUDIT_JURNAL WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 30 "
       "GROUP BY JOB_NAME, STATUS ORDER BY 3 DESC", "job | status | runs | avg minutes", 40, r=R)
    _q(c, "Night audit checks (last 30 days)", f"SELECT ROOM_P_YN, FIX_CHARGES_P_YN, PACKAGE_P_YN, "
       "CASE WHEN ERRORS IS NULL THEN 'no error' ELSE 'error' END, COUNT(*) "
       f"FROM {S}.NIGHT_AUDIT_CHECK WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 30 "
       "GROUP BY ROOM_P_YN, FIX_CHARGES_P_YN, PACKAGE_P_YN, CASE WHEN ERRORS IS NULL THEN 'no error' ELSE 'error' END "
       "ORDER BY 5 DESC", "room posted | fixed charges | packages | errors | rows", 20, r=R)
    _q(c, "Trial balance: last 5 dates loaded", f"SELECT * FROM (SELECT TRUNC(TRX_DATE), COUNT(*), "
       "ROUND(SUM(NVL(GUEST_LED_DEBIT,0) - NVL(GUEST_LED_CREDIT,0))), ROUND(SUM(NVL(REVENUE,0))) "
       f"FROM {S}.TRIAL_BALANCE WHERE RESORT = :r GROUP BY TRUNC(TRX_DATE) ORDER BY 1 DESC) WHERE ROWNUM <= 5",
       "date | rows | guest ledger net | revenue", 5, r=R)
    _q(c, "Cashier closures: last 5 business dates", f"SELECT * FROM (SELECT TRUNC(BUSINESS_DATE), COUNT(*), "
       "SUM(CASE WHEN AUTO_CLOSED_DURING_EOD_YN = 'Y' THEN 1 ELSE 0 END) "
       f"FROM {S}.CASHIER$_CLOSURES WHERE RESORT = :r GROUP BY TRUNC(BUSINESS_DATE) ORDER BY 1 DESC) WHERE ROWNUM <= 5",
       "date | closures | closed by night audit", 5, r=R)
    _q(c, "Rooms per housekeeping section, and staff per section", f"SELECT r.HK_SECTION_CODE, COUNT(*), "
       f"(SELECT COUNT(*) FROM {S}.V_ANALYTICS_HK_STAFF s WHERE s.RESORT = r.RESORT AND s.HK_SECTION_CODE = r.HK_SECTION_CODE "
       f"AND s.INACTIVE_DATE IS NULL) FROM {S}.ROOM r WHERE r.RESORT = :r AND NVL(r.PSEUDO_YN, 'N') <> 'Y' "
       "GROUP BY r.RESORT, r.HK_SECTION_CODE ORDER BY 1", "section | rooms | active staff", 60, r=R)


def v84c_checks(c):
    """Third 8.x check: door-lock message format (no guest-name fields), the field labels OPERA writes in
    'UPDATE RESERVATION' entries, accompanying guests (NAME_USAGE_TYPE 'AG') and comp authorisers. Codes, counts,
    labels and timestamps only."""
    S, R = ORACLE_SCHEMA, L.RESORT
    print("\n===== V8.4C: DOOR-LOCK MESSAGES (IFC_ACT_TABLE; name fields PARAM1 / PARAM6 not read) =====")
    _q(c, "Oldest and newest EVENT_ID, and row count", f"SELECT MIN(EVENT_ID), MAX(EVENT_ID), COUNT(*) FROM {S}.IFC_ACT_TABLE "
       "WHERE RESORT = :r", "oldest | newest | rows", 1, r=R)
    _q(c, "Five latest key messages (time, command, room, flags, dates, station, user)",
       f"SELECT * FROM (SELECT EVENT_ID, COMMAND, ROOM_NUM, PARAM2, PARAM3, PARAM4, PARAM7, P_STATION, LOGIN_NAME "
       f"FROM {S}.IFC_ACT_TABLE WHERE RESORT = :r AND COMMAND IN ('0201', '0202', '0301', '0302') ORDER BY EVENT_ID DESC) "
       "WHERE ROWNUM <= 5", "event | command | room | p2 | p3 | p4 | p7 | station | user", 5, r=R)
    for cmd in ("0201", "0202"):
        _q(c, f"command {cmd}: PARAM2 values", f"SELECT PARAM2, COUNT(*) FROM {S}.IFC_ACT_TABLE WHERE RESORT = :r "
           "AND COMMAND = :cmd GROUP BY PARAM2 ORDER BY 2 DESC", "value | rows", 10, r=R, cmd=cmd)
        _q(c, f"command {cmd}: first letter and length of PARAM7", f"SELECT SUBSTR(PARAM7, 1, 1), LENGTH(PARAM7), COUNT(*) "
           f"FROM {S}.IFC_ACT_TABLE WHERE RESORT = :r AND COMMAND = :cmd GROUP BY SUBSTR(PARAM7, 1, 1), LENGTH(PARAM7) "
           "ORDER BY 3 DESC", "letter | length | rows", 10, r=R, cmd=cmd)
    _q(c, "Workstations sending key messages", f"SELECT P_STATION, COUNT(*) FROM {S}.IFC_ACT_TABLE WHERE RESORT = :r "
       "AND COMMAND IN ('0201', '0202') GROUP BY P_STATION ORDER BY 2 DESC", "station | rows", 30, r=R)
    _q(c, "Interface names (IFC$_CTRL is not granted - skipped if no access)", f"SELECT IFC_TYPE, NAME, ACTIVE FROM {S}.IFC$_CTRL "
       "WHERE RESORT = :r", "type | name | active", 30, r=R)

    print("\n===== V8.4C: FIELD LABELS IN 'UPDATE RESERVATION' ENTRIES (last 180 days) =====")
    _q(c, "Most common labels (text before ':', '=', '->' or ' changed')",
       f"SELECT * FROM (SELECT TRIM(REGEXP_SUBSTR(ACTION_DESCRIPTION, '[A-Za-z_ ]{{2,30}}(:|=|->| changed| CHANGED)', 1, 1)) "
       f"AS label, COUNT(*) FROM {S}.RESERVATION_ACTION WHERE RESORT = :r AND ACTION_TYPE = 'UPDATE RESERVATION' "
       "AND BUSINESS_DATE >= TRUNC(SYSDATE) - 180 "
       "GROUP BY TRIM(REGEXP_SUBSTR(ACTION_DESCRIPTION, '[A-Za-z_ ]{2,30}(:|=|->| changed| CHANGED)', 1, 1)) "
       "ORDER BY 2 DESC) WHERE ROWNUM <= 40", "label | rows", 40, r=R)
    _q(c, "Entries naming a room type next to a change word",
       f"SELECT * FROM (SELECT REGEXP_SUBSTR(ACTION_DESCRIPTION, '(ROOM ?TYPE|ROOM CATEGORY|RTC)[^,;]{{0,25}}(FROM|TO|->|CHANGED)[^,;]{{0,25}}', "
       f"1, 1, 'i') AS part, COUNT(*) FROM {S}.RESERVATION_ACTION WHERE RESORT = :r AND ACTION_TYPE = 'UPDATE RESERVATION' "
       "AND BUSINESS_DATE >= TRUNC(SYSDATE) - 180 AND REGEXP_LIKE(ACTION_DESCRIPTION, "
       "'(ROOM ?TYPE|ROOM CATEGORY|RTC)[^,;]{0,25}(FROM|TO|->|CHANGED)', 'i') "
       "GROUP BY REGEXP_SUBSTR(ACTION_DESCRIPTION, '(ROOM ?TYPE|ROOM CATEGORY|RTC)[^,;]{0,25}(FROM|TO|->|CHANGED)[^,;]{0,25}', 1, 1, 'i') "
       "ORDER BY 2 DESC) WHERE ROWNUM <= 15", "part | rows", 15, r=R)

    print("\n===== V8.4C: ACCOMPANYING GUESTS (NAME_USAGE_TYPE) AND COMP AUTHORISERS (last 365 days) =====")
    _q(c, "Reservation name rows by usage type", f"SELECT NAME_USAGE_TYPE, RESV_STATUS, COUNT(*), "
       "SUM(CASE WHEN PARENT_RESV_NAME_ID IS NOT NULL THEN 1 ELSE 0 END), "
       "SUM(CASE WHEN AUTHORIZER_ID IS NOT NULL THEN 1 ELSE 0 END) "
       f"FROM {S}.RESERVATION_NAME WHERE RESORT = :r AND BEGIN_DATE >= TRUNC(SYSDATE) - 365 "
       "GROUP BY NAME_USAGE_TYPE, RESV_STATUS ORDER BY 3 DESC",
       "usage type | status | rows | with parent | with authoriser", 30, r=R)
    _q(c, "Accompanying rows: parent found, same dates as parent, own nightly statistics",
       f"SELECT COUNT(*), SUM(CASE WHEN p.RESV_NAME_ID IS NOT NULL THEN 1 ELSE 0 END), "
       "SUM(CASE WHEN TRUNC(a.BEGIN_DATE) = TRUNC(p.BEGIN_DATE) AND TRUNC(a.END_DATE) = TRUNC(p.END_DATE) THEN 1 ELSE 0 END), "
       f"SUM(CASE WHEN EXISTS (SELECT 1 FROM {S}.RESERVATION_STAT_DAILY s WHERE s.RESORT = a.RESORT "
       "AND s.RESV_NAME_ID = a.RESV_NAME_ID) THEN 1 ELSE 0 END) "
       f"FROM {S}.RESERVATION_NAME a LEFT JOIN {S}.RESERVATION_NAME p ON p.RESORT = a.RESORT "
       "AND p.RESV_NAME_ID = a.PARENT_RESV_NAME_ID "
       "WHERE a.RESORT = :r AND a.NAME_USAGE_TYPE = 'AG' AND a.BEGIN_DATE >= TRUNC(SYSDATE) - 90",
       "AG rows | parent found | same dates | with own statistics", 1, r=R)
    _q(c, "Comp and house-use nights with an authoriser on the reservation (last 90 days)",
       f"SELECT s.COMPLIMENTARY_YN, s.HOUSE_USE_YN, COUNT(*), SUM(CASE WHEN n.AUTHORIZER_ID IS NOT NULL THEN 1 ELSE 0 END) "
       f"FROM {S}.RESERVATION_STAT_DAILY s JOIN {S}.RESERVATION_NAME n ON n.RESORT = s.RESORT AND n.RESV_NAME_ID = s.RESV_NAME_ID "
       "WHERE s.RESORT = :r AND s.BUSINESS_DATE >= TRUNC(SYSDATE) - 90 "
       "AND (s.COMPLIMENTARY_YN = 'Y' OR s.HOUSE_USE_YN = 'Y') GROUP BY s.COMPLIMENTARY_YN, s.HOUSE_USE_YN",
       "comp | house use | nights | with authoriser", 5, r=R)


def v85_checks(c):
    """8.x check (after DBA script 03l): how group bookings are charged and paid, and how TA rate codes are priced.
    Totals across ALL groups by transaction type - no guest names, no per-guest or per-group amounts."""
    S, R = ORACLE_SCHEMA, L.RESORT
    blk = f"""WITH b AS (SELECT ALLOTMENT_HEADER_ID, DEFAULT_PM_RESV_NAME_ID AS PM FROM {S}.V_ANALYTICS_BLOCKS
                  WHERE RESORT = :r AND END_DATE BETWEEN SYSDATE - 180 AND SYSDATE),
     m AS (SELECT DISTINCT dn.RESV_NAME_ID, e.ALLOTMENT_HEADER_ID
             FROM {S}.RESERVATION_DAILY_ELEMENTS e
             JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn ON dn.RESORT = e.RESORT
                  AND dn.RESV_DAILY_EL_SEQ = e.RESV_DAILY_EL_SEQ AND dn.RESERVATION_DATE = e.RESERVATION_DATE
             JOIN b ON b.ALLOTMENT_HEADER_ID = e.ALLOTMENT_HEADER_ID
            WHERE e.RESORT = :r),
     g AS (SELECT RESV_NAME_ID, ALLOTMENT_HEADER_ID, 'member' AS KIND FROM m
           UNION SELECT PM, ALLOTMENT_HEADER_ID, 'master' FROM b WHERE PM IS NOT NULL)"""
    print("\n===== V8.5: GROUP BLOCKS THAT DEPARTED IN THE LAST 180 DAYS =====")
    _q(c, "Blocks, reservations and master reservations", blk + "\nSELECT COUNT(DISTINCT ALLOTMENT_HEADER_ID), "
       "COUNT(DISTINCT CASE WHEN KIND = 'member' THEN RESV_NAME_ID END), "
       "COUNT(DISTINCT CASE WHEN KIND = 'master' THEN RESV_NAME_ID END) FROM g",
       "blocks | member reservations | master reservations", 1, r=R)
    _q(c, "Postings on group reservations by transaction type, subtype and sign (totals over all groups)",
       blk + f"""
SELECT g.KIND, tc.TC_TRANSACTION_TYPE, NVL(TRIM(ft.FT_SUBTYPE), '-'), CASE WHEN ft.TRX_AMOUNT < 0 THEN '-' ELSE '+' END,
       COUNT(*), ROUND(SUM(ft.TRX_AMOUNT))
FROM g JOIN {S}.FINANCIAL_TRANSACTIONS ft ON ft.RESORT = :r AND ft.RESV_NAME_ID = g.RESV_NAME_ID
LEFT JOIN {S}.TRX$_CODES tc ON tc.RESORT = ft.RESORT AND tc.TRX_CODE = ft.TRX_CODE
GROUP BY g.KIND, tc.TC_TRANSACTION_TYPE, NVL(TRIM(ft.FT_SUBTYPE), '-'), CASE WHEN ft.TRX_AMOUNT < 0 THEN '-' ELSE '+' END
ORDER BY 1, 5 DESC""", "who | trx type | subtype | sign | postings | total", 40, r=R)
    _q(c, "Payment-type codes used on group reservations (code, description, postings)", blk + f"""
SELECT * FROM (SELECT ft.TRX_CODE, MAX(tc.DESCRIPTION), MAX(tc.TC_TRANSACTION_TYPE), COUNT(*)
FROM g JOIN {S}.FINANCIAL_TRANSACTIONS ft ON ft.RESORT = :r AND ft.RESV_NAME_ID = g.RESV_NAME_ID
LEFT JOIN {S}.TRX$_CODES tc ON tc.RESORT = ft.RESORT AND tc.TRX_CODE = ft.TRX_CODE
WHERE ft.TRX_AMOUNT < 0 GROUP BY ft.TRX_CODE ORDER BY 4 DESC) WHERE ROWNUM <= 25""",
       "code | description | type | postings", 25, r=R)
    _q(c, "City-ledger (AR) invoices from group reservations", blk + f"""
SELECT g.KIND, COUNT(*), COUNT(a.INVOICE_CLOSE_DATE), MIN(TO_CHAR(a.PAID)), MAX(TO_CHAR(a.PAID))
FROM g JOIN {S}.AR_INVOICE_HEADER a ON a.RESORT = :r AND a.RESV_NAME_ID = g.RESV_NAME_ID GROUP BY g.KIND""",
       "who | invoices | closed | PAID min | PAID max", 5, r=R)
    _q(c, "Group statistics vs postings, by month (room revenue in GROUP_STAT_DAILY; all postings on group reservations)",
       blk + f"""
SELECT x.M, x.GS_ROOM_REV, y.FT_POSITIVE, y.FT_NEGATIVE FROM
 (SELECT TO_CHAR(s.BUSINESS_DATE, 'YYYY-MM') M, ROUND(SUM(s.TOTAL_ROOM_REVENUE)) GS_ROOM_REV
    FROM {S}.GROUP_STAT_DAILY s JOIN b ON b.ALLOTMENT_HEADER_ID = s.ALLOTMENT_HEADER_ID
   WHERE s.RESORT = :r GROUP BY TO_CHAR(s.BUSINESS_DATE, 'YYYY-MM')) x
LEFT JOIN
 (SELECT TO_CHAR(ft.BUSINESS_DATE, 'YYYY-MM') M, ROUND(SUM(CASE WHEN ft.TRX_AMOUNT > 0 THEN ft.TRX_AMOUNT END)) FT_POSITIVE,
         ROUND(SUM(CASE WHEN ft.TRX_AMOUNT < 0 THEN ft.TRX_AMOUNT END)) FT_NEGATIVE
    FROM g JOIN {S}.FINANCIAL_TRANSACTIONS ft ON ft.RESORT = :r AND ft.RESV_NAME_ID = g.RESV_NAME_ID
   WHERE NVL(TRIM(ft.FT_SUBTYPE), '-') <> 'PK' GROUP BY TO_CHAR(ft.BUSINESS_DATE, 'YYYY-MM')) y ON y.M = x.M
ORDER BY 1""", "month | group stats room revenue | postings + | postings -", 12, r=R)
    print("\n===== V8.5: HOW TA RATE CODES ARE PRICED (average nightly rate by rate code and room type, last 12 months) =====")
    _q(c, "Top rate code / room type combinations by nights", f"""
SELECT * FROM (SELECT dn.RATE_CODE, e.ROOM_CATEGORY, COUNT(*), ROUND(AVG(e.RATE_AMOUNT), 2)
FROM {S}.RESERVATION_DAILY_ELEMENTS e
JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn ON dn.RESORT = e.RESORT AND dn.RESV_DAILY_EL_SEQ = e.RESV_DAILY_EL_SEQ
     AND dn.RESERVATION_DATE = e.RESERVATION_DATE
WHERE e.RESORT = :r AND e.RESERVATION_DATE >= ADD_MONTHS(TRUNC(SYSDATE), -12) AND e.RESERVATION_DATE < TRUNC(SYSDATE)
  AND NVL(e.RATE_AMOUNT, 0) > 0
GROUP BY dn.RATE_CODE, e.ROOM_CATEGORY ORDER BY 3 DESC) WHERE ROWNUM <= 60""",
       "rate code | room type | nights | average rate", 60, r=R)


V86_WORDS = set("""RATE RATES CODE AMOUNT FROM TO CHANGED CHANGE OLD NEW DISCOUNT DISCOUNTED OVERRIDE OVERRIDDEN FIXED
ROOM TYPE NIGHT NIGHTS ARRIVAL DEPARTURE DATE EARLY LATE PERCENT PERC AMT FOR ON BY AND THE OF A IS WAS RTC RMTYPECH
PACKAGE PKG COMP HOUSE USE MARKET SOURCE BLOCK ALLOTMENT CHECK IN OUT CANCEL NO SHOW""".split())


def _shape(text):
    d = re.sub(r"[0-9]", "9", (text or "").upper())
    return re.sub(r"[A-Z][A-Z_']*", lambda m: m.group(0) if m.group(0) in V86_WORDS else "~", d)[:140]


def v86_checks(c):
    """8.x check: rate changes and early departures in OPERA's change history (wording masked), credit and voucher
    codes, payment codes, room-charge codes, discount columns, block cut-off dates. Codes, counts and totals only."""
    S, R = ORACLE_SCHEMA, L.RESORT
    print("\n===== V8.6: CHANGE-HISTORY TYPES ABOUT RATES, DISCOUNTS AND DEPARTURES (last 30 days) =====")
    _q(c, "Activity types", f"""
SELECT ACTION_TYPE, COUNT(*) FROM {S}.RESERVATION_ACTION
WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 31 AND INSERT_DATE >= SYSDATE - 30
  AND (UPPER(ACTION_TYPE) LIKE '%RATE%' OR UPPER(ACTION_TYPE) LIKE '%DISC%' OR UPPER(ACTION_TYPE) LIKE '%DEPART%'
       OR UPPER(ACTION_TYPE) LIKE '%EARLY%' OR UPPER(ACTION_TYPE) LIKE '%COMP%' OR UPPER(ACTION_TYPE) LIKE '%ROOM MOVE%'
       OR UPPER(ACTION_TYPE) LIKE 'UPDATE RESERVATION%')
GROUP BY ACTION_TYPE ORDER BY 2 DESC""", "action type | entries", 30, r=R)
    print("\n  How rate changes are worded (digits as 9, other words as ~; no names):")
    try:
        c.execute(f"""SELECT ACTION_TYPE, ACTION_DESCRIPTION FROM {S}.RESERVATION_ACTION
WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 8 AND INSERT_DATE >= SYSDATE - 7
  AND (UPPER(ACTION_DESCRIPTION) LIKE '%RATE%' OR UPPER(ACTION_DESCRIPTION) LIKE '%DISC%') AND ROWNUM <= 5000""", r=R)
        from collections import Counter
        cnt = Counter((t, _shape(d)) for t, d in c.fetchall())
        for (t, sh), n in cnt.most_common(25):
            print(f"    {n:>5}  {t:<22} {sh}")
        if not cnt:
            print("    (none)")
    except Exception as e:  # noqa: BLE001
        print(f"    (skipped: {str(e).splitlines()[0][:150]})")
    print("\n===== V8.6: CREDIT, VOUCHER, GIFT AND DEPOSIT CODES (last 24 months, totals over all postings) =====")
    _q(c, "Codes", f"""
SELECT tc.TRX_CODE, MAX(tc.DESCRIPTION), MAX(TRIM(tc.TC_TRANSACTION_TYPE)), MAX(tc.TC_GROUP), COUNT(ft.TRX_CODE),
       ROUND(SUM(ft.TRX_AMOUNT))
FROM {S}.TRX$_CODES tc
LEFT JOIN {S}.FINANCIAL_TRANSACTIONS ft ON ft.RESORT = tc.RESORT AND ft.TRX_CODE = tc.TRX_CODE
     AND ft.BUSINESS_DATE >= ADD_MONTHS(TRUNC(SYSDATE), -24)
WHERE tc.RESORT = :r AND (UPPER(tc.DESCRIPTION) LIKE '%CREDIT%' OR UPPER(tc.DESCRIPTION) LIKE '%VOUCHER%'
      OR UPPER(tc.DESCRIPTION) LIKE '%GIFT%' OR UPPER(tc.DESCRIPTION) LIKE '%FUTURE%' OR UPPER(tc.DESCRIPTION) LIKE '%BUCK%')
GROUP BY tc.TRX_CODE ORDER BY 5 DESC""", "code | description | type | group | postings | total", 40, r=R)
    print("\n===== V8.6: PAYMENT CODES (type FC), last 90 days =====")
    _q(c, "Payment codes", f"""
SELECT * FROM (SELECT ft.TRX_CODE, MAX(tc.DESCRIPTION), COUNT(*), ROUND(SUM(NVL(ft.GUEST_ACCOUNT_CREDIT, 0)))
FROM {S}.FINANCIAL_TRANSACTIONS ft JOIN {S}.TRX$_CODES tc ON tc.RESORT = ft.RESORT AND tc.TRX_CODE = ft.TRX_CODE
WHERE ft.RESORT = :r AND ft.BUSINESS_DATE >= TRUNC(SYSDATE) - 90 AND TRIM(tc.TC_TRANSACTION_TYPE) = 'FC'
GROUP BY ft.TRX_CODE ORDER BY 3 DESC) WHERE ROWNUM <= 40""", "code | description | postings | credits", 40, r=R)
    print("\n===== V8.6: TRANSACTION GROUPS (to find room-charge codes) =====")
    _q(c, "Groups", f"""
SELECT TC_GROUP, TRIM(TC_TRANSACTION_TYPE), COUNT(*), MIN(TRX_CODE) || ' .. ' || MAX(TRX_CODE)
FROM {S}.TRX$_CODES WHERE RESORT = :r GROUP BY TC_GROUP, TRIM(TC_TRANSACTION_TYPE) ORDER BY 1""",
       "group | type | codes | range", 60, r=R)
    _q(c, "Room-revenue codes posted last night", f"""
SELECT * FROM (SELECT ft.TRX_CODE, MAX(tc.DESCRIPTION), MAX(tc.TC_GROUP), COUNT(*)
FROM {S}.FINANCIAL_TRANSACTIONS ft JOIN {S}.TRX$_CODES tc ON tc.RESORT = ft.RESORT AND tc.TRX_CODE = ft.TRX_CODE
WHERE ft.RESORT = :r AND ft.BUSINESS_DATE = (SELECT MAX(BUSINESS_DATE) - 1 FROM {S}.FINANCIAL_TRANSACTIONS WHERE RESORT = :r
      AND BUSINESS_DATE >= TRUNC(SYSDATE) - 5)
  AND TRIM(tc.TC_TRANSACTION_TYPE) = 'C'
GROUP BY ft.TRX_CODE ORDER BY 4 DESC) WHERE ROWNUM <= 15""", "code | description | group | postings", 15, r=R)
    print("\n===== V8.6: COLUMNS FOR DISCOUNTS, FIXED RATES AND EARLY DEPARTURE =====")
    _q(c, "Columns", f"""
SELECT table_name, column_name FROM all_tab_columns WHERE owner = :o
  AND table_name IN ('RESERVATION_NAME', 'RESERVATION_DAILY_ELEMENTS', 'RESERVATION_DAILY_ELEMENT_NAME')
  AND (column_name LIKE '%DISC%' OR column_name LIKE '%FIXED%' OR column_name LIKE '%OVERRIDE%' OR column_name LIKE '%EARLY%'
       OR column_name LIKE '%ORIGINAL%' OR column_name LIKE '%RATE_AMOUNT%' OR column_name LIKE '%BASE_RATE%')
ORDER BY 1, 2""", "table | column", 40, o=S)
    print("\n===== V8.6: BLOCK CUT-OFF DATES (blocks arriving next 120 days) =====")
    _q(c, "Cut-off", f"""
SELECT BOOKING_STATUS, COUNT(*), COUNT(INV_CUTOFF_DATE), COUNT(INV_CUTOFF_DAYS),
       TO_CHAR(MIN(INV_CUTOFF_DATE), 'YYYY-MM-DD') || ' .. ' || TO_CHAR(MAX(INV_CUTOFF_DATE), 'YYYY-MM-DD')
FROM {S}.V_ANALYTICS_BLOCKS WHERE RESORT = :r AND BEGIN_DATE BETWEEN TRUNC(SYSDATE) AND TRUNC(SYSDATE) + 120
GROUP BY BOOKING_STATUS""", "status | blocks | cut-off date | cut-off days | date range", 10, r=R)


def v88_checks():
    """8.x check (warehouse only): rows in the new tables, non-room revenue codes (so Finance can say which are package
    allocations, not extras), and how much agent revenue has no commission line or rule. Codes and totals only."""
    from common import pg_connect

    def q(c, title, sql, head, limit=60):
        print(f"\n  {title}  ({head})")
        try:
            c.execute(sql)
            rows = c.fetchall()
            for r in rows[:limit]:
                print("    " + " | ".join("" if v is None else str(v) for v in r))
            if not rows:
                print("    (none)")
        except Exception as e:  # noqa: BLE001
            c.connection.rollback()
            print(f"    (skipped: {str(e).splitlines()[0][:150]})")
    with pg_connect() as pg, pg.cursor() as c:
        print("\n===== V8.8: NEW REPORT TABLES =====")
        q(c, "Rows", """SELECT 'rpt_ops_forecast', COUNT(*), MIN(stay_date)::text, MAX(stay_date)::text FROM reporting.rpt_ops_forecast
UNION ALL SELECT 'rpt_extras_monthly', COUNT(*), MIN(month)::text, MAX(month)::text FROM reporting.rpt_extras_monthly
UNION ALL SELECT 'rpt_channel_value', COUNT(*), MIN(month)::text, MAX(month)::text FROM reporting.rpt_channel_value""",
          "table | rows | from | to")
        print("\n===== V8.8: NON-ROOM REVENUE CODES, LAST 12 MONTHS (mark the package allocations) =====")
        q(c, "Codes", """SELECT trx_code, MAX(description), ROUND(SUM(amount)), MAX(basis)
FROM reporting.rpt_extras_monthly WHERE month >= (date_trunc('month', CURRENT_DATE) - INTERVAL '12 months')::date
GROUP BY trx_code ORDER BY 3 DESC NULLS LAST""", "code | description | amount | basis", 80)
        q(c, "Excluded now", "SELECT value FROM hotel.forecast_settings WHERE setting = 'extras_exclude_codes'", "codes")
        print("\n===== V8.8: COMMISSION COVERAGE, STAYED LAST 12 MONTHS =====")
        q(c, "By channel", """SELECT channel, ROUND(SUM(gross_revenue)), ROUND(SUM(COALESCE(commission_confirmed, 0))),
       ROUND(SUM(COALESCE(commission_estimated, 0))), ROUND(SUM(COALESCE(net_rate_revenue, 0))),
       ROUND(SUM(COALESCE(revenue_not_recorded, 0)))
FROM reporting.rpt_channel_value WHERE period = 'Stayed' AND month >= (date_trunc('month', CURRENT_DATE) - INTERVAL '12 months')::date
GROUP BY channel ORDER BY 2 DESC""", "channel | gross | confirmed | from rules | on net codes | not recorded")
        q(c, "Rules", """SELECT rule_type, COUNT(*), COUNT(verified_by) FROM hotel.commission_rules WHERE ended_at IS NULL
GROUP BY rule_type""", "rule type | rules | verified")
        q(c, "Net rate pattern", "SELECT value FROM hotel.forecast_settings WHERE setting = 'net_rate_code_pattern'", "pattern")


def v89_checks():
    """8.x check (warehouse only): which OPERA rate columns were copied (names only) and counts - so column names can
    be matched if this OPERA uses others."""
    from common import pg_connect

    def q(c, title, sql, head, limit=80):
        print(f"\n  {title}  ({head})")
        try:
            c.execute(sql)
            rows = c.fetchall()
            for r in rows[:limit]:
                print("    " + " | ".join("" if v is None else str(v) for v in r))
            if not rows:
                print("    (none)")
        except Exception as e:  # noqa: BLE001
            c.connection.rollback()
            print(f"    (skipped: {str(e).splitlines()[0][:150]})")
    with pg_connect() as pg, pg.cursor() as c:
        print("\n===== V8.9: RATE TABLES COPIED FROM OPERA =====")
        q(c, "Rows", """SELECT 'rate codes', COUNT(*), MAX(loaded_at)::text FROM staging.opera_rate_codes
UNION ALL SELECT 'seasons', COUNT(*), MAX(loaded_at)::text FROM staging.opera_rate_sets
UNION ALL SELECT 'price lines', COUNT(*), MAX(loaded_at)::text FROM staging.opera_rate_details
UNION ALL SELECT 'prices by room type (view)', COUNT(*), NULL FROM reporting.v_rate_prices
UNION ALL SELECT 'classes / categories', COUNT(*), MAX(loaded_at)::text FROM staging.opera_rate_categories
UNION ALL SELECT 'restrictions', COUNT(*), MAX(loaded_at)::text FROM staging.opera_rate_restrictions""", "what | rows | copied")
        q(c, "OPERA tables used", """SELECT DISTINCT 'room types: ' || (attrs->>'_TABLE') FROM staging.opera_rate_details
UNION SELECT DISTINCT 'restrictions: ' || (attrs->>'_TABLE') FROM staging.opera_rate_restrictions""", "table")
        q(c, "Restrictions as read by the reports", """SELECT restriction, COUNT(*), COUNT(room_type), COUNT(rate_code),
       COUNT(rate_category), COUNT(value) FROM reporting.v_rate_restrictions GROUP BY 1 ORDER BY 2 DESC""",
          "restriction | rows | room type | rate code | category | value")
        for t in ("opera_rate_codes", "opera_rate_sets", "opera_rate_details", "opera_rate_categories",
                  "opera_rate_restrictions"):
            q(c, f"Column names in {t}", f"""SELECT k, COUNT(*) FROM staging.{t}, jsonb_object_keys(attrs) k
GROUP BY k ORDER BY k""", "column | rows with a value", 120)
        q(c, "Rate code columns as read by the reports", """SELECT COUNT(*), COUNT(description), COUNT(rate_category),
       COUNT(market_code), COUNT(sell_from), COUNT(sell_to), COUNT(commission_yn), COUNT(commission_pct)
FROM reporting.v_rate_codes""", "codes | description | category | market | sell from | sell to | commission | commission %")
        q(c, "Price columns as read by the reports", """SELECT COUNT(*), COUNT(amount_1), COUNT(amount_2), COUNT(amount_3),
       COUNT(extra_adult), COUNT(extra_child), COUNT(season) FROM reporting.v_rate_prices""",
          "lines | 1 adult | 2 adults | 3 adults | extra adult | extra child | season")
        q(c, "Rate code performance rows", "SELECT period, COUNT(*), SUM(nights) FROM reporting.rpt_rate_code_perf GROUP BY 1",
          "period | rate codes | room nights")
        q(c, "Saved nightly forecasts (Forecast Changes compares with these)",
          "SELECT MIN(snapshot_date), MAX(snapshot_date), COUNT(DISTINCT snapshot_date) FROM hotel.forecast_snapshot",
          "first | last | nights saved")
        q(c, "Room type labels (OPERA number -> label)", """SELECT room_category, label, COUNT(*) FROM staging.opera_room_types
GROUP BY 1, 2 ORDER BY 2""", "number | label | rows")
    # Room moves: how this OPERA words them in its activity log (action types, change codes and the first words
    # only - no names, rooms or confirmation numbers)
    print("\n===== V8.9: ROOM MOVES IN OPERA'S ACTIVITY LOG (last 60 days) =====")
    try:
        from common import oracle_connect as _oc
        import os as _os
        resort = __import__("settings").default_code()
        with _oc() as ora, ora.cursor() as oc:
            oc.execute(f"""SELECT ACTION_TYPE, COUNT(*) FROM {ORACLE_SCHEMA}.RESERVATION_ACTION
WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 60 GROUP BY ACTION_TYPE ORDER BY 2 DESC""", r=resort)
            print("  Action types  (type | entries)")
            for t, n in oc.fetchall()[:60]:
                print(f"    {t} | {n}")
            oc.execute(f"""SELECT ACTION_TYPE, REGEXP_SUBSTR(ACTION_DESCRIPTION, '[A-Z]{{4,}}CH'), COUNT(*)
FROM {ORACLE_SCHEMA}.RESERVATION_ACTION
WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 60 AND REGEXP_LIKE(ACTION_DESCRIPTION, '[A-Z]{{4,}}CH')
GROUP BY ACTION_TYPE, REGEXP_SUBSTR(ACTION_DESCRIPTION, '[A-Z]{{4,}}CH') ORDER BY 3 DESC""", r=resort)
            print("  Change codes  (type | code | entries)")
            for t, c, n in oc.fetchall()[:60]:
                print(f"    {t} | {c} | {n}")
            oc.execute(f"""SELECT ACTION_TYPE, TRIM(REGEXP_SUBSTR(ACTION_DESCRIPTION, '^([A-Za-z]+[ :]+){{1,3}}')), COUNT(*)
FROM {ORACLE_SCHEMA}.RESERVATION_ACTION
WHERE RESORT = :r AND BUSINESS_DATE >= TRUNC(SYSDATE) - 60
  AND (UPPER(ACTION_TYPE) LIKE '%ROOM%' OR UPPER(ACTION_TYPE) LIKE '%MOVE%' OR UPPER(ACTION_DESCRIPTION) LIKE '%MOVE%'
       OR UPPER(ACTION_DESCRIPTION) LIKE '%RMNO%')
GROUP BY ACTION_TYPE, TRIM(REGEXP_SUBSTR(ACTION_DESCRIPTION, '^([A-Za-z]+[ :]+){{1,3}}')) ORDER BY 3 DESC""", r=resort)
            print("  Room / move entries  (type | first words | entries)")
            for t, w, n in oc.fetchall()[:60]:
                print(f"    {t} | {w} | {n}")
    except Exception as e:  # noqa: BLE001
        print(f"    (skipped: {str(e).splitlines()[0][:150]})")
    # Print portal: prints that did not produce a PDF (report name and error only - filters and users left out)
    print("\n===== V8.9: PRINT PORTAL - PRINTS THAT FAILED (last 60 days) =====")
    try:
        import csv
        from datetime import timedelta
        f = BASE_DIR / "logs" / "portal_audit.csv"
        cut = f"{datetime.now() - timedelta(days=60):%Y-%m-%d}"
        fails = {}
        if f.exists():
            with f.open(encoding="utf-8", newline="") as fh:
                for row in csv.DictReader(fh):
                    if row.get("time", "") >= cut and not row.get("result", "").startswith("ok"):
                        k = (row.get("report", ""), row.get("result", "")[:160])
                        fails[k] = fails.get(k, 0) + 1
        for (rep, res), n in sorted(fails.items(), key=lambda x: -x[1]):
            print(f"    {rep} | {n}x | {res}")
        if not fails:
            print("    (none)")
    except Exception as e:  # noqa: BLE001
        print(f"    (skipped: {e})")


def report_timings():
    """run every report's tables once with the default filters and time them (row counts only - nothing from
    the rows is written). Any table over 60 seconds is stopped and marked SLOW: those are the reports that do not
    print from the Print portal."""
    import time
    import print_report as PR
    import live_reports as LR
    from common import pg_connect, oracle_connect as _oc
    print("\n===== V8.9: REPORT SPEED (default filters; 60 s limit per table) =====")
    print("  report | table | seconds | rows or problem")
    pg = ora = None
    try:
        pg = pg_connect()
        with pg.cursor() as c0:
            c0.execute("SET statement_timeout = '60s'")
        pg.commit()
        ora = _oc()
        ora.call_timeout = 60000
        cat = PR.catalogue(LR.Probe(ora))
    except Exception as e:  # noqa: BLE001
        print(f"    (skipped: {str(e).splitlines()[0][:150]})")
        return
    for r in cat.values():
        if r.missing:
            print(f"    {r.title} | - | - | not available: {r.missing[:80]}")
            continue
        conn, style = (ora, "oracle") if r.live else (pg, "pg")
        values = {slug: None for slug, _l, _k in r.params}
        for c in r.cards:
            t0 = time.time()
            try:
                _n, rows = PR.run_card(conn, c, values, style)
                res = f"{len(rows)} rows"
                if not r.live:
                    pg.commit()
            except Exception as e:  # noqa: BLE001
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
                msg = str(e).splitlines()[0][:140]
                res = ("SLOW - stopped at 60 s" if "timeout" in msg.lower() or "DPY-4024" in msg or "canceling" in msg
                       else f"ERROR {msg}")
            print(f"    {r.title} | {c['title'][:50]} | {time.time() - t0:.1f} | {res}", flush=True)
    for x in (pg, ora):
        try:
            x.close()
        except Exception:  # noqa: BLE001
            pass


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="scan only groups whose title contains this word, e.g. --only changes")
    a = ap.parse_args()
    only_b = (a.only or "").lower() == "v8.4b"
    only_c = (a.only or "").lower() == "v8.4c"
    only_85 = (a.only or "").lower() == "v8.5"
    only_86 = (a.only or "").lower() == "v8.6"
    if (a.only or "").lower() in ("v8.8", "v8.9"):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            print(f"Aedn Analytics data check {datetime.now():%Y-%m-%d %H:%M}  (codes and totals only)")
            v89_checks()
            v88_checks()
            report_timings()
        text = buf.getvalue()
        out_dir = BASE_DIR / "exports"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"reports_info_v89_{datetime.now():%Y%m%d_%H%M}.txt"
        out.write_text(text, encoding="utf-8")
        print(text[-3000:])
        print(f"\nSaved to {out} - send this file back.")
        return
    only_b = only_b or only_c or only_85 or only_86
    groups = {} if only_b else {k: v for k, v in GROUPS.items() if not a.only or a.only.lower() in k.lower()}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        print(f"OPERA reports info collected {datetime.now():%Y-%m-%d %H:%M}  (metadata and counts only)")
        with oracle_connect() as ora, ora.cursor() as c:
            for title, pats in groups.items():
                print(f"\n===== {title.upper()} =====")
                try:
                    found = catalog(c, pats)
                    if not found:
                        print("  (no matching tables)")
                    empty = [t for n, t, _g, _c in found if n == 0 and title.startswith("v8.4")]
                    for n, t, granted, cols in found:
                        if t in empty:
                            continue
                        print(f"\n{t}  ({n:,} rows) {'- SELECT granted' if granted else '- no access yet'}")
                        print("  " + ", ".join(cols))
                    if empty:
                        print(f"\n  empty tables (0 rows, not in use here): {', '.join(empty)}")
                except Exception as e:  # noqa: BLE001
                    print(f"  could not read: {e}")
            if any("Manager Flash" in t for t in groups):
                print("\n===== MANAGER FLASH: TABLES AND VIEWS BY COLUMN NAME =====")
                try:
                    for pat in FLASH_COLUMNS:
                        c.execute("""SELECT col.table_name, col.column_name, col.data_type,
                                            CASE WHEN v.view_name IS NOT NULL THEN 'view' ELSE 'table' END,
                                            NVL(t.num_rows, 0)
                                     FROM dba_tab_columns col
                                     LEFT JOIN dba_tables t ON t.owner = col.owner AND t.table_name = col.table_name
                                     LEFT JOIN dba_views v ON v.owner = col.owner AND v.view_name = col.table_name
                                     WHERE col.owner = :o AND col.column_name LIKE :p ESCAPE '\\'
                                     ORDER BY 5 DESC, 1""", o=ORACLE_SCHEMA, p=pat)
                        hits = [r for r in c.fetchall() if not r[0].endswith(SKIP)]
                        print(f"\n  columns like {pat.replace(chr(92), '')}: {len(hits)}")
                        for t, col, typ, kind, n in hits[:40]:
                            print(f"    {t}.{col} ({typ}, {kind}, {n:,} rows)")
                    c.execute("SELECT view_name FROM dba_views WHERE owner = :o AND (view_name LIKE '%MANAGER%' "
                              "OR view_name LIKE '%MGR%' OR view_name LIKE '%TURNAWAY%' OR view_name LIKE '%STAT%') "
                              "ORDER BY 1", o=ORACLE_SCHEMA)
                    print("\n  views named like MANAGER / MGR / TURNAWAY / STAT:")
                    print("    " + ", ".join(r[0] for r in c.fetchall()))
                except Exception as e:  # noqa: BLE001
                    print(f"  could not read: {e}")
            if any(t.startswith("v8.4") for t in groups):
                v84_extras(c)
            if only_86:
                v86_checks(c)
            elif only_85:
                v85_checks(c)
            elif only_c:
                v84c_checks(c)
            elif only_b:
                v84b_checks(c)
            if not only_b:
                print("\n===== GUEST NAMES ON RESERVATIONS (next 7 days, counts only) =====")
                try:
                    name_fill(ora)
                except Exception as e:  # noqa: BLE001
                    print(f"  could not read: {e}")
    text = buf.getvalue()
    out_dir = BASE_DIR / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"reports_info_{datetime.now():%Y%m%d_%H%M}.txt"
    out.write_text(text, encoding="utf-8")
    print(text[-3000:])
    print(f"\nSaved to {out} - send this file back.")


if __name__ == "__main__":
    main()
