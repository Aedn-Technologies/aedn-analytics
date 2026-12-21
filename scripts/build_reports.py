"""Build the Reports menu in Metabase: one click opens each report, with its own date filters.

Two kinds of report:
  * Live from OPERA (Arrivals, In-house, Departures, Deposit Ledger, Room Status, Out of Order):
    Metabase reads OPERA directly through the read-only account each time the report is opened.
    Guest names appear on screen only - they are never copied into the analytics database.
  * Warehouse (Managers Report, Statistics Matrix, Revenue by Market Code, Booking Pace,
    History & Forecast): from the night-audit data already loaded.

Only reports whose OPERA tables are readable are built; the rest show on the menu as "coming next"
with the reason. Re-running archives the previous build (recoverable from Metabase Trash).

    python build_reports.py
Asks for your Metabase admin e-mail and password (typed locally, not stored).

First time only, for the live reports: Metabase (free edition) needs Oracle's driver file.
Put ojdbc8.jar in a folder named "plugins" next to metabase.jar and restart Metabase.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

import build_dashboard as bd
import build_progress
from common import BASE_DIR, oracle_connect, pg_connect
import currency
import recon
import live_reports as L
from version import FOOTER, VERSION

import settings as APPSET  # v9
COLL = APPSET.reports_collection()
COLL_LIVE = "Guest lists - live from OPERA"
PARTS = "Report parts (no need to open)"
# reports grouped by who may see them - Metabase permissions are set per collection
SENSITIVITY = {
    "Front office - guest names": {"arrivals", "inhouse", "departures", "rooming", "cancellations", "noshows",
                                   "birthdays", "toprepeat", "directrepeat", "accompanylive", "notes", "attendants", "groupsinhouse",
                                   "dupprofiles", "specials", "inhouseacct"},
    "Front office - guest contact": {"guestcomms"},   # 9.2.28: e-mail addresses - concierge and front office managers only
    "Finance": {"grouprecon", "grouprecon_reviews", "commission", "trialbal", "cashier", "taxcollected", "nightaudit", "deposits", "flashcheck",
                "araging", "comps", "coverage", "integrity", "rateoverrides", "credits", "payments", "channelvalue"},
    "Security and systems": {"roomkeys", "useraccounts", "changes", "upgradelog", "roommoves"},
    "Operations": {"rooms", "maintenance", "workorders", "upgrades", "opsforecast", "occforecast", "occweekly"},   # rooms and engineering, no revenue
}
# v9.2: the menu sections and Print portal tabs, by what staff do (was by the order reports were added). Each report is
# in exactly one; permissions are separate (SENSITIVITY). (section heading, short tab name, report keys)
TABS = [
    ("Front desk", "Front desk", ["arrivals", "inhouse", "departures", "notes", "specials", "rooming", "cancellations",
                                  "noshows", "birthdays", "accompanylive", "groupsinhouse", "inhouseacct", "specialcodes", "guestcomms"]),
    ("Guests and loyalty", "Guests & loyalty", ["toprepeat", "directrepeat", "repeat", "guestloyalty", "stay", "accompany",
                                                "dupprofiles"]),
    ("Revenue and forecast", "Revenue & forecast", ["managers", "overview", "statmatrix", "market", "pace", "pickup", "histfc",
                                                    "fcchanges", "fcmix", "dowocc", "outlook", "extras", "specialstats"]),
    ("Rates", "Rates", ["ratecodeperf", "ratecodes", "dailyrates", "raterestrictions", "netrate"]),
    ("Groups and partners", "Groups & partners", ["blocks", "groupquote", "cutoff", "window", "cancels"]),
    ("Finance", "Finance", ["deposits", "coverage", "araging", "trialbal", "cashier", "taxcollected", "nightaudit", "comps",
                            "grouprecon", "grouprecon_reviews", "commission", "integrity", "rateoverrides", "credits",
                            "payments", "channelvalue", "flashcheck"]),
    ("Rooms and housekeeping", "Rooms & housekeeping", ["rooms", "maintenance", "ooolost", "upgrades", "workorders",
                                                        "attendants", "upgradelog", "roommoves", "occforecast", "occweekly",
                                                        "opsforecast"]),
    ("Monthly reports", "Monthly", ["mregion", "mcountry", "msource", "stays", "mroomtype", "mupgrades", "musa"]),
    ("Security and audit", "Security & audit", ["roomkeys", "changes", "useraccounts"]),
]
TAB_OF = {k: name for name, _short, keys in TABS for k in keys}
TAB_ORDER = [name for name, _s, _k in TABS]
TAB_POS = {k: n for _name, _s, keys in TABS for n, k in enumerate(keys)}

GENERAL = "Revenue and performance"    # every other report (figures only, no names); was "General"
LEGACY_COLLS = ["General"]             # older folder: its pages are moved (same links), then it is archived


def sensitivity(key):
    return next((name for name, keys in SENSITIVITY.items() if key in keys), GENERAL)            # tables/charts each report is made of; kept out of sight
MENU = APPSET.reports_menu()
DPREFIX = "Report | "
CPREFIX = f"{APPSET.build_target() or APPSET.default_code()} R | "   # v9: per property build
LIVE_DB = os.getenv("MB_LIVE_DATABASE_NAME", "OPERA Live (read-only)")
MONEY2 = bd.MONEY2   # currency code in the heading: "Room revenue (USD)"
MONEY0 = bd.MONEY0
INT = {"decimals": 0}
PCT1 = {"suffix": "%", "decimals": 1}
PCT2 = {"suffix": "%", "decimals": 2}
api, items, cols = bd.api, bd.items, bd.cols


# ----------------------------------------------------------------- Metabase setup
def find_collection(name, parent=None):
    for c in items(api("GET", "/api/collection")):
        if c.get("name") == name and not c.get("archived") and not c.get("personal_owner_id"):
            if parent and not str(c.get("location", "")).endswith(f"/{parent}/"):
                continue
            return c["id"]
    return None


def collection(name, parent=None):
    for c in items(api("GET", "/api/collection")):
        if c.get("name") == name and not c.get("archived"):
            if parent and not str(c.get("location", "")).endswith(f"/{parent}/"):
                continue
            return c["id"]
    body = {"name": name, "color": bd.TY, "description": "Built by build_reports.py"}
    if parent:
        body["parent_id"] = parent
    return api("POST", "/api/collection", body)["id"]


EXISTING = {}   # report page name -> id of the page from the previous build (reused, so links stay the same)
CARDS = {}      # card name -> id from the previous build (updated in place: far fewer Metabase calls than re-creating)


def archive_previous(*colls):
    n = 0
    for coll in colls:
        for it in items(api("GET", f"/api/collection/{coll}/items")):
            name = it.get("name", "")
            if it.get("model") == "dashboard" and (name.startswith(DPREFIX) or name == MENU):
                if name in EXISTING:          # duplicate from an older build
                    api("PUT", f"/api/dashboard/{it['id']}", {"archived": True}); n += 1
                else:
                    EXISTING[name] = it["id"]
            elif it.get("model") == "card" and name.startswith(CPREFIX):
                if name in CARDS:             # duplicate: keep one
                    api("PUT", f"/api/card/{it['id']}", {"archived": True}); n += 1
                else:
                    CARDS[name] = it["id"]
    if n:
        print(f"Archived {n} duplicate items from earlier builds (recoverable from Metabase Trash).")


def live_database():
    """The read-only OPERA connection in Metabase; created on first run. None if Metabase cannot reach Oracle."""
    for db in items(api("GET", "/api/database")):
        if db["name"].strip().lower() == LIVE_DB.lower():
            return db["id"]
    need = ["ORACLE_HOST", "ORACLE_PORT", "ORACLE_SERVICE", "ORACLE_USER", "ORACLE_PASSWORD"]
    if any(not __import__("common").setting(k) for k in need):
        print("  (note) Oracle settings missing in .env - live reports skipped.")
        return None
    body = {"engine": "oracle", "name": LIVE_DB,
            "details": {"host": os.getenv("ORACLE_HOST"), "port": int(os.getenv("ORACLE_PORT")),
                        "service-name": os.getenv("ORACLE_SERVICE"), "user": os.getenv("ORACLE_USER"),
                        "password": __import__("common").setting("ORACLE_PASSWORD"), "ssl": False,
                        "schema-filters-type": "inclusion", "schema-filters-patterns": L.S},
            # never scan column values: Metabase must not cache guest names for filter drop-downs
            "is_full_sync": False, "is_on_demand": False, "auto_run_queries": True}
    r = api("POST", "/api/database", body, fail_ok=True)
    if r and r.get("id"):
        print(f"  + Metabase connection '{LIVE_DB}' (read-only account, value scanning off)")
        return r["id"]
    print("\n  Live reports skipped: Metabase could not connect to OPERA.\n"
          "  Usual cause: the Oracle driver is missing. Download ojdbc8.jar (Oracle JDBC driver), put it in a\n"
          "  folder named 'plugins' next to metabase.jar, restart Metabase, then run build_reports.py again.\n")
    return None


# ----------------------------------------------------------------- report definitions
class Report:
    def __init__(self, key, title, group, desc, *, live=False, needs=(), params=(), cards=(), missing=None,
                 restricted=False):
        self.key, self.title, self.group, self.desc = key, title, group, desc
        self.restricted = restricted   # warehouse report kept in the restricted (live) collection
        self.live, self.needs, self.params, self.cards = live, list(needs), list(params), list(cards)
        self.missing = missing   # reason it cannot be built yet
        self.url = None


def card(title, sql, colfmt=None, desc=None, w=24, h=14, display="table", totals=True, chart=None, table=True):
    """totals: print_report.py adds a totals row (sums of counts and money; never rates or percentages).
    chart: ch(...) - a chart drawn from this card's data (Metabase and the printed PDF); table=False = chart only."""
    return {"title": title, "sql": sql.strip(), "colfmt": colfmt or {}, "desc": desc, "w": w, "h": h, "display": display,
            "totals": totals, "chart": chart, "table": table}


# Colours (validated default palette, light mode): this year blue, comparison neutral grey, forecast orange
C_TY, C_LY, C_FC, C_ALT = "#257de0", "#A7B4C2", "#f47230", "#00b894"


def ch(kind, x, y, title, series=None, agg=None, colors=None, fmt=None, top=None, stack=False):
    """kind: line | bar | hbar.  y: list of measures (one axis only).  series: column whose values become the
    lines (e.g. Actual / Forecast).  agg: 'sum' or 'count' -> the card's rows are grouped by x first.
    colors: {measure or series value: hex}.  fmt: Metabase/print number format for the measures.  top: keep the N largest.
    stack: bars stacked (only when the measures add up to a whole, e.g. picked up + still in blocks = held)."""
    return {"kind": kind, "x": x, "y": list(y), "title": title, "series": series, "agg": agg,
            "colors": colors or {}, "fmt": fmt or {}, "top": top, "stack": stack}


def chart_sql(c):
    """SQL behind a chart: the card's own query, or grouped by the chart's x when agg is set."""
    spec = c["chart"]
    if not spec.get("agg"):
        return c["sql"]
    meas = (", ".join(f'SUM(q."{m}") AS "{m}"' for m in spec["y"]) if spec["agg"] == "sum"
            else f'COUNT(*) AS "{spec["y"][0]}"')
    lim = spec.get("top")
    order = 'ORDER BY 2 DESC' if spec["kind"] in ("bar", "hbar") else "ORDER BY 1"
    return f'SELECT q."{spec["x"]}", {meas}\nFROM (\n{c["sql"]}\n) q\nGROUP BY q."{spec["x"]}"\n{order}' + (
        f"\nFETCH FIRST {int(lim)} ROWS ONLY" if lim else "")


def opt(tag, default_sql):
    """A value line for a date filter: the chosen date, or the default when the filter is empty.
    Must stay alone on its line (the -- comments out the default)."""
    return f"[[{{{{{tag}}}}} --]] {default_sql}"


def load_source_map():
    """{source_code: (category, groups_override)} from the warehouse; empty if unreachable."""
    try:
        from common import pg_connect
        with pg_connect() as pg, pg.cursor() as c:
            c.execute("SELECT source_code, category, COALESCE(groups_override, TRUE) FROM hotel.source_category_map")
            return {r[0]: (r[1], r[2]) for r in c.fetchall()}
    except (Exception, SystemExit):  # noqa: BLE001 - warehouse settings missing or unreachable
        return {}


TRUE_NOTE = ("True revenue = the nightly rate for each paid night (includes the $4 GCT); untaxed rate codes "
             "(setting untaxed_rate_codes, e.g. GRP26NET20) use posted room revenue. Posted room revenue = OPERA "
             "room revenue after tax.")


def load_untaxed():
    try:
        from common import pg_connect
        with pg_connect() as pg, pg.cursor() as c:
            c.execute("SELECT rate_code FROM reporting.v_rpt_untaxed_codes")
            return [r[0] for r in c.fetchall()]
    except (Exception, SystemExit):  # noqa: BLE001
        return ["GRP26NET20"]


FY_MONTHS = APPSET.fy_months()    # fiscal-year order of the main property, e.g. Jun..May or Apr..Mar (setup step 6)


def month_ctx(tag="report_date"):
    """CTE p: the chosen month (default: the month of the last closed night), its fiscal year, and last year's."""
    return f"""p AS (
  SELECT m, fy, (m - INTERVAL '1 year')::date AS m_ly, (fy - INTERVAL '1 year')::date AS fy_ly
  FROM (SELECT date_trunc('month',
{opt(tag, "(CURRENT_DATE - 1)")}
        )::date AS m) a
  CROSS JOIN LATERAL (SELECT hotel.fy_start(a.m) AS fy) b      -- the property's own fiscal year (setup step 6)
)"""


def fy_grid(expr="x.paid_room_nights"):
    cols = ",\n       ".join(f"SUM({expr}) FILTER (WHERE x.month = (p.fy + INTERVAL '{i} month')::date) AS \"{lab}\""
                              for i, lab in enumerate(FY_MONTHS))
    return cols + f",\n       SUM({expr}) AS \"FY total\""


# a short explanation for every table and chart that had none (shown above it in Metabase and in the PDF)
CARD_DESC = {
    ("managers", "Managers Report"): "OPERA's Manager Report figures for the business date: the day, month to date and "
        "year to date, each with last year.",
    ("statmatrix", "Statistics matrix"): "Room nights and revenue by month, market, rate code, room type and country, with "
        "cancellations and no-shows. Use the filters to narrow it.",
    ("market", "By market code - period total"): "Each market code over the whole period: room nights, average rate and "
        "revenue by type.",
    ("market", "By market code and stay date"): "The same figures night by night for each market code.",
    ("pace", "Pace by stay date"): "Rooms and revenue on the books for each night, against the same night last year at "
        "the same point before arrival.",
    ("stay", "By market - stay length, guests and lead time"): "For each market: reservations, average length of stay, "
        "guests per reservation, how many days ahead they booked and room revenue.",
    ("window", "Room nights by booking window"): "How far ahead guests booked, in bands, with each band's share of room "
        "nights.",
    ("window", "Lead time by booking source"): "Average and median days between booking and arrival for each booking "
        "source, and the share booked within 30 days.",
    ("window", "Lead time by travel agent (25 largest)"): "The same lead-time figures for the 25 travel agents and "
        "companies with the most reservations.",
    ("cancels", "By travel agent / company (5+ reservations)"): "Partners with 5 or more reservations in the period: how "
        "many cancelled or did not show, the nights and revenue lost and how close to arrival they cancelled.",
    ("cancels", "By booking source"): "Cancellations and no-shows for each booking source.",
    ("ooolost", "Full nights with rooms out of order"): "Nights when the hotel was full while rooms were out of order, "
        "valued at that night's average rate.",
    ("upgrades", "Upgrade nights by month"): "Room nights stayed in a better room type than booked, by month.",
    ("mregion", "Paid occupancy"): "Available and paid room nights for the month and the year to date.",
    ("mregion", "European countries"): "Paid room nights from each European country: the month, year to date and year to "
        "date last year.",
    ("msource", "By type"): f"Paid room nights by booking type for each month of the fiscal year ({APPSET.fy_span()}), with the "
        "year's total, share and true revenue.",
    ("mupgrades", "By booking type"): "Room nights for each booking type and how many stayed in a different room type "
        "from the one booked.",
    ("mupgrades", "Booked type to stayed type"): "Each booked-to-stayed room type pair with its room nights and revenue.",
    ("musa", "By state"): "Paid room nights from each US state, month by month across the fiscal year.",
    ("overview", "Occupancy - last 30 nights and forecast"): "Actual occupancy for the last 30 nights, then the forecast "
        "for the nights ahead.",
    ("overview", "On the books vs same time last year - next 13 weeks"): "Rooms on the books for each of the next 13 weeks "
        "against what was on the books at the same point last year.",
    ("overview", "Room revenue by month vs last year"): "Room revenue for each month against the same month last year.",
    ("overview", "Revenue by market - this month"): "Total revenue by market for the current month.",
    ("repeat", "Loyalty bands - visit number of each stay"): "Stays grouped by the guest's visit number (1st, 2nd, 3rd...): "
        "guests, stays, room nights and revenue per guest night.",
    ("roomkeys", "Keys by user and workstation"): "Keys made by each user at each workstation, and how many have a check "
        "to look at.",
    ("roomkeys", "Keys to check"): "Keys that need a look, for example made outside the guest's stay or for more keys "
        "than usual. The Check column says why.",
    ("netrate", "By booking source"): "For each booking source: the total rate, tax, package food and other, commission "
        "and what the hotel keeps per paid room night.",
    ("netrate", "By travel agent / company - 30 largest"): "The same breakdown for the 30 largest travel agents and "
        "companies.",
    ("netrate", "By market code"): "The same breakdown for each market code.",
    ("grouprecon_reviews", "Reviews"): "Each group reconciliation review: result, agreed amount, OPERA figures at the "
        "time, who entered it and who verified it.",
    ("commission", "By travel agent"): "Commission lines for each travel agent: revenue, commission due, paid and "
        "outstanding.",
    ("commission", "By arrival month"): "Commission due, paid and outstanding by the guests' arrival month.",
    ("commission", "Open lines (confirmed or disputed)"): "Commission lines not yet paid, with their status, note and "
        "whether OPERA agrees.",
    ("payments", "By method"): "Money received in the period for each payment method: number of payments and amount.",
    ("payments", "By month"): "Money received each month by payment method.",
    ("payments", "By payment code"): "Each OPERA payment code with its method, number of payments and amount received.",
    ("pickup", "Net pickup per day - last 30 days"): "Rooms booked and cancelled on each of the last 30 days, and the net "
        "change in rooms and revenue.",
    ("fcmix", "By market"): "Rooms and revenue on the books for the period by market, against the same time last year, "
        "with each market's share and average rate.",
    ("fcmix", "Market by room type"): "The same figures split by room type within each market.",
    ("channelvalue", "By channel - stayed, last 12 months"): "For each channel over the last 12 months: room nights, gross "
        "and net room revenue, commission and the average rate before and after commission.",
    ("ratecodeperf", "On the books - next 6 months"): "Each rate code's room nights, revenue, average rate, share, "
        "reservations, average stay and booking lead time for the next 6 months.",
    ("ratecodeperf", "By room type - fiscal year to date"): "Room nights, revenue and average rate by room type for the "
        "fiscal year to date, and how many rate codes were used.",
    ("raterestrictions", "Summary - days restricted"): "For each room type and restriction: how many days it applies and "
        "the first and last day.",
    ("outlook", "Headline figures"): "The main measures now against the comparison period, with the change and a note.",
    ("outlook", "Room revenue by month - actual, forecast, last year, budget"): "Room revenue for each month of the fiscal "
        "year: actual for closed months and forecast for the rest, against last year and budget.",
}


