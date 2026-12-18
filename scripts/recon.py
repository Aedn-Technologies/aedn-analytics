"""8.x Group reconciliation and commission - shared logic for the Print portal and the Reports menu.

OPERA is only READ (group blocks, group statistics, folio postings, city-ledger invoices, confirmation numbers).
Reviews, verifications, commission rules and commission lines are written to Analytics (hotel.* tables, sql/14),
always with the person's Metabase login and the time. A second person verifies; nobody verifies their own entry.

How postings are classed (settings, change with: python settings.py <name> <value>):
  recon_payment_types  OPERA transaction types that are payments              default FC
  recon_ar_codes       payment codes that move a balance to the city ledger   default: codes OPERA marks as A/R
Groups here pay at check-out or after the stay (no advance deposits in OPERA), so the check is:
  charges (all non-payment postings) - payments - moved to city ledger = balance left on the folios.
"""
import csv
import io
import os
from datetime import date, datetime, timedelta
from decimal import Decimal

from common import ORACLE_SCHEMA as S

import settings as APPSET  # v9
RESORT = os.getenv("OPERA_RESORT_RUN") or APPSET.default_code()
PROP = (f"(\n[[{{{{property}}}} --]] '{RESORT}'\n)" if APPSET.multi_property() else f"'{RESORT}'")
import contextvars
_CUR = contextvars.ContextVar("recon_property", default=None)   # v9: the property of this request / run


def use_property(code):
    """Pick the property for the current request (Print portal) or run; unknown or empty = the default one."""
    code = (code or "").strip().upper()
    _CUR.set(code if code in APPSET.codes() else None)


def cur():
    return _CUR.get() or RESORT
STATUSES = ("Reconciled", "Query", "Adjustment needed")
TOL = Decimal("1.00")      # differences under 1.00 are rounding


def _setting(pg, name, default):
    with pg.cursor() as c:
        c.execute("SELECT value FROM hotel.forecast_settings WHERE setting = %s", (name,))
        r = c.fetchone()
    return (r[0] if r and r[0] is not None else default).strip()


def _codes(text):
    return [x.strip().upper() for x in text.replace(";", ",").split(",") if x.strip()]


def _sql_list(values):
    vals = [v.replace("'", "") for v in values]
    return ", ".join(f"'{v}'" for v in vals) if vals else "'-none-'"


def _has_col(ora, table, col):
    with ora.cursor() as c:
        c.execute("SELECT COUNT(*) FROM all_tab_columns WHERE owner = :o AND table_name = :t AND column_name = :c",
                  o=S, t=table, c=col)
        return c.fetchone()[0] > 0


def classification(ora, pg):
    """SQL pieces deciding which postings are payments and which move money to the city ledger."""
    pay = _codes(_setting(pg, "recon_payment_types", "FC"))
    ar_codes = _codes(_setting(pg, "recon_ar_codes", ""))
    # TRIM: OPERA stores the type padded with spaces ('FC    '), so a plain IN ('FC') never matched
    is_pay = f"NVL(TRIM(tc.TC_TRANSACTION_TYPE), '-') IN ({_sql_list(pay)})"
    ar_parts = []
    if ar_codes:
        ar_parts.append(f"ft.TRX_CODE IN ({_sql_list(ar_codes)})")
    if _has_col(ora, "TRX$_CODES", "IND_AR"):
        ar_parts.append("NVL(tc.IND_AR, 'N') = 'Y'")
    is_ar = f"({is_pay} AND ({' OR '.join(ar_parts)}))" if ar_parts else "1 = 0"
    # OPERA's own folio arithmetic: guest-ledger debits and credits (deposit-ledger rows and the deposit transfers
    # between the ledgers do not count twice). Fallback when those columns are missing: the sign of the amount.
    if _has_col(ora, "FINANCIAL_TRANSACTIONS", "GUEST_ACCOUNT_DEBIT") and \
            _has_col(ora, "FINANCIAL_TRANSACTIONS", "GUEST_ACCOUNT_CREDIT"):
        amounts = ("NVL(ft.GUEST_ACCOUNT_DEBIT, 0)", "NVL(ft.GUEST_ACCOUNT_CREDIT, 0)")
    else:
        amounts = (f"CASE WHEN NOT ({is_pay}) THEN ft.TRX_AMOUNT ELSE 0 END",
                   f"CASE WHEN {is_pay} THEN ft.TRX_AMOUNT ELSE 0 END")
    return is_pay, is_ar, amounts


