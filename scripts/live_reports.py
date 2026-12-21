"""Live OPERA report queries (read-only), shared by build_reports.py (Metabase) and print_lists.py (PDF).

These read OPERA directly when someone opens or prints a report. Guest names are shown on screen
and on paper only - they are never copied into the analytics database.

probe(ora) checks what this account can read and adapts the SQL to the columns OPERA has, so a
report is only offered when its tables are readable.
"""
import os
import re

from common import ORACLE_SCHEMA

import settings as APPSET  # v9: properties from config/settings.json

RESORT = APPSET.default_code()
if not re.fullmatch(r"[A-Za-z0-9_]{1,20}", RESORT):
    raise SystemExit(f"Property code '{RESORT}' is not a valid resort code")
# v9: the property every live query reads. One property: its code as a literal (same SQL as a one-property install).
# Several properties: a Property filter - Metabase fills {{property}}, the Print portal binds :property, and with
# no choice the default property is used. The line with the tag must stay alone on its line (see opt() in
# build_reports), so PROP is wrapped in brackets on its own lines.
PROP = (f"(\n[[{{{{property}}}} --]] '{RESORT}'\n)" if APPSET.multi_property() else f"'{RESORT}'")
S = ORACLE_SCHEMA

# Current OPERA business date (the open day at the front desk)
BUSINESS_DATE = f"(SELECT MAX(BUSINESS_DATE) FROM {S}.BUSINESSDATE WHERE RESORT = {PROP} AND STATE = 'OPEN')"

TABLES = ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "RESORT_ROOM_CATEGORY",
          "BUSINESSDATE", "V_ANALYTICS_ACCOUNTS", "V_ANALYTICS_GUEST", "FINANCIAL_TRANSACTIONS", "TRX$_CODES", "ROOM",
          "ROOM_REPAIRS", "V_ANALYTICS_BLOCKS", "V_ANALYTICS_BLOCK_DETAIL", "V_ANALYTICS_AR_ACCOUNTS", "AR$_ACCOUNT_TYPES",
          "AR_INVOICE_HEADER", "V_ANALYTICS_RESV_ALERTS", "RESERVATION_COMMENT", "RESERVATION_SPECIAL_REQUESTS",
          "SPECIAL_REQUESTS",   # 9.2.24: special request codes and descriptions (DBA script 02)
          "V_ANALYTICS_GUEST_EMAIL", "NAME_PHONE",   # 9.2.28: guest e-mail (DBA script 02 option E, or NAME_PHONE)
          "GUEST_RSV_TRACES", "GUEST_TRACES", "NAME$PREFERENCES", "V_ANALYTICS_WORK_ORDERS", "ROOM_MAINTENANCE",
          "MAINTANENCE_CODES", "RESERVATION_STAT_DAILY", "RESERVATION_ACTION", "FIN$_TRAN_ACTION", "V_ANALYTICS_USERS",
          # 8.x (DBA scripts 03i and, optional, 03j)
          "TRIAL_BALANCE", "CASHIER$_CLOSURES", "CASHIERS$", "NIGHT_AUDIT_JURNAL", "NIGHT_AUDIT_CHECK",
          "TRX_ROUTING_INSTRUCTIONS", "RESORT_HK_SECTIONS", "V_ANALYTICS_HK_STAFF", "IFC_ACT_TABLE", "V_ANALYTICS_STATIONS",
          "V_ANALYTICS_BIRTHDAYS", "V_ANALYTICS_LOGINS",
          # 8.x (DBA script 03l)
          "GROUP_STAT_DAILY", "RATE_HEADER", "RESERVATION_DEPOSIT_SCHEDULE"]


# 9.2.26: the Print portal lists its forms without connecting to OPERA, so the codes read at the last build are kept
SPECIAL_CODES_FILE = APPSET.BASE_DIR / "config" / "special_request_codes.json"