def reports(probe):
    bd_ora = f"TRUNC({L.BUSINESS_DATE})"
    srcmap = load_source_map()
    guest_fmt = {"Rate": MONEY2, "Nights": INT, "Adults": INT, "Children": INT}
    rs = []

    # ---------------- Front office (live) ----------------
    arr_show, dep_show = "Expected and checked in|All incl. checked out", "All|Not yet left|Checked out"
    for key, title, desc, params in [
        ("arrivals", "Arrivals", "Everyone arriving on the chosen date (today if empty): name, VIP, ETA, room, rate, "
                                 "agent / company. Status shows who is still expected and who has checked in. Guests "
                                 "who have already checked out are left out (Show = All incl. checked out lists them; "
                                 "check-outs are in the Departures report).",
         [("report_date", "Date", "date"), ("show", "Show", "list:" + arr_show)]),
        ("inhouse", "Guests in house", "Everyone checked in right now, by room.", []),
        ("departures", "Departures", "Everyone leaving on the chosen date (today if empty), by room: guests still due "
                                     "out and guests already checked out. Show = Not yet left or Checked out narrows the list.",
         [("report_date", "Date", "date"), ("show", "Show", "list:" + dep_show)])]:
        miss = probe.missing(*L.NEEDS[key])
        line = opt("report_date", bd_ora)
        show = opt("show", "'" + (arr_show if key == "arrivals" else dep_show).split("|")[0] + "'") if key != "inhouse" else None
        rs.append(Report(key, title, "Front office - live from OPERA", desc, live=True, params=params,
                         missing=f"needs read access to {', '.join(miss)}" if miss else None,
                         cards=[] if miss else [card(title, L.guest_list_sql(probe, key, line, show), guest_fmt,
                                                     "One row per guest. To print: Print portal or Control Panel - "
                                                     "Print a report.")]))
    miss = probe.missing(*L.NEEDS["deposits"])
    rs.append(Report("deposits", "Deposit Ledger", "Finance", "Deposit postings between two business dates (today if "
                     "empty) and deposits held for guests not yet arrived.", live=True,
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")],
                     missing=f"needs read access to {', '.join(miss)}" if miss else None,
                     cards=[] if miss else [
                         card("Deposit ledger postings", L.deposit_sql(probe, opt("date_from", bd_ora), opt("date_to", bd_ora)),
                              {"Deposit ledger debit": MONEY2, "Deposit ledger credit": MONEY2},
                              "Debit = deposit used or refunded; credit = deposit received.", 24, 10),
                         card("Deposits held - guests not yet arrived", L.open_deposits_sql(probe), {"Deposit held": MONEY2},
                              "Balance of the deposit ledger per reservation still to arrive.", 24, 10)]))
    miss = probe.missing(*L.NEEDS["rooms"])
    rs.append(Report("rooms", "Room Status", "Rooms", "Every room's status right now: clean / dirty / inspected, "
                     "out of order, vacant / occupied.", live=True,
                     missing=f"needs read access to {', '.join(miss)}" if miss else None,
                     cards=[] if miss else [card("Room status now", L.room_status_sql(probe), {}, None, 24, 16, totals=False)]))
    miss = probe.missing(*L.NEEDS["maintenance"])
    rs.append(Report("maintenance", "Out of Order / Out of Service", "Rooms",
                     "Rooms out of order or out of service from the chosen date (today if empty), with reason and remarks.",
                     live=True, params=[("date_from", "From", "date")],
                     missing=f"needs read access to {', '.join(miss)}" if miss else None,
                     cards=[] if miss else [card("Out of order / out of service", L.maintenance_sql(probe, opt("date_from", bd_ora)),
                                                 {"Days": INT}, None, 24, 12)]))

    # ---------------- Warehouse ----------------
    fl_date = f"(SELECT MAX(business_date) FROM reporting.v_flash WHERE business_date <=\n{opt('report_date', 'CURRENT_DATE')}\n)"
    rs.append(Report("managers", "Managers Report", "Revenue and statistics",
                     "The Manager Flash for a business date (latest if empty): day, month and year to date vs last year.",
                     params=[("report_date", "Business date", "date")],
                     cards=[card("Managers Report", f"""
SELECT label AS "Description", day_ty AS "Day", mtd_ty AS "MTD", ytd_ty AS "YTD",
       day_ly AS "Day LY", mtd_ly AS "MTD LY", ytd_ly AS "YTD LY", section AS "Section", business_date AS "Business date"
FROM reporting.v_flash WHERE business_date = {fl_date}
ORDER BY line_order""", {k: {"decimals": 2} for k in ("Day", "MTD", "YTD", "Day LY", "MTD LY", "YTD LY")}, None, 24, 18,
                                 totals=False)]))

    # v9.2.1: why the flash revenue lines do not add up to OPERA's Total Revenue, code by code (no SQL needed)
    fc_codes = f"""WITH d AS (SELECT {fl_date} AS bd),
codes AS (
  SELECT f.trx_code, MAX(f.description) AS description, MAX(f.trx_type) AS trx_type,
         SUM(f.amount) FILTER (WHERE f.period = 'DAY' AND f.yr = 0) AS day_amount,
         SUM(f.amount) FILTER (WHERE f.period = 'MTD' AND f.yr = 0) AS mtd_amount,
         SUM(f.amount) FILTER (WHERE f.period = 'YTD' AND f.yr = 0) AS ytd_amount
  FROM hotel.v_flash_fin_all f JOIN d ON f.business_date = d.bd
  GROUP BY f.trx_code),
st AS (
  SELECT c.*, m.flash_line,
         CASE WHEN c.trx_type IS DISTINCT FROM 'REVENUE'
                   AND m.flash_line IS DISTINCT FROM 'Refunds & paid-outs (not revenue)' THEN 'Not a revenue type - left out'
              WHEN l.key IS NULL THEN 'Mapped to a line that is not on the flash - lost'
              WHEN m.flash_line = 'Refunds & paid-outs (not revenue)' THEN 'Refund - in OPERA Total Revenue, shown apart'
              WHEN l.section <> 'Revenue' THEN 'On a line outside Revenue'
              WHEN m.flash_line IS NULL AND c.trx_code !~ '^8' THEN 'Not mapped - counted in Other revenue'
              ELSE 'On the flash' END AS status
  FROM codes c
  LEFT JOIN hotel.flash_revenue_map m ON m.trx_code = c.trx_code
  LEFT JOIN hotel.flash_layout l ON l.source = 'FIN'
       AND l.key = COALESCE(m.flash_line, CASE WHEN c.trx_code ~ '^8' THEN 'Taxes' ELSE 'Other revenue (codes not mapped)' END))"""
    fc_summary = fc_codes + """
SELECT x.item AS "Item", x.day AS "Day", x.mtd AS "MTD", x.ytd AS "YTD" FROM (
  SELECT 1 AS o, 'OPERA Total Revenue (Manager Report)' AS item, t.day_ty AS day, t.mtd_ty AS mtd, t.ytd_ty AS ytd
  FROM reporting.v_flash t JOIN d ON t.business_date = d.bd WHERE t.label = 'Total Revenue'
  UNION ALL
  SELECT 2, 'Flash revenue lines added up', SUM(v.day_ty), SUM(v.mtd_ty), SUM(v.ytd_ty)
  FROM reporting.v_flash v JOIN d ON v.business_date = d.bd WHERE v.section = 'Revenue' AND v.label <> 'Total Revenue'
  UNION ALL
  SELECT 3, 'Refunds & paid-outs (in OPERA Total Revenue, shown apart on the flash)', v.day_ty, v.mtd_ty, v.ytd_ty
  FROM reporting.v_flash v JOIN d ON v.business_date = d.bd WHERE v.label = 'Refunds & paid-outs (not revenue)'
  UNION ALL
  SELECT 4, 'Difference (should be 0.00)', c.day_difference, c.mtd_difference, c.ytd_difference
  FROM reporting.v_flash_check c JOIN d ON c.business_date = d.bd
  UNION ALL
  SELECT 5, 'Explained by the codes below (left out or lost)', SUM(day_amount), SUM(mtd_amount), SUM(ytd_amount)
  FROM st WHERE status IN ('Not a revenue type - left out', 'Mapped to a line that is not on the flash - lost',
                           'On a line outside Revenue')
) x ORDER BY x.o"""
    fc_list = fc_codes + """
SELECT status AS "Status", trx_code AS "Code", description AS "Description", trx_type AS "Type",
       flash_line AS "Mapped to", day_amount AS "Day", mtd_amount AS "MTD", ytd_amount AS "YTD"
FROM st WHERE status NOT IN ('On the flash', 'Refund - in OPERA Total Revenue, shown apart')
  AND (COALESCE(day_amount, 0) <> 0 OR COALESCE(mtd_amount, 0) <> 0 OR COALESCE(ytd_amount, 0) <> 0)
ORDER BY status, ABS(COALESCE(ytd_amount, 0)) DESC"""
    fc_fmt = {k: {"decimals": 2} for k in ("Day", "MTD", "YTD")}
    rs.append(Report("flashcheck", "Flash Revenue Check by Code", "Finance",
                     "Why the flash revenue lines do not add up to OPERA's Total Revenue: the difference, and every "
                     "revenue code that is left out, lost on a line the flash does not have, or not mapped. Latest flash "
                     "if no date is chosen.",
                     params=[("report_date", "Business date", "date")],
                     cards=[card("Totals", fc_summary, fc_fmt,
                                 "Difference = OPERA Total Revenue minus the flash revenue lines and the refunds shown apart. "
                                 "When the codes below explain it, fix their mapping in hotel.flash_revenue_map.", 24, 5, totals=False),
                            card("Codes not counted correctly", fc_list, fc_fmt,
                                 "Not a revenue type: OPERA posts it as revenue but the Financial report marks it "
                                 "otherwise. Lost: mapped to a line name the flash does not have (e.g. renamed). Not "
                                 "mapped: counted, but under Other revenue - assign it to its line.", 24, 10)]))

    period = ("business_date >=\n" + opt("date_from", "date_trunc('month', CURRENT_DATE - 1)::date") +
              "\n  AND business_date <=\n" + opt("date_to", "CURRENT_DATE") + "\n")
    rev_fmt = {"Room revenue": MONEY0, "Food revenue": MONEY0, "Other revenue": MONEY0, "Total revenue": MONEY0,
               "Room nights": INT, "Avg rate": MONEY2}
    rs.append(Report("statmatrix", "Statistics Matrix", "Revenue and statistics",
                     "Room nights and revenue by month, market, rate code, room type and country. Default: this month.",
                     params=[("date_from", "From", "date"), ("date_to", "To", "date"), ("market", "Market code", "text")],
                     cards=[card("Statistics matrix", f"""
SELECT to_char(month, 'YYYY-MM') AS "Month", market_code AS "Market", rate_code AS "Rate code", room_type AS "Room type",
       country AS "Country", SUM(room_nights) AS "Room nights", SUM(room_revenue) AS "Room revenue",
       SUM(food_revenue) AS "Food revenue", SUM(other_revenue) AS "Other revenue", SUM(total_revenue) AS "Total revenue",
       SUM(cancelled_rooms) AS "Cancelled", SUM(no_show_rooms) AS "No-shows"
FROM reporting.v_rpt_stats
WHERE {period}  [[AND market_code = {{{{market}}}}]]
GROUP BY 1, 2, 3, 4, 5
HAVING SUM(room_nights) <> 0 OR SUM(total_revenue) <> 0 OR SUM(cancelled_rooms) <> 0 OR SUM(no_show_rooms) <> 0
ORDER BY 1, 2, 3, 4, 5""", rev_fmt, None, 24, 16)]))

    rs.append(Report("market", "Revenue by Market Code", "Revenue and statistics",
                     "Rooms and revenue per market code: totals for the period, then by stay date. Default: this month.",
                     params=[("date_from", "From", "date"), ("date_to", "To", "date"), ("market", "Market code", "text")],
                     cards=[card("By market code - period total", f"""
SELECT market_code AS "Market", MAX(market) AS "Description", SUM(room_nights) AS "Room nights",
       ROUND(SUM(room_revenue) / NULLIF(SUM(paid_room_nights), 0), 2) AS "Avg rate",
       SUM(room_revenue) AS "Room revenue", SUM(food_revenue) AS "Food revenue", SUM(other_revenue) AS "Other revenue",
       SUM(total_revenue) AS "Total revenue"
FROM reporting.v_rpt_stats
WHERE {period}  [[AND market_code = {{{{market}}}}]]
GROUP BY 1 ORDER BY SUM(total_revenue) DESC""", rev_fmt, None, 24, 8),
                            card("By market code and stay date", f"""
SELECT market_code AS "Market", business_date AS "Stay date", SUM(room_nights) AS "Room nights",
       SUM(room_revenue) AS "Room revenue", SUM(food_revenue) AS "Food revenue", SUM(other_revenue) AS "Other revenue",
       SUM(total_revenue) AS "Total revenue"
FROM reporting.v_rpt_stats
WHERE {period}  [[AND market_code = {{{{market}}}}]]
GROUP BY 1, 2 ORDER BY 1, 2""", rev_fmt, None, 24, 12)]))

    pace_args = ("\n" + opt("snapshot", "CURRENT_DATE") + "\n,\n" + opt("date_from", "CURRENT_DATE") + "\n,\n" +
                 opt("date_to", "(CURRENT_DATE + 30)") + "\n,\nNULLIF(TRIM(\n" + opt("room_type", "''") + "\n), '')\n")
    pace_fmt = {"Revenue": MONEY0, "LY revenue": MONEY0, "ADR": MONEY2, "LY ADR": MONEY2, "Rooms": INT, "LY rooms": INT}
    rs.append(Report("pace", "Booking Pace", "Revenue and statistics",
                     "What was on the books on a snapshot date (today if empty) for a range of stay dates (next 30 nights if "
                     "empty), against the same point last year (364 days earlier, same weekday). Optional room type and market filters.",
                     params=[("snapshot", "Snapshot date", "date"), ("date_from", "Stay from", "date"), ("date_to", "Stay to", "date"),
                             ("room_type", "Room type", "text"), ("market", "Market code", "text")],
                     cards=[card("Pace by stay date", f"""
SELECT stay_date AS "Stay date", to_char(stay_date, 'Dy') AS "Day", SUM(rooms) AS "Rooms", SUM(ly_rooms) AS "LY rooms",
       SUM(rooms) - SUM(ly_rooms) AS "Rooms vs LY", SUM(revenue) AS "Revenue", SUM(ly_revenue) AS "LY revenue",
       ROUND(SUM(revenue) / NULLIF(SUM(rooms), 0), 2) AS "ADR", ROUND(SUM(ly_revenue) / NULLIF(SUM(ly_rooms), 0), 2) AS "LY ADR"
FROM reporting.pace_as_of_rt({pace_args})
WHERE TRUE [[AND market_code = {{{{market}}}}]]
GROUP BY 1, 2 ORDER BY 1""", pace_fmt, None, 24, 10),
                            card("Pace by market and segment", f"""
SELECT market_code AS "Market", segment AS "Segment", SUM(rooms) AS "Rooms", SUM(ly_rooms) AS "LY rooms",
       SUM(rooms) - SUM(ly_rooms) AS "Rooms vs LY", SUM(revenue) AS "Revenue", SUM(ly_revenue) AS "LY revenue",
       ROUND(SUM(revenue) / NULLIF(SUM(rooms), 0), 2) AS "ADR", ROUND(SUM(ly_revenue) / NULLIF(SUM(ly_rooms), 0), 2) AS "LY ADR"
FROM reporting.pace_as_of_rt({pace_args})
WHERE TRUE [[AND market_code = {{{{market}}}}]]
GROUP BY 1, 2 ORDER BY SUM(rooms) DESC""", pace_fmt, "Segment: Group = rooms in a block; Individual = everything else.", 24, 10)]))

    hf_period = ("date >=\n" + opt("date_from", "(CURRENT_DATE - 14)") + "\n  AND date <=\n" + opt("date_to", "(CURRENT_DATE + 30)") + "\n")
    rs.append(Report("histfc", "History and Forecast", "Revenue and statistics",
                     "Closed nights from the night audit, then the forecast, day by day. Default: last 14 and next 30 nights.",
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")],
                     cards=[card("History and forecast", f"""
SELECT date AS "Date", to_char(date, 'Dy') AS "Day", kind AS "Type", total_occupied AS "Rooms occupied",
       occupancy_pct AS "Occ %", arrivals AS "Arrivals", departures AS "Departures", comp_rooms AS "Comp",
       house_use_rooms AS "House use", ooo_rooms AS "Out of order", day_use_rooms AS "Day use", no_show_rooms AS "No-shows",
       room_revenue AS "Room revenue", avg_rate AS "Avg rate", guests AS "Guests", adults AS "Adults", children AS "Children",
       single_occ AS "Single occ", multiple_occ AS "Multiple occ", cribs AS "Cribs", extra_beds AS "Extra beds",
       total_revenue AS "Total revenue"
FROM reporting.v_rpt_history_forecast
WHERE {hf_period}ORDER BY date""", {"Occ %": PCT1, "Room revenue": MONEY0, "Avg rate": MONEY2, "Total revenue": MONEY0},
                                 "Future nights show the forecast; arrivals and departures there are what is on the books.", 24, 16,
                                 totals=False)]))

    # ---------------- Partners and guests (OPERA data only) ----------------
    PCT1_ = PCT1
    yr = ("arrival_date >=\n" + opt("date_from", "(CURRENT_DATE - 365)") + "\n  AND arrival_date <=\n" +
          opt("date_to", "CURRENT_DATE") + "\n")
    yr_params = [("date_from", "Arrivals from", "date"), ("date_to", "Arrivals to", "date")]
    rs.append(Report("stay", "Stay Patterns", "Partners and guests",
                     "Guests per room, revenue per guest night, length of stay, lead time and repeat guests. "
                     "Default: the last 12 months.", params=yr_params,
                     cards=[
                         card("By month - guests, stay and revenue per guest night", """
SELECT month AS "Month", room_nights AS "Room nights", guest_nights AS "Guest nights", guests_per_room AS "Guests per room",
       avg_stay_nights AS "Avg stay (nights)", total_rev_per_guest_night AS "Revenue per guest night",
       ly_guests_per_room AS "LY guests per room", ly_avg_stay_nights AS "LY avg stay",
       ly_total_rev_per_guest_night AS "LY revenue per guest night"
FROM reporting.v_rpt_guest_monthly
WHERE month >= date_trunc('month',
""" + opt("date_from", "(CURRENT_DATE - 365)") + """
)::date AND month <=
""" + opt("date_to", "CURRENT_DATE") + """
ORDER BY month""", {"Room nights": INT, "Guest nights": INT, "Revenue per guest night": MONEY2,
                    "LY revenue per guest night": MONEY2, "Avg stay (nights)": {"decimals": 1}, "LY avg stay": {"decimals": 1},
                    "Guests per room": {"decimals": 2}, "LY guests per room": {"decimals": 2}}, "Total revenue (room, food, other) per guest night - the "
                    "all-inclusive yardstick. Avg stay = room nights / arrivals.", 24, 8, totals=False,
                              chart=ch("bar", "Month", ["Revenue per guest night", "LY revenue per guest night"],
                                       "Total revenue per guest night vs last year",
                                       colors={"Revenue per guest night": C_TY, "LY revenue per guest night": C_LY},
                                       fmt={"Revenue per guest night": MONEY2})),
                         card("By market - stay length, guests and lead time", f"""
SELECT market_code AS "Market", COUNT(*) AS "Reservations", ROUND(AVG(nights), 1) AS "Avg stay (nights)",
       ROUND(AVG(persons), 2) AS "Avg guests", ROUND(AVG(lead_days)) AS "Avg lead days",
       SUM(room_revenue) AS "Room revenue"
FROM reporting.v_rpt_reservations
WHERE NOT is_cancelled AND NOT is_no_show AND {yr}GROUP BY 1 ORDER BY 2 DESC""",
                              {"Reservations": INT, "Room revenue": MONEY0}, None, 24, 8,
                              chart=ch("hbar", "Market", ["Avg stay (nights)"], "Average stay by market (nights)",
                                       colors={"Avg stay (nights)": C_TY}, fmt={"Avg stay (nights)": {"decimals": 1}}, top=12)),
                         card("Repeat guests by arrival month", """
SELECT arrival_month AS "Arrival month", reservations AS "Reservations", repeat_reservations AS "Repeat guests",
       repeat_pct AS "Repeat %", avg_prior_stays_of_repeaters AS "Avg previous stays"
FROM reporting.v_repeat_guests
WHERE arrival_month >= date_trunc('month',
""" + opt("date_from", "(CURRENT_DATE - 365)") + """
)::date AND arrival_month <=
""" + opt("date_to", "CURRENT_DATE") + """
ORDER BY arrival_month""", {"Repeat %": PCT1_}, "Anonymous profile numbers only: a guest is a repeat when the same "
                           "profile checked out before.", 24, 7)]))

    rs.append(Report("window", "Booking Window", "Partners and guests",
                     "How far ahead guests book, by booking source and travel agent. Default: arrivals in the last 12 months.",
                     params=yr_params,
                     cards=[
                         card("Room nights by booking window", f"""
SELECT booking_window AS "Booked ahead", COUNT(*) AS "Reservations", SUM(nights) AS "Room nights",
       ROUND(100.0 * SUM(nights) / NULLIF(SUM(SUM(nights)) OVER (), 0), 1) AS "Share %"
FROM reporting.v_rpt_reservations
WHERE NOT is_cancelled AND {yr}GROUP BY 1 ORDER BY 1""", {"Share %": PCT1}, None, 24, 6,
                              chart=ch("bar", "Booked ahead", ["Room nights"], "Room nights by how far ahead they were booked",
                                       colors={"Room nights": C_TY}, fmt={"Room nights": INT})),
                         card("Lead time by booking source", f"""
SELECT source_category AS "Booking source", COUNT(*) AS "Reservations", ROUND(AVG(lead_days)) AS "Avg lead days",
       percentile_cont(0.5) WITHIN GROUP (ORDER BY lead_days) AS "Median lead days",
       ROUND(100.0 * COUNT(*) FILTER (WHERE lead_days <= 30) / COUNT(*), 1) AS "Booked within 30 days %"
FROM reporting.v_rpt_reservations
WHERE NOT is_cancelled AND {yr}GROUP BY 1 ORDER BY 2 DESC""", {"Booked within 30 days %": PCT1}, None, 24, 6,
                              chart=ch("hbar", "Booking source", ["Avg lead days"], "Average days booked ahead, by source",
                                       colors={"Avg lead days": C_TY}, fmt={"Avg lead days": INT})),
                         card("Lead time by travel agent (25 largest)", f"""
SELECT agent AS "Travel agent / company", COUNT(*) AS "Reservations", ROUND(AVG(lead_days)) AS "Avg lead days",
       percentile_cont(0.5) WITHIN GROUP (ORDER BY lead_days) AS "Median lead days",
       ROUND(100.0 * COUNT(*) FILTER (WHERE lead_days <= 30) / COUNT(*), 1) AS "Booked within 30 days %"
FROM reporting.v_rpt_reservations
WHERE NOT is_cancelled AND {yr}GROUP BY 1 ORDER BY 2 DESC LIMIT 25""", {"Booked within 30 days %": PCT1}, None, 24, 9)]))

    rs.append(Report("cancels", "Cancellations by Agent", "Partners and guests",
                     "Which partners cancel or no-show most, and how close to arrival. Default: arrivals in the last 12 months.",
                     params=yr_params,
                     cards=[
                         card("By travel agent / company (5+ reservations)", f"""
SELECT agent AS "Travel agent / company", COUNT(*) AS "Reservations",
       COUNT(*) FILTER (WHERE is_cancelled) AS "Cancelled",
       ROUND(100.0 * COUNT(*) FILTER (WHERE is_cancelled) / COUNT(*), 1) AS "Cancel %",
       COUNT(*) FILTER (WHERE is_no_show) AS "No-shows",
       SUM(nights) FILTER (WHERE is_cancelled) AS "Room nights cancelled",
       SUM(room_revenue) FILTER (WHERE is_cancelled) AS "Revenue cancelled",
       ROUND(AVG(cancel_days_before)) AS "Avg days before arrival",
       COUNT(*) FILTER (WHERE is_cancelled AND cancel_days_before <= 7) AS "Within 7 days"
FROM reporting.v_rpt_reservations
WHERE {yr}GROUP BY 1 HAVING COUNT(*) >= 5 ORDER BY 3 DESC""",
                              {"Cancel %": PCT1, "Revenue cancelled": MONEY0, "Reservations": INT}, None, 24, 10,
                              chart=ch("hbar", "Travel agent / company", ["Cancel %"], "Cancellation rate - 10 highest",
                                       colors={"Cancel %": C_TY}, fmt={"Cancel %": PCT1}, top=10)),
                         card("By booking source", f"""
SELECT source_category AS "Booking source", COUNT(*) AS "Reservations",
       COUNT(*) FILTER (WHERE is_cancelled) AS "Cancelled",
       ROUND(100.0 * COUNT(*) FILTER (WHERE is_cancelled) / COUNT(*), 1) AS "Cancel %",
       COUNT(*) FILTER (WHERE is_no_show) AS "No-shows",
       SUM(room_revenue) FILTER (WHERE is_cancelled) AS "Revenue cancelled",
       ROUND(AVG(cancel_days_before)) AS "Avg days before arrival"
FROM reporting.v_rpt_reservations
WHERE {yr}GROUP BY 1 ORDER BY 2 DESC""", {"Cancel %": PCT1, "Revenue cancelled": MONEY0}, None, 24, 6)]))

    miss = probe.missing(*L.NEEDS["coverage"])
    rs.append(Report("coverage", "Deposit Coverage", "Finance",
                     "Future arrivals by month: room revenue on the books against deposits already held. Low coverage = "
                     "bookings at risk.", live=True,
                     missing=f"needs read access to {', '.join(miss)}" if miss else None,
                     cards=[] if miss else [card("Deposit coverage by arrival month", L.deposit_coverage_sql(probe),
                                                 {"Room revenue on books": MONEY0, "Deposits held": MONEY0, "Coverage %": PCT1},
                                                 "Reservations still to arrive (status Reserved). Revenue = booked room rate.",
                                                 24, 9,
                                                 chart=ch("bar", "Arrival month", ["Room revenue on books", "Deposits held"],
                                                          "Room revenue on the books vs deposits held",
                                                          colors={"Room revenue on books": C_TY, "Deposits held": C_FC},
                                                          fmt={"Room revenue on books": MONEY0}))]))

    q90 = ("night >=\n" + opt("date_from", "(CURRENT_DATE - 90)") + "\n  AND night <=\n" + opt("date_to", "CURRENT_DATE") + "\n")
    rs.append(Report("ooolost", "Out-of-Order Revenue Lost", "Rooms",
                     "Out-of-order rooms on nights the hotel was full, valued at that night's average rate - what "
                     "maintenance delays cost. Default: the last 90 nights.",
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")],
                     cards=[
                         card("By month", f"""
SELECT date_trunc('month', night)::date AS "Month", SUM(ooo_rooms) AS "Out-of-order room nights",
       COUNT(*) FILTER (WHERE lost_rooms > 0) AS "Full nights affected", SUM(lost_rooms) AS "Rooms that could have sold",
       SUM(revenue_lost) AS "Revenue lost"
FROM reporting.v_rpt_ooo_lost
WHERE {q90}GROUP BY 1 ORDER BY 1""", {"Revenue lost": MONEY0}, "A night counts as full when 3 or fewer sellable rooms "
                         "were left (setting full_house_margin).", 24, 6,
                              chart=ch("bar", "Month", ["Revenue lost"], "Revenue lost to out-of-order rooms",
                                       colors={"Revenue lost": C_TY}, fmt={"Revenue lost": MONEY0})),
                         card("Full nights with rooms out of order", f"""
SELECT night AS "Night", to_char(night, 'Dy') AS "Day", ooo_rooms AS "Out of order", rooms_occupied AS "Occupied",
       rooms_left AS "Rooms left", adr AS "Avg rate", revenue_lost AS "Revenue lost"
FROM reporting.v_rpt_ooo_lost
WHERE lost_rooms > 0 AND {q90}ORDER BY night""", {"Avg rate": MONEY2, "Revenue lost": MONEY0}, None, 24, 8)]))

    rs.append(Report("upgrades", "Room Upgrades", "Rooms",
                     "Nights where the guest stayed in a different room type from the one booked: summary by room type, "
                     "then every upgraded night with the room number, and every room move (room changed from one night "
                     "to the next). From the night-audit records; no guest names. Default: the last 90 nights.",
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")],
                     cards=[
                         card("Booked type to stayed type", f"""
SELECT booked_type || ' to ' || stayed_type AS "Booked to stayed", SUM(room_nights) AS "Room nights",
       SUM(room_revenue) AS "Room revenue"
FROM reporting.v_rpt_upgrades
WHERE {q90}GROUP BY 1 ORDER BY 2 DESC""", {"Room revenue": MONEY0}, "From the night-audit records (booked room type vs "
                         "room type occupied). Free upgrades show as revenue at the booked rate.", 24, 8,
                              chart=ch("hbar", "Booked to stayed", ["Room nights"], "Room nights by upgrade (top 12)",
                                       colors={"Room nights": C_TY}, fmt={"Room nights": INT}, top=12)),
                         card("Upgrade nights by month", f"""
SELECT date_trunc('month', night)::date AS "Month", SUM(room_nights) AS "Room nights upgraded"
FROM reporting.v_rpt_upgrades
WHERE {q90}GROUP BY 1 ORDER BY 1""", {}, None, 24, 5),
                         card("Upgraded nights - room by room", f"""
SELECT night AS "Night", room AS "Room", booked_type AS "Booked type", stayed_type AS "Stayed type",
       room_before AS "Room the night before", rate_code AS "Rate code", room_revenue AS "Room revenue"
FROM reporting.v_rpt_room_nights_detail
WHERE upgraded AND {q90}ORDER BY night DESC, room""", {"Room revenue": MONEY2},
                              "One line per room per night. Room the night before is empty on the first night of the stay.",
                              24, 12),
                         card("Room moves", f"""
SELECT night AS "First night in new room", room_before AS "From room", type_before AS "From type",
       room AS "To room", stayed_type AS "To type", booked_type AS "Booked type",
       CASE WHEN type_before = stayed_type THEN 'Same type'
            WHEN stayed_type <> booked_type THEN 'Upgraded / changed type' ELSE 'Back to booked type' END AS "Move",
       rate_code AS "Rate code", room_revenue AS "Room revenue that night"
FROM reporting.v_rpt_room_nights_detail
WHERE room_before IS NOT NULL AND room IS NOT NULL AND room <> room_before AND {q90}ORDER BY night DESC, room""",
                              {"Room revenue that night": MONEY2},
                              "A move shows when the night-audit room changed from one night to the next for the same "
                              "reservation. Moves and changes made the same day (before the night audit) are in the Room "
                              "Upgrade Log.", 24, 10, totals=False)]))

    # ---------------- Monthly reports (night-audit figures; month = any date in it) ----------------
    MON = "Monthly reports"
    month_param = [("report_date", "Month (any date in it)", "date")]
    fy_param = [("report_date", "Fiscal year (any date in it)", "date")]
    pct = {"% of month": PCT1, "% of YTD": PCT1, "% of LY YTD": PCT1}
    rn_fmt = {k: INT for k in ("Month", "Budget", "Variance", "Same month LY", "Year to date", "YTD last year",
                               "YTD budget")}
    rs.append(Report("mregion", "Paid Room Nights by Region", MON,
                     "Paid room nights (complimentary and house use excluded) by guest region for the month and fiscal "
                     "year to date, against last year and the budget entered by finance. Default: the latest month.",
                     params=month_param,
                     cards=[
                         card("By region", f"""
WITH {month_ctx()},
regions AS (SELECT * FROM (VALUES (1, 'USA'), (2, 'Canada'), (3, 'Europe'), (4, 'Jamaica'), (5, 'Other')) v(o, region)),
r AS (
  SELECT x.region,
         SUM(x.paid_room_nights) FILTER (WHERE x.month = p.m) AS mon,
         SUM(x.paid_room_nights) FILTER (WHERE x.month = p.m_ly) AS mon_ly,
         SUM(x.paid_room_nights) FILTER (WHERE x.month BETWEEN p.fy AND p.m) AS ytd,
         SUM(x.paid_room_nights) FILTER (WHERE x.month BETWEEN p.fy_ly AND p.m_ly) AS ytd_ly,
         SUM(x.true_revenue) FILTER (WHERE x.month = p.m) AS tr_mon,
         SUM(x.true_revenue) FILTER (WHERE x.month BETWEEN p.fy AND p.m) AS tr_ytd
  FROM reporting.rpt_monthly_mix x CROSS JOIN p GROUP BY x.region),
b AS (
  SELECT g.region, SUM(g.budget_paid_room_nights) FILTER (WHERE g.month = p.m) AS bud,
         SUM(g.budget_paid_room_nights) FILTER (WHERE g.month BETWEEN p.fy AND p.m) AS bud_ytd
  FROM reporting.v_rpt_budget_region g CROSS JOIN p GROUP BY g.region)
SELECT g.region AS "Region", COALESCE(r.mon, 0) AS "Month",
       ROUND(100.0 * COALESCE(r.mon, 0) / NULLIF(SUM(COALESCE(r.mon, 0)) OVER (), 0), 1) AS "% of month",
       b.bud AS "Budget", COALESCE(r.mon, 0) - b.bud AS "Variance", COALESCE(r.mon_ly, 0) AS "Same month LY",
       COALESCE(r.ytd, 0) AS "Year to date",
       ROUND(100.0 * COALESCE(r.ytd, 0) / NULLIF(SUM(COALESCE(r.ytd, 0)) OVER (), 0), 1) AS "% of YTD",
       COALESCE(r.ytd_ly, 0) AS "YTD last year",
       ROUND(100.0 * COALESCE(r.ytd_ly, 0) / NULLIF(SUM(COALESCE(r.ytd_ly, 0)) OVER (), 0), 1) AS "% of LY YTD",
       b.bud_ytd AS "YTD budget",
       COALESCE(r.tr_mon, 0) AS "True revenue (month)", COALESCE(r.tr_ytd, 0) AS "True revenue (YTD)"
FROM regions g LEFT JOIN r ON r.region = g.region LEFT JOIN b ON b.region = g.region
ORDER BY g.o""", {**rn_fmt, **pct, "True revenue (month)": MONEY0, "True revenue (YTD)": MONEY0}, "Budget columns stay empty until finance enters the budget (Control Panel - "
                         "Budget by region). Other = every country outside USA, Canada, Europe and Jamaica, plus unknown.",
                              24, 7, chart=ch("bar", "Region", ["Month", "Same month LY"],
                                              "Paid room nights by region - month vs same month last year",
                                              colors={"Month": C_TY, "Same month LY": C_LY}, fmt={"Month": INT})),
                         card("Paid occupancy", f"""
WITH {month_ctx()}
SELECT 'Month' AS "Period", SUM(c.available_room_nights) FILTER (WHERE c.month = p.m) AS "Available room nights",
       SUM(c.paid_room_nights) FILTER (WHERE c.month = p.m) AS "Paid room nights",
       ROUND(100.0 * SUM(c.paid_room_nights) FILTER (WHERE c.month = p.m)
             / NULLIF(SUM(c.available_room_nights) FILTER (WHERE c.month = p.m), 0), 1) AS "Paid occupancy %"
FROM reporting.v_rpt_month_capacity c CROSS JOIN p
UNION ALL
SELECT 'Year to date', SUM(c.available_room_nights) FILTER (WHERE c.month BETWEEN p.fy AND p.m),
       SUM(c.paid_room_nights) FILTER (WHERE c.month BETWEEN p.fy AND p.m),
       ROUND(100.0 * SUM(c.paid_room_nights) FILTER (WHERE c.month BETWEEN p.fy AND p.m)
             / NULLIF(SUM(c.available_room_nights) FILTER (WHERE c.month BETWEEN p.fy AND p.m), 0), 1)
FROM reporting.v_rpt_month_capacity c CROSS JOIN p
UNION ALL
SELECT 'Year to date last year', SUM(c.available_room_nights) FILTER (WHERE c.month BETWEEN p.fy_ly AND p.m_ly),
       SUM(c.paid_room_nights) FILTER (WHERE c.month BETWEEN p.fy_ly AND p.m_ly),
       ROUND(100.0 * SUM(c.paid_room_nights) FILTER (WHERE c.month BETWEEN p.fy_ly AND p.m_ly)
             / NULLIF(SUM(c.available_room_nights) FILTER (WHERE c.month BETWEEN p.fy_ly AND p.m_ly), 0), 1)
FROM reporting.v_rpt_month_capacity c CROSS JOIN p""",
                              {"Available room nights": INT, "Paid room nights": INT, "Paid occupancy %": PCT1}, None, 24, 5,
                              totals=False),
                         card("European countries", f"""
WITH {month_ctx()}
SELECT COALESCE(n.country_name, x.country) AS "Country",
       COALESCE(SUM(x.paid_room_nights) FILTER (WHERE x.month = p.m), 0) AS "Month",
       COALESCE(SUM(x.paid_room_nights) FILTER (WHERE x.month BETWEEN p.fy AND p.m), 0) AS "Year to date",
       COALESCE(SUM(x.paid_room_nights) FILTER (WHERE x.month BETWEEN p.fy_ly AND p.m_ly), 0) AS "YTD last year"
FROM reporting.rpt_monthly_mix x CROSS JOIN p
JOIN reporting.v_rpt_country_group cg ON cg.country_code = x.country AND cg.group_name = 'EUROPE'
LEFT JOIN reporting.v_rpt_country_names n ON n.country_code = x.country
WHERE x.month BETWEEN p.fy_ly AND p.m
GROUP BY 1
HAVING SUM(x.paid_room_nights) FILTER (WHERE x.month BETWEEN p.fy_ly AND p.m) <> 0
ORDER BY 3 DESC, 1""", {"Month": INT, "Year to date": INT, "YTD last year": INT}, None, 24, 8)]))

    rs.append(Report("mcountry", "Room Nights by Country", MON,
                     "Paid room nights and room revenue by country inside a group of countries - LATAM (default), EUROPE "
                     "or CARIBBEAN - for the month and fiscal year to date against last year.",
                     params=month_param + [("country_group", "Country group (LATAM, EUROPE, CARIBBEAN)", "text")],
                     cards=[card("By country", f"""
WITH {month_ctx()}
SELECT COALESCE(n.country_name, x.country) AS "Country",
       COALESCE(SUM(x.paid_room_nights) FILTER (WHERE x.month = p.m), 0) AS "Month",
       ROUND(100.0 * COALESCE(SUM(x.paid_room_nights) FILTER (WHERE x.month = p.m), 0)
             / NULLIF(SUM(SUM(x.paid_room_nights) FILTER (WHERE x.month = p.m)) OVER (), 0), 1) AS "% of month",
       COALESCE(SUM(x.paid_room_nights) FILTER (WHERE x.month BETWEEN p.fy AND p.m), 0) AS "Year to date",
       ROUND(100.0 * COALESCE(SUM(x.paid_room_nights) FILTER (WHERE x.month BETWEEN p.fy AND p.m), 0)
             / NULLIF(SUM(SUM(x.paid_room_nights) FILTER (WHERE x.month BETWEEN p.fy AND p.m)) OVER (), 0), 1) AS "% of YTD",
       COALESCE(SUM(x.paid_room_nights) FILTER (WHERE x.month BETWEEN p.fy_ly AND p.m_ly), 0) AS "YTD last year",
       COALESCE(SUM(x.room_revenue) FILTER (WHERE x.month BETWEEN p.fy AND p.m), 0) AS "YTD room revenue",
       COALESCE(SUM(x.true_revenue) FILTER (WHERE x.month BETWEEN p.fy AND p.m), 0) AS "YTD true revenue"
FROM reporting.rpt_monthly_mix x CROSS JOIN p
JOIN reporting.v_rpt_country_group cg ON cg.country_code = x.country AND cg.group_name = UPPER(TRIM(
{opt("country_group", "'LATAM'")}
))
LEFT JOIN reporting.v_rpt_country_names n ON n.country_code = x.country
WHERE x.month BETWEEN p.fy_ly AND p.m
GROUP BY 1
HAVING SUM(x.paid_room_nights) FILTER (WHERE x.month BETWEEN p.fy_ly AND p.m) <> 0
ORDER BY 4 DESC, 1""", {"Month": INT, "Year to date": INT, "YTD last year": INT, "% of month": PCT1, "% of YTD": PCT1,
                        "YTD room revenue": MONEY0, "YTD true revenue": MONEY0},
                                 "Country = the guest's country (nationality when no country). " + TRUE_NOTE,
                                 24, 9, chart=ch("hbar", "Country", ["Year to date"], "Paid room nights by country - year to date",
                                                 colors={"Year to date": C_TY}, fmt={"Year to date": INT}, top=12))]))

    grid_fmt = {m: INT for m in FY_MONTHS + ["FY total"]}
    rs.append(Report("msource", "Paid Occupancy by Source", MON,
                     f"Paid room nights for every booking source, month by month across the fiscal year ({APPSET.fy_span()}), "
                     "grouped by type, with each source's share. Default: the current fiscal year.",
                     params=fy_param,
                     cards=[
                         card("By type", f"""
WITH {month_ctx()}
SELECT x.category AS "Type",
       {fy_grid()},
       ROUND(100.0 * SUM(x.paid_room_nights) / NULLIF(SUM(SUM(x.paid_room_nights)) OVER (), 0), 1) AS "% of FY",
       SUM(x.true_revenue) AS "FY true revenue"
FROM reporting.rpt_monthly_mix x CROSS JOIN p
WHERE x.month BETWEEN p.fy AND (p.fy + INTERVAL '11 month')::date
GROUP BY 1 HAVING SUM(x.paid_room_nights) <> 0
ORDER BY "FY total" DESC""", {**grid_fmt, "% of FY": PCT1, "FY true revenue": MONEY0}, None, 24, 7,
                              chart=ch("hbar", "Type", ["FY total"], "Paid room nights by booking type - fiscal year",
                                       colors={"FY total": C_TY}, fmt={"FY total": INT})),
                         card("By source", f"""
WITH {month_ctx()}
SELECT x.category AS "Type", x.source_name AS "Source",
       {fy_grid()},
       ROUND(100.0 * SUM(x.paid_room_nights) / NULLIF(SUM(SUM(x.paid_room_nights)) OVER (), 0), 1) AS "% of FY",
       SUM(x.true_revenue) AS "FY true revenue"
FROM reporting.rpt_monthly_mix x CROSS JOIN p
WHERE x.month BETWEEN p.fy AND (p.fy + INTERVAL '11 month')::date
GROUP BY 1, 2 HAVING SUM(x.paid_room_nights) <> 0
ORDER BY 1, "FY total" DESC""", {**grid_fmt, "% of FY": PCT1, "FY true revenue": MONEY0}, "Source = travel agent or company on the reservation, "
                         "else the source profile or source code.", 24, 14),
                         card("Groups - room nights and room revenue", f"""
WITH {month_ctx()}
SELECT x.source_name AS "Group source", SUM(x.paid_room_nights) AS "Paid room nights",
       SUM(x.true_revenue) AS "True revenue",
       ROUND(SUM(x.true_revenue) / NULLIF(SUM(x.paid_room_nights), 0), 2) AS "Avg true rate",
       SUM(x.room_revenue) AS "Posted room revenue"
FROM reporting.rpt_monthly_mix x CROSS JOIN p
WHERE x.category = 'Groups' AND x.month BETWEEN p.fy AND (p.fy + INTERVAL '11 month')::date
GROUP BY 1 HAVING SUM(x.paid_room_nights) <> 0
ORDER BY 2 DESC""", {"Paid room nights": INT, "True revenue": MONEY0, "Avg true rate": MONEY2,
                      "Posted room revenue": MONEY0}, TRUE_NOTE, 24, 8)]))

    miss = probe.missing(*L.NEEDS["stays"])
    rs.append(Report("stays", "Stays by Source (month)", MON,
                     "Every reservation with nights in the month: booking type and source, guest, nights and room revenue "
                     "inside the month, country and state, room type booked and stayed. Live from OPERA's night-audit "
                     "records. Default: the latest month.", live=True,
                     params=[("report_date", "Month (any date in it)", "date")],
                     missing=f"needs read access to {', '.join(miss)}" if miss else None,
                     cards=[] if miss else [card("Stays in the month", L.stays_by_source_sql(
                         probe, opt("report_date", f"(TRUNC({L.BUSINESS_DATE}) - 1)"), srcmap, load_untaxed()),
                         {"Posted room revenue in month": MONEY2, "True revenue in month": MONEY2, "Nights": INT, "Nights in month": INT, "Paid nights in month": INT},
                         "Paid nights in month add up to the month's paid room nights in Paid Room Nights by Region. "
                         "Check-in / Check-out for month are the arrival and departure cut to the month (a guest "
                         "arriving 29 Sep shows 1 Oct; one leaving 3 Nov shows 1 Nov, so the night of the 31st counts). "
                         + TRUE_NOTE,
                         24, 16,
                         chart=ch("hbar", "Type", ["Paid nights in month"], "Paid room nights by booking type", agg="sum",
                                  colors={"Paid nights in month": C_TY}, fmt={"Paid nights in month": INT}))]))

    rs.append(Report("mroomtype", "Room Category Performance", MON,
                     "For each room type: rooms, available nights, paid room nights, % used, true revenue, revenue per "
                     "room, ADR and RevPAR for the month. Default: the latest month.", params=month_param,
                     cards=[card("By room type", f"""
WITH {month_ctx()},
d AS (SELECT EXTRACT(DAY FROM (p.m + INTERVAL '1 month' - INTERVAL '1 day'))::INT AS days FROM p),
x AS (SELECT reporting.room_label(x.resort, x.room_type) AS room_type, SUM(x.paid_room_nights) AS paid,
             SUM(x.true_revenue) AS rev, SUM(x.room_revenue) AS posted
      FROM reporting.rpt_monthly_mix x CROSS JOIN p WHERE x.month = p.m GROUP BY 1)
SELECT COALESCE(t.room_type, x.room_type) AS "Room type", t.rooms AS "Rooms", t.rooms * d.days AS "Available nights",
       COALESCE(x.paid, 0) AS "Paid room nights",
       ROUND(100.0 * COALESCE(x.paid, 0) / NULLIF(t.rooms * d.days, 0), 1) AS "% used",
       COALESCE(x.rev, 0) AS "True revenue",
       ROUND(COALESCE(x.rev, 0) / NULLIF(t.rooms, 0)) AS "Revenue per room",
       ROUND(x.rev / NULLIF(x.paid, 0), 2) AS "ADR",
       ROUND(COALESCE(x.rev, 0) / NULLIF(t.rooms * d.days, 0), 2) AS "RevPAR",
       COALESCE(x.posted, 0) AS "Posted room revenue"
FROM reporting.v_rpt_room_type_count t
FULL JOIN x ON x.room_type = t.room_type
CROSS JOIN d
WHERE COALESCE(t.rooms, 0) > 0 OR COALESCE(x.paid, 0) <> 0 OR COALESCE(x.rev, 0) <> 0
ORDER BY 1""", {"Rooms": INT, "Available nights": INT, "Paid room nights": INT, "% used": PCT1, "True revenue": MONEY0,
                "Revenue per room": MONEY0, "ADR": MONEY2, "RevPAR": MONEY2, "Posted room revenue": MONEY0},
                         "Rooms = the current room list (pseudo and meeting rooms excluded). Revenue per room, ADR and "
                         "RevPAR use True Revenue. " + TRUE_NOTE, 24, 10,
                         chart=ch("hbar", "Room type", ["% used"], "% of available nights used, by room type",
                                  colors={"% used": C_TY}, fmt={"% used": PCT1}))]))

    UPG = ("x.booked_type IS NOT NULL AND TRIM(x.booked_type) NOT LIKE '-%' AND TRIM(x.room_type) NOT LIKE '-%' "
           "AND hotel.norm_id(x.booked_type) <> hotel.norm_id(x.room_type)")
    rs.append(Report("mupgrades", "Room Type Upgrades by Source", MON,
                     "Room nights where the guest stayed in a different room type from the one booked, by booking type, "
                     "for the month (OPERA's booked vs occupied room type; no manual labels). Default: the latest month.",
                     params=month_param,
                     cards=[
                         card("By booking type", f"""
WITH {month_ctx()}
SELECT x.category AS "Type", SUM(x.room_nights) AS "Room nights",
       SUM(x.room_nights) FILTER (WHERE {UPG}) AS "Different type",
       ROUND(100.0 * COALESCE(SUM(x.room_nights) FILTER (WHERE {UPG}), 0)
             / NULLIF(SUM(x.room_nights), 0), 1) AS "% different"
FROM reporting.rpt_monthly_mix x CROSS JOIN p
WHERE x.month = p.m
GROUP BY 1 ORDER BY 2 DESC""", {"Room nights": INT, "Different type": INT, "% different": PCT1}, None, 24, 6,
                              chart=ch("hbar", "Type", ["Different type"], "Room nights in a different room type, by booking type",
                                       colors={"Different type": C_TY}, fmt={"Different type": INT})),
                         card("Booked type to stayed type", f"""
WITH {month_ctx()}
SELECT reporting.room_label(x.resort, x.booked_type) || ' to ' || reporting.room_label(x.resort, x.room_type)
       AS "Booked to stayed", SUM(x.room_nights) AS "Room nights", SUM(x.room_revenue) AS "Room revenue"
FROM reporting.rpt_monthly_mix x CROSS JOIN p
WHERE x.month = p.m AND {UPG}
GROUP BY 1 ORDER BY 2 DESC""", {"Room nights": INT, "Room revenue": MONEY0}, None, 24, 8)]))

    rs.append(Report("musa", "USA Guest Origin by State", MON,
                     f"Paid room nights from US guests by state, month by month across the fiscal year ({APPSET.fy_span()}). State "
                     "as recorded by OPERA's night audit. Default: the current fiscal year.", params=fy_param,
                     cards=[card("By state", f"""
WITH {month_ctx()}
SELECT COALESCE(u.state_name, x.state, 'Not recorded') AS "State", COALESCE(x.state, '-') AS "Code",
       {fy_grid()}
FROM reporting.rpt_monthly_mix x CROSS JOIN p
LEFT JOIN reporting.v_rpt_us_states u ON u.state_code = x.state
WHERE x.country IN ('US', 'USA') AND x.month BETWEEN p.fy AND (p.fy + INTERVAL '11 month')::date
GROUP BY 1, 2 HAVING SUM(x.paid_room_nights) <> 0
ORDER BY 1""", grid_fmt, None, 24, 16,
                         chart=ch("hbar", "State", ["FY total"], "Paid room nights by US state - fiscal year (top 15)",
                                  colors={"FY total": C_TY}, fmt={"FY total": INT}, top=15))]))

    # ---------------- Management overview (charts only) ----------------
    rs.append(Report("overview", "Management Overview", "Revenue and statistics",
                     "Four charts on one page: occupancy (last 30 nights and forecast), bookings on the books vs last year, "
                     "room revenue by month vs last year, revenue by market this month.",
                     cards=[
                         card("Occupancy - last 30 nights and forecast", """
SELECT date AS "Date", kind AS "Type", occupancy_pct AS "Occ %"
FROM reporting.v_rpt_history_forecast
WHERE date BETWEEN CURRENT_DATE - 30 AND CURRENT_DATE + 60
ORDER BY date""", {"Occ %": PCT1}, None, 12, 7, table=False,
                              chart=ch("line", "Date", ["Occ %"], "Occupancy % - actual, then forecast", series="Type",
                                       colors={"Actual": C_TY, "Forecast": C_FC}, fmt={"Occ %": PCT1})),
                         card("On the books vs same time last year - next 13 weeks", """
SELECT date_trunc('week', stay_date)::date AS "Week of", SUM(rooms) AS "On the books", SUM(ly_rooms) AS "Same time LY"
FROM reporting.pace_as_of(CURRENT_DATE, date_trunc('week', CURRENT_DATE)::date, date_trunc('week', CURRENT_DATE)::date + 90)
GROUP BY 1 ORDER BY 1""", {"On the books": INT, "Same time LY": INT}, None, 12, 7, table=False,
                              chart=ch("bar", "Week of", ["On the books", "Same time LY"], "Room nights on the books vs same time last year",
                                       colors={"On the books": C_TY, "Same time LY": C_LY}, fmt={"On the books": INT, "Same time LY": INT})),
                         card("Room revenue by month vs last year", """
WITH m AS (SELECT date_trunc('month', date)::date AS mo, SUM(room_revenue) AS rev
           FROM reporting.v_rpt_history_forecast WHERE kind = 'Actual' GROUP BY 1)
SELECT a.mo AS "Month", a.rev AS "Room revenue", b.rev AS "Last year"
FROM m a LEFT JOIN m b ON b.mo = (a.mo - INTERVAL '1 year')::date
WHERE a.mo >= (date_trunc('month', CURRENT_DATE) - INTERVAL '11 months')::date
ORDER BY a.mo""", {"Room revenue": MONEY0, "Last year": MONEY0}, None, 12, 7, table=False,
                              chart=ch("bar", "Month", ["Room revenue", "Last year"], "Room revenue by month vs last year",
                                       colors={"Room revenue": C_TY, "Last year": C_LY}, fmt={"Room revenue": MONEY0, "Last year": MONEY0})),
                         card("Revenue by market - this month", """
SELECT market_code AS "Market", SUM(total_revenue) AS "Total revenue"
FROM reporting.v_rpt_stats
WHERE business_date >= date_trunc('month', CURRENT_DATE - 1)::date
GROUP BY 1 ORDER BY 2 DESC LIMIT 10""", {"Total revenue": MONEY0}, None, 12, 7, table=False,
                              chart=ch("hbar", "Market", ["Total revenue"], "Total revenue by market - month to date (top 10)",
                                       colors={"Total revenue": C_TY}, fmt={"Total revenue": MONEY0}))]))

    # ---------------- charts on the detailed reports ----------------
    add = {
        ("pace", "Pace by stay date"): ch("line", "Stay date", ["Rooms", "LY rooms"], "Rooms on the books vs same time last year",
                                          colors={"Rooms": C_TY, "LY rooms": C_LY}, fmt={"Rooms": INT, "LY rooms": INT}),
        ("market", "By market code - period total"): ch("hbar", "Market", ["Total revenue"], "Total revenue by market",
                                                        colors={"Total revenue": C_TY}, fmt={"Total revenue": MONEY0}, top=12),
        ("statmatrix", "Statistics matrix"): ch("bar", "Room type", ["Room nights"], "Room nights by room type", agg="sum",
                                                colors={"Room nights": C_TY}, fmt={"Room nights": INT}, top=15),
        ("histfc", "History and forecast"): ch("line", "Date", ["Occ %"], "Occupancy % - actual, then forecast", series="Type",
                                               colors={"Actual": C_TY, "Forecast": C_FC}, fmt={"Occ %": PCT1}),
        ("rooms", "Room status now"): ch("bar", "Housekeeping status", ["Rooms"], "Rooms by housekeeping status", agg="count",
                                         colors={"Rooms": C_TY}, fmt={"Rooms": INT}),
        ("maintenance", "Out of order / out of service"): ch("bar", "Reason", ["Rooms"], "Out of order / service by reason",
                                                             agg="count", colors={"Rooms": C_TY}, fmt={"Rooms": INT}),
        ("deposits", "Deposits held - guests not yet arrived"): ch("bar", "Arrival", ["Deposit held"], "Deposits held by arrival date",
                                                                  agg="sum", colors={"Deposit held": C_TY},
                                                                  fmt={"Deposit held": MONEY0}),
    }
    for r in rs:
        for c in r.cards:
            if (r.key, c["title"]) in add:
                c["chart"] = add[(r.key, c["title"])]

    # ---------------- Blocks, AR, guest notes, work orders (live, need the dba_kit grants) ----------------
    def needs(key):
        m = probe.missing(*L.NEEDS[key])
        return f"needs read access to {', '.join(m)} (DBA script 03e)" if m else None

    miss = needs("blocks")
    bl_from, bl_to = opt("date_from", bd_ora), opt("date_to", f"({bd_ora} + 90)")
    rs.append(Report("blocks", "Group Blocks and Allotments", "Revenue and statistics",
                     "Group blocks and tour-operator allotments: rooms held vs picked up, cut-off dates, and actual block "
                     "rooms by night. Default: the next 90 nights.", live=True,
                     params=[("date_from", "Nights from", "date"), ("date_to", "Nights to", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Blocks - held vs picked up", L.blocks_sql(probe, bl_from, bl_to),
                              {"Pickup %": PCT1, "Average rate": MONEY2, "Rooms held": INT, "Rooms picked up": INT}, None, 24, 10,
                              chart=ch("hbar", "Block code", ["Not picked up"], "Rooms not yet picked up - 12 largest",
                                       colors={"Not picked up": C_TY}, fmt={"Not picked up": INT}, top=12)),
                         card("Actual block rooms by night", L.block_grid_sql(probe, bl_from, bl_to), {}, None, 24, 9,
                              chart=ch("bar", "Night", ["Rooms picked up", "Still in blocks"],
                                       "Block rooms by night (bar height = rooms held)",
                                       colors={"Rooms picked up": C_TY, "Still in blocks": C_FC}, stack=True))]))
    miss = needs("araging")
    rs.append(Report("araging", "Accounts Aging", "Finance",
                     "Open balance on every accounts-receivable account, by age of invoice, as of today's business date.",
                     live=True, missing=miss,
                     cards=[] if miss else [
                         card("Balance by age", L.ar_buckets_sql(probe), {"Balance": MONEY0}, None, 24, 6,
                              chart=ch("bar", "Age", ["Balance"], "Open balance by age", colors={"Balance": C_TY},
                                       fmt={"Balance": MONEY0})),
                         card("By account", L.ar_aging_sql(probe),
                              {k: MONEY2 for k in ["Credit limit", "Balance"] + [b[0] for b in L.AGE_BUCKETS]},
                              "Negative amounts are payments or credits not yet applied to an invoice.", 24, 12)]))
    miss = needs("notes")
    have_notes = [t for t in L.NOTE_TABLES if t in probe.cols] and L.notes_available(probe)
    if not miss and not have_notes:
        miss = "needs read access to the comment, trace, alert and preference tables (dba_kit\\02_grants_and_views.sql)"
    rs.append(Report("notes", "Guest Notes, Traces and Alerts", "Front office - live from OPERA",
                     "Comments, special requests, traces, alerts and preferences for arriving guests (date, today if "
                     "empty) and for everyone in house.", live=True, params=[("report_date", "Arrival date", "date")],
                     missing=miss,
                     cards=[] if miss else [
                         card("Arrivals - notes", L.guest_notes_sql(probe, "arrivals", opt("report_date", bd_ora)), {}, None,
                              24, 10, totals=False),
                         card("In house - notes", L.guest_notes_sql(probe, "inhouse", ""), {}, None, 24, 10, totals=False)]))
    # 9.2.24: OPERA's Special Requests report and the code list, live
    miss = (needs("specials") or "").replace("DBA script 03e", "dba_kit\\02_grants_and_views.sql") or None
    if not miss and not L.specials_available(probe):
        miss = "needs read access to SPECIAL_REQUESTS and RESERVATION_SPECIAL_REQUESTS (dba_kit\\02_grants_and_views.sql)"
    sp_codes = getattr(probe, "special_codes", []) or []
    sp_args = (opt("date_from", bd_ora), opt("date_to", bd_ora), opt("special", "'ALL'"),
               opt("show", "'Arriving in the period'"))
    rs.append(Report("specials", "Special Requests", "Front office - live from OPERA",
                     "Reservations with a special request (anniversary, honeymoon, crib, late check-out ...), ordered by "
                     "room number, then special request. Default: arriving today. Show = In house now lists guests "
                     "checked in (the dates are then not used). Special request = one code, or All.", live=True,
                     params=[("date_from", "Arrival from", "date"), ("date_to", "Arrival to", "date"),
                             # a list of the codes; if OPERA's codes could not be read, a box to type one (e.g. ANNIV)
                             ("special", "Special request", "list:" + "|".join(["All"] + sp_codes) if sp_codes
                              else "text"),
                             ("show", "Show", "list:Arriving in the period|In house now")],
                     missing=miss,
                     cards=[] if miss else [
                         card("Count per special request", L.special_requests_summary_sql(probe, *sp_args),
                              {"Reservations": INT, "Adults": INT},
                              "A reservation with two special requests counts once under each.", 24, 6),
                         card("Special requests by room", L.special_requests_sql(probe, *sp_args), {"Adults": INT},
                              "One line per reservation and special request. Sorted by room number (no room yet last), "
                              "then special request, then guest name.", 24, 14, totals=False)]))
    # 9.2.29: in-house guests by company or party, with CRS number and folio numbers
    miss = needs("inhouseacct")
    rs.append(Report("inhouseacct", "In-House Guests by Company or Party", "Front office - live from OPERA",
                     "Everyone checked in right now, grouped by company (else group block, party or travel agent), by "
                     "room: confirmation, CRS number and the folio numbers produced so far. Company or party = part of a "
                     "company, travel agent, block or party name or code (empty = everyone). Folio numbers exist once a "
                     "folio has been printed or settled, so most in-house guests have none yet.", live=True,
                     params=[("account", "Company or party", "text")], missing=miss,
                     cards=[] if miss else [
                         card("In house by company or party", L.inhouse_accounts_sql(probe, opt("account", "'ALL'")), {},
                              "Sorted by company / party, then room number.", 24, 14, totals=False)]))
    # 9.2.28: guests to write to (concierge pre-arrival, arrival day, day before departure), with e-mail - live, restricted
    miss = (needs("guestcomms") or "").replace("DBA script 03e", "dba_kit\\02_grants_and_views.sql") or None
    if not miss and not L.guest_email_source(probe):
        miss = ("needs the guest e-mail view: the DBA re-runs dba_kit\\02_grants_and_views.sql and answers Y to "
                "option E (V_ANALYTICS_GUEST_EMAIL)")
    rs.append(Report("guestcomms", "Guest Communication List", "Front office - live from OPERA",
                     "Guests to write to, with their e-mail address: Pre-arrival = arriving in 3 to 5 days, Arriving "
                     "today, Departing tomorrow - counted from the date (empty = business date). Name, e-mail, arrival, "
                     "departure, room, room type, adults, VIP, confirmation and special requests. Read live from OPERA "
                     "and never stored; download as CSV for a mail merge.", live=True,
                     params=[("send", "Send", "list:Pre-arrival (arriving in 3 to 5 days)|Arriving today|Departing tomorrow"),
                             ("report_date", "Counted from", "date"),
                             ("guests", "Guests", "list:With e-mail|All")],
                     missing=miss,
                     cards=[] if miss else [
                         card("Guests to write to", L.guest_comms_sql(probe, opt("report_date", "CAST(NULL AS DATE)"),
                                                                       opt("send", "'Pre-arrival'"), opt("guests", "'With e-mail'")),
                              {"Nights": INT, "Adults": INT},
                              "Ordered by arrival (departure for Departing tomorrow), then guest name. Guests = All also "
                              "lists those without an e-mail in OPERA.", 24, 14, totals=False)]))
    miss = (needs("specialcodes") or "").replace("DBA script 03e", "dba_kit\\02_grants_and_views.sql") or None
    if not miss and not probe.has("SPECIAL_REQUESTS", "SPECIAL_REQUEST", "RESORT"):
        miss = "needs read access to SPECIAL_REQUESTS (dba_kit\\02_grants_and_views.sql)"
    rs.append(Report("specialcodes", "Special Request Codes", "Front office - live from OPERA",
                     "The property's special request codes and descriptions as set up in OPERA, with how many reservations "
                     "arriving in the next 30 days carry each one.", live=True, missing=miss,
                     cards=[] if miss else [
                         card("Special request codes", L.special_codes_sql(probe), {"Arriving in the next 30 days": INT},
                              "In OPERA's order. Inactive codes stay listed for older reservations.", 24, 10,
                              totals=False)]))
    miss = needs("workorders")
    wo_from, wo_to = opt("date_from", f"({bd_ora} - 30)"), opt("date_to", bd_ora)
    rs.append(Report("workorders", "Maintenance Work Orders", "Rooms",
                     "Work orders still open (oldest first), housekeeping maintenance requests, and work orders completed "
                     "in a period with how long they took. Default: completed in the last 30 days.", live=True,
                     params=[("date_from", "Completed from", "date"), ("date_to", "Completed to", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Open work orders", L.work_orders_sql(probe, True), {"Days open": INT}, "Work orders created in the last 365 days and not completed. Older ones still open in OPERA are left out - close them in OPERA.", 24, 10,
                              totals=False,
                              chart=ch("hbar", "Category", ["Open work orders"], "Open work orders by category", agg="count",
                                       colors={"Open work orders": C_TY}, fmt={"Open work orders": INT}, top=12)),
                         *([card("Housekeeping maintenance requests - open", L.hk_maintenance_sql(probe), {"Days open": INT},
                                 None, 24, 8, totals=False)] if "ROOM_MAINTENANCE" in probe.cols else []),
                         card("Completed work orders", L.work_orders_sql(probe, False, wo_from, wo_to),
                              {"Days to complete": {"decimals": 1}}, None, 24, 10, totals=False)]))

    # ---------------- Changes log (OPERA's user activity log, live) ----------------
    miss = probe.missing(*L.NEEDS["changes"])
    miss = f"needs read access to {', '.join(miss)} (DBA script 03h)" if miss else None
    ch_from, ch_to = opt("date_from", f"({bd_ora} - 1)"), opt("date_to", bd_ora)
    rs.append(Report("changes", "Changes Log", "Finance",
                     "Who changed what, and when: every reservation change (rate, dates, room type, status, source...) "
                     "and every financial correction with a reason, from OPERA's own activity log. Default: yesterday "
                     "and today.", live=True,
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Changes by user", L.changes_by_user_sql(probe, ch_from, ch_to), {"Changes": INT}, None,
                              24, 8, chart=ch("hbar", "User", ["Changes"], "Changes by user", agg="sum",
                                              colors={"Changes": C_TY}, fmt={"Changes": INT}, top=15)),
                         card("Reservation changes", L.resv_changes_sql(probe, ch_from, ch_to), {}, None, 24, 14,
                              totals=False),
                         *([card("Financial corrections with a reason", L.fin_changes_sql(probe, ch_from, ch_to), {}, None,
                                 24, 10, totals=False)] if "FIN$_TRAN_ACTION" in probe.cols else [])]))

    # ---------------- rooming list, cancellation and no-show lists (live) ----------------
    def needs_v84(key):
        m = probe.missing(*L.NEEDS[key])
        return f"needs read access to {', '.join(m)}" if m else None

    lost_fmt = {"Rate": MONEY2, "Booked room revenue": MONEY2, "Nights": INT, "Days before arrival": INT}
    miss = needs_v84("rooming")
    rl_from, rl_to = opt("date_from", bd_ora), opt("date_to", f"({bd_ora} + 30)")
    rs.append(Report("rooming", "Rooming List", "Front office - live from OPERA",
                     "Every guest booked in a group block, by block and room. Enter a block code for one group, or leave "
                     "it empty for all blocks. Default: arrivals today to 30 days ahead.", live=True,
                     params=[("block", "Block code", "text"), ("date_from", "Arrivals from", "date"),
                             ("date_to", "Arrivals to", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Rooming list", L.rooming_sql(probe, rl_from, rl_to), {**guest_fmt, "Nights": INT},
                              "Sorted by block, then room. Guests without a room number yet are listed last in each block.",
                              24, 16)]))
    miss = needs_v84("cancellations")
    cx_from, cx_to = opt("date_from", f"({bd_ora} - 1)"), opt("date_to", bd_ora)
    rs.append(Report("cancellations", "Cancellation List", "Front office - live from OPERA",
                     "Reservations cancelled in the period: when, reason, how far ahead, and the booked room revenue "
                     "lost. Default: yesterday and today.", live=True,
                     params=[("date_from", "Cancelled from", "date"), ("date_to", "Cancelled to", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Cancellations by reason", L.lost_summary_sql(probe, "cancelled", cx_from, cx_to),
                              {"Reservations": INT, "Room nights": INT, "Booked room revenue": MONEY0}, None, 24, 6,
                              chart=ch("hbar", "Reason", ["Room nights"], "Room nights cancelled by reason",
                                       colors={"Room nights": C_TY}, fmt={"Room nights": INT}, top=12)),
                         card("Cancelled reservations", L.lost_resv_sql(probe, "cancelled", cx_from, cx_to), lost_fmt,
                              "Booked room revenue = the room rate over all nights as booked. Sharers in the same room "
                              "each show the room rate. 'Last changed by' is the last OPERA user to touch the reservation "
                              "(usually whoever cancelled it).", 24, 14)]))
    miss = needs_v84("noshows")
    ns_from, ns_to = opt("date_from", f"({bd_ora} - 1)"), opt("date_to", f"({bd_ora} - 1)")
    rs.append(Report("noshows", "No-show List", "Front office - live from OPERA",
                     "Guests who did not arrive, by arrival date, with guarantee and booked room revenue. Default: last "
                     "night.", live=True,
                     params=[("date_from", "Arrivals from", "date"), ("date_to", "Arrivals to", "date")], missing=miss,
                     cards=[] if miss else [
                         card("No-shows by market", L.lost_summary_sql(probe, "noshow", ns_from, ns_to),
                              {"Reservations": INT, "Room nights": INT, "Booked room revenue": MONEY0}, None, 24, 5),
                         card("No-show reservations", L.lost_resv_sql(probe, "noshow", ns_from, ns_to), lost_fmt,
                              "Guarantee shows whether a no-show charge applies under the booking terms. Check the "
                              "folio in OPERA for the charge itself.", 24, 12)]))

    # ---------------- warehouse - repeat guests, accompanying guests ----------------
    LASTW = "(SELECT MAX(business_date) FROM hotel.daily_actuals)"
    period = ("p AS (SELECT (\n" + opt("date_from", f"hotel.fy_start({LASTW})") + "\n)::date AS d_from, (\n" +
              opt("date_to", LASTW) + "\n)::date AS d_to)")
    # one pass over each guest's reservations (window functions): visit number, previous departure, next stay
    stays_cte = f"""WITH {period},
allr AS (
  SELECT resort, resv_id, profile_id, arrival_date, departure_date, status
  FROM reporting.v_resv_profiles
  WHERE profile_id IS NOT NULL AND COALESCE(name_usage_type, 'DG') <> 'AG'
    AND status IN ('CHECKED OUT', 'CHECKED IN', 'RESERVED')),
n AS (
  SELECT allr.*,
         COALESCE(SUM(CASE WHEN status = 'CHECKED OUT' THEN 1 ELSE 0 END) OVER w, 0) AS prior,
         MAX(CASE WHEN status = 'CHECKED OUT' THEN departure_date END) OVER w AS prev_dep,
         LEAD(arrival_date) OVER (PARTITION BY resort, profile_id ORDER BY arrival_date, resv_id) AS next_arr
  FROM allr
  WINDOW w AS (PARTITION BY resort, profile_id ORDER BY arrival_date, resv_id
               ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)),
s AS (
  SELECT n.resort, n.resv_id, n.profile_id, n.arrival_date, n.departure_date, n.prior, n.prev_dep, n.next_arr,
         GREATEST(n.departure_date - n.arrival_date, 0) AS nights,
         CASE WHEN n.arrival_date >= p.d_from THEN 'TY' ELSE 'LY' END AS yr
  FROM n CROSS JOIN p
  WHERE n.status IN ('CHECKED OUT', 'CHECKED IN')
    AND (n.arrival_date BETWEEN p.d_from AND p.d_to
         OR n.arrival_date BETWEEN (p.d_from - INTERVAL '1 year')::date AND (p.d_to - INTERVAL '1 year')::date)),
m AS (
  SELECT st.resv_name_id::BIGINT AS resv_id, SUM(COALESCE(st.room_revenue, 0)) AS room_revenue,
         SUM(CASE WHEN COALESCE(st.nights, 0) > 0 THEN COALESCE(st.adults, 0) + COALESCE(st.children, 0) ELSE 0 END) AS guest_nights
  FROM reporting.v_stat_nightly st CROSS JOIN p
  WHERE st.business_date >= (p.d_from - INTERVAL '1 year') AND st.business_date < p.d_to + 61
  GROUP BY st.resv_name_id),
b AS (SELECT s.*, COALESCE(m.room_revenue, 0) AS room_revenue, COALESCE(m.guest_nights, 0) AS guest_nights,
             (s.prior > 0) AS is_repeat
      FROM s LEFT JOIN m ON m.resv_id = s.resv_id)"""
    rep_fmt = {"Guests": INT, "First visit": INT, "Repeat": INT, "Repeat %": PCT1, "Repeat % last year": PCT1,
               "Stays - first visit": INT, "Stays - repeat": INT, "Avg nights - first visit": {"decimals": 1},
               "Avg nights - repeat": {"decimals": 1}, "Room revenue - first visit": MONEY0, "Room revenue - repeat": MONEY0,
               "Revenue per guest night - first visit": MONEY2, "Revenue per guest night - repeat": MONEY2}
    # ---------------- Guest Loyalty Explorer (anonymous profile numbers; names only in Top Repeat Guests) -----
    GL_BANDS = "All|1 visit|2 visits|3-4 visits|5-9 visits|10+ visits"
    GL_MONTHS = "All|" + "|".join(("January", "February", "March", "April", "May", "June", "July", "August", "September",
                                   "October", "November", "December"))
    gl_f = """WITH f AS (
  SELECT p.* FROM reporting.v_guest_loyalty_profiles p
  WHERE 1 = 1
  [[AND (UPPER({{band}}) = 'ALL' OR UPPER(p.band) = UPPER({{band}}))]]
  [[AND (UPPER({{guests}}) LIKE 'ALL%' OR NOT p.companion_only)]]
  [[AND (UPPER({{status}}) = 'ALL' OR UPPER(p.status) = UPPER({{status}}))]]
  [[AND (UPPER({{pref_month}}) = 'ALL' OR UPPER(p.preferred_month_name) = UPPER({{pref_month}}))]]
  [[AND UPPER(p.country) = UPPER({{country}})]]
  [[AND (UPPER(p.market_code) = UPPER({{market}}) OR UPPER(p.market) = UPPER({{market}}))]]
)"""
    gl_bands_cols = ", ".join(f"COUNT(*) FILTER (WHERE f.band = '{b}') AS \"{b}\"" for b in GL_BANDS.split("|")[1:])
    gl_bands_v = ", ".join(f"COUNT(*) FILTER (WHERE f.band = '{b}') AS \"{b}\"" for b in GL_BANDS.split("|")[1:])
    gl_fmt = {b: INT for b in GL_BANDS.split("|")[1:]}
    gl_fmt.update({"Guests": INT, "Visits": INT, "Revenue": MONEY0, "Avg rate": MONEY2, "Revenue per guest": MONEY0,
                   "Repeat %": PCT1, "Active %": PCT1})
    gl_stack = {"1 visit": "#BBD3EC", "2 visits": "#7FAEDB", "3-4 visits": "#4A8BCB", "5-9 visits": "#2F6FB3",
                "10+ visits": "#1B4A80"}
    rs.append(Report("guestloyalty", "Guest Loyalty Explorer", "Partners and guests",
                     "Every guest by how many times they have come back: when they like to travel, how long they stay, how far "
                     "ahead they book, who brings them, where they come from, what they book and whether they are still "
                     "coming. One person with several OPERA profiles is counted once (matched on name and birthday inside "
                     "OPERA), back-to-back reservations are one visit, and complimentary / house-use stays are left out. "
                     "Anonymous profile numbers only - for names use Top Repeat Guests. Completed stays since 2013.",
                     params=[("band", "Visits", "list:" + GL_BANDS), ("guests", "Guests", "list:All incl. partners|Main guests only"),
                             ("status", "Status", "list:All|Active (last 2 years)|Lapsed (2+ years)"),
                             ("pref_month", "Usual travel month", "list:" + GL_MONTHS),
                             ("country", "Country code (e.g. US)", "text"), ("market", "Market code", "text")],
                     cards=[
                         card("Summary by number of visits", gl_f + """
SELECT f.band AS "Visits band", COUNT(*) AS "Guests", COUNT(*) FILTER (WHERE NOT f.companion_only) AS "Main guests",
       COUNT(*) FILTER (WHERE f.companion_only) AS "Partners", SUM(f.visits) AS "Visits",
       ROUND(AVG(f.avg_nights), 1) AS "Avg nights", ROUND(AVG(f.avg_lead_days)) AS "Avg days booked ahead",
       ROUND(AVG(f.avg_gap_months), 1) AS "Avg months between visits",
       ROUND(SUM(f.revenue) / NULLIF(SUM(f.nights), 0), 2) AS "Avg rate", ROUND(AVG(f.revenue)) AS "Revenue per guest",
       ROUND(100.0 * COUNT(*) FILTER (WHERE f.status LIKE 'Active%') / COUNT(*), 1) AS "Active %",
       COUNT(*) FILTER (WHERE f.next_arrival >= CURRENT_DATE) AS "Booked to come back",
       SUM(f.profiles - 1) AS "Extra OPERA profiles merged"
FROM f GROUP BY f.band, f.band_order ORDER BY f.band_order""",
                              dict(gl_fmt, **{"Main guests": INT, "Partners": INT, "Booked to come back": INT,
                                              "Extra OPERA profiles merged": INT}),
                              "One row per band. Avg rate = room revenue per night. Active = stayed in the last 2 years. "
                              "Booked to come back = has a reservation for the coming year. Extra profiles merged = "
                              "duplicate OPERA profiles counted as the same person.", 24, 7, totals=False,
                              chart=ch("bar", "Visits band", ["Guests"], "Guests by number of visits", colors={"Guests": C_TY})),
                         card("Usual travel month", gl_f + f"""
SELECT to_char(make_date(2000, f.preferred_month, 1), 'Mon') AS "Month", COUNT(*) AS "Guests", {gl_bands_cols}
FROM f GROUP BY f.preferred_month ORDER BY f.preferred_month""", gl_fmt,
                              "The month each guest arrives in most often (their latest visit decides a tie). Use it to time "
                              "offers: write to guests a few months before their usual month.", 24, 7, totals=True,
                              chart=ch("bar", "Month", GL_BANDS.split("|")[1:], "Guests by usual travel month",
                                       colors=gl_stack, stack=True)),
                         card("Arrivals by month - all visits", gl_f + f"""
SELECT to_char(make_date(2000, EXTRACT(MONTH FROM v.arrival_date)::int, 1), 'Mon') AS "Month", COUNT(*) AS "Visits",
       {gl_bands_v}
FROM reporting.rpt_guest_visits v JOIN f ON f.resort = v.resort AND f.person_id = v.person_id
GROUP BY EXTRACT(MONTH FROM v.arrival_date) ORDER BY EXTRACT(MONTH FROM v.arrival_date)""", gl_fmt,
                              "Every visit by the month of arrival, split by how loyal the guest is: when regulars travel "
                              "compared with first-timers.", 24, 7, totals=True),
                         card("Arrival day of the week", gl_f + f"""
SELECT to_char(v.arrival_date, 'Dy') AS "Day", COUNT(*) AS "Visits", ROUND(AVG(v.nights), 1) AS "Avg nights", {gl_bands_v}
FROM reporting.rpt_guest_visits v JOIN f ON f.resort = v.resort AND f.person_id = v.person_id
GROUP BY EXTRACT(DOW FROM v.arrival_date), to_char(v.arrival_date, 'Dy') ORDER BY EXTRACT(DOW FROM v.arrival_date)""",
                              gl_fmt, "Visits by arrival day, Sunday first.", 12, 7, totals=False),
                         card("Length of stay", gl_f + f"""
SELECT CASE WHEN v.nights <= 3 THEN '1-3 nights' WHEN v.nights <= 5 THEN '4-5 nights' WHEN v.nights <= 7 THEN '6-7 nights'
            WHEN v.nights <= 10 THEN '8-10 nights' ELSE '11+ nights' END AS "Stay", COUNT(*) AS "Visits", {gl_bands_v}
FROM reporting.rpt_guest_visits v JOIN f ON f.resort = v.resort AND f.person_id = v.person_id
GROUP BY 1 ORDER BY MIN(v.nights)""", gl_fmt, "Visits by length of stay.", 12, 7, totals=False),
                         card("Booking lead time", gl_f + f"""
SELECT CASE WHEN v.lead_days <= 7 THEN '0-7 days' WHEN v.lead_days <= 30 THEN '8-30 days' WHEN v.lead_days <= 90 THEN '31-90 days'
            WHEN v.lead_days <= 180 THEN '91-180 days' WHEN v.lead_days <= 365 THEN '181-365 days' ELSE 'Over a year' END
         AS "Booked ahead", COUNT(*) AS "Visits", {gl_bands_v}
FROM reporting.rpt_guest_visits v JOIN f ON f.resort = v.resort AND f.person_id = v.person_id
WHERE v.lead_days >= 0
GROUP BY 1 ORDER BY MIN(v.lead_days)""", gl_fmt,
                              "How far ahead each visit was booked. Regulars often book earlier - a reason to open next "
                              "season's rates to them first.", 24, 6, totals=True),
                         card("By travel agent / booking source - 30 largest", gl_f + """
SELECT f.agent_name AS "Travel agent / source", COUNT(*) AS "Guests",
       COUNT(*) FILTER (WHERE f.visits >= 2) AS "Repeat guests",
       ROUND(100.0 * COUNT(*) FILTER (WHERE f.visits >= 2) / COUNT(*), 1) AS "Repeat %",
       ROUND(AVG(f.visits), 2) AS "Avg visits", SUM(f.revenue) AS "Revenue"
FROM f GROUP BY f.agent_name ORDER BY 2 DESC FETCH FIRST 30 ROWS ONLY""", dict(gl_fmt, **{"Repeat guests": INT}),
                              "The agent or company on the guest's visits most often (direct = no agent). Shows which partners "
                              "bring guests who come back.", 24, 9, totals=False),
                         card("By market", gl_f + """
SELECT f.market AS "Market", COUNT(*) AS "Guests", COUNT(*) FILTER (WHERE f.visits >= 2) AS "Repeat guests",
       ROUND(100.0 * COUNT(*) FILTER (WHERE f.visits >= 2) / COUNT(*), 1) AS "Repeat %",
       ROUND(AVG(f.visits), 2) AS "Avg visits", ROUND(SUM(f.revenue) / NULLIF(SUM(f.nights), 0), 2) AS "Avg rate"
FROM f GROUP BY f.market ORDER BY 2 DESC""", dict(gl_fmt, **{"Repeat guests": INT}),
                              "Each guest's usual market code.", 12, 8, totals=False),
                         card("By country - 25 largest", gl_f + """
SELECT f.country AS "Country", COUNT(*) AS "Guests", COUNT(*) FILTER (WHERE f.visits >= 2) AS "Repeat guests",
       ROUND(100.0 * COUNT(*) FILTER (WHERE f.visits >= 2) / COUNT(*), 1) AS "Repeat %",
       ROUND(AVG(f.visits), 2) AS "Avg visits", ROUND(SUM(f.revenue) / NULLIF(SUM(f.nights), 0), 2) AS "Avg rate"
FROM f GROUP BY f.country ORDER BY 2 DESC FETCH FIRST 25 ROWS ONLY""", dict(gl_fmt, **{"Repeat guests": INT}),
                              "Country from OPERA's night-audit statistics (not recorded = mostly stays from before the "
                              "statistics were loaded).", 12, 8, totals=False),
                         card("Room type and rate", gl_f + """
SELECT f.room_type AS "Usual room type", COUNT(*) AS "Guests", COUNT(*) FILTER (WHERE f.visits >= 2) AS "Repeat guests",
       ROUND(100.0 * COUNT(*) FILTER (WHERE f.visits >= 2) / COUNT(*), 1) AS "Repeat %",
       ROUND(SUM(f.revenue) / NULLIF(SUM(f.nights), 0), 2) AS "Avg rate", ROUND(AVG(f.revenue)) AS "Revenue per guest"
FROM f GROUP BY f.room_type ORDER BY 2 DESC""", dict(gl_fmt, **{"Repeat guests": INT}),
                              "The room type each guest books most often, with the average room rate per night.", 12, 8,
                              totals=False),
                         card("Time between visits", gl_f + """
SELECT CASE WHEN f.avg_gap_months < 6 THEN 'Under 6 months' WHEN f.avg_gap_months < 12 THEN '6-11 months'
            WHEN f.avg_gap_months < 18 THEN '12-17 months' WHEN f.avg_gap_months < 24 THEN '18-23 months'
            WHEN f.avg_gap_months < 36 THEN '24-35 months' ELSE '3 years or more' END AS "Usual gap",
       COUNT(*) AS "Guests", ROUND(AVG(f.visits), 1) AS "Avg visits"
FROM f WHERE f.visits >= 2 GROUP BY 1 ORDER BY MIN(f.avg_gap_months)""", dict(gl_fmt, **{"Avg visits": {"decimals": 1}}),
                              "Guests with 2 or more visits, by their average time between arrivals. Most regulars come "
                              "back once a year; a guest past their usual gap is due an invitation.", 12, 7, totals=True),
                         card("Recency - active and lapsed", gl_f + """
SELECT f.band AS "Visits band", COUNT(*) AS "Guests",
       COUNT(*) FILTER (WHERE f.last_departure >= CURRENT_DATE - INTERVAL '12 months') AS "Stayed in last 12 months",
       COUNT(*) FILTER (WHERE f.last_departure < CURRENT_DATE - INTERVAL '12 months'
                          AND f.last_departure >= CURRENT_DATE - INTERVAL '24 months') AS "12-24 months ago",
       COUNT(*) FILTER (WHERE f.last_departure < CURRENT_DATE - INTERVAL '24 months'
                          AND f.last_departure >= CURRENT_DATE - INTERVAL '36 months') AS "Lapsed 2-3 years",
       COUNT(*) FILTER (WHERE f.last_departure < CURRENT_DATE - INTERVAL '36 months'
                          AND f.last_departure >= CURRENT_DATE - INTERVAL '60 months') AS "Lapsed 3-5 years",
       COUNT(*) FILTER (WHERE f.last_departure < CURRENT_DATE - INTERVAL '60 months') AS "Lapsed 5+ years",
       COUNT(*) FILTER (WHERE f.next_arrival >= CURRENT_DATE) AS "Booked to come back"
FROM f GROUP BY f.band, f.band_order ORDER BY f.band_order""", None,
                              "When each guest last stayed. Lapsed regulars (2+ visits, not seen for 2 years or more) are "
                              "the win-back list: names in Top Repeat Guests with Status = Lapsed.", 24, 7, totals=True),
                         card("Coming back - next 90 days", gl_f + f"""
SELECT (f.next_arrival - EXTRACT(DOW FROM f.next_arrival)::int) AS "Week from (Sunday)", COUNT(*) AS "Returning guests",
       {", ".join(f"COUNT(*) FILTER (WHERE f.band = '{b}') AS \"{b}\"" for b in GL_BANDS.split("|")[1:])}
FROM f WHERE f.visits >= 1 AND f.next_arrival >= CURRENT_DATE AND f.next_arrival < CURRENT_DATE + 90
GROUP BY 1 ORDER BY 1""", gl_fmt,
                              "Guests who have stayed before and are booked to arrive in the next 90 days, by week - for "
                              "welcome amenities and VIP planning. Names: Arrivals or Top Repeat Guests.", 24, 7, totals=True),
                     ]))

    rs.append(Report("repeat", "Repeat Guests", "Partners and guests",
                     "First visit vs repeat guests by arrival month: stays, nights, room revenue and revenue per guest "
                     "night, with last year; loyalty bands and how often guests come back. Main guest of each reservation, "
                     "anonymous profile numbers only. "
                     "Default: this fiscal year to the last night loaded.",
                     params=[("date_from", "Arrivals from", "date"), ("date_to", "Arrivals to", "date")],
                     cards=[
                         card("By month - first visit vs repeat", stays_cte + """,
mo AS (
  SELECT yr, date_trunc('month', arrival_date)::date AS mon,
         COUNT(DISTINCT profile_id) AS guests,
         COUNT(DISTINCT profile_id) FILTER (WHERE NOT is_repeat) AS first_g,
         COUNT(DISTINCT profile_id) FILTER (WHERE is_repeat) AS rep_g,
         COUNT(*) FILTER (WHERE NOT is_repeat) AS first_s, COUNT(*) FILTER (WHERE is_repeat) AS rep_s,
         AVG(nights) FILTER (WHERE NOT is_repeat) AS first_n, AVG(nights) FILTER (WHERE is_repeat) AS rep_n,
         SUM(room_revenue) FILTER (WHERE NOT is_repeat) AS first_rev, SUM(room_revenue) FILTER (WHERE is_repeat) AS rep_rev,
         SUM(guest_nights) FILTER (WHERE NOT is_repeat) AS first_gn, SUM(guest_nights) FILTER (WHERE is_repeat) AS rep_gn
  FROM b GROUP BY yr, date_trunc('month', arrival_date))
SELECT t.mon AS "Month", t.guests AS "Guests", t.first_g AS "First visit", t.rep_g AS "Repeat",
       ROUND(100.0 * t.rep_g / NULLIF(t.guests, 0), 1) AS "Repeat %",
       ROUND(100.0 * l.rep_g / NULLIF(l.guests, 0), 1) AS "Repeat % last year",
       t.first_s AS "Stays - first visit", t.rep_s AS "Stays - repeat",
       ROUND(t.first_n, 1) AS "Avg nights - first visit", ROUND(t.rep_n, 1) AS "Avg nights - repeat",
       t.first_rev AS "Room revenue - first visit", t.rep_rev AS "Room revenue - repeat",
       ROUND(t.first_rev / NULLIF(t.first_gn, 0), 2) AS "Revenue per guest night - first visit",
       ROUND(t.rep_rev / NULLIF(t.rep_gn, 0), 2) AS "Revenue per guest night - repeat"
FROM mo t LEFT JOIN mo l ON l.yr = 'LY' AND l.mon = (t.mon - INTERVAL '1 year')::date
WHERE t.yr = 'TY'
ORDER BY t.mon""", rep_fmt, "A guest is a repeat when the same OPERA profile checked out before. Room revenue is OPERA's "
                           "nightly room revenue for the stay (sharers in the same room: on the main reservation).", 24, 9,
                              totals=False,
                              chart=ch("bar", "Month", ["Repeat %", "Repeat % last year"], "Repeat guests % vs last year",
                                       colors={"Repeat %": C_TY, "Repeat % last year": C_LY}, fmt={"Repeat %": PCT1})),
                         card("Loyalty bands - visit number of each stay", stays_cte + """
SELECT CASE WHEN prior = 0 THEN '1st visit' WHEN prior = 1 THEN '2nd visit' WHEN prior <= 4 THEN '3-5 visits'
            WHEN prior <= 9 THEN '6-10 visits' ELSE '11+ visits' END AS "Visit",
       COUNT(DISTINCT profile_id) AS "Guests", COUNT(*) AS "Stays", SUM(nights) AS "Room nights",
       SUM(room_revenue) AS "Room revenue", ROUND(SUM(room_revenue) / NULLIF(SUM(guest_nights), 0), 2) AS "Revenue per guest night"
FROM b WHERE yr = 'TY'
GROUP BY 1 ORDER BY MIN(prior)""", {"Guests": INT, "Stays": INT, "Room nights": INT, "Room revenue": MONEY0,
                                     "Revenue per guest night": MONEY2}, None, 12, 6),
                         card("Coming back", stays_cte + """
SELECT ROUND(AVG((arrival_date - prev_dep) / 30.4) FILTER (WHERE yr = 'TY' AND is_repeat), 1)
         AS "Average months between visits",
       COUNT(DISTINCT profile_id) FILTER (WHERE yr = 'LY' AND NOT is_repeat) AS "First-time guests same period last year",
       COUNT(DISTINCT profile_id) FILTER (WHERE yr = 'LY' AND NOT is_repeat AND next_arr IS NOT NULL)
         AS "Of them: came back or booked again"
FROM b""", {"First-time guests same period last year": INT, "Of them: came back or booked again": INT,
            "Average months between visits": {"decimals": 1}},
                              "Came back = checked in again, or holds a booking, after that first visit.", 12, 6,
                              totals=False)]))

    # MATERIALIZED - computed once and hash-joined (the paid-rooms table had hit the 60 s limit)
    acc_cte = f"""WITH {period},
nt AS MATERIALIZED (
  SELECT st.resv_name_id::BIGINT AS resv_id, date_trunc('month', st.business_date)::date AS mon,
         CASE WHEN st.business_date::date >= p.d_from THEN 'TY' ELSE 'LY' END AS yr,
         CASE WHEN COALESCE(st.complimentary_yn, 'N') = 'Y' OR COALESCE(st.house_use_yn, 'N') = 'Y'
              THEN 'Comp & house use' ELSE 'Paid' END AS kind,
         COALESCE(st.nights, 0) AS rn, COALESCE(st.adults, 0) + COALESCE(st.children, 0) AS guests,
         COALESCE(st.room_revenue, 0) AS rev
  FROM reporting.v_stat_nightly st CROSS JOIN p
  WHERE COALESCE(st.nights, 0) > 0
    AND ((st.business_date >= p.d_from AND st.business_date < p.d_to + 1)
         OR (st.business_date >= p.d_from - INTERVAL '1 year' AND st.business_date < p.d_to + 1 - INTERVAL '1 year'))),
ag AS MATERIALIZED (
  SELECT parent_resv_id::BIGINT AS parent_resv_id, COUNT(*) AS n_ag FROM reporting.v_resv_profiles
  WHERE name_usage_type = 'AG' AND parent_resv_id IS NOT NULL AND status NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST')
  GROUP BY 1),
x AS MATERIALIZED (SELECT nt.*, COALESCE(ag.n_ag, 0) AS acc FROM nt LEFT JOIN ag ON ag.parent_resv_id = nt.resv_id)"""
    acc_fmt = {"Room nights": INT, "Main guests with accompanying guests": INT, "Room nights with accompanying guests": INT,
               "Accompanying guest nights": INT, "Share of guest nights": PCT1, "Accompanying guest nights last year": INT,
               "Change": INT}
    rs.append(Report("accompany", "Accompanying Guests", "Partners and guests",
                     "OPERA's accompanying guests (profiles added to a reservation), paid vs comp & house use (from the "
                     "main reservation), by month vs last year, and what paid rooms earn with and without them. "
                     "Default: this fiscal year to the last night loaded.",
                     params=[("date_from", "Nights from", "date"), ("date_to", "Nights to", "date")],
                     cards=[
                         card("By month - paid vs comp & house use", acc_cte + """,
g AS (SELECT yr, mon, kind, SUM(rn) AS rn, COUNT(DISTINCT resv_id) FILTER (WHERE acc > 0) AS main_g,
             SUM(CASE WHEN acc > 0 THEN rn ELSE 0 END) AS rn_acc, SUM(acc) AS acc_n, SUM(guests) AS gn
      FROM x GROUP BY yr, mon, kind)
SELECT t.mon AS "Month", t.kind AS "Type", t.rn AS "Room nights", t.main_g AS "Main guests with accompanying guests",
       t.rn_acc AS "Room nights with accompanying guests", t.acc_n AS "Accompanying guest nights",
       ROUND(100.0 * t.acc_n / NULLIF(t.gn, 0), 1) AS "Share of guest nights",
       l.acc_n AS "Accompanying guest nights last year", t.acc_n - l.acc_n AS "Change"
FROM g t LEFT JOIN g l ON l.yr = 'LY' AND l.kind = t.kind AND l.mon = (t.mon - INTERVAL '1 year')::date
WHERE t.yr = 'TY'
ORDER BY t.mon, t.kind DESC""", acc_fmt,
                              "Accompanying guest = a profile added to the reservation in OPERA (name usage type AG), linked "
                              "to the main reservation; counted on each night the main reservation stays. Paid or comp & "
                              "house use = the main reservation's complimentary / house-use flag that night.", 24, 10,
                              chart=ch("bar", "Month", ["Accompanying guest nights"], "Accompanying guest nights by type",
                                       series="Type", colors={"Paid": C_TY, "Comp & house use": C_FC},
                                       fmt={"Accompanying guest nights": INT}, stack=True)),
                         card("Paid rooms - revenue with and without accompanying guests", acc_cte + """
SELECT mon AS "Month",
       SUM(rn) FILTER (WHERE acc > 0) AS "Room nights - with",
       SUM(rn) FILTER (WHERE acc = 0) AS "Room nights - without",
       ROUND(SUM(rev) FILTER (WHERE acc > 0) / NULLIF(SUM(rn) FILTER (WHERE acc > 0), 0), 2) AS "Revenue per room night - with",
       ROUND(SUM(rev) FILTER (WHERE acc = 0) / NULLIF(SUM(rn) FILTER (WHERE acc = 0), 0), 2) AS "Revenue per room night - without",
       ROUND(SUM(rev) FILTER (WHERE acc > 0) / NULLIF(SUM(guests) FILTER (WHERE acc > 0), 0), 2) AS "Revenue per guest night - with",
       ROUND(SUM(rev) FILTER (WHERE acc = 0) / NULLIF(SUM(guests) FILTER (WHERE acc = 0), 0), 2) AS "Revenue per guest night - without"
FROM x WHERE yr = 'TY' AND kind = 'Paid'
GROUP BY mon ORDER BY mon""", {"Room nights - with": INT, "Room nights - without": INT,
                               **{k: MONEY2 for k in ("Revenue per room night - with", "Revenue per room night - without",
                                                      "Revenue per guest night - with", "Revenue per guest night - without")}},
                              "Room revenue only. Guest nights = adults + children on the main reservation.", 24, 8,
                              totals=False)]))

    # ---------------- OPERA User Accounts (status from DBA script 03k; restricted) ----------------
    miss = needs_v84("useraccounts")
    if not miss and not any(c in probe.cols.get("V_ANALYTICS_USERS", {}) for c in ("INACTIVE_DATE", "ACCOUNT_LOCKED_OUT_YN")):
        miss = "needs the account status columns in V_ANALYTICS_USERS (dba_kit\\02_grants_and_views.sql)"
    rs.append(Report("useraccounts", "OPERA User Accounts", "Finance",
                     "Every OPERA login tied to this property: active, inactive, locked or expired, and how much it was "
                     "used here in the last 90 days. Shows leavers' logins that are still active and old logins still in "
                     "use. Who is logged in on which workstation, and logins open on several workstations at once. Login "
                     "names only.", live=True, missing=miss,
                     cards=[] if miss else [
                         card("OPERA logins - status and use", L.user_accounts_view(probe),
                              {"Reservation changes (90 days)": INT, "Financial entries (90 days)": INT},
                              "OPERA's user list is shared across the chain; listed here: default or last logged-in "
                              "property is this hotel, or the login made changes here in the last 90 days. Lines to "
                              "check are at the top. Deactivate leavers in OPERA (Configuration > Users).", 24, 16,
                              totals=False)] + ([] if miss or probe.missing("V_ANALYTICS_LOGINS") else [
                         card("Who is logged in where", L.logins_now_sql(probe), {},
                              "OPERA's current-login list: last log-in per login and workstation. 'Same login on several "
                              "workstations' = one login shared or left open - each person should have their own. OPERA "
                              "keeps no list of failed attempts; a login locked after failed attempts shows as Locked above.",
                              24, 12, totals=False),
                         card("Logins per workstation (90 days)", L.logins_per_station_sql(probe),
                              {"Logins used": INT}, None, 24, 8, totals=False)])))
    # ---------------- Room Keys Log (copied door-lock messages, one property, dated from key_data_start; restricted) ----------------
    keys_cte = f"""WITH p AS (SELECT (
{opt("date_from", "(CURRENT_DATE - 1)")}
)::date AS d_from, (
{opt("date_to", "CURRENT_DATE")}
)::date AS d_to),
k AS (
  SELECT e.*, COALESCE(c.label, e.command) AS key_type
  FROM reporting.v_key_events e LEFT JOIN hotel.key_commands c ON c.command = e.command),
kp AS (SELECT k.* FROM k CROSS JOIN p WHERE k.event_at::date BETWEEN p.d_from AND p.d_to),
occ AS (
  SELECT trim(s.room::text) AS room, s.business_date::date AS night, s.trunc_begin_date::date AS arr,
         s.trunc_end_date::date AS dep
  FROM reporting.v_stat_nightly s CROSS JOIN p
  WHERE s.business_date >= p.d_from - 1 AND s.business_date < p.d_to + 1 AND COALESCE(s.nights, 0) > 0),
st AS (
  SELECT kp.room, kp.event_at::date AS d, MIN(o.arr) AS arr, MAX(o.dep) AS dep
  FROM (SELECT DISTINCT room, event_at FROM kp) kp
  JOIN occ o ON o.room = kp.room AND o.night BETWEEN kp.event_at::date - 1 AND kp.event_at::date
  GROUP BY kp.room, kp.event_at::date),
x AS (
  SELECT kp.*, st.arr, st.dep, concat_ws('; ',
           CASE WHEN kp.event_at::date <= {LASTW} AND st.arr IS NULL THEN 'no guest in the room' END,
           CASE WHEN st.dep IS NOT NULL AND kp.valid_until::date > st.dep THEN 'valid after departure' END,
           CASE WHEN COUNT(*) FILTER (WHERE kp.command = 'KEY DUPLICATE') OVER (PARTITION BY kp.room, kp.event_at::date) >= 3
                THEN '3+ duplicates for the room that day' END,
           CASE WHEN kp.event_at::time >= TIME '23:00' OR kp.event_at::time < TIME '06:00' THEN 'between 23:00 and 06:00' END
         ) AS flags
  FROM kp LEFT JOIN st ON st.room = kp.room AND st.d = kp.event_at::date)"""
    key_cols = """SELECT event_at::date AS "Date", to_char(event_at, 'HH24:MI:SS') AS "Time", room AS "Room",
       key_type AS "Key type", n_keys AS "Keys", valid_until AS "Valid until", login_name AS "Made by",
       station AS "Workstation", encoder AS "Encoder", arr AS "Guest arrival", dep AS "Guest departure", NULLIF(flags, '') AS "Check"
FROM x"""
    rs.append(Report("roomkeys", "Room Keys Log", "Rooms",
                     "Room keys cut through the Visionline door-lock interface (this property only, from 2018), from OPERA's activity log: "
                     "when, which room, new / duplicate / changed / moved, how many keys, encoder, valid until, OPERA user "
                     "and workstation, with checks. No guest names. Default: yesterday and today.",
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")], restricted=True,
                     cards=[
                         card("Keys by user and workstation", keys_cte + """
SELECT login_name AS "Made by", station AS "Workstation", key_type AS "Key type", COUNT(*) AS "Key events",
       SUM(n_keys) AS "Keys cut", COUNT(*) FILTER (WHERE flags <> '') AS "With a check"
FROM x GROUP BY 1, 2, 3 ORDER BY 4 DESC""", {"Key events": INT, "Keys cut": INT, "With a check": INT},
                              None, 24, 7),
                         card("Keys to check", keys_cte + "\n" + key_cols + "\nWHERE flags <> ''\nORDER BY event_at DESC",
                              {}, None, 24, 10, totals=False),
                         card("All key events", keys_cte + "\n" + key_cols + "\nORDER BY event_at DESC", {},
                              "From OPERA's activity log (Visionline key entries). Key type names: hotel.key_commands.", 24, 14,
                              totals=False)]))

    # ---------------- live - finance, night audit, housekeeping, upgrades, birthdays ----------------
    def needs_03i(key, script="03i"):
        m = probe.missing(*L.NEEDS[key])
        return f"needs read access to {', '.join(m)} (DBA script {script})" if m else None

    last_closed = f"({bd_ora} - 1)"
    miss = needs_03i("trialbal")
    tb_date = opt("report_date", last_closed)
    rs.append(Report("trialbal", "Trial Balance", "Finance",
                     "OPERA's own trial balance for one business date: each ledger's debits, credits and net, for the day, "
                     "month to date and year to date, and every transaction code. Default: the last closed day.", live=True,
                     params=[("report_date", "Business date", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Ledger summary", L.trial_summary_sql(probe, tb_date),
                              {k: MONEY2 for k in ("Debit - day", "Credit - day", "Net - day", "Net - month to date",
                                                   "Net - year to date")}, None, 24, 5, totals=False),
                         card("By transaction code", L.trial_balance_sql(probe, tb_date),
                              {k: MONEY2 for k in ("Guest ledger debit", "Guest ledger credit", "Deposit ledger debit",
                                                   "Deposit ledger credit", "AR ledger debit", "AR ledger credit",
                                                   "Package ledger debit", "Package ledger credit", "Revenue", "Net amount",
                                                   "Gross amount")}, None, 24, 14)]))
    miss = needs_03i("cashier")
    cs_from, cs_to = opt("date_from", last_closed), opt("date_to", bd_ora)
    rs.append(Report("cashier", "Cashier Report", "Finance",
                     "Cashier shift closures (cash and cheques received, paid outs, drops, differences) and every cashier's "
                     "postings and payments by transaction code. Default: the last closed day and today.", live=True,
                     params=[("date_from", "Business date from", "date"), ("date_to", "Business date to", "date")],
                     missing=miss,
                     cards=[] if miss else [
                         card("Cashier closures", L.cashier_closures_sql(probe, cs_from, cs_to),
                              {k: MONEY2 for k in ("Cash received", "Cheques received", "Paid outs", "Cash drop",
                                                   "Cheque drop", "Cash drop difference")},
                              "Cash drop difference = cash dropped - (cash received - paid outs). Zero is balanced.", 24, 9),
                         card("Postings by cashier", L.cashier_postings_sql(probe, cs_from, cs_to),
                              {"Postings": INT, "Amount": MONEY2}, "Type is OPERA's transaction type for the code.", 24, 12)]))
    miss = needs_03i("taxcollected")
    tx_from = opt("date_from", f"TRUNC(ADD_MONTHS({bd_ora}, -1), 'MM')")
    tx_to = opt("date_to", last_closed)
    tx_cards = [] if miss else [
        card("Tax collected by month and tax", L.tax_by_month_sql(probe, tx_from, tx_to),
             {"Postings": INT, "Amount": MONEY2}, "For filing: each tax code per month. Adjustments are included.", 24, 10),
        card("By tax code", L.tax_by_code_sql(probe, tx_from, tx_to),
             {"Postings": INT, "Charged": MONEY2, "Adjusted": MONEY2, "Net collected": MONEY2}, None, 24, 8)]
    if not miss and not probe.missing("TRIAL_BALANCE"):
        tx_cards.append(card("Check against the trial balance", L.tax_vs_trial_sql(probe, tx_from, tx_to),
                             {k: MONEY2 for k in ("Tax postings", "Trial balance", "Difference")},
                             "OPERA's trial balance revenue for the same tax codes. The difference should be 0.", 24, 6,
                             totals=False))
    if not miss:
        tx_cards.append(card("Tax per bill", L.tax_by_bill_sql(probe, tx_from, tx_to),
                             {"Tax postings": INT, "Tax amount": MONEY2},
                             "Each bill (folio) with tax in the period: room, confirmation and stay dates. Up to 5,000 bills.",
                             24, 12))
    rs.append(Report("taxcollected", "Tax Collected", "Finance",
                     "Tax posted in the period from OPERA's tax transaction codes (GCT, room tax, bar tax and the like): by "
                     "month and code for filing, by code, per bill, and checked against OPERA's trial balance. Tax codes are "
                     "found from OPERA's transaction-code groups (setting TAX_TRX_GROUPS to choose them). Default: last month "
                     "to the last closed day.", live=True,
                     params=[("date_from", "Business date from", "date"), ("date_to", "Business date to", "date")],
                     missing=miss, cards=tx_cards))
    miss = needs_03i("nightaudit")
    na_date = opt("report_date", last_closed)
    na_from, na_to = opt("date_from", f"({bd_ora} - 14)"), opt("date_to", bd_ora)
    rs.append(Report("nightaudit", "Night Audit Close", "Finance",
                     "Did the day close cleanly? Business date status and ledgers for the last two weeks, the night audit "
                     "steps for one date, and reservations the audit flagged. Default: the last closed day.", live=True,
                     params=[("report_date", "Audit date", "date"), ("date_from", "Status from", "date"),
                             ("date_to", "Status to", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Business dates - status", L.na_status_sql(probe, na_from, na_to), {}, None, 24, 7,
                              totals=False),
                         card("Night audit steps", L.na_steps_sql(probe, na_date), {"Minutes": {"decimals": 1}}, None,
                              24, 10, totals=False),
                         card("Reservations flagged by the night audit", L.na_checks_sql(probe, na_date), {}, None, 24, 7,
                              totals=False)]))
    miss = needs_03i("comps")
    cp_from, cp_to = opt("date_from", f"TRUNC({bd_ora}, 'MM')"), opt("date_to", f"({bd_ora} - 1)")
    rs.append(Report("comps", "Comp & House Use Stays", "Finance",
                     "Complimentary and house-use stays with nights in the period: who, which room type, rate code and "
                     "market, nights and guests, and who authorised the reservation when OPERA records it. Totals by type "
                     "and market. Default: this month to the last closed night.", live=True,
                     params=[("date_from", "Nights from", "date"), ("date_to", "Nights to", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Comp and house use by market", L.comp_summary_sql(probe, cp_from, cp_to),
                              {"Reservations": INT, "Room nights": INT, "Guest nights": INT}, None, 24, 6,
                              chart=ch("hbar", "Market", ["Room nights"], "Comp and house-use room nights by market",
                                       agg="sum", colors={"Room nights": C_TY}, fmt={"Room nights": INT}, top=12)),
                         card("Comp and house-use stays", L.comp_stays_sql(probe, cp_from, cp_to),
                              {"Nights in period": INT, "Guests": INT, "Room revenue": MONEY2},
                              "From OPERA's nightly statistics (complimentary / house-use flags). OPERA's comp posting "
                              "codes are not used at this hotel, so there are no comp postings to list.", 24, 12)]))
    miss = needs_03i("attendants")
    rs.append(Report("attendants", "Attendant Sheets", "Rooms",
                     "Today's rooms by housekeeping section, with the section's attendants: departures, stayovers, "
                     "arrivals, VIPs, guests and credits. Enter a section code for one sheet, or leave it empty for all.",
                     live=True, params=[("section", "Section code", "text")], missing=miss,
                     cards=[] if miss else [
                         card("Attendant sheets", L.attendant_sheet_sql(probe), {"Guests": INT, "Credits": {"decimals": 1}},
                              "Attendants = staff assigned to the section in OPERA (Housekeeping > Attendants). "
                              "Print one section per sheet with the Section code filter.", 24, 16, totals=False)]))
    miss = needs_03i("upgradelog")
    ug_from, ug_to = opt("date_from", f"({bd_ora} - 1)"), opt("date_to", bd_ora)
    rs.append(Report("upgradelog", "Room Upgrade Log", "Rooms",
                     "Every room type change from OPERA's activity log: when, who, which workstation, what changed, and "
                     "whether the guest is in a better type than the one paid for. Default: yesterday and today.", live=True,
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Room type changes by user", L.upgrade_by_user_sql(probe, ug_from, ug_to),
                              {"Room type changes": INT, "Without rate change": INT}, None, 24, 6),
                         card("Room type changes", L.upgrade_log_sql(probe, ug_from, ug_to), {"Rate now": MONEY2},
                              "From OPERA's activity log entries 'RMTYPECH <from> -> <to>'. Booked (paid) type vs room type "
                              "now are for the arrival night.", 24, 12, totals=False)]))
    miss = needs_v84("roommoves")
    rs.append(Report("roommoves", "Room Moves Log", "Rooms",
                     "Every room move from OPERA's activity log, live: when, who, which workstation, confirmation, from "
                     "room to room, room type before and after, booked type, room now and the reason if one was written. "
                     "Show = All room changes adds first room assignments and unassignments. Default: yesterday and "
                     "today. Moves between nights are also in Room Upgrades (night-audit records).", live=True,
                     params=[("date_from", "From", "date"), ("date_to", "To", "date"),
                             ("move_kind", "Show", "list:Moves|All room changes")], missing=miss,
                     cards=[] if miss else [
                         card("Room changes by user", L.room_moves_by_user_sql(probe, ug_from, ug_to),
                              {"Room changes": INT, "Moves": INT, "With room type change": INT}, None, 24, 6),
                         card("Room moves", L.room_moves_sql(probe, ug_from, ug_to), {},
                              "From OPERA's activity log. Change = Not read means OPERA wrote the entry in a way this "
                              "report does not yet read - the change code shows which; tell support.", 24, 12,
                              totals=False)]))
    miss = needs_03i("birthdays", "03j - optional, needs management approval")
    if miss and L.birthdays_available(probe) and not probe.missing(*[t for t in L.NEEDS["birthdays"]
                                                                   if t != "V_ANALYTICS_BIRTHDAYS"]):
        miss = None   # birthdays come from OPERA's Birthday report file (load_birthdays.py)
    bdy_from, bdy_to = opt("date_from", bd_ora), opt("date_to", f"({bd_ora} + 6)")
    rs.append(Report("birthdays", "Birthdays", "Front office - live from OPERA",
                     "In-house and arriving guests whose birthday falls during their stay in the period (day and month "
                     "only; no year or age). Default: the next 7 days. When OPERA encrypts birth dates, upload OPERA's "
                     "Birthday report file in the Print portal (Birthdays) or drop it in imports\\birthdays.", live=True,
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Birthdays during the stay", L.birthdays_sql(probe, bdy_from, bdy_to), {}, None, 24, 12,
                              totals=False)]))
    miss = needs_v84("accompanylive")
    rs.append(Report("accompanylive", "Accompanying Guests - Staying", "Front office - live from OPERA",
                     "Accompanying guests staying on a date (today if empty), with the main guest, room, rate code and "
                     "market.", live=True, params=[("report_date", "Date", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Accompanying guests staying", L.accompanying_live_sql(probe, opt("report_date", bd_ora)),
                              {}, None, 24, 14, totals=False)]))
    tr_months = "All|" + "|".join(("January", "February", "March", "April", "May", "June", "July", "August",
                                   "September", "October", "November", "December"))
    rs.append(Report("toprepeat", "Top Repeat Guests", "Front office - live from OPERA",
                     "The 300 guests with the most stays: stays, nights, the month they usually travel, last departure and "
                     "current or next stay. Status = Lapsed lists regulars not seen for 2 years and not booked - the "
                     "win-back list; Usual month picks guests who usually travel in that month (for offers before it).",
                     live=True, missing=needs_v84("toprepeat"),
                     params=[("status", "Status", "list:Active or booked|Lapsed (2+ years)|All"),
                             ("pref_month", "Usual travel month", "list:" + tr_months),
                             ("min_stays", "At least ... stays", "list:2|3|5|10")],
                     cards=[] if needs_v84("toprepeat") else [
                         card("Top repeat guests", L.top_repeat_sql(probe, opt("status", "'Active or booked'"),
                                                                     opt("pref_month", "'All'"), opt("min_stays", "'2'")),
                              {"Stays": INT, "Nights": INT},
                              "One row per OPERA profile (a guest with two profiles shows twice - see Possible Duplicate "
                              "Profiles). Usual month = the month of most of their stays. Stays with no nights are left out. "
                              "Sorted by stays (most first), then by name.",
                              24, 14, totals=False)]))
    miss = needs_v84("directrepeat")
    rs.append(Report("directrepeat", "Repeat Guests - Direct, Full Rate", "Front office - live from OPERA",
                     "Repeat guests counted on direct, full-rate stays only: no complimentary or house-use stays, no "
                     "discounts, no military or travel-agent rate codes and no travel agent on the booking. For offers "
                     "and recognition aimed at guests who book direct. Same filters as Top Repeat Guests.",
                     live=True, missing=miss,
                     params=[("status", "Status", "list:Active or booked|Lapsed (2+ years)|All"),
                             ("pref_month", "Usual travel month", "list:" + tr_months),
                             ("min_stays", "At least ... direct stays", "list:2|3|5|10")],
                     cards=[] if miss else [
                         card("Repeat guests - direct, full rate",
                              L.direct_repeat_sql(probe, opt("status", "'Active or booked'"), opt("pref_month", "'All'"),
                                                  opt("min_stays", "'2'")),
                              {"Direct stays": INT, "Direct nights": INT, "All stays": INT},
                              L.direct_repeat_rule() + " All stays = every completed stay, for comparison. Next stay "
                              "direct = whether the current or next booking also meets the rule. Sorted by direct stays (most "
                              "first), then by name.", 24, 14, totals=False)]))
    miss = needs_v84("dupprofiles")
    rs.append(Report("dupprofiles", "Possible Duplicate Profiles", "Front office - live from OPERA",
                     "Guests who seem to have more than one OPERA profile - same surname and first name, and the same "
                     "birthday where OPERA has one. Merge them in OPERA (Profiles - Merge) so stays, preferences and "
                     "loyalty sit on one profile. Only profiles with a stay or booking here.",
                     live=True, missing=miss,
                     params=[("match", "Matched on", "list:Name and birthday|Name only|All")],
                     cards=[] if miss else [
                         card("Summary", L.dup_profiles_summary_sql(probe), {},
                              "Name and birthday = very likely the same person. Name only = check before merging "
                              "(common names can be different people).", 24, 4, totals=False),
                         card("Profiles to check", L.dup_profiles_sql(probe, opt("match", "'Name and birthday'" if L.birthdays_available(probe) else "'All'")),
                              {"Profiles": INT, "Stays": INT},
                              "One row per person: how many profiles, their stays and the OPERA profile numbers to look "
                              "up and merge. The 500 with the most stays.", 24, 14, totals=False)]))

    # ---------------- Coming next ----------------
    # ---------------- Net Rate (after tax, package split and commission) ----------------
    nr_cte = f"""WITH {period},
n AS (
  SELECT date_trunc('month', s.business_date)::date AS mon,
         CASE WHEN s.business_date >= p.d_from THEN 'TY' ELSE 'LY' END AS yr,
         COALESCE(s.agent_id, s.company_id) AS account_id, s.source_code, s.market_code,
         COALESCE(s.nights, 0) AS rn, COALESCE(s.room_revenue, 0) AS rr, COALESCE(s.total_room_tax, 0) AS tax,
         COALESCE(s.package_food_revenue, 0) + COALESCE(s.package_other_revenue, 0) AS pkg,
         COALESCE((SELECT r.percent / 100.0 * CASE r.basis
                             WHEN 'room' THEN COALESCE(s.room_revenue, 0)
                             WHEN 'gross' THEN COALESCE(s.room_revenue, 0) + COALESCE(s.package_food_revenue, 0)
                                               + COALESCE(s.package_other_revenue, 0) + COALESCE(s.total_room_tax, 0)
                             ELSE COALESCE(s.room_revenue, 0) + COALESCE(s.package_food_revenue, 0)
                                  + COALESCE(s.package_other_revenue, 0) END
                   FROM hotel.commission_rules r      -- verified rules only; an agent rule beats a rate-code rule
                   WHERE r.resort = s.resort AND r.verified_by IS NOT NULL
                     AND s.business_date >= r.valid_from AND (r.valid_to IS NULL OR s.business_date <= r.valid_to)
                     AND ((r.rule_type = 'agent' AND r.rule_key = COALESCE(s.agent_id, -1)::bigint::text)
                          OR (r.rule_type = 'rate_code' AND r.rule_key = UPPER(s.rate_code)))
                   ORDER BY (r.rule_type = 'agent') DESC, r.valid_from DESC LIMIT 1), 0) AS com
  FROM reporting.v_stat_nightly s CROSS JOIN p
  WHERE COALESCE(s.nights, 0) > 0
    AND COALESCE(s.complimentary_yn, 'N') <> 'Y' AND COALESCE(s.house_use_yn, 'N') <> 'Y'
    AND ((s.business_date >= p.d_from AND s.business_date < p.d_to + 1)
         OR (s.business_date >= p.d_from - INTERVAL '1 year' AND s.business_date < p.d_to + 1 - INTERVAL '1 year')))"""
    nr_measures = """SUM(rn) AS "Paid room nights",
       ROUND(SUM(rr + pkg + tax) / NULLIF(SUM(rn), 0), 2) AS "Total rate incl. room tax",
       ROUND(SUM(tax) / NULLIF(SUM(rn), 0), 2) AS "Room tax",
       ROUND(SUM(rr + pkg) / NULLIF(SUM(rn), 0), 2) AS "Net rate (excl. tax)",
       ROUND(SUM(pkg) / NULLIF(SUM(rn), 0), 2) AS "Package F&B and other",
       ROUND(SUM(rr) / NULLIF(SUM(rn), 0), 2) AS "Accommodation rate",
       ROUND(SUM(com) / NULLIF(SUM(rn), 0), 2) AS "Commission",
       ROUND(SUM(rr + pkg - com) / NULLIF(SUM(rn), 0), 2) AS "Net rate after commission\""""
    nr_money = ("Total rate incl. room tax", "Room tax", "Net rate (excl. tax)", "Package F&B and other",
                "Accommodation rate", "Commission", "Net rate after commission", "Net rate after commission last year",
                "Change")
    nr_fmt = {"Paid room nights": INT, **{k: MONEY2 for k in nr_money}}
    rs.append(Report("netrate", "Net Rate after Commission", "Partners and guests",
                     "Average rate per paid room night, step by step: total rate incl. room tax, room tax, net rate "
                     "(excl. tax), the package F&B and other part, the accommodation rate, commission (from the "
                     "verified commission rules - 0 where none applies) and net rate after commission. By month vs last year, booking source, "
                     "travel agent and market. Default: this fiscal year to the last night loaded.",
                     params=[("date_from", "Nights from", "date"), ("date_to", "Nights to", "date")],
                     cards=[
                         card("By month - vs last year", nr_cte + """,
t AS (SELECT mon, """ + nr_measures + """ FROM n WHERE yr = 'TY' GROUP BY mon),
l AS (SELECT mon, ROUND(SUM(rr + pkg - com) / NULLIF(SUM(rn), 0), 2) AS net_ly FROM n WHERE yr = 'LY' GROUP BY mon)
SELECT t.mon AS "Month", t."Paid room nights", t."Total rate incl. room tax", t."Room tax", t."Net rate (excl. tax)",
       t."Package F&B and other", t."Accommodation rate", t."Commission", t."Net rate after commission",
       l.net_ly AS "Net rate after commission last year", t."Net rate after commission" - l.net_ly AS "Change"
FROM t LEFT JOIN l ON l.mon = (t.mon - INTERVAL '1 year')::date
ORDER BY t.mon""", nr_fmt,
                              "Paid nights only (no comp or house use). Accommodation rate = OPERA room revenue per paid "
                              "night (the dashboard's average rate). Package F&B and other = the part of the rate OPERA "
                              "splits to food and other revenue. Commission per paid night comes from the verified commission "
                              "rules Accounting keeps in the Print portal (Commission page): an agent rule first, else the "
                              "rate-code rule. No rule = 0. OPERA itself holds no commission.", 24, 9, totals=False,
                              chart=ch("bar", "Month", ["Net rate after commission", "Net rate after commission last year"],
                                       "Net rate after commission vs last year",
                                       colors={"Net rate after commission": C_TY,
                                               "Net rate after commission last year": C_LY},
                                       fmt={"Net rate after commission": MONEY2})),
                         card("By booking source", nr_cte + """
SELECT COALESCE(sc.category, 'Other (' || COALESCE(n.source_code, 'no code') || ')') AS "Booking source",
       """ + nr_measures + """
FROM n LEFT JOIN hotel.source_category_map sc ON sc.source_code = n.source_code
WHERE n.yr = 'TY' GROUP BY 1 ORDER BY 2 DESC""", nr_fmt, None, 24, 8, totals=False),
                         card("By travel agent / company - 30 largest", nr_cte + """
SELECT CASE WHEN n.account_id IS NULL THEN 'No travel agent on booking'
            ELSE COALESCE(a.account_name, 'Profile #' || n.account_id) END AS "Travel agent / company",
       """ + nr_measures + """
FROM n LEFT JOIN hotel.v_account a ON a.account_id = n.account_id
WHERE n.yr = 'TY' GROUP BY 1 ORDER BY 2 DESC LIMIT 30""", nr_fmt, None, 24, 10, totals=False),
                         card("By market code", nr_cte + """
SELECT COALESCE(n.market_code, '(none)') AS "Market", """ + nr_measures + """
FROM n WHERE n.yr = 'TY' GROUP BY 1 ORDER BY 2 DESC""", nr_fmt, None, 24, 8, totals=False)]))

    # ---- group reconciliation and commission ----
    gr_fmt = {k: MONEY2 for k in ("Group stats revenue", "Charges", "Payments", "Moved to city ledger", "Balance",
                                  "Master balance", "Members balance")}
    gr_fmt.update({"Reservations": INT, "Group stats room nights": INT, "Open city-ledger invoices": INT})
    GR_CHECKS = "Any check|" + "|".join(("Balance left after departure", "Paid more than charged",
                                       "Members paid, master unpaid", "Charged less than the group statistics",
                                       "City ledger open", "No master reservation"))
    rs.append(Report("grouprecon", "Group Reconciliation", "Finance",
                     "Each group block: OPERA's group statistics revenue, everything charged to the master and member "
                     "folios, payments, amounts moved to the city ledger and the balance left, with checks and the review "
                     "state. Figures are read from OPERA every hour (Print portal > Group reconciliation: Refresh from "
                     "OPERA for the latest, and to record and verify reviews). Default: blocks staying from 60 days ago "
                     "to 14 days ahead.", restricted=True,
                     params=[("block", "Block code", "text"), ("date_from", "Staying from", "date"),
                             ("date_to", "Staying to", "date"), ("check", "Check", "list:" + GR_CHECKS)],
                     cards=[card("Group blocks - charges, payments and balance", """SELECT f.block_code AS "Block code",
       f.block_name AS "Block name", f.opera_status AS "OPERA status", f.arrival AS "Arrival", f.departure AS "Departure",
       f.members AS "Reservations", f.gs_nights AS "Group stats room nights",
       f.gs_room_rev + f.gs_pkg_rev AS "Group stats revenue", f.charges AS "Charges", f.payments AS "Payments",
       f.city_ledger AS "Moved to city ledger", f.balance AS "Balance", f.master_balance AS "Master balance",
       f.member_balance AS "Members balance", f.ar_invoices - f.ar_closed AS "Open city-ledger invoices",
       NULLIF(f.flags, '') AS "Checks",
       COALESCE(CASE WHEN v.status IS NOT NULL AND (ABS(COALESCE(v.opera_charges, 0) - f.charges) > 1 OR ABS(COALESCE(v.opera_payments, 0) - f.payments) > 1
                       OR ABS(COALESCE(v.opera_city_ledger, 0) - f.city_ledger) > 1)
                     THEN 'Reopened - OPERA figures changed' END, v.review_state, 'Not reviewed') AS "Review",
       f.refreshed_at AS "Read from OPERA"
FROM hotel.group_recon_figures f
LEFT JOIN reporting.v_group_recon_status v ON v.resort = f.resort AND v.allotment_header_id = f.allotment_header_id
WHERE f.departure >=
[[{{date_from}} --]] CURRENT_DATE - 60
  AND f.arrival <=
[[{{date_to}} --]] CURRENT_DATE + 14
  [[AND UPPER(f.block_code) = UPPER({{block}})]]
  [[AND (UPPER({{check}}) = 'ANY CHECK' OR UPPER(f.flags) LIKE '%' || UPPER({{check}}) || '%')]]
ORDER BY f.departure DESC, f.block_code""", gr_fmt,
                              "Charges = every posting that is not a payment; balance = charges - payments - moved to city "
                              "ledger. Groups here pay at check-out or after the stay.", 24, 16)]))
    rs.append(Report("grouprecon_reviews", "Group Reconciliation Reviews", "Finance",
                     "Every reconciliation review recorded in the Print portal: result, agreed amount, reference, who "
                     "entered it and who verified it, with OPERA's figures at the time.", restricted=True,
                     params=[("date_from", "Entered from", "date"), ("date_to", "Entered to", "date")],
                     cards=[card("Reviews", """SELECT block_code AS "Block code", review_state AS "State", status AS "Result",
       agreed_amount AS "Agreed amount", reference AS "Reference", note AS "Note", opera_charges AS "OPERA charges",
       opera_payments AS "OPERA payments", opera_city_ledger AS "OPERA city ledger", opera_balance AS "OPERA balance",
       entered_by AS "Entered by", entered_at AS "Entered", verified_by AS "Verified by", verified_at AS "Verified",
       verify_note AS "Verification note"
FROM reporting.v_group_recon_status
WHERE entered_at >=
[[{{date_from}} --]] CURRENT_DATE - 90
  AND entered_at < 1 +
[[{{date_to}} --]] CURRENT_DATE
ORDER BY entered_at DESC""", {k: MONEY2 for k in ("Agreed amount", "OPERA charges", "OPERA payments", "OPERA city ledger",
                                                   "OPERA balance")}, None, 24, 14)]))
    cm_fmt = {"Lines": INT, "Commission": MONEY2, "Paid": MONEY2, "Outstanding": MONEY2, "Revenue": MONEY2}
    rs.append(Report("commission", "Commission (Accounting)", "Finance",
                     "Commission calculated in the online booking engine, confirmed and paid by Accounting (entered in "
                     "the Print portal > Commission): by travel agent and month, open lines, and the commission rules "
                     "used by the Net Rate report. OPERA holds no commission.", restricted=True,
                     params=[("date_from", "Arrivals from", "date"), ("date_to", "Arrivals to", "date")],
                     cards=[card("By travel agent", """SELECT COALESCE(agent_name, '(no agent)') AS "Travel agent",
       COUNT(*) AS "Lines", SUM(revenue) AS "Revenue", SUM(commission) AS "Commission",
       SUM(commission) FILTER (WHERE status = 'Paid') AS "Paid",
       SUM(commission) FILTER (WHERE status IN ('Confirmed', 'Disputed')) AS "Outstanding"
FROM reporting.v_commission_statements
WHERE status <> 'Cancelled' AND COALESCE(arrival, entered_at::date) >=
[[{{date_from}} --]] date_trunc('year', CURRENT_DATE)::date
  AND COALESCE(arrival, entered_at::date) < 1 +
[[{{date_to}} --]] CURRENT_DATE + 365
GROUP BY 1 ORDER BY 4 DESC""", cm_fmt, None, 24, 8),
                            card("By arrival month", """SELECT date_trunc('month', COALESCE(arrival, entered_at::date))::date AS "Month",
       COUNT(*) AS "Lines", SUM(commission) AS "Commission",
       SUM(commission) FILTER (WHERE status = 'Paid') AS "Paid",
       SUM(commission) FILTER (WHERE status IN ('Confirmed', 'Disputed')) AS "Outstanding"
FROM reporting.v_commission_statements
WHERE status <> 'Cancelled' AND COALESCE(arrival, entered_at::date) >=
[[{{date_from}} --]] date_trunc('year', CURRENT_DATE)::date
  AND COALESCE(arrival, entered_at::date) < 1 +
[[{{date_to}} --]] CURRENT_DATE + 365
GROUP BY 1 ORDER BY 1""", cm_fmt, None, 24, 8),
                            card("Open lines (confirmed or disputed)", """SELECT booking_ref AS "Booking", agent_name AS "Travel agent",
       arrival AS "Arrival", nights AS "Nights", revenue AS "Revenue", percent AS "%", commission AS "Commission",
       status AS "Status", note AS "Note", entered_by AS "Entered by", entered_at AS "Entered",
       CASE WHEN resv_name_id IS NULL THEN 'Not found in OPERA' ELSE 'Matched' END AS "OPERA match"
FROM reporting.v_commission_statements WHERE status IN ('Confirmed', 'Disputed')
ORDER BY arrival NULLS LAST""", {"Revenue": MONEY2, "Commission": MONEY2, "Nights": INT}, None, 24, 12),
                            card("Commission rules", """SELECT CASE WHEN rule_type = 'rate_code' THEN 'Rate code ' || rule_key
            ELSE 'Agent ' || COALESCE(rule_label, '') || ' (' || rule_key || ')' END AS "For",
       percent AS "Percent", basis AS "Applies to", valid_from AS "From", valid_to AS "To", state AS "State",
       entered_by AS "Entered by", verified_by AS "Verified by"
FROM reporting.v_commission_rules ORDER BY state, 1""", {}, "Only Active (verified) rules count in Net Rate.", 24, 8,
                                 totals=False)]))

    # ================================================================== 8.x
    def card_fee_pct():
        """Card fee % for the payments report (setting card_fee_percent); None = column not shown."""
        try:
            with pg_connect() as pg, pg.cursor() as c:
                c.execute("SELECT value FROM hotel.forecast_settings WHERE setting = 'card_fee_percent'")
                v = c.fetchone()
                return float(v[0]) if v and v[0] not in (None, "") and float(v[0]) > 0 else None
        except Exception:  # noqa: BLE001
            return None

    miss = needs_v84("groupsinhouse")
    rs.append(Report("groupsinhouse", "Groups In House", "Front office - live from OPERA",
                     "Every group block with guests in house right now: rooms, adults, children, total guests, named "
                     "accompanying guests, and rooms that arrived or leave today. Then the rooms and guests of each group "
                     "(type a block code for one group).", live=True, params=[("block", "Block code", "text")], missing=miss,
                     cards=[] if miss else [
                         card("Groups in house now", L.groups_inhouse_sql(probe),
                              {k: INT for k in ("Rooms", "Adults", "Children", "Guests", "Named accompanying guests",
                                                "Rooms arrived today", "Rooms departing today")},
                              "Guests = adults + children on the reservations. Named accompanying guests are OPERA's "
                              "accompanying-guest profiles (usually already counted in adults).", 24, 8),
                         card("Rooms and guests by group", L.groups_inhouse_guests_sql(probe),
                              {"Adults": INT, "Children": INT}, None, 24, 14)]))

    # occupancy forecast - from the warehouse (bookings refreshed every 15 minutes, group blocks with them), like
    # OPERA's Future Occupancy plus guests and the groups in house. (The live version ran past a minute.)
    OF_FMT = {k: INT for k in ("Arriving rooms", "Arriving guests", "Departing rooms", "Departing guests", "Rooms occupied",
                               "Guests in house", "Group rooms", "Out of order", "Rooms in hotel",
                               "Block rooms not picked up", "Nights", "Room nights", "Guest nights", "Busiest night - rooms",
                               "Room nights held", "Room nights picked up", "Not picked up", "Most rooms in one night")}
    OF_FMT.update({k: {"suffix": "%", "decimals": 2} for k in (
        "Occupancy %", "Occupancy % of rooms available", "Occupancy % with blocks", "Average occupancy %",
        "Average occupancy % of rooms available")})
    of_p = """p AS (
  SELECT d_from, LEAST(GREATEST(d_to, d_from), d_from + 119) AS d_to
  FROM (SELECT (
[[{{date_from}} --]] CURRENT_DATE
  )::date AS d_from, (
[[{{date_to}} --]] (CURRENT_DATE + 13)
  )::date AS d_to) x)"""
    of_night = f"""WITH {of_p},
d AS (SELECT gs::date AS night FROM p CROSS JOIN generate_series(p.d_from, p.d_to, INTERVAL '1 day') gs),
o AS (SELECT v.night, SUM(v.rooms) AS rooms, SUM(v.guests) AS guests, SUM(v.arr_rooms) AS ar, SUM(v.arr_guests) AS ag,
             SUM(v.dep_rooms) AS dr, SUM(v.dep_guests) AS dg, SUM(v.group_rooms) AS gr
      FROM reporting.v_occ_nights v CROSS JOIN p WHERE v.night BETWEEN p.d_from AND p.d_to GROUP BY v.night),
oo AS (SELECT q.night, SUM(q.out_of_order_rooms) AS n FROM reporting.v_ooo_daily q CROSS JOIN p
       WHERE q.night BETWEEN p.d_from AND p.d_to GROUP BY q.night),
b AS (SELECT k.night, SUM(GREATEST(COALESCE(k.to_sell, 0) - COALESCE(k.sold, 0), 0)) AS np
      FROM reporting.v_block_nights k CROSS JOIN p WHERE k.active AND k.night BETWEEN p.d_from AND p.d_to GROUP BY k.night),
c AS (SELECT total_rooms AS n FROM hotel.daily_actuals ORDER BY business_date DESC LIMIT 1)
SELECT d.night AS "Date", to_char(d.night, 'Dy') AS "Day",
       ROUND(COALESCE(o.ar, 0)) AS "Arriving rooms", ROUND(COALESCE(o.ag, 0)) AS "Arriving guests",
       ROUND(COALESCE(o.dr, 0)) AS "Departing rooms", ROUND(COALESCE(o.dg, 0)) AS "Departing guests",
       ROUND(COALESCE(o.rooms, 0)) AS "Rooms occupied", ROUND(COALESCE(o.guests, 0)) AS "Guests in house",
       ROUND(COALESCE(o.gr, 0)) AS "Group rooms", COALESCE(oo.n, 0) AS "Out of order", c.n AS "Rooms in hotel",
       ROUND(100.0 * COALESCE(o.rooms, 0) / NULLIF(c.n, 0), 2) AS "Occupancy %",
       ROUND(100.0 * COALESCE(o.rooms, 0) / NULLIF(c.n - COALESCE(oo.n, 0), 0), 2) AS "Occupancy % of rooms available",
       COALESCE(b.np, 0) AS "Block rooms not picked up",
       ROUND(100.0 * (COALESCE(o.rooms, 0) + COALESCE(b.np, 0)) / NULLIF(c.n, 0), 2) AS "Occupancy % with blocks",
       g.groups AS "Groups in house"
FROM d CROSS JOIN c
LEFT JOIN o ON o.night = d.night
LEFT JOIN oo ON oo.night = d.night
LEFT JOIN b ON b.night = d.night
LEFT JOIN reporting.v_groups_by_night g ON g.night = d.night
ORDER BY d.night"""
    of_week = f"""SELECT (z."Date" - EXTRACT(DOW FROM z."Date")::int) AS "Week starting (Sunday)",
       COUNT(*) AS "Nights",
       SUM(z."Arriving rooms") AS "Arriving rooms",
       SUM(z."Arriving guests") AS "Arriving guests",
       SUM(z."Departing rooms") AS "Departing rooms",
       SUM(z."Rooms occupied") AS "Room nights",
       SUM(z."Guests in house") AS "Guest nights",
       MAX(z."Rooms occupied") AS "Busiest night - rooms",
       ROUND(100.0 * SUM(z."Rooms occupied") / NULLIF(SUM(z."Rooms in hotel"), 0), 2) AS "Average occupancy %",
       ROUND(100.0 * SUM(z."Rooms occupied") / NULLIF(SUM(z."Rooms in hotel" - z."Out of order"), 0), 2)
         AS "Average occupancy % of rooms available"
FROM ({of_night.rsplit("ORDER BY", 1)[0]}) z
GROUP BY 1 ORDER BY 1"""
    # the hotel's weekly occupancy sheet (separate report): one block per week, Sunday to Saturday across, the same rows
    # as the sheet. Default: 4 whole weeks from the coming Sunday (today if Sunday).
    ws_p = """p AS (
  SELECT d_from, LEAST(GREATEST(d_to, d_from), d_from + 119) AS d_to
  FROM (SELECT (
[[{{date_from}} --]] (CURRENT_DATE + ((7 - EXTRACT(DOW FROM CURRENT_DATE)::int) % 7))
  )::date AS d_from, (
[[{{date_to}} --]] (CURRENT_DATE + ((7 - EXTRACT(DOW FROM CURRENT_DATE)::int) % 7) + 27)
  )::date AS d_to) x)"""
    ws_night = of_night.replace(of_p, ws_p)
    of_sheet = f"""SELECT to_char(w.wk, 'Mon FMDD') || ' - ' || to_char(w.wk + 6, 'Mon FMDD, YYYY') AS "Week",
       w.metric AS "Figure",
       MAX(w.txt) FILTER (WHERE w.dw = 0) AS "Sun", MAX(w.txt) FILTER (WHERE w.dw = 1) AS "Mon",
       MAX(w.txt) FILTER (WHERE w.dw = 2) AS "Tue", MAX(w.txt) FILTER (WHERE w.dw = 3) AS "Wed",
       MAX(w.txt) FILTER (WHERE w.dw = 4) AS "Thu", MAX(w.txt) FILTER (WHERE w.dw = 5) AS "Fri",
       MAX(w.txt) FILTER (WHERE w.dw = 6) AS "Sat",
       CASE WHEN w.ord = 7 THEN to_char(AVG(w.val), 'FM990.00') || '%' ELSE to_char(SUM(w.val), 'FM999990') END
         AS "Week (total / average)"
FROM (
  SELECT (z."Date" - EXTRACT(DOW FROM z."Date")::int) AS wk, EXTRACT(DOW FROM z."Date")::int AS dw, m.ord, m.metric, m.val,
         CASE WHEN m.ord = 7 THEN to_char(m.val, 'FM990.00') || '%' ELSE to_char(m.val, 'FM999990') END AS txt
  FROM ({ws_night.rsplit("ORDER BY", 1)[0]}) z
  CROSS JOIN LATERAL (VALUES (1, 'Arriving rooms', z."Arriving rooms"), (2, 'Arriving guests', z."Arriving guests"),
                             (3, 'Departing rooms', z."Departing rooms"), (4, 'Departing guests', z."Departing guests"),
                             (5, 'Total rooms occupied', z."Rooms occupied"), (6, 'Total guests in house', z."Guests in house"),
                             (7, 'Occupancy %', z."Occupancy %")) m(ord, metric, val)) w
GROUP BY w.wk, w.ord, w.metric
ORDER BY w.wk, w.ord"""
    of_groups = f"""WITH {of_p}
SELECT k.block_code AS "Block code", MAX(k.block_name) AS "Group", MAX(k.booking_status) AS "Status",
       MAX(k.begin_date) AS "Arrival", MAX(k.end_date) AS "Departure",
       SUM(COALESCE(k.to_sell, 0)) AS "Room nights held", SUM(COALESCE(k.sold, 0)) AS "Room nights picked up",
       SUM(GREATEST(COALESCE(k.to_sell, 0) - COALESCE(k.sold, 0), 0)) AS "Not picked up",
       MAX(COALESCE(k.sold, 0)) AS "Most rooms in one night"
FROM reporting.v_block_nights k CROSS JOIN p
WHERE k.night BETWEEN p.d_from AND p.d_to
  AND (UPPER(
[[{{{{block_status}}}} --]] 'Active'
  ) = 'ALL' OR k.active)
GROUP BY k.allotment_header_id, k.block_code
ORDER BY 4, 2"""
    rs.append(Report("occforecast", "Occupancy Forecast", "Rooms",
                     "For each night of the period: arriving and departing rooms and guests, rooms occupied, guests in house, "
                     "out of order rooms, occupancy (of all rooms and of rooms available), block rooms not yet picked up and "
                     "the groups in house; then week by week (Sunday to Saturday) and the groups with nights in the period. "
                     "Default: the next 14 nights; up to 120. Bookings and blocks refreshed every 15 minutes. No guest names.",
                     params=[("date_from", "From", "date"), ("date_to", "To", "date"),
                             ("block_status", "Groups", "list:Active|All")],
                     cards=[
                         card("Week by week", of_week, OF_FMT,
                              "Weeks run Sunday to Saturday; a week cut by the period shows only its nights in it.",
                              24, 5, totals=False),
                         card("Night by night", of_night, OF_FMT,
                              "Occupancy % = rooms occupied / all rooms in the hotel. Occupancy % of rooms available "
                              "leaves out of order rooms out (as OPERA's Future Occupancy report). With blocks = adds "
                              "block rooms still not picked up (cancelled, lost and refused blocks left out). Guests = "
                              "adults + children booked. Day use and pseudo rooms are not counted.", 24, 14,
                              chart=ch("line", "Date", ["Occupancy %", "Occupancy % with blocks"], "Occupancy by night",
                                       colors={"Occupancy %": C_TY, "Occupancy % with blocks": C_FC},
                                       fmt={"Occupancy %": PCT1, "Occupancy % with blocks": PCT1})),
                         card("Groups in the period", of_groups, OF_FMT,
                              "Room nights held and picked up count only the nights inside the period. Groups = All "
                              "also lists cancelled (CAN), lost (LOS) and refused blocks.", 24, 8)]))
    rs.append(Report("occweekly", "Weekly Occupancy Sheet", "Rooms",
                     "The hotel's weekly occupancy report: one block per week, Sunday to Saturday across - arriving and "
                     "departing rooms and guests, total rooms occupied, guests in house and occupancy % - with the week's "
                     "average, then the groups with their arrival and departure. Default: 4 whole weeks from the coming "
                     "Sunday. Same figures as the Occupancy Forecast (bookings refreshed every 15 minutes).",
                     params=[("date_from", "From (a Sunday)", "date"), ("date_to", "To (a Saturday)", "date"),
                             ("block_status", "Groups", "list:Active|All")],
                     cards=[
                         card("Weekly sheet - Sunday to Saturday", of_sheet, {},
                              "Occupancy % = total rooms occupied / all rooms in the hotel. Week column: totals for the "
                              "counts, the average of the nights for occupancy. Pick a Sunday as From and a Saturday as To "
                              "for whole weeks.", 24, 14, totals=False),
                         card("Groups", of_groups.replace(of_p, ws_p), OF_FMT,
                              "Groups with nights in the period. Groups = All also lists cancelled (CAN), lost (LOS) and "
                              "refused blocks.", 24, 8)]))

    miss = needs_v84("integrity")
    ri_from, ri_to = opt("date_from", f"({bd_ora} - 1)"), opt("date_to", f"({bd_ora} - 1)")
    if not miss:
        ri_upg = L.upgrade_log_sql(probe, ri_from, ri_to).rsplit("ORDER BY", 1)[0]
    rs.append(Report("integrity", "Revenue Integrity Checks", "Finance",
                     "Night-audit exceptions that can mean lost income: guests who stayed with no room charge posted, paid "
                     "nights with no room revenue, room type changed without a rate change, discounts with no reason code, "
                     "early departures with the room revenue given up. Default: last night.", live=True,
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Summary", L.integrity_summary_sql(probe, ri_from, ri_to, ri_upg), {"Cases": INT}, None,
                              24, 6, totals=False),
                         card("Stayed, no room charge posted", L.integrity_no_room_charge_sql(probe, ri_from, ri_to),
                              {"Rate": MONEY2}, "Paying nights (rate above 0, pseudo rooms excluded) with no posting in "
                              "transaction group 10 (room charges) for that business date.", 24, 8, totals=False),
                         card("Paid night with no room revenue", L.integrity_zero_revenue_sql(probe, ri_from, ri_to),
                              {"Room revenue": MONEY2}, "From OPERA's night-audit statistics: not comp, not house use, room "
                              "revenue 0.", 24, 8, totals=False),
                         card("Room type changed, rate not changed",
                              f'SELECT * FROM ({ri_upg}) z WHERE z."Upgraded without rate change" = \'Yes\'',
                              {"Rate now": MONEY2}, "Also in the Room Upgrade Log.", 24, 8, totals=False),
                         card("Discount with no reason code", L.discounts_sql(probe, ri_from, ri_to, no_reason=True),
                              {"Rate": MONEY2, "Discount amount": MONEY2}, None, 24, 8, totals=False),
                         card("Early departures", L.integrity_early_departures_sql(probe, ri_from, ri_to),
                              {"Last night rate": MONEY2, "Estimated room revenue given up": MONEY2, "Nights given up": INT},
                              "Estimate = nights given up x the last night's rate.", 24, 8)]))

    miss = needs_v84("rateoverrides")
    RO_FMT = {"Changes": INT, "Raised": INT, "Lowered": INT, "Increase (per night)": MONEY2,
              "Reduction (per night)": MONEY2, "Net change (per night)": MONEY2}
    ro_from, ro_to = opt("date_from", f"({bd_ora} - 7)"), opt("date_to", bd_ora)
    rs.append(Report("rateoverrides", "Rate Overrides and Discounts", "Finance",
                     "Who changed a reservation's rate, when and by how much (OPERA's change history), discounts on stays in "
                     "the period with their reason, and fixed rates that differ from the rate code's own amount. "
                     "Default: the last 7 days.", live=True,
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")], missing=miss,
                     cards=[] if miss else [
                         card("Increase and reduction - period total",
                              L.rate_changes_by_user_sql(probe, ro_from, ro_to, overall=True), RO_FMT,
                              "Increase = rates raised; Reduction = rates lowered; Net = Increase - Reduction "
                              "(negative = more given away than added). Amounts per night.", 24, 3, totals=False),
                         card("Rate changes by user", L.rate_changes_by_user_sql(probe, ro_from, ro_to), RO_FMT,
                              None, 24, 6),
                         card("Rate changes", L.rate_changes_sql(probe, ro_from, ro_to),
                              {"Old rate": MONEY2, "New rate": MONEY2, "Change": MONEY2},
                              "From 'UPDATE RESERVATION' entries that show an amount changing (old -> new). Rates per night.",
                              24, 12, totals=False),
                         card("Discounts on stays in the period", L.discounts_sql(probe, ro_from, ro_to),
                              {"Rate": MONEY2, "Discount amount": MONEY2}, None, 24, 10, totals=False),
                         card("Fixed rates that differ from the rate code", L.fixed_rates_sql(probe, ro_from, ro_to),
                              {"Rate code amount": MONEY2, "Rate charged": MONEY2, "Difference": MONEY2},
                              "Rate code amount = OPERA's base rate for the night.", 24, 10, totals=False)]))

    miss = needs_v84("credits")
    cr_from, cr_to = opt("date_from", f"TRUNC(ADD_MONTHS({bd_ora}, -12), 'MM')"), opt("date_to", bd_ora)
    rs.append(Report("credits", "Credits and Vouchers", "Finance",
                     "Future Stay Credit, Resort Credit Voucher, Deposit Credit Voucher, loyalty bucks, Go Green and the other "
                     "credit and voucher payment codes: amounts used to pay, amounts given back or issued, and the net, by "
                     "code and by month. Default: the last 12 months.", live=True,
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")], missing=miss,
                     cards=[] if miss else [
                         card("By code", L.credits_sql(probe, cr_from, cr_to),
                              {"Postings": INT, "Used to pay": MONEY2, "Given back or issued": MONEY2, "Net": MONEY2},
                              "Positive postings = the credit was used to pay; negative = reversed, given back or issued. "
                              "Finance confirms which net counts as owed to guests.", 24, 9),
                         card("By month", L.credits_sql(probe, cr_from, cr_to, by_month=True),
                              {"Postings": INT, "Used to pay": MONEY2, "Given back or issued": MONEY2, "Net": MONEY2},
                              None, 24, 9)]))

    miss = needs_v84("cutoff")
    rs.append(Report("cutoff", "Block Cut-off Watch", "Partners and guests",
                     "Group blocks reaching their cut-off date within the next days (default 30) with rooms still not "
                     "picked up - release or chase them in time.", live=True,
                     params=[("days", "Days ahead", "text")], missing=miss,
                     cards=[] if miss else [
                         card("Blocks near cut-off", L.block_cutoff_sql(probe, opt("days", "30")),
                              {"Days to cut-off": INT, "Rooms held": INT, "Rooms picked up": INT, "Not picked up": INT,
                               "Pickup %": PCT1},
                              "Cut-off = the block grid's cut-off date, else arrival minus the block's cut-off days. "
                              "Cancelled and lost blocks are left out.", 24, 14)]))

    miss = needs_v84("payments")
    fee = card_fee_pct()
    # from the warehouse (daily totals per payment code, copied each night) - the live version read a year of
    # OPERA postings and ran past a minute
    pm_w = """WHERE business_date >=
[[{{date_from}} --]] (date_trunc('month', (SELECT MAX(business_date) FROM hotel.daily_actuals)) - INTERVAL '12 months')::date
  AND business_date < 1 +
[[{{date_to}} --]] (SELECT MAX(business_date) FROM hotel.daily_actuals)
"""
    pm_cats = ("Card", "Cash", "Wire transfer", "Direct bill", "Vouchers and credits", "Cheque / money order", "Other")
    pm_fee = (",\n       ROUND(SUM(received) FILTER (WHERE method = 'Card') * " + str(float(fee)) +
              " / 100, 2) AS \"Estimated card fees\"") if fee else ""
    pm_month = ("SELECT date_trunc('month', business_date)::date AS \"Month\",\n" +
                ",\n".join(f"       SUM(received) FILTER (WHERE method = '{c}') AS \"{c}\"" for c in pm_cats) +
                f",\n       SUM(received) AS \"Total\"{pm_fee}\nFROM reporting.v_payments_daily\n{pm_w}GROUP BY 1 ORDER BY 1")
    rs.append(Report("payments", "Payments by Method", "Finance",
                     "Money received by method (card, cash, wire, direct bill, vouchers and credits, cheques) by month and by "
                     "payment code, from the guest and deposit ledgers, net of refunds and reversals. Deposit transfers between "
                     "the ledgers are left out so nothing counts twice. Default: the last 12 months to the last closed night "
                     "(copied after each night audit)." + (f" Estimated card fees at {fee}%." if fee else
                                                " Set the card fee with: python settings.py card_fee_percent 3.0"),
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")],
                     cards=[
                         card("By method", f"""SELECT method AS "Method", SUM(postings) AS "Payments", SUM(received) AS "Received"{pm_fee}
FROM reporting.v_payments_daily
{pm_w}GROUP BY method HAVING SUM(received) <> 0 ORDER BY 3 DESC""",
                              {"Payments": INT, "Received": MONEY2, "Estimated card fees": MONEY2}, None, 12, 8),
                         card("By month", pm_month,
                              {**{c: MONEY2 for c in pm_cats}, "Total": MONEY2, "Estimated card fees": MONEY2}, None, 24, 9,
                              chart=ch("bar", "Month", ["Card", "Cash", "Wire transfer", "Direct bill", "Vouchers and credits"],
                                       "Payments received by method", fmt={c: MONEY0 for c in pm_cats}, stack=True)),
                         card("By payment code", f"""SELECT trx_code AS "Code", MAX(description) AS "Description",
       MAX(method) AS "Method", SUM(postings) AS "Payments", SUM(received) AS "Received"
FROM reporting.v_payments_daily
{pm_w}GROUP BY trx_code HAVING SUM(received) <> 0 ORDER BY 5 DESC""",
                              {"Payments": INT, "Received": MONEY2}, None, 24, 10)]))

    rs.append(Report("pickup", "Daily Pickup", "Revenue and statistics",
                     "What was booked and cancelled on the chosen days (default yesterday), by stay month, in rooms and room "
                     "revenue - plus net pickup per day over the last 30 days. Rebuilt from booking and cancellation times "
                     "in the warehouse.",
                     params=[("date_from", "Booked from", "date"), ("date_to", "Booked to", "date")],
                     cards=[
                         card("Pickup by stay month", """SELECT stay_month AS "Stay month",
       SUM(rooms_booked) AS "Rooms booked", SUM(rooms_cancelled) AS "Rooms cancelled",
       SUM(rooms_booked) - SUM(rooms_cancelled) AS "Net rooms",
       SUM(revenue_booked) AS "Revenue booked", SUM(revenue_cancelled) AS "Revenue cancelled",
       SUM(revenue_booked) - SUM(revenue_cancelled) AS "Net revenue"
FROM reporting.rpt_pickup_daily
WHERE booking_day >=
[[{{date_from}} --]] CURRENT_DATE - 1
  AND booking_day < 1 +
[[{{date_to}} --]] CURRENT_DATE - 1
GROUP BY 1 ORDER BY 1""", {"Rooms booked": INT, "Rooms cancelled": INT, "Net rooms": INT, "Revenue booked": MONEY2,
                            "Revenue cancelled": MONEY2, "Net revenue": MONEY2},
                              "Room nights by the month they are for. Revenue = booked room revenue.", 24, 10),
                         card("Net pickup per day - last 30 days", """SELECT booking_day AS "Booked on",
       SUM(rooms_booked) AS "Rooms booked", SUM(rooms_cancelled) AS "Rooms cancelled",
       SUM(rooms_booked) - SUM(rooms_cancelled) AS "Net rooms", SUM(revenue_booked) - SUM(revenue_cancelled) AS "Net revenue"
FROM reporting.rpt_pickup_daily WHERE booking_day >= CURRENT_DATE - 30 AND booking_day < CURRENT_DATE
GROUP BY 1 ORDER BY 1""", {"Rooms booked": INT, "Rooms cancelled": INT, "Net rooms": INT, "Net revenue": MONEY2}, None, 24, 8,
                              chart=ch("bar", "Booked on", ["Net rooms"], "Net room nights picked up per day",
                                       colors={"Net rooms": C_TY}, fmt={"Net rooms": INT}))]))

    # ---------------- forward-looking occupancy for management ----------------
    TODAY_PG = "(SELECT MAX(today) FROM hotel.v_today)"
    DATE_F = {"date_style": "D MMM YYYY"}
    LASTN = "(SELECT MAX(business_date) FROM hotel.daily_actuals)"
    fc_p = f"""p AS (
  SELECT t, t + n - 1 AS t_end, n, c, (SELECT MAX(snapshot_date) FROM hotel.forecast_snapshot WHERE snapshot_date <= t - c) AS snap
  FROM (SELECT {TODAY_PG} AS t,
               LEAST(GREATEST((
{opt("days", "14")}
               )::text::int, 1), 90) AS n,
               LEAST(GREATEST((
{opt("compare_days", "7")}
               )::text::int, 1), 60) AS c) x)"""
    fc_rows = f"""WITH {fc_p},
-- on the books that day, rebuilt from the booking history (booked / cancelled dates) when no forecast was saved
pt AS (SELECT b.stay_date, SUM(b.rooms) AS rooms
       FROM p CROSS JOIN LATERAL reporting.pace_as_of(p.t - p.c, p.t, p.t_end) b GROUP BY b.stay_date),
x AS (
  SELECT f.stay_date, f.total_rooms, f.otb_rooms, COALESCE(f.forecast_rooms, f.otb_rooms) AS fc,
         COALESCE(s.otb_rooms, CASE WHEN p.snap IS NULL THEN COALESCE(ROUND(pt.rooms), 0) END) AS otb_then, COALESCE(s.forecast_rooms, s.otb_rooms) AS fc_then,
         l.rooms_occupied AS ly_occ, l.total_rooms AS ly_avail
  FROM hotel.forecast_daily f CROSS JOIN p
  LEFT JOIN hotel.forecast_snapshot s ON s.resort = f.resort AND s.stay_date = f.stay_date AND s.snapshot_date = p.snap
  LEFT JOIN pt ON pt.stay_date = f.stay_date
  LEFT JOIN hotel.daily_actuals l ON l.resort = f.resort AND l.business_date = f.stay_date - 364
  WHERE f.stay_date BETWEEN p.t AND p.t_end)"""
    FCF = {k: INT for k in ("Rooms on the books", "On the books then", "Pickup (rooms)", "Forecast rooms", "Forecast then",
                            "Forecast change", "Last year occupied", "Nights", "Room nights on the books",
                            "Room nights forecast", "Nights that rose", "Nights that fell")}
    FCF.update({k: PCT2 for k in ("Occupancy % on the books", "Forecast occupancy %", "Last year occupancy %",
                                   "Average occupancy % on the books", "Average forecast occupancy %")})
    rs.append(Report("fcchanges", "Forecast Changes", "Revenue and statistics",
                     "For the next nights (default 14): rooms on the books and the forecast now, against a week ago "
                     "(change the comparison with Compare with, days ago), with the pickup and last year's occupancy on "
                     "the same weekday. Answers 'what changed since last week'. Updated with every refresh.",
                     params=[("days", "Nights ahead", "text"), ("compare_days", "Compare with (days ago)", "text")],
                     cards=[
                         card("Summary", fc_rows + """
SELECT COUNT(*) AS "Nights",
       SUM(x.otb_rooms) AS "Room nights on the books",
       SUM(x.otb_rooms) - SUM(x.otb_then) AS "Pickup (rooms)",
       SUM(x.fc) AS "Room nights forecast",
       SUM(x.fc) - SUM(x.fc_then) AS "Forecast change",
       ROUND(100.0 * SUM(x.otb_rooms) / NULLIF(SUM(x.total_rooms), 0), 2) AS "Average occupancy % on the books",
       ROUND(100.0 * SUM(x.fc) / NULLIF(SUM(x.total_rooms), 0), 2) AS "Average forecast occupancy %",
       COUNT(*) FILTER (WHERE x.fc > x.fc_then) AS "Nights that rose",
       COUNT(*) FILTER (WHERE x.fc < x.fc_then) AS "Nights that fell",
       MAX((SELECT COALESCE(p.snap, p.t - p.c) FROM p)) AS "Compared with the forecast of"
FROM x""", FCF | {"Compared with the forecast of": DATE_F},
                              "Compared with the forecast saved at the end of that day (one is kept each night). Where none was saved, "
                              "on the books then is rebuilt from the booking history and the forecast then is left empty.", 24, 3,
                              totals=False),
                         card("Night by night", fc_rows + """
SELECT x.stay_date AS "Night", to_char(x.stay_date, 'Dy') AS "Day",
       x.otb_rooms AS "Rooms on the books", x.otb_then AS "On the books then",
       x.otb_rooms - x.otb_then AS "Pickup (rooms)",
       x.fc AS "Forecast rooms", x.fc_then AS "Forecast then", x.fc - x.fc_then AS "Forecast change",
       ROUND(100.0 * x.otb_rooms / NULLIF(x.total_rooms, 0), 2) AS "Occupancy % on the books",
       ROUND(100.0 * x.fc / NULLIF(x.total_rooms, 0), 2) AS "Forecast occupancy %",
       ROUND(100.0 * x.ly_occ / NULLIF(x.ly_avail, 0), 2) AS "Last year occupancy %"
FROM x ORDER BY x.stay_date""", FCF | {"Night": DATE_F},
                              "Then = the forecast saved that many days ago. Last year = the same weekday 52 weeks earlier. "
                              "Occupancy counts all occupied rooms (paid, comp and house use).", 24, 10,
                              chart=ch("line", "Night", ["Forecast occupancy %", "Last year occupancy %"],
                                       "Forecast occupancy vs last year", colors={"Forecast occupancy %": C_TY,
                                                                                  "Last year occupancy %": C_LY},
                                       fmt={"Forecast occupancy %": PCT2, "Last year occupancy %": PCT2}))]))

    mix_args = (f"{TODAY_PG},\n" + opt("date_from", TODAY_PG) + "\n,\n" +
                opt("date_to", f"({TODAY_PG} + 13)") + "\n")
    MXF = {k: INT for k in ("Rooms on the books", "Same time last year", "Change (rooms)", "Rooms in hotel of this type")}
    MXF.update({"Room revenue": MONEY0, "Room revenue last year": MONEY0, "ADR": MONEY2, "ADR last year": MONEY2,
                "Change %": PCT1, "Occupancy % of this type": PCT2, "Share of rooms %": PCT1})
    rs.append(Report("fcmix", "Forecast by Market and Room Type", "Revenue and statistics",
                     "Rooms on the books for the coming nights (default: the next 14) by market and by room type, with "
                     "room revenue and ADR, against the same time last year (bookings held 52 weeks ago for the same "
                     "weekdays). Updated with every refresh.",
                     params=[("date_from", "Stay from", "date"), ("date_to", "Stay to", "date")],
                     cards=[
                         card("By market", f"""SELECT m.market_code AS "Market", SUM(m.rooms) AS "Rooms on the books",
       SUM(m.ly_rooms) AS "Same time last year", SUM(m.rooms) - SUM(m.ly_rooms) AS "Change (rooms)",
       ROUND(100 * (SUM(m.rooms) / NULLIF(SUM(m.ly_rooms), 0) - 1), 1) AS "Change %",
       ROUND(100 * SUM(m.rooms) / NULLIF(SUM(SUM(m.rooms)) OVER (), 0), 1) AS "Share of rooms %",
       SUM(m.revenue) AS "Room revenue", SUM(m.ly_revenue) AS "Room revenue last year",
       ROUND(SUM(m.revenue) / NULLIF(SUM(m.rooms), 0), 2) AS "ADR",
       ROUND(SUM(m.ly_revenue) / NULLIF(SUM(m.ly_rooms), 0), 2) AS "ADR last year"
FROM reporting.pace_mix_as_of({mix_args}) m
GROUP BY m.market_code HAVING SUM(m.rooms) + SUM(m.ly_rooms) > 0 ORDER BY 2 DESC""", MXF, None, 24, 7,
                              chart=ch("bar", "Market", ["Rooms on the books", "Same time last year"],
                                       "Rooms on the books by market vs last year",
                                       colors={"Rooms on the books": C_TY, "Same time last year": C_LY})),
                         card("By room type", f"""WITH t AS (SELECT room_type, SUM(rooms) AS n FROM reporting.v_rpt_room_type_count GROUP BY 1),
d AS (SELECT (
{opt("date_to", f"({TODAY_PG} + 13)")}
       )::date - (
{opt("date_from", TODAY_PG)}
       )::date + 1 AS nights)
SELECT m.room_type AS "Room type", MAX(t.n) AS "Rooms in hotel of this type", SUM(m.rooms) AS "Rooms on the books",
       ROUND(100.0 * SUM(m.rooms) / NULLIF(MAX(t.n) * MAX(d.nights), 0), 2) AS "Occupancy % of this type",
       SUM(m.ly_rooms) AS "Same time last year", SUM(m.rooms) - SUM(m.ly_rooms) AS "Change (rooms)",
       SUM(m.revenue) AS "Room revenue", ROUND(SUM(m.revenue) / NULLIF(SUM(m.rooms), 0), 2) AS "ADR",
       ROUND(SUM(m.ly_revenue) / NULLIF(SUM(m.ly_rooms), 0), 2) AS "ADR last year"
FROM reporting.pace_mix_as_of({mix_args}) m
LEFT JOIN t ON t.room_type = m.room_type CROSS JOIN d
GROUP BY m.room_type HAVING SUM(m.rooms) + SUM(m.ly_rooms) > 0 ORDER BY 3 DESC""", MXF,
                              "Occupancy % of this type = rooms on the books / (rooms of that type x nights).", 24, 7),
                         card("Market by room type", f"""SELECT m.market_code AS "Market", m.room_type AS "Room type",
       m.rooms AS "Rooms on the books", m.ly_rooms AS "Same time last year", m.rooms - m.ly_rooms AS "Change (rooms)",
       m.revenue AS "Room revenue", ROUND(m.revenue / NULLIF(m.rooms, 0), 2) AS "ADR"
FROM reporting.pace_mix_as_of({mix_args}) m
WHERE m.rooms + m.ly_rooms > 0 ORDER BY 1, 3 DESC""", MXF, None, 24, 9)]))

    dow_p = f"""p AS (SELECT (
{opt("date_from", f"({LASTN} - 90)")}
)::date AS d_from, (
{opt("date_to", LASTN)}
)::date AS d_to)"""
    DWF = {"Nights": INT, "Paid occupancy %": PCT2, "Paid occupancy % last year": PCT2, "Total occupancy %": PCT2,
           "Total occupancy % last year": PCT2, "Change (points)": {"decimals": 2}, "Guests per night": {"decimals": 0},
           "Arriving rooms per night": {"decimals": 1}, "Departing rooms per night": {"decimals": 1},
           "ADR": MONEY2, "ADR last year": MONEY2}
    rs.append(Report("dowocc", "Occupancy by Day of Week", "Revenue and statistics",
                     "Which nights of the week fill and which do not: paid and total occupancy, guests, arrivals and ADR "
                     "for each weekday, against the same weeks last year. Default: the last 13 weeks (91 nights) to the "
                     "last closed night. Useful for staffing and for weekday offers.",
                     params=[("date_from", "From", "date"), ("date_to", "To", "date")],
                     cards=[card("By day of week", f"""WITH {dow_p},
a AS (
  SELECT EXTRACT(DOW FROM d.business_date)::int AS dw, to_char(d.business_date, 'Day') AS day_name,
         CASE WHEN d.business_date >= p.d_from THEN 'TY' ELSE 'LY' END AS yr,
         d.total_rooms, d.paid_rooms, d.rooms_occupied, d.guest_nights, d.arrival_rooms, d.room_revenue
  FROM hotel.daily_actuals d CROSS JOIN p
  WHERE d.business_date BETWEEN p.d_from AND p.d_to
     OR d.business_date BETWEEN p.d_from - 364 AND p.d_to - 364)
SELECT MAX(TRIM(a.day_name)) AS "Day",
       COUNT(*) FILTER (WHERE yr = 'TY') AS "Nights",
       ROUND(100.0 * SUM(paid_rooms) FILTER (WHERE yr = 'TY') / NULLIF(SUM(total_rooms) FILTER (WHERE yr = 'TY'), 0), 2)
         AS "Paid occupancy %",
       ROUND(100.0 * SUM(paid_rooms) FILTER (WHERE yr = 'LY') / NULLIF(SUM(total_rooms) FILTER (WHERE yr = 'LY'), 0), 2)
         AS "Paid occupancy % last year",
       ROUND(100.0 * SUM(paid_rooms) FILTER (WHERE yr = 'TY') / NULLIF(SUM(total_rooms) FILTER (WHERE yr = 'TY'), 0)
           - 100.0 * SUM(paid_rooms) FILTER (WHERE yr = 'LY') / NULLIF(SUM(total_rooms) FILTER (WHERE yr = 'LY'), 0), 2)
         AS "Change (points)",
       ROUND(100.0 * SUM(rooms_occupied) FILTER (WHERE yr = 'TY') / NULLIF(SUM(total_rooms) FILTER (WHERE yr = 'TY'), 0), 2)
         AS "Total occupancy %",
       ROUND(100.0 * SUM(rooms_occupied) FILTER (WHERE yr = 'LY') / NULLIF(SUM(total_rooms) FILTER (WHERE yr = 'LY'), 0), 2)
         AS "Total occupancy % last year",
       ROUND(AVG(guest_nights) FILTER (WHERE yr = 'TY')) AS "Guests per night",
       ROUND(AVG(arrival_rooms) FILTER (WHERE yr = 'TY'), 1) AS "Arriving rooms per night",
       ROUND(SUM(room_revenue) FILTER (WHERE yr = 'TY') / NULLIF(SUM(paid_rooms) FILTER (WHERE yr = 'TY'), 0), 2) AS "ADR",
       ROUND(SUM(room_revenue) FILTER (WHERE yr = 'LY') / NULLIF(SUM(paid_rooms) FILTER (WHERE yr = 'LY'), 0), 2)
         AS "ADR last year"
FROM a GROUP BY a.dw ORDER BY a.dw""", DWF,
                                 "Closed nights only, Sunday first. Last year = the same weeks 52 weeks earlier (same "
                                 "weekdays). Paid = excludes comp and house use.", 24, 6, totals=False,
                                 chart=ch("bar", "Day", ["Paid occupancy %", "Paid occupancy % last year"],
                                          "Paid occupancy by day of week vs last year",
                                          colors={"Paid occupancy %": C_TY, "Paid occupancy % last year": C_LY},
                                          fmt={"Paid occupancy %": PCT2, "Paid occupancy % last year": PCT2})),
                            card("Nights ahead - on the books by day of week", f"""WITH {dow_p}
SELECT MAX(TRIM(to_char(v.business_date, 'Day'))) AS "Day", COUNT(*) AS "Nights",
       ROUND(AVG(v.total_occ_pct), 2) AS "Total occupancy %", ROUND(AVG(v.paid_occ_pct), 2) AS "Paid occupancy %",
       ROUND(AVG(v.forecast_total_occ_pct), 2) AS "Forecast total occupancy %",
       ROUND(AVG(v.ly_paid_occ_pct), 2) AS "Paid occupancy % last year"
FROM reporting.v_exec_daily_all v CROSS JOIN p
WHERE v.basis = 'On the books' AND v.business_date BETWEEN p.d_from AND p.d_to
GROUP BY EXTRACT(DOW FROM v.business_date) ORDER BY EXTRACT(DOW FROM v.business_date)""",
                                 DWF | {"Forecast total occupancy %": PCT2},
                                 "Only when the period includes nights not yet closed (pick future dates): reservations on "
                                 "the books, paid share estimated, and the forecast with expected pickup.", 24, 6,
                                 totals=False)]))

    # ---------------- operations planning, group quotes, extras, channel value ----------------
    G0 = {"decimals": 0}
    rs.append(Report("opsforecast", "Guest Forecast for Operations", "Rooms",
                     "Guests and rooms expected each day for the next 90 days, with arrivals and departures - for kitchen, "
                     "bars, housekeeping and purchasing. Expected = on the books plus the forecast pickup (with its likely "
                     "range); guests = rooms x guests per room on the books. No revenue figures.",
                     cards=[
                         card("Week by week - next 13 weeks", """SELECT date_trunc('week', stay_date)::date AS "Week starting",
       SUM(fc_guests) AS "Guest nights expected", SUM(guests_otb) AS "Guest nights on the books",
       MAX(fc_guests) AS "Busiest day - guests", ROUND(AVG(fc_rooms)) AS "Rooms per night (average)",
       SUM(arr_guests) AS "Guests arriving", SUM(dep_guests) AS "Guests departing"
FROM reporting.rpt_ops_forecast GROUP BY 1 ORDER BY 1""",
                              {"Guest nights expected": G0, "Guest nights on the books": G0, "Busiest day - guests": G0,
                               "Rooms per night (average)": G0, "Guests arriving": G0, "Guests departing": G0},
                              "Arrivals and departures are those on the books today; later bookings add to them.", 24, 8),
                         card("Day by day", """SELECT stay_date AS "Date", to_char(stay_date, 'Dy') AS "Day",
       fc_guests AS "Guests expected", fc_guests_low AS "Likely low", fc_guests_high AS "Likely high",
       guests_otb AS "Guests on the books", fc_rooms AS "Rooms expected", rooms_otb AS "Rooms on the books",
       arr_rooms AS "Rooms arriving", arr_guests AS "Guests arriving", dep_rooms AS "Rooms departing",
       dep_guests AS "Guests departing", ROUND(100.0 * fc_rooms / NULLIF(total_rooms, 0), 1) AS "Occupancy expected %",
       basis AS "Basis"
FROM reporting.rpt_ops_forecast ORDER BY stay_date""",
                              {"Guests expected": G0, "Likely low": G0, "Likely high": G0, "Guests on the books": G0,
                               "Rooms expected": G0, "Rooms on the books": G0, "Rooms arriving": G0, "Guests arriving": G0,
                               "Rooms departing": G0, "Guests departing": G0, "Occupancy expected %": PCT1},
                              "Basis 'On the books only' = beyond the forecast horizon: expect more.", 24, 14, totals=False,
                              chart=ch("line", "Date", ["Guests expected", "Guests on the books"],
                                       "Guests in house - expected and on the books",
                                       colors={"Guests expected": C_FC, "Guests on the books": C_TY},
                                       fmt={"Guests expected": G0, "Guests on the books": G0}))]))

    gq = f"""WITH p AS (
  SELECT (
{opt("arrival", "CURRENT_DATE + 30")}
         )::date AS arr,
         GREATEST(1, LEAST(31, CAST(
{opt("nights", "'7'")}
         AS NUMERIC)))::INT AS nights,
         GREATEST(1, CAST(
{opt("rooms", "'20'")}
         AS NUMERIC)) AS rooms,
         NULLIF(CAST(NULLIF(TRIM(
{opt("group_rate", "''")}
         ), '') AS NUMERIC), 0) AS rate),
tr AS (SELECT SUM(room_revenue) / NULLIF(SUM(paid_rooms), 0) AS adr FROM hotel.daily_actuals
       WHERE business_date >= CURRENT_DATE - 90),
x AS (
  SELECT (p.arr + g)::date AS night, p.rooms,
         COALESCE(f.total_rooms, (SELECT MAX(total_rooms) FROM hotel.forecast_daily)) AS cap,
         COALESCE(f.forecast_rooms, f.otb_rooms, 0) AS expected,
         ROUND(COALESCE(f.forecast_adr, f.otb_revenue / NULLIF(f.otb_rooms, 0), tr.adr), 2) AS adr,
         ROUND(COALESCE(p.rate, f.forecast_adr, tr.adr), 2) AS rate,
         CASE WHEN f.forecast_rooms IS NOT NULL THEN 'Forecast' WHEN f.otb_rooms IS NOT NULL THEN 'On the books only'
              ELSE 'No data - check the date' END AS basis
  FROM p CROSS JOIN generate_series(0, p.nights - 1) g CROSS JOIN tr
  LEFT JOIN hotel.forecast_daily f ON f.stay_date = (p.arr + g)::date),
y AS (SELECT x.*, GREATEST(cap - expected, 0) AS free, GREATEST(rooms - GREATEST(cap - expected, 0), 0) AS displaced FROM x)"""
    gq_night = gq + """
SELECT night AS "Night", to_char(night, 'Dy') AS "Day", cap AS "Rooms in hotel", ROUND(expected) AS "Expected without the group",
       ROUND(free) AS "Free rooms", rooms AS "Group rooms", ROUND(displaced) AS "Other guests pushed out",
       adr AS "Expected rate of others", rate AS "Group rate", rooms * rate AS "Group revenue",
       ROUND(displaced * adr, 2) AS "Revenue given up", ROUND(rooms * rate - displaced * adr, 2) AS "Gain or loss", basis AS "Basis"
FROM y ORDER BY night"""
    gq_sum = gq + """
SELECT CASE WHEN SUM(rooms * rate - displaced * adr) >= 0 THEN 'Worth taking' ELSE 'Costs more than it brings' END AS "Verdict",
       COUNT(*) AS "Nights", MAX(rooms) AS "Rooms per night", MAX(rate) AS "Group rate",
       SUM(rooms * rate) AS "Group revenue", ROUND(SUM(displaced * adr), 2) AS "Revenue given up",
       ROUND(SUM(rooms * rate - displaced * adr), 2) AS "Gain or loss",
       COUNT(*) FILTER (WHERE displaced > 0) AS "Nights that push others out",
       CASE WHEN SUM(displaced) > 0 THEN ROUND(SUM(displaced * adr) / NULLIF(SUM(rooms), 0), 2) END
         AS "Lowest group rate that breaks even",
       MIN(basis) AS "Basis"
FROM y"""
    gq_fmt = {"Group revenue": MONEY0, "Revenue given up": MONEY0, "Gain or loss": MONEY0, "Group rate": MONEY2,
              "Expected rate of others": MONEY2, "Lowest group rate that breaks even": MONEY2, "Nights": INT,
              "Rooms per night": INT, "Nights that push others out": INT, "Rooms in hotel": INT,
              "Expected without the group": INT, "Free rooms": INT, "Group rooms": INT, "Other guests pushed out": INT}
    rs.append(Report("groupquote", "Group Quote Check", "Revenue and statistics",
                     "Before quoting a group: does it earn more than the guests it would push out? Enter arrival, nights, "
                     "rooms per night and the group rate (per room per night). Uses the forecast for those nights; "
                     "empty rate = the expected rate of other guests.",
                     params=[("arrival", "Arrival", "date"), ("nights", "Nights", "text"), ("rooms", "Rooms per night", "text"),
                             ("group_rate", "Group rate per room", "text")],
                     cards=[card("Summary", gq_sum, gq_fmt,
                                 "Gain or loss = group revenue - revenue of the other guests the group would push out "
                                 "(expected rate). Break-even = the lowest group rate with no loss; empty = the group pushes "
                                 "no one out, so any rate adds revenue.", 24, 4, totals=False),
                            card("Night by night", gq_night, gq_fmt,
                                 "Expected without the group = forecast rooms (or on the books beyond the forecast horizon).",
                                 24, 10, totals=False)]))

    rs.append(Report("extras", "Revenue from Extras", "Revenue and statistics",
                     "Non-room revenue (spa, excursions, shop, upgrades and other charges) by month and by transaction code, "
                     "per occupied room and per guest night, against last year. Room charges and payments are left out; "
                     "codes listed in the setting extras_exclude_codes (e.g. package food and beverage) too.",
                     cards=[
                         card("Extras per occupied room by month", """WITH e AS (SELECT month, SUM(amount) AS amt FROM reporting.rpt_extras_monthly GROUP BY month),
a AS (SELECT date_trunc('month', business_date)::date AS month, SUM(rooms_occupied) AS occ, SUM(guest_nights) AS gn
      FROM hotel.daily_actuals GROUP BY 1),
m AS (SELECT e.month, e.amt, a.occ, a.gn, e.amt / NULLIF(a.occ, 0) AS por FROM e JOIN a ON a.month = e.month)
SELECT m.month AS "Month", m.amt AS "Extras revenue", m.occ AS "Occupied rooms", m.gn AS "Guest nights",
       ROUND(m.por, 2) AS "Per occupied room", ROUND(m.amt / NULLIF(m.gn, 0), 2) AS "Per guest night",
       ROUND(ly.por, 2) AS "Per occupied room last year", ROUND(100 * (m.por / NULLIF(ly.por, 0) - 1), 1) AS "Change %"
FROM m LEFT JOIN m ly ON ly.month = (m.month - INTERVAL '1 year')::date
WHERE m.month >= (date_trunc('month', CURRENT_DATE) - INTERVAL '12 months')::date
ORDER BY m.month""", {"Extras revenue": MONEY0, "Occupied rooms": INT, "Guest nights": INT, "Per occupied room": MONEY2,
                       "Per guest night": MONEY2, "Per occupied room last year": MONEY2, "Change %": PCT1},
                              "Current month is month to date.", 24, 9,
                              chart=ch("bar", "Month", ["Per occupied room", "Per occupied room last year"],
                                       "Extras per occupied room - this year and last year",
                                       colors={"Per occupied room": C_TY, "Per occupied room last year": C_LY},
                                       fmt={"Per occupied room": MONEY2, "Per occupied room last year": MONEY2})),
                         card("By transaction code - last 12 months vs the 12 before", """WITH b AS (
  SELECT trx_code, MAX(description) AS descr,
         SUM(amount) FILTER (WHERE month >= (date_trunc('month', CURRENT_DATE) - INTERVAL '12 months')::date
                               AND month < date_trunc('month', CURRENT_DATE)) AS last12,
         SUM(amount) FILTER (WHERE month >= (date_trunc('month', CURRENT_DATE) - INTERVAL '24 months')::date
                               AND month < (date_trunc('month', CURRENT_DATE) - INTERVAL '12 months')::date) AS prev12
  FROM reporting.rpt_extras_monthly GROUP BY trx_code)
SELECT trx_code AS "Code", descr AS "Description", last12 AS "Last 12 months", prev12 AS "12 months before",
       ROUND(100 * (last12 / NULLIF(prev12, 0) - 1), 1) AS "Change %",
       ROUND(100 * last12 / NULLIF(SUM(last12) OVER (), 0), 1) AS "Share %"
FROM b WHERE COALESCE(last12, 0) <> 0 OR COALESCE(prev12, 0) <> 0
ORDER BY last12 DESC NULLS LAST""", {"Last 12 months": MONEY0, "12 months before": MONEY0, "Change %": PCT1, "Share %": PCT1},
                              "Whole months only. To leave out package allocations: python settings.py extras_exclude_codes "
                              "\"CODE1,CODE2\".", 24, 12)]))

    # 9.2.24: OPERA's Specials Statistics - per special request for the day, month to date and calendar year to date
    sp_date = (f"(SELECT MAX(business_date) FROM hotel.daily_actuals WHERE business_date <=\n"
               f"{opt('report_date', 'CURRENT_DATE')}\n)")
    sp_fmt = {"Rooms": INT, "Persons": INT, "Arrival rooms": INT, "Arrival persons": INT, "No-show rooms": INT,
              "No-show persons": INT, "Cancelled rooms": INT, "Cancelled persons": INT, "Room revenue": MONEY2,
              "Food revenue": MONEY2, "Other revenue": MONEY2, "Total revenue": MONEY2, "Average room rate": MONEY2}

    def sp_card(title, start, desc, h):
        return card(title, f"""WITH d AS (SELECT {sp_date} AS bd),
x AS (
  SELECT t.code, MAX(t.description) AS descr, SUM(t.rooms) AS rooms, SUM(t.persons) AS persons,
         SUM(t.arr_rooms) AS arr_r, SUM(t.arr_persons) AS arr_p, SUM(t.ns_rooms) AS ns_r, SUM(t.ns_persons) AS ns_p,
         SUM(t.cx_rooms) AS cx_r, SUM(t.cx_persons) AS cx_p,
         SUM(t.room_revenue) AS rr, SUM(t.food_revenue) AS fr, SUM(t.other_revenue) AS orv
  FROM reporting.rpt_specials_daily t, d
  WHERE t.business_date >= {start} AND t.business_date <= d.bd
  GROUP BY t.code)
SELECT x.code AS "Special request", x.descr AS "Description", x.rooms AS "Rooms", x.persons AS "Persons",
       x.arr_r AS "Arrival rooms", x.arr_p AS "Arrival persons", x.ns_r AS "No-show rooms", x.ns_p AS "No-show persons",
       x.cx_r AS "Cancelled rooms", x.cx_p AS "Cancelled persons",
       x.rr AS "Room revenue", x.fr AS "Food revenue", x.orv AS "Other revenue", x.rr + x.fr + x.orv AS "Total revenue",
       ROUND(x.rr / NULLIF(x.rooms, 0), 2) AS "Average room rate"
FROM x
WHERE x.rooms <> 0 OR x.arr_r <> 0 OR x.ns_r <> 0 OR x.cx_r <> 0 OR x.rr + x.fr + x.orv <> 0
ORDER BY x.rooms DESC, x.code""", sp_fmt, desc, 24, h)

    rs.append(Report("specialstats", "Specials Statistics", "Revenue and statistics",
                     "Night-audit figures for reservations with a special request (anniversary, honeymoon, crib ...): "
                     "rooms, persons, arrivals, no-shows, cancellations and room, food and other revenue, for the business "
                     "date (latest if empty), the month to date and the calendar year to date. Same figures as OPERA's "
                     "Specials Statistics report.", params=[("report_date", "Business date", "date")],
                     cards=[sp_card("Day", "d.bd", "Rooms = room nights. A reservation with two special requests counts "
                                    "under each, so the lines can add up to more than the hotel total.", 8),
                            sp_card("Month to date", "date_trunc('month', d.bd)::date",
                                    "From the 1st of the month to the business date.", 10),
                            sp_card("Year to date (calendar year)", "date_trunc('year', d.bd)::date",
                                    "From 1 January to the business date. Food revenue = OPERA's food and beverage "
                                    "revenue; other revenue = everything else but room.", 10)]))

    cv_cols = """SUM(room_nights) AS "Room nights", SUM(gross_revenue) AS "Gross room revenue",
       ROUND(SUM(gross_revenue) / NULLIF(SUM(room_nights), 0), 2) AS "Gross ADR",
       COALESCE(SUM(commission_confirmed), 0) AS "Commission confirmed",
       COALESCE(SUM(commission_estimated), 0) AS "Commission from rules",
       SUM(gross_revenue) - COALESCE(SUM(commission_confirmed), 0) - COALESCE(SUM(commission_estimated), 0) AS "Net room revenue",
       ROUND((SUM(gross_revenue) - COALESCE(SUM(commission_confirmed), 0) - COALESCE(SUM(commission_estimated), 0))
             / NULLIF(SUM(room_nights), 0), 2) AS "Net ADR",
       COALESCE(SUM(net_rate_revenue), 0) AS "Revenue on net codes",
       COALESCE(SUM(revenue_not_recorded), 0) AS "Agent revenue - commission not recorded",
       ROUND(100 * (COALESCE(SUM(commission_confirmed), 0) + COALESCE(SUM(commission_estimated), 0))
             / NULLIF(SUM(gross_revenue), 0), 1) AS "Commission % of gross\""""
    cv_fmt = {"Room nights": INT, "Gross room revenue": MONEY0, "Gross ADR": MONEY2, "Commission confirmed": MONEY0,
              "Commission from rules": MONEY0, "Net room revenue": MONEY0, "Net ADR": MONEY2,
              "Revenue on net codes": MONEY0, "Agent revenue - commission not recorded": MONEY0,
              "Commission % of gross": PCT1}
    last12 = "month >= (date_trunc('month', CURRENT_DATE) - INTERVAL '12 months')::date AND period = 'Stayed'"
    rs.append(Report("channelvalue", "Channel Value - Gross and Net", "Finance",
                     "What each channel and travel agent really brings: gross room revenue, commission (confirmed by "
                     "Accounting, else from verified commission rules) and net room revenue. Net rate codes carry no "
                     "commission. Agent bookings with neither are shown as 'commission not recorded' - their net is "
                     "overstated until a rule or line is entered in the Print portal (Commission).",
                     cards=[
                         card("By channel - stayed, last 12 months", f"""SELECT channel AS "Channel", {cv_cols}
FROM reporting.rpt_channel_value WHERE {last12} GROUP BY channel ORDER BY 3 DESC""", cv_fmt, None, 24, 7),
                         card("By channel - on the books, next 6 months", f"""SELECT channel AS "Channel", {cv_cols}
FROM reporting.rpt_channel_value WHERE period = 'On the books' GROUP BY channel ORDER BY 3 DESC""", cv_fmt,
                              "Commission on future stays comes from rules only until Accounting confirms the lines.", 24, 7),
                         card("Travel agents - stayed, last 12 months", f"""SELECT COALESCE(agent_name, 'Agent ' || agent_id) AS "Travel agent", {cv_cols}
FROM reporting.rpt_channel_value WHERE {last12} AND agent_id IS NOT NULL
GROUP BY COALESCE(agent_name, 'Agent ' || agent_id) ORDER BY 3 DESC LIMIT 50""", cv_fmt, "Top 50 by gross room revenue.", 24, 12)]))

    # ---------------- rate codes ----------------
    DATE = {"date_style": "D MMM YYYY"}
    rc_fmt = {"Room nights": INT, "Room nights last year": INT, "Revenue": MONEY0, "Revenue last year": MONEY0,
              "ADR": MONEY2, "ADR last year": MONEY2, "Change in nights %": PCT1, "Share of nights %": PCT1,
              "Guest nights": INT, "Reservations": INT, "Average stay (nights)": {"decimals": 1},
              "Booked ahead (days)": INT}
    RATE_STATUS = "Active|Not yet on sale|Ended|Inactive|All"

    def rc_filter(a, status_default):
        """Selective printing for the rate code reports: status (today), class, category, code."""
        return f"""
  AND (UPPER(TRIM(
{opt("rate_status", f"'{status_default}'")}
       )) IN ('ALL', '') OR UPPER({a}.status) = UPPER(TRIM(
{opt("rate_status", f"'{status_default}'")}
       )))
  [[AND UPPER({a}.rate_class) = UPPER(TRIM({{{{rate_class}}}}))]]
  [[AND UPPER({a}.rate_category) = UPPER(TRIM({{{{rate_category}}}}))]]
  [[AND UPPER({a}.rate_code) = UPPER(TRIM({{{{rate_code}}}}))]]
  [[AND UPPER({a}.market_code) = UPPER(TRIM({{{{rate_market}}}}))]]
  [[AND UPPER({a}.source_code) = UPPER(TRIM({{{{rate_source}}}}))]]"""

    def rc_period(a):
        """Codes whose prices (OPERA seasons) - or, with none, sell dates - fall in the stay period."""
        return f"""
  [[AND COALESCE((SELECT s.last_night FROM reporting.v_rate_code_span s WHERE s.rate_code = {a}.rate_code), {a}.sell_to, DATE '9999-12-31') >= {{{{date_from}}}}]]
  [[AND COALESCE((SELECT s.first_night FROM reporting.v_rate_code_span s WHERE s.rate_code = {a}.rate_code), {a}.sell_from, DATE '1900-01-01') <= {{{{date_to}}}}]]"""

    rc_params = [("rate_status", "Status", "list:" + RATE_STATUS), ("date_from", "Stay from", "date"),
                 ("date_to", "Stay to", "date"), ("rate_class", "Rate class", "text"),
                 ("rate_category", "Rate category", "text"), ("rate_market", "Market (rate code)", "text"),
                 ("rate_source", "Source (rate code)", "text"), ("rate_code", "Rate code", "text")]
    rt_f = "[[AND UPPER(room_type) = UPPER(TRIM({{room_type}}))]]"
    perf_status = "All|Active|Not yet on sale|Ended|Inactive"
    rs.append(Report("ratecodeperf", "Rate Code Performance", "Revenue and statistics",
                     "Which rate codes sell: room nights, revenue, ADR, guests, length of stay and how far ahead guests "
                     "book, fiscal year to date against the same dates last year, and the next 6 months on the books. "
                     "Lists rate codes open for sale with no stays. Filters: status today (default All), room type, "
                     "class, category, the rate code's market and source, rate code. Updated after each night audit.",
                     params=[("rate_status", "Status", "list:" + perf_status), ("room_type", "Room type", "text"),
                             ("rate_class", "Rate class", "text"), ("rate_category", "Rate category", "text"),
                             ("rate_market", "Market (rate code)", "text"), ("rate_source", "Source (rate code)", "text"),
                             ("rate_code", "Rate code", "text")],
                     cards=[
                         card("By rate code - fiscal year to date vs same dates last year", f"""WITH p AS (
  SELECT rate_code,
         SUM(nights) FILTER (WHERE period = 'FYTD') AS n, SUM(revenue) FILTER (WHERE period = 'FYTD') AS r,
         SUM(nights) FILTER (WHERE period = 'LY') AS nl, SUM(revenue) FILTER (WHERE period = 'LY') AS rl,
         SUM(guest_nights) FILTER (WHERE period = 'FYTD') AS g, SUM(reservations) FILTER (WHERE period = 'FYTD') AS res,
         ROUND(SUM(los_sum) FILTER (WHERE period = 'FYTD') / NULLIF(SUM(los_n) FILTER (WHERE period = 'FYTD'), 0), 1) AS los,
         ROUND(SUM(win_sum) FILTER (WHERE period = 'FYTD') / NULLIF(SUM(win_n) FILTER (WHERE period = 'FYTD'), 0)) AS win
  FROM reporting.rpt_rate_code_perf WHERE period IN ('FYTD', 'LY') {rt_f} GROUP BY rate_code),
c AS (SELECT p.rate_code, c0.description, c0.rate_class, c0.rate_category, c0.market_code, c0.source_code,
             COALESCE(c0.status, 'Ended') AS status
      FROM p LEFT JOIN reporting.v_rate_codes c0 ON c0.rate_code = p.rate_code)
SELECT p.rate_code AS "Rate code", c.description AS "Description", c.rate_category AS "Category", c.status AS "Status",
       p.n AS "Room nights", p.nl AS "Room nights last year", ROUND(100 * (p.n / NULLIF(p.nl, 0) - 1), 1) AS "Change in nights %",
       p.r AS "Revenue", p.rl AS "Revenue last year", ROUND(p.r / NULLIF(p.n, 0), 2) AS "ADR",
       ROUND(p.rl / NULLIF(p.nl, 0), 2) AS "ADR last year",
       ROUND(100 * p.n / NULLIF(SUM(p.n) OVER (), 0), 1) AS "Share of nights %", p.g AS "Guest nights",
       p.res AS "Reservations", p.los AS "Average stay (nights)", p.win AS "Booked ahead (days)"
FROM p JOIN c ON c.rate_code = p.rate_code
WHERE 1 = 1 {rc_filter("c", "All")}
ORDER BY p.r DESC NULLS LAST""", rc_fmt, f"Fiscal year from {APPSET.fy_since()}, to the last closed night. ADR = room revenue per room night. "
                              "Share of nights is within the codes shown.", 24, 12),
                         card("On the books - next 6 months", f"""WITH p AS (
  SELECT rate_code, SUM(nights) AS nights, SUM(revenue) AS revenue, SUM(reservations) AS res,
         ROUND(SUM(los_sum) / NULLIF(SUM(los_n), 0), 1) AS los, ROUND(SUM(win_sum) / NULLIF(SUM(win_n), 0)) AS win
  FROM reporting.rpt_rate_code_perf WHERE period = 'OTB' {rt_f} GROUP BY rate_code),
c AS (SELECT p.rate_code, c0.description, c0.rate_class, c0.rate_category, c0.market_code, c0.source_code,
             COALESCE(c0.status, 'Ended') AS status
      FROM p LEFT JOIN reporting.v_rate_codes c0 ON c0.rate_code = p.rate_code)
SELECT p.rate_code AS "Rate code", c.description AS "Description", c.status AS "Status", p.nights AS "Room nights",
       p.revenue AS "Revenue", ROUND(p.revenue / NULLIF(p.nights, 0), 2) AS "ADR",
       ROUND(100 * p.nights / NULLIF(SUM(p.nights) OVER (), 0), 1) AS "Share of nights %",
       p.res AS "Reservations", p.los AS "Average stay (nights)", p.win AS "Booked ahead (days)"
FROM p JOIN c ON c.rate_code = p.rate_code
WHERE 1 = 1 {rc_filter("c", "All")}
ORDER BY p.revenue DESC NULLS LAST""", rc_fmt, None, 24, 9),
                         card("By room type - fiscal year to date", f"""SELECT p.room_type AS "Room type",
       SUM(p.nights) AS "Room nights", SUM(p.revenue) AS "Revenue", ROUND(SUM(p.revenue) / NULLIF(SUM(p.nights), 0), 2) AS "ADR",
       ROUND(100 * SUM(p.nights) / NULLIF(SUM(SUM(p.nights)) OVER (), 0), 1) AS "Share of nights %",
       COUNT(DISTINCT p.rate_code) AS "Rate codes used"
FROM reporting.rpt_rate_code_perf p
JOIN (SELECT DISTINCT q.rate_code, c0.rate_class, c0.rate_category, c0.market_code, c0.source_code,
             COALESCE(c0.status, 'Ended') AS status
      FROM reporting.rpt_rate_code_perf q LEFT JOIN reporting.v_rate_codes c0 ON c0.rate_code = q.rate_code) c
  ON c.rate_code = p.rate_code
WHERE p.period = 'FYTD' {rt_f.replace("room_type", "p.room_type", 1)} {rc_filter("c", "All")}
GROUP BY p.room_type ORDER BY 2 DESC""", rc_fmt | {"Rate codes used": INT}, None, 24, 7),
                         card("Open for sale but no stays", f"""SELECT c.rate_code AS "Rate code", c.description AS "Description",
       c.rate_category AS "Category", c.sell_from AS "Sell from", c.sell_to AS "Sell to"
FROM reporting.v_rate_codes c
WHERE c.status = 'Active'
  AND NOT EXISTS (SELECT 1 FROM reporting.rpt_rate_code_perf p WHERE p.rate_code = c.rate_code AND p.nights > 0)
  [[AND UPPER(c.rate_class) = UPPER(TRIM({{{{rate_class}}}}))]]
  [[AND UPPER(c.rate_category) = UPPER(TRIM({{{{rate_category}}}}))]]
  [[AND UPPER(c.market_code) = UPPER(TRIM({{{{rate_market}}}}))]]
  [[AND UPPER(c.source_code) = UPPER(TRIM({{{{rate_source}}}}))]]
  [[AND UPPER(c.rate_code) = UPPER(TRIM({{{{rate_code}}}}))]]
ORDER BY c.rate_code""", {"Sell from": DATE, "Sell to": DATE},
                              "Active codes with no room nights this fiscal year, the same dates last year or the next "
                              "6 months. Candidates to close or review.", 24, 8, totals=False)]))

    rs.append(Report("ratecodes", "Rate Code Details", "Revenue and statistics",
                     "How each rate code is set up in OPERA (class, category, market, source, sell dates, minimum stay, "
                     "commission, transaction codes, room types) and its prices by season and room type (1, 2 and 3 "
                     "adults, extra adult and child), with OPERA's rate classes and categories. Filters: status today "
                     "(default Active; Not yet on sale, Ended, Inactive or All), stay period (codes and seasons priced "
                     "in it), class, category, rate code. Copied from OPERA each night.",
                     params=rc_params,
                     cards=[
                         card("Rate codes", f"""SELECT c.rate_code AS "Rate code", c.description AS "Description", c.status AS "Status",
       c.rate_class AS "Class", c.rate_category AS "Category", c.market_code AS "Market", c.source_code AS "Source",
       c.sell_from AS "Sell from", c.sell_to AS "Sell to", c.los_unit AS "Min. stay", c.commission_yn AS "Commission",
       c.commission_pct AS "Commission %", c.trx_code AS "Room trx code", c.pkg_trx_code AS "Package trx code",
       s.room_types AS "Room types", s.first_night AS "Prices from", s.last_night AS "Prices to",
       s.seasons AS "Seasons", p.nights AS "Room nights this fiscal year", c.folio_text AS "Folio text",
       c.inactive_date AS "Inactive since"
FROM reporting.v_rate_codes c
LEFT JOIN (SELECT rate_code, MIN(begin_date) AS first_night, MAX(end_date) AS last_night,
                  COUNT(DISTINCT rate_set_id) AS seasons,
                  string_agg(DISTINCT NULLIF(room_type, '*'), ', ' ORDER BY NULLIF(room_type, '*')) AS room_types
           FROM reporting.v_rate_prices GROUP BY rate_code) s ON s.rate_code = c.rate_code
LEFT JOIN (SELECT rate_code, SUM(nights) AS nights FROM reporting.rpt_rate_code_perf WHERE period = 'FYTD'
           GROUP BY rate_code) p ON p.rate_code = c.rate_code
WHERE 1 = 1 {rc_filter("c", "Active")} {rc_period("c")}
ORDER BY c.rate_class, c.rate_category, c.rate_code""",
                              {"Sell from": DATE, "Sell to": DATE, "Inactive since": DATE, "Commission %": PCT1,
                               "Prices from": DATE, "Prices to": DATE, "Seasons": INT,
                               "Room nights this fiscal year": INT},
                              "Status today: Active = on sale; Not yet on sale = sell dates start later; Ended = sell "
                              "dates passed; Inactive = switched off in OPERA. Min. stay = OPERA's LOS unit.", 24, 12,
                              totals=False),
                         card("Prices by season and room type", f"""SELECT vp.rate_code AS "Rate code", vp.begin_date AS "From", vp.end_date AS "To",
       vp.season AS "Season", vp.room_type AS "Room type", vp.days AS "Days", vp.amount_1 AS "1 adult",
       vp.amount_2 AS "2 adults", vp.amount_3 AS "3 adults", vp.extra_adult AS "Extra adult", vp.extra_child AS "Extra child",
       ROUND(vp.amount_2 / 2, 2) AS "Per person (2 adults)"
FROM reporting.v_rate_prices vp
JOIN reporting.v_rate_codes c ON c.rate_code = vp.rate_code
WHERE vp.end_date >= (
{opt("date_from", "CURRENT_DATE")}
      )::date
  AND vp.begin_date <= (
{opt("date_to", "CURRENT_DATE + 365")}
      )::date {rc_filter("c", "Active")}
ORDER BY vp.rate_code, vp.begin_date, vp.room_type""",
                              {"From": DATE, "To": DATE, "1 adult": MONEY2, "2 adults": MONEY2, "3 adults": MONEY2,
                               "Extra adult": MONEY2, "Extra child": MONEY2, "Per person (2 adults)": MONEY2},
                              "Seasons in the stay period (default: the next 12 months). Pick a rate code to print one "
                              "code. Room type * = every room type of the code. Days = OPERA's day flags (D1 = Sunday).",
                              24, 12, totals=False),
                         card("Rate classes and categories", f"""SELECT COALESCE(c.rate_class, '-') AS "Class",
       MAX(c.class_description) AS "Class description", COALESCE(c.rate_category, '-') AS "Category",
       MAX(c.category_description) AS "Category description", COUNT(*) AS "Rate codes",
       string_agg(c.rate_code, ', ' ORDER BY c.rate_code) AS "Codes"
FROM reporting.v_rate_codes c
WHERE 1 = 1 {rc_filter("c", "Active")} {rc_period("c")}
GROUP BY 1, 3 ORDER BY 1, 3""", {"Rate codes": INT},
                              "Only categories holding codes that match the filters.", 24, 8)]))

    # 9.2.29: daily rates - one line per night, rate code and room type, for one or more room types and rate codes
    def any_of(col, tag):   # comma list typed in a filter: "OVK, BFS" (label or OPERA code)
        return (f"[[AND EXISTS (SELECT 1 FROM unnest(string_to_array({{{{{tag}}}}}, ',')) t(v) WHERE TRIM(t.v) <> '' AND "
                f"(UPPER({col}) = UPPER(TRIM(t.v)) OR {col} = reporting.room_label(vp.resort, TRIM(t.v))))]]"
                if tag == "room_type" else
                f"[[AND EXISTS (SELECT 1 FROM unnest(string_to_array({{{{{tag}}}}}, ',')) t(v) WHERE TRIM(t.v) <> '' AND "
                f"UPPER({col}) = UPPER(TRIM(t.v)))]]")
    dr_from = f"(\n{opt('date_from', 'CURRENT_DATE')}\n)::date"
    dr_to = f"(\n{opt('date_to', '(CURRENT_DATE + 30)')}\n)::date"   # a year of every code x type is too long
    rs.append(Report("dailyrates", "Daily Rates", "Revenue and statistics",
                     "The rate for each night, by rate code and room type: 1, 2 and 3 adults, extra adult and extra child, "
                     "from the rate seasons copied from OPERA each night. Room type and rate code take one or more codes "
                     "separated by commas (OVK, BFS). Default: today and the next 30 nights - set Nights to for a longer period, "
                     "best with one or two room types or rate codes. A season valid on some days "
                     "of the week only is shown on those days; where two seasons cover a night, both are listed with "
                     "their season.",
                     params=[("date_from", "Nights from", "date"), ("date_to", "Nights to", "date"),
                             ("room_type", "Room types (comma list)", "text"),
                             ("rate_code", "Rate codes (comma list)", "text")],
                     cards=[card("Rates by night", f"""SELECT dd::date AS "Night", to_char(dd, 'Dy') AS "Day",
       vp.rate_code AS "Rate code", vp.room_type AS "Room type",
       vp.amount_1 AS "1 adult", vp.amount_2 AS "2 adults", vp.amount_3 AS "3 adults",
       vp.extra_adult AS "Extra adult", vp.extra_child AS "Extra child", vp.season AS "Season"
FROM reporting.v_rate_prices vp
CROSS JOIN LATERAL generate_series(GREATEST(vp.begin_date::date, {dr_from}),
                                   LEAST(COALESCE(vp.end_date::date, {dr_to}), {dr_to}), INTERVAL '1 day') dd
WHERE (vp.days IS NULL OR vp.days = '' OR position('D' || (EXTRACT(DOW FROM dd)::int + 1) IN vp.days) > 0)
  {any_of("vp.room_type", "room_type")}
  {any_of("vp.rate_code", "rate_code")}
ORDER BY 1, vp.rate_code, vp.room_type""",
                                 {"1 adult": MONEY2, "2 adults": MONEY2, "3 adults": MONEY2, "Extra adult": MONEY2,
                                  "Extra child": MONEY2},
                                 "Days of the week: OPERA's DAY1 = Sunday ... DAY7 = Saturday, as on the Rate Restrictions "
                                 "report. '*' = a season priced for all room types.", 24, 14, totals=False)]))

    rs.append(Report("raterestrictions", "Rate Restrictions", "Revenue and statistics",
                     "Restrictions set in OPERA by date: closed, closed to arrival or departure, minimum and maximum "
                     "stay, advance booking - by room type and rate code or category, named as on OPERA's Restrictions "
                     "screen. Copied from OPERA each night for the next 400 days. Default: the next 30 days. Empty = no "
                     "restriction set in OPERA for those dates.",
                     params=[("date_from", "From", "date"), ("date_to", "To", "date"),
                             ("room_type", "Room type", "text"), ("rate_code", "Rate code", "text")],
                     cards=[
                         card("Restrictions by date", f"""SELECT r.restriction_date AS "Date", to_char(r.restriction_date, 'Dy') AS "Day",
       COALESCE(r.room_type, r.room_class, 'All') AS "Room type", COALESCE(r.rate_code, r.rate_category, 'All') AS "Rate code / category",
       r.restriction AS "Restriction", r.value AS "Value", r.channel AS "Channel"
FROM reporting.v_rate_restrictions r
WHERE r.restriction_date >= (
{opt("date_from", "CURRENT_DATE")}
      )::date
  AND r.restriction_date <= (
{opt("date_to", "CURRENT_DATE + 30")}
      )::date
  [[AND UPPER(r.room_type) = UPPER({{{{room_type}}}})]]
  [[AND UPPER(COALESCE(r.rate_code, r.rate_category)) = UPPER({{{{rate_code}}}})]]
ORDER BY 1, 3, 4, 5""", {"Date": DATE}, "All = the restriction applies to every room type or rate code.", 24, 12,
                              totals=False),
                         card("Summary - days restricted", f"""SELECT COALESCE(r.room_type, r.room_class, 'All') AS "Room type",
       r.restriction AS "Restriction", COUNT(DISTINCT r.restriction_date) AS "Days",
       MIN(r.restriction_date) AS "First", MAX(r.restriction_date) AS "Last"
FROM reporting.v_rate_restrictions r
WHERE r.restriction_date >= (
{opt("date_from", "CURRENT_DATE")}
      )::date
  AND r.restriction_date <= (
{opt("date_to", "CURRENT_DATE + 30")}
      )::date
  [[AND UPPER(r.room_type) = UPPER({{{{room_type}}}})]]
  [[AND UPPER(COALESCE(r.rate_code, r.rate_category)) = UPPER({{{{rate_code}}}})]]
GROUP BY 1, 2 ORDER BY 1, 2""", {"Days": INT, "First": DATE, "Last": DATE}, None, 24, 6, totals=False)]))

    ol_money = {k: MONEY0 for k in ("Actual so far", "Same time last year", "Rest of year - on the books",
                                    "Rest of year - forecast", "Projected room revenue", "Likely low", "Likely high",
                                    "Last year", "Budget", "Projected total revenue")}
    rs.append(Report("outlook", "Business Outlook", "Revenue and statistics",
                     "How the business is doing and where it is heading: the fiscal-year projection with its likely range "
                     "against last year and budget, momentum, pace, leakage, the forecast's own track record, 24-month trends "
                     "and ranked signals on where marketing could help. All figures recalculated after each refresh.",
                     cards=[
                         card("Fiscal year projection", """SELECT fy_label AS "Fiscal year",
       actual_room_revenue AS "Actual so far", stly_room_revenue AS "Same time last year",
       rest_on_books AS "Rest of year - on the books", rest_mid AS "Rest of year - forecast",
       projected_room_revenue AS "Projected room revenue", projected_low AS "Likely low", projected_high AS "Likely high",
       ly_room_revenue AS "Last year", budget_room_revenue AS "Budget",
       ROUND(100 * (projected_room_revenue / NULLIF(ly_room_revenue, 0) - 1), 1) AS "Projection vs last year %",
       ROUND(100 * (projected_room_revenue / NULLIF(budget_room_revenue, 0) - 1), 1) AS "Projection vs budget %",
       projected_total_revenue AS "Projected total revenue"
FROM reporting.rpt_outlook_fy""", {**ol_money, "Projection vs last year %": PCT1, "Projection vs budget %": PCT1},
                              "Room revenue. Projection = actual so far + forecast for the next ~90 nights (with its likely "
                              "range) + beyond that, last year's actual for the same nights x current pace. Total revenue "
                              "= room projection x last 12 months' total-to-room ratio (an estimate).", 24, 6, totals=False),
                         card("Headline figures", """SELECT area AS "Area", metric AS "Measure",
       this_period AS "Now", compare_period AS "Compared with", change_pct AS "Change %", note AS "Note"
FROM reporting.rpt_outlook_metrics ORDER BY sort""", {"Now": {"decimals": 1}, "Compared with": {"decimals": 1},
                                                       "Change %": PCT1}, None, 24, 10, totals=False),
                         card("Room revenue by month - actual, forecast, last year, budget", """SELECT month AS "Month",
       kind AS "Type", room_revenue AS "Room revenue", ly_room_revenue AS "Last year", budget_room_revenue AS "Budget",
       occupancy_pct AS "Occupancy %", adr AS "ADR"
FROM reporting.rpt_outlook_trend ORDER BY month""", {"Room revenue": MONEY0, "Last year": MONEY0, "Budget": MONEY0,
                                                     "Occupancy %": PCT1, "ADR": MONEY2}, None, 24, 9,
                              chart=ch("line", "Month", ["Room revenue", "Last year", "Budget"],
                                       "Room revenue by month (forecast from this month on)",
                                       colors={"Room revenue": C_TY, "Last year": C_LY, "Budget": C_ALT},
                                       fmt={"Room revenue": MONEY0, "Last year": MONEY0, "Budget": MONEY0})),
                         card("Where to focus marketing", """SELECT rank AS "#", area AS "Area", signal AS "Signal",
       change_pct AS "Change %", see_report AS "Detail in"
FROM reporting.rpt_outlook_signals ORDER BY rank""", {"#": INT, "Change %": PCT1},
                              "Biggest gaps first; growing markets after. These show where figures moved, not why - "
                              "competition, airlift, pricing or campaigns need your judgement.", 24, 12, totals=False)]))

    for r in rs:
        for c in r.cards:
            if not c.get("desc"):
                c["desc"] = CARD_DESC.get((r.key, c["title"]))
        # v9: live reports read one property; with several properties they get a Property filter (default first)
        if (APPSET.multi_property() and any("{{property}}" in c["sql"] for c in r.cards)
                and not any(p[0] == "property" for p in r.params)):
            first = APPSET.build_target() if APPSET.build_target() not in (None, "ALL") else APPSET.default_code()
            order = [first] + [x for x in APPSET.codes() if x != first]
            r.params.insert(0, ("property", "Property", "list:" + "|".join(order)))
    for r in rs:                       # v9.2: menu section / portal tab by what staff do
        r.group = TAB_OF.get(r.key, r.group)
    return rs