def block_sql(is_pay, is_ar, code_filter=False, bid_filter=False, amounts=None):
    """One row per group block overlapping :d_from - :d_to (binds :r, :d_from, :d_to [, :code] [, :bid])."""
    debit, credit = amounts or (f"CASE WHEN NOT ({is_pay}) THEN ft.TRX_AMOUNT ELSE 0 END",
                                f"CASE WHEN {is_pay} THEN ft.TRX_AMOUNT ELSE 0 END")
    code = "AND UPPER(h.ALLOTMENT_CODE) = UPPER(:code)" if code_filter else ""
    if bid_filter:
        code += " AND h.ALLOTMENT_HEADER_ID = :bid"
    return f"""WITH b AS (
  SELECT h.ALLOTMENT_HEADER_ID BID, h.ALLOTMENT_CODE CODE, h.DESCRIPTION DESCR, h.BOOKING_STATUS ST,
         TRUNC(h.BEGIN_DATE) ARR, TRUNC(h.END_DATE) DEP, h.DEFAULT_PM_RESV_NAME_ID PM
  FROM {S}.V_ANALYTICS_BLOCKS h
  WHERE h.RESORT = :r AND TRUNC(h.END_DATE) >= :d_from AND TRUNC(h.BEGIN_DATE) <= :d_to {code}),
m AS (
  SELECT DISTINCT dn.RESV_NAME_ID RID, e.ALLOTMENT_HEADER_ID BID
  FROM {S}.RESERVATION_DAILY_ELEMENTS e
  JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn ON dn.RESORT = e.RESORT AND dn.RESV_DAILY_EL_SEQ = e.RESV_DAILY_EL_SEQ
       AND dn.RESERVATION_DATE = e.RESERVATION_DATE
  JOIN b ON b.BID = e.ALLOTMENT_HEADER_ID
  WHERE e.RESORT = :r),
g AS (
  SELECT RID, BID, 'M' K FROM m WHERE RID NOT IN (SELECT PM FROM b WHERE PM IS NOT NULL)
  UNION ALL SELECT PM, BID, 'P' FROM b WHERE PM IS NOT NULL),
f AS (
  SELECT g.BID, g.K,
         SUM({debit}) CHG,
         SUM(CASE WHEN NOT {is_ar} THEN {credit} ELSE 0 END) PAID,
         SUM(CASE WHEN {is_ar} THEN {credit} ELSE 0 END) CL
  FROM g JOIN {S}.FINANCIAL_TRANSACTIONS ft ON ft.RESORT = :r AND ft.RESV_NAME_ID = g.RID
  LEFT JOIN {S}.TRX$_CODES tc ON tc.RESORT = ft.RESORT AND tc.TRX_CODE = ft.TRX_CODE
  WHERE NVL(TRIM(ft.FT_SUBTYPE), '-') <> 'PK'
  GROUP BY g.BID, g.K),
s AS (
  SELECT d.ALLOTMENT_HEADER_ID BID, SUM(d.NO_OF_DEFINITIE_ROOMS) RN,
         SUM(d.TOTAL_ROOM_REVENUE) RR, SUM(d.TOTAL_PACKAGE_ROOM_REVENUE) PR
  FROM {S}.GROUP_STAT_DAILY d JOIN b ON b.BID = d.ALLOTMENT_HEADER_ID
  WHERE d.RESORT = :r GROUP BY d.ALLOTMENT_HEADER_ID),
a AS (
  SELECT g.BID, COUNT(*) INV, COUNT(ai.INVOICE_CLOSE_DATE) INV_CLOSED
  FROM g JOIN {S}.AR_INVOICE_HEADER ai ON ai.RESORT = :r AND ai.RESV_NAME_ID = g.RID GROUP BY g.BID),
c AS (SELECT BID, COUNT(*) N FROM g WHERE K = 'M' GROUP BY BID)
SELECT b.BID, b.CODE, b.DESCR, b.ST, b.ARR, b.DEP, CASE WHEN b.PM IS NULL THEN 'N' ELSE 'Y' END HAS_MASTER,
       NVL(c.N, 0) MEMBERS, NVL(s.RN, 0) GS_NIGHTS, NVL(s.RR, 0) GS_RR, NVL(s.PR, 0) GS_PR,
       NVL(fm.CHG, 0) + NVL(fp.CHG, 0) CHARGES, NVL(fm.PAID, 0) + NVL(fp.PAID, 0) PAYMENTS,
       NVL(fm.CL, 0) + NVL(fp.CL, 0) CITY_LEDGER,
       NVL(fp.CHG, 0) - NVL(fp.PAID, 0) - NVL(fp.CL, 0) MASTER_BAL, NVL(fm.CHG, 0) - NVL(fm.PAID, 0) - NVL(fm.CL, 0) MEMBER_BAL,
       NVL(a.INV, 0) AR_INV, NVL(a.INV_CLOSED, 0) AR_CLOSED
FROM b
LEFT JOIN c ON c.BID = b.BID
LEFT JOIN s ON s.BID = b.BID
LEFT JOIN f fm ON fm.BID = b.BID AND fm.K = 'M'
LEFT JOIN f fp ON fp.BID = b.BID AND fp.K = 'P'
LEFT JOIN a ON a.BID = b.BID
ORDER BY b.DEP DESC, b.CODE"""


