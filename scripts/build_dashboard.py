"""Build the executive dashboard in Metabase (executive edition).

Tabs: Summary | Occupancy | Revenue | Forecast & Pace | Guests & Markets | Operations |
      Forecast Accuracy | Glossary
Plain-English titles, an (i) description on every chart, a glossary, compact tiles, a date-range
filter for the weekly and daily views, each property's own fiscal year (setup step 6) and paid occupancy throughout.

Re-running archives the previous build (recoverable from Metabase Trash) and creates a fresh one.

    python build_dashboard.py
Asks for your Metabase admin e-mail and password (typed locally, not stored).
Optional .env: MB_URL, MB_DATABASE_NAME, MB_API_KEY, CURRENCY_SYMBOL (default "$").
"""
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid
from datetime import date, timedelta
from pathlib import Path

import build_progress

from version import FOOTER, VERSION
from currency import code as currency_code, money

try:
    from dotenv import load_dotenv
    load_dotenv(os.getenv("OPERA_ENV", r"C:\OperaAnalytics\config\.env"))
except ImportError:
    pass

MB_URL = os.getenv("MB_URL", "http://localhost:3000").rstrip("/")
DB_NAME = os.getenv("MB_DATABASE_NAME", "OPERA Analytics")
CUR = os.getenv("CURRENCY_SYMBOL", "$")
import settings as APPSET  # v9
COLLECTION = APPSET.analytics_collection()
DASHBOARD = APPSET.executive_dashboard()
_FYM = APPSET.fiscal_start_month()
FY_TEXT = ("Fiscal year = calendar year." if _FYM == 1 else
           f"Fiscal year = {__import__('calendar').month_name[_FYM]}-{__import__('calendar').month_name[(_FYM + 10) % 12 + 1]}.")
PREFIX = f"{APPSET.build_target() or APPSET.default_code()} | "   # v9: card names per property build
HEADERS = {"Content-Type": "application/json"}

TY, LY, LY2, BUD, GOOD, WARN, BAND = "#2F6FB3", "#A7B4C2", "#D6DCE3", "#F2A86F", "#5FA35A", "#E06C6C", "#BBD3EC"
PCT = {"suffix": "%", "decimals": 1}
PCT2 = {"suffix": "%", "decimals": 2}   # occupancy on the Occupancy tab: 2 decimals, as the hotel's own sheets
PCT2 = {"suffix": "%", "decimals": 2}
MONEY0 = money(0)    # currency code in the table heading, e.g. "Room revenue (USD)"
MONEY2 = money(2)
INT = {"decimals": 0}
LAST = "(SELECT MAX(business_date) FROM hotel.daily_actuals)"

# Date-range filter (dashboard-wide); optional - charts fall back to sensible defaults
P_FROM, P_TO = "p_from", "p_to"
DATE_TAGS = [("date_from", "From", P_FROM), ("date_to", "To", P_TO)]


# Click-throughs: clicking a figure opens the report behind it (ids written by build_reports.py)
def _report_ids():
    try:
        f = Path(os.getenv("OPERA_BASE", r"C:\OperaAnalytics")) / "config" / APPSET.access_file_name()
        return json.loads(f.read_text()).get("reports", {})
    except (OSError, ValueError):
        return {}


REPORT_IDS = _report_ids()
REPORT_TITLES = {"managers": "Managers Report", "statmatrix": "Statistics Matrix", "msource": "Paid Occupancy by Source",
                 "mregion": "Paid Room Nights by Region", "histfc": "History and Forecast", "stays": "Stays by Source",
                 "fcchanges": "Forecast Changes", "dowocc": "Occupancy by Day of Week"}


# Years in table headers (built from the last closed night; refreshed automatically on 2 Jan and 2 Jun)
def year_labels(today=None):
    last = (today or date.today()) - timedelta(days=1)
    y, fy = last.year, APPSET.fy_year(last)
    f = lambda a: f"{a}/{(a + 1) % 100:02d}"  # noqa: E731
    return {"MTD": (str(y), str(y - 1), str(y - 2)), "FYTD": (f(fy), f(fy - 1), f(fy - 2))}


YL = year_labels()
LABELS_KEY = f"{YL['MTD'][0]} {YL['FYTD'][0]}"


def fit_widths(sql, minimum=80):
    """Column widths so every header shows in full (Metabase does not wrap headers)."""
    heads = re.findall(r'AS "([^"]+)"', sql.split("FROM reporting")[0])
    w = [max(minimum, int(len(h) * 7.4) + 30) for h in heads]
    if len(w) > 1 and heads[0] == "Rank":    # rank, then the name column
        w[0], w[1] = 60, max(w[1], 240)
    elif w:
        w[0] = max(w[0], 240)                # names / measures need room
    return w


def link(key, **mapping):
    """Metabase click behaviour: open report <key>; mapping = target filter -> column of the clicked row."""
    rid = REPORT_IDS.get(key)
    if not rid:
        return None
    return {"type": "link", "linkType": "dashboard", "targetId": rid, "parameterMapping": {
        p: {"id": p, "source": {"type": "column", "id": c, "name": c}, "target": {"type": "parameter", "id": p}}
        for p, c in mapping.items()}}


def _night(key, col):
    return (key, {"date_from": col, "date_to": col})


M, F = YL["MTD"], YL["FYTD"]
EXTRA_CLICKS = {
    # charts: (report, {report filter: column})
    "Room revenue by month - this year vs last year vs budget": ("mregion", {"report_date": "month"}),
    "Average rate per paid room by month vs last year": ("mroomtype", {"report_date": "month"}),
    "Revenue per available room and per guest night, by month": ("mroomtype", {"report_date": "month"}),
    "Next 14 nights - on the books, forecast and likely range": _night("pace", "stay_date"),
    "Next 90 nights - forecast vs on the books vs last year": _night("pace", "stay_date"),
    "Guests in house - next 30 nights (for F&B and staffing)": _night("pace", "stay_date"),
    "Out-of-order rooms by night - last 60 and next 30 nights": ("maintenance", {"date_from": "night"}),
    "Next 14 days - arrivals, departures and rooms in house": ("arrivals", {"report_date": "day"}),
    "Guest loyalty - how many times guests have come back": ("guestloyalty", {"band": "loyalty_band"}),
    # tables: {column: (report, {report filter: column})}
    "Scorecard - month & fiscal year to date (Financial Short Form, OPERA lines)": {
        f"Month - This year {M[0]}": ("statmatrix", {}), f"Month - Last year {M[1]}": ("managers", {}),
        f"Year to date - This year {F[0]}": ("msource", {}), f"Year to date - Last year {F[1]}": ("managers", {})},
    "Room types by night - next 60 nights": {c: _night("pace", "Night") for c in ("Booked", "Rooms left")},
    "Rooms out of order / out of service now": {c: ("maintenance", {}) for c in ("Room", "Days so far")},
    "Last 30 nights - arrivals, departures and exceptions": {
        "Rooms occupied": ("managers", {"report_date": "Night"}), "Arrivals": ("arrivals", {"report_date": "Night"}),
        "Departures": ("departures", {"report_date": "Night"}), "No-shows": ("managers", {"report_date": "Night"}),
        "Cancellations": ("managers", {"report_date": "Night"}), "Guests in house": ("managers", {"report_date": "Night"})},
    "Production by travel agent - fiscal year to date vs last year": {
        c: ("msource", {}) for c in ("Paid room nights", "Room revenue")},
    "Production by travel agent - month to date vs last year": {
        c: ("stays", {}) for c in ("Paid room nights", "Room revenue")},
}
REPORT_TITLES.update({"specialstats": "Specials Statistics", "specials": "Special Requests",
                      "mroomtype": "Room Category Performance", "pace": "Booking Pace", "maintenance": "Out of Order report",
                      "arrivals": "Arrivals list", "departures": "Departures list",
                      "guestloyalty": "Guest Loyalty Explorer"})


SC_MONEY = "5, 6, 7, 8, 9, 10, 12"     # v_scorecard money rows (room revenue, rates, RevPAR, revenue per guest night)


def sc_cols(yl):
    """Scorecard columns with the year in the heading; the view's '$' is dropped (currency is in the row label)."""
    spec = [("Month - Budget", "Month - Budget", yl['MTD'][0]), ("Month - This year", "Month - This year", yl['MTD'][0]),
            ("Month - Last year", "Month - Last year", yl['MTD'][1]), ("Month - 2 years ago", "Month - 2 years ago", yl['MTD'][2]),
            ("FYTD - Budget", "Year to date - Budget", yl['FYTD'][0]), ("FYTD - This year", "Year to date - This year", yl['FYTD'][0]),
            ("FYTD - Last year", "Year to date - Last year", yl['FYTD'][1]),
            ("FYTD - 2 years ago", "Year to date - 2 years ago", yl['FYTD'][2])]
    return ",\n       ".join(f'REPLACE("{src}", \'$\', \'\') AS "{dst} {y}"' for src, dst, y in spec)


def click_note(click, key):
    return f" Click it to open the {REPORT_TITLES.get(key, 'detail')} behind it." if click else ""