def save_special_codes(codes):
    try:
        import json
        SPECIAL_CODES_FILE.parent.mkdir(parents=True, exist_ok=True)
        SPECIAL_CODES_FILE.write_text(json.dumps({RESORT: codes}), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def load_special_codes():
    try:
        import json
        return list(json.loads(SPECIAL_CODES_FILE.read_text(encoding="utf-8")).get(RESORT, []))
    except Exception:  # noqa: BLE001
        return []


class Probe:
    """Which OPERA tables/views this account can read, and their columns and types."""

    def __init__(self, ora):
        self.cols = {}
        with ora.cursor() as c:
            # one dictionary query for all tables (the data dictionary is slow on a database as large as OPERA's)
            binds = {f"t{i}": t for i, t in enumerate(TABLES)}
            c.execute("SELECT table_name, column_name, data_type FROM all_tab_columns WHERE owner = :o AND table_name IN ("
                      + ", ".join(f":{k}" for k in binds) + ")", o=S, **binds)
            found = {}
            for t, col, typ in c.fetchall():
                found.setdefault(t, {})[col] = typ
            for t in TABLES:
                cols = found.get(t, {})
                if cols:
                    try:   # visible in the dictionary is not enough: must be readable. WHERE 1 = 0 checks the
                        # privilege without reading a row (ROWNUM = 1 made heavy views such as the birthdays view run
                        # in full - minutes on every print)
                        c.execute(f'SELECT 1 FROM {S}."{t}" WHERE 1 = 0')
                        c.fetchall()
                        self.cols[t] = cols
                    except Exception:  # noqa: BLE001
                        pass
            # 9.2.24/9.2.25: the special request codes for the Special Requests filter. OPERA may keep the codes under
            # another resort or chain code than the property's, so: the property's own codes, then every code used on
            # this property's reservations, then every code in the table. Inactive codes are kept (older bookings).
            self.special_codes, self.special_codes_note = [], ""
            if self.has("SPECIAL_REQUESTS", "SPECIAL_REQUEST"):
                srq = self.cols["SPECIAL_REQUESTS"]
                tries = []
                if "RESORT" in srq:
                    tries.append(("this property's codes", f"SELECT SPECIAL_REQUEST FROM {S}.SPECIAL_REQUESTS "
                                                           f"WHERE RESORT = :r", {"r": RESORT}))
                if self.has("RESERVATION_SPECIAL_REQUESTS", "RESORT", "SPECIAL_REQUEST_ID") and "SPECIAL_REQUEST_ID" in srq:
                    tries.append(("codes used on this property's reservations",
                                  f"SELECT sr.SPECIAL_REQUEST FROM {S}.SPECIAL_REQUESTS sr WHERE sr.SPECIAL_REQUEST_ID IN "
                                  f"(SELECT s.SPECIAL_REQUEST_ID FROM {S}.RESERVATION_SPECIAL_REQUESTS s "
                                  f"WHERE s.RESORT = :r)", {"r": RESORT}))
                tries.append(("every code in SPECIAL_REQUESTS", f"SELECT SPECIAL_REQUEST FROM {S}.SPECIAL_REQUESTS", {}))
                for label, sql, binds in tries:
                    try:
                        c.execute(sql, binds)
                        codes = sorted({str(x[0]).strip().upper() for x in c.fetchall() if x[0] and str(x[0]).strip()})
                    except Exception as e:  # noqa: BLE001
                        self.special_codes_note += f"{label}: {str(e).splitlines()[0][:120]}; "
                        continue
                    codes = [x for x in codes if re.fullmatch(r"[A-Z0-9_ .&/+-]{1,20}", x)]
                    if codes:
                        self.special_codes, self.special_codes_note = codes, f"{len(codes)} codes ({label})"
                        save_special_codes(codes)
                        break

    def has(self, table, *columns):
        return table in self.cols and all(col in self.cols[table] for col in columns)

    def missing(self, *tables):
        return [t for t in tables if t not in self.cols]


def _guest_parts(p: Probe):
    """Name, VIP and ETA expressions, depending on what OPERA offers."""
    rn = p.cols.get("RESERVATION_NAME", {})
    g = p.has("V_ANALYTICS_GUEST", "NAME_ID")
    last = [e for e in (["g.LAST"] if g else []) + [f"n.{c}" for c in ("GUEST_LAST_NAME", "SGUEST_NAME") if c in rn]]
    first = [e for e in (["g.FIRST"] if g else []) + [f"n.{c}" for c in ("GUEST_FIRST_NAME", "SGUEST_FIRSTNAME") if c in rn]]
    vip = "g.VIP_STATUS" if g and "VIP_STATUS" in p.cols["V_ANALYTICS_GUEST"] else (
        "n.VIP_STATUS" if "VIP_STATUS" in rn else "CAST(NULL AS VARCHAR2(10))")
    eta_col = "ARRIVAL_ESTIMATE_TIME" if "ARRIVAL_ESTIMATE_TIME" in rn else None
    if not eta_col:
        eta = "CAST(NULL AS VARCHAR2(5))"
    elif rn[eta_col] == "DATE" or rn[eta_col].startswith("TIMESTAMP"):
        eta = f"TO_CHAR(n.{eta_col}, 'HH24:MI')"
    else:
        eta = f"n.{eta_col}"
    join = f"LEFT JOIN {S}.V_ANALYTICS_GUEST g ON g.NAME_ID = n.NAME_ID" if g else ""
    coalesce = lambda xs: f"COALESCE({', '.join(xs)})" if len(xs) > 1 else (xs[0] if xs else "CAST(NULL AS VARCHAR2(40))")  # noqa: E731
    return coalesce(last), coalesce(first), vip, eta, join


def guest_list_sql(p: Probe, kind: str, date_line: str, show_line: str = None) -> str:
    """kind: arrivals | departures | inhouse.
    date_line = the comparison value for the report date (bind ':d' for Python, or a Metabase
    '[[{{report_date}} --]] <business date>' line); it is placed alone on its own line.
    show_line (optional, alone on its line) = which statuses to list:
      arrivals   - 'EXPECTED AND CHECKED IN' (default: leaves out guests already checked out) | 'ALL INCL. CHECKED OUT'
      departures - 'ALL' | 'NOT YET LEFT' | 'CHECKED OUT'"""
    last, first, vip, eta, gjoin = _guest_parts(p)
    acc = p.has("V_ANALYTICS_ACCOUNTS", "NAME_ID")
    acc_join = (f"LEFT JOIN {S}.V_ANALYTICS_ACCOUNTS ag ON ag.NAME_ID = dn.TRAVEL_AGENT_ID\n"
                f"LEFT JOIN {S}.V_ANALYTICS_ACCOUNTS co ON co.NAME_ID = dn.COMPANY_ID") if acc else ""
    acc_col = "COALESCE(ag.ACCOUNT_NAME, co.ACCOUNT_NAME)" if acc else "CAST(NULL AS VARCHAR2(80))"
    rc_join = (f"LEFT JOIN {S}.RESORT_ROOM_CATEGORY rc ON rc.RESORT = e.RESORT AND rc.ROOM_CATEGORY = e.ROOM_CATEGORY"
               if p.has("RESORT_ROOM_CATEGORY", "PSEUDO_YN") else "")
    pseudo = "AND NVL(rc.PSEUDO_YN, 'N') <> 'Y'" if rc_join else ""

    rn = p.cols["RESERVATION_NAME"]
    arr_col = "n.TRUNC_BEGIN_DATE" if "TRUNC_BEGIN_DATE" in rn else "TRUNC(n.BEGIN_DATE)"   # indexed date column
    dep_col = "n.TRUNC_END_DATE" if "TRUNC_END_DATE" in rn else "TRUNC(n.END_DATE)"
    # Which night's record gives room, type, rate: arrival night / last night / tonight
    if kind == "arrivals":
        night = "TRUNC(n.BEGIN_DATE)"
        where = ("AND n.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST', 'PROSPECT')\n"
                 f"  AND {arr_col} =\n{date_line}")
        if show_line:
            where += f"\n  AND (n.RESV_STATUS <> 'CHECKED OUT' OR UPPER(\n{show_line}\n  ) LIKE 'ALL%')"
        order = '"Last name", "First name"'
    elif kind == "departures":
        night = "GREATEST(TRUNC(n.BEGIN_DATE), TRUNC(n.END_DATE) - 1)"
        where = ("AND n.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST', 'PROSPECT')\n"
                 f"  AND {dep_col} =\n{date_line}")
        if show_line:
            where += (f"\n  AND CASE UPPER(\n{show_line}\n  ) WHEN 'CHECKED OUT' THEN CASE WHEN n.RESV_STATUS = 'CHECKED OUT' THEN 1 END"
                      " WHEN 'NOT YET LEFT' THEN CASE WHEN n.RESV_STATUS <> 'CHECKED OUT' THEN 1 END ELSE 1 END = 1")
        order = '"Room", "Last name"'
    elif kind == "inhouse":
        night = f"GREATEST(TRUNC(n.BEGIN_DATE), LEAST(TRUNC({BUSINESS_DATE}), TRUNC(n.END_DATE) - 1))"
        where = f"AND n.RESV_STATUS IN ('CHECKED IN', 'DUE OUT')\n  {_inhouse_window(p)}"
        order = '"Room", "Last name"'
    else:
        raise ValueError(kind)
    visit = (f"""       (SELECT COUNT(*) + 1 FROM {S}.RESERVATION_NAME v WHERE v.RESORT = n.RESORT AND v.NAME_ID = n.NAME_ID
          AND v.RESV_STATUS = 'CHECKED OUT' AND v.RESV_NAME_ID <> n.RESV_NAME_ID
          AND TRUNC(v.BEGIN_DATE) < TRUNC(n.BEGIN_DATE)) AS "Visit",\n""" if kind == "arrivals" else "")
    return f"""SELECT e.ROOM AS "Room",
       {last} AS "Last name",
       {first} AS "First name",
       {vip} AS "VIP",
{visit}       n.CONFIRMATION_NO AS "Confirmation",
       n.RESV_STATUS AS "Status",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       TRUNC(n.END_DATE) - TRUNC(n.BEGIN_DATE) AS "Nights",
       {eta} AS "ETA",
       {room_type(p, "e.ROOM_CATEGORY")} AS "Room type",
       dn.RATE_CODE AS "Rate code",
       e.RATE_AMOUNT AS "Rate",
       e.MARKET_CODE AS "Market",
       dn.ADULTS AS "Adults",
       dn.CHILDREN AS "Children",
       {acc_col} AS "Agent / company",
       n.GUARANTEE_CODE AS "Guarantee"
FROM {S}.RESERVATION_NAME n
JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID AND TRUNC(dn.RESERVATION_DATE) = {night}
JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
{rc_join}
{acc_join}
{gjoin}
WHERE n.RESORT = {PROP}
  {pseudo}
  {where}
ORDER BY {order}"""


def deposit_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Deposit ledger postings between two business dates (each date value alone on its own line)."""
    last, first, _vip, _eta, gjoin = _guest_parts(p)
    ft = p.cols["FINANCIAL_TRANSACTIONS"]
    if "DEP_LED_DEBIT" in ft and "DEP_LED_CREDIT" in ft:
        debit, credit = "ft.DEP_LED_DEBIT", "ft.DEP_LED_CREDIT"
        filt = "AND (NVL(ft.DEP_LED_DEBIT, 0) <> 0 OR NVL(ft.DEP_LED_CREDIT, 0) <> 0)"
    else:   # fallback: deposit transaction codes, sign of the amount
        amt = "ft.TRX_AMOUNT" if "TRX_AMOUNT" in ft else "ft.NET_AMOUNT"
        debit, credit = f"CASE WHEN {amt} > 0 THEN {amt} END", f"CASE WHEN {amt} < 0 THEN -{amt} END"
        filt = "AND tc.IND_DEPOSIT_YN = 'Y'"
    return f"""SELECT TRUNC(ft.BUSINESS_DATE) AS "Business date",
       n.CONFIRMATION_NO AS "Confirmation",
       {last} AS "Last name",
       {first} AS "First name",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       n.RESV_STATUS AS "Status",
       ft.TRX_NO AS "Transaction no",
       ft.TRX_CODE AS "Code",
       tc.DESCRIPTION AS "Description",
       {debit} AS "Deposit ledger debit",
       {credit} AS "Deposit ledger credit"
FROM {S}.FINANCIAL_TRANSACTIONS ft
JOIN {S}.TRX$_CODES tc ON tc.RESORT = ft.RESORT AND tc.TRX_CODE = ft.TRX_CODE
LEFT JOIN {S}.RESERVATION_NAME n ON n.RESORT = ft.RESORT AND n.RESV_NAME_ID = ft.RESV_NAME_ID
{gjoin}
WHERE ft.RESORT = {PROP}
  {filt}
  AND ft.BUSINESS_DATE >=
{from_line}
  AND ft.BUSINESS_DATE < 1 +
{to_line}
ORDER BY ft.BUSINESS_DATE, n.CONFIRMATION_NO, ft.TRX_NO"""


def open_deposits_sql(p: Probe) -> str:
    """Deposits held for guests not yet arrived (balance per reservation)."""
    last, first, _vip, _eta, gjoin = _guest_parts(p)
    ft = p.cols["FINANCIAL_TRANSACTIONS"]
    if "DEP_LED_DEBIT" in ft and "DEP_LED_CREDIT" in ft:
        bal, tcjoin, filt = "SUM(NVL(ft.DEP_LED_CREDIT, 0) - NVL(ft.DEP_LED_DEBIT, 0))", "", ""
    else:
        amt = "ft.TRX_AMOUNT" if "TRX_AMOUNT" in ft else "ft.NET_AMOUNT"
        bal = f"-SUM({amt})"
        tcjoin = f"JOIN {S}.TRX$_CODES tc ON tc.RESORT = ft.RESORT AND tc.TRX_CODE = ft.TRX_CODE"
        filt = "AND tc.IND_DEPOSIT_YN = 'Y'"
    return f"""SELECT n.CONFIRMATION_NO AS "Confirmation",
       MAX({last}) AS "Last name",
       MAX({first}) AS "First name",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       {bal} AS "Deposit held"
FROM {S}.RESERVATION_NAME n
JOIN {S}.FINANCIAL_TRANSACTIONS ft ON ft.RESORT = n.RESORT AND ft.RESV_NAME_ID = n.RESV_NAME_ID
{tcjoin}
{gjoin}
WHERE n.RESORT = {PROP}
  AND n.RESV_STATUS = 'RESERVED'
  AND n.BEGIN_DATE >= TRUNC({BUSINESS_DATE})
  {filt}
GROUP BY n.CONFIRMATION_NO, TRUNC(n.BEGIN_DATE), TRUNC(n.END_DATE)
HAVING {bal} <> 0
ORDER BY 4, 2"""


def deposit_coverage_sql(p: Probe) -> str:
    """Future arrivals by month: room revenue on the books vs deposits already held."""
    ft = p.cols["FINANCIAL_TRANSACTIONS"]
    if "DEP_LED_DEBIT" in ft and "DEP_LED_CREDIT" in ft:
        dep, tcjoin, filt = "SUM(NVL(ft.DEP_LED_CREDIT, 0) - NVL(ft.DEP_LED_DEBIT, 0))", "", ""
    else:
        amt = "ft.TRX_AMOUNT" if "TRX_AMOUNT" in ft else "ft.NET_AMOUNT"
        dep = f"-SUM({amt})"
        tcjoin = f"JOIN {S}.TRX$_CODES tc ON tc.RESORT = ft.RESORT AND tc.TRX_CODE = ft.TRX_CODE"
        filt = "WHERE tc.IND_DEPOSIT_YN = 'Y'"
    rden = p.cols.get("RESERVATION_DAILY_ELEMENT_NAME", {})
    rate = " , ".join(f"NULLIF(dn.{c}, 0)" for c in ("SHARE_AMOUNT", "BASE_RATE_AMOUNT") if c in rden) or "0"
    return f"""WITH f AS (
  SELECT n.RESORT, n.RESV_NAME_ID, TRUNC(n.BEGIN_DATE, 'MM') AS MO, TRUNC(n.BEGIN_DATE) AS ARR, TRUNC(n.END_DATE) AS DEP_D
  FROM {S}.RESERVATION_NAME n
  WHERE n.RESORT = {PROP} AND n.RESV_STATUS = 'RESERVED'
    AND n.BEGIN_DATE >= TRUNC({BUSINESS_DATE}) AND n.BEGIN_DATE < ADD_MONTHS(TRUNC({BUSINESS_DATE}), 12)),
rev AS (
  SELECT f.RESV_NAME_ID, SUM(COALESCE({rate}, 0)) AS REV
  FROM f JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn ON dn.RESORT = f.RESORT AND dn.RESV_NAME_ID = f.RESV_NAME_ID
  WHERE TRUNC(dn.RESERVATION_DATE) < GREATEST(f.DEP_D, f.ARR + 1)
  GROUP BY f.RESV_NAME_ID),
dp AS (
  SELECT f.RESV_NAME_ID, {dep} AS AMT
  FROM f JOIN {S}.FINANCIAL_TRANSACTIONS ft ON ft.RESORT = f.RESORT AND ft.RESV_NAME_ID = f.RESV_NAME_ID
  {tcjoin}
  {filt}
  GROUP BY f.RESV_NAME_ID)
SELECT f.MO AS "Arrival month",
       COUNT(*) AS "Reservations",
       SUM(CASE WHEN NVL(d.AMT, 0) > 0 THEN 1 ELSE 0 END) AS "With a deposit",
       ROUND(SUM(NVL(r.REV, 0))) AS "Room revenue on books",
       ROUND(SUM(NVL(d.AMT, 0))) AS "Deposits held",
       ROUND(100 * SUM(NVL(d.AMT, 0)) / NULLIF(SUM(NVL(r.REV, 0)), 0), 1) AS "Coverage %"
FROM f
LEFT JOIN rev r ON r.RESV_NAME_ID = f.RESV_NAME_ID
LEFT JOIN dp d ON d.RESV_NAME_ID = f.RESV_NAME_ID
GROUP BY f.MO
ORDER BY f.MO"""


def room_type(p: "Probe", expr: str) -> str:
    """OPERA keeps room types as an internal number (11311); show the label staff know (OVR). Falls back to the
    number when the label table cannot be read."""
    if p.has("RESORT_ROOM_CATEGORY", "LABEL"):
        return (f"NVL((SELECT MAX(rcl.LABEL) FROM {S}.RESORT_ROOM_CATEGORY rcl WHERE rcl.RESORT = {PROP} "
                f"AND rcl.ROOM_CATEGORY = {expr}), TO_CHAR({expr}))")
    return f"TO_CHAR({expr})"


def room_status_sql(p: Probe) -> str:
    r = p.cols["ROOM"]
    pick = lambda c, alias: f"r.{c} AS \"{alias}\"" if c in r else f"CAST(NULL AS VARCHAR2(20)) AS \"{alias}\""  # noqa: E731
    pseudo = "AND NVL(r.PSEUDO_YN, 'N') <> 'Y'" if "PSEUDO_YN" in r else ""
    return f"""SELECT r.ROOM AS "Room",
       {room_type(p, "r.ROOM_CATEGORY") if "ROOM_CATEGORY" in r else "CAST(NULL AS VARCHAR2(20))"} AS "Room type",
       {pick('ROOM_STATUS', 'Room status')},
       {pick('FO_STATUS', 'Front office status')},
       {pick('HK_STATUS', 'Housekeeping status')},
       {pick('FLOOR', 'Floor')},
       {pick('HK_SECTION_CODE', 'HK section')},
       {pick('RM_STATUS_REASON', 'Status reason')}
FROM {S}.ROOM r
WHERE r.RESORT = {PROP}
  {pseudo}
ORDER BY r.ROOM"""


def maintenance_sql(p: Probe, from_line: str) -> str:
    """Out-of-order / out-of-service periods still open or ending on/after the chosen date."""
    rr = p.cols["ROOM_REPAIRS"]
    remarks = "rr.REPAIR_REMARKS" if "REPAIR_REMARKS" in rr else "CAST(NULL AS VARCHAR2(200))"
    return f"""SELECT rr.ROOM AS "Room",
       {room_type(p, "r.ROOM_CATEGORY")} AS "Room type",
       rr.ROOM_STATUS AS "Status",
       rr.REASON_CODE AS "Reason",
       TRUNC(rr.BEGIN_DATE) AS "From",
       TRUNC(rr.END_DATE) AS "To",
       TRUNC(rr.END_DATE) - TRUNC(rr.BEGIN_DATE) + 1 AS "Days",
       rr.RETURN_STATUS AS "Return as",
       {remarks} AS "Remarks"
FROM {S}.ROOM_REPAIRS rr
LEFT JOIN {S}.ROOM r ON r.RESORT = rr.RESORT AND r.ROOM = rr.ROOM
WHERE rr.RESORT = {PROP}
  AND rr.END_DATE >=
{from_line}
ORDER BY rr.BEGIN_DATE, rr.ROOM"""


def _acc(p, id_cols):
    """Agent / company name from the accounts view, if readable."""
    if not p.has("V_ANALYTICS_ACCOUNTS", "NAME_ID"):
        return "", "CAST(NULL AS VARCHAR2(80))"
    joins = "\n".join(f"LEFT JOIN {S}.V_ANALYTICS_ACCOUNTS a{i} ON a{i}.NAME_ID = {c}" for i, c in enumerate(id_cols))
    return joins, "COALESCE(" + ", ".join(f"a{i}.ACCOUNT_NAME" for i in range(len(id_cols))) + ")"


def blocks_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Group blocks and tour-operator allotments overlapping the period: rooms held vs picked up."""
    joins, name = _acc(p, ["h.AGENT_NAME_ID", "h.COMPANY_NAME_ID", "h.SOURCE_NAME_ID"])
    return f"""SELECT h.ALLOTMENT_CODE AS "Block code",
       MAX(h.DESCRIPTION) AS "Block name",
       MAX(h.ALLOTMENT_TYPE) AS "Type",
       MAX(h.BOOKING_STATUS) AS "Status",
       TRUNC(MAX(h.BEGIN_DATE)) AS "Arrival",
       TRUNC(MAX(h.END_DATE)) AS "Departure",
       TRUNC(MIN(NVL(d.CUTOFF_DATE, h.INV_CUTOFF_DATE))) AS "Cut-off",
       MAX(h.MARKET_CODE) AS "Market",
       MAX({name}) AS "Agent / company",
       SUM(NVL(d.TO_SELL, 0)) AS "Rooms held",
       SUM(NVL(d.SOLD, 0)) AS "Rooms picked up",
       SUM(NVL(d.TO_SELL, 0)) - SUM(NVL(d.SOLD, 0)) AS "Not picked up",
       ROUND(100 * SUM(NVL(d.SOLD, 0)) / NULLIF(SUM(NVL(d.TO_SELL, 0)), 0), 1) AS "Pickup %",
       MAX(h.AVERAGE_RATE) AS "Average rate"
FROM {S}.V_ANALYTICS_BLOCKS h
JOIN {S}.V_ANALYTICS_BLOCK_DETAIL d ON d.RESORT = h.RESORT AND d.ALLOTMENT_HEADER_ID = h.ALLOTMENT_HEADER_ID
{joins}
WHERE h.RESORT = {PROP}
  AND h.INACTIVE_DATE IS NULL
  AND d.ALLOTMENT_DATE >=
{from_line}
  AND d.ALLOTMENT_DATE < 1 +
{to_line}
GROUP BY h.ALLOTMENT_HEADER_ID, h.ALLOTMENT_CODE
ORDER BY 5, 1"""


def block_grid_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Actual block rooms by night: held, picked up, still available in blocks."""
    return f"""SELECT TRUNC(d.ALLOTMENT_DATE) AS "Night",
       COUNT(DISTINCT d.ALLOTMENT_HEADER_ID) AS "Blocks",
       SUM(NVL(d.TO_SELL, 0)) AS "Rooms held",
       SUM(NVL(d.SOLD, 0)) AS "Rooms picked up",
       SUM(GREATEST(NVL(d.TO_SELL, 0) - NVL(d.SOLD, 0), 0)) AS "Still in blocks"
FROM {S}.V_ANALYTICS_BLOCKS h
JOIN {S}.V_ANALYTICS_BLOCK_DETAIL d ON d.RESORT = h.RESORT AND d.ALLOTMENT_HEADER_ID = h.ALLOTMENT_HEADER_ID
WHERE h.RESORT = {PROP}
  AND h.INACTIVE_DATE IS NULL
  AND d.ALLOTMENT_DATE >=
{from_line}
  AND d.ALLOTMENT_DATE < 1 +
{to_line}
GROUP BY TRUNC(d.ALLOTMENT_DATE)
ORDER BY 1"""


AGE_BUCKETS = [("0-30 days", 0, 30), ("31-60 days", 31, 60), ("61-90 days", 61, 90), ("91-120 days", 91, 120),
               ("Over 120 days", 121, 99999)]


def _ar_open(p: Probe) -> str:
    return f"""SELECT i.RESORT, i.ACCOUNT_CODE, NVL(i.AMOUNT, 0) - NVL(i.PAID, 0) AS BAL,
         TRUNC({BUSINESS_DATE}) - TRUNC(i.TRX_DATE) AS AGE
  FROM {S}.AR_INVOICE_HEADER i
  WHERE i.RESORT = {PROP} AND NVL(i.PURGE_YN, 'N') <> 'Y' AND NVL(i.AMOUNT, 0) - NVL(i.PAID, 0) <> 0"""


def ar_aging_sql(p: Probe) -> str:
    """Open balance per AR account, split by age of the invoice (as of the OPERA business date)."""
    buckets = ",\n       ".join(f'SUM(CASE WHEN o.AGE BETWEEN {lo} AND {hi} THEN o.BAL ELSE 0 END) AS "{lab}"'
                                 for lab, lo, hi in AGE_BUCKETS)
    tjoin = (f"LEFT JOIN {S}.AR$_ACCOUNT_TYPES t ON t.RESORT = a.RESORT AND t.ACCOUNT_TYPE_ID = a.ACCOUNT_TYPE_ID"
             if p.has("AR$_ACCOUNT_TYPES", "TYPE_DESC") else "")
    tcol = "NVL(t.TYPE_DESC, 'Other')" if tjoin else "'All'"
    return f"""WITH o AS (
  {_ar_open(p)})
SELECT {tcol} AS "Account type",
       a.ACCOUNT_NO AS "Account no",
       a.ACCOUNT_NAME AS "Account",
       a.CREDIT_LIMIT AS "Credit limit",
       SUM(o.BAL) AS "Balance",
       {buckets}
FROM o
JOIN {S}.V_ANALYTICS_AR_ACCOUNTS a ON a.RESORT = o.RESORT AND a.ACCOUNT_CODE = o.ACCOUNT_CODE
{tjoin}
GROUP BY {tcol}, a.ACCOUNT_NO, a.ACCOUNT_NAME, a.CREDIT_LIMIT
HAVING SUM(o.BAL) <> 0
ORDER BY 1, 5 DESC"""


def ar_buckets_sql(p: Probe) -> str:
    case = " ".join(f"WHEN o.AGE BETWEEN {lo} AND {hi} THEN '{i + 1}. {lab}'" for i, (lab, lo, hi) in enumerate(AGE_BUCKETS))
    return f"""WITH o AS (
  {_ar_open(p)})
SELECT CASE {case} ELSE '0. Future dated' END AS "Age",
       COUNT(*) AS "Open items",
       SUM(o.BAL) AS "Balance"
FROM o
GROUP BY CASE {case} ELSE '0. Future dated' END
ORDER BY 1"""


def _notes_guests(p: Probe, kind: str, date_line: str) -> str:
    """Reservations whose notes are listed: arriving on the date, or in house now."""
    rn = p.cols["RESERVATION_NAME"]
    arr_col = "n.TRUNC_BEGIN_DATE" if "TRUNC_BEGIN_DATE" in rn else "TRUNC(n.BEGIN_DATE)"
    last, first, _vip, _eta, gjoin = _guest_parts(p)
    where = (f"n.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST', 'PROSPECT')\n    AND {arr_col} =\n{date_line}"
             if kind == "arrivals" else "n.RESV_STATUS IN ('CHECKED IN', 'DUE OUT')")
    night = ("TRUNC(n.BEGIN_DATE)" if kind == "arrivals" else
             f"GREATEST(TRUNC(n.BEGIN_DATE), LEAST(TRUNC({BUSINESS_DATE}), TRUNC(n.END_DATE) - 1))")
    return f"""SELECT n.RESORT, n.RESV_NAME_ID, n.NAME_ID, n.CONFIRMATION_NO, {last} AS LAST_N, {first} AS FIRST_N,
         TRUNC(n.BEGIN_DATE) AS ARR, TRUNC(n.END_DATE) AS DEP,
         (SELECT MAX(e.ROOM) FROM {S}.RESERVATION_DAILY_ELEMENT_NAME dn
            JOIN {S}.RESERVATION_DAILY_ELEMENTS e ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ
                                                 AND e.RESERVATION_DATE = dn.RESERVATION_DATE
           WHERE dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID AND TRUNC(dn.RESERVATION_DATE) = {night}) AS ROOM
  FROM {S}.RESERVATION_NAME n
  {gjoin}
  WHERE n.RESORT = {PROP}
    AND {where}"""


NOTE_TABLES = ["RESERVATION_COMMENT", "RESERVATION_SPECIAL_REQUESTS", "GUEST_RSV_TRACES", "GUEST_TRACES",
               "V_ANALYTICS_RESV_ALERTS", "NAME$PREFERENCES"]


def notes_available(p: Probe) -> bool:
    """At least one note source with the columns guest_notes_sql reads (a table alone is not enough)."""
    return (p.has("RESERVATION_COMMENT", "COMMENTS") or p.has("RESERVATION_SPECIAL_REQUESTS", "COMMENTS")
            or (p.has("GUEST_RSV_TRACES", "TRACE_ID") and p.has("GUEST_TRACES", "TRACE_TEXT"))
            or p.has("V_ANALYTICS_RESV_ALERTS", "ALERT_CODE") or p.has("NAME$PREFERENCES", "PREFERENCE_VALUE"))


def guest_notes_sql(p: Probe, kind: str, date_line: str) -> str:
    """Comments, special requests, traces, alerts and profile preferences for each guest, one line per note."""
    parts = []
    if p.has("RESERVATION_COMMENT", "COMMENTS"):
        parts.append(f"""SELECT g.RESV_NAME_ID, 'Comment' AS SRC, c.COMMENT_TYPE AS KIND, c.COMMENTS AS TXT, NULL AS STATUS
  FROM g JOIN {S}.RESERVATION_COMMENT c ON c.RESORT = g.RESORT AND c.RESV_NAME_ID = g.RESV_NAME_ID""")
    if p.has("RESERVATION_SPECIAL_REQUESTS", "COMMENTS"):
        parts.append(f"""SELECT g.RESV_NAME_ID, 'Special request', NULL, s.COMMENTS, NULL
  FROM g JOIN {S}.RESERVATION_SPECIAL_REQUESTS s ON s.RESORT = g.RESORT AND s.RESV_NAME_ID = g.RESV_NAME_ID""")
    if p.has("GUEST_RSV_TRACES", "TRACE_ID") and p.has("GUEST_TRACES", "TRACE_TEXT"):
        parts.append(f"""SELECT g.RESV_NAME_ID, 'Trace', r.DEPT_ID || ' ' || TO_CHAR(r.TRACE_ON, 'DD-Mon'), t.TRACE_TEXT,
         CASE WHEN r.RESOLVED_ON IS NOT NULL THEN 'Resolved' ELSE 'Open' END
  FROM g JOIN {S}.GUEST_RSV_TRACES r ON r.RESORT = g.RESORT AND r.RESV_NAME_ID = g.RESV_NAME_ID
         JOIN {S}.GUEST_TRACES t ON t.TRACE_ID = r.TRACE_ID""")
    if p.has("V_ANALYTICS_RESV_ALERTS", "ALERT_CODE"):
        parts.append(f"""SELECT g.RESV_NAME_ID, 'Alert', al.AREA || ' ' || al.ALERT_CODE, NVL(al.DESCRIPTION, al.ALERT_TEXT), NULL
  FROM g JOIN {S}.V_ANALYTICS_RESV_ALERTS al ON al.RESORT = g.RESORT AND al.RESV_NAME_ID = g.RESV_NAME_ID""")
    if p.has("NAME$PREFERENCES", "PREFERENCE_VALUE"):
        parts.append(f"""SELECT g.RESV_NAME_ID, 'Preference', pr.PREFERENCE_TYPE, NVL(pr.DESCRIPTION, pr.PREFERENCE_VALUE), NULL
  FROM g JOIN {S}.NAME$PREFERENCES pr ON pr.NAME_ID = g.NAME_ID AND pr.INACTIVE_DATE IS NULL
                                  AND (pr.RESORT IS NULL OR pr.RESORT = g.RESORT)""")
    if not parts:      # never an empty WITH block (invalid SQL): no readable note source = an empty list
        parts.append("SELECT CAST(NULL AS NUMBER) AS RESV_NAME_ID, CAST(NULL AS VARCHAR2(20)) AS SRC, "
                     "CAST(NULL AS VARCHAR2(40)) AS KIND, CAST(NULL AS VARCHAR2(2000)) AS TXT, "
                     "CAST(NULL AS VARCHAR2(10)) AS STATUS FROM DUAL WHERE 1 = 0")
    union = "\n  UNION ALL\n  ".join(parts)
    return f"""WITH g AS (
  {_notes_guests(p, kind, date_line)}
),
notes AS (
  {union})
SELECT g.ROOM AS "Room",
       g.LAST_N AS "Last name",
       g.FIRST_N AS "First name",
       g.CONFIRMATION_NO AS "Confirmation",
       g.ARR AS "Arrival",
       g.DEP AS "Departure",
       x.SRC AS "Note type",
       x.KIND AS "Detail",
       x.TXT AS "Note",
       x.STATUS AS "Status"
FROM g JOIN notes x ON x.RESV_NAME_ID = g.RESV_NAME_ID
ORDER BY g.ROOM, g.LAST_N, x.SRC"""


# ----------------------------------------------------------------- 9.2.24: special requests
def specials_available(p: Probe) -> bool:
    """Reservation special requests and the code table (SPECIAL_REQUESTS, DBA script 02) are both readable."""
    return (p.has("RESERVATION_SPECIAL_REQUESTS", "RESV_NAME_ID", "SPECIAL_REQUEST_ID")
            and p.has("SPECIAL_REQUESTS", "SPECIAL_REQUEST_ID", "SPECIAL_REQUEST"))


def _room_order(col: str) -> str:
    """Room numbers in number order (2, 10, 101), then rooms with letters, then no room yet."""
    return (f"CASE WHEN REGEXP_LIKE({col}, '^[0-9]+$') THEN TO_NUMBER({col}) END NULLS LAST, "
            f"{col} NULLS LAST")


def special_requests_sql(p: Probe, from_line: str, to_line: str, code_line: str, show_line: str) -> str:
    """OPERA's Special Requests report, live: one line per reservation and special request, ordered by room number,
    then special request. Lines (each alone on its line, Metabase tag or bind):
      from_line / to_line - arrival dates (both the business date when empty)
      code_line           - one special request code, or 'ALL'
      show_line           - 'ARRIVING IN THE PERIOD' (default) or 'IN HOUSE NOW' (the dates are then not used)
    Arriving: every status but cancelled, no-show and waitlist. In house: checked in and due out.
    9.2.29: the arrival window is a plain expression on OPERA's indexed arrival date (no CTE), so Oracle reads only
    the reservations in the window."""
    last, first, _vip, gjoin, _a, _b, _n = _resv_common(p)
    srq = p.cols.get("SPECIAL_REQUESTS", {})
    desc = "sr.DESCRIPTION" if "DESCRIPTION" in srq else "CAST(NULL AS VARCHAR2(80))"
    bd = f"TRUNC({BUSINESS_DATE})"
    ih = f"UPPER(\n{show_line}\n) LIKE 'IN HOUSE%'"
    lo = f"CASE WHEN {ih} THEN {bd} - 365 ELSE TRUNC(\n{from_line}\n) END"
    hi = f"CASE WHEN {ih} THEN {bd} + 1 ELSE TRUNC(\n{to_line}\n) + 1 END"
    code = f"UPPER(TRIM(\n{code_line}\n))"
    arr = _arr_col(p)
    return f"""SELECT * FROM (
SELECT e.ROOM AS "Room",
       TRIM({last} || CASE WHEN {first} IS NOT NULL THEN ', ' || {first} END) AS "Guest name",
       dn.ADULTS AS "Adults",
       {room_type(p, "e.ROOM_CATEGORY")} AS "Room type",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       sr.SPECIAL_REQUEST AS "Special request",
       {desc} AS "Description",
       n.RESV_STATUS AS "Status"
FROM {S}.RESERVATION_NAME n
JOIN {S}.RESERVATION_SPECIAL_REQUESTS s ON s.RESORT = n.RESORT AND s.RESV_NAME_ID = n.RESV_NAME_ID
JOIN {S}.SPECIAL_REQUESTS sr ON sr.SPECIAL_REQUEST_ID = s.SPECIAL_REQUEST_ID
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID
 AND dn.RESERVATION_DATE = CASE WHEN {ih}
                                THEN GREATEST(TRUNC(n.BEGIN_DATE), LEAST({bd}, TRUNC(n.END_DATE) - 1))
                                ELSE TRUNC(n.BEGIN_DATE) END
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
{gjoin}
WHERE n.RESORT = {PROP}
  AND {arr} >= {lo}
  AND {arr} < {hi}
  AND ((    {ih} AND n.RESV_STATUS IN ('CHECKED IN', 'DUE OUT'))
       OR (NOT {ih} AND n.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST')))
  AND ({code} = 'ALL' OR UPPER(sr.SPECIAL_REQUEST) = {code})
) z
ORDER BY {_room_order('z."Room"')}, z."Special request", 2"""


def special_requests_summary_sql(p: Probe, from_line: str, to_line: str, code_line: str, show_line: str) -> str:
    """Count per special request for the same selection: reservations and adults (OPERA's SUM AD), most first."""
    inner = special_requests_sql(p, from_line, to_line, code_line, show_line).rsplit("ORDER BY", 1)[0]
    return f"""SELECT y."Special request", MAX(y."Description") AS "Description", COUNT(*) AS "Reservations",
       SUM(NVL(y."Adults", 0)) AS "Adults"
FROM (
{inner}
) y
GROUP BY y."Special request"
ORDER BY 3 DESC, 1"""


def guest_email_source(p: Probe):
    """(e-mail expression, consent expression or None) for reservation alias n, or None. Each is a lookup for that
    one guest's profile (n.NAME_ID), never a join of every profile: OPERA reads only the guests on the list
    (9.2.29: a join of the whole e-mail view ran Oracle out of TEMP space, ORA-01652).
    The narrow view V_ANALYTICS_GUEST_EMAIL (DBA script 02, option E) first; else OPERA's NAME_PHONE."""
    if p.has("V_ANALYTICS_GUEST_EMAIL", "NAME_ID", "EMAIL"):
        mail = f"(SELECT MAX(ge.EMAIL) FROM {S}.V_ANALYTICS_GUEST_EMAIL ge WHERE ge.NAME_ID = n.NAME_ID)"
        ok = (f"(SELECT MAX(ge.EMAIL_OK) FROM {S}.V_ANALYTICS_GUEST_EMAIL ge WHERE ge.NAME_ID = n.NAME_ID)"
              if "EMAIL_OK" in p.cols["V_ANALYTICS_GUEST_EMAIL"] else None)
        return mail, ok
    if p.has("NAME_PHONE", "NAME_ID", "PHONE_ROLE", "PHONE_NUMBER"):
        cols = p.cols["NAME_PHONE"]
        prim = "CASE WHEN np.PRIMARY_YN = 'Y' THEN 0 ELSE 1 END, " if "PRIMARY_YN" in cols else ""
        inact = "AND np.INACTIVE_DATE IS NULL " if "INACTIVE_DATE" in cols else ""
        inact += "AND (np.END_DATE IS NULL OR np.END_DATE >= TRUNC(SYSDATE)) " if "END_DATE" in cols else ""
        return (f"""(SELECT MAX(np.PHONE_NUMBER) KEEP (DENSE_RANK FIRST ORDER BY {prim}np.PHONE_NUMBER)
          FROM {S}.NAME_PHONE np WHERE np.NAME_ID = n.NAME_ID AND np.PHONE_ROLE = 'EMAIL'
           AND np.PHONE_NUMBER LIKE '%@%' {inact})""", None)
    return None


def guest_comms_sql(p: Probe, date_line: str, send_line: str, only_line: str) -> str:
    """Guests to write to, with their e-mail: send_line = 'PRE-ARRIVAL' (arriving in 3 to 5 days), 'ARRIVING TODAY' or
    'DEPARTING TOMORROW', counted from date_line (empty = business date). only_line = 'WITH E-MAIL' or 'ALL'.
    Read live from OPERA; never stored. Ordered by arrival (departure for departures), then guest name.
    One arrival-date window on OPERA's index (no CTE, no OR of windows), e-mail looked up per guest."""
    last, first, vip, gjoin, _a, _b, _n = _resv_common(p)
    src = guest_email_source(p)
    ecol, okcol = src if src else ("CAST(NULL AS VARCHAR2(200))", None)
    ok_sel = f"       {okcol} AS \"E-mail allowed\",\n" if okcol else ""
    specials = (f"""(SELECT LISTAGG(sr.SPECIAL_REQUEST, ', ') WITHIN GROUP (ORDER BY sr.SPECIAL_REQUEST)
          FROM {S}.RESERVATION_SPECIAL_REQUESTS s JOIN {S}.SPECIAL_REQUESTS sr ON sr.SPECIAL_REQUEST_ID = s.SPECIAL_REQUEST_ID
         WHERE s.RESORT = n.RESORT AND s.RESV_NAME_ID = n.RESV_NAME_ID)""" if specials_available(p)
                else "CAST(NULL AS VARCHAR2(200))")
    bd = f"NVL(TRUNC(CAST(\n{date_line}\n AS DATE)), TRUNC({BUSINESS_DATE}))"   # CAST: empty = NULL DATE (ORA-00932)
    send = f"UPPER(\n{send_line}\n)"
    dep = f"{send} LIKE 'DEPART%'"
    lo = f"CASE WHEN {send} LIKE 'PRE%' THEN {bd} + 3 WHEN {send} LIKE 'ARRIV%' THEN {bd} ELSE {bd} - 365 END"
    hi = f"CASE WHEN {send} LIKE 'PRE%' THEN {bd} + 6 ELSE {bd} + 1 END"
    arr = _arr_col(p)
    rc_join, pseudo = _pseudo_filter(p)
    return f"""SELECT * FROM (
SELECT TRIM({last} || CASE WHEN {first} IS NOT NULL THEN ', ' || {first} END) AS "Guest name",
       {ecol} AS "E-mail",
{ok_sel}       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       TRUNC(n.END_DATE) - TRUNC(n.BEGIN_DATE) AS "Nights",
       e.ROOM AS "Room",
       {room_type(p, "e.ROOM_CATEGORY")} AS "Room type",
       dn.ADULTS AS "Adults",
       {vip} AS "VIP",
       n.CONFIRMATION_NO AS "Confirmation",
       {specials} AS "Special requests",
       n.RESV_STATUS AS "Status"
FROM {S}.RESERVATION_NAME n
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID
 AND dn.RESERVATION_DATE = CASE WHEN {dep} THEN GREATEST(TRUNC(n.BEGIN_DATE), TRUNC(n.END_DATE) - 1)
                                ELSE TRUNC(n.BEGIN_DATE) END
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
{rc_join}
{gjoin}
WHERE n.RESORT = {PROP}
  AND n.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST', 'CHECKED OUT')
  {pseudo}
  AND {arr} >= {lo}
  AND {arr} < {hi}
  AND (NOT {dep} OR TRUNC(n.END_DATE) = {bd} + 1)
) z
WHERE (UPPER(
{only_line}
      ) NOT LIKE 'WITH%' OR z."E-mail" IS NOT NULL)
ORDER BY CASE WHEN UPPER(
{send_line}
      ) LIKE 'DEPART%' THEN z."Departure" ELSE z."Arrival" END, 1"""


# ----------------------------------------------------------------- 9.2.29: in-house guests by company or party
CRS_COLUMNS = ("EXTERNAL_REFERENCE", "CRS_CONF_NO", "CRS_CONFIRMATION_NO", "CRS_NO", "CRS_NUMBER",
               "EXTERNAL_REFERENCE_NO", "CRS_REFERENCE")
PARTY_COLUMNS = ("PARTY_CODE", "PARTY_ID", "PARTY_NAME")


def first_col(p: Probe, table, names):
    cols = p.cols.get(table, {})
    return next((c for c in names if c in cols), None)


def _pseudo_filter(p: Probe):
    """(join, condition) leaving out pseudo rooms - posting masters such as MICROS, lost postings, misc charges -
    the same rule as the Guests in house list."""
    if p.has("RESORT_ROOM_CATEGORY", "PSEUDO_YN"):
        return (f"LEFT JOIN {S}.RESORT_ROOM_CATEGORY rc ON rc.RESORT = e.RESORT AND rc.ROOM_CATEGORY = e.ROOM_CATEGORY",
                "AND NVL(rc.PSEUDO_YN, 'N') <> 'Y'")
    return "", ""


def inhouse_accounts_sql(p: Probe, account_line: str) -> str:
    """Guests in house with company, travel agent, group block and party, the CRS number and folio numbers so far,
    grouped by company / party. account_line (alone on its line, Metabase tag or bind) = part of a company, agent,
    block or party name or code; 'ALL' or empty = everyone. Folio numbers exist once a folio has been produced
    (usually at check-out), so most in-house guests have none yet."""
    last, first, vip, gjoin, acc_join, acc_col, _night = _resv_common(p)
    crs = first_col(p, "RESERVATION_NAME", CRS_COLUMNS)
    party = first_col(p, "RESERVATION_NAME", PARTY_COLUMNS)
    crs_col = f"TO_CHAR(n.{crs})" if crs else "CAST(NULL AS VARCHAR2(40))"
    party_col = f"TO_CHAR(n.{party})" if party else "CAST(NULL AS VARCHAR2(40))"
    blocks = p.has("V_ANALYTICS_BLOCKS", "ALLOTMENT_HEADER_ID", "ALLOTMENT_CODE")
    bjoin = (f"LEFT JOIN {S}.V_ANALYTICS_BLOCKS h ON h.RESORT = e.RESORT AND h.ALLOTMENT_HEADER_ID = e.ALLOTMENT_HEADER_ID"
             if blocks else "")
    block_col = "h.ALLOTMENT_CODE" if blocks else "CAST(NULL AS VARCHAR2(40))"
    block_name = "h.DESCRIPTION" if blocks and "DESCRIPTION" in p.cols["V_ANALYTICS_BLOCKS"] else "CAST(NULL AS VARCHAR2(80))"
    ag = "ag.ACCOUNT_NAME" if acc_join else "CAST(NULL AS VARCHAR2(80))"
    co = "co.ACCOUNT_NAME" if acc_join else "CAST(NULL AS VARCHAR2(80))"
    ft = p.cols.get("FINANCIAL_TRANSACTIONS", {})
    folio = (f"""(SELECT LISTAGG(b.BILL_NO, ', ') WITHIN GROUP (ORDER BY b.BILL_NO) FROM (
            SELECT DISTINCT f.BILL_NO FROM {S}.FINANCIAL_TRANSACTIONS f
             WHERE f.RESORT = n.RESORT AND f.RESV_NAME_ID = n.RESV_NAME_ID AND f.BILL_NO IS NOT NULL) b)"""
             if "BILL_NO" in ft and "RESV_NAME_ID" in ft else "CAST(NULL AS VARCHAR2(200))")
    night = f"GREATEST(TRUNC(n.BEGIN_DATE), LEAST(TRUNC({BUSINESS_DATE}), TRUNC(n.END_DATE) - 1))"
    rc_join, pseudo = _pseudo_filter(p)
    return f"""WITH q AS (SELECT UPPER(TRIM(
{account_line}
           )) AS A FROM dual)
SELECT * FROM (
SELECT COALESCE({co}, {block_name}, {party_col}, {ag}, '(no company or party)') AS "Company / party",
       e.ROOM AS "Room",
       TRIM({last} || CASE WHEN {first} IS NOT NULL THEN ', ' || {first} END) AS "Guest name",
       {vip} AS "VIP",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       n.CONFIRMATION_NO AS "Confirmation",
       {crs_col} AS "CRS number",
       {folio} AS "Folio numbers",
       {co} AS "Company",
       {ag} AS "Travel agent",
       {block_col} AS "Block",
       {party_col} AS "Party",
       n.RESV_STATUS AS "Status"
FROM {S}.RESERVATION_NAME n
CROSS JOIN q
JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID AND TRUNC(dn.RESERVATION_DATE) = {night}
JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
{acc_join}
{bjoin}
{rc_join}
{gjoin}
WHERE n.RESORT = {PROP}
  AND n.RESV_STATUS IN ('CHECKED IN', 'DUE OUT')
  {_inhouse_window(p)}
  {pseudo}
  AND (q.A IS NULL OR q.A = 'ALL'
       OR UPPER({co}) LIKE '%' || q.A || '%' OR UPPER({ag}) LIKE '%' || q.A || '%'
       OR UPPER({block_col}) LIKE '%' || q.A || '%' OR UPPER({block_name}) LIKE '%' || q.A || '%'
       OR UPPER({party_col}) LIKE '%' || q.A || '%')
) z
ORDER BY 1, {_room_order('z."Room"')}, 3"""


def special_codes_sql(p: Probe) -> str:
    """The property's special request codes, with how many reservations arriving in the next 30 days carry each
    (counted in one pass over the next 30 days of arrivals, on OPERA's arrival-date index)."""
    srq = p.cols.get("SPECIAL_REQUESTS", {})
    col = lambda c, cast="VARCHAR2(80)": f"sr.{c}" if c in srq else f"CAST(NULL AS {cast})"  # noqa: E731
    status = (f"CASE WHEN sr.INACTIVE_DATE IS NULL THEN 'Active' ELSE 'Inactive since ' "
              f"|| TO_CHAR(sr.INACTIVE_DATE, 'DD Mon YYYY') END") if "INACTIVE_DATE" in srq else "'Active'"
    amen = (f"CASE WHEN sr.AMENITY_YN = 'Y' THEN 'Yes' ELSE 'No' END" if "AMENITY_YN" in srq
            else "CAST(NULL AS VARCHAR2(3))")
    bd = f"TRUNC({BUSINESS_DATE})"
    rsr = p.has("RESERVATION_SPECIAL_REQUESTS", "SPECIAL_REQUEST_ID") and "RESERVATION_NAME" in p.cols
    cjoin = (f"""LEFT JOIN (SELECT s.SPECIAL_REQUEST_ID, COUNT(*) AS N
             FROM {S}.RESERVATION_NAME n
             JOIN {S}.RESERVATION_SPECIAL_REQUESTS s ON s.RESORT = n.RESORT AND s.RESV_NAME_ID = n.RESV_NAME_ID
            WHERE n.RESORT = {PROP} AND {_arr_col(p)} >= {bd} AND {_arr_col(p)} < {bd} + 31
              AND n.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST')
            GROUP BY s.SPECIAL_REQUEST_ID) c ON c.SPECIAL_REQUEST_ID = sr.SPECIAL_REQUEST_ID""" if rsr else "")
    booked = "NVL(c.N, 0)" if rsr else "CAST(NULL AS NUMBER)"
    order = "NVL(sr.ORDER_BY, 9999), " if "ORDER_BY" in srq else ""
    # the property's codes, or any code used on its reservations (OPERA may file codes under a chain code)
    used = (f"EXISTS (SELECT 1 FROM {S}.RESERVATION_SPECIAL_REQUESTS s2 WHERE s2.SPECIAL_REQUEST_ID = sr.SPECIAL_REQUEST_ID "
            f"AND s2.RESORT = {PROP})" if p.has("RESERVATION_SPECIAL_REQUESTS", "SPECIAL_REQUEST_ID") else None)
    own = f"sr.RESORT = {PROP}" if "RESORT" in srq else None
    where = " OR ".join(f"({x})" for x in (own, used) if x) or "1 = 1"
    return f"""SELECT sr.SPECIAL_REQUEST AS "Code",
       {col("DESCRIPTION")} AS "Description",
       {status} AS "Status",
       {amen} AS "Amenity",
       {booked} AS "Arriving in the next 30 days"
FROM {S}.SPECIAL_REQUESTS sr
{cjoin}
WHERE {where}
ORDER BY {order}sr.SPECIAL_REQUEST
"""

def work_orders_sql(p: Probe, open_only: bool, from_line: str = "", to_line: str = "") -> str:
    """Maintenance work orders: open now, or completed in a period."""
    if open_only:
        # OPERA keeps ~100,000 old work orders never marked complete; open = created in the last 365 days
        where = (f"AND w.COMPLETED_DATE IS NULL AND NVL(w.COMPLETED_YN, 'N') <> 'Y'\n"
                 f"  AND w.CREATED_DATE >= TRUNC({BUSINESS_DATE}) - 365")
        extra = f'TRUNC({BUSINESS_DATE}) - TRUNC(w.CREATED_DATE) AS "Days open"'
        order = "w.CREATED_DATE"
    else:
        where = f"AND w.COMPLETED_DATE >=\n{from_line}\n  AND w.COMPLETED_DATE < 1 +\n{to_line}"
        extra = 'ROUND(w.COMPLETED_DATE - w.CREATED_DATE, 1) AS "Days to complete"'
        order = "w.COMPLETED_DATE"
    return f"""SELECT w.WO_NUMBER AS "Work order",
       TRUNC(w.CREATED_DATE) AS "Created",
       w.ROOM AS "Room",
       w.LOCATION_CODE AS "Location",
       w.CATEGORY_CODE AS "Category",
       w.REASON_CODE AS "Reason",
       w.PRIORITY_CODE AS "Priority",
       w.STATUS_CODE AS "Status",
       w.DEPT_OF_ACTION AS "Department",
       TRUNC(w.DUE_DATE) AS "Due",
       {extra},
       w.PROBLEM_DESC AS "Problem"
FROM {S}.V_ANALYTICS_WORK_ORDERS w
WHERE w.RESORT = {PROP}
  AND w.INACTIVE_DATE IS NULL
  {where}
ORDER BY {order}"""


def hk_maintenance_sql(p: Probe) -> str:
    """Housekeeping maintenance requests still open (reported by room attendants)."""
    cjoin = (f"LEFT JOIN {S}.MAINTANENCE_CODES c ON c.RESORT = m.RESORT AND c.MAINTENANCE_CODE = m.MAINTENANCE_CODE"
             if p.has("MAINTANENCE_CODES", "DESCRIPTION") else "")
    desc = "NVL(c.DESCRIPTION, m.MAINTENANCE_CODE)" if cjoin else "m.MAINTENANCE_CODE"
    return f"""SELECT m.ROOM AS "Room",
       {desc} AS "Issue",
       m.REMARKS AS "Remarks",
       TRUNC(m.INSERT_DATE) AS "Reported",
       TRUNC(m.EXPECTED_BY) AS "Expected by",
       TRUNC({BUSINESS_DATE}) - TRUNC(m.INSERT_DATE) AS "Days open"
FROM {S}.ROOM_MAINTENANCE m
{cjoin}
WHERE m.RESORT = {PROP}
  AND m.RESOLVED_DATE IS NULL
ORDER BY m.INSERT_DATE"""


def _q(v):
    return "'" + str(v).replace("'", "''") + "'"


def category_case(srcmap, code="s.SC", block="s.BLK"):
    """OPERA source code -> reporting type, the same rules as the warehouse (hotel.source_category_map)."""
    no_override = [c for c, (_cat, override) in srcmap.items() if not override]
    grp = f"WHEN {block} IS NOT NULL" + (f" AND NVL({code}, '-') NOT IN ({', '.join(_q(c) for c in no_override)})"
                                          if no_override else "") + " THEN 'Groups'"
    whens = " ".join(f"WHEN {code} = {_q(c)} THEN {_q(cat)}" for c, (cat, _o) in sorted(srcmap.items()))
    return f"CASE {grp} {whens} ELSE 'Other (' || NVL({code}, 'no code') || ')' END"


def stays_by_source_sql(p: Probe, month_line: str, srcmap: dict, untaxed=("GRP26NET20",)) -> str:
    """Every reservation with nights in the month, from OPERA's night-audit records: nights and room revenue
    inside the month, booking source, country / state, room type booked and stayed. Guest names shown live."""
    last, first, _vip, _eta, gjoin = _guest_parts(p)
    joins, name = _acc(p, ["s.AG", "s.CO", "s.SP"])
    untaxed_cond = (f"r.RATE_CODE IN ({', '.join(_q(c) for c in untaxed)})" if untaxed else "1 = 0")
    return f"""WITH p AS (
  SELECT TRUNC(
{month_line}
  , 'MM') AS M1 FROM dual
),
s AS (
  SELECT r.RESV_NAME_ID,
         SUM(NVL(r.NIGHTS, 0)) AS N_ALL,
         SUM(CASE WHEN NVL(r.COMPLIMENTARY_YN, 'N') <> 'Y' AND NVL(r.HOUSE_USE_YN, 'N') <> 'Y' THEN NVL(r.NIGHTS, 0) ELSE 0 END) AS N_PAID,
         SUM(NVL(r.ROOM_REVENUE, 0)) AS REV,
         SUM(CASE WHEN NVL(r.COMPLIMENTARY_YN, 'N') <> 'Y' AND NVL(r.HOUSE_USE_YN, 'N') <> 'Y'
                  THEN CASE WHEN {untaxed_cond} OR r.RATE_AMOUNT IS NULL THEN NVL(r.ROOM_REVENUE, 0) ELSE r.RATE_AMOUNT END
                  ELSE 0 END) AS TREV,
         MAX(r.ROOM_CATEGORY) AS RT, MAX(r.BOOKED_ROOM_CATEGORY) AS BRT, MAX(r.RATE_CODE) AS RC,
         MAX(r.SOURCE_CODE) AS SC, MAX(r.AGENT_ID) AS AG, MAX(r.COMPANY_ID) AS CO, MAX(r.SOURCE_PROF_ID) AS SP,
         MAX(r.ALLOTMENT_HEADER_ID) AS BLK, MAX(NVL(r.COUNTRY, r.NATIONALITY)) AS CTRY, MAX(r.STATE) AS ST,
         MAX(r.ADULTS) AS AD,
         MAX(CASE WHEN r.COMPLIMENTARY_YN = 'Y' THEN 'Comp' WHEN r.HOUSE_USE_YN = 'Y' THEN 'House use' END) AS FLAG
  FROM {S}.RESERVATION_STAT_DAILY r CROSS JOIN p
  WHERE r.RESORT = {PROP} AND r.BUSINESS_DATE >= p.M1 AND r.BUSINESS_DATE < ADD_MONTHS(p.M1, 1)
    AND NVL(r.NIGHTS, 0) > 0
  GROUP BY r.RESV_NAME_ID
)
SELECT {category_case(srcmap)} AS "Type",
       COALESCE({name}, s.SC) AS "Source",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       GREATEST(TRUNC(n.BEGIN_DATE), q.M1) AS "Check-in for month",
       LEAST(TRUNC(n.END_DATE), ADD_MONTHS(q.M1, 1)) AS "Check-out for month",
       n.RESV_STATUS AS "Status",
       {last} AS "Last name",
       {first} AS "First name",
       n.CONFIRMATION_NO AS "Confirmation",
       TRUNC(n.END_DATE) - TRUNC(n.BEGIN_DATE) AS "Nights",
       s.N_ALL AS "Nights in month",
       s.N_PAID AS "Paid nights in month",
       s.AD AS "Adults",
       s.CTRY AS "Country",
       s.ST AS "State",
       s.BRT AS "Booked type",
       s.RT AS "Room type",
       s.RC AS "Rate code",
       s.TREV AS "True revenue in month",
       s.REV AS "Posted room revenue in month",
       s.FLAG AS "Comp / house use"
FROM s
CROSS JOIN p q
JOIN {S}.RESERVATION_NAME n ON n.RESORT = {PROP} AND n.RESV_NAME_ID = s.RESV_NAME_ID
{joins}
{gjoin}
ORDER BY 1, 2, 3"""


# ------------------------------------------------------------------ changes log (OPERA's user activity log)
def _user(p: Probe, col: str) -> tuple:
    """User login name (V_ANALYTICS_USERS: id and login only), or the OPERA user number."""
    if p.has("V_ANALYTICS_USERS", "APP_USER_ID", "APP_USER"):
        return (f"LEFT JOIN {S}.V_ANALYTICS_USERS u ON u.APP_USER_ID = {col}",
                f"NVL(u.APP_USER, 'User ' || {col})")
    return "", f"'User ' || {col}"


def resv_changes_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Every reservation change in the period: when, who, what kind of change, OPERA's description."""
    ujoin, uname = _user(p, "a.INSERT_USER")
    return f"""SELECT a.BUSINESS_DATE AS "Business date",
       TO_CHAR(a.INSERT_DATE, 'HH24:MI') AS "Time",
       {uname} AS "User",
       a.ACTION_TYPE AS "Change",
       n.CONFIRMATION_NO AS "Confirmation",
       a.ACTION_DESCRIPTION AS "What changed",
       a.MODULE AS "Where"
FROM {S}.RESERVATION_ACTION a
LEFT JOIN {S}.RESERVATION_NAME n ON n.RESORT = a.RESORT AND n.RESV_NAME_ID = a.ROOT_RESV_NAME_ID
{ujoin}
WHERE a.RESORT = {PROP}
  AND a.BUSINESS_DATE >=
{from_line}
  AND a.BUSINESS_DATE <
1 +
{to_line}
ORDER BY a.INSERT_DATE DESC"""


def fin_changes_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Financial corrections with a reason (adjustments, transfers, rebates) in the period."""
    ujoin, uname = _user(p, "f.INSERT_USER")
    return f"""SELECT f.BUSINESS_DATE AS "Business date",
       TO_CHAR(f.INSERT_DATE, 'HH24:MI') AS "Time",
       {uname} AS "User",
       f.FIN_ACTION_TYPE AS "Action",
       f.FIN_ACTION_EVENT AS "Event",
       f.REASON_CODE AS "Reason code",
       f.ADJUST_REASON AS "Reason",
       f.FIN_ACTION_DESC AS "What changed"
FROM {S}.FIN$_TRAN_ACTION f
{ujoin}
WHERE f.RESORT = {PROP}
  AND f.BUSINESS_DATE >=
{from_line}
  AND f.BUSINESS_DATE <
1 +
{to_line}
  AND (f.REASON_CODE IS NOT NULL OR f.ADJUST_REASON IS NOT NULL)
ORDER BY f.INSERT_DATE DESC"""


def changes_by_user_sql(p: Probe, from_line: str, to_line: str) -> str:
    """How many changes each user made in the period, reservations and financial, by kind of change."""
    ujoin_r, uname_r = _user(p, "a.INSERT_USER")
    fin = ""
    if "FIN$_TRAN_ACTION" in p.cols:
        ujoin_f, uname_f = _user(p, "f.INSERT_USER")
        fin = f"""
UNION ALL
SELECT {uname_f}, 'Financial', f.FIN_ACTION_TYPE, COUNT(*)
FROM {S}.FIN$_TRAN_ACTION f
{ujoin_f}
WHERE f.RESORT = {PROP}
  AND f.BUSINESS_DATE >=
{from_line}
  AND f.BUSINESS_DATE <
1 +
{to_line}
GROUP BY {uname_f}, f.FIN_ACTION_TYPE"""
    return f"""SELECT x.usr AS "User", x.area AS "Area", x.chg AS "Change", x.n AS "Changes"
FROM (
SELECT {uname_r} AS usr, 'Reservation' AS area, a.ACTION_TYPE AS chg, COUNT(*) AS n
FROM {S}.RESERVATION_ACTION a
{ujoin_r}
WHERE a.RESORT = {PROP}
  AND a.BUSINESS_DATE >=
{from_line}
  AND a.BUSINESS_DATE <
1 +
{to_line}
GROUP BY {uname_r}, a.ACTION_TYPE{fin}
) x
ORDER BY x.n DESC"""


# ------------------------------------------------------------------ rooming, cancellations, no-shows
def _resv_common(p: Probe):
    """Joins and columns shared by the reservation lists: the arrival night's room, type, rate, market, agent."""
    last, first, vip, _eta, gjoin = _guest_parts(p)
    acc = p.has("V_ANALYTICS_ACCOUNTS", "NAME_ID")
    acc_join = (f"LEFT JOIN {S}.V_ANALYTICS_ACCOUNTS ag ON ag.NAME_ID = dn.TRAVEL_AGENT_ID\n"
                f"LEFT JOIN {S}.V_ANALYTICS_ACCOUNTS co ON co.NAME_ID = dn.COMPANY_ID") if acc else ""
    acc_col = "COALESCE(ag.ACCOUNT_NAME, co.ACCOUNT_NAME)" if acc else "CAST(NULL AS VARCHAR2(80))"
    night = f"""LEFT JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID AND TRUNC(dn.RESERVATION_DATE) = TRUNC(n.BEGIN_DATE)
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE"""
    return last, first, vip, gjoin, acc_join, acc_col, night


def _rate_total():
    """Room rate over all nights of the reservation (as booked)."""
    return f"""(SELECT SUM(e2.RATE_AMOUNT)
        FROM {S}.RESERVATION_DAILY_ELEMENT_NAME dn2
        JOIN {S}.RESERVATION_DAILY_ELEMENTS e2
          ON e2.RESORT = dn2.RESORT AND e2.RESV_DAILY_EL_SEQ = dn2.RESV_DAILY_EL_SEQ
         AND e2.RESERVATION_DATE = dn2.RESERVATION_DATE
        WHERE dn2.RESORT = n.RESORT AND dn2.RESV_NAME_ID = n.RESV_NAME_ID
          AND dn2.RESERVATION_DATE >= TRUNC(n.BEGIN_DATE) AND dn2.RESERVATION_DATE < TRUNC(n.END_DATE))"""


def rooming_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Rooming list: every guest booked in a group block, by block and room. Optional {{block}} = one block code."""
    last, first, vip, gjoin, acc_join, acc_col, _night = _resv_common(p)
    return f"""SELECT h.ALLOTMENT_CODE AS "Block code",
       h.DESCRIPTION AS "Block name",
       e.ROOM AS "Room",
       {last} AS "Last name",
       {first} AS "First name",
       {vip} AS "VIP",
       n.CONFIRMATION_NO AS "Confirmation",
       n.RESV_STATUS AS "Status",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       TRUNC(n.END_DATE) - TRUNC(n.BEGIN_DATE) AS "Nights",
       {room_type(p, "e.ROOM_CATEGORY")} AS "Room type",
       dn.ADULTS AS "Adults",
       dn.CHILDREN AS "Children",
       dn.RATE_CODE AS "Rate code",
       e.RATE_AMOUNT AS "Rate",
       {acc_col} AS "Agent / company"
FROM {S}.RESERVATION_NAME n
JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID AND TRUNC(dn.RESERVATION_DATE) = TRUNC(n.BEGIN_DATE)
JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
JOIN {S}.V_ANALYTICS_BLOCKS h ON h.RESORT = e.RESORT AND h.ALLOTMENT_HEADER_ID = e.ALLOTMENT_HEADER_ID
{acc_join}
{gjoin}
WHERE n.RESORT = {PROP}
  AND n.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST', 'PROSPECT')
  [[AND UPPER(h.ALLOTMENT_CODE) = UPPER({{{{block}}}})]]
  AND {_arr_col(p)} >=
{from_line}
  AND {_arr_col(p)} <
1 +
{to_line}
ORDER BY 1, 3, 4"""


def lost_resv_sql(p: Probe, kind: str, from_line: str, to_line: str) -> str:
    """kind 'cancelled': cancelled in the period (by cancellation date). 'noshow': no-shows arriving in the period."""
    last, first, vip, gjoin, acc_join, acc_col, night = _resv_common(p)
    who, wjoin = "", ""
    if kind == "cancelled" and "RESERVATION_ACTION" in p.cols:
        ujoin, uname = _user(p, "ca.INSERT_USER")
        wjoin = f"""LEFT JOIN (SELECT a.ROOT_RESV_NAME_ID, a.INSERT_USER, a.MACHINE,
                  ROW_NUMBER() OVER (PARTITION BY a.ROOT_RESV_NAME_ID ORDER BY a.INSERT_DATE DESC) AS rk
           FROM {S}.RESERVATION_ACTION a
           WHERE a.RESORT = {PROP} AND a.ACTION_TYPE = 'CANCEL'
             AND a.BUSINESS_DATE >=
{from_line}
             AND a.BUSINESS_DATE <
1 +
{to_line}
          ) ca ON ca.ROOT_RESV_NAME_ID = n.RESV_NAME_ID AND ca.rk = 1
{ujoin}"""
        who = (f',\n       CASE WHEN ca.INSERT_USER IS NOT NULL THEN {uname} END AS "Cancelled by",'
               '\n       ca.MACHINE AS "Workstation"')
    elif kind == "cancelled":
        ujoin, uname = _user(p, "n.UPDATE_USER")
        wjoin = ujoin
        who = f',\n       {uname} AS "Last changed by"'
    if kind == "cancelled":
        lead = """TO_CHAR(n.CANCELLATION_DATE, 'DD-Mon-YYYY HH24:MI') AS "Cancelled on",
       n.CANCELLATION_NO AS "Cancellation no",
       n.CANCELLATION_REASON_CODE AS "Reason code",
       n.CANCELLATION_REASON_DESC AS "Reason",
       """
        when = "n.CANCELLATION_DATE"
        days = ',\n       TRUNC(n.BEGIN_DATE) - TRUNC(n.CANCELLATION_DATE) AS "Days before arrival"'
        status, order = "CANCELLED", "n.CANCELLATION_DATE DESC"
    elif kind == "noshow":
        lead, when, days, status, order = "", "TRUNC(n.BEGIN_DATE)", "", "NO SHOW", '"Arrival" DESC, "Last name"'
    else:
        raise ValueError(kind)
    return f"""SELECT {lead}n.CONFIRMATION_NO AS "Confirmation",
       {last} AS "Last name",
       {first} AS "First name",
       {vip} AS "VIP",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       TRUNC(n.END_DATE) - TRUNC(n.BEGIN_DATE) AS "Nights"{days},
       {room_type(p, "e.ROOM_CATEGORY")} AS "Room type",
       dn.RATE_CODE AS "Rate code",
       e.RATE_AMOUNT AS "Rate",
       {_rate_total()} AS "Booked room revenue",
       e.MARKET_CODE AS "Market",
       {acc_col} AS "Agent / company",
       n.GUARANTEE_CODE AS "Guarantee"{who}
FROM {S}.RESERVATION_NAME n
{night}
{acc_join}
{gjoin}
{wjoin}
WHERE n.RESORT = {PROP}
  AND n.RESV_STATUS = '{status}'
  AND {when} >=
{from_line}
  AND {when} <
1 +
{to_line}
ORDER BY {order}"""


def lost_summary_sql(p: Probe, kind: str, from_line: str, to_line: str) -> str:
    """Totals by reason (cancellations) or by market (no-shows): reservations, room nights, booked revenue."""
    inner = lost_resv_sql(p, kind, from_line, to_line).rsplit("ORDER BY", 1)[0]
    dim = '"Reason"' if kind == "cancelled" else '"Market"'
    return f"""SELECT NVL(x.{dim}, '(none)') AS {dim}, COUNT(*) AS "Reservations", SUM(x."Nights") AS "Room nights",
       SUM(x."Booked room revenue") AS "Booked room revenue"
FROM (
{inner}) x
GROUP BY NVL(x.{dim}, '(none)')
ORDER BY 2 DESC"""


# ------------------------------------------------------------------ finance (DBA script 03i)
def trial_balance_sql(p: Probe, date_line: str) -> str:
    """OPERA's own trial balance for one business date: every transaction code, ledger by ledger."""
    return f"""SELECT t.TRX_CODE AS "Code",
       MAX(t.DESCRIPTION) AS "Description",
       SUM(NVL(t.GUEST_LED_DEBIT, 0)) AS "Guest ledger debit",
       SUM(NVL(t.GUEST_LED_CREDIT, 0)) AS "Guest ledger credit",
       SUM(NVL(t.DEP_LED_DEBIT, 0)) AS "Deposit ledger debit",
       SUM(NVL(t.DEP_LED_CREDIT, 0)) AS "Deposit ledger credit",
       SUM(NVL(t.AR_LED_DEBIT, 0)) AS "AR ledger debit",
       SUM(NVL(t.AR_LED_CREDIT, 0)) AS "AR ledger credit",
       SUM(NVL(t.PACKAGE_LED_DEBIT, 0)) AS "Package ledger debit",
       SUM(NVL(t.PACKAGE_LED_CREDIT, 0)) AS "Package ledger credit",
       SUM(NVL(t.REVENUE, 0)) AS "Revenue",
       SUM(NVL(t.NET_AMOUNT, 0)) AS "Net amount",
       SUM(NVL(t.GROSS_AMOUNT, 0)) AS "Gross amount"
FROM {S}.TRIAL_BALANCE t
WHERE t.RESORT = {PROP}
  AND TRUNC(t.TRX_DATE) =
{date_line}
GROUP BY t.TRX_CODE
HAVING SUM(ABS(NVL(t.GUEST_LED_DEBIT, 0)) + ABS(NVL(t.GUEST_LED_CREDIT, 0)) + ABS(NVL(t.DEP_LED_DEBIT, 0))
         + ABS(NVL(t.DEP_LED_CREDIT, 0)) + ABS(NVL(t.AR_LED_DEBIT, 0)) + ABS(NVL(t.AR_LED_CREDIT, 0))
         + ABS(NVL(t.PACKAGE_LED_DEBIT, 0)) + ABS(NVL(t.PACKAGE_LED_CREDIT, 0)) + ABS(NVL(t.REVENUE, 0))) <> 0
ORDER BY 1"""


def trial_summary_sql(p: Probe, date_line: str) -> str:
    """Net movement per ledger for the day, month to date and year to date (OPERA's _MM and _YY columns)."""
    parts = []
    for label, d, c in [("Guest ledger", "GUEST_LED_DEBIT", "GUEST_LED_CREDIT"), ("Deposit ledger", "DEP_LED_DEBIT", "DEP_LED_CREDIT"),
                        ("AR ledger", "AR_LED_DEBIT", "AR_LED_CREDIT"), ("Package ledger", "PACKAGE_LED_DEBIT", "PACKAGE_LED_CREDIT")]:
        parts.append(f"""SELECT '{label}' AS "Ledger",
       SUM(NVL(t.{d}, 0)) AS "Debit - day", SUM(NVL(t.{c}, 0)) AS "Credit - day",
       SUM(NVL(t.{d}, 0) - NVL(t.{c}, 0)) AS "Net - day",
       SUM(NVL(t.{d}_MM, 0) - NVL(t.{c}_MM, 0)) AS "Net - month to date",
       SUM(NVL(t.{d}_YY, 0) - NVL(t.{c}_YY, 0)) AS "Net - year to date"
FROM {S}.TRIAL_BALANCE t
WHERE t.RESORT = {PROP}
  AND TRUNC(t.TRX_DATE) =
{date_line}""")
    parts.append(f"""SELECT 'Revenue', NULL, NULL, SUM(NVL(t.REVENUE, 0)), SUM(NVL(t.REVENUE_MM, 0)), SUM(NVL(t.REVENUE_YY, 0))
FROM {S}.TRIAL_BALANCE t
WHERE t.RESORT = {PROP}
  AND TRUNC(t.TRX_DATE) =
{date_line}""")
    return "\nUNION ALL\n".join(parts)


def cashier_closures_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Cashier shift closures: who, when, cash and cheques received, paid outs and drops."""
    ujoin, uname = _user(p, "c.CLOSED_BY")
    return f"""SELECT TRUNC(c.BUSINESS_DATE) AS "Business date",
       c.CASHIER_ID AS "Cashier no",
       k.TITLE AS "Cashier",
       c.CLOSURE_NO AS "Closure no",
       TO_CHAR(c.OPEN_DATE, 'DD-Mon HH24:MI') AS "Opened",
       TO_CHAR(c.CLOSE_DATE, 'DD-Mon HH24:MI') AS "Closed",
       {uname} AS "Closed by",
       c.TOTAL_CASH_RECEIVED AS "Cash received",
       c.TOTAL_CHECK_RECEIVED AS "Cheques received",
       c.TOTAL_PAIDOUTS AS "Paid outs",
       c.ACTUAL_CASH_DROP AS "Cash drop",
       c.ACTUAL_CHECK_DROP AS "Cheque drop",
       c.ACTUAL_CASH_DROP - (NVL(c.TOTAL_CASH_RECEIVED, 0) - NVL(c.TOTAL_PAIDOUTS, 0)) AS "Cash drop difference",
       CASE WHEN c.AUTO_CLOSED_DURING_EOD_YN = 'Y' THEN 'Yes' ELSE 'No' END AS "Closed by night audit"
FROM {S}.CASHIER$_CLOSURES c
LEFT JOIN {S}.CASHIERS$ k ON k.CASHIER_ID = c.CASHIER_ID AND k.RESORT = c.RESORT
{ujoin}
WHERE c.RESORT = {PROP}
  AND c.BUSINESS_DATE >=
{from_line}
  AND c.BUSINESS_DATE <
1 +
{to_line}
ORDER BY c.BUSINESS_DATE DESC, c.CLOSE_DATE"""


def cashier_postings_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Postings and payments by cashier and transaction code (package wrapper rows left out)."""
    kjoin = (f"LEFT JOIN {S}.CASHIERS$ k ON k.CASHIER_ID = ft.CASHIER_ID AND k.RESORT = ft.RESORT"
             if "CASHIERS$" in p.cols else "")
    kname = "NVL(k.TITLE, 'Cashier ' || ft.CASHIER_ID)" if kjoin else "'Cashier ' || ft.CASHIER_ID"
    ttype = "tc.TC_TRANSACTION_TYPE" if p.has("TRX$_CODES", "TC_TRANSACTION_TYPE") else "CAST(NULL AS VARCHAR2(5))"
    return f"""SELECT {kname} AS "Cashier",
       {ttype} AS "Type",
       ft.TRX_CODE AS "Code",
       MAX(tc.DESCRIPTION) AS "Description",
       COUNT(*) AS "Postings",
       SUM(ft.TRX_AMOUNT) AS "Amount"
FROM {S}.FINANCIAL_TRANSACTIONS ft
JOIN {S}.TRX$_CODES tc ON tc.RESORT = ft.RESORT AND tc.TRX_CODE = ft.TRX_CODE
{kjoin}
WHERE ft.RESORT = {PROP}
  AND NVL(TRIM(ft.FT_SUBTYPE), '-') <> 'PK'
  AND ft.CASHIER_ID IS NOT NULL
  AND ft.BUSINESS_DATE >=
{from_line}
  AND ft.BUSINESS_DATE <
1 +
{to_line}
GROUP BY {kname}, {ttype}, ft.TRX_CODE
ORDER BY 1, 2, 3"""


def na_status_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Each business date: open or closed, ledgers balanced, mandatory procedures, closed when and by whom."""
    bd = p.cols.get("BUSINESSDATE", {})
    col = lambda c, alias, typ="VARCHAR2(20)": f"b.{c}" if c in bd else f"CAST(NULL AS {typ})"  # noqa: E731
    ujoin, uname = _user(p, "b.UPDATE_USER")
    return f"""SELECT TRUNC(b.BUSINESS_DATE) AS "Business date",
       b.STATE AS "State",
       {col("LEDGERS_BALANCED_YN", "")} AS "Ledgers balanced",
       {col("LEDGERS_FIXED_YN", "")} AS "Ledgers fixed",
       {col("MANDATORY_PROCS_PROGRESS", "", "VARCHAR2(60)")} AS "Mandatory procedures",
       TO_CHAR(b.UPDATE_DATE, 'DD-Mon HH24:MI') AS "Last change",
       {uname} AS "By"
FROM {S}.BUSINESSDATE b
{ujoin}
WHERE b.RESORT = {PROP}
  AND b.BUSINESS_DATE >=
{from_line}
  AND b.BUSINESS_DATE <
1 +
{to_line}
ORDER BY b.BUSINESS_DATE DESC"""


def na_steps_sql(p: Probe, date_line: str) -> str:
    """Night audit steps for one business date: start, end, minutes, status, run by."""
    ujoin, uname = _user(p, "j.RUN_BY_USER_ID")
    return f"""SELECT j.JOB_NAME AS "Step",
       j.ITERATION AS "Run",
       TO_CHAR(j.START_TIME, 'DD-Mon HH24:MI:SS') AS "Started",
       TO_CHAR(j.END_TIME, 'DD-Mon HH24:MI:SS') AS "Ended",
       ROUND((j.END_TIME - j.START_TIME) * 1440, 1) AS "Minutes",
       j.STATUS AS "Status",
       {uname} AS "Run by"
FROM {S}.NIGHT_AUDIT_JURNAL j
{ujoin}
WHERE j.RESORT = {PROP}
  AND TRUNC(j.BUSINESS_DATE) =
{date_line}
ORDER BY j.START_TIME, j.ITERATION"""


def na_checks_sql(p: Probe, date_line: str) -> str:
    """Reservations the night audit flagged: room / fixed charges / packages not posted, or an error."""
    return f"""SELECT n.CONFIRMATION_NO AS "Confirmation",
       x.ROOM_P_YN AS "Room and tax posted",
       x.FIX_CHARGES_P_YN AS "Fixed charges posted",
       x.PACKAGE_P_YN AS "Packages posted",
       x.ERRORS AS "Error"
FROM {S}.NIGHT_AUDIT_CHECK x
LEFT JOIN {S}.RESERVATION_NAME n ON n.RESORT = x.RESORT AND n.RESV_NAME_ID = x.RESV_NAME_ID
WHERE x.RESORT = {PROP}
  AND TRUNC(x.BUSINESS_DATE) =
{date_line}
  AND (x.ERRORS IS NOT NULL OR x.ROOM_P_YN = 'N' OR x.FIX_CHARGES_P_YN = 'N' OR x.PACKAGE_P_YN = 'N')
ORDER BY 1"""


def comp_stays_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Complimentary and house-use stays with nights in the period, from OPERA's nightly statistics
    (RESERVATION_STAT_DAILY flags), one row per reservation. OPERA's comp posting codes are not used at this hotel."""
    last, first, _vip, gjoin, _a, _b, _n = _resv_common(p)
    # room type label (OVR) instead of OPERA's internal number: looked up after grouping, one lookup per row
    return f"""SELECT q."Type", q."Confirmation", q."Last name", q."First name", q."Arrival", q."Departure",
       q."Nights in period", {room_type(p, "q.ROOM_CAT")} AS "Room type", q."Rate code", q."Market", q."Guests",
       q."Room revenue"
FROM (
SELECT CASE WHEN MAX(s.HOUSE_USE_YN) = 'Y' THEN 'House use' ELSE 'Comp' END AS "Type",
       n.CONFIRMATION_NO AS "Confirmation",
       MAX({last}) AS "Last name",
       MAX({first}) AS "First name",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       SUM(NVL(s.NIGHTS, 0)) AS "Nights in period",
       MAX(s.ROOM_CATEGORY) AS ROOM_CAT,
       MAX(s.RATE_CODE) AS "Rate code",
       MAX(s.MARKET_CODE) AS "Market",
       MAX(NVL(s.ADULTS, 0) + NVL(s.CHILDREN, 0)) AS "Guests",
       SUM(NVL(s.ROOM_REVENUE, 0)) AS "Room revenue"
FROM {S}.RESERVATION_STAT_DAILY s
JOIN {S}.RESERVATION_NAME n ON n.RESORT = s.RESORT AND n.RESV_NAME_ID = s.RESV_NAME_ID
{gjoin}
WHERE s.RESORT = {PROP}
  AND (s.COMPLIMENTARY_YN = 'Y' OR s.HOUSE_USE_YN = 'Y')
  AND NVL(s.NIGHTS, 0) > 0
  AND s.BUSINESS_DATE >=
{from_line}
  AND s.BUSINESS_DATE <
1 +
{to_line}
GROUP BY n.RESV_NAME_ID, n.CONFIRMATION_NO, TRUNC(n.BEGIN_DATE), TRUNC(n.END_DATE)
) q
ORDER BY 1, 5"""


def comp_summary_sql(p: Probe, from_line: str, to_line: str) -> str:
    inner = comp_stays_sql(p, from_line, to_line).rsplit("ORDER BY", 1)[0]
    return f"""SELECT x."Type", NVL(x."Market", '(none)') AS "Market", COUNT(*) AS "Reservations",
       SUM(x."Nights in period") AS "Room nights", SUM(x."Nights in period" * x."Guests") AS "Guest nights"
FROM (
{inner}) x
GROUP BY x."Type", NVL(x."Market", '(none)')
ORDER BY 1, 4 DESC"""


# ------------------------------------------------------------------ rooms and guests
def attendant_sheet_sql(p: Probe) -> str:
    """Rooms per housekeeping section for today, with the section's attendants (staff names only) and what
    each room needs: departure, stayover, arrival, VIP, guests. Optional {{section}} = one section code."""
    _last, _first, vip, gjoin, _a, _b, _n = _resv_common(p)
    staff = (f"""(SELECT LISTAGG(s.EMP_NAME, ', ') WITHIN GROUP (ORDER BY s.EMP_NAME) FROM {S}.V_ANALYTICS_HK_STAFF s
         WHERE s.RESORT = r.RESORT AND s.HK_SECTION_CODE = r.HK_SECTION_CODE AND s.INACTIVE_DATE IS NULL)"""
             if "V_ANALYTICS_HK_STAFF" in p.cols else "CAST(NULL AS VARCHAR2(200))")
    sec_join = (f"LEFT JOIN {S}.RESORT_HK_SECTIONS sec ON sec.RESORT = r.RESORT AND sec.SECTION_CODE = r.HK_SECTION_CODE"
                if "RESORT_HK_SECTIONS" in p.cols else "")
    sec_name = "sec.DESCRIPTION" if sec_join else "CAST(NULL AS VARCHAR2(40))"
    bd = f"TRUNC({BUSINESS_DATE})"
    return f"""SELECT r.HK_SECTION_CODE AS "Section",
       {sec_name} AS "Section name",
       {staff} AS "Attendants",
       r.ROOM AS "Room",
       {room_type(p, "r.ROOM_CATEGORY")} AS "Room type",
       r.HK_STATUS AS "HK status",
       r.FO_STATUS AS "FO status",
       CASE WHEN occ.dep = 1 THEN 'Departure' WHEN occ.stay = 1 THEN 'Stayover' END AS "Service",
       CASE WHEN occ.arr = 1 THEN 'Arrival' END AS "Arrival today",
       occ.vip AS "VIP",
       occ.guests AS "Guests",
       CASE WHEN occ.dep = 1 THEN r.CREDITS_DEPARTURE ELSE r.CREDITS END AS "Credits"
FROM {S}.ROOM r
{sec_join}
LEFT JOIN (
  SELECT e.ROOM AS room,
         MAX(CASE WHEN n.RESV_STATUS IN ('CHECKED IN', 'DUE OUT') AND TRUNC(n.END_DATE) = {bd} THEN 1 ELSE 0 END) AS dep,
         MAX(CASE WHEN n.RESV_STATUS IN ('CHECKED IN', 'DUE OUT') AND TRUNC(n.END_DATE) > {bd} THEN 1 ELSE 0 END) AS stay,
         MAX(CASE WHEN n.RESV_STATUS = 'RESERVED' AND TRUNC(n.BEGIN_DATE) = {bd} THEN 1 ELSE 0 END) AS arr,
         MAX({vip}) AS vip,
         SUM(CASE WHEN n.RESV_STATUS <> 'RESERVED' OR TRUNC(n.BEGIN_DATE) = {bd}
                  THEN NVL(dn.ADULTS, 0) + NVL(dn.CHILDREN, 0) END) AS guests
  FROM {S}.RESERVATION_NAME n
  JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
    ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID
   AND TRUNC(dn.RESERVATION_DATE) = GREATEST(TRUNC(n.BEGIN_DATE), LEAST({bd}, TRUNC(n.END_DATE) - 1))
  JOIN {S}.RESERVATION_DAILY_ELEMENTS e
    ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
  {gjoin}
  WHERE n.RESORT = {PROP}
    AND n.RESV_STATUS IN ('CHECKED IN', 'DUE OUT', 'RESERVED')
    AND TRUNC(n.BEGIN_DATE) <= {bd} AND TRUNC(n.END_DATE) >= {bd}
    AND e.ROOM IS NOT NULL
  GROUP BY e.ROOM) occ ON occ.room = r.ROOM
WHERE r.RESORT = {PROP}
  AND NVL(r.PSEUDO_YN, 'N') <> 'Y'
  [[AND UPPER(r.HK_SECTION_CODE) = UPPER({{{{section}}}})]]
ORDER BY 1, 4"""


def upgrade_log_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Room type changes from OPERA's activity log ('RMTYPECH <old> -> <new>' in UPDATE RESERVATION entries): when,
    who, which workstation, from and to which type, and whether the guest now sleeps in a different type from the
    one paid for (booked type) on the arrival night."""
    ujoin, uname = _user(p, "a.INSERT_USER")
    return f"""SELECT a.BUSINESS_DATE AS "Business date",
       TO_CHAR(a.INSERT_DATE, 'HH24:MI') AS "Time",
       {uname} AS "Changed by",
       a.MACHINE AS "Workstation",
       n.CONFIRMATION_NO AS "Confirmation",
       TRIM(REGEXP_SUBSTR(a.ACTION_DESCRIPTION, 'RMTYPECH +([^ -]*) *->', 1, 1, NULL, 1)) AS "From type",
       TRIM(REGEXP_SUBSTR(a.ACTION_DESCRIPTION, 'RMTYPECH +[^ -]* *-> *([^ ,;]*)', 1, 1, NULL, 1)) AS "To type",
       {room_type(p, "e.BOOKED_ROOM_CATEGORY")} AS "Booked (paid) type",
       e.ROOM AS "Room now",
       {room_type(p, "e.ROOM_CATEGORY")} AS "Room type now",
       e.RATE_AMOUNT AS "Rate now",
       CASE WHEN e.ROOM_CATEGORY <> e.BOOKED_ROOM_CATEGORY THEN 'Yes' ELSE 'No' END AS "Upgraded without rate change",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       n.RESV_STATUS AS "Status"
FROM {S}.RESERVATION_ACTION a
LEFT JOIN {S}.RESERVATION_NAME n ON n.RESORT = a.RESORT AND n.RESV_NAME_ID = a.ROOT_RESV_NAME_ID
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID AND TRUNC(dn.RESERVATION_DATE) = TRUNC(n.BEGIN_DATE)
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
{ujoin}
WHERE a.RESORT = {PROP}
  AND a.ACTION_TYPE = 'UPDATE RESERVATION'
  AND a.ACTION_DESCRIPTION LIKE '%RMTYPECH%'
  AND a.BUSINESS_DATE >=
{from_line}
  AND a.BUSINESS_DATE <
1 +
{to_line}
ORDER BY a.INSERT_DATE DESC"""


def upgrade_by_user_sql(p: Probe, from_line: str, to_line: str) -> str:
    inner = upgrade_log_sql(p, from_line, to_line).rsplit("ORDER BY", 1)[0]
    return f"""SELECT x."Changed by", COUNT(*) AS "Room type changes",
       SUM(CASE WHEN x."Upgraded without rate change" = 'Yes' THEN 1 ELSE 0 END) AS "Without rate change"
FROM (
{inner}) x
GROUP BY x."Changed by"
ORDER BY 2 DESC"""


def accompanying_live_sql(p: Probe, date_line: str) -> str:
    """Accompanying guests (OPERA name usage type 'AG') staying on a date, with the main guest's room, rate code and
    market. OPERA links each accompanying guest to the main reservation (PARENT_RESV_NAME_ID)."""
    last, first, vip, gjoin, _a, _b, _n = _resv_common(p)
    plast = last.replace("g.", "pg.").replace("n.", "m.")
    pfirst = first.replace("g.", "pg.").replace("n.", "m.")
    pgjoin = gjoin.replace(" g ", " pg ").replace("g.NAME_ID", "pg.NAME_ID").replace("n.NAME_ID", "m.NAME_ID")
    return f"""SELECT e.ROOM AS "Room",
       {last} AS "Accompanying guest - last name",
       {first} AS "Accompanying guest - first name",
       {plast} AS "Main guest - last name",
       {pfirst} AS "Main guest - first name",
       m.CONFIRMATION_NO AS "Confirmation",
       TRUNC(m.BEGIN_DATE) AS "Arrival",
       TRUNC(m.END_DATE) AS "Departure",
       m.RESV_STATUS AS "Status",
       dn.RATE_CODE AS "Rate code",
       e.MARKET_CODE AS "Market",
       {vip} AS "VIP"
FROM {S}.RESERVATION_NAME n
JOIN {S}.RESERVATION_NAME m ON m.RESORT = n.RESORT AND m.RESV_NAME_ID = n.PARENT_RESV_NAME_ID
JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = m.RESORT AND dn.RESV_NAME_ID = m.RESV_NAME_ID
 AND TRUNC(dn.RESERVATION_DATE) = GREATEST(TRUNC(m.BEGIN_DATE), LEAST(TRUNC(
{date_line}
), TRUNC(m.END_DATE) - 1))
JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
{gjoin}
{pgjoin}
WHERE n.RESORT = {PROP}
  AND n.NAME_USAGE_TYPE = 'AG'
  AND m.RESV_STATUS IN ('RESERVED', 'CHECKED IN', 'DUE OUT', 'CHECKED OUT')
  AND n.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW')
  AND TRUNC(m.BEGIN_DATE) <= TRUNC(
{date_line}
) AND TRUNC(m.END_DATE) > TRUNC(
{date_line}
)
ORDER BY 1, 2"""


def user_accounts_sql(p: Probe) -> str:
    """OPERA logins with their account status (view from DBA script 03k) and their activity at this property in the
    last 90 days (OPERA's own activity logs). Flags leavers' logins that are still active, and inactive or locked
    logins that were still used. OPERA's user list is chain-wide, so only users tied to this property are listed."""
    u = p.cols.get("V_ANALYTICS_USERS", {})
    col = lambda c, typ="DATE": f"u.{c}" if c in u else f"CAST(NULL AS {typ})"  # noqa: E731
    status = ("CASE"
              + (" WHEN u.INACTIVE_DATE IS NOT NULL AND u.INACTIVE_DATE <= SYSDATE THEN 'Inactive'" if "INACTIVE_DATE" in u else "")
              + (" WHEN SYSDATE BETWEEN u.INACTIVE_FROM AND NVL(u.INACTIVE_TO, SYSDATE) THEN 'Inactive (period)'"
                 if "INACTIVE_FROM" in u else "")
              + (" WHEN u.ACCOUNT_LOCKED_OUT_YN = 'Y' THEN 'Locked'" if "ACCOUNT_LOCKED_OUT_YN" in u else "")
              + (" WHEN u.EXPIRES_ON IS NOT NULL AND u.EXPIRES_ON < SYSDATE THEN 'Expired'" if "EXPIRES_ON" in u else "")
              + (" WHEN u.DISABLED_UNTIL > SYSDATE THEN 'Disabled'" if "DISABLED_UNTIL" in u else "")
              + " ELSE 'Active' END")
    fin = "FIN$_TRAN_ACTION" in p.cols
    fin_join = (f"""LEFT JOIN (SELECT INSERT_USER AS app_uid, COUNT(*) AS n, MAX(INSERT_DATE) AS last_at
           FROM {S}.FIN$_TRAN_ACTION WHERE RESORT = {PROP} AND BUSINESS_DATE >= TRUNC(SYSDATE) - 90
           GROUP BY INSERT_USER) f ON f.app_uid = u.APP_USER_ID""" if fin else "")
    fin_n, fin_last = ("NVL(f.n, 0)", "f.last_at") if fin else ("0", "CAST(NULL AS DATE)")
    tied = " OR ".join([f"u.{c} = {PROP}" for c in ("DEFAULT_RESORT", "LAST_LOGGED_RESORT") if c in u]
                       + ["r.n IS NOT NULL"] + (["f.n IS NOT NULL"] if fin else []))
    return f"""SELECT * FROM (
SELECT u.APP_USER AS "Login",
       {status} AS "Status",
       {col("DEFAULT_RESORT", "VARCHAR2(20)")} AS "Default property",
       {col("LAST_LOGGED_RESORT", "VARCHAR2(20)")} AS "Last logged-in property",
       {col("INACTIVE_DATE")} AS "Inactive from",
       {col("EXPIRES_ON")} AS "Expires on",
       NVL(r.n, 0) AS "Reservation changes (90 days)",
       {fin_n} AS "Financial entries (90 days)",
       GREATEST(NVL(r.last_at, DATE '1900-01-01'), NVL({fin_last}, DATE '1900-01-01')) AS last_raw
FROM {S}.V_ANALYTICS_USERS u
LEFT JOIN (SELECT INSERT_USER AS app_uid, COUNT(*) AS n, MAX(INSERT_DATE) AS last_at
           FROM {S}.RESERVATION_ACTION WHERE RESORT = {PROP} AND BUSINESS_DATE >= TRUNC(SYSDATE) - 90
           GROUP BY INSERT_USER) r ON r.app_uid = u.APP_USER_ID
{fin_join}
WHERE {tied}
) x
ORDER BY CASE WHEN x."Status" <> 'Active' AND x."Reservation changes (90 days)" + x."Financial entries (90 days)" > 0 THEN 0
              WHEN x."Status" = 'Active' AND x."Reservation changes (90 days)" + x."Financial entries (90 days)" = 0 THEN 1
              ELSE 2 END, 1"""


def logins_now_sql(p: Probe) -> str:
    """v9.1: OPERA's current-login table (V_ANALYTICS_LOGINS, DBA kit 02): each login's last log-in here, on which
    workstation, and the other workstations the same login is open on at the same time."""
    ujoin, uname = _user(p, "l.APP_USER_ID")
    return f"""SELECT {uname} AS "Login",
       l.STATION_ID AS "Workstation",
       l.LAST_LOGGED_TIME AS "Last log-in",
       l.LAST_LOGGED_RESORT AS "Property",
       l.LOGGED_TERMINALS AS "Also open on",
       CASE WHEN TRIM(l.LOGGED_TERMINALS) IS NOT NULL THEN 'Same login on several workstations' END AS "Check"
FROM {S}.V_ANALYTICS_LOGINS l
{ujoin}
WHERE NVL(l.LAST_LOGGED_RESORT, {PROP}) = {PROP}
ORDER BY CASE WHEN TRIM(l.LOGGED_TERMINALS) IS NOT NULL THEN 0 ELSE 1 END, l.LAST_LOGGED_TIME DESC"""


def logins_per_station_sql(p: Probe) -> str:
    """v9.1: logins per workstation (last 90 days of OPERA's current-login table)."""
    return f"""SELECT l.STATION_ID AS "Workstation",
       COUNT(DISTINCT l.APP_USER_ID) AS "Logins used",
       MAX(l.LAST_LOGGED_TIME) AS "Last log-in"
FROM {S}.V_ANALYTICS_LOGINS l
WHERE NVL(l.LAST_LOGGED_RESORT, {PROP}) = {PROP} AND l.LAST_LOGGED_TIME >= SYSDATE - 90
GROUP BY l.STATION_ID
ORDER BY 2 DESC"""


def user_accounts_view(p: Probe) -> str:
    """The same list with the last activity date and a plain-English check."""
    inner = user_accounts_sql(p).rsplit("ORDER BY", 1)[0]
    return f"""SELECT y."Login", y."Status", y."Default property", y."Last logged-in property", y."Inactive from", y."Expires on",
       y."Reservation changes (90 days)", y."Financial entries (90 days)",
       CASE WHEN y.last_raw > DATE '1900-01-01' THEN y.last_raw END AS "Last activity here",
       CASE WHEN y."Status" <> 'Active' AND y."Reservation changes (90 days)" + y."Financial entries (90 days)" > 0
                 THEN 'Not active in OPERA but used in the last 90 days'
            WHEN y."Status" = 'Active' AND y."Reservation changes (90 days)" + y."Financial entries (90 days)" = 0
                 THEN 'Active but not used here for 90 days - leaver or spare login?' END AS "Check"
FROM (
{inner}
) y
ORDER BY CASE WHEN y."Status" <> 'Active' AND y."Reservation changes (90 days)" + y."Financial entries (90 days)" > 0 THEN 0
              WHEN y."Status" = 'Active' AND y."Reservation changes (90 days)" + y."Financial entries (90 days)" = 0 THEN 1
              ELSE 2 END, 1"""


BDAY_START, BDAY_END = "/*BDAY_SRC*/", "/*BDAY_SRC_END*/"


def birthday_source(p) -> str:
    """Where birthdays come from, as an Oracle row source (NAME_ID, BIRTH_MMDD, SUSPECT 'Y'/'N'):
      * OPERA's own column through the DBA view V_ANALYTICS_BIRTHDAYS (03j), when readable, and/or
      * the list loaded from OPERA's Birthday report file (load_birthdays.py), carried inside the SQL because Metabase
        cannot join OPERA to the warehouse. Fixed-width records NAME_ID(10) MMDD(4) suspect(1), 260 per string.
    Between the BDAY_SRC markers so load_birthdays.py can swap in a new list without rebuilding the report.
    p may be True/False instead of a Probe: whether the view is readable (load_birthdays refreshes the card that way)."""
    parts = []
    use_view = p if isinstance(p, bool) else p.has("V_ANALYTICS_BIRTHDAYS", "NAME_ID")
    if use_view:
        parts.append(f"SELECT v.NAME_ID, v.BIRTH_MMDD, 'N' AS SUSPECT FROM {S}.V_ANALYTICS_BIRTHDAYS v")
    try:
        import load_birthdays
        rows = load_birthdays.source_rows()
    except Exception:  # noqa: BLE001
        rows = []
    if rows:
        rec = [f"{int(n):010d}{m}{'Y' if s else 'N'}" for n, m, s in rows]
        chunks = ["".join(rec[i:i + 260]) for i in range(0, len(rec), 260)]
        strings = "\n  UNION ALL ".join(f"SELECT '{c}' AS s FROM dual" for c in chunks)
        up = (f"SELECT TO_NUMBER(SUBSTR(f.s, (l.n - 1) * 15 + 1, 10)) AS NAME_ID, "
              f"SUBSTR(f.s, (l.n - 1) * 15 + 11, 4) AS BIRTH_MMDD, SUBSTR(f.s, (l.n - 1) * 15 + 15, 1) AS SUSPECT\n"
              f"FROM ({strings}) f\nJOIN (SELECT LEVEL AS n FROM dual CONNECT BY LEVEL <= 260) l ON l.n <= LENGTH(f.s) / 15")
        if parts:   # OPERA's own date wins; the file fills the gaps
            up = f"SELECT * FROM ({up}) u WHERE NOT EXISTS (SELECT 1 FROM {S}.V_ANALYTICS_BIRTHDAYS v2 WHERE v2.NAME_ID = u.NAME_ID)"
        parts.append(up)
    if not parts:
        parts.append("SELECT CAST(NULL AS NUMBER) AS NAME_ID, CAST(NULL AS VARCHAR2(4)) AS BIRTH_MMDD, 'N' AS SUSPECT "
                     "FROM dual WHERE 1 = 0")
    return BDAY_START + "(\n" + "\nUNION ALL\n".join(parts) + "\n)" + BDAY_END


def birthdays_available(p) -> bool:
    """The Birthdays report can be built: the DBA view is readable or a birthday file has been loaded."""
    if p.has("V_ANALYTICS_BIRTHDAYS", "NAME_ID"):
        return True
    try:
        import load_birthdays
        return load_birthdays.status()[0] > 0
    except Exception:  # noqa: BLE001
        return False


def birthdays_sql(p: Probe, from_line: str, to_line: str) -> str:
    """In-house and arriving guests whose birthday (day and month only) falls during their stay in the period.
    Needs V_ANALYTICS_BIRTHDAYS (optional DBA script 03j) or a loaded OPERA Birthday report file (load_birthdays.py)."""
    last, first, vip, gjoin, _a, _b, _n = _resv_common(p)
    # birthday in the year of the period start and of the period end (covers New Year); 29 Feb shown on 28 Feb
    bday = lambda d: (f"TO_DATE(TO_CHAR({d}, 'YYYY') || CASE WHEN b.BIRTH_MMDD = '0229' THEN '0228' "  # noqa: E731
                      f"ELSE b.BIRTH_MMDD END, 'YYYYMMDD')")
    return f"""SELECT * FROM (
SELECT CASE WHEN {bday("q.d_from")} BETWEEN GREATEST(q.d_from, TRUNC(n.BEGIN_DATE)) AND LEAST(q.d_to, TRUNC(n.END_DATE))
            THEN {bday("q.d_from")} ELSE {bday("q.d_to")} END AS "Birthday",
       {last} AS "Last name",
       {first} AS "First name",
       e.ROOM AS "Room",
       n.RESV_STATUS AS "Status",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       {vip} AS "VIP",
       (SELECT COUNT(*) FROM {S}.RESERVATION_NAME h
         WHERE h.NAME_ID = n.NAME_ID AND h.RESV_STATUS = 'CHECKED OUT') AS "Previous stays",
       dn.ADULTS AS "Adults",
       n.CONFIRMATION_NO AS "Confirmation",
       CASE WHEN b.SUSPECT = 'Y' THEN 'Possible placeholder date' END AS "Check"
FROM {S}.RESERVATION_NAME n
CROSS JOIN (SELECT TRUNC(
{from_line}
) AS d_from, TRUNC(
{to_line}
) AS d_to FROM dual) q
JOIN {birthday_source(p)} b ON b.NAME_ID = n.NAME_ID
JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID
 AND TRUNC(dn.RESERVATION_DATE) = GREATEST(TRUNC(n.BEGIN_DATE), LEAST(q.d_from, TRUNC(n.END_DATE) - 1))
JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
{gjoin}
WHERE n.RESORT = {PROP}
  AND n.RESV_STATUS IN ('CHECKED IN', 'DUE OUT', 'RESERVED')
  AND {_arr_col(p)} >= TRUNC(
{from_line}
  ) - 365
  AND {_arr_col(p)} < TRUNC(
{to_line}
  ) + 1
  AND TRUNC(n.BEGIN_DATE) <= q.d_to AND TRUNC(n.END_DATE) >= q.d_from
  AND (   {bday("q.d_from")} BETWEEN GREATEST(q.d_from, TRUNC(n.BEGIN_DATE)) AND LEAST(q.d_to, TRUNC(n.END_DATE))
       OR {bday("q.d_to")} BETWEEN GREATEST(q.d_from, TRUNC(n.BEGIN_DATE)) AND LEAST(q.d_to, TRUNC(n.END_DATE)))
) ORDER BY 1, 2"""


def top_repeat_sql(p: Probe, status_line: str = "'ACTIVE OR BOOKED'", month_line: str = "'ALL'",
                   min_line: str = "'2'") -> str:
    """Guests with the most stays (checked out, all time). 8.x filters (each line alone on its line):
    status 'ACTIVE OR BOOKED' (stayed in the last 2 years or booked) | 'LAPSED (2+ YEARS)' (not seen for 2 years and not
    booked - the win-back list) | 'ALL'; usual month 'ALL' | 'JANUARY'...; minimum stays '2' | '3' | '5' | '10'.
    Counts first on profile numbers only (fast), keeps the 1,000 largest, drops posting / interface accounts (profiles
    whose reservations sit in PSEUDO rooms - MICROS payment masters, day passes, admin calls...), then shows 300."""
    last, first, vip, gjoin, _a, _b, _n = _resv_common(p)
    pseudo = (f"""
  AND NOT EXISTS (SELECT 1 FROM {S}.RESERVATION_DAILY_ELEMENT_NAME pdn
                  JOIN {S}.RESERVATION_DAILY_ELEMENTS pe ON pe.RESORT = pdn.RESORT
                       AND pe.RESV_DAILY_EL_SEQ = pdn.RESV_DAILY_EL_SEQ AND pe.RESERVATION_DATE = pdn.RESERVATION_DATE
                  JOIN {S}.RESORT_ROOM_CATEGORY prc ON prc.RESORT = pe.RESORT AND prc.ROOM_CATEGORY = pe.ROOM_CATEGORY
                  WHERE pdn.RESORT = n.RESORT AND pdn.RESV_NAME_ID = n.RESV_NAME_ID AND NVL(prc.PSEUDO_YN, 'N') = 'Y')"""
              if p.has("RESORT_ROOM_CATEGORY", "PSEUDO_YN") else "")
    return f"""SELECT * FROM (
SELECT {last} AS "Last name",
       {first} AS "First name",
       {vip} AS "VIP",
       t.STAYS AS "Stays",
       t.NIGHTS AS "Nights",
       INITCAP(DECODE(t.USUAL_MONTH, 1, 'JANUARY', 2, 'FEBRUARY', 3, 'MARCH', 4, 'APRIL', 5, 'MAY', 6, 'JUNE', 7, 'JULY',
              8, 'AUGUST', 9, 'SEPTEMBER', 10, 'OCTOBER', 11, 'NOVEMBER', 12, 'DECEMBER')) AS "Usual month",
       t.LAST_DEP AS "Last departure",
       t.NEXT_STAY AS "Current or next stay"
FROM (
  SELECT * FROM (
    SELECT r.NAME_ID,
           MAX(r.RESV_NAME_ID) AS RID,
           SUM(CASE WHEN r.RESV_STATUS = 'CHECKED OUT' THEN 1 ELSE 0 END) AS STAYS,
           SUM(CASE WHEN r.RESV_STATUS = 'CHECKED OUT' THEN TRUNC(r.END_DATE) - TRUNC(r.BEGIN_DATE) ELSE 0 END) AS NIGHTS,
           MAX(CASE WHEN r.RESV_STATUS = 'CHECKED OUT' THEN TRUNC(r.END_DATE) END) AS LAST_DEP,
           MIN(CASE WHEN r.RESV_STATUS IN ('RESERVED', 'CHECKED IN', 'DUE OUT') THEN TRUNC(r.BEGIN_DATE) END) AS NEXT_STAY,
           STATS_MODE(CASE WHEN r.RESV_STATUS = 'CHECKED OUT' THEN EXTRACT(MONTH FROM r.BEGIN_DATE) END) AS USUAL_MONTH
    FROM {S}.RESERVATION_NAME r
    WHERE r.RESORT = {PROP}
      AND r.RESV_STATUS IN ('CHECKED OUT', 'CHECKED IN', 'DUE OUT', 'RESERVED')
      AND r.NAME_ID IS NOT NULL
      AND TRUNC(r.END_DATE) > TRUNC(r.BEGIN_DATE)
    GROUP BY r.NAME_ID
    HAVING SUM(CASE WHEN r.RESV_STATUS = 'CHECKED OUT' THEN 1 ELSE 0 END) >= TO_NUMBER(
{min_line}
       )
       AND CASE UPPER(
{status_line}
       ) WHEN 'ALL' THEN 1
         WHEN 'LAPSED (2+ YEARS)' THEN CASE WHEN MAX(CASE WHEN r.RESV_STATUS = 'CHECKED OUT' THEN TRUNC(r.END_DATE) END)
                                                < ADD_MONTHS(TRUNC(SYSDATE), -24)
                                             AND MIN(CASE WHEN r.RESV_STATUS IN ('RESERVED', 'CHECKED IN', 'DUE OUT')
                                                          THEN 1 END) IS NULL THEN 1 END
         ELSE CASE WHEN MAX(TRUNC(r.END_DATE)) >= ADD_MONTHS(TRUNC(SYSDATE), -24) THEN 1 END END = 1
       AND (UPPER(
{month_line}
       ) = 'ALL' OR DECODE(STATS_MODE(CASE WHEN r.RESV_STATUS = 'CHECKED OUT' THEN EXTRACT(MONTH FROM r.BEGIN_DATE) END),
              1, 'JANUARY', 2, 'FEBRUARY', 3, 'MARCH', 4, 'APRIL', 5, 'MAY', 6, 'JUNE', 7, 'JULY', 8, 'AUGUST',
              9, 'SEPTEMBER', 10, 'OCTOBER', 11, 'NOVEMBER', 12, 'DECEMBER') = UPPER(
{month_line}
       ))
    ORDER BY 3 DESC, 4 DESC
  ) WHERE ROWNUM <= 1000
) t
JOIN {S}.RESERVATION_NAME n ON n.RESORT = {PROP} AND n.RESV_NAME_ID = t.RID
{gjoin}
WHERE 1 = 1{pseudo}
ORDER BY t.STAYS DESC, "Last name", "First name"
) WHERE ROWNUM <= 300"""



# rate codes that are not full-rate direct business: military and travel-agent rate codes (code or description).
# DIRECT_REPEAT_EXCLUDE_RATES (.env, a regular expression) replaces it, e.g. MILITARY|GOV|STAFF|(^|[^A-Z0-9])TA([^A-Z0-9]|$)
DIRECT_EXCLUDE_DEFAULT = "MILITARY|(^|[^A-Z0-9])TA([^A-Z0-9]|$)"


def direct_repeat_rule() -> str:
    """The rule printed with the report, in words."""
    pat = os.getenv("DIRECT_REPEAT_EXCLUDE_RATES") or DIRECT_EXCLUDE_DEFAULT
    words = "MILITARY or a TA code (e.g. ...-TA)" if pat == DIRECT_EXCLUDE_DEFAULT else f"matching {pat}"
    return ("Counts only direct, full-rate stays. A stay is left out when any night was complimentary or house use, had "
            "a discount, had a travel agent profile, or used a rate code whose code or description says " + words + ". "
            "Vouchers do not disqualify a stay. Online travel sites count as direct (they book at full rates). Other "
            "stays of the same guest still count.")


def direct_repeat_sql(p: Probe, status_line: str = "'ACTIVE OR BOOKED'", month_line: str = "'ALL'",
                      min_line: str = "'2'") -> str:
    """Repeat guests counting direct, full-rate stays only (see direct_repeat_rule). Same filters as Top Repeat Guests.
    v9.2 speed: each big table is read once with simple tests, only for the candidates' reservations (hash joins):
    the excluded rate codes come from the short RATE_HEADER list (no pattern test per night); posting / interface
    accounts are dropped on the final list only, as in Top Repeat Guests."""
    last, first, vip, gjoin, _a, _b, _n = _resv_common(p)
    pat = _q((os.getenv("DIRECT_REPEAT_EXCLUDE_RATES") or DIRECT_EXCLUDE_DEFAULT).upper())
    rh = p.has("RATE_HEADER", "RATE_CODE")
    rate_list = (f"SELECT rh.RATE_CODE FROM {S}.RATE_HEADER rh WHERE rh.RESORT = {PROP} AND REGEXP_LIKE(UPPER(rh.RATE_CODE"
                 + (" || ' ' || NVL(rh.DESCRIPTION, ' ')" if p.has("RATE_HEADER", "DESCRIPTION") else "") + f"), {pat})")
    dn_rules = []
    if p.has("RESERVATION_DAILY_ELEMENT_NAME", "TRAVEL_AGENT_ID"):
        dn_rules.append("dn.TRAVEL_AGENT_ID IS NOT NULL")
    if p.has("RESERVATION_DAILY_ELEMENT_NAME", "DISCOUNT_AMT"):
        dn_rules.append("dn.DISCOUNT_AMT <> 0")
    if p.has("RESERVATION_DAILY_ELEMENT_NAME", "DISCOUNT_PRCNT"):
        dn_rules.append("dn.DISCOUNT_PRCNT <> 0")
    dn_rules.append("dn.RATE_CODE IN (SELECT br.RATE_CODE FROM br)" if rh else f"REGEXP_LIKE(UPPER(dn.RATE_CODE), {pat})")
    resv_ta = p.has("RESERVATION_NAME", "TRAVEL_AGENT_ID")
    stat = (f"""
    UNION
    SELECT sd.RESV_NAME_ID FROM {S}.RESERVATION_STAT_DAILY sd JOIN st ON st.RESV_NAME_ID = sd.RESV_NAME_ID
    WHERE sd.RESORT = {PROP} AND (sd.COMPLIMENTARY_YN = 'Y' OR sd.HOUSE_USE_YN = 'Y')"""
            if p.has("RESERVATION_STAT_DAILY", "COMPLIMENTARY_YN") else "")
    pseudo = (f"""
  AND NOT EXISTS (SELECT 1 FROM {S}.RESERVATION_DAILY_ELEMENT_NAME pdn
                  JOIN {S}.RESERVATION_DAILY_ELEMENTS pe ON pe.RESORT = pdn.RESORT
                       AND pe.RESV_DAILY_EL_SEQ = pdn.RESV_DAILY_EL_SEQ AND pe.RESERVATION_DATE = pdn.RESERVATION_DATE
                  JOIN {S}.RESORT_ROOM_CATEGORY prc ON prc.RESORT = pe.RESORT AND prc.ROOM_CATEGORY = pe.ROOM_CATEGORY
                  WHERE pdn.RESORT = n.RESORT AND pdn.RESV_NAME_ID = n.RESV_NAME_ID AND NVL(prc.PSEUDO_YN, 'N') = 'Y')"""
              if p.has("RESORT_ROOM_CATEGORY", "PSEUDO_YN") else "")
    return f"""WITH cand AS (
    SELECT /*+ MATERIALIZE */ c.NAME_ID FROM {S}.RESERVATION_NAME c
    WHERE c.RESORT = {PROP} AND c.RESV_STATUS IN ('CHECKED OUT', 'CHECKED IN', 'DUE OUT', 'RESERVED') AND c.NAME_ID IS NOT NULL
    GROUP BY c.NAME_ID
    HAVING SUM(CASE WHEN c.RESV_STATUS = 'CHECKED OUT' THEN 1 ELSE 0 END) >= TO_NUMBER(
{min_line}
    )
       AND CASE UPPER(
{status_line}
       ) WHEN 'ALL' THEN 1                       -- v9.2.1: the status filter first, before any nightly record is read
         WHEN 'LAPSED (2+ YEARS)' THEN CASE WHEN MAX(c.END_DATE) < ADD_MONTHS(TRUNC(SYSDATE), -24) THEN 1 END
         ELSE CASE WHEN MAX(c.END_DATE) >= ADD_MONTHS(TRUNC(SYSDATE), -24) THEN 1 END END = 1
),
st AS (
    SELECT /*+ MATERIALIZE */ r.NAME_ID, r.RESV_NAME_ID, r.RESV_STATUS, TRUNC(r.BEGIN_DATE) AS ARR, TRUNC(r.END_DATE) AS DEP,
           {"CASE WHEN r.TRAVEL_AGENT_ID IS NOT NULL THEN 1 ELSE 0 END" if resv_ta else "0"} AS TA
    FROM {S}.RESERVATION_NAME r JOIN cand ON cand.NAME_ID = r.NAME_ID
    WHERE r.RESORT = {PROP}
      AND r.RESV_STATUS IN ('CHECKED OUT', 'CHECKED IN', 'DUE OUT', 'RESERVED')
      AND TRUNC(r.END_DATE) > TRUNC(r.BEGIN_DATE)
),{f"""
br AS (
    SELECT /*+ MATERIALIZE */ RATE_CODE FROM ({rate_list})
),""" if rh else ""}
bad AS (
    SELECT dn.RESV_NAME_ID FROM {S}.RESERVATION_DAILY_ELEMENT_NAME dn JOIN st ON st.RESV_NAME_ID = dn.RESV_NAME_ID
    WHERE dn.RESORT = {PROP} AND ({" OR ".join(dn_rules)}){stat}
),
t AS (
  SELECT * FROM (
    SELECT st.NAME_ID,
           MAX(st.RESV_NAME_ID) AS RID,
           SUM(CASE WHEN st.RESV_STATUS = 'CHECKED OUT' THEN 1 ELSE 0 END) AS ALL_STAYS,
           SUM(CASE WHEN st.RESV_STATUS = 'CHECKED OUT' AND b.RESV_NAME_ID IS NULL AND st.TA = 0 THEN 1 ELSE 0 END) AS STAYS,
           SUM(CASE WHEN st.RESV_STATUS = 'CHECKED OUT' AND b.RESV_NAME_ID IS NULL AND st.TA = 0
                    THEN st.DEP - st.ARR ELSE 0 END) AS NIGHTS,
           MAX(CASE WHEN st.RESV_STATUS = 'CHECKED OUT' AND b.RESV_NAME_ID IS NULL AND st.TA = 0 THEN st.DEP END) AS LAST_DEP,
           MIN(CASE WHEN st.RESV_STATUS IN ('RESERVED', 'CHECKED IN', 'DUE OUT') THEN st.ARR END) AS NEXT_STAY,
           MAX(CASE WHEN st.RESV_STATUS IN ('RESERVED', 'CHECKED IN', 'DUE OUT') AND b.RESV_NAME_ID IS NULL AND st.TA = 0
                    THEN 'Yes' END) AS NEXT_DIRECT,
           STATS_MODE(CASE WHEN st.RESV_STATUS = 'CHECKED OUT' AND b.RESV_NAME_ID IS NULL AND st.TA = 0
                           THEN EXTRACT(MONTH FROM st.ARR) END) AS USUAL_MONTH,
           MAX(CASE WHEN st.RESV_STATUS = 'CHECKED OUT' THEN st.DEP END) AS ANY_LAST_DEP,
           MAX(st.DEP) AS LAST_ANY
    FROM st
    LEFT JOIN (SELECT DISTINCT RESV_NAME_ID FROM bad) b ON b.RESV_NAME_ID = st.RESV_NAME_ID
    GROUP BY st.NAME_ID
  ) g
  WHERE g.STAYS >= TO_NUMBER(
{min_line}
       )
    AND CASE UPPER(
{status_line}
       ) WHEN 'ALL' THEN 1
         WHEN 'LAPSED (2+ YEARS)' THEN CASE WHEN g.ANY_LAST_DEP < ADD_MONTHS(TRUNC(SYSDATE), -24) AND g.NEXT_STAY IS NULL
                                             THEN 1 END
         ELSE CASE WHEN g.LAST_ANY >= ADD_MONTHS(TRUNC(SYSDATE), -24) THEN 1 END END = 1
    AND (UPPER(
{month_line}
       ) = 'ALL' OR DECODE(g.USUAL_MONTH, 1, 'JANUARY', 2, 'FEBRUARY', 3, 'MARCH', 4, 'APRIL', 5, 'MAY', 6, 'JUNE',
              7, 'JULY', 8, 'AUGUST', 9, 'SEPTEMBER', 10, 'OCTOBER', 11, 'NOVEMBER', 12, 'DECEMBER') = UPPER(
{month_line}
       ))
)
SELECT * FROM (
SELECT {last} AS "Last name",
       {first} AS "First name",
       {vip} AS "VIP",
       t.STAYS AS "Direct stays",
       t.NIGHTS AS "Direct nights",
       t.ALL_STAYS AS "All stays",
       INITCAP(DECODE(t.USUAL_MONTH, 1, 'JANUARY', 2, 'FEBRUARY', 3, 'MARCH', 4, 'APRIL', 5, 'MAY', 6, 'JUNE', 7, 'JULY',
              8, 'AUGUST', 9, 'SEPTEMBER', 10, 'OCTOBER', 11, 'NOVEMBER', 12, 'DECEMBER')) AS "Usual month",
       t.LAST_DEP AS "Last direct departure",
       t.NEXT_STAY AS "Current or next stay",
       NVL(t.NEXT_DIRECT, CASE WHEN t.NEXT_STAY IS NOT NULL THEN 'No' END) AS "Next stay direct"
FROM t
JOIN {S}.RESERVATION_NAME n ON n.RESORT = {PROP} AND n.RESV_NAME_ID = t.RID
{gjoin}
WHERE 1 = 1{pseudo}
ORDER BY t.STAYS DESC, "Last name", "First name"
) WHERE ROWNUM <= 300"""


def dup_profiles_cte(p: Probe) -> str:
    """OPERA guest profiles that look like the same person: same surname and first name (first word), and the
    same birthday (day and month) when OPERA has one. Only profiles with a stay or booking at this resort."""
    bd = birthdays_available(p)
    return f"""WITH x AS (
  SELECT r.NAME_ID,
         SUM(CASE WHEN r.RESV_STATUS = 'CHECKED OUT' THEN 1 ELSE 0 END) AS STAYS,
         MAX(CASE WHEN r.RESV_STATUS = 'CHECKED OUT' THEN TRUNC(r.END_DATE) END) AS LAST_DEP,
         MIN(CASE WHEN r.RESV_STATUS IN ('RESERVED', 'CHECKED IN', 'DUE OUT') THEN TRUNC(r.BEGIN_DATE) END) AS NEXT_STAY
  FROM {S}.RESERVATION_NAME r
  WHERE r.RESORT = {PROP} AND r.NAME_ID IS NOT NULL
    AND r.RESV_STATUS IN ('CHECKED OUT', 'CHECKED IN', 'DUE OUT', 'RESERVED')
  GROUP BY r.NAME_ID),
g AS (
  SELECT x.*, gu.LAST, gu.FIRST, UPPER(TRIM(gu.LAST)) AS LN, REGEXP_SUBSTR(UPPER(gu.FIRST), '[A-Z]+') AS FN,
         {"b.BIRTH_MMDD" if bd else "CAST(NULL AS VARCHAR2(4))"} AS BD
  FROM x JOIN {S}.V_ANALYTICS_GUEST gu ON gu.NAME_ID = x.NAME_ID
  {f"LEFT JOIN {birthday_source(p)} b ON b.NAME_ID = x.NAME_ID" if bd else ""}
  WHERE TRIM(gu.LAST) IS NOT NULL AND REGEXP_SUBSTR(UPPER(gu.FIRST), '[A-Z]+') IS NOT NULL),
d AS (
  SELECT LN, FN, BD, MAX(LAST) AS LAST, MAX(FIRST) AS FIRST, COUNT(*) AS PROFILES, SUM(STAYS) AS STAYS,
         MAX(LAST_DEP) AS LAST_DEP, MIN(NEXT_STAY) AS NEXT_STAY,
         LISTAGG(TO_CHAR(NAME_ID), ', ') WITHIN GROUP (ORDER BY NAME_ID) AS IDS
  FROM g GROUP BY LN, FN, BD HAVING COUNT(*) BETWEEN 2 AND 40)"""


def dup_profiles_sql(p: Probe, match_line: str) -> str:
    return dup_profiles_cte(p) + f"""
SELECT * FROM (
SELECT d.LAST AS "Last name", d.FIRST AS "First name",
       CASE WHEN d.BD IS NOT NULL THEN 'Name and birthday' ELSE 'Name only' END AS "Matched on",
       d.PROFILES AS "Profiles", d.STAYS AS "Stays", d.LAST_DEP AS "Last departure", d.NEXT_STAY AS "Next stay",
       d.IDS AS "OPERA profile numbers"
FROM d
WHERE CASE UPPER(
{match_line}
      ) WHEN 'ALL' THEN 1 WHEN 'NAME ONLY' THEN CASE WHEN d.BD IS NULL THEN 1 END
        ELSE CASE WHEN d.BD IS NOT NULL THEN 1 END END = 1
ORDER BY d.STAYS DESC, d.PROFILES DESC
) WHERE ROWNUM <= 500"""


def dup_profiles_summary_sql(p: Probe) -> str:
    return dup_profiles_cte(p) + """
SELECT CASE WHEN d.BD IS NOT NULL THEN 'Name and birthday' ELSE 'Name only' END AS "Matched on",
       COUNT(*) AS "People with more than one profile", SUM(d.PROFILES - 1) AS "Extra profiles",
       SUM(d.STAYS) AS "Stays on those profiles"
FROM d GROUP BY CASE WHEN d.BD IS NOT NULL THEN 'Name and birthday' ELSE 'Name only' END
ORDER BY 1"""


# ------------------------------------------------------------------ 8.x
def _pseudo_parts(p: Probe, e_alias="e"):
    if p.has("RESORT_ROOM_CATEGORY", "PSEUDO_YN"):
        return (f"LEFT JOIN {S}.RESORT_ROOM_CATEGORY rc ON rc.RESORT = {e_alias}.RESORT AND rc.ROOM_CATEGORY = {e_alias}.ROOM_CATEGORY",
                "AND NVL(rc.PSEUDO_YN, 'N') <> 'Y'")
    return "", ""


def _arr_col(p: "Probe", alias: str = "n") -> str:
    """OPERA's indexed arrival-date column (TRUNC_BEGIN_DATE) when it exists: filtering on it is fast."""
    return f"{alias}.TRUNC_BEGIN_DATE" if "TRUNC_BEGIN_DATE" in p.cols.get("RESERVATION_NAME", {}) else f"{alias}.BEGIN_DATE"


def _inhouse_window(p: "Probe", alias: str = "n") -> str:
    """Guests in house arrived on or before today and at most a year ago - lets OPERA use its arrival-date index
    instead of reading every reservation ever made."""
    c = _arr_col(p, alias)
    return f"AND {c} >= TRUNC({BUSINESS_DATE}) - 365 AND {c} < TRUNC({BUSINESS_DATE}) + 1"


def _tonight():
    """Tonight's night record for an in-house guest (yesterday's for one leaving today). Compared with the raw
    RESERVATION_DATE column (no TRUNC on it) so OPERA can use its index."""
    return f"GREATEST(TRUNC(n.BEGIN_DATE), LEAST(TRUNC({BUSINESS_DATE}), TRUNC(n.END_DATE) - 1))"


def groups_inhouse_sql(p: Probe) -> str:
    """Groups in house right now: rooms, adults, children, named accompanying guests, arriving / departing today.
    Counts on reservation ids first, block names last (fast)."""
    rcj, pseudo = _pseudo_parts(p)
    return f"""SELECT h.ALLOTMENT_CODE AS "Block code",
       h.DESCRIPTION AS "Block name",
       x.FIRST_ARR AS "First arrival",
       x.LAST_DEP AS "Last departure",
       x.ROOMS AS "Rooms",
       x.ADULTS AS "Adults",
       x.CHILDREN AS "Children",
       x.ADULTS + x.CHILDREN AS "Guests",
       x.AG AS "Named accompanying guests",
       x.ARR_TODAY AS "Rooms arrived today",
       x.DEP_TODAY AS "Rooms departing today"
FROM (
  SELECT r.BID, MIN(r.ARR) AS FIRST_ARR, MAX(r.DEP) AS LAST_DEP, COUNT(DISTINCT r.ROOM) AS ROOMS,
         SUM(r.AD) AS ADULTS, SUM(r.CH) AS CHILDREN, SUM(r.AG) AS AG,
         COUNT(DISTINCT CASE WHEN r.ARR = TRUNC({BUSINESS_DATE}) THEN r.ROOM END) AS ARR_TODAY,
         COUNT(DISTINCT CASE WHEN r.DEP = TRUNC({BUSINESS_DATE}) THEN r.ROOM END) AS DEP_TODAY
  FROM (
    SELECT e.ALLOTMENT_HEADER_ID AS BID, e.ROOM, TRUNC(n.BEGIN_DATE) AS ARR, TRUNC(n.END_DATE) AS DEP,
           NVL(dn.ADULTS, 0) AS AD, NVL(dn.CHILDREN, 0) AS CH, NVL(agc.N, 0) AS AG
    FROM {S}.RESERVATION_NAME n
    LEFT JOIN (SELECT PARENT_RESV_NAME_ID AS PID, COUNT(*) AS N FROM {S}.RESERVATION_NAME x0
               WHERE RESORT = {PROP} AND NAME_USAGE_TYPE = 'AG' AND RESV_STATUS IN ('CHECKED IN', 'DUE OUT')
                 {_inhouse_window(p, 'x0')}
               GROUP BY PARENT_RESV_NAME_ID) agc ON agc.PID = n.RESV_NAME_ID
    JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
      ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID AND dn.RESERVATION_DATE >= {_tonight()} AND dn.RESERVATION_DATE < {_tonight()} + 1
    JOIN {S}.RESERVATION_DAILY_ELEMENTS e
      ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
    {rcj}
    WHERE n.RESORT = {PROP} AND n.RESV_STATUS IN ('CHECKED IN', 'DUE OUT')
      {_inhouse_window(p)}
      AND e.ALLOTMENT_HEADER_ID IS NOT NULL AND NVL(n.NAME_USAGE_TYPE, '-') <> 'AG'
      {pseudo}) r
  GROUP BY r.BID) x
JOIN {S}.V_ANALYTICS_BLOCKS h ON h.RESORT = {PROP} AND h.ALLOTMENT_HEADER_ID = x.BID
ORDER BY x.ADULTS + x.CHILDREN DESC"""


def groups_inhouse_guests_sql(p: Probe) -> str:
    """Rooms and guests per group in house (names live). Optional {{block}}."""
    last, first, vip, gjoin, _a, _b, _n = _resv_common(p)
    rcj, pseudo = _pseudo_parts(p)
    return f"""SELECT h.ALLOTMENT_CODE AS "Block code",
       e.ROOM AS "Room",
       {last} AS "Last name",
       {first} AS "First name",
       {vip} AS "VIP",
       dn.ADULTS AS "Adults",
       dn.CHILDREN AS "Children",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       n.RESV_STATUS AS "Status"
FROM {S}.RESERVATION_NAME n
JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID AND dn.RESERVATION_DATE >= {_tonight()} AND dn.RESERVATION_DATE < {_tonight()} + 1
JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
JOIN {S}.V_ANALYTICS_BLOCKS h ON h.RESORT = e.RESORT AND h.ALLOTMENT_HEADER_ID = e.ALLOTMENT_HEADER_ID
{rcj}
{gjoin}
WHERE n.RESORT = {PROP} AND n.RESV_STATUS IN ('CHECKED IN', 'DUE OUT')
      {_inhouse_window(p)}
  [[AND UPPER(h.ALLOTMENT_CODE) = UPPER({{{{block}}}})]]
  {pseudo}
ORDER BY 1, 2, 3"""


def integrity_no_room_charge_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Nights a paying guest stayed but no room charge (transaction group 10) was posted for that business date."""
    last, first, _vip, gjoin, _a, _b, _n = _resv_common(p)
    rcj, pseudo = _pseudo_parts(p)
    return f"""SELECT TRUNC(dn.RESERVATION_DATE) AS "Night",
       e.ROOM AS "Room",
       n.CONFIRMATION_NO AS "Confirmation",
       {last} AS "Last name",
       {first} AS "First name",
       dn.RATE_CODE AS "Rate code",
       e.RATE_AMOUNT AS "Rate",
       n.RESV_STATUS AS "Status"
FROM {S}.RESERVATION_DAILY_ELEMENT_NAME dn
JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
JOIN {S}.RESERVATION_NAME n ON n.RESORT = dn.RESORT AND n.RESV_NAME_ID = dn.RESV_NAME_ID
{rcj}
{gjoin}
WHERE dn.RESORT = {PROP}
  AND dn.RESERVATION_DATE >=
{from_line}
  AND dn.RESERVATION_DATE < 1 +
{to_line}
  AND TRUNC(dn.RESERVATION_DATE) < TRUNC({BUSINESS_DATE})
  AND n.RESV_STATUS IN ('CHECKED IN', 'DUE OUT', 'CHECKED OUT')
  AND TRUNC(dn.RESERVATION_DATE) >= TRUNC(n.BEGIN_DATE) AND TRUNC(dn.RESERVATION_DATE) < TRUNC(n.END_DATE)
  AND NVL(e.RATE_AMOUNT, 0) > 0
  {pseudo}
  AND NOT EXISTS (SELECT 1 FROM {S}.FINANCIAL_TRANSACTIONS f
                  JOIN {S}.TRX$_CODES t ON t.RESORT = f.RESORT AND t.TRX_CODE = f.TRX_CODE
                  WHERE f.RESORT = n.RESORT AND f.RESV_NAME_ID = n.RESV_NAME_ID
                    AND f.BUSINESS_DATE = TRUNC(dn.RESERVATION_DATE) AND t.TC_GROUP = '10')
ORDER BY 1, 2"""


def integrity_zero_revenue_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Paid nights (not comp, not house use) with no room revenue in OPERA's night-audit statistics."""
    last, first, _vip, gjoin, _a, _b, _n = _resv_common(p)
    return f"""SELECT TRUNC(s.BUSINESS_DATE) AS "Night",
       n.CONFIRMATION_NO AS "Confirmation",
       {last} AS "Last name",
       {first} AS "First name",
       s.RATE_CODE AS "Rate code",
       s.MARKET_CODE AS "Market",
       s.ROOM_REVENUE AS "Room revenue",
       n.RESV_STATUS AS "Status"
FROM {S}.RESERVATION_STAT_DAILY s
JOIN {S}.RESERVATION_NAME n ON n.RESORT = s.RESORT AND n.RESV_NAME_ID = s.RESV_NAME_ID
{gjoin}
WHERE s.RESORT = {PROP}
  AND s.BUSINESS_DATE >=
{from_line}
  AND s.BUSINESS_DATE < 1 +
{to_line}
  AND NVL(s.NIGHTS, 0) > 0 AND NVL(s.COMPLIMENTARY_YN, 'N') <> 'Y' AND NVL(s.HOUSE_USE_YN, 'N') <> 'Y'
  AND NVL(s.ROOM_REVENUE, 0) <= 0
  AND NVL(n.NAME_USAGE_TYPE, '-') <> 'AG'
ORDER BY 1, 2"""


def integrity_early_departures_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Guests who left before their booked departure: nights given up and an estimate at the last night's rate."""
    last, first, _vip, gjoin, _a, _b, _n = _resv_common(p)
    return f"""SELECT TRUNC(n.END_DATE) AS "Left on",
       TRUNC(n.ORIGINAL_END_DATE) AS "Was due to leave",
       TRUNC(n.ORIGINAL_END_DATE) - TRUNC(n.END_DATE) AS "Nights given up",
       n.CONFIRMATION_NO AS "Confirmation",
       {last} AS "Last name",
       {first} AS "First name",
       e.ROOM AS "Room",
       dn.RATE_CODE AS "Rate code",
       e.RATE_AMOUNT AS "Last night rate",
       (TRUNC(n.ORIGINAL_END_DATE) - TRUNC(n.END_DATE)) * NVL(e.RATE_AMOUNT, 0) AS "Estimated room revenue given up"
FROM {S}.RESERVATION_NAME n
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID
 AND TRUNC(dn.RESERVATION_DATE) = GREATEST(TRUNC(n.BEGIN_DATE), TRUNC(n.END_DATE) - 1)
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
{gjoin}
WHERE n.RESORT = {PROP} AND n.RESV_STATUS = 'CHECKED OUT'
  AND NVL(n.NAME_USAGE_TYPE, '-') <> 'AG'
  AND n.ORIGINAL_END_DATE IS NOT NULL AND TRUNC(n.END_DATE) < TRUNC(n.ORIGINAL_END_DATE)
  AND n.END_DATE >=
{from_line}
  AND n.END_DATE < 1 +
{to_line}
ORDER BY 1, 4"""


def integrity_summary_sql(p: Probe, from_line: str, to_line: str, upg_inner: str) -> str:
    def cnt(sql):
        return f"(SELECT COUNT(*) FROM ({sql.rsplit('ORDER BY', 1)[0]}) z)"
    return f"""SELECT 'Stayed, no room charge posted' AS "Check", {cnt(integrity_no_room_charge_sql(p, from_line, to_line))} AS "Cases" FROM DUAL
UNION ALL SELECT 'Paid night with no room revenue', {cnt(integrity_zero_revenue_sql(p, from_line, to_line))} FROM DUAL
UNION ALL SELECT 'Room type changed, rate not changed', (SELECT COUNT(*) FROM ({upg_inner}) z WHERE z."Upgraded without rate change" = 'Yes') FROM DUAL
UNION ALL SELECT 'Discount with no reason code', {cnt(discounts_sql(p, from_line, to_line, no_reason=True))} FROM DUAL
UNION ALL SELECT 'Early departures', {cnt(integrity_early_departures_sql(p, from_line, to_line))} FROM DUAL"""


RATE_RX = r"([0-9][0-9,]*\.[0-9]{2}) ?-> ?([0-9][0-9,]*\.[0-9]{2})"


def rate_changes_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Rate amount changes from OPERA's change history (UPDATE RESERVATION entries 'old->new' with two decimals)."""
    ujoin, uname = _user(p, "a.INSERT_USER")
    return f"""SELECT x.* , x."New rate" - x."Old rate" AS "Change" FROM (
SELECT a.BUSINESS_DATE AS "Business date",
       TO_CHAR(a.INSERT_DATE, 'HH24:MI') AS "Time",
       {uname} AS "Changed by",
       a.MACHINE AS "Workstation",
       n.CONFIRMATION_NO AS "Confirmation",
       dn.RATE_CODE AS "Rate code",
       TO_NUMBER(REPLACE(REGEXP_SUBSTR(a.ACTION_DESCRIPTION, '{RATE_RX}', 1, 1, NULL, 1), ',', '')) AS "Old rate",
       TO_NUMBER(REPLACE(REGEXP_SUBSTR(a.ACTION_DESCRIPTION, '{RATE_RX}', 1, 1, NULL, 2), ',', '')) AS "New rate",
       CASE WHEN a.ACTION_DESCRIPTION LIKE '%RMTYPECH%' THEN 'Yes' ELSE 'No' END AS "With room type change",
       CASE WHEN UPPER(a.ACTION_DESCRIPTION) LIKE '%DISCOUNT%' THEN 'Yes' ELSE 'No' END AS "With discount",
       TRUNC(n.BEGIN_DATE) AS "Arrival"
FROM {S}.RESERVATION_ACTION a
LEFT JOIN {S}.RESERVATION_NAME n ON n.RESORT = a.RESORT AND n.RESV_NAME_ID = a.ROOT_RESV_NAME_ID
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID AND TRUNC(dn.RESERVATION_DATE) = TRUNC(n.BEGIN_DATE)
{ujoin}
WHERE a.RESORT = {PROP} AND a.ACTION_TYPE = 'UPDATE RESERVATION'
  AND a.BUSINESS_DATE >=
{from_line}
  AND a.BUSINESS_DATE < 1 +
{to_line}
  AND REGEXP_LIKE(a.ACTION_DESCRIPTION, '{RATE_RX}')
) x
WHERE x."Old rate" <> x."New rate"
ORDER BY x."Business date" DESC, x."Time" DESC"""


def rate_changes_by_user_sql(p: Probe, from_line: str, to_line: str, overall=False) -> str:
    """Raised / lowered counts and amounts per user; overall=True gives one line for the whole period.
    Column names avoid the word 'rate' so the printed Total row sums them."""
    inner = rate_changes_sql(p, from_line, to_line).rsplit("ORDER BY", 1)[0]
    who, tail = ('\'All users\' AS "Period total"', "") if overall else \
        ('y."Changed by"', ' GROUP BY y."Changed by" ORDER BY 2 DESC')
    return f"""SELECT {who}, COUNT(*) AS "Changes",
       NVL(SUM(CASE WHEN y."Change" > 0 THEN 1 ELSE 0 END), 0) AS "Raised",
       NVL(SUM(CASE WHEN y."Change" < 0 THEN 1 ELSE 0 END), 0) AS "Lowered",
       NVL(SUM(CASE WHEN y."Change" > 0 THEN y."Change" ELSE 0 END), 0) AS "Increase (per night)",
       NVL(SUM(CASE WHEN y."Change" < 0 THEN -y."Change" ELSE 0 END), 0) AS "Reduction (per night)",
       NVL(SUM(y."Change"), 0) AS "Net change (per night)"
FROM ({inner}) y{tail}"""


def discounts_sql(p: Probe, from_line: str, to_line: str, no_reason=False) -> str:
    """Nights with a discount amount or percentage on the reservation (stay dates in the period)."""
    rcj, pseudo = _pseudo_parts(p)
    return f"""SELECT TRUNC(dn.RESERVATION_DATE) AS "Night",
       n.CONFIRMATION_NO AS "Confirmation",
       dn.RATE_CODE AS "Rate code",
       e.RATE_AMOUNT AS "Rate",
       dn.DISCOUNT_AMT AS "Discount amount",
       dn.DISCOUNT_PRCNT AS "Discount %",
       NVL(dn.DISCOUNT_REASON_CODE, '(none)') AS "Reason",
       n.RESV_STATUS AS "Status"
FROM {S}.RESERVATION_DAILY_ELEMENT_NAME dn
JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
JOIN {S}.RESERVATION_NAME n ON n.RESORT = dn.RESORT AND n.RESV_NAME_ID = dn.RESV_NAME_ID
{rcj}
WHERE dn.RESORT = {PROP}
  AND dn.RESERVATION_DATE >=
{from_line}
  AND dn.RESERVATION_DATE < 1 +
{to_line}
  AND (NVL(dn.DISCOUNT_AMT, 0) <> 0 OR NVL(dn.DISCOUNT_PRCNT, 0) <> 0)
  AND n.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST')
  {"AND dn.DISCOUNT_REASON_CODE IS NULL" if no_reason else ""}
  {pseudo}
ORDER BY 1, 2"""


def fixed_rates_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Nights on a fixed rate that differs from the rate code's own amount (OPERA base rate)."""
    rcj, pseudo = _pseudo_parts(p)
    return f"""SELECT TRUNC(dn.RESERVATION_DATE) AS "Night",
       n.CONFIRMATION_NO AS "Confirmation",
       dn.RATE_CODE AS "Rate code",
       e.BASE_RATE_AMOUNT AS "Rate code amount",
       e.RATE_AMOUNT AS "Rate charged",
       e.RATE_AMOUNT - e.BASE_RATE_AMOUNT AS "Difference",
       n.RESV_STATUS AS "Status"
FROM {S}.RESERVATION_DAILY_ELEMENT_NAME dn
JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
JOIN {S}.RESERVATION_NAME n ON n.RESORT = dn.RESORT AND n.RESV_NAME_ID = dn.RESV_NAME_ID
{rcj}
WHERE dn.RESORT = {PROP}
  AND dn.RESERVATION_DATE >=
{from_line}
  AND dn.RESERVATION_DATE < 1 +
{to_line}
  AND NVL(dn.FIXED_RATE_YN, 'N') = 'Y' AND NVL(e.BASE_RATE_AMOUNT, 0) > 0
  AND ABS(NVL(e.RATE_AMOUNT, 0) - e.BASE_RATE_AMOUNT) >= 1
  AND n.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST')
  {pseudo}
ORDER BY 1, 2"""


CREDIT_CODES = ("(UPPER(tc.DESCRIPTION) LIKE '%VOUCHER%' OR UPPER(tc.DESCRIPTION) LIKE '%FUTURE STAY%' "
                "OR UPPER(tc.DESCRIPTION) LIKE '%RESORT CREDIT%' OR UPPER(tc.DESCRIPTION) LIKE '%BUCK%' "
                "OR UPPER(tc.DESCRIPTION) LIKE '%GO GREEN%' OR UPPER(tc.DESCRIPTION) LIKE '%RESERVE CREDIT%')")


def credits_sql(p: Probe, from_line: str, to_line: str, by_month=False) -> str:
    """Credits and vouchers (payment codes): what was paid with them and what was given back / issued, by code."""
    grp = "TRUNC(ft.BUSINESS_DATE, 'MM')" if by_month else "ft.TRX_CODE"
    first = ('TRUNC(ft.BUSINESS_DATE, \'MM\') AS "Month",' if by_month else
             'ft.TRX_CODE AS "Code", MAX(tc.DESCRIPTION) AS "Description",')
    return f"""SELECT {first}
       COUNT(*) AS "Postings",
       SUM(CASE WHEN ft.TRX_AMOUNT > 0 THEN ft.TRX_AMOUNT ELSE 0 END) AS "Used to pay",
       -SUM(CASE WHEN ft.TRX_AMOUNT < 0 THEN ft.TRX_AMOUNT ELSE 0 END) AS "Given back or issued",
       SUM(ft.TRX_AMOUNT) AS "Net"
FROM {S}.FINANCIAL_TRANSACTIONS ft
JOIN {S}.TRX$_CODES tc ON tc.RESORT = ft.RESORT AND tc.TRX_CODE = ft.TRX_CODE
WHERE ft.RESORT = {PROP} AND TRIM(tc.TC_TRANSACTION_TYPE) = 'FC' AND {CREDIT_CODES}
  AND ft.BUSINESS_DATE >=
{from_line}
  AND ft.BUSINESS_DATE < 1 +
{to_line}
GROUP BY {grp}
ORDER BY {"1" if by_month else "3 DESC"}"""


def _tax_codes() -> str:
    """v9.1: OPERA's tax transaction codes. TAX_TRX_GROUPS (.env, comma-separated TC_GROUP values) when set; otherwise every
    transaction-code group where at least half of the code names say tax, GCT, VAT, GST or levy (often a single group, e.g. 80)."""
    groups = [g.strip() for g in (os.getenv("TAX_TRX_GROUPS") or "").split(",") if g.strip()]
    if groups:
        cond = "tc.TC_GROUP IN (" + ", ".join(_q(g) for g in groups) + ")"
    else:
        cond = (f"tc.TC_GROUP IN (SELECT g.TC_GROUP FROM {S}.TRX$_CODES g WHERE g.RESORT = {PROP} GROUP BY g.TC_GROUP "
                "HAVING 2 * SUM(CASE WHEN REGEXP_LIKE(UPPER(g.DESCRIPTION), 'TAX|GCT|VAT|GST|LEVY') THEN 1 ELSE 0 END) "
                ">= COUNT(*))")
    return f"SELECT tc.TRX_CODE, tc.DESCRIPTION FROM {S}.TRX$_CODES tc WHERE tc.RESORT = {PROP} AND {cond}"


def _tax_ft(from_line: str, to_line: str) -> str:
    """Tax postings in the period (package wrapper rows left out, as in the Cashier Report)."""
    return f"""SELECT ft.*, t.DESCRIPTION AS TAX_DESC
FROM {S}.FINANCIAL_TRANSACTIONS ft
JOIN ({_tax_codes()}) t ON t.TRX_CODE = ft.TRX_CODE
WHERE ft.RESORT = {PROP}
  AND NVL(TRIM(ft.FT_SUBTYPE), '-') <> 'PK'
  AND ft.BUSINESS_DATE >=
{from_line}
  AND ft.BUSINESS_DATE < 1 +
{to_line}
"""   # the line above may end in a -- comment: nothing may follow it on that line


def tax_by_month_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Tax collected per month and tax code (for filing)."""
    return f"""SELECT TRUNC(x.BUSINESS_DATE, 'MM') AS "Month",
       x.TRX_CODE AS "Code",
       MAX(x.TAX_DESC) AS "Tax",
       COUNT(*) AS "Postings",
       SUM(x.TRX_AMOUNT) AS "Amount"
FROM ({_tax_ft(from_line, to_line)}) x
GROUP BY TRUNC(x.BUSINESS_DATE, 'MM'), x.TRX_CODE
ORDER BY 1, 2"""


def tax_by_code_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Tax collected per tax code for the whole period."""
    return f"""SELECT x.TRX_CODE AS "Code",
       MAX(x.TAX_DESC) AS "Tax",
       COUNT(*) AS "Postings",
       SUM(CASE WHEN x.TRX_AMOUNT > 0 THEN x.TRX_AMOUNT ELSE 0 END) AS "Charged",
       SUM(CASE WHEN x.TRX_AMOUNT < 0 THEN x.TRX_AMOUNT ELSE 0 END) AS "Adjusted",
       SUM(x.TRX_AMOUNT) AS "Net collected"
FROM ({_tax_ft(from_line, to_line)}) x
GROUP BY x.TRX_CODE
ORDER BY 6 DESC"""


def tax_by_bill_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Tax per bill / folio: business date, room, confirmation, stay dates and tax amount (OPERA's Total Tax Collected)."""
    ft = p.cols.get("FINANCIAL_TRANSACTIONS", {})
    bill = "x.BILL_NO" if "BILL_NO" in ft else "CAST(NULL AS NUMBER)"
    room = "x.ROOM" if "ROOM" in ft else "CAST(NULL AS VARCHAR2(10))"
    return f"""SELECT * FROM (
SELECT {bill} AS "Bill no",
       MAX(TRUNC(x.BUSINESS_DATE)) AS "Last posting",
       MAX({room}) AS "Room",
       MAX(n.CONFIRMATION_NO) AS "Confirmation",
       MAX(TRUNC(n.BEGIN_DATE)) AS "Arrival",
       MAX(TRUNC(n.END_DATE)) AS "Departure",
       COUNT(*) AS "Tax postings",
       SUM(x.TRX_AMOUNT) AS "Tax amount"
FROM ({_tax_ft(from_line, to_line)}) x
LEFT JOIN {S}.RESERVATION_NAME n ON n.RESORT = x.RESORT AND n.RESV_NAME_ID = x.RESV_NAME_ID
GROUP BY {bill}, x.RESV_NAME_ID
HAVING SUM(x.TRX_AMOUNT) <> 0
ORDER BY 2 DESC, 1
) WHERE ROWNUM <= 5000"""


def tax_vs_trial_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Per month: tax postings vs OPERA's trial balance revenue for the same codes. Difference should be 0."""
    return f"""WITH f AS (
  SELECT TRUNC(x.BUSINESS_DATE, 'MM') AS MO, SUM(x.TRX_AMOUNT) AS AMT
  FROM ({_tax_ft(from_line, to_line)}) x GROUP BY TRUNC(x.BUSINESS_DATE, 'MM')),
t AS (
  SELECT TRUNC(b.TRX_DATE, 'MM') AS MO, SUM(NVL(b.REVENUE, 0)) AS AMT
  FROM {S}.TRIAL_BALANCE b JOIN ({_tax_codes()}) c ON c.TRX_CODE = b.TRX_CODE
  WHERE b.RESORT = {PROP}
    AND b.TRX_DATE >=
{from_line}
    AND b.TRX_DATE < 1 +
{to_line}
  GROUP BY TRUNC(b.TRX_DATE, 'MM'))
SELECT NVL(f.MO, t.MO) AS "Month",
       NVL(f.AMT, 0) AS "Tax postings",
       NVL(t.AMT, 0) AS "Trial balance",
       NVL(f.AMT, 0) - NVL(t.AMT, 0) AS "Difference"
FROM f FULL OUTER JOIN t ON t.MO = f.MO
ORDER BY 1"""


def block_cutoff_sql(p: Probe, days_line: str) -> str:
    """Blocks reaching their cut-off in the next N days (default 30) with rooms not picked up."""
    joins, name = _acc(p, ["h.AGENT_NAME_ID", "h.COMPANY_NAME_ID", "h.SOURCE_NAME_ID"])
    return f"""SELECT * FROM (
SELECT h.ALLOTMENT_CODE AS "Block code",
       MAX(h.DESCRIPTION) AS "Block name",
       MAX(h.BOOKING_STATUS) AS "Status",
       TRUNC(MAX(h.BEGIN_DATE)) AS "Arrival",
       TRUNC(NVL(MIN(d.CUTOFF_DATE), MAX(h.BEGIN_DATE) - NVL(MAX(h.INV_CUTOFF_DAYS), 0))) AS "Cut-off",
       TRUNC(NVL(MIN(d.CUTOFF_DATE), MAX(h.BEGIN_DATE) - NVL(MAX(h.INV_CUTOFF_DAYS), 0))) - TRUNC({BUSINESS_DATE}) AS "Days to cut-off",
       MAX({name}) AS "Agent / company",
       SUM(NVL(d.TO_SELL, 0)) AS "Rooms held",
       SUM(NVL(d.SOLD, 0)) AS "Rooms picked up",
       SUM(NVL(d.TO_SELL, 0)) - SUM(NVL(d.SOLD, 0)) AS "Not picked up",
       ROUND(100 * SUM(NVL(d.SOLD, 0)) / NULLIF(SUM(NVL(d.TO_SELL, 0)), 0), 1) AS "Pickup %"
FROM {S}.V_ANALYTICS_BLOCKS h
JOIN {S}.V_ANALYTICS_BLOCK_DETAIL d ON d.RESORT = h.RESORT AND d.ALLOTMENT_HEADER_ID = h.ALLOTMENT_HEADER_ID
{joins}
WHERE h.RESORT = {PROP} AND h.INACTIVE_DATE IS NULL AND NVL(h.BOOKING_STATUS, '-') NOT IN ('CAN', 'LOS')
  AND h.BEGIN_DATE >= TRUNC({BUSINESS_DATE})
GROUP BY h.ALLOTMENT_HEADER_ID, h.ALLOTMENT_CODE
) z
WHERE z."Days to cut-off" BETWEEN 0 AND
{days_line}
ORDER BY z."Cut-off", z."Not picked up" DESC"""


# ------------------------------------------------------------------ occupancy forecast (live)
ACTIVE_RESV = "('CANCELLED', 'NO SHOW', 'WAITLIST', 'PROSPECT')"
BLOCK_DROPPED = "('CAN', 'LOS', 'REF')"     # cancelled, lost, refused blocks hold no rooms


def occupancy_day_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Night by night, live from OPERA (no names): arriving / departing rooms and guests, rooms occupied, guests in
    house, out of order, occupancy, block rooms not yet picked up and the groups in house. Rooms are counted once per
    room (shared reservations) with OPERA's quantity; day use, pseudo rooms and accompanying-guest profiles left out."""
    rcj, pseudo = _pseudo_parts(p)
    qty = "NVL(e.QUANTITY, 1)" if p.has("RESERVATION_DAILY_ELEMENTS", "QUANTITY") else "1"
    rr_pseudo = "AND NVL(PSEUDO_YN, 'N') <> 'Y'" if p.has("ROOM", "PSEUDO_YN") else ""
    have_blocks = p.has("V_ANALYTICS_BLOCKS", "DESCRIPTION") and p.has("V_ANALYTICS_BLOCK_DETAIL", "TO_SELL")
    have_ooo = p.has("ROOM_REPAIRS", "ROOM_STATUS")
    blk = (f"""blk AS (
  SELECT TRUNC(bd.ALLOTMENT_DATE) AS DT, SUM(GREATEST(NVL(bd.TO_SELL, 0) - NVL(bd.SOLD, 0), 0)) AS NOT_PICKED
  FROM {S}.V_ANALYTICS_BLOCKS h
  JOIN {S}.V_ANALYTICS_BLOCK_DETAIL bd ON bd.RESORT = h.RESORT AND bd.ALLOTMENT_HEADER_ID = h.ALLOTMENT_HEADER_ID
  WHERE h.RESORT = {PROP} AND h.INACTIVE_DATE IS NULL AND NVL(h.BOOKING_STATUS, '-') NOT IN {BLOCK_DROPPED}
    AND bd.ALLOTMENT_DATE >= (SELECT MIN(DT) FROM d) AND bd.ALLOTMENT_DATE < (SELECT MAX(DT) FROM d) + 1
  GROUP BY TRUNC(bd.ALLOTMENT_DATE)),
gnames AS (
  SELECT g.DT, LISTAGG(g.NM, ', ') WITHIN GROUP (ORDER BY g.NM) AS NAMES
  FROM (SELECT DISTINCT el.DT, SUBSTR(NVL(h.DESCRIPTION, h.ALLOTMENT_CODE), 1, 40) AS NM
        FROM el JOIN {S}.V_ANALYTICS_BLOCKS h ON h.RESORT = {PROP} AND h.ALLOTMENT_HEADER_ID = el.BID
        WHERE el.BID IS NOT NULL) g
  GROUP BY g.DT),""" if have_blocks else
           "blk AS (SELECT CAST(NULL AS DATE) AS DT, 0 AS NOT_PICKED FROM DUAL WHERE 1 = 0),\n"
           "gnames AS (SELECT CAST(NULL AS DATE) AS DT, CAST(NULL AS VARCHAR2(4000)) AS NAMES FROM DUAL WHERE 1 = 0),")
    ooo = (f"""ooo AS (
  SELECT d.DT, COUNT(DISTINCT rr.ROOM) AS N
  FROM d JOIN {S}.ROOM_REPAIRS rr ON rr.RESORT = {PROP} AND rr.ROOM_STATUS = 'OO'
   AND TRUNC(rr.BEGIN_DATE) <= d.DT AND TRUNC(rr.END_DATE) >= d.DT
  GROUP BY d.DT),""" if have_ooo else "ooo AS (SELECT CAST(NULL AS DATE) AS DT, 0 AS N FROM DUAL WHERE 1 = 0),")
    return f"""WITH d AS (
  SELECT TRUNC(
{from_line}
  ) + LEVEL - 1 AS DT FROM DUAL
  CONNECT BY LEVEL <= LEAST(GREATEST(TRUNC(
{to_line}
  ) - TRUNC(
{from_line}
  ) + 1, 1), 120)),
el AS (
  SELECT TRUNC(e.RESERVATION_DATE) AS DT, e.RESV_DAILY_EL_SEQ AS SEQ, MAX({qty}) AS RMS,
         SUM(NVL(dn.ADULTS, 0) + NVL(dn.CHILDREN, 0)) AS PAX,
         MIN(TRUNC(n.BEGIN_DATE)) AS ARR, MAX(TRUNC(n.END_DATE)) AS DEP, MAX(e.ALLOTMENT_HEADER_ID) AS BID
  FROM {S}.RESERVATION_NAME n
  JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID
  JOIN {S}.RESERVATION_DAILY_ELEMENTS e
    ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
  {rcj}
  WHERE n.RESORT = {PROP}
    -- driven by OPERA's arrival-date index: stays that arrived up to a year before the period and before its end
    AND {_arr_col(p)} >= TRUNC(
{from_line}
    ) - 365
    AND {_arr_col(p)} < TRUNC(
{to_line}
    ) + 1
    AND n.END_DATE >= TRUNC(
{from_line}
    ) - 1
    AND e.RESERVATION_DATE >= (SELECT MIN(DT) FROM d) - 1 AND e.RESERVATION_DATE < (SELECT MAX(DT) FROM d) + 1
    AND n.RESV_STATUS NOT IN {ACTIVE_RESV} AND NVL(n.NAME_USAGE_TYPE, '-') <> 'AG'
    AND e.RESERVATION_DATE >= TRUNC(n.BEGIN_DATE) AND e.RESERVATION_DATE < TRUNC(n.END_DATE)
    {pseudo}
  GROUP BY TRUNC(e.RESERVATION_DATE), e.RESV_DAILY_EL_SEQ),
occ AS (
  SELECT DT, SUM(RMS) AS ROOMS, SUM(PAX) AS PAX,
         SUM(CASE WHEN ARR = DT THEN RMS ELSE 0 END) AS ARR_R, SUM(CASE WHEN ARR = DT THEN PAX ELSE 0 END) AS ARR_P,
         SUM(CASE WHEN BID IS NOT NULL THEN RMS ELSE 0 END) AS GRP_R
  FROM el GROUP BY DT),
dep AS (
  SELECT DT + 1 AS DT, SUM(RMS) AS DEP_R, SUM(PAX) AS DEP_P FROM el WHERE DEP = DT + 1 GROUP BY DT + 1),
{blk}
{ooo}
cap AS (SELECT COUNT(*) AS N FROM {S}.ROOM WHERE RESORT = {PROP} {rr_pseudo})
SELECT d.DT AS "Date",
       TO_CHAR(d.DT, 'Dy') AS "Day",
       NVL(o.ARR_R, 0) AS "Arriving rooms",
       NVL(o.ARR_P, 0) AS "Arriving guests",
       NVL(x.DEP_R, 0) AS "Departing rooms",
       NVL(x.DEP_P, 0) AS "Departing guests",
       NVL(o.ROOMS, 0) AS "Rooms occupied",
       NVL(o.PAX, 0) AS "Guests in house",
       NVL(o.GRP_R, 0) AS "Group rooms",
       NVL(oo.N, 0) AS "Out of order",
       c.N AS "Rooms in hotel",
       ROUND(100 * NVL(o.ROOMS, 0) / NULLIF(c.N, 0), 2) AS "Occupancy %",
       ROUND(100 * NVL(o.ROOMS, 0) / NULLIF(c.N - NVL(oo.N, 0), 0), 2) AS "Occupancy % of rooms available",
       NVL(b.NOT_PICKED, 0) AS "Block rooms not picked up",
       ROUND(100 * (NVL(o.ROOMS, 0) + NVL(b.NOT_PICKED, 0)) / NULLIF(c.N, 0), 2) AS "Occupancy % with blocks",
       g.NAMES AS "Groups in house"
FROM d
CROSS JOIN cap c
LEFT JOIN occ o ON o.DT = d.DT
LEFT JOIN dep x ON x.DT = d.DT
LEFT JOIN ooo oo ON oo.DT = d.DT
LEFT JOIN blk b ON b.DT = d.DT
LEFT JOIN gnames g ON g.DT = d.DT
ORDER BY d.DT"""


def occupancy_week_sql(p: Probe, from_line: str, to_line: str) -> str:
    inner = occupancy_day_sql(p, from_line, to_line).rsplit("ORDER BY", 1)[0]
    return f"""SELECT TRUNC(z."Date" + 1, 'IW') - 1 AS "Week starting (Sunday)",
       COUNT(*) AS "Nights",
       SUM(z."Arriving rooms") AS "Arriving rooms",
       SUM(z."Arriving guests") AS "Arriving guests",
       SUM(z."Departing rooms") AS "Departing rooms",
       SUM(z."Rooms occupied") AS "Room nights",
       SUM(z."Guests in house") AS "Guest nights",
       MAX(z."Rooms occupied") AS "Busiest night - rooms",
       ROUND(100 * SUM(z."Rooms occupied") / NULLIF(SUM(z."Rooms in hotel"), 0), 2) AS "Average occupancy %",
       ROUND(100 * SUM(z."Rooms occupied") / NULLIF(SUM(z."Rooms in hotel" - z."Out of order"), 0), 2)
         AS "Average occupancy % of rooms available"
FROM ({inner}) z
GROUP BY TRUNC(z."Date" + 1, 'IW') - 1
ORDER BY 1"""


def occupancy_groups_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Group blocks with nights in the period (cancelled, lost and refused blocks left out unless asked):
    rooms held and picked up in the period, the busiest night and the guests booked."""
    joins, name = _acc(p, ["h.AGENT_NAME_ID", "h.COMPANY_NAME_ID", "h.SOURCE_NAME_ID"])
    return f"""SELECT h.ALLOTMENT_CODE AS "Block code",
       MAX(h.DESCRIPTION) AS "Group",
       MAX({name}) AS "Agent / company",
       MAX(h.BOOKING_STATUS) AS "Status",
       TRUNC(MAX(h.BEGIN_DATE)) AS "Arrival",
       TRUNC(MAX(h.END_DATE)) AS "Departure",
       SUM(NVL(bd.TO_SELL, 0)) AS "Room nights held",
       SUM(NVL(bd.SOLD, 0)) AS "Room nights picked up",
       SUM(GREATEST(NVL(bd.TO_SELL, 0) - NVL(bd.SOLD, 0), 0)) AS "Not picked up",
       MAX(NVL(bd.SOLD, 0)) AS "Most rooms in one night"
FROM {S}.V_ANALYTICS_BLOCKS h
JOIN {S}.V_ANALYTICS_BLOCK_DETAIL bd ON bd.RESORT = h.RESORT AND bd.ALLOTMENT_HEADER_ID = h.ALLOTMENT_HEADER_ID
{joins}
WHERE h.RESORT = {PROP}
  AND h.INACTIVE_DATE IS NULL
  AND bd.ALLOTMENT_DATE >= TRUNC(
{from_line}
  )
  AND bd.ALLOTMENT_DATE < TRUNC(
{to_line}
  ) + 1
  AND (UPPER(
[[{{{{block_status}}}} --]] 'Active'
  ) = 'ALL' OR NVL(h.BOOKING_STATUS, '-') NOT IN {BLOCK_DROPPED})
GROUP BY h.ALLOTMENT_HEADER_ID, h.ALLOTMENT_CODE
ORDER BY 5, 2"""


# ------------------------------------------------------------------ room moves (live, activity log)
# OPERA words room changes differently by version ("RMNOCH 1203 -> 2101", "Room Move from 1203 to 2101", or a
# ROOM MOVE action type). All three are read; entries whose rooms cannot be read still show (with the change code)
# under Show = All room changes, so nothing is hidden while the wording is confirmed.
# room numbers start with a digit (1203, 2101) - so room type and rate code changes are never read as moves
_RM_ARROW = "'(RMNO[A-Z]*|ROOM ?NO[A-Z]*|ROOMCH|ROOM ?MOVE[A-Z]*|ROOM)[ :]*([0-9][0-9A-Z]{0,5})? *-> *([0-9][0-9A-Z]{0,5})'"
_RM_WORDS = "'ROOM[^0-9]{0,25}FROM +(ROOM +)?([0-9][0-9A-Z]{0,5}) +TO +(ROOM +)?([0-9][0-9A-Z]{0,5})'"


def room_moves_sql(p: Probe, from_line: str, to_line: str) -> str:
    """Room number changes from OPERA's activity log: when, who, workstation, confirmation, from room -> to room, the
    room type before and after (when the same entry changed it), the booked type and the reason if written. Optional
    {{move_kind}}: Moves (default) or All room changes (first assignments and unassignments too)."""
    ujoin, uname = _user(p, "a.INSERT_USER")
    d = "a.ACTION_DESCRIPTION"
    frm = (f"NVL(REGEXP_SUBSTR({d}, {_RM_ARROW}, 1, 1, 'i', 2), REGEXP_SUBSTR({d}, {_RM_WORDS}, 1, 1, 'i', 2))")
    to = (f"NVL(REGEXP_SUBSTR({d}, {_RM_ARROW}, 1, 1, 'i', 3), REGEXP_SUBSTR({d}, {_RM_WORDS}, 1, 1, 'i', 4))")
    return f"""SELECT * FROM (
SELECT a.BUSINESS_DATE AS "Business date",
       TO_CHAR(a.INSERT_DATE, 'HH24:MI') AS "Time",
       {uname} AS "Changed by",
       a.MACHINE AS "Workstation",
       n.CONFIRMATION_NO AS "Confirmation",
       {frm} AS "From room",
       {to} AS "To room",
       CASE WHEN {frm} IS NULL AND {to} IS NOT NULL THEN 'Room assigned'
            WHEN {frm} IS NOT NULL AND {to} IS NULL THEN 'Room unassigned'
            WHEN {frm} IS NOT NULL AND {to} IS NOT NULL AND {frm} <> {to} THEN 'Moved'
            ELSE 'Not read - see change code' END AS "Change",
       TRIM(REGEXP_SUBSTR({d}, 'RMTYPECH +([^ -]*) *->', 1, 1, NULL, 1)) AS "From type",
       TRIM(REGEXP_SUBSTR({d}, 'RMTYPECH +[^ -]* *-> *([^ ,;]*)', 1, 1, NULL, 1)) AS "To type",
       {room_type(p, "e.BOOKED_ROOM_CATEGORY")} AS "Booked type",
       e.ROOM AS "Room now",
       {room_type(p, "e.ROOM_CATEGORY")} AS "Room type now",
       SUBSTR(TRIM(REGEXP_SUBSTR({d}, 'REASON[ :]+([^;,]*)', 1, 1, 'i', 1)), 1, 60) AS "Reason",
       NVL(REGEXP_SUBSTR({d}, '(ROOMMOVE|ROOMCH|RMNOCH)'), a.ACTION_TYPE) AS "Change code",
       TRUNC(n.BEGIN_DATE) AS "Arrival",
       TRUNC(n.END_DATE) AS "Departure",
       n.RESV_STATUS AS "Status"
FROM {S}.RESERVATION_ACTION a
LEFT JOIN {S}.RESERVATION_NAME n ON n.RESORT = a.RESORT AND n.RESV_NAME_ID = a.ROOT_RESV_NAME_ID
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = n.RESORT AND dn.RESV_NAME_ID = n.RESV_NAME_ID
 AND dn.RESERVATION_DATE = GREATEST(TRUNC(n.BEGIN_DATE), LEAST(TRUNC(a.BUSINESS_DATE), TRUNC(n.END_DATE) - 1))
LEFT JOIN {S}.RESERVATION_DAILY_ELEMENTS e
  ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE
{ujoin}
WHERE a.RESORT = {PROP}
  AND a.ACTION_TYPE = 'UPDATE RESERVATION'
  AND (a.ACTION_DESCRIPTION LIKE '%ROOMCH%' OR a.ACTION_DESCRIPTION LIKE '%ROOMMOVE%'
       OR a.ACTION_DESCRIPTION LIKE '%RMNOCH%')
  AND a.BUSINESS_DATE >=
{from_line}
  AND a.BUSINESS_DATE <
1 +
{to_line}
) z
WHERE (UPPER(
[[{{{{move_kind}}}} --]] 'Moves'
  ) LIKE 'ALL%' OR z."Change" = 'Moved')
ORDER BY z."Business date" DESC, z."Time" DESC"""


def room_moves_by_user_sql(p: Probe, from_line: str, to_line: str) -> str:
    inner = room_moves_sql(p, from_line, to_line).rsplit("ORDER BY", 1)[0]
    return f"""SELECT x."Changed by", COUNT(*) AS "Room changes",
       SUM(CASE WHEN x."Change" = 'Moved' THEN 1 ELSE 0 END) AS "Moves",
       SUM(CASE WHEN x."From type" IS NOT NULL AND x."From type" <> x."To type" THEN 1 ELSE 0 END) AS "With room type change"
FROM (
{inner}) x
GROUP BY x."Changed by"
ORDER BY 2 DESC"""


PAY_CATEGORY = """CASE
         WHEN UPPER(tc.DESCRIPTION) LIKE '%VOUCHER%' OR UPPER(tc.DESCRIPTION) LIKE '%FUTURE STAY%'
           OR UPPER(tc.DESCRIPTION) LIKE '%RESORT CREDIT%' OR UPPER(tc.DESCRIPTION) LIKE '%BUCK%'
           OR UPPER(tc.DESCRIPTION) LIKE '%GO GREEN%' OR UPPER(tc.DESCRIPTION) LIKE '%POINTS%' THEN 'Vouchers and credits'
         WHEN UPPER(tc.DESCRIPTION) LIKE '%WIRE%' THEN 'Wire transfer'
         WHEN UPPER(tc.DESCRIPTION) LIKE '%DIRECT BILL%' THEN 'Direct bill'
         WHEN UPPER(tc.DESCRIPTION) LIKE '%CASH%' THEN 'Cash'
         WHEN UPPER(tc.DESCRIPTION) LIKE '%CHECK%' OR UPPER(tc.DESCRIPTION) LIKE '%MONEY ORDER%' THEN 'Cheque / money order'
         WHEN UPPER(tc.DESCRIPTION) LIKE '%VISA%' OR UPPER(tc.DESCRIPTION) LIKE '%MASTER%'
           OR UPPER(tc.DESCRIPTION) LIKE '%AMEX%' OR UPPER(tc.DESCRIPTION) LIKE '%AMERICAN EXPRESS%'
           OR UPPER(tc.DESCRIPTION) LIKE '%DISCOVER%' OR UPPER(tc.DESCRIPTION) LIKE '%CARD%'
           OR UPPER(tc.DESCRIPTION) LIKE '%CYBER%' THEN 'Card'
         ELSE 'Other' END"""
PAY_EXCLUDE = ("UPPER(tc.DESCRIPTION) NOT LIKE '%DEPOSIT TRANSFER%' AND UPPER(tc.DESCRIPTION) NOT LIKE '%INTERNAL%' "
               "AND UPPER(tc.DESCRIPTION) NOT LIKE '%DISCOUNT ALLOWED%' AND ft.TRX_CODE NOT LIKE '%I'")


def payments_sql(p: Probe, from_line: str, to_line: str, kind: str, fee_pct=None) -> str:
    """Payments received (guest ledger and deposit ledger credits) by method. kind: month | method | code.
    Deposit transfers between the ledgers and internal codes are left out so nothing counts twice.
    the postings are added up by code (and month) first; each code's method is worked out once."""
    dep = "NVL(ft.DEP_LED_CREDIT, 0)" if p.has("FINANCIAL_TRANSACTIONS", "DEP_LED_CREDIT") else "0"
    amt = f"NVL(ft.GUEST_ACCOUNT_CREDIT, 0) + {dep}"
    tc_ok = ("UPPER(tc.DESCRIPTION) NOT LIKE '%DEPOSIT TRANSFER%' AND UPPER(tc.DESCRIPTION) NOT LIKE '%INTERNAL%' "
             "AND UPPER(tc.DESCRIPTION) NOT LIKE '%DISCOUNT ALLOWED%'")
    month = "TRUNC(ft.BUSINESS_DATE, 'MM')" if kind == "month" else "NULL"
    base = f"""WITH a AS (
  SELECT ft.TRX_CODE, {month} AS M, COUNT(*) AS N, SUM({amt}) AS R
  FROM {S}.FINANCIAL_TRANSACTIONS ft
  WHERE ft.RESORT = {PROP} AND ft.TRX_CODE NOT LIKE '%I'
    AND ft.BUSINESS_DATE >=
{from_line}
    AND ft.BUSINESS_DATE < 1 +
{to_line}
    AND ft.TRX_CODE IN (SELECT tc.TRX_CODE FROM {S}.TRX$_CODES tc
                        WHERE tc.RESORT = {PROP} AND TRIM(tc.TC_TRANSACTION_TYPE) = 'FC' AND {tc_ok})
  GROUP BY ft.TRX_CODE, {month}),
c AS (SELECT tc.TRX_CODE, MAX(tc.DESCRIPTION) AS DESCR, MAX({PAY_CATEGORY}) AS CAT
      FROM {S}.TRX$_CODES tc WHERE tc.RESORT = {PROP} GROUP BY tc.TRX_CODE),
x AS (SELECT a.TRX_CODE, a.M, a.N, a.R, c.DESCR, NVL(c.CAT, 'Other') AS CAT FROM a LEFT JOIN c ON c.TRX_CODE = a.TRX_CODE)
"""
    fee = (f',\n       ROUND(SUM(CASE WHEN x.CAT = \'Card\' THEN x.R ELSE 0 END) * {float(fee_pct)} / 100, 2) '
           f'AS "Estimated card fees"') if fee_pct else ""
    if kind == "month":
        cats = ",\n".join(f"       SUM(CASE WHEN x.CAT = '{c}' THEN x.R ELSE 0 END) AS \"{c}\""
                          for c in ("Card", "Cash", "Wire transfer", "Direct bill", "Vouchers and credits",
                                    "Cheque / money order", "Other"))
        return base + f"""SELECT x.M AS "Month",
{cats},
       SUM(x.R) AS "Total"{fee}
FROM x GROUP BY x.M ORDER BY 1"""
    if kind == "method":
        return base + f"""SELECT x.CAT AS "Method",
       SUM(x.N) AS "Payments",
       SUM(x.R) AS "Received"{fee}
FROM x GROUP BY x.CAT
HAVING SUM(x.R) <> 0
ORDER BY 2 DESC"""
    return base + """SELECT x.TRX_CODE AS "Code", MAX(x.DESCR) AS "Description", MAX(x.CAT) AS "Method",
       SUM(x.N) AS "Payments",
       SUM(x.R) AS "Received"
FROM x GROUP BY x.TRX_CODE
HAVING SUM(x.R) <> 0
ORDER BY 5 DESC"""


# ------------------------------------------------------------------ what each live report needs
NEEDS = {
    "roommoves": ["RESERVATION_ACTION", "RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME",
                  "BUSINESSDATE"],
    "occforecast": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "ROOM",
                    "BUSINESSDATE"],
    "groupsinhouse": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "V_ANALYTICS_BLOCKS",
                      "BUSINESSDATE"],
    "integrity": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "FINANCIAL_TRANSACTIONS",
                  "TRX$_CODES", "RESERVATION_STAT_DAILY", "RESERVATION_ACTION", "BUSINESSDATE"],
    "rateoverrides": ["RESERVATION_ACTION", "RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME"],
    "credits": ["FINANCIAL_TRANSACTIONS", "TRX$_CODES"],
    "cutoff": ["V_ANALYTICS_BLOCKS", "V_ANALYTICS_BLOCK_DETAIL", "BUSINESSDATE"],
    "payments": ["FINANCIAL_TRANSACTIONS", "TRX$_CODES"],
    "arrivals": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME"],
    "inhouse": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "BUSINESSDATE"],
    "departures": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME"],
    "deposits": ["FINANCIAL_TRANSACTIONS", "TRX$_CODES", "RESERVATION_NAME", "BUSINESSDATE"],
    "coverage": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENT_NAME", "FINANCIAL_TRANSACTIONS", "BUSINESSDATE"],
    "rooms": ["ROOM"],
    "stays": ["RESERVATION_STAT_DAILY", "RESERVATION_NAME"],
    "blocks": ["V_ANALYTICS_BLOCKS", "V_ANALYTICS_BLOCK_DETAIL"],
    "araging": ["AR_INVOICE_HEADER", "V_ANALYTICS_AR_ACCOUNTS", "BUSINESSDATE"],
    "notes": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "BUSINESSDATE"],
    "specials": ["RESERVATION_SPECIAL_REQUESTS", "SPECIAL_REQUESTS", "RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS",
                 "RESERVATION_DAILY_ELEMENT_NAME", "BUSINESSDATE"],
    "specialcodes": ["SPECIAL_REQUESTS", "BUSINESSDATE"],
    "inhouseacct": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "BUSINESSDATE"],
    "guestcomms": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "BUSINESSDATE"],
    "workorders": ["V_ANALYTICS_WORK_ORDERS", "BUSINESSDATE"],
    "changes": ["RESERVATION_ACTION", "RESERVATION_NAME", "BUSINESSDATE"],
    "maintenance": ["ROOM_REPAIRS", "ROOM"],
    "rooming": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "V_ANALYTICS_BLOCKS",
                "BUSINESSDATE"],
    "cancellations": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "BUSINESSDATE"],
    "noshows": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "BUSINESSDATE"],
    "trialbal": ["TRIAL_BALANCE", "BUSINESSDATE"],
    "taxcollected": ["FINANCIAL_TRANSACTIONS", "TRX$_CODES", "RESERVATION_NAME", "BUSINESSDATE"],
    "cashier": ["CASHIER$_CLOSURES", "FINANCIAL_TRANSACTIONS", "TRX$_CODES", "BUSINESSDATE"],
    "nightaudit": ["NIGHT_AUDIT_JURNAL", "NIGHT_AUDIT_CHECK", "RESERVATION_NAME", "BUSINESSDATE"],
    "comps": ["RESERVATION_STAT_DAILY", "RESERVATION_NAME", "BUSINESSDATE"],
    "attendants": ["ROOM", "RESORT_HK_SECTIONS", "V_ANALYTICS_HK_STAFF", "RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS",
                   "RESERVATION_DAILY_ELEMENT_NAME", "BUSINESSDATE"],
    "upgradelog": ["RESERVATION_ACTION", "RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME",
                   "BUSINESSDATE"],
    "birthdays": ["V_ANALYTICS_BIRTHDAYS", "RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME",
                  "BUSINESSDATE"],
    "toprepeat": ["RESERVATION_NAME"],
    "directrepeat": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENT_NAME"],
    "dupprofiles": ["RESERVATION_NAME", "V_ANALYTICS_GUEST"],
    "useraccounts": ["V_ANALYTICS_USERS", "RESERVATION_ACTION"],
    "accompanylive": ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME", "BUSINESSDATE"],
}