FIELDS = ("bid", "code", "name", "status", "arrival", "departure", "has_master", "members", "gs_nights",
          "gs_room_rev", "gs_pkg_rev", "charges", "payments", "city_ledger", "master_balance", "member_balance",
          "ar_invoices", "ar_closed")


CHECKS = ("Balance left after departure", "Paid more than charged", "Members paid, master unpaid",
          "Charged less than the group statistics", "City ledger open", "No master reservation")


def flags(row, today=None):
    """Plain-language checks for one block (row = dict from block_figures)."""
    today = today or date.today()
    out = []
    bal = row["balance"]
    dep = row["departure"].date() if isinstance(row["departure"], datetime) else row["departure"]
    if dep and dep < today and bal > TOL:
        out.append("Balance left after departure")
    if bal < -TOL:
        out.append("Paid more than charged")
    if row["has_master"] == "Y" and row["master_balance"] > TOL and row["member_balance"] <= TOL:
        out.append("Members paid, master unpaid")
    expected = row["gs_room_rev"] + row["gs_pkg_rev"]
    if expected > 0 and row["charges"] + TOL < expected and dep and dep < today:
        out.append("Charged less than the group statistics")
    if row["ar_invoices"] > row["ar_closed"]:
        out.append(f"City ledger open ({row['ar_invoices'] - row['ar_closed']} invoice(s))")
    if row["has_master"] != "Y":
        out.append("No master reservation")
    return out


