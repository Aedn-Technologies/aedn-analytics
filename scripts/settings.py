"""Aedn Analytics - organisation and property settings (no passwords here).

One place for every name, code and per-property rule (organisation, property codes, fiscal year, holidays...).
Read from config/settings.json, which the setup wizard and the Control Panel write. When the file does not exist yet
and the install was upgraded from an earlier version, the old .env values are used (organisation = HOTEL_NAME,
property = OPERA_RESORT), and the fiscal year and holidays follow the server's region (Jamaica: June-May, JM and US
holidays), so nothing changes on screen. A brand-new install starts neutral and is filled in by the setup wizard. A fiscal year already saved is never
overwritten by an upgrade.

The same per-property settings are copied into the warehouse table hotel.properties by sync_settings.py, so the SQL
views (fiscal year, holidays, room count) use the same values.
"""
import json
import os
import re
from pathlib import Path

BASE_DIR = Path(os.getenv("OPERA_BASE", r"C:\OperaAnalytics"))
SETTINGS_FILE = Path(os.getenv("OPERA_SETTINGS", BASE_DIR / "config" / "settings.json"))
try:   # the 8.x fallback values (HOTEL_NAME, OPERA_RESORT) live in config\.env
    from dotenv import load_dotenv
    load_dotenv(Path(os.getenv("OPERA_ENV", BASE_DIR / "config" / ".env")))
except ImportError:
    pass

DEFAULT_PRODUCT = "Aedn Analytics"   # existing installs keep the name saved in their settings
DEFAULT_COLOUR = "#1F3A5F"
CODE_RE = re.compile(r"^[A-Z0-9_]{1,20}$")


# usual fiscal-year start month by the server's region - only a starting value, shown in setup step 6 to confirm
FISCAL_BY_REGION = {"JM": 6, "JAMAICA": 6, "GB": 4, "UNITED KINGDOM": 4, "IN": 4, "INDIA": 4, "AU": 7,
                    "AUSTRALIA": 7, "NZ": 4, "NEW ZEALAND": 4}


def _region():
    """The server's region, e.g. 'JM' (Windows 'en-JM') or 'Jamaica' (locale 'English_Jamaica'); '' if unknown."""
    try:
        import locale
        loc = (locale.getlocale()[0] or "") if os.name == "nt" else (os.getenv("LANG") or "")
        if "_" in loc:
            return loc.split("_", 1)[1].split(".")[0].upper()
        if "-" in loc:
            return loc.split("-", 1)[1].upper()
    except Exception:  # noqa: BLE001
        pass
    return ""


def _upgraded_from_v89():
    """An install that ran 8.x before: its venv folder or its .env with the OPERA connection is there."""
    env = Path(os.getenv("OPERA_ENV", BASE_DIR / "config" / ".env"))
    try:
        return (BASE_DIR / "venv").exists() or (env.exists() and "ORACLE_" in env.read_text(encoding="utf-8",
                                                                                           errors="ignore"))
    except OSError:
        return False


def _defaults():
    """Settings for an install that has no settings.json yet.
    Upgraded from 8.x: the 8.x values (HOTEL_NAME, OPERA_RESORT, the June-May fiscal year, JM/US holidays), so
    nothing changes on screen or in the figures. A brand-new install: neutral values that setup steps 3 and 6 fill in;
    the fiscal year starts from the server's region (June in Jamaica) unless FISCAL_START_MONTH is set."""
    if _upgraded_from_v89() or os.getenv("HOTEL_NAME") or os.getenv("OPERA_RESORT"):
        region = _region()
        org = os.getenv("HOTEL_NAME", "")
        code = (os.getenv("OPERA_RESORT") or "HOTEL").strip().upper()
        fiscal = int(os.getenv("FISCAL_START_MONTH") or FISCAL_BY_REGION.get(region, 1))
        tz = os.getenv("PROPERTY_TIME_ZONE") or ("America/Jamaica" if region == "JM" else "UTC")
        hol = ["JM", "US"] if region == "JM" else []
    else:
        org = os.getenv("HOTEL_NAME", "")
        code = "HOTEL"
        fiscal = int(os.getenv("FISCAL_START_MONTH") or FISCAL_BY_REGION.get(_region(), 1))
        tz = os.getenv("PROPERTY_TIME_ZONE", "UTC")
        hol = []
    return {
        "organisation": org,
        "product": DEFAULT_PRODUCT,
        "logo": "",
        "colour": DEFAULT_COLOUR,
        "default_property": code,
        "properties": [{
            "code": code,
            "name": org or code,
            "fiscal_start_month": fiscal,
            "fiscal_label": "start",
            "currency": os.getenv("CURRENCY", "USD"),
            "time_zone": tz,
            "holiday_countries": hol,
            "history_from": None,
            "active": True,
        }],
    }