# ----------------------------------------------------------------- build
def text_card(i, row, h, md, col=0, w=24, **look):
    return {"id": i, "card_id": None, "row": row, "col": col, "size_x": w, "size_y": h, "series": [],
            "parameter_mappings": [], "visualization_settings": {
                "text": md, **look, "virtual_card": {"name": None, "display": "text", "visualization_settings": {},
                                                     "dataset_query": {}, "archived": False}}}


def footer_cards(start_id, row, menu_id):
    """Back link on the left, small plain credit on the right, both without a card box."""
    plain = {"dashcard.background": False, "text.align_vertical": "middle"}
    return [text_card(start_id, row, 1, back_link(menu_id), 0, 12, **plain),
            text_card(start_id - 1, row, 1, f"v{VERSION}", 12, 12, **plain, **{"text.align_horizontal": "right"})]


def page(name, coll, description):
    """Reuse the page from the previous build (same link) or create it."""
    meta = {"name": name, "collection_id": coll, "description": description, "archived": False}
    old = EXISTING.pop(name, None)
    if old and api("PUT", f"/api/dashboard/{old}", meta, fail_ok=True) is not None:
        return old
    return api("POST", "/api/dashboard", {k: v for k, v in meta.items() if k != "archived"})["id"]


def dashboard_path():
    try:
        u = (BASE_DIR / "config" / "dashboard_url.txt").read_text().strip()
        return u[u.index("/dashboard/"):]
    except (OSError, ValueError):
        return None