def block_figures(ora, pg, d_from, d_to, code=None, bid=None):
    """Live from OPERA (slow for many blocks - the portal reads the copy in hotel.group_recon_figures instead)."""
    is_pay, is_ar, amounts = classification(ora, pg)
    binds = {"r": cur(), "d_from": d_from, "d_to": d_to}
    if code:
        binds["code"] = code
    if bid:
        binds["bid"] = bid
    with ora.cursor() as c:
        c.execute(block_sql(is_pay, is_ar, bool(code), bool(bid), amounts), **binds)
        rows = [dict(zip(FIELDS, r)) for r in c.fetchall()]
    for r in rows:
        for k in ("gs_room_rev", "gs_pkg_rev", "charges", "payments", "city_ledger", "master_balance", "member_balance"):
            r[k] = Decimal(str(r[k] or 0)).quantize(Decimal("0.01"))
        r["balance"] = r["charges"] - r["payments"] - r["city_ledger"]
        r["flags"] = flags(r)
    return rows


# ---------------------------------------------------------------- reviews
def log_entry(pg, user, area, action, ref, detail=""):
    with pg.cursor() as c:
        c.execute("INSERT INTO hotel.finance_entry_log (user_email, area, action, ref, detail) VALUES (%s,%s,%s,%s,%s)",
                  (user, area, action, str(ref), detail[:500]))


def current_reviews(pg, bids):
    if not bids:
        return {}
    with pg.cursor() as c:
        c.execute("""SELECT review_id, allotment_header_id, status, agreed_amount, reference, note, opera_charges,
                            opera_payments, opera_city_ledger, opera_balance, entered_by, entered_at, verify_result,
                            verify_note, verified_by, verified_at
                     FROM hotel.group_recon_reviews
                     WHERE resort = %s AND NOT superseded AND allotment_header_id = ANY(%s)""", (cur(), list(bids)))
        cols = [d[0] for d in c.description]
        return {r[1]: dict(zip(cols, r)) for r in c.fetchall()}


def review_state(rev, row):
    """What the review means now, including 'reopened' when OPERA's figures moved since the review."""
    if not rev:
        return "Not reviewed"
    moved = any(abs(Decimal(str(rev[k] or 0)) - row[f]) > TOL for k, f in
                (("opera_charges", "charges"), ("opera_payments", "payments"), ("opera_city_ledger", "city_ledger")))
    if moved:
        return "Reopened - OPERA figures changed since the review"
    if rev["verify_result"] == "Verified":
        return f"Verified: {rev['status']}"
    if rev["verify_result"] == "Rejected":
        return "Rejected - review again"
    return f"{rev['status']} - waiting for verification"


def add_review(pg, user, row, status, amount, reference, note):
    if status not in STATUSES:
        raise ValueError("Choose Reconciled, Query or Adjustment needed.")
    with pg.cursor() as c:
        c.execute("UPDATE hotel.group_recon_reviews SET superseded = true WHERE resort = %s AND allotment_header_id = %s "
                  "AND NOT superseded", (cur(), row["bid"]))
        c.execute("""INSERT INTO hotel.group_recon_reviews (resort, allotment_header_id, block_code, status, agreed_amount,
                       reference, note, opera_charges, opera_payments, opera_city_ledger, opera_balance, entered_by)
                     VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING review_id""",
                  (cur(), row["bid"], row["code"], status, amount, reference or None, note or None, row["charges"],
                   row["payments"], row["city_ledger"], row["balance"], user))
        rid = c.fetchone()[0]
    log_entry(pg, user, "group reconciliation", "review", rid, f"{row['code']}: {status}")
    pg.commit()
    return rid


def verify_review(pg, user, review_id, result, note):
    if result not in ("Verified", "Rejected"):
        raise ValueError("Choose Verified or Rejected.")
    with pg.cursor() as c:
        c.execute("SELECT entered_by, verified_by, superseded, block_code FROM hotel.group_recon_reviews "
                  "WHERE review_id = %s AND resort = %s", (review_id, cur()))
        r = c.fetchone()
        if not r or r[2]:
            raise ValueError("That review has been replaced - refresh the page.")
        if r[0] == user:
            raise ValueError("A review must be verified by a different person.")
        if r[1]:
            raise ValueError("Already verified.")
        c.execute("UPDATE hotel.group_recon_reviews SET verify_result = %s, verify_note = %s, verified_by = %s, "
                  "verified_at = now() WHERE review_id = %s", (result, note or None, user, review_id))
    log_entry(pg, user, "group reconciliation", result.lower(), review_id, r[3] or "")
    pg.commit()