def _validate(s):
    props = [p for p in s.get("properties", []) if p.get("active", True)]
    if not props:
        raise SystemExit(f"{SETTINGS_FILE}: no active property - run the setup wizard or the Control Panel")
    for p in props:
        p["code"] = str(p["code"]).strip().upper()
        if not CODE_RE.match(p["code"]):
            raise SystemExit(f"{SETTINGS_FILE}: property code {p['code']!r} is not a valid OPERA resort code")
        m = int(p.get("fiscal_start_month", 1))
        if not 1 <= m <= 12:
            raise SystemExit(f"{SETTINGS_FILE}: fiscal_start_month for {p['code']} must be 1-12")
        p["fiscal_start_month"] = m
        p["fiscal_label"] = p.get("fiscal_label") if p.get("fiscal_label") in ("start", "end") else "start"
        p.setdefault("name", p["code"])
        p.setdefault("currency", "USD")
        p.setdefault("time_zone", "UTC")
        p.setdefault("holiday_countries", [])
    s["properties"] = props
    if s.get("default_property", "").upper() not in {p["code"] for p in props}:
        s["default_property"] = props[0]["code"]
    s.setdefault("product", DEFAULT_PRODUCT)
    s.setdefault("colour", DEFAULT_COLOUR)
    s.setdefault("logo", "")
    s.setdefault("organisation", props[0]["name"])
    return s


def load():
    if SETTINGS_FILE.exists():
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return _validate(json.load(f))
    return _validate(_defaults())


def save(s):
    """Written by the wizard and the Control Panel."""
    s = _validate(s)
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(SETTINGS_FILE)
    global S
    S = s
    return s


S = load()


# ------------------------------------------------------------------ helpers used across the scripts
def org_name():
    return S["organisation"]


def product_name():
    return S["product"]


def properties():
    return list(S["properties"])


def codes():
    return [p["code"] for p in S["properties"]]


def default_code():
    return S["default_property"]


def prop(code=None):
    code = (code or default_code()).upper()
    for p in S["properties"]:
        if p["code"] == code:
            return p
    raise KeyError(f"Property {code} is not set up")


def prop_name(code=None):
    return prop(code)["name"]


def fiscal_start_month(code=None):
    return prop(code)["fiscal_start_month"]


def multi_property():
    return len(S["properties"]) > 1


def file_safe(text):
    """'Example Bay Resort' -> 'Example_Bay_Resort' for file names."""
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_") or "OPERA_Analytics"


# v9: with several properties, the reports and the dashboard are built once per property plus once for all
# properties combined. The build being made is passed in OPERA_BUILD_PROPERTY (a property code or ALL).
def build_target():
    if not multi_property():
        return None
    t = (os.getenv("OPERA_BUILD_PROPERTY") or "ALL").strip().upper()   # run by hand: the all-properties build
    return t if t in codes() else "ALL"


def build_targets():
    """The builds to make: [None] for one property, else every property then ALL."""
    return [None] if not multi_property() else codes() + ["ALL"]


def _suffix():
    t = build_target()
    return "" if t is None else (" - All properties" if t == "ALL" else f" - {prop_name(t)}")


def access_file_name():
    t = build_target()
    return "report_access.json" if t in (None, "ALL") else f"report_access_{t}.json"


def warehouse_db_name(base):
    """Metabase connection for the build: base name, or one connection per property that sets app.property."""
    t = build_target()
    return base if t is None else f"{base} - {'All properties' if t == 'ALL' else t}"


# Metabase names, built from the organisation name. An install upgraded from 8.x gets exactly the old names
# ("<organisation> Reports", "<organisation> - Reports Menu" ...), so existing links and permissions keep working.
def reports_collection():
    return f"{org_name()} Reports{_suffix()}"


def reports_menu():
    return f"{org_name()} - Reports Menu{_suffix()}"


def analytics_collection():
    return f"{org_name()} Analytics{_suffix()}"


def executive_dashboard():
    return f"{org_name()} - Executive Dashboard{_suffix()}"


def fy_start(d, code=None):
    """First day of the fiscal year that contains date d, for a property (default property when none)."""
    m = fiscal_start_month(code)
    return d.replace(year=d.year if d.month >= m else d.year - 1, month=m, day=1)


def fy_year(d, code=None):
    """The year the fiscal year containing d starts in."""
    return fy_start(d, code).year