def back_link(menu_id):
    d = dashboard_path()
    return (f"**[← Back to Reports menu](/dashboard/{menu_id})**"
            + (f"   ·   **[← Back to the dashboard]({d})**" if d else ""))


def build_report(r, db, coll, menu_id, parts=None):
    parts = parts or coll
    tags_all = {slug: (label, kind) for slug, label, kind in r.params}
    params = [{"id": slug, "name": label, "slug": slug, "sectionId": "date" if kind == "date" else "string",
               "type": "date/single" if kind == "date" else "string/="} for slug, (label, kind) in tags_all.items()]
    for p in params:   # "list:A|B|C" = pick from a fixed list (A is what an empty filter means)
        kind = tags_all[p["slug"]][1]
        if kind.startswith("list:"):
            p.update({"values_query_type": "list", "values_source_type": "static-list",
                      "values_source_config": {"values": kind[5:].split("|")}})
    head = f"{back_link(menu_id)}\n\n## {r.title}" + (f"\n\n{r.desc}" if r.desc else "")
    head_h = 2 if len(r.desc or "") <= 160 else 3 if len(r.desc or "") <= 330 else 4
    dashcards, row = [text_card(-1, 0, head_h, head)], head_h
    n, col, row_h = 1, 0, 0
    pending = []          # (card id, tags used, width, height, explanation shown above it)

    def add_card(title, sql, display, settings, desc, w, h, note=None):
        nonlocal n, col, row, row_h
        used = [t for t in tags_all if "{{" + t + "}}" in sql]
        tags = {t: {"id": str(uuid.uuid4()), "name": t, "display-name": tags_all[t][0],
                    "type": "date" if tags_all[t][1] == "date" else "text"} for t in used}
        cname = f"{CPREFIX}{title} [{r.key}/{display}]"
        body = {"name": cname, "type": "question", "display": display, "collection_id": parts,
                "visualization_settings": {"card.title": title, **settings}, "description": desc,
                "dataset_query": {"database": db, "type": "native", "native": {"query": sql, "template-tags": tags}}}
        old = CARDS.pop(cname, None)
        cid = api("PUT", f"/api/card/{old}", body)["id"] if old else api("POST", "/api/card", body)["id"]
        pending.append((cid, used, w, h, note))

    def note_height(text, w):
        """Grid rows for an explanation line above a card (about 7 characters per grid column on one line)."""
        lines = -(-len(text) // max(1, w * 7))
        return 1 if lines <= 1 else 2 if lines <= 3 else 3

    def place():
        """Cards side by side while they fit in 24 columns; each row gets its explanations first, without a box."""
        nonlocal n, row
        i = 0
        while i < len(pending):
            group, used_w = [], 0
            while i < len(pending) and used_w + pending[i][2] <= 24:
                group.append(pending[i])
                used_w += pending[i][2]
                i += 1
            th = max((note_height(g[4], g[2]) for g in group if g[4]), default=0)
            col_ = 0
            for cid, used, w, h, note in group:
                if note:
                    n += 1
                    dashcards.append(text_card(-n, row, th, note, col_, w, **{"dashcard.background": False,
                                                                              "text.align_vertical": "bottom"}))
                n += 1
                dashcards.append({"id": -n, "card_id": cid, "row": row + th, "col": col_, "size_x": w, "size_y": h,
                                  "series": [], "visualization_settings": {},
                                  "parameter_mappings": [{"parameter_id": t, "card_id": cid,
                                                          "target": ["variable", ["template-tag", t]]} for t in used]})
                col_ += w
            row += th + max(g[3] for g in group)

    for c in r.cards:
        spec = c.get("chart")
        if spec:
            display = {"line": "line", "bar": "bar", "hbar": "row"}[spec["kind"]]
            series = {m: {"color": spec["colors"][m], "title": m} for m in spec["y"] if m in spec["colors"]}
            series.update({v: {"color": col_} for v, col_ in spec["colors"].items() if v not in spec["y"]})
            settings = {"graph.dimensions": [spec["x"]] + ([spec["series"]] if spec["series"] else []),
                        "graph.metrics": spec["y"], "graph.x_axis.title_text": "", "graph.y_axis.title_text": "",
                        "series_settings": series, "column_settings": cols(**spec["fmt"]),
                        "graph.show_values": False, "stackable.stack_type": "stacked" if spec.get("stack") else None}
            add_card(spec["title"], chart_sql(c), display, settings, c.get("desc"), c["w"] if not c["table"] else 24,
                     c["h"] if not c["table"] else 7, c.get("desc"))
        if c.get("table", True):
            add_card(c["title"], c["sql"], c["display"], {"column_settings": cols(**c["colfmt"]), "table.pivot": False},
                     c["desc"], c["w"], c["h"], None if spec else c.get("desc"))
    place()
    dashcards += footer_cards(-(n + 1), row, menu_id)
    n += 2
    dash_id = page(DPREFIX + r.title, coll, f"{r.desc}\n\n{FOOTER}")
    api("PUT", f"/api/dashboard/{dash_id}", {"dashcards": dashcards, "parameters": params, "width": "full"})
    r.url = f"/dashboard/{dash_id}"
    print(f"  + {r.title}")


PRINT_COLL = PRINT_PAGE = "Print reports"


def mb_setting(key):
    """A Metabase setting as text. Metabase returns some settings as plain text, not JSON."""
    req = urllib.request.Request(f"{bd.MB_URL}/api/setting/{key}", headers=bd.HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode("utf-8", "replace").strip()
    except (urllib.error.URLError, OSError):
        return None
    try:
        v = json.loads(raw) if raw else None
    except ValueError:
        v = raw
    return None if v is None else str(v)


def allow_iframe_host(hostname):
    """Add the portal's server name to Metabase's 'allowed-iframe-hosts' setting. The single-setting call returns
    nothing while the setting is still at its default, so read the full settings list (value or default)."""
    allset = api("GET", "/api/setting", fail_ok=True) or []
    item = next((x for x in allset if isinstance(x, dict) and x.get("key") == "allowed-iframe-hosts"), None)
    if item is None:
        return "setting not offered by this Metabase version"
    cur = item.get("value")
    if cur is None:
        cur = item.get("default") or ""
    cur = str(cur)
    names = [h.strip().lower() for h in cur.replace(",", "\n").split("\n") if h.strip()]
    if "*" in names or hostname.lower() in names:
        return f"ok ({hostname} allowed)"
    api("PUT", "/api/setting/allowed-iframe-hosts", {"value": (cur.rstrip().rstrip(",") + ",\n" + hostname).strip(",\n ")},
        fail_ok=True)
    again = next((x for x in (api("GET", "/api/setting", fail_ok=True) or [])
                  if isinstance(x, dict) and x.get("key") == "allowed-iframe-hosts"), {}) or {}
    return f"added {hostname}" if hostname.lower() in str(again.get("value") or "").lower() else \
        f"could not add {hostname} - add it by hand in Admin settings"


def build_print_page(menu_id):
    """A 'Print reports' collection (it shows in Metabase's left side panel) holding a page that shows the Print
    portal inside Metabase. The portal signs people in with their Metabase log-in (same server name)."""
    site = os.getenv("PORTAL_PUBLIC_URL", "").strip()
    if not site:
        s = mb_setting("site-url") or ""
        host = urllib.parse.urlparse(s if "://" in s else f"http://{s}").hostname or ""
        if not host or host in ("localhost", "127.0.0.1"):
            print("  (note) Metabase Site URL is not set to the server name - Print reports page skipped.")
            return None
        site = f"http://{host}:{os.getenv('PORTAL_PORT', '8095')}"
    portal = urllib.parse.urlparse(site)
    mb_site = mb_setting("site-url") or ""
    mb_origin = (mb_site if mb_site.startswith("http") else f"http://{mb_site}" if mb_site else "").rstrip("/")
    # no 'Print reports' page in Metabase's side panel any more - the links on the dashboard and the Reports
    # menu open the portal itself. Remove the old collection (recoverable from Metabase Trash).
    dash = None
    old = next((c["id"] for c in items(api("GET", "/api/collection"))
                if c.get("name") == PRINT_COLL and not c.get("archived") and not c.get("personal_owner_id")), None)
    if old:
        api("PUT", f"/api/collection/{old}", {"archived": True}, fail_ok=True)
        print("  - Print reports side-panel page removed (links open the Print portal directly)")
    try:
        cfg = BASE_DIR / "config"
        (cfg / "print_page.json").write_text(json.dumps({
            "page": dash, "portal_url": site,
            "frame_origins": sorted({o for o in (mb_origin, mb_origin.lower(), "http://localhost:3000") if o})}, indent=1))
    except OSError:
        pass
    return site


def print_url():
    """The Print portal's own address (http://<server>:8095/), written by build_print_page."""
    try:
        return json.loads((BASE_DIR / "config" / "print_page.json").read_text())["portal_url"].rstrip("/") + "/"
    except (OSError, ValueError, KeyError, AttributeError):
        return None


def relink_print(page_id, url):
    """Point existing 'Print reports' links on every dashboard at the portal itself instead of the in-Metabase page."""
    found = api("GET", "/api/search?models=dashboard", fail_ok=True) or {}
    changed = []
    for it in (found.get("data") if isinstance(found, dict) else found) or []:
        d = api("GET", f"/api/dashboard/{it['id']}", fail_ok=True)
        if not d or d.get("id") == page_id:
            continue
        hit = False
        for c in d.get("dashcards") or []:
            vs = c.get("visualization_settings") or {}
            t = vs.get("text")
            if isinstance(t, str) and f"(/dashboard/{page_id})" in t:
                vs["text"] = t.replace(f"(/dashboard/{page_id})", f"({url})")
                hit = True
        if hit:
            body = {"dashcards": d["dashcards"]}
            if d.get("tabs"):
                body["tabs"] = d["tabs"]
            api("PUT", f"/api/dashboard/{d['id']}", body)
            changed.append(d.get("name"))
    return changed


def build_menu(rs, menu_id, print_id=None):
    order = TAB_ORDER + sorted({x.group for x in rs} - set(TAB_ORDER))
    head = (f"## {APPSET.org_name()} · Reports\n"
            "Click a report to open it. Each report has its own filters at the top; leave them "
            "empty for today / the latest night. **Live from OPERA** reports read OPERA the moment you open them. "
            "Download any table with the arrow at its top right (Excel / CSV). To print any report in full, use "
            "**Print a report** in the Control Panel (same filters, print-ready PDF)."
            + (f"\n\n**[Print reports]({print_url()})** - opens the Print portal (signed in with your Metabase log-in)."
               f" · **[Manual]({print_url()}docs/manual)**"
               if print_id and print_url() else ""))
    texts = [(head, 3)]
    for g in order:
        lines = [f"### {g}"]
        for r in sorted([x for x in rs if x.group == g], key=lambda x: TAB_POS.get(x.key, 99)):
            lines.append(f"- [**{r.title}**]({r.url}) - {r.desc}" if r.url else f"- {r.title} - *coming next ({r.missing})*")
        texts.append(("\n".join(lines), 1 + len(lines)))

    dashcards, row = [], 0
    for i, (md, h) in enumerate(texts, start=1):
        dashcards.append({"id": -i, "card_id": None, "row": row, "col": 0, "size_x": 24, "size_y": h, "series": [],
                          "parameter_mappings": [], "visualization_settings": {"text": md, "virtual_card": {
                              "name": None, "display": "text", "visualization_settings": {}, "dataset_query": {},
                              "archived": False}}})
        row += h
    dashcards.append(text_card(-(len(texts) + 1), row, 1, f"v{VERSION}", 12, 12, **{
        "dashcard.background": False, "text.align_horizontal": "right", "text.align_vertical": "middle"}))
    api("PUT", f"/api/dashboard/{menu_id}", {"dashcards": dashcards, "width": "full"})


FINANCE_COLL = "Finance controls"


def build_finance_gates(site_portal):
    """three small pages in the collection 'Finance controls'. Giving a Metabase group View on one of them lets
    that group do the job in the Print portal: reconcile groups, verify reconciliations, commission accounting."""
    import portal_finance as PF
    coll = collection(FINANCE_COLL)
    existing = {it.get("name"): it["id"] for it in items(api("GET", f"/api/collection/{coll}/items"))
                if it.get("model") == "dashboard"}
    what = {"recon": ("record group reconciliation reviews", "/recon"),
            "verify": ("verify group reconciliation reviews (never their own)", "/recon"),
            "commission": ("add and verify commission rules and lines, and mark commission paid", "/commission")}
    gates = {}
    for key, name in PF.GATES.items():
        dash = existing.get(name) or api("POST", "/api/dashboard", {"name": name, "collection_id": coll,
                                                                     "description": "Access gate for the Print portal"})["id"]
        job, path = what[key]
        md = (f"## {name}\n\nPeople whose Metabase group can open this page may **{job}** in the Print portal.\n\n"
              f"**[Open it in the Print portal]({site_portal}{path})**\n\nSet who: Admin > Permissions > Collections > "
              f"{FINANCE_COLL}. Metabase admins can always do it. Every entry records who and when.")
        api("PUT", f"/api/dashboard/{dash}", {"dashcards": [text_card(-1, 0, 6, md)], "width": "fixed"})
        gates[key] = dash
    print(f"  + Finance controls (Print portal gates): {', '.join(f'{k}=/dashboard/{v}' for k, v in gates.items())}")
    return gates


def main():
    print(f"Connecting to Metabase at {bd.MB_URL}")
    bd.login()
    wh = bd.find_database()
    coll = collection(COLL)
    coll_live = collection(COLL_LIVE, parent=coll)          # older location, emptied below
    parts = collection(PARTS, parent=coll)
    parts_live = collection(PARTS, parent=coll_live)
    groups = {name: collection(name, parent=coll) for name in [GENERAL, *SENSITIVITY]}
    gparts = {name: collection(PARTS, parent=cid) for name, cid in groups.items()}
    legacy = [c for c in (find_collection(n, parent=coll) for n in LEGACY_COLLS) if c]
    legacy += [c for c in (find_collection(PARTS, parent=lc) for lc in list(legacy)) if c]
    archive_previous(coll, coll_live, parts, parts_live, *groups.values(), *gparts.values(), *legacy)

    print("Checking what OPERA lets this account read...")
    try:
        with oracle_connect() as ora:
            probe = L.Probe(ora)
            print(f"  Special Requests filter: {getattr(probe, 'special_codes_note', '') or 'no codes read - type a code'}")
            cur = currency.from_opera(ora, L.S, L.RESORT)   # base currency from OPERA's resort setup (03i)
            if cur:
                for f in (MONEY0, MONEY2):
                    f["currency"] = cur
    except Exception as e:  # noqa: BLE001
        print(f"  (note) OPERA not reachable from this server ({e}) - live reports skipped.")
        probe = L.Probe.__new__(L.Probe)
        probe.cols = {}
    live_db = live_database() if probe.cols else None
    if live_db is None:
        probe.cols = {}   # nothing live can be built

    rs = reports(probe)
    menu_id = page(MENU, coll, f"One click to every report. {FOOTER}")
    print("Creating reports...")
    todo = [r for r in rs if not (r.missing or not r.cards)]
    done = 0
    for r in rs:
        if r.missing or not r.cards:
            r.missing = r.missing or "Metabase is not connected to OPERA yet (see the note above)"
            continue
        g = sensitivity(r.key)
        build_progress.step(done, len(todo), r.title)          # setup wizard: "report 12 of 76: <title>"
        build_report(r, live_db if r.live else wh, groups[g], menu_id, gparts[g])
        done += 1
    build_progress.step(done, len(todo), "Reports menu and Print reports page")
    try:   # never let the Print reports page stop the menu from being built
        print_id = build_print_page(menu_id)
    except Exception as e:  # noqa: BLE001
        print(f"  (note) Print reports page not built: {e}")
        print_id = None
    build_menu(rs, menu_id, print_id)
    try:
        gates = build_finance_gates((print_url() or f"http://localhost:{os.getenv('PORTAL_PORT', '8095')}/").rstrip("/"))
    except Exception as e:  # noqa: BLE001
        print(f"  (note) Finance controls not built: {e}")
        gates = {}
    for old_coll in (parts_live, coll_live, parts, *reversed(legacy)):    # older folders: remove once empty
        if not items(api("GET", f"/api/collection/{old_coll}/items")):
            api("PUT", f"/api/collection/{old_coll}", {"archived": True}, fail_ok=True)
    for name, old in EXISTING.items():      # pages of reports no longer built
        api("PUT", f"/api/dashboard/{old}", {"archived": True})
    for name, old in CARDS.items():         # tables / charts no longer used
        api("PUT", f"/api/card/{old}", {"archived": True})
    if CARDS:
        print(f"Archived {len(CARDS)} tables / charts no longer used (recoverable from Metabase Trash).")
    url = f"{bd.MB_URL}/dashboard/{menu_id}"
    built = sum(1 for r in rs if r.url)
    print(f"\nDONE - {built} reports built, {len(rs) - built} coming next.\nReports menu: {url}")
    for r in rs:
        if not r.url:
            print(f"  coming next: {r.title} - {r.missing or 'not built'}")
    if live_db:
        print("\nPERMISSIONS - Metabase > Admin settings > Permissions > Collections (full list per group and per report:\n"
              "docs\\roles_and_access.html). Answer 'Yes' for sub-collections on each folder below so its report parts follow:\n"
              f"  {COLL} (the Reports menu)              every group - answer 'No' for sub-collections\n"
              f"  {COLL} / {GENERAL}   leadership, revenue, sales, finance, marketing\n"
              f"  {COLL} / Operations                rooms, housekeeping, engineering, front office\n"
              f"  {COLL} / Front office - guest names front office, reservations, housekeeping, managers\n"
              f"  {COLL} / Finance                   finance and accounting, managers\n"
              f"  {COLL} / Security and systems      FOM, security, IT\n"
              f"  Finance controls                     the three Print portal gates\n"
              f"Groups that open live reports also need 'View data' on the database '{LIVE_DB}' (Permissions > Data).")
    try:
        cfg = BASE_DIR / "config"
        (cfg / "print_page.json").write_text(json.dumps({
            "page": dash, "portal_url": site,
            "frame_origins": sorted({o for o in (mb_origin, mb_origin.lower(), "http://localhost:3000") if o})}, indent=1))
    except OSError:
        pass
    return site


def print_url():
    """The Print portal's own address (http://<server>:8095/), written by build_print_page."""
    try:
        return json.loads((BASE_DIR / "config" / "print_page.json").read_text())["portal_url"].rstrip("/") + "/"
    except (OSError, ValueError, KeyError, AttributeError):
        return None


def relink_print(page_id, url):
    """Point existing 'Print reports' links on every dashboard at the portal itself instead of the in-Metabase page."""
    found = api("GET", "/api/search?models=dashboard", fail_ok=True) or {}
    changed = []
    for it in (found.get("data") if isinstance(found, dict) else found) or []:
        d = api("GET", f"/api/dashboard/{it['id']}", fail_ok=True)
        if not d or d.get("id") == page_id:
            continue
        hit = False
        for c in d.get("dashcards") or []:
            vs = c.get("visualization_settings") or {}
            t = vs.get("text")
            if isinstance(t, str) and f"(/dashboard/{page_id})" in t:
                vs["text"] = t.replace(f"(/dashboard/{page_id})", f"({url})")
                hit = True
        if hit:
            body = {"dashcards": d["dashcards"]}
            if d.get("tabs"):
                body["tabs"] = d["tabs"]
            api("PUT", f"/api/dashboard/{d['id']}", body)
            changed.append(d.get("name"))
    return changed


def build_menu(rs, menu_id, print_id=None):
    order = TAB_ORDER + sorted({x.group for x in rs} - set(TAB_ORDER))
    head = (f"## {APPSET.org_name()} · Reports\n"
            "Click a report to open it. Each report has its own filters at the top; leave them "
            "empty for today / the latest night. **Live from OPERA** reports read OPERA the moment you open them. "
            "Download any table with the arrow at its top right (Excel / CSV). To print any report in full, use "
            "**Print a report** in the Control Panel (same filters, print-ready PDF)."
            + (f"\n\n**[Print reports]({print_url()})** - opens the Print portal (signed in with your Metabase log-in)."
               f" · **[Manual]({print_url()}docs/manual)**"
               if print_id and print_url() else ""))
    texts = [(head, 3)]
    for g in order:
        lines = [f"### {g}"]
        for r in sorted([x for x in rs if x.group == g], key=lambda x: TAB_POS.get(x.key, 99)):
            lines.append(f"- [**{r.title}**]({r.url}) - {r.desc}" if r.url else f"- {r.title} - *coming next ({r.missing})*")
        texts.append(("\n".join(lines), 1 + len(lines)))

    dashcards, row = [], 0
    for i, (md, h) in enumerate(texts, start=1):
        dashcards.append({"id": -i, "card_id": None, "row": row, "col": 0, "size_x": 24, "size_y": h, "series": [],
                          "parameter_mappings": [], "visualization_settings": {"text": md, "virtual_card": {
                              "name": None, "display": "text", "visualization_settings": {}, "dataset_query": {},
                              "archived": False}}})
        row += h
    dashcards.append(text_card(-(len(texts) + 1), row, 1, f"v{VERSION}", 12, 12, **{
        "dashcard.background": False, "text.align_horizontal": "right", "text.align_vertical": "middle"}))
    api("PUT", f"/api/dashboard/{menu_id}", {"dashcards": dashcards, "width": "full"})


FINANCE_COLL = "Finance controls"


def build_finance_gates(site_portal):
    """three small pages in the collection 'Finance controls'. Giving a Metabase group View on one of them lets
    that group do the job in the Print portal: reconcile groups, verify reconciliations, commission accounting."""
    import portal_finance as PF
    coll = collection(FINANCE_COLL)
    existing = {it.get("name"): it["id"] for it in items(api("GET", f"/api/collection/{coll}/items"))
                if it.get("model") == "dashboard"}
    what = {"recon": ("record group reconciliation reviews", "/recon"),
            "verify": ("verify group reconciliation reviews (never their own)", "/recon"),
            "commission": ("add and verify commission rules and lines, and mark commission paid", "/commission")}
    gates = {}
    for key, name in PF.GATES.items():
        dash = existing.get(name) or api("POST", "/api/dashboard", {"name": name, "collection_id": coll,
                                                                     "description": "Access gate for the Print portal"})["id"]
        job, path = what[key]
        md = (f"## {name}\n\nPeople whose Metabase group can open this page may **{job}** in the Print portal.\n\n"
              f"**[Open it in the Print portal]({site_portal}{path})**\n\nSet who: Admin > Permissions > Collections > "
              f"{FINANCE_COLL}. Metabase admins can always do it. Every entry records who and when.")
        api("PUT", f"/api/dashboard/{dash}", {"dashcards": [text_card(-1, 0, 6, md)], "width": "fixed"})
        gates[key] = dash
    print(f"  + Finance controls (Print portal gates): {', '.join(f'{k}=/dashboard/{v}' for k, v in gates.items())}")
    return gates


def main():
    print(f"Connecting to Metabase at {bd.MB_URL}")
    bd.login()
    wh = bd.find_database()
    coll = collection(COLL)
    coll_live = collection(COLL_LIVE, parent=coll)          # older location, emptied below
    parts = collection(PARTS, parent=coll)
    parts_live = collection(PARTS, parent=coll_live)
    groups = {name: collection(name, parent=coll) for name in [GENERAL, *SENSITIVITY]}
    gparts = {name: collection(PARTS, parent=cid) for name, cid in groups.items()}
    legacy = [c for c in (find_collection(n, parent=coll) for n in LEGACY_COLLS) if c]
    legacy += [c for c in (find_collection(PARTS, parent=lc) for lc in list(legacy)) if c]
    archive_previous(coll, coll_live, parts, parts_live, *groups.values(), *gparts.values(), *legacy)

    print("Checking what OPERA lets this account read...")
    try:
        with oracle_connect() as ora:
            probe = L.Probe(ora)
            print(f"  Special Requests filter: {getattr(probe, 'special_codes_note', '') or 'no codes read - type a code'}")
            cur = currency.from_opera(ora, L.S, L.RESORT)   # base currency from OPERA's resort setup (03i)
            if cur:
                for f in (MONEY0, MONEY2):
                    f["currency"] = cur
    except Exception as e:  # noqa: BLE001
        print(f"  (note) OPERA not reachable from this server ({e}) - live reports skipped.")
        probe = L.Probe.__new__(L.Probe)
        probe.cols = {}
    live_db = live_database() if probe.cols else None
    if live_db is None:
        probe.cols = {}   # nothing live can be built

    rs = reports(probe)
    menu_id = page(MENU, coll, f"One click to every report. {FOOTER}")
    print("Creating reports...")
    todo = [r for r in rs if not (r.missing or not r.cards)]
    done = 0
    for r in rs:
        if r.missing or not r.cards:
            r.missing = r.missing or "Metabase is not connected to OPERA yet (see the note above)"
            continue
        g = sensitivity(r.key)
        build_progress.step(done, len(todo), r.title)          # setup wizard: "report 12 of 76: <title>"
        build_report(r, live_db if r.live else wh, groups[g], menu_id, gparts[g])
        done += 1
    build_progress.step(done, len(todo), "Reports menu and Print reports page")
    try:   # never let the Print reports page stop the menu from being built
        print_id = build_print_page(menu_id)
    except Exception as e:  # noqa: BLE001
        print(f"  (note) Print reports page not built: {e}")
        print_id = None
    build_menu(rs, menu_id, print_id)
    try:
        gates = build_finance_gates((print_url() or f"http://localhost:{os.getenv('PORTAL_PORT', '8095')}/").rstrip("/"))
    except Exception as e:  # noqa: BLE001
        print(f"  (note) Finance controls not built: {e}")
        gates = {}
    for old_coll in (parts_live, coll_live, parts, *reversed(legacy)):    # older folders: remove once empty
        if not items(api("GET", f"/api/collection/{old_coll}/items")):
            api("PUT", f"/api/collection/{old_coll}", {"archived": True}, fail_ok=True)
    for name, old in EXISTING.items():      # pages of reports no longer built
        api("PUT", f"/api/dashboard/{old}", {"archived": True})
    for name, old in CARDS.items():         # tables / charts no longer used
        api("PUT", f"/api/card/{old}", {"archived": True})
    if CARDS:
        print(f"Archived {len(CARDS)} tables / charts no longer used (recoverable from Metabase Trash).")
    url = f"{bd.MB_URL}/dashboard/{menu_id}"
    built = sum(1 for r in rs if r.url)
    print(f"\nDONE - {built} reports built, {len(rs) - built} coming next.\nReports menu: {url}")
    for r in rs:
        if not r.url:
            print(f"  coming next: {r.title} - {r.missing or 'not built'}")
    if live_db:
        print("\nPERMISSIONS - Metabase > Admin settings > Permissions > Collections. Reports are grouped by who may see them:\n"
              f"  {COLL} (the Reports menu)            everyone - answer 'No' when asked about sub-collections\n"
              f"  {COLL} / {GENERAL}                    everyone\n"
              f"  {COLL} / Front office - guest names   Front Office, Managers\n"
              f"  {COLL} / Finance                      Finance, Managers\n"
              f"  {COLL} / Security and systems         FOM, Security, IT\n"
              f"  Finance controls                       the three Print portal gates\n"
              f"Groups that open live reports also need 'View data' on the database '{LIVE_DB}' (Permissions > Data).")
    try:
        cfg = BASE_DIR / "config"
        cfg.mkdir(parents=True, exist_ok=True)
        (cfg / "reports_url.txt").write_text(url + "\n")
        # for the Print portal: a staff member may print a report if Metabase lets them open its page
        (cfg / APPSET.access_file_name()).write_text(json.dumps(
            {"menu": menu_id, "reports": {r.key: int(r.url.rsplit("/", 1)[1]) for r in rs if r.url},
             "missing": {r.key: f"{r.title}: {r.missing or 'not built'}" for r in rs if not r.url},   # v9.2: shown to admins
             "built_by": VERSION, "gates": gates}, indent=1))
    except OSError:
        pass


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(1)