# ---------------------------------------------------------------- commission
def rules(pg):
    with pg.cursor() as c:
        c.execute("""SELECT rule_id, rule_type, rule_key, rule_label, percent, basis, valid_from, valid_to, note,
                            entered_by, entered_at, verified_by, verified_at, ended_at
                     FROM hotel.commission_rules WHERE resort = %s ORDER BY ended_at NULLS FIRST, rule_type, rule_key,
                     valid_from DESC""", (cur(),))
        cols = [d[0] for d in c.description]
        return [dict(zip(cols, r)) for r in c.fetchall()]


def add_rule(pg, user, rule_type, key, label, percent, basis, valid_from, valid_to, note):
    if rule_type not in ("rate_code", "agent"):
        raise ValueError("Choose rate code or travel agent.")
    if not key:
        raise ValueError("Enter the rate code or the agent's OPERA profile id.")
    if basis not in ("net", "room", "gross"):
        raise ValueError("Choose what the percentage applies to.")
    with pg.cursor() as c:
        c.execute("""INSERT INTO hotel.commission_rules (resort, rule_type, rule_key, rule_label, percent, basis,
                       valid_from, valid_to, note, entered_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING rule_id""",
                  (cur(), rule_type, key.strip().upper() if rule_type == "rate_code" else key.strip(), label or None,
                   percent, basis, valid_from, valid_to, note or None, user))
        rid = c.fetchone()[0]
    log_entry(pg, user, "commission", "add rule", rid, f"{rule_type} {key} {percent}% {basis}")
    pg.commit()


def verify_rule(pg, user, rule_id):
    with pg.cursor() as c:
        c.execute("SELECT entered_by, verified_by FROM hotel.commission_rules WHERE rule_id = %s AND resort = %s",
                  (rule_id, cur()))
        r = c.fetchone()
        if not r:
            raise ValueError("Rule not found.")
        if r[0] == user:
            raise ValueError("A rule must be verified by a different person.")
        if r[1]:
            raise ValueError("Already verified.")
        c.execute("UPDATE hotel.commission_rules SET verified_by = %s, verified_at = now() WHERE rule_id = %s",
                  (user, rule_id))
    log_entry(pg, user, "commission", "verify rule", rule_id)
    pg.commit()


def end_rule(pg, user, rule_id):
    with pg.cursor() as c:
        c.execute("UPDATE hotel.commission_rules SET ended_by = %s, ended_at = now(), "
                  "valid_to = COALESCE(valid_to, CURRENT_DATE) WHERE rule_id = %s AND resort = %s AND ended_at IS NULL",
                  (user, rule_id, cur()))
    log_entry(pg, user, "commission", "end rule", rule_id)
    pg.commit()


def statements(pg, status=None, limit=20, offset=0):
    """One page of commission lines (open first) and the total number of lines for the filter."""
    where, args = "resort = %s" + (" AND status = %s" if status else ""), (cur(), status) if status else (cur(),)
    with pg.cursor() as c:
        c.execute(f"SELECT COUNT(*) FROM hotel.commission_statements WHERE {where}", args)
        total = c.fetchone()[0]
        c.execute(f"""SELECT line_id, booking_ref, resv_name_id, agent_name, arrival, nights, revenue, percent, commission,
                             source, status, note, entered_by, entered_at, paid_date, paid_reference, paid_by
                      FROM hotel.commission_statements WHERE {where}
                      ORDER BY (status = 'Paid'), arrival DESC NULLS LAST, line_id DESC
                      LIMIT {int(limit)} OFFSET {int(offset)}""", args)
        cols = [d[0] for d in c.description]
        return [dict(zip(cols, r)) for r in c.fetchall()], total