def fiscal_label_style(code=None):
    """How a fiscal year is named: "start" = by both years, FY2026/27 (default); "end" = by the year it ends, FY2027
    (as in Australia, the US government or many companies). A January year is always FY2026."""
    return prop(code).get("fiscal_label", "start")


def fy_label(d, code=None):
    s = fy_start(d, code)
    if fiscal_start_month(code) == 1:
        return f"FY{s.year}"
    return f"FY{s.year + 1}" if fiscal_label_style(code) == "end" else f"FY{s.year}/{(s.year + 1) % 100:02d}"


def fy_months(code=None, length=3):
    """The 12 month names in fiscal-year order, e.g. ['Apr', ..., 'Mar'] for an April year."""
    import calendar
    m = fiscal_start_month(code)
    names = calendar.month_abbr if length == 3 else calendar.month_name
    return [names[(m - 1 + i) % 12 + 1] for i in range(12)]


def fy_text(code=None):
    """'Fiscal year April-March (FY2026/27)' style description for report notes."""
    import calendar
    m = fiscal_start_month(code)
    if m == 1:
        return "Fiscal year = calendar year"
    return f"Fiscal year {calendar.month_name[m]}-{calendar.month_name[(m + 10) % 12 + 1]}"


def fy_span(code=None):
    """'April-March', or 'January-December' for a calendar year."""
    import calendar
    m = fiscal_start_month(code)
    return f"{calendar.month_name[m]}-{calendar.month_name[(m + 10) % 12 + 1]}"


def fy_since(code=None):
    """'1 April' - the day the fiscal year starts, for labels such as 'since 1 April'."""
    import calendar
    return f"1 {calendar.month_name[fiscal_start_month(code)]}"


def sync_to_db(cur):
    """Copy the properties into the warehouse (hotel.properties) so SQL uses the same fiscal year and names.
    Returns the number of active properties. Properties no longer listed are marked inactive, never deleted."""
    cur.execute("""CREATE TABLE IF NOT EXISTS hotel.properties (
      resort TEXT PRIMARY KEY, display_name TEXT NOT NULL,
      fiscal_start_month INT NOT NULL DEFAULT 1 CHECK (fiscal_start_month BETWEEN 1 AND 12),
      currency TEXT, time_zone TEXT, holiday_countries TEXT[], history_from DATE,
      is_default BOOLEAN NOT NULL DEFAULT FALSE, active BOOLEAN NOT NULL DEFAULT TRUE, updated_at TIMESTAMP DEFAULT now())""")
    cur.execute("ALTER TABLE hotel.properties ADD COLUMN IF NOT EXISTS fiscal_label TEXT NOT NULL DEFAULT 'start'")
    for p in S["properties"]:
        cur.execute("""INSERT INTO hotel.properties (resort, display_name, fiscal_start_month, currency, time_zone,
                         holiday_countries, history_from, is_default, active, updated_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, TRUE, now())
                       ON CONFLICT (resort) DO UPDATE SET display_name = EXCLUDED.display_name,
                         fiscal_start_month = EXCLUDED.fiscal_start_month, currency = EXCLUDED.currency,
                         time_zone = EXCLUDED.time_zone, holiday_countries = EXCLUDED.holiday_countries,
                         history_from = EXCLUDED.history_from, is_default = EXCLUDED.is_default, active = TRUE,
                         updated_at = now()""",
                    (p["code"], p["name"], p["fiscal_start_month"], p.get("currency"), p.get("time_zone"),
                     list(p.get("holiday_countries") or []), p.get("history_from"), p["code"] == default_code()))
        cur.execute("UPDATE hotel.properties SET fiscal_label = %s WHERE resort = %s",
                    (p.get("fiscal_label", "start"), p["code"]))
    cur.execute("UPDATE hotel.properties SET active = FALSE, is_default = FALSE, updated_at = now() "
                "WHERE NOT (resort = ANY(%s))", (codes(),))
    # rooms to sell (occupancy divides by it); kept as typed in 8.x when no value is set here
    for p in S["properties"]:
        if not p.get("total_rooms"):
            continue
        cur.execute("SAVEPOINT rooms")
        try:
            cur.execute("INSERT INTO administration.property_settings (resort, property_name, total_rooms) "
                        "VALUES (%s, %s, %s) ON CONFLICT (resort) DO UPDATE SET total_rooms = EXCLUDED.total_rooms, "
                        "property_name = EXCLUDED.property_name, updated_at = now()",
                        (p["code"], p["name"], int(p["total_rooms"])))
            cur.execute("RELEASE SAVEPOINT rooms")
        except Exception:  # noqa: BLE001 - no right to write it (older database): the wizard writes it as postgres
            cur.execute("ROLLBACK TO SAVEPOINT rooms")
    return len(S["properties"])