# ----------------------------------------------------------------- API
def api(method, path, body=None, fail_ok=False):
    req = urllib.request.Request(MB_URL + path, method=method, headers=HEADERS,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        msg = f"Metabase API error on {method} {path}: HTTP {e.code}\n{e.read().decode()[:1500]}"
        if fail_ok:
            print("  (note) " + msg.splitlines()[0])
            return None
        sys.exit("\n" + msg)
    except urllib.error.URLError as e:
        sys.exit(f"\nCannot reach Metabase at {MB_URL} ({e.reason}). Is it running?")


def items(resp):
    return resp.get("data", resp) if isinstance(resp, dict) else resp


def login():
    if __import__("common").setting("MB_API_KEY"):
        HEADERS["X-API-Key"] = __import__("common").setting("MB_API_KEY")
        return
    email = input("Metabase admin e-mail: ").strip()
    pwd = getpass.getpass("Metabase admin password (hidden): ")
    HEADERS["X-Metabase-Session"] = api("POST", "/api/session", {"username": email, "password": pwd})["id"]


def find_database():
    dbs = items(api("GET", "/api/database"))
    want = APPSET.warehouse_db_name(DB_NAME)
    for db in dbs:
        if db["name"].strip().lower() == want.lower():
            return db["id"]
    base = next((d for d in dbs if d["name"].strip().lower() == DB_NAME.lower()), None)
    if want != DB_NAME and base:
        return property_database(base, want)
    sys.exit(f"Database '{want}' not found. Found: {[d['name'] for d in dbs]}. Set MB_DATABASE_NAME in .env.")


def property_database(base, name):
    """v9: a copy of the warehouse connection that sets app.property, so every report on it sees one property
    (row-level security in the warehouse; empty = all properties). Needs the reports account's password
    (REPORTS_DB_PASSWORD, kept in the secure store), because Metabase never returns a stored password."""
    pw = __import__("common").setting("REPORTS_DB_PASSWORD")
    if not pw:
        sys.exit(f"Cannot create the Metabase connection '{name}': the reports account password is not set "
                 "(REPORTS_DB_PASSWORD). Set it in the Control Panel and run the build again.")
    d = api("GET", f"/api/database/{base['id']}")["details"]
    t = APPSET.build_target()
    opts = "" if t == "ALL" else f"options=-c%20app.property%3D{t}"
    body = {"engine": "postgres", "name": name,
            "details": {"host": d.get("host"), "port": d.get("port"), "dbname": d.get("dbname") or d.get("db"),
                        "user": d.get("user"), "password": pw, "ssl": d.get("ssl", False),
                        "additional-options": opts},
            "is_full_sync": False, "is_on_demand": False, "auto_run_queries": True}
    r = api("POST", "/api/database", body)
    print(f"  + Metabase connection '{name}'" + (f" (only property {t})" if opts else " (all properties)"))
    return r["id"]


def get_collection():
    for c in items(api("GET", "/api/collection")):
        if c.get("name") == COLLECTION and not c.get("archived"):
            return c["id"]
    return api("POST", "/api/collection", {"name": COLLECTION, "color": TY, "description": "Built by build_dashboard.py"})["id"]


def archive_previous(coll):
    """Archive the previous charts; returns the existing dashboard's id, which is reused (its link stays the same)."""
    n, keep = 0, None
    for it in items(api("GET", f"/api/collection/{coll}/items")):
        name = it.get("name", "")
        if it.get("model") == "dashboard" and name == DASHBOARD:
            if keep is None:
                keep = it["id"]
            else:
                api("PUT", f"/api/dashboard/{it['id']}", {"archived": True}); n += 1
        elif it.get("model") == "card" and name.startswith(PREFIX):
            api("PUT", f"/api/card/{it['id']}", {"archived": True}); n += 1
    if n:
        print(f"Archived {n} items from the previous build (recoverable from Metabase Trash).")
    return keep


def cols(**fmt_by_col):
    return {json.dumps(["name", c]): f for c, f in fmt_by_col.items()}


# ----------------------------------------------------------------- builder
class Builder:
    def __init__(self, db, coll):
        self.db, self.coll = db, coll
        self.tabs = []
        self._row = self._col = self._row_h = 0

    def tab(self, name, intro=None, h=2):
        self.tabs.append((name, []))
        self._row = self._col = self._row_h = 0
        if intro:
            self.text(intro, 24, h)

    def _place(self, w, h):
        if self._col + w > 24:
            self._row += self._row_h
            self._col = self._row_h = 0
        pos = (self._row, self._col)
        self._col += w
        self._row_h = max(self._row_h, h)
        return pos

    def text(self, md, w=24, h=2, **look):
        row, col = self._place(w, h)
        self.tabs[-1][1].append({
            "card_id": None, "row": row, "col": col, "size_x": w, "size_y": h, "series": [], "parameter_mappings": [],
            "visualization_settings": {"text": md, **look, "virtual_card": {
                "name": None, "display": "text", "visualization_settings": {}, "dataset_query": {}, "archived": False}}})

    def resolve_form(self, w, h):
        """Metabase 'action' form that writes one row to reporting.discrepancy_review.
        Falls back to written instructions if this Metabase cannot do actions."""
        row, col = self._place(w, h)
        fallback = ("### Resolve an item\nThis Metabase did not accept the Resolve form. Use the **Control Panel** on "
                    "the analytics server (Discrepancies - Resolve), or ask the admin to switch on *Model actions* for "
                    "the 'OPERA Analytics' database connection (Admin - Databases) and run build_dashboard.py again.")
        text = {"card_id": None, "row": row, "col": col, "size_x": w, "size_y": h, "series": [], "parameter_mappings": [],
                "visualization_settings": {"text": fallback, "virtual_card": {
                    "name": None, "display": "text", "visualization_settings": {}, "dataset_query": {}, "archived": False}}}
        try:
            api("PUT", f"/api/database/{self.db}", {"settings": {"database-enable-actions": True}}, fail_ok=True)
            model = api("POST", "/api/card", {
                "name": PREFIX + "Discrepancy review log (model)", "type": "model", "display": "table",
                "collection_id": self.coll, "visualization_settings": {},
                "dataset_query": {"database": self.db, "type": "native",
                                  "native": {"query": "SELECT * FROM reporting.discrepancy_review"}}}, fail_ok=True)
            if not model:
                raise RuntimeError("model not created")
            fields = [("issue_key", "Issue key (copy from the list)", True), ("status", "Decision", True),
                      ("note", "Note / explanation", False), ("resolved_by", "Your name", True)]
            sql = """INSERT INTO reporting.discrepancy_review (issue_key, status, note, resolved_by, resolved_at)
SELECT TRIM({{issue_key}}), {{status}},
[[{{note}} --]] NULL
, {{resolved_by}}, now()
WHERE EXISTS (SELECT 1 FROM reporting.discrepancy_items i WHERE i.issue_key = TRIM({{issue_key}}))
ON CONFLICT (issue_key) DO UPDATE SET status = EXCLUDED.status, note = EXCLUDED.note,
  resolved_by = EXCLUDED.resolved_by, resolved_at = now()"""
            tags = {k: {"id": k, "name": k, "display-name": lab, "type": "text", "required": req} for k, lab, req in fields}
            params = [{"id": k, "slug": k, "name": lab, "type": "string/=", "required": req,
                       "target": ["variable", ["template-tag", k]]} for k, lab, req in fields]
            vfields = {k: {"id": k, "name": lab, "title": lab, "order": i, "fieldType": "string", "required": req,
                           "hidden": False, "inputType": "select" if k == "status" else ("text" if k == "note" else "string"),
                           **({"valueOptions": ["Resolved", "Explained - no action", "Open"], "defaultValue": "Resolved"}
                              if k == "status" else {})}
                       for i, (k, lab, req) in enumerate(fields)}
            action = api("POST", "/api/action", {
                "name": "Save discrepancy review", "type": "query", "model_id": model["id"], "database_id": self.db,
                "description": "Marks a discrepancy as resolved / explained, with a note and who did it.",
                "dataset_query": {"database": self.db, "type": "native", "native": {"query": sql, "template-tags": tags}},
                "parameters": params,
                "visualization_settings": {"name": "Save review", "type": "form", "submitButtonLabel": "Save review",
                                           "successMessage": "Saved - the list updates at the next refresh of this page.",
                                           "fields": vfields}}, fail_ok=True)
            if not action:
                raise RuntimeError("action not created")
            self.tabs[-1][1].append({
                "card_id": model["id"], "action_id": action["id"], "row": row, "col": col, "size_x": w, "size_y": h,
                "series": [], "parameter_mappings": [], "_fallback": text,
                "visualization_settings": {"actionDisplayType": "form", "button.label": "Save review",
                                           "virtual_card": {"name": None, "display": "action", "visualization_settings": {},
                                                            "dataset_query": {}, "archived": False}}})
            print("  + Resolve form (Metabase action)")
        except Exception as e:  # noqa: BLE001
            print(f"  (note) Resolve form not available on this Metabase ({e}); instructions shown instead.")
            self.tabs[-1][1].append(text)

    def card(self, title, sql, display, settings, w, h, desc=None, dated=False, click=None, click_cols=()):
        """click: open a report when the card is clicked; click_cols: only these table columns are clickable
        (a tuple, or a dict {column: click} when columns open different reports)."""
        settings = {"card.title": title, **settings}
        dash_vs = {}
        col_clicks = click_cols if isinstance(click_cols, dict) else {c: click for c in click_cols} if click else {}
        col_clicks = {c: k for c, k in col_clicks.items() if k}
        if col_clicks:
            cs = {k: dict(v) for k, v in settings.get("column_settings", {}).items()}
            for c, k in col_clicks.items():
                cs.setdefault(json.dumps(["name", c]), {})["click_behavior"] = k
            settings["column_settings"] = cs
            dash_vs["column_settings"] = cs
        elif click:
            dash_vs["click_behavior"] = click
        native = {"query": sql.strip()}
        if dated:
            native["template-tags"] = {t: {"id": str(uuid.uuid4()), "name": t, "display-name": label, "type": "date"}
                                       for t, label, _ in DATE_TAGS}
        body = {"name": PREFIX + title, "type": "question", "display": display, "collection_id": self.coll,
                "visualization_settings": settings, "description": desc,
                "dataset_query": {"database": self.db, "type": "native", "native": native}}
        cid = api("POST", "/api/card", body)["id"]
        row, col = self._place(w, h)
        mappings = ([{"parameter_id": pid, "card_id": cid, "target": ["variable", ["template-tag", t]]}
                     for t, _, pid in DATE_TAGS] if dated else [])
        self.tabs[-1][1].append({"card_id": cid, "row": row, "col": col, "size_x": w, "size_y": h,
                                 "series": [], "visualization_settings": dash_vs, "parameter_mappings": mappings})
        print(f"  + {title}")
        self.made = getattr(self, "made", 0) + 1
        build_progress.step(self.made, int(os.getenv("OPERA_BUILD_TOTAL_HINT", "0") or 0), title, "chart")
        return cid

    @staticmethod
    def tile_fmt(fmt):
        """Tiles show money with the symbol ($668.75, $18M) like the rest of the row - the currency code belongs in
        table headings only."""
        if fmt and fmt.get("number_style") == "currency":
            fmt = {**fmt, "currency_style": "symbol"}
            fmt.pop("currency_in_header", None)
        return fmt

    def kpi(self, title, sql, metric, ly_metric, fmt, desc, w=4, h=3, label="same day last year", to=None, dated=False):
        click = link(to) if to else None
        fmt = self.tile_fmt(fmt)
        self.card(title, sql, "smartscalar", {
            "scalar.field": metric,
            "scalar.comparisons": [{"id": str(uuid.uuid4()), "type": "anotherColumn", "column": ly_metric, "label": label}],
            "column_settings": cols(**{metric: fmt, ly_metric: fmt})}, w, h, desc + click_note(click, to), dated,
                  click=click)

    def number(self, title, sql, fmt, desc, w=4, h=3, to=None, dated=False):
        click = link(to) if to else None
        fmt = self.tile_fmt(fmt) if fmt else {}
        self.card(title, sql, "scalar", {"column_settings": cols(value=fmt)}, w, h, desc + click_note(click, to),
                  dated, click=click)

    def chart(self, title, sql, display, dims, metrics, series, colfmt, desc, w=12, h=6, extra=None, dated=False,
              to=None, mapping=None):
        if not to and isinstance(EXTRA_CLICKS.get(title), tuple):
            to, mapping = EXTRA_CLICKS[title]
        click = link(to, **(mapping or {})) if to else None
        s = {"graph.dimensions": dims, "graph.metrics": metrics, "graph.x_axis.title_text": "",
             "series_settings": series, "column_settings": cols(**colfmt)}
        s.update(extra or {})
        self.card(title, sql, display, s, w, h, desc + click_note(click, to).replace(" it ", " a point "), dated,
                  click=click)

    def table(self, title, sql, colfmt, desc, w=24, h=6, dated=False, to=None, mapping=None, click_cols=(), fit=False):
        click = link(to, **(mapping or {})) if to else None
        note = (f" Click a figure in {', '.join(repr(c) for c in click_cols)} to open the "
                f"{REPORT_TITLES.get(to, 'detail')} for that row." if click else "")
        extra = EXTRA_CLICKS.get(title)
        if not click and isinstance(extra, dict):
            click_cols = {c: link(k, **m) for c, (k, m) in extra.items()}
            shown = [c for c, v in click_cols.items() if v]
            if shown:
                note = (f" Click a figure in {', '.join(repr(c) for c in shown)} to open the report behind it "
                        f"({', '.join(sorted({REPORT_TITLES.get(extra[c][0], extra[c][0]) for c in shown}))}).")
        settings = {"column_settings": cols(**colfmt), "table.pivot": False}
        if fit:
            settings["table.column_widths"] = fit_widths(sql)
        self.card(title, sql, "table", settings, w, h, desc + note, dated, click=click, click_cols=click_cols)


def ser(title, color, display=None, **kw):
    d = {"title": title, "color": color}
    if display:
        d["display"] = display
    d.update(kw)
    return d


# ----------------------------------------------------------------- dashboard content
def build(b):
    last14 = f"FROM reporting.v_exec_daily WHERE business_date > {LAST} - 14 ORDER BY business_date"

    # ============================== SUMMARY ==============================
    reports_link = ""
    try:   # link to the Reports menu once build_reports.py has run
        u = (Path(os.getenv("OPERA_BASE", r"C:\OperaAnalytics")) / "config" / "reports_url.txt").read_text().strip()
        reports_link = f" · **[Open the Reports menu]({u[u.index('/dashboard/'):]})**"
    except (OSError, ValueError):
        pass
    try:   # the Print reports page (Print portal inside Metabase), once build_reports.py has made it
        pp = json.loads((Path(os.getenv("OPERA_BASE", r"C:\OperaAnalytics")) / "config" / "print_page.json").read_text())
        reports_link += (f" · **[Print reports]({pp['portal_url'].rstrip('/')}/)**"
                         f" · **[Manual]({pp['portal_url'].rstrip('/')}/docs/manual)**")
    except (OSError, ValueError, KeyError, TypeError):
        pass
    b.tab("Summary", f"## {APPSET.org_name()} · Executive Summary\n"
          "Top row: last closed night vs the same weekday last year. "
          "**Paid occupancy** excludes complimentary and house-use rooms. " + FY_TEXT + " "
          "Hover the (i) on any chart for what it means; full definitions are on the Glossary tab." + reports_link)
    b.kpi("Paid occ. - last night", f"SELECT business_date, paid_occ_pct, ly_paid_occ_pct {last14}", "paid_occ_pct", "ly_paid_occ_pct", PCT,
          "Paid occupancy for the last closed night: share of the 280 rooms sold to paying guests (excludes comp and house use), vs the same weekday last year.", to="managers")
    b.kpi("Total occ. - last night", f"SELECT business_date, total_occ_pct, ly_total_occ_pct {last14}", "total_occ_pct", "ly_total_occ_pct", PCT,
          "All occupied rooms incl. comp and house use, as on the OPERA Manager Report.", to="managers")
    b.kpi("ADR - last night", f"SELECT business_date, avg_rate_paid, ly_avg_rate_paid {last14}", "avg_rate_paid",
          "ly_avg_rate_paid", MONEY2, "Room revenue / paid rooms: the average nightly price a paying guest paid (ADR).", to="managers")
    b.kpi("RevPAR - last night", f"SELECT business_date, revpar, ly_revpar {last14}", "revpar", "ly_revpar", MONEY2,
          "RevPAR: room revenue / all 280 rooms. Rises with both occupancy and rate.", to="managers")
    b.kpi("Room revenue - last night", f"SELECT business_date, room_revenue, ly_room_revenue {last14}", "room_revenue",
          "ly_room_revenue", MONEY0, "Room revenue posted for the last closed night.", to="managers")
    b.kpi("Total revenue - last night", f"SELECT business_date, total_revenue, ly_total_revenue {last14}", "total_revenue",
          "ly_total_revenue", MONEY0, "Rooms + F&B + other revenue for the last closed night.", to="managers")
    b.number("Paid occ. - this month",
             "SELECT paid_occ_pct AS value FROM reporting.v_scorecard_num WHERE period = 'MTD' AND yrs = 0", PCT,
             "Paid occupancy for this month so far (1st of the month to last night). Compare with the scorecard below for last year and budget.", to="statmatrix")
    b.number(f"Paid occ. - since {APPSET.fy_since()}",
             "SELECT paid_occ_pct AS value FROM reporting.v_scorecard_num WHERE period = 'FYTD' AND yrs = 0", PCT,
             f"Paid occupancy for the fiscal year so far ({APPSET.fy_since()} to last night).", to="msource")
    b.number(f"Room revenue - since {APPSET.fy_since()}",
             "SELECT room_revenue AS value FROM reporting.v_scorecard_num WHERE period = 'FYTD' AND yrs = 0", MONEY0,
             f"Since {APPSET.fy_since()}.", to="mregion")
    b.number("Paid occ. - month forecast",
             "SELECT forecast_paid_occ_pct AS value FROM reporting.v_forecast_monthly ORDER BY month LIMIT 1", PCT,
             "Actual so far this month plus the forecast for the remaining nights.", to="histfc")
    b.number("Occ. forecast - next 14 nights",
             "SELECT forecast_pct AS value FROM reporting.v_forecast_horizons WHERE horizon_days = 14", PCT,
             "Total occupancy expected over the next 14 nights (on the books + expected pickup).", to="histfc")
    b.number("Booked revenue - next 90 nights",
             "SELECT on_books_revenue AS value FROM reporting.v_forecast_horizons WHERE horizon_days = 90", MONEY0,
             "Confirmed reservations only; excludes bookings not yet made.")
    b.table("Scorecard - month & fiscal year to date (Financial Short Form, OPERA lines)", f"""
SELECT measure || CASE WHEN ord IN ({SC_MONEY}) THEN ' ({currency_code()})' ELSE '' END AS "Measure",
       {sc_cols(YL)}
FROM reporting.v_scorecard ORDER BY ord""", {},
            "Same layout as the Financial Short Form. Last year = same dates. '2 years ago' helps while last year is distorted "
            "(e.g. Hurricane Melissa, Nov 2025). Budget appears once the budget file is loaded; the current month is pro-rated.",
            24, 9, fit=True)
    b.chart("Paid occupancy - last 30 nights vs last year and 2 years ago", f"""
SELECT business_date, paid_occ_pct, ly_paid_occ_pct, ly2_paid_occ_pct FROM reporting.v_exec_daily
WHERE business_date > {LAST} - 30 ORDER BY business_date""", "line", ["business_date"],
            ["paid_occ_pct", "ly_paid_occ_pct", "ly2_paid_occ_pct"],
            {"paid_occ_pct": ser("This year", TY), "ly_paid_occ_pct": ser("Last year", LY, **{"line.style": "dashed"}),
             "ly2_paid_occ_pct": ser("2 years ago", LY2, **{"line.style": "dotted"})},
            {"paid_occ_pct": PCT, "ly_paid_occ_pct": PCT, "ly2_paid_occ_pct": PCT},
            "Each night compared with the same weekday last year and two years ago.", 12, 6,
            to="managers", mapping={"report_date": "business_date"})
    b.chart("Paid occupancy outlook to fiscal year end", """
SELECT month, forecast_paid_occ_pct, ly_paid_occ_pct, budget_paid_occ_pct FROM reporting.v_forecast_monthly ORDER BY month""",
            "combo", ["month"], ["forecast_paid_occ_pct", "ly_paid_occ_pct", "budget_paid_occ_pct"],
            {"forecast_paid_occ_pct": ser("Forecast (actual + expected)", TY, "bar"),
             "ly_paid_occ_pct": ser("Last year actual", LY, "line"), "budget_paid_occ_pct": ser("Budget", BUD, "line")},
            {"forecast_paid_occ_pct": PCT, "ly_paid_occ_pct": PCT, "budget_paid_occ_pct": PCT, "month": {"date_style": "MMM YYYY"}},
            "Month-by-month paid occupancy: actual so far plus forecast, vs last year and budget.", 12, 6)

    # ============================== OCCUPANCY ==============================
    b.tab("Occupancy", "## Occupancy by week, month and year\nPick a period with **From / To** at the top. The first "
          "row gives **one figure for the whole period** (room nights / rooms available; with no dates: this fiscal year "
          "to date). The charts below default to the last 26 weeks and the next 13; weeks run Sunday-Saturday and "
          "compare with the same week last year. Nights not yet closed show reservations **on the books** (paid share "
          "estimated) and the **forecast** (on the books + expected pickup).")
    # v9.2.1: one figure for the whole period - room nights / rooms available, never an average of percentages.
    # No dates chosen = this fiscal year to date.
    per = f"""WITH s AS (
  SELECT * FROM reporting.v_exec_daily_all
  WHERE business_date >= [[{{{{date_from}}}} --]] hotel.fy_start({LAST})
    AND business_date <= [[{{{{date_to}}}} --]] {LAST}
)"""
    b.number("Paid occupancy - selected period", f"""{per}
SELECT ROUND(100.0 * SUM(paid_rooms) / NULLIF(SUM(rooms_available), 0), 2) AS value FROM s""", PCT2,
             "Paid room nights / rooms available over the whole period (not an average of daily percentages).",
             6, 3, dated=True)
    b.number("Total occupancy - selected period", f"""{per}
SELECT ROUND(100.0 * SUM(occupied_rooms) / NULLIF(SUM(rooms_available), 0), 2) AS value FROM s""", PCT2,
             "All occupied room nights, incl. comp and house use / rooms available over the whole period.", 6, 3, dated=True)
    b.number("Total occupancy incl. forecast - selected period", f"""{per}
SELECT ROUND(100.0 * SUM(forecast_occupied_rooms) / NULLIF(SUM(rooms_available), 0), 2) AS value FROM s""", PCT2,
             "As total occupancy, with the expected pickup added for nights not yet closed (same as total "
             "occupancy when the whole period is closed).", 6, 3, dated=True)
    b.number("Period shown", f"""{per}
SELECT to_char(MIN(business_date), 'DD Mon YYYY') || ' - ' || to_char(MAX(business_date), 'DD Mon YYYY') || ': '
       || COUNT(*) || ' nights, ' || COUNT(*) FILTER (WHERE basis = 'Actual') || ' closed' AS value FROM s""", None,
             "The nights the figures cover, and how many are closed (night audit done).", 6, 3, dated=True)
    b.table("Selected period vs the same dates last year", f"""{per}
SELECT x.m AS "Measure", x.ty AS "This period %", x.ly AS "Same dates last year %", x.ty - x.ly AS "Change (pts)" FROM (
  SELECT 1 AS o, 'Paid occupancy' AS m,
         ROUND(100.0 * SUM(paid_rooms) / NULLIF(SUM(rooms_available), 0), 2) AS ty,
         ROUND(100.0 * SUM(ly_paid_rooms) / NULLIF(SUM(ly_rooms_available), 0), 2) AS ly FROM s
  UNION ALL
  SELECT 2, 'Total occupancy',
         ROUND(100.0 * SUM(occupied_rooms) / NULLIF(SUM(rooms_available), 0), 2),
         ROUND(100.0 * SUM(ly_occupied_rooms) / NULLIF(SUM(ly_rooms_available), 0), 2) FROM s) x
ORDER BY x.o""", {"This period %": PCT2, "Same dates last year %": PCT2, "Change (pts)": {"decimals": 2}},
            "Last year = the same weekdays 52 weeks earlier. Change in percentage points.", 24, 3, dated=True)
    b.table("Occupancy by fiscal year", f"""
SELECT hotel.fy_label(business_date) AS "Fiscal year",
       MIN(business_date) AS "From", MAX(business_date) AS "To",
       CASE WHEN COUNT(*) FILTER (WHERE basis <> 'Actual') = 0 THEN 'Actual'
            WHEN COUNT(*) FILTER (WHERE basis = 'Actual') = 0 THEN 'On the books'
            ELSE 'Actual + on the books' END AS "Basis",
       COUNT(*) AS "Nights",
       ROUND(100.0 * SUM(paid_rooms) / NULLIF(SUM(rooms_available), 0), 2) AS "Paid occupancy %",
       ROUND(100.0 * SUM(occupied_rooms) / NULLIF(SUM(rooms_available), 0), 2) AS "Total occupancy %",
       ROUND(100.0 * SUM(forecast_occupied_rooms) / NULLIF(SUM(rooms_available), 0), 2) AS "Total occupancy incl. forecast %",
       ROUND(SUM(paid_rooms)) AS "Paid room nights", ROUND(SUM(occupied_rooms)) AS "Occupied room nights",
       SUM(rooms_available) AS "Rooms available"
FROM reporting.v_exec_daily_all
GROUP BY 1 ORDER BY 2 DESC""",
            {"Paid occupancy %": PCT2, "Total occupancy %": PCT2, "Total occupancy incl. forecast %": PCT2,
             "Paid room nights": INT, "Occupied room nights": INT, "Rooms available": INT},
            "Each fiscal year as one figure (room nights / rooms available). Past years are actuals; the current year "
            "adds what is on the books for the nights ahead, and the forecast column the expected pickup.", 24, 6)
    wk_where = f"""WHERE week_start >= [[{{{{date_from}}}} --]] ({LAST} - 182)
  AND week_start <= [[{{{{date_to}}}} --]] ({LAST} + 91)
"""
    b.chart("Weekly paid occupancy vs last year", f"""
SELECT week_start, paid_occ_pct, forecast_paid_occ_pct, ly_paid_occ_pct, total_occ_pct FROM reporting.v_exec_weekly_all
{wk_where}ORDER BY week_start""", "combo", ["week_start"],
            ["paid_occ_pct", "forecast_paid_occ_pct", "ly_paid_occ_pct", "total_occ_pct"],
            {"paid_occ_pct": ser("Paid occupancy (actual / on the books)", TY, "bar"),
             "forecast_paid_occ_pct": ser("Forecast paid occupancy", BUD, "line", **{"line.style": "dotted"}),
             "ly_paid_occ_pct": ser("Paid occupancy last year", LY, "line"),
             "total_occ_pct": ser("Total occupancy (incl. comp & house use)", GOOD, "line", **{"line.style": "dashed"})},
            {"paid_occ_pct": PCT2, "forecast_paid_occ_pct": PCT2, "ly_paid_occ_pct": PCT2, "total_occ_pct": PCT2,
             "week_start": {"date_style": "D MMM YYYY"}},
            "Bars: paid occupancy - actual for closed weeks, on the books for weeks ahead. Dotted line: forecast for weeks "
            "ahead. Lines: same week last year, and total occupancy incl. comp/house use.",
            24, 7, dated=True)
    b.table("Weekly detail", f"""
SELECT week_start AS "Week from", week_end AS "To", basis AS "Basis", paid_occ_pct AS "Paid occ %",
       forecast_paid_occ_pct AS "Forecast paid occ %", ly_paid_occ_pct AS "LY paid occ %",
       paid_occ_pts_vs_ly AS "Change (pts)", total_occ_pct AS "Total occ %", forecast_total_occ_pct AS "Forecast total occ %",
       comp_hu_pct AS "Comp & HU %",
       paid_room_nights AS "Paid room nights", room_revenue AS "Room revenue", room_revenue_pct_vs_ly AS "Revenue vs LY %",
       avg_rate_paid AS "Avg rate per paid room", guest_nights AS "Guest nights"
FROM reporting.v_exec_weekly_all
{wk_where}ORDER BY week_start DESC""",
            {"Paid occ %": PCT2, "Forecast paid occ %": PCT2, "Forecast total occ %": PCT2, "LY paid occ %": PCT2,
             "Change (pts)": {"decimals": 1}, "Total occ %": PCT2, "Comp & HU %": PCT2,
             "Room revenue": MONEY0, "Revenue vs LY %": PCT2, "Avg rate per paid room": MONEY2, "Paid room nights": INT},
            "One row per week for the selected period. Basis: Actual (closed nights), On the books (reservations made so "
            "far; paid share estimated from recent weeks) or both. Forecast adds the expected pickup.", 24, 7, dated=True,
            to="statmatrix", mapping={"date_from": "Week from", "date_to": "To"},
            click_cols=("Paid room nights",))
    b.chart("Paid occupancy by fiscal month - this year vs last year vs 2 years ago vs budget", f"""
SELECT g.month,
       CASE WHEN g.month < date_trunc('month', {LAST}) THEN e.paid_occ_pct ELSE f.on_books_paid_occ_pct END AS paid_occ_pct,
       CASE WHEN g.month >= date_trunc('month', {LAST}) THEN f.forecast_paid_occ_pct END AS forecast_paid_occ_pct,
       COALESCE(e.ly_paid_occ_pct, f.ly_paid_occ_pct) AS ly_paid_occ_pct,
       COALESCE(e.ly2_paid_occ_pct, f.ly2_paid_occ_pct) AS ly2_paid_occ_pct,
       COALESCE(e.budget_paid_occ_pct, f.budget_paid_occ_pct) AS budget_paid_occ_pct
FROM generate_series(hotel.fy_start({LAST}) - INTERVAL '12 months', hotel.fy_start({LAST}) + INTERVAL '11 months',
                     INTERVAL '1 month') g0(m)
CROSS JOIN LATERAL (SELECT g0.m::date AS month) g
LEFT JOIN reporting.v_exec_monthly e ON e.month = g.month AND g.month < date_trunc('month', {LAST})
LEFT JOIN reporting.v_forecast_monthly f ON f.month = g.month
WHERE e.month IS NOT NULL OR f.month IS NOT NULL
ORDER BY g.month""", "combo", ["month"],
            ["paid_occ_pct", "forecast_paid_occ_pct", "ly_paid_occ_pct", "ly2_paid_occ_pct", "budget_paid_occ_pct"],
            {"paid_occ_pct": ser("This year (actual / on the books)", TY, "bar"),
             "forecast_paid_occ_pct": ser("Forecast", GOOD, "line", **{"line.style": "dotted"}),
             "ly_paid_occ_pct": ser("Last year", LY, "bar"),
             "ly2_paid_occ_pct": ser("2 years ago", LY2, "bar"), "budget_paid_occ_pct": ser("Budget", BUD, "line")},
            {"paid_occ_pct": PCT2, "forecast_paid_occ_pct": PCT2, "ly_paid_occ_pct": PCT2, "ly2_paid_occ_pct": PCT2,
             "budget_paid_occ_pct": PCT2, "month": {"date_style": "MMM YYYY"}},
            "Last fiscal year and the whole of this one. Closed months are actual; this month and months ahead show "
            "actual nights plus reservations on the books (bar) and the forecast (dotted line).", 24, 7,
            to="mregion", mapping={"report_date": "month"})
    b.table("Best weeks - highest paid occupancy, this and last fiscal year", f"""
SELECT fy_label AS "Fiscal year", rank_in_year AS "Rank", period AS "Week", paid_occ_pct AS "Paid occ %",
       ly_paid_occ_pct AS "Same week LY %", paid_occ_pts_vs_ly AS "Change (pts)", paid_room_nights AS "Paid room nights",
       room_revenue AS "Room revenue", avg_rate_paid AS "Avg rate per paid room"
FROM reporting.v_best_periods WHERE period_type = 'Week'
  AND fy_label IN (hotel.fy_label({LAST}), hotel.fy_label(({LAST} - INTERVAL '1 year')::date))
ORDER BY fy_label DESC, rank_in_year""",
            {"Paid occ %": PCT2, "Same week LY %": PCT2, "Change (pts)": {"decimals": 1}, "Room revenue": MONEY0,
             "Avg rate per paid room": MONEY2, "Paid room nights": INT},
            "Top 10 weeks by paid occupancy in each fiscal year, with the same week the year before.", 12, 8)
    b.table("Best months - highest paid occupancy by fiscal year", """
SELECT fy_label AS "Fiscal year", rank_in_year AS "Rank", period AS "Month", paid_occ_pct AS "Paid occ %",
       ly_paid_occ_pct AS "Same month LY %", paid_occ_pts_vs_ly AS "Change (pts)", room_revenue AS "Room revenue",
       room_revenue_pct_vs_ly AS "Revenue vs LY %"
FROM reporting.v_best_periods WHERE period_type = 'Month' AND rank_in_year <= 3
ORDER BY fy_label DESC, rank_in_year""",
            {"Paid occ %": PCT2, "Same month LY %": PCT2, "Change (pts)": {"decimals": 1}, "Room revenue": MONEY0,
             "Revenue vs LY %": PCT2},
            "Top 3 complete months in every fiscal year on record.", 12, 8)
    b.chart("Daily paid and total occupancy (selected period)", f"""
SELECT business_date, paid_occ_pct, total_occ_pct, forecast_total_occ_pct, ly_paid_occ_pct, ly2_paid_occ_pct
FROM reporting.v_exec_daily_all
WHERE business_date >= [[{{{{date_from}}}} --]] ({LAST} - 60)
  AND business_date <= [[{{{{date_to}}}} --]] ({LAST} + 30)
ORDER BY business_date""", "line", ["business_date"],
            ["paid_occ_pct", "total_occ_pct", "forecast_total_occ_pct", "ly_paid_occ_pct", "ly2_paid_occ_pct"],
            {"paid_occ_pct": ser("Paid occupancy (actual / on the books)", TY),
             "total_occ_pct": ser("Total occupancy (actual / on the books)", GOOD),
             "forecast_total_occ_pct": ser("Forecast total occupancy", BUD, **{"line.style": "dotted"}),
             "ly_paid_occ_pct": ser("Paid occupancy last year", LY, **{"line.style": "dashed"}),
             "ly2_paid_occ_pct": ser("Paid occupancy 2 years ago", LY2, **{"line.style": "dotted"})},
            {"paid_occ_pct": PCT2, "total_occ_pct": PCT2, "forecast_total_occ_pct": PCT2, "ly_paid_occ_pct": PCT2,
             "ly2_paid_occ_pct": PCT2},
            "Night by night for the selected period (default: last 60 nights and the next 30). Nights not yet closed "
            "show reservations on the books; the dotted line adds the expected pickup.", 24, 6, dated=True,
            to="managers", mapping={"report_date": "business_date"})
    b.chart("Occupancy by day of week (selected period) vs same weeks last year", f"""
WITH p AS (SELECT ([[{{{{date_from}}}} --]] ({LAST} - 90)
)::date AS d_from, ([[{{{{date_to}}}} --]] {LAST}
)::date AS d_to),
a AS (
  SELECT EXTRACT(DOW FROM v.business_date)::int AS dw, TRIM(to_char(v.business_date, 'Day')) AS day_name,
         v.paid_occ_pct, v.total_occ_pct, v.ly_paid_occ_pct
  FROM reporting.v_exec_daily_all v CROSS JOIN p
  WHERE v.business_date BETWEEN p.d_from AND p.d_to)
SELECT MAX(day_name) AS day, ROUND(AVG(paid_occ_pct), 1) AS paid_occ_pct, ROUND(AVG(total_occ_pct), 1) AS total_occ_pct,
       ROUND(AVG(ly_paid_occ_pct), 1) AS ly_paid_occ_pct
FROM a GROUP BY dw ORDER BY dw""", "bar", ["day"], ["paid_occ_pct", "total_occ_pct", "ly_paid_occ_pct"],
            {"paid_occ_pct": ser("Paid occupancy", TY), "total_occ_pct": ser("Total occupancy", GOOD),
             "ly_paid_occ_pct": ser("Paid occupancy, same weeks last year", LY)},
            {"paid_occ_pct": PCT2, "ly_paid_occ_pct": PCT2, "total_occ_pct": PCT2},
            "Average for each weekday, Sunday first (default: the last 13 weeks). Closed nights are actual; nights ahead "
            "show reservations on the books, so future dates work too. Full table: report Occupancy by Day of Week.",
            24, 6, dated=True, to="dowocc")

    # ============================== REVENUE ==============================
    b.tab("Revenue", "## Revenue by fiscal year, month and guest\nRoom revenue as posted in OPERA (before travel-agent "
          "commission). Costs and profit will be added from NetSuite in a later phase.")
    b.table(f"Fiscal years compared ({APPSET.fy_span()}) - full year and same period to date", """
SELECT fy_label AS "Fiscal year", CASE WHEN partial_year THEN 'Partial' ELSE 'Full' END AS "Data",
       paid_occ_pct AS "Paid occ % (full year)", paid_occ_pct_to_date AS "Paid occ % (to same date)",
       room_revenue AS "Room revenue (full year)", room_revenue_to_date AS "Room revenue (to same date)",
       total_revenue AS "Total revenue (full year)", avg_rate_paid AS "Avg rate per paid room",
       revpar AS "RevPAR", trevpar AS "TRevPAR", revenue_per_guest_night AS "Revenue per guest night",
       avg_length_of_stay AS "Avg stay (nights)"
FROM reporting.v_fiscal_years ORDER BY fy_start DESC""",
            {"Paid occ % (full year)": PCT, "Paid occ % (to same date)": PCT, "Room revenue (full year)": MONEY0,
             "Room revenue (to same date)": MONEY0, "Total revenue (full year)": MONEY0, "Avg rate per paid room": MONEY2,
             "RevPAR": MONEY2, "TRevPAR": MONEY2, "Revenue per guest night": MONEY2},
            "'To same date' compares every year over the same days as this fiscal year so far - the fair comparison.", 24, 6)
    b.chart("Room revenue by fiscal year - to the same date", """
SELECT fy_label, room_revenue_to_date FROM reporting.v_fiscal_years ORDER BY fy_start""", "bar", ["fy_label"],
            ["room_revenue_to_date"], {"room_revenue_to_date": ser("Room revenue (same days)", TY)},
            {"room_revenue_to_date": MONEY0}, f"Each fiscal year from {APPSET.fy_since()} up to today's date in that year.", 8, 6)
    b.chart("Room revenue by month - this year vs last year vs budget", f"""
SELECT month, room_revenue, ly_room_revenue, budget_room_revenue FROM reporting.v_exec_monthly
WHERE month > date_trunc('month', {LAST}) - INTERVAL '13 months' ORDER BY month""", "combo", ["month"],
            ["room_revenue", "ly_room_revenue", "budget_room_revenue"],
            {"room_revenue": ser("This year", TY, "bar"), "ly_room_revenue": ser("Last year (same days)", LY, "bar"),
             "budget_room_revenue": ser("Budget", BUD, "line")},
            {"room_revenue": MONEY0, "ly_room_revenue": MONEY0, "budget_room_revenue": MONEY0, "month": {"date_style": "MMM YYYY"}},
            "Last 13 months. A month in progress compares the same days last year.", 16, 6)
    b.chart("Average rate per paid room by month vs last year", f"""
SELECT month, avg_rate_paid, ly_avg_rate_paid FROM reporting.v_exec_monthly
WHERE month > date_trunc('month', {LAST}) - INTERVAL '13 months' ORDER BY month""", "line", ["month"],
            ["avg_rate_paid", "ly_avg_rate_paid"],
            {"avg_rate_paid": ser("This year", TY), "ly_avg_rate_paid": ser("Last year", LY, **{"line.style": "dashed"})},
            {"avg_rate_paid": MONEY0, "ly_avg_rate_paid": MONEY0, "month": {"date_style": "MMM YYYY"}},
            "The average nightly price paid by paying guests (ADR).", 12, 6)
    b.chart("Revenue per available room and per guest night, by month", f"""
SELECT month, revpar, trevpar, revenue_per_guest_night FROM reporting.v_exec_monthly
WHERE month > date_trunc('month', {LAST}) - INTERVAL '13 months' ORDER BY month""", "line", ["month"],
            ["revpar", "trevpar", "revenue_per_guest_night"],
            {"revpar": ser("Room revenue per available room", TY), "trevpar": ser("Total revenue per available room", GOOD),
             "revenue_per_guest_night": ser("Total revenue per guest night", BUD)},
            {"revpar": MONEY0, "trevpar": MONEY0, "revenue_per_guest_night": MONEY0, "month": {"date_style": "MMM YYYY"}},
            "Revenue per guest night is the starting point for cost per guest once NetSuite costs are added.", 12, 6)

    # ============================== FORECAST & PACE ==============================
    b.tab("Forecast & Pace", "## Forecast and booking pace\n**On the books** = confirmed reservations now. **Forecast** = on "
          "the books + the bookings that typically still arrive (by weekday and lead time; recent weeks blended with the same "
          "season last year). **Likely range**: 8 in 10 nights land inside it. **STLY** = on the books this time last year.", 3)
    b.table("Monthly outlook to fiscal year end ('Occupancy Forecast @ date')", """
SELECT to_char(month, 'Mon YYYY') AS "Month", forecast_paid_occ_pct AS "Forecast paid occ %",
       forecast_low_pct AS "Likely low %", forecast_high_pct AS "Likely high %", on_books_paid_occ_pct AS "On the books %",
       ly_paid_occ_pct AS "Last year actual %", ly2_paid_occ_pct AS "2 years ago %", budget_paid_occ_pct AS "Budget %",
       forecast_room_revenue AS "Forecast room revenue", budget_room_revenue AS "Budget room revenue"
FROM reporting.v_forecast_monthly ORDER BY month""",
            {"Forecast paid occ %": PCT, "Likely low %": PCT, "Likely high %": PCT, "On the books %": PCT,
             "Last year actual %": PCT, "2 years ago %": PCT, "Budget %": PCT, "Forecast room revenue": MONEY0,
             "Budget room revenue": MONEY0},
            "For the current month: actual so far + forecast. Later months: forecast, which widens further out.", 24, 6)
    b.table("Next 7 / 14 / 30 / 60 / 90 nights", """
SELECT horizon AS "Period", on_books_pct AS "On the books %", forecast_pct AS "Forecast %",
       forecast_low_pct AS "Likely low %", forecast_high_pct AS "Likely high %", stly_on_books_pct AS "On books same time LY %",
       ly_actual_pct AS "Last year actual %", forecast_revenue AS "Forecast room revenue", ly_actual_revenue AS "LY room revenue",
       forecast_adr AS "Forecast avg rate", forecast_revpar AS "Forecast RevPAR"
FROM reporting.v_forecast_horizons ORDER BY horizon_days""",
            {"On the books %": PCT, "Forecast %": PCT, "Likely low %": PCT, "Likely high %": PCT,
             "On books same time LY %": PCT, "Last year actual %": PCT, "Forecast room revenue": MONEY0,
             "LY room revenue": MONEY0, "Forecast avg rate": MONEY2, "Forecast RevPAR": MONEY2},
            "Total occupancy (as OPERA reports it) for each look-ahead period.", 24, 5)
    b.chart("Next 14 nights - on the books, forecast and likely range", """
SELECT stay_date, otb_occupancy_pct, forecast_occupancy_pct, forecast_low_pct, forecast_high_pct, ly_actual_occupancy_pct
FROM reporting.v_forecast_daily WHERE days_ahead < 14 ORDER BY stay_date""", "combo", ["stay_date"],
            ["otb_occupancy_pct", "forecast_occupancy_pct", "forecast_low_pct", "forecast_high_pct", "ly_actual_occupancy_pct"],
            {"otb_occupancy_pct": ser("On the books", TY, "bar"), "forecast_occupancy_pct": ser("Forecast", GOOD, "line"),
             "forecast_low_pct": ser("Likely low", BAND, "line", **{"line.style": "dotted"}),
             "forecast_high_pct": ser("Likely high", BAND, "line", **{"line.style": "dotted"}),
             "ly_actual_occupancy_pct": ser("Last year actual", LY, "line", **{"line.style": "dashed"})},
            {k: PCT for k in ["otb_occupancy_pct", "forecast_occupancy_pct", "forecast_low_pct", "forecast_high_pct",
                              "ly_actual_occupancy_pct"]},
            "Gap between the bar and the green line = bookings still expected.", 12, 7,
            {"graph.y_axis.auto_range": False, "graph.y_axis.min": 0, "graph.y_axis.max": 100})
    b.table("What changed since last week - next 14 nights", """
WITH p AS (SELECT t, (SELECT MAX(snapshot_date) FROM hotel.forecast_snapshot WHERE snapshot_date <= t - 7) AS snap
           FROM (SELECT MAX(today) AS t FROM hotel.v_today) x)
SELECT f.stay_date AS "Night", to_char(f.stay_date, 'Dy') AS "Day", f.otb_rooms AS "On the books",
       f.otb_rooms - s.otb_rooms AS "Pickup in 7 days",
       COALESCE(f.forecast_rooms, f.otb_rooms) AS "Forecast rooms",
       COALESCE(f.forecast_rooms, f.otb_rooms) - COALESCE(s.forecast_rooms, s.otb_rooms) AS "Forecast change",
       ROUND(100.0 * COALESCE(f.forecast_rooms, f.otb_rooms) / NULLIF(f.total_rooms, 0), 1) AS "Forecast occ %"
FROM hotel.forecast_daily f CROSS JOIN p
LEFT JOIN hotel.forecast_snapshot s ON s.resort = f.resort AND s.stay_date = f.stay_date AND s.snapshot_date = p.snap
WHERE f.stay_date BETWEEN p.t AND p.t + 13 ORDER BY f.stay_date""",
            {"Forecast occ %": PCT, "Night": {"date_style": "ddd D MMM"}},
            "Against the forecast saved 7 days ago. Any number of nights and other comparisons: report Forecast Changes.",
            12, 7, to="fcchanges")
    b.chart("Next 90 nights - forecast vs on the books vs last year", """
SELECT stay_date, otb_occupancy_pct, forecast_occupancy_pct, ly_actual_occupancy_pct FROM reporting.v_forecast_daily
WHERE days_ahead < 90 ORDER BY stay_date""", "line", ["stay_date"],
            ["otb_occupancy_pct", "forecast_occupancy_pct", "ly_actual_occupancy_pct"],
            {"otb_occupancy_pct": ser("On the books", TY), "forecast_occupancy_pct": ser("Forecast", GOOD),
             "ly_actual_occupancy_pct": ser("Last year actual", LY, **{"line.style": "dashed"})},
            {"otb_occupancy_pct": PCT, "forecast_occupancy_pct": PCT, "ly_actual_occupancy_pct": PCT},
            "Where the next three months are heading.", 12, 7)
    b.table("Demand alerts - next 90 nights", """
SELECT stay_date AS "Night", weekday AS "Day", alert AS "Suggested action", forecast_pct AS "Forecast %",
       on_books_pct AS "On the books %", stly_pct AS "Same time LY %", ly_actual_pct AS "LY actual %", event AS "Event"
FROM reporting.v_demand_alerts WHERE alert IS NOT NULL ORDER BY stay_date""",
            {"Forecast %": PCT, "On the books %": PCT, "Same time LY %": PCT, "LY actual %": PCT},
            "Nights that are unusually strong or weak against last year: where to push rate or promote.", 24, 6)
    b.chart("12-month pace - on the books now vs same time last year", """
SELECT month, on_books_pct, stly_pct, ly_actual_pct FROM reporting.v_pace_monthly ORDER BY month""", "combo", ["month"],
            ["on_books_pct", "stly_pct", "ly_actual_pct"],
            {"on_books_pct": ser("On the books now", TY, "bar"), "stly_pct": ser("Same time last year", LY, "bar"),
             "ly_actual_pct": ser("Last year final", BUD, "line")},
            {"on_books_pct": PCT, "stly_pct": PCT, "ly_actual_pct": PCT, "month": {"date_style": "MMM YYYY"}},
            "Blue above grey = ahead of last year's pace for that month.", 12, 7)
    b.table("12-month revenue pace", """
SELECT to_char(month, 'Mon YYYY') AS "Month", on_books_rooms AS "Rooms on the books", rooms_vs_stly AS "Rooms vs same time LY",
       on_books_revenue AS "Revenue on the books", stly_revenue AS "Same time LY revenue",
       revenue_pct_vs_stly AS "Revenue vs same time LY %", on_books_adr AS "Avg rate on the books",
       ly_actual_revenue AS "LY final revenue"
FROM reporting.v_pace_monthly ORDER BY month""",
            {"Revenue on the books": MONEY0, "Same time LY revenue": MONEY0, "Revenue vs same time LY %": PCT,
             "Avg rate on the books": MONEY2, "LY final revenue": MONEY0, "Rooms on the books": INT},
            "Revenue already booked for each future month vs what was booked at this point last year.", 12, 7)
    b.chart("Revenue secured - on the books by deposit status (next 6 months)", """
SELECT stay_month, deposit_status, SUM(room_revenue) AS room_revenue FROM reporting.v_otb_security
GROUP BY stay_month, deposit_status ORDER BY stay_month""", "bar", ["stay_month", "deposit_status"], ["room_revenue"], {},
            {"room_revenue": MONEY0, "stay_month": {"date_style": "MMM YYYY"}},
            "How much booked revenue has a deposit received vs expected or none (OPERA guarantee codes).", 12, 7,
            {"stackable.stack_type": "stacked"})
    b.table("Expected cancellations of current bookings", """
SELECT to_char(stay_month, 'Mon YYYY') AS "Stay month", on_books_rooms AS "Rooms on the books",
       expected_cancel_rooms AS "Expected to cancel (rooms)", expected_cancel_pct AS "Expected cancel %",
       expected_cancel_revenue AS "Revenue at risk"
FROM reporting.v_cancellation_forecast ORDER BY stay_month""",
            {"Expected cancel %": PCT, "Revenue at risk": MONEY0, "Rooms on the books": INT},
            "Based on how bookings at the same distance from arrival have cancelled in recent months.", 12, 7)
    b.chart("Pickup - room nights booked in the last 7 days, by stay month", """
SELECT stay_month, rooms_booked_7d, rooms_cancelled_7d, net_rooms_7d FROM reporting.v_pickup_recent ORDER BY stay_month""",
            "combo", ["stay_month"], ["rooms_booked_7d", "rooms_cancelled_7d", "net_rooms_7d"],
            {"rooms_booked_7d": ser("Booked", GOOD, "bar"), "rooms_cancelled_7d": ser("Cancelled", WARN, "bar"),
             "net_rooms_7d": ser("Net pickup", TY, "line")}, {"stay_month": {"date_style": "MMM YYYY"}},
            "This week's booking activity, spread across the months it is for.", 24, 6)

    # ============================== GUESTS & MARKETS ==============================
    b.tab("Guests & Markets", "## Where guests come from\nPaid room nights by region, source, segment and channel, month "
          "and fiscal year to date vs last year (Financial Highlights layout). Repeat guests use OPERA's anonymous profile number.")
    for kind, cond in [("paid", "NOT"), ("comp & house use", "")]:
        b.number(f"Accompanying guest nights - {kind}, month to date", f"""
SELECT COALESCE(SUM(ag.n_ag), 0) AS value
FROM reporting.v_stat_nightly s
JOIN (SELECT parent_resv_id, COUNT(*) AS n_ag FROM reporting.v_resv_profiles
      WHERE name_usage_type = 'AG' AND status NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST') GROUP BY parent_resv_id) ag
  ON ag.parent_resv_id = s.resv_name_id::BIGINT
WHERE COALESCE(s.nights, 0) > 0
  AND s.business_date::date >= date_trunc('month', {LAST})::date AND s.business_date::date <= {LAST}
  AND {cond} (COALESCE(s.complimentary_yn, 'N') = 'Y' OR COALESCE(s.house_use_yn, 'N') = 'Y')""", INT,
                 "OPERA accompanying guests on main reservations staying this month so far (one per guest per night).",
                 12, 3, to="accompany")
    for dim, title in [("Guest region", "Paid room nights by guest region"), ("Booking source", "Paid room nights by booking source")]:
        for per, plabel in [("MTD", "month to date"), ("FYTD", "fiscal year to date")]:
            b.table(f"{title} - {plabel}", f"""
SELECT value AS "{dim}", paid_room_nights AS "Paid room nights", share_pct AS "Share",
       ly_paid_room_nights AS "Paid room nights last year {YL[per][1]}", ly_share_pct AS "Share last year {YL[per][1]}",
       change_room_nights AS "Change in room nights", room_revenue AS "Room revenue", avg_rate_paid AS "Average rate"
FROM reporting.v_mix_paid WHERE dimension = '{dim}' AND period = '{per}' ORDER BY paid_room_nights DESC NULLS LAST""",
                    {"Share": PCT, f"Share last year {YL[per][1]}": PCT, "Room revenue": MONEY0, "Average rate": MONEY2,
                     "Paid room nights": INT, f"Paid room nights last year {YL[per][1]}": INT},
                    "Categories: Hotel Direct, ReservHotel, Groups, Tour Operator by region. Full code list on the Travel Agents tab."
                    if dim == "Booking source" else "Region from the guest's country in OPERA.", 12, 6,
                    to=("stays" if per == "MTD" else "msource") if dim == "Booking source" else "mregion",
                    click_cols=("Paid room nights",), fit=True)
    b.chart("Paid room nights by market segment - fiscal year to date vs last year", """
SELECT value, paid_room_nights, ly_paid_room_nights FROM reporting.v_mix_paid
WHERE dimension = 'Market segment' AND period = 'FYTD' ORDER BY paid_room_nights DESC NULLS LAST LIMIT 12""", "row", ["value"],
            ["paid_room_nights", "ly_paid_room_nights"],
            {"paid_room_nights": ser("This year", TY), "ly_paid_room_nights": ser("Last year", LY)}, {},
            "OPERA market segment codes.", 12, 7)
    b.chart("Group vs individual business - fiscal year to date", """
SELECT value, paid_room_nights FROM reporting.v_mix_paid WHERE dimension = 'Group vs individual' AND period = 'FYTD'""",
            "pie", [], [], {}, {}, "Rooms booked in OPERA blocks count as group business.", 12, 7,
            {"pie.dimension": "value", "pie.metric": "paid_room_nights"})
    b.chart("Repeat guests - share of arrivals who stayed before", """
SELECT arrival_month, repeat_pct, reservations FROM reporting.v_repeat_guests ORDER BY arrival_month""", "combo",
            ["arrival_month"], ["reservations", "repeat_pct"],
            {"reservations": ser("Reservations arriving", LY, "bar"),
             "repeat_pct": ser("Repeat guest %", TY, "line", axis="right")},
            {"repeat_pct": PCT, "arrival_month": {"date_style": "MMM YYYY"}},
            "A repeat guest has at least one earlier checked-out stay on the same OPERA profile (since 2015).", 12, 7)
    b.chart("Guest loyalty - how many times guests have come back", """
SELECT loyalty_band, main_guests, companions FROM reporting.v_guest_loyalty ORDER BY band_order""", "bar",
            ["loyalty_band"], ["main_guests", "companions"],
            {"main_guests": ser("Main guests", TY), "companions": ser("Partners (accompanying guests)", BAND)},
            {"main_guests": INT, "companions": INT},
            "Guests by number of completed visits since 2013. One person with several OPERA profiles counts once "
            "(matched on name and birthday inside OPERA); back-to-back reservations are one visit; complimentary and "
            "house-use stays are left out.", 12, 7, extra={"stackable.stack_type": "stacked"})
    b.chart("Booking window - how far ahead guests book", """
SELECT arrival_month, avg_days_booked_ahead, pct_within_7_days FROM reporting.v_booking_window ORDER BY arrival_month""",
            "combo", ["arrival_month"], ["avg_days_booked_ahead", "pct_within_7_days"],
            {"avg_days_booked_ahead": ser("Avg days booked ahead", TY, "bar"),
             "pct_within_7_days": ser("% booked within 7 days", WARN, "line", axis="right")},
            {"pct_within_7_days": PCT, "arrival_month": {"date_style": "MMM YYYY"}},
            "Longer windows give more time to manage rates; short windows mean late demand.", 12, 7)
    b.chart("Guests in house - next 30 nights (for F&B and staffing)", """
SELECT stay_date, guests_on_books, forecast_guests, ly_guests FROM reporting.v_guest_forecast ORDER BY stay_date""", "combo",
            ["stay_date"], ["guests_on_books", "forecast_guests", "ly_guests"],
            {"guests_on_books": ser("Guests on the books", TY, "bar"), "forecast_guests": ser("Forecast guests", GOOD, "line"),
             "ly_guests": ser("Last year", LY, "line", **{"line.style": "dashed"})}, {},
            "Adults and children expected each night - use for kitchen and staffing plans.", 12, 7)

    # 9.2.24: guest special requests (OPERA special request codes on the reservation; no names)
    b.text("### Guest special requests\nReservations carrying an OPERA special request (anniversary, honeymoon, crib, "
           "late check-out ...). A reservation with two requests counts under each.", 24, 2)
    b.chart("Room nights with a special request - month to date vs same days last year", f"""
WITH t AS (
  SELECT code,
         SUM(rooms) FILTER (WHERE business_date >= date_trunc('month', {LAST})::date AND business_date <= {LAST}) AS ty,
         SUM(rooms) FILTER (WHERE business_date >= (date_trunc('month', {LAST}) - INTERVAL '1 year')::date
                              AND business_date <= ({LAST} - INTERVAL '1 year')::date) AS ly
  FROM reporting.rpt_specials_daily
  WHERE business_date >= (date_trunc('month', {LAST}) - INTERVAL '1 year')::date
  GROUP BY code)
SELECT code, COALESCE(ty, 0) AS ty, COALESCE(ly, 0) AS ly FROM t
WHERE COALESCE(ty, 0) + COALESCE(ly, 0) > 0 ORDER BY ty DESC NULLS LAST, code LIMIT 12""", "row", ["code"], ["ty", "ly"],
            {"ty": ser("This year", TY), "ly": ser("Last year", LY)}, {"ty": INT, "ly": INT},
            "Room nights from the night audit, by OPERA special request code.", 12, 7, to="specialstats")
    b.chart("Special requests on the books - next 30 nights", f"""
SELECT code, SUM(rooms) AS room_nights, SUM(arrival_rooms) AS arrivals
FROM reporting.v_specials_otb
WHERE stay_date > {LAST} AND stay_date <= {LAST} + 30
GROUP BY code ORDER BY 2 DESC, 1 LIMIT 12""", "row", ["code"], ["room_nights", "arrivals"],
            {"room_nights": ser("Room nights", TY), "arrivals": ser("Arriving rooms", BAND)},
            {"room_nights": INT, "arrivals": INT},
            "Confirmed bookings (not cancelled) with each request - for amenities, cribs and set-ups. "
            "The Special Requests report lists the guests by room.", 12, 7, to="specials")
    b.table("Special requests - calendar year to date vs last year", f"""
WITH t AS (
  SELECT code, MAX(description) AS descr,
         SUM(rooms) FILTER (WHERE business_date >= date_trunc('year', {LAST})::date) AS rooms,
         SUM(arr_rooms) FILTER (WHERE business_date >= date_trunc('year', {LAST})::date) AS arr,
         SUM(room_revenue + food_revenue + other_revenue) FILTER (WHERE business_date >= date_trunc('year', {LAST})::date) AS rev,
         SUM(room_revenue) FILTER (WHERE business_date >= date_trunc('year', {LAST})::date) AS rr,
         SUM(rooms) FILTER (WHERE business_date < date_trunc('year', {LAST})::date
                              AND business_date <= ({LAST} - INTERVAL '1 year')::date) AS ly_rooms
  FROM reporting.rpt_specials_daily
  WHERE business_date >= (date_trunc('year', {LAST}) - INTERVAL '1 year')::date AND business_date <= {LAST}
  GROUP BY code)
SELECT code AS "Special request", descr AS "Description", COALESCE(rooms, 0) AS "Room nights",
       COALESCE(ly_rooms, 0) AS "Room nights last year", COALESCE(arr, 0) AS "Arrivals",
       COALESCE(rev, 0) AS "Total revenue", ROUND(rr / NULLIF(rooms, 0), 2) AS "Average room rate"
FROM t WHERE COALESCE(rooms, 0) + COALESCE(ly_rooms, 0) > 0
ORDER BY rooms DESC NULLS LAST, code""",
            {"Room nights": INT, "Room nights last year": INT, "Arrivals": INT, "Total revenue": MONEY0,
             "Average room rate": MONEY2},
            "1 January to the latest business date; last year = the same days a year earlier.", 24, 6,
            to="specialstats", fit=True)

    # ============================== TRAVEL AGENTS & SOURCES ==============================
    b.tab("Travel Agents", "## Travel agents, tour operators and booking sources\nRoom revenue as posted at night audit "
          "(before agent commission). **Account** = the travel agent / tour operator profile on the OPERA booking; "
          "*No travel agent on booking* = guests who booked direct or through ReservHotel without an agent.")
    b.chart("Top 12 travel agents by room revenue - fiscal year to date vs same days last year", """
SELECT account, room_revenue, ly_room_revenue FROM reporting.v_agent_production
WHERE period = 'FYTD' AND account_id IS NOT NULL ORDER BY room_revenue DESC LIMIT 12""", "row", ["account"],
            ["room_revenue", "ly_room_revenue"],
            {"room_revenue": ser("This fiscal year", TY), "ly_room_revenue": ser("Same days last year", LY)},
            {"room_revenue": MONEY0, "ly_room_revenue": MONEY0},
            "Agents ranked by room revenue this fiscal year (to date). Bookings without an agent are left out of this chart.",
            12, 8)
    b.chart("Booking source mix by category - room revenue, fiscal year to date", """
SELECT value, room_revenue FROM reporting.v_mix_paid WHERE dimension = 'Booking source' AND period = 'FYTD'
ORDER BY room_revenue DESC NULLS LAST""", "pie", [], [], {}, {},
            "Hotel Direct = DIRHTL, ReservHotel = DIRCRS, Groups = any booking in a group block, "
            "Tour Operator split by the guest's region (SARTL/SAWHL = South America).", 12, 8,
            {"pie.dimension": "value", "pie.metric": "room_revenue"})
    for per, plabel in [("FYTD", "fiscal year to date"), ("MTD", "month to date")]:
        b.table(f"Production by travel agent - {plabel} vs last year", f"""
SELECT rank_this_year AS "Rank", account AS "Travel agent / account", main_source AS "Main source",
       paid_room_nights AS "Paid room nights", room_revenue AS "Room revenue", avg_rate_paid AS "Average rate",
       share_of_room_revenue_pct AS "Share of room revenue", ly_paid_room_nights AS "Paid room nights last year {YL[per][1]}",
       ly_room_revenue AS "Room revenue last year {YL[per][1]}", change_room_revenue AS "Change in revenue",
       change_pct AS "Change in revenue %"
FROM reporting.v_agent_production WHERE period = '{per}' ORDER BY room_revenue DESC, ly_room_revenue DESC""",
                {"Room revenue": MONEY0, f"Room revenue last year {YL[per][1]}": MONEY0, "Change in revenue": MONEY0,
                 "Average rate": MONEY2, "Share of room revenue": PCT, "Change in revenue %": PCT, "Paid room nights": INT,
                 f"Paid room nights last year {YL[per][1]}": INT},
                "Same days last year for comparison. Avg rate = room revenue / paid room nights (before commission).",
                24 if per == "FYTD" else 12, 8, fit=True)
    b.table("Agent bookings on the books - next 3, 6 and 12 months vs same time last year", """
SELECT account AS "Travel agent / account", next_3m_room_nights AS "Room nights 3 mo", next_3m_revenue AS "Revenue 3 mo",
       next_6m_room_nights AS "Room nights 6 mo", next_6m_revenue AS "Revenue 6 mo",
       next_12m_room_nights AS "Room nights 12 mo", next_12m_revenue AS "Revenue 12 mo",
       stly_12m_revenue AS "Same time LY 12 mo", change_vs_stly AS "+/- vs LY"
FROM reporting.v_agent_otb_summary ORDER BY next_12m_revenue DESC NULLS LAST""",
            {"Revenue 3 mo": MONEY0, "Revenue 6 mo": MONEY0, "Revenue 12 mo": MONEY0, "Same time LY 12 mo": MONEY0,
             "+/- vs LY": MONEY0, "Room nights 3 mo": INT, "Room nights 6 mo": INT, "Room nights 12 mo": INT},
            "Confirmed future bookings per agent, against what the same agent had booked at this point last year. "
            "A big negative = an agent selling less of the coming season than last year.", 12, 8)
    b.chart("Top 8 travel agents - room revenue by month", """
WITH top AS (SELECT account FROM reporting.v_agent_production WHERE period = 'FYTD' AND account_id IS NOT NULL
             ORDER BY room_revenue DESC LIMIT 8)
SELECT m.month, m.account, m.room_revenue FROM reporting.v_agent_monthly m JOIN top USING (account)
WHERE m.month >= date_trunc('month', CURRENT_DATE) - INTERVAL '12 months' ORDER BY m.month""", "bar",
            ["month", "account"], ["room_revenue"], {}, {"month": {"date_style": "MMM YYYY"}, "room_revenue": MONEY0},
            "Monthly room revenue for this fiscal year's top 8 agents (last 13 months).", 24, 7,
            {"stackable.stack_type": "stacked"})
    b.table("Agent bookings on the books by stay month", """
SELECT stay_month_label AS "Stay month", account AS "Travel agent / account", on_books_room_nights AS "Room nights",
       on_books_revenue AS "Revenue", stly_room_nights AS "Same time LY room nights", stly_revenue AS "Same time LY revenue"
FROM reporting.v_agent_otb WHERE on_books_room_nights > 0 OR stly_room_nights > 0
ORDER BY stay_month, on_books_revenue DESC""",
            {"Revenue": MONEY0, "Same time LY revenue": MONEY0}, "Detail behind the summary table, month by month.", 12, 8)
    b.table("OPERA source codes and how they are reported", """SELECT * FROM reporting.v_source_codes""", {},
            "Mapping agreed from OPERA's Source Code template. Change it in hotel.source_category_map; the next refresh applies it.",
            24, 5)

    # ============================== OPERATIONS ==============================
    b.tab("Operations", "## Rooms, housekeeping, arrivals, departures, cancellations and no-shows")
    b.chart("Housekeeping status now", """
SELECT room_status, SUM(rooms) AS rooms FROM reporting.v_room_status_now GROUP BY room_status ORDER BY 2 DESC""",
            "pie", [], [], {}, {}, "Physical rooms by OPERA room status (Clean, Dirty, Inspected, Out of order...). "
            "Updated at every refresh (15 minutes).", 8, 6, {"pie.dimension": "room_status", "pie.metric": "rooms"})
    b.table("Rooms out of order / out of service now", """
SELECT room AS "Room", room_type AS "Type", status AS "Status", reason_code AS "Reason", since AS "Since",
       until AS "Until", days_so_far AS "Days so far"
FROM reporting.v_ooo_now ORDER BY days_so_far DESC""", {"Days so far": INT},
            "From OPERA room repairs. Each of these is a room that cannot be sold.", 16, 6)
    b.chart("Out-of-order rooms by night - last 60 and next 30 nights", f"""
SELECT night, out_of_order_rooms, out_of_service_rooms FROM reporting.v_ooo_daily
WHERE night BETWEEN CURRENT_DATE - 60 AND CURRENT_DATE + 30 ORDER BY night""", "bar", ["night"],
            ["out_of_order_rooms", "out_of_service_rooms"],
            {"out_of_order_rooms": ser("Out of order", WARN), "out_of_service_rooms": ser("Out of service", BUD)},
            {"night": {"date_style": "D MMM"}},
            "Future nights show repairs already scheduled in OPERA.", 24, 5, {"stackable.stack_type": "stacked"})
    b.table("Room types - how close to selling out", """
SELECT room_type AS "Room type", rooms AS "Rooms", pct_sold_next_7 AS "% sold next 7 nights",
       pct_sold_next_30 AS "% sold next 30 nights", nights_95pct_next_30 AS "Nights 95%+ sold (30)",
       fewest_rooms_left_next_7 AS "Fewest rooms left (next 7)", first_sold_out_night AS "First sold-out night",
       nights_oversold_next_60 AS "Nights oversold (60)"
FROM reporting.v_room_type_outlook ORDER BY order_by NULLS LAST, room_type""",
            {"% sold next 7 nights": PCT, "% sold next 30 nights": PCT},
            "Confirmed bookings by room type vs physical rooms less out of order. Use it to time upgrades and rate changes.", 24, 5)
    b.table("Room types by night - next 60 nights", """
SELECT stay_date AS "Night", to_char(stay_date, 'Dy') AS "Day", room_type AS "Room type", available AS "Available",
       out_of_order AS "Out of order", sold AS "Booked", rooms_left AS "Rooms left", pct_sold AS "% sold"
FROM reporting.v_room_type_nights ORDER BY stay_date, order_by NULLS LAST, room_type""", {"% sold": PCT},
            "Negative 'Rooms left' = oversold for that type (also listed on the Discrepancies tab).", 24, 7)
    b.chart("Next 14 days - arrivals, departures and rooms in house", """
SELECT day, arrival_rooms, departure_rooms, in_house_rooms FROM reporting.v_arrivals_departures ORDER BY day""", "combo",
            ["day"], ["arrival_rooms", "departure_rooms", "in_house_rooms"],
            {"arrival_rooms": ser("Arrivals", GOOD, "bar"), "departure_rooms": ser("Departures", BUD, "bar"),
             "in_house_rooms": ser("Rooms in house", TY, "line", axis="right")}, {},
            "From reservations on the books.", 24, 6)
    b.table("Last 30 nights - arrivals, departures and exceptions", """
SELECT business_date AS "Night", weekday AS "Day", rooms_occupied AS "Rooms occupied", arrival_rooms AS "Arrivals",
       departure_rooms AS "Departures", early_departure_rooms AS "Early departures", walkin_rooms AS "Walk-ins",
       no_show_rooms AS "No-shows", cancelled_rooms AS "Cancellations", guest_nights AS "Guests in house"
FROM reporting.v_ops_daily ORDER BY business_date DESC""", {}, "Actuals from night audit (rooms).", 24, 7)
    cx_where = """WHERE stay_month >= date_trunc('month', [[{{date_from}} --]] (CURRENT_DATE - 365)
  )
  AND stay_month <= [[{{date_to}} --]] (CURRENT_DATE + 183)
"""
    b.chart("Lost bookings and no-shows by arrival month", f"""
SELECT stay_month AS arrival_month, lost_by_agent, lost_online, no_show_bookings FROM reporting.v_cancellation_impact
{cx_where}ORDER BY stay_month""", "bar", ["arrival_month"], ["lost_by_agent", "lost_online", "no_show_bookings"],
            {"lost_by_agent": ser("Cancelled by agent (guest phoned / e-mailed)", TY),
             "lost_online": ser("Cancelled online / other", BAND), "no_show_bookings": ser("No-shows", BUD)},
            {"arrival_month": {"date_style": "MMM YYYY"}},
            "Bookings lost, by the month the guests were due to arrive (as OPERA's cancellation report). Agent = "
            "cancellation code RECAP, entered when the guest phones or e-mails; online / other = cancelled through the "
            "booking engine. Duplicates, block cancellations (OXI), placeholder rooms and bookings the guest rebooked "
            "are not counted as lost - see the table. Period: From / To filters at the top (default: the last 12 "
            "months and the next 6).", 24, 6, extra={"stackable.stack_type": "stacked"}, dated=True)
    b.table("Cancellations and no-shows by arrival month", f"""
SELECT to_char(stay_month, 'Mon YYYY') AS "Arrival month", cancelled_reservations AS "Lost bookings",
       lost_by_agent AS "By agent (phone / e-mail)", lost_online AS "Online / other",
       cancelled_room_nights AS "Room nights lost", cancelled_revenue AS "Revenue lost",
       cancelled_within_7_days AS "Cancelled within 7 days", cancelled_8_to_30_days AS "8-30 days out",
       cancelled_over_30_days AS "30+ days out", no_show_bookings AS "No-shows", no_show_room_nights AS "No-show nights",
       no_show_revenue AS "No-show revenue", rebooked AS "Rebooked (not lost)", duplicates AS "Duplicates",
       block_cancelled AS "Block cancelled (OXI)", placeholders AS "Placeholder rooms",
       all_cancelled_in_opera AS "All cancelled in OPERA"
FROM reporting.v_cancellation_impact
{cx_where}ORDER BY stay_month DESC""",
            {"Revenue lost": MONEY0, "No-show revenue": MONEY0},
            "Lost bookings = cancelled bookings less duplicates, block cancellations, placeholder rooms and bookings "
            "rebooked by the same guest within a week of the dates. All cancelled in OPERA = every cancelled booking "
            "(accompanying guests left out), to match OPERA's cancellation report. 7 / 8-30 / 30+ days = how long before "
            "arrival. Revenue = booked room revenue, 0 where OPERA kept no rate.", 24, 6, dated=True)
    b.table("Cancellations by reason", f"""
SELECT to_char(arrival_month, 'Mon YYYY') AS "Arrival month", reason_description AS "Reason (OPERA)",
       reason AS "Code", outcome AS "Counted as", bookings AS "Bookings", room_nights AS "Room nights",
       room_revenue AS "Revenue", avg_days_before_arrival AS "Avg days before arrival"
FROM reporting.v_cancellation_reasons
{cx_where.replace("stay_month", "arrival_month")}ORDER BY arrival_month DESC, bookings DESC""",
            {"Revenue": MONEY0},
            "Every cancelled booking by OPERA's cancellation code. Codes and how they are counted are kept in "
            "hotel.cancel_reason_map.", 24, 7, dated=True)
    b.table("Daily actual vs forecast - this and last month", """
SELECT business_date AS "Night", weekday AS "Day", actual_total_occ_pct AS "Actual occ %", actual_paid_occ_pct AS "Actual paid occ %",
       forecast_7_days_before_pct AS "Forecast 7 days before %", forecast_at_month_start_pct AS "Forecast at month start %",
       diff_vs_7_day_forecast_pts AS "Actual vs 7-day forecast (pts)"
FROM reporting.v_actual_vs_forecast ORDER BY business_date DESC""",
            {"Actual occ %": PCT, "Actual paid occ %": PCT, "Forecast 7 days before %": PCT,
             "Forecast at month start %": PCT, "Actual vs 7-day forecast (pts)": {"decimals": 1}},
            "As in the 'Daily Occ. Actual vs Forecast @ date' report. Fills in as daily forecasts are saved.", 24, 7)
    b.table("Events and holidays", """
SELECT event_name AS "Event", date_from AS "From", date_to AS "To", on_books_pct AS "On the books %",
       forecast_pct AS "Forecast %", stly_pct AS "Same time LY %", notes AS "Notes"
FROM reporting.v_events ORDER BY date_from""", {"On the books %": PCT, "Forecast %": PCT, "Same time LY %": PCT},
            "Jamaica public holidays, the main US holiday weekends and the festive season (added automatically), plus "
            "any events added in the Print portal - Events page. Occupancy figures are the average over the event's "
            "nights. Events also appear in demand alerts.", 24, 5)

    # ============================== FORECAST ACCURACY ==============================
    b.tab("Forecast Accuracy", "## How far can you trust the forecast?\n**Back-test**: the method applied to the last 26 weeks. "
          "**Live**: forecasts saved every day and scored after night audit.")
    b.table("Back-test - average miss by days ahead", """
SELECT days_ahead AS "Days ahead", nights_tested AS "Nights tested", avg_error_rooms AS "Average miss (rooms)",
       avg_error_occ_pts AS "Average miss (occupancy pts)", pct_within_range AS "% of nights inside likely range"
FROM reporting.v_forecast_backtest ORDER BY days_ahead""", {"% of nights inside likely range": {"suffix": "%"}},
            "E.g. 14 days ahead the forecast typically misses by about this many rooms.", 12, 6)
    b.table("Live forecast accuracy", """
SELECT horizon AS "How far ahead", forecasts_checked AS "Nights scored", avg_error_rooms AS "Average miss (rooms)",
       avg_error_occ_pts AS "Average miss (occupancy pts)", avg_revenue_error_pct AS "Average revenue miss %",
       pct_within_range AS "% inside likely range"
FROM reporting.v_forecast_accuracy ORDER BY horizon""",
            {"Average revenue miss %": PCT, "% inside likely range": {"suffix": "%"}}, "Builds up from go-live.", 12, 6)

    # ============================== MANAGER FLASH ==============================
    b.tab("Manager Flash", "## Manager Flash (OPERA Manager Report + Financial Department Codes)\nLatest business date "
          "loaded; pick another with the **To** filter. The PDF for each day is in C:\\OperaAnalytics\\reports\\flash. "
          "MTD / YTD = calendar month and year to date, as OPERA prints them.")
    fl_date = """(SELECT MAX(business_date) FROM reporting.v_flash
  WHERE business_date >= [[{{date_from}} --]] DATE '2000-01-01'
    AND business_date <= [[{{date_to}} --]] CURRENT_DATE
)"""
    b.table("Manager Flash", f"""
SELECT label || CASE WHEN fmt = 'C' THEN ' ({currency_code()})' ELSE '' END AS "Description", day_ty AS "Day", mtd_ty AS "MTD", ytd_ty AS "YTD",
       day_ly AS "Day LY", mtd_ly AS "MTD LY", ytd_ly AS "YTD LY",
       CASE WHEN fmt = 'P' THEN ROUND(mtd_ty - mtd_ly, 1) ELSE ROUND(100.0 * (mtd_ty - mtd_ly) / NULLIF(ABS(mtd_ly), 0), 1) END
         AS "MTD vs LY (% or pts)",
       CASE WHEN fmt = 'P' THEN ROUND(ytd_ty - ytd_ly, 1) ELSE ROUND(100.0 * (ytd_ty - ytd_ly) / NULLIF(ABS(ytd_ly), 0), 1) END
         AS "YTD vs LY (% or pts)",
       section AS "Section", business_date AS "Business date"
FROM reporting.v_flash WHERE business_date = {fl_date}
ORDER BY line_order""",
            {"Day": {"decimals": 2}, "MTD": {"decimals": 2}, "YTD": {"decimals": 2}, "Day LY": {"decimals": 2},
             "MTD LY": {"decimals": 2}, "YTD LY": {"decimals": 2}},
            "The Manager Flash, line for line. Counts show .00; percentages and rates as OPERA prints them. "
            "vs LY: % change for counts and money, points for percentages.", 24, 16, dated=True)
    b.table("Flash check - revenue lines vs OPERA Total Revenue", """
SELECT business_date AS "Business date", day_difference AS "Day", mtd_difference AS "MTD", ytd_difference AS "YTD"
FROM reporting.v_flash_check ORDER BY business_date DESC LIMIT 14""", {},
            "Should be 0.00 every day. Anything else means a revenue code needs assigning (next table).", 12, 5)
    b.table("Live flash vs OPERA report - line check", """
SELECT business_date AS "Date", line AS "Line", result AS "Result", matching AS "Periods matching",
       compared AS "Periods compared", largest_difference AS "Largest difference"
FROM reporting.v_flash_live_summary
WHERE line_order < 900 AND business_date = (SELECT MAX(business_date) FROM reporting.v_flash_live_summary)
ORDER BY CASE result WHEN 'Differs' THEN 1 WHEN 'No live source yet' THEN 2 ELSE 3 END, line_order""", {},
            "For dates where OPERA's own report was also loaded: every line built live from OPERA compared with OPERA's printout.", 24, 7)
    b.table("Revenue codes not yet on a flash line (latest date)", """
SELECT trx_code AS "Code", description AS "Description", day_amount AS "Day", mtd_amount AS "MTD", ytd_amount AS "YTD"
FROM reporting.v_flash_unmapped WHERE business_date = (SELECT MAX(business_date) FROM reporting.v_flash_unmapped)
ORDER BY ABS(ytd_amount) DESC NULLS LAST""", {"Day": MONEY2, "MTD": MONEY2, "YTD": MONEY2},
            "Shown in 'Other revenue (codes not mapped)'. Assign in hotel.flash_revenue_map.", 12, 5)

    # ============================== DISCREPANCIES ==============================
    b.tab("Discrepancies", "## Discrepancies - items to review\n"
          "Checked automatically at every refresh against OPERA data. **To clear an item:** copy its *Issue key* from "
          "the list, paste it in the form, choose a decision, add a note and your name, then **Save review**. "
          "Nothing is changed in OPERA - the decision is kept in the review log below.", 2)
    for sev in ("High", "Medium", "Low"):
        b.number(f"Open items - {sev} priority", f"""
SELECT COUNT(*) AS value FROM reporting.v_discrepancies WHERE status = 'Open' AND severity = '{sev}'""", INT,
                 {"High": "Could mean wrong figures in the reports - review first.",
                  "Medium": "Needs a look this week.", "Low": "Housekeeping - mapping or small amounts."}[sev], 6, 3)
    b.number("Items cleared in the last 30 days", """
SELECT COUNT(*) AS value FROM reporting.discrepancy_review WHERE status <> 'Open' AND resolved_at > now() - INTERVAL '30 days'""",
             INT, "Resolved or explained, from the review log.", 6, 3)
    b.table("Open items", """
SELECT severity AS "Priority", business_date AS "Date", check_name AS "Check", title AS "Issue", detail AS "What to check",
       amount AS "Amount", owner AS "Who", days_old AS "Days old", issue_key AS "Issue key"
FROM reporting.v_discrepancies WHERE status = 'Open'
ORDER BY severity_order, business_date DESC""", {"Amount": MONEY2, "Days old": INT},
            "Highest priority first. Copy the Issue key into the form to clear an item.", 24, 9)
    b.resolve_form(10, 8)
    b.table("Review log - decisions recorded", """
SELECT r.resolved_at AS "When", r.resolved_by AS "By", r.status AS "Decision", COALESCE(i.title, r.issue_key) AS "Issue",
       r.note AS "Note", r.issue_key AS "Issue key"
FROM reporting.discrepancy_review r LEFT JOIN reporting.discrepancy_items i ON i.issue_key = r.issue_key
ORDER BY r.resolved_at DESC LIMIT 200""", {},
            "Every decision with who made it and when. Choose 'Open' in the form to re-open an item.", 14, 8)
    b.table("Checks - open and reviewed by type", """
SELECT check_name AS "Check", severity AS "Priority", open_items AS "Open", reviewed_items AS "Reviewed"
FROM reporting.v_discrepancy_summary ORDER BY severity_order, open_items DESC""", {},
            "Thresholds are in reporting.discrepancy_settings (e.g. adjustments over $1,000 a day).", 24, 5)

    # ============================== GLOSSARY ==============================
    b.tab("Glossary")
    b.table("Glossary - what each measure means", """
SELECT term AS "Term", meaning AS "Meaning" FROM reporting.v_glossary ORDER BY ord""", {},
            "Definitions agreed with management, November 2026.", 24, 12)
    b.text(f"v{VERSION}", 24, 1, **{"dashcard.background": False, "text.align_horizontal": "right"})


# ----------------------------------------------------------------- assemble
def publish(b, keep=None):
    meta = {"name": DASHBOARD, "collection_id": b.coll, "description": f"{APPSET.org_name()} executive analytics (OPERA). {FOOTER}"}
    dash = ({"id": keep} if keep and api("PUT", f"/api/dashboard/{keep}", meta, fail_ok=True) is not None
            else api("POST", "/api/dashboard", meta))
    params = [{"id": P_FROM, "name": "From", "slug": "from", "type": "date/single", "sectionId": "date"},
              {"id": P_TO, "name": "To", "slug": "to", "type": "date/single", "sectionId": "date"}]
    tabs, dashcards, n = [], [], 0
    for t_i, (name, cards) in enumerate(b.tabs, start=1):
        tabs.append({"id": -t_i, "name": name})
        for c in cards:
            n += 1
            c = dict(c)
            c.pop("_fallback", None)
            dashcards.append({"id": -n, "dashboard_tab_id": -t_i, **c})
    body = {"tabs": tabs, "dashcards": dashcards, "parameters": params, "width": "full"}
    ok = api("PUT", f"/api/dashboard/{dash['id']}", body, fail_ok=True) is not None
    if not ok and any("action_id" in d for d in dashcards):
        print("  Retrying with the Resolve form replaced by instructions...")
        fb = {id(c): c["_fallback"] for _, cards in b.tabs for c in cards if "_fallback" in c}
        n = 0
        dashcards = []
        for t_i, (name, cards) in enumerate(b.tabs, start=1):
            for c in cards:
                n += 1
                dashcards.append({"id": -n, "dashboard_tab_id": -t_i, **fb.get(id(c), c)})
        body["dashcards"] = dashcards
        ok = api("PUT", f"/api/dashboard/{dash['id']}", body, fail_ok=True) is not None
    if not ok:
        print("  Retrying without date filters...")
        for d in dashcards:
            d["parameter_mappings"] = []   # (action form, if any, was already replaced above when needed)
        body.pop("parameters")
        if api("PUT", f"/api/dashboard/{dash['id']}", body, fail_ok=True) is None:
            print("  Tabs not accepted - placing all sections on one page.")
            offset, flat, n = 0, [], 0
            for name, cards in b.tabs:
                height = max((c["row"] + c["size_y"] for c in cards), default=0)
                for c in cards:
                    n += 1
                    c = c.get("_fallback", c)
                    flat.append({"id": -n, **c, "row": c["row"] + offset, "parameter_mappings": []})
                offset += height
            api("PUT", f"/api/dashboard/{dash['id']}", {"dashcards": flat})
    return dash["id"]


def main():
    print(f"Connecting to Metabase at {MB_URL}")
    login()
    b = Builder(find_database(), get_collection())
    keep = archive_previous(b.coll)
    if not REPORT_IDS:
        print("  (note) Reports menu not built yet - figures will not be clickable. Run build_reports.py, then this again.")
    print("Creating charts...")
    build(b)
    dash_id = publish(b, keep)
    total = sum(1 for _, cs in b.tabs for c in cs if c["card_id"])
    print(f"\nDONE - {total} charts on {len(b.tabs)} tabs.\nOpen: {MB_URL}/dashboard/{dash_id}")
    try:   # used by the Control Panel's "Open the dashboard" button
        cfg = Path(os.getenv("OPERA_BASE", r"C:\OperaAnalytics")) / "config"
        cfg.mkdir(parents=True, exist_ok=True)
        (cfg / "dashboard_url.txt").write_text(f"{MB_URL}/dashboard/{dash_id}\n")
        (cfg / "dashboard_labels.txt").write_text(LABELS_KEY + "\n")   # run_etl.py rebuilds when the years move on
    except OSError:
        pass


if __name__ == "__main__":
    main()