def match_booking(ora, ref):
    """OPERA reservation id for a confirmation number (anonymous id only), or None."""
    if not ref:
        return None
    with ora.cursor() as c:
        c.execute(f"SELECT MIN(RESV_NAME_ID) FROM {S}.RESERVATION_NAME WHERE cur() = :r AND CONFIRMATION_NO = :c",
                  r=cur(), c=ref.strip())
        x = c.fetchone()
        return x[0] if x else None


def _num(v, field, required=False):
    v = (v or "").strip().replace(",", "")
    if not v:
        if required:
            raise ValueError(f"{field} is required.")
        return None
    try:
        return Decimal(v)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"{field}: '{v}' is not a number.") from e


def _date(v, field, required=False):
    v = (v or "").strip()
    if not v:
        if required:
            raise ValueError(f"{field} is required.")
        return None
    for f in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%b-%Y", "%d-%b-%y"):
        try:
            return datetime.strptime(v, f).date()
        except ValueError:
            continue
    raise ValueError(f"{field}: '{v}' is not a date (use YYYY-MM-DD).")


def add_statement(pg, ora, user, f):
    ref = (f.get("booking_ref") or "").strip()
    if not ref:
        raise ValueError("Booking reference is required.")
    commission = _num(f.get("commission"), "Commission", True)
    resv = match_booking(ora, ref) if ora else None
    with pg.cursor() as c:
        c.execute("""INSERT INTO hotel.commission_statements (resort, booking_ref, resv_name_id, agent_name, arrival,
                       nights, revenue, percent, commission, source, note, entered_by)
                     VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING line_id""",
                  (cur(), ref, resv, (f.get("agent_name") or "").strip() or None, _date(f.get("arrival"), "Arrival"),
                   int(f["nights"]) if (f.get("nights") or "").strip().isdigit() else None,
                   _num(f.get("revenue"), "Revenue"), _num(f.get("percent"), "Percent"), commission,
                   (f.get("source") or "booking engine").strip()[:40], (f.get("note") or "").strip() or None, user))
        lid = c.fetchone()[0]
    log_entry(pg, user, "commission", "add line", lid, f"{ref} {commission}")
    return lid


CSV_HELP = ("Paste lines from the booking engine export, with a heading row. Columns recognised (any order, any case): "
            "booking ref / confirmation, agent / agency, arrival, nights, revenue / amount, percent / %, commission.")
CSV_NAMES = {"booking_ref": ("booking ref", "booking_ref", "reference", "confirmation", "confirmation no", "booking"),
             "agent_name": ("agent", "agency", "agent name", "travel agent"),
             "arrival": ("arrival", "arrival date", "check-in", "checkin"),
             "nights": ("nights", "los"),
             "revenue": ("revenue", "amount", "room revenue", "total"),
             "percent": ("percent", "%", "commission %", "rate %"),
             "commission": ("commission", "commission amount", "comm")}


def import_csv(pg, ora, user, text):
    """Add commission lines from pasted CSV. All lines or none: any error and nothing is saved."""
    rdr = csv.reader(io.StringIO(text.strip()))
    rows = [r for r in rdr if any(x.strip() for x in r)]
    if len(rows) < 2:
        raise ValueError("Paste a heading row and at least one line.")
    head = [h.strip().lower() for h in rows[0]]
    idx = {}
    for field, names in CSV_NAMES.items():
        for i, h in enumerate(head):
            if h in names:
                idx[field] = i
                break
    if "booking_ref" not in idx or "commission" not in idx:
        raise ValueError("The heading row needs at least a booking reference and a commission column.")
    added = 0
    try:
        for n, r in enumerate(rows[1:], start=2):
            f = {k: (r[i] if i < len(r) else "") for k, i in idx.items()}
            f["source"] = "booking engine"
            try:
                add_statement(pg, ora, user, f)
            except ValueError as e:
                raise ValueError(f"Line {n}: {e}") from e
            added += 1
        log_entry(pg, user, "commission", "import", added, f"{added} lines")
        pg.commit()
    except Exception:
        pg.rollback()
        raise
    return added


def set_statement(pg, user, line_id, action, paid_date=None, paid_ref=None, note=None):
    with pg.cursor() as c:
        if action == "paid":
            if not paid_ref:
                raise ValueError("Enter the payment reference.")
            c.execute("""UPDATE hotel.commission_statements SET status = 'Paid', paid_date = %s, paid_reference = %s,
                           paid_by = %s, paid_at = now() WHERE line_id = %s AND resort = %s AND status <> 'Cancelled'""",
                      (_date(paid_date, "Paid on") or date.today(), paid_ref, user, line_id, cur()))
        elif action in ("Disputed", "Cancelled", "Confirmed"):
            c.execute("""UPDATE hotel.commission_statements SET status = %s, note = COALESCE(%s, note), changed_by = %s,
                           changed_at = now() WHERE line_id = %s AND resort = %s AND status <> 'Paid'""",
                      (action, note or None, user, line_id, cur()))
        else:
            raise ValueError("Unknown action.")
    log_entry(pg, user, "commission", action.lower(), line_id, paid_ref or note or "")
    pg.commit()


def default_period():
    t = date.today()
    return t - timedelta(days=60), t + timedelta(days=14)


def metabase_sql(ora, pg, from_line, to_line):
    """The same figures and checks for the Reports menu (Metabase native SQL on 'OPERA Live'; filters date_from,
    date_to, block). Each date line must stay alone on its line."""
    is_pay, is_ar, amounts = classification(ora, pg)
    inner = block_sql(is_pay, is_ar, amounts=amounts).replace(
        "WHERE h.RESORT = :r AND TRUNC(h.END_DATE) >= :d_from AND TRUNC(h.BEGIN_DATE) <= :d_to ",
        f"WHERE h.RESORT = {PROP}\n  [[AND UPPER(h.ALLOTMENT_CODE) = UPPER({{{{block}}}})]]\n"
        f"  AND TRUNC(h.END_DATE) >=\n{from_line}\n  AND TRUNC(h.BEGIN_DATE) <=\n{to_line}\n")
    inner = inner.replace(":r", PROP)
    inner = inner[:inner.rindex("ORDER BY")]
    return f"""SELECT x.CODE AS "Block code", x.DESCR AS "Block name", x.ST AS "OPERA status", x.ARR AS "Arrival",
       x.DEP AS "Departure", x.MEMBERS AS "Reservations", x.GS_NIGHTS AS "Group stats room nights",
       x.GS_RR + x.GS_PR AS "Group stats revenue", x.CHARGES AS "Charges", x.PAYMENTS AS "Payments",
       x.CITY_LEDGER AS "Moved to city ledger", x.CHARGES - x.PAYMENTS - x.CITY_LEDGER AS "Balance",
       x.MASTER_BAL AS "Master balance", x.MEMBER_BAL AS "Members balance",
       x.AR_INV - x.AR_CLOSED AS "Open city-ledger invoices",
       TRIM(BOTH ' ' FROM
         CASE WHEN x.DEP < TRUNC(SYSDATE) AND x.CHARGES - x.PAYMENTS - x.CITY_LEDGER > 1 THEN 'Balance after departure. ' END ||
         CASE WHEN x.CHARGES - x.PAYMENTS - x.CITY_LEDGER < -1 THEN 'Paid more than charged. ' END ||
         CASE WHEN x.HAS_MASTER = 'Y' AND x.MASTER_BAL > 1 AND x.MEMBER_BAL <= 1 THEN 'Members paid, master unpaid. ' END ||
         CASE WHEN x.DEP < TRUNC(SYSDATE) AND x.GS_RR + x.GS_PR > 0 AND x.CHARGES + 1 < x.GS_RR + x.GS_PR
              THEN 'Charged less than the group statistics. ' END ||
         CASE WHEN x.AR_INV > x.AR_CLOSED THEN 'City ledger open. ' END ||
         CASE WHEN x.HAS_MASTER <> 'Y' THEN 'No master reservation.' END) AS "Checks"
FROM ({inner}) x
ORDER BY x.DEP DESC, x.CODE"""


# ---------------------------------------------------------------- copy for a fast portal
COPY_COLS = ("allotment_header_id", "block_code", "block_name", "opera_status", "arrival", "departure", "has_master",
             "members", "gs_nights", "gs_room_rev", "gs_pkg_rev", "charges", "payments", "city_ledger", "master_balance",
             "member_balance", "ar_invoices", "ar_closed", "balance", "flags")


def save_copy(pg, rows):
    """Upsert OPERA's figures per block into hotel.group_recon_figures (with the time they were read)."""
    with pg.cursor() as c:
        for r in rows:
            vals = (cur(), r["bid"], r["code"], r["name"], r["status"], r["arrival"], r["departure"], r["has_master"],
                    r["members"], r["gs_nights"], r["gs_room_rev"], r["gs_pkg_rev"], r["charges"], r["payments"],
                    r["city_ledger"], r["master_balance"], r["member_balance"], r["ar_invoices"], r["ar_closed"],
                    r["balance"], " | ".join(r["flags"]))
            c.execute(f"""INSERT INTO hotel.group_recon_figures (resort, {', '.join(COPY_COLS)}, refreshed_at)
                          VALUES ({', '.join(['%s'] * (len(COPY_COLS) + 1))}, now())
                          ON CONFLICT (resort, allotment_header_id) DO UPDATE SET
                          {', '.join(f'{k} = EXCLUDED.{k}' for k in COPY_COLS[1:])}, refreshed_at = now()""", vals)
    pg.commit()


def load_copy(pg, d_from, d_to, code=None, bid=None):
    """Blocks from the copy, in the same shape as block_figures (fast)."""
    where, args = ["resort = %s"], [cur()]
    if bid:
        where.append("allotment_header_id = %s")
        args.append(bid)
    elif code:      # looking for a group: any dates, part of the code or the name
        where.append("(block_code ILIKE %s OR block_name ILIKE %s)")
        args += [f"%{code.strip()}%", f"%{code.strip()}%"]
    else:
        where += ["departure >= %s", "arrival <= %s"]
        args += [d_from, d_to]
    with pg.cursor() as c:
        c.execute(f"SELECT {', '.join(COPY_COLS)}, refreshed_at FROM hotel.group_recon_figures WHERE {' AND '.join(where)} "
                  "ORDER BY departure DESC, block_code", args)
        out = []
        for v in c.fetchall():
            r = dict(zip(("bid", "code", "name", "status", "arrival", "departure", "has_master", "members", "gs_nights",
                          "gs_room_rev", "gs_pkg_rev", "charges", "payments", "city_ledger", "master_balance",
                          "member_balance", "ar_invoices", "ar_closed", "balance", "flags", "refreshed_at"), v))
            r["flags"] = [x for x in (r["flags"] or "").split(" | ") if x]
            out.append(r)
        return out


def refresh_block(ora, pg, bid):
    """Read one block live from OPERA (seconds), update the copy, return it."""
    rows = block_figures(ora, pg, date(2000, 1, 1), date(2100, 1, 1), bid=bid)
    if rows:
        save_copy(pg, rows)
    return load_copy(pg, None, None, bid=bid)[0] if rows else None


def block_choices(pg, limit=3000):
    """(code, name, arrival, departure) of every block in the copy - newest first - for the search box."""
    with pg.cursor() as c:
        c.execute("SELECT block_code, block_name, arrival, departure FROM hotel.group_recon_figures WHERE resort = %s "
                  "AND block_code IS NOT NULL ORDER BY arrival DESC LIMIT %s", (cur(), limit))
        return c.fetchall()
