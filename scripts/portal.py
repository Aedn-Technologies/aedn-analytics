"""Aedn Analytics - Print portal.

A small web page on the analytics server where staff print reports from their own browser, without
a Windows login on the server, the scripts, or the database passwords.

  * Staff log in with their own Metabase e-mail and password.
  * They see a Print button only for the reports Metabase lets them open. Who sees what is set in
    Metabase: Admin > Permissions (collections). Metabase admins see everything.
  * The PDF is the same print-ready PDF as the Control Panel's "Print a report".
  * Admin jobs (building menus, loading data, budgets) are NOT in the portal; they stay in the Control Panel.
  * Every print is written to logs\\portal_audit.csv (who, what, filters, when). No guest data is logged.

    python portal.py                 # http://<server>:8095   (port: PORTAL_PORT in .env)
"""
import csv
import html
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import BASE_DIR, get_logger  # noqa: E402
from version import APP, CREDIT, PALE, VERSION  # noqa: E402
import portal_finance as PF  # noqa: E402

log = get_logger("portal")
MB_URL = os.getenv("MB_URL", "http://localhost:3000").rstrip("/")
PORT = int(os.getenv("PORTAL_PORT", "8095"))
import settings as APPSET  # v9: names come from config/settings.json
HOTEL = APPSET.org_name()
LOGO_TAG = ('<img src="/logo" alt="" style="height:34px;margin-right:12px;vertical-align:middle;background:#fff;'
            'padding:2px;border-radius:4px">' if __import__("version").logo_path() else "")
ACCESS_FILE = BASE_DIR / "config" / "report_access.json"
AUDIT_FILE = BASE_DIR / "logs" / "portal_audit.csv"
IDLE_SECONDS, MAX_SECONDS = 30 * 60, 10 * 3600          # log out after 30 min idle, 10 h at most
JOBS = threading.Semaphore(int(os.getenv("PORTAL_PARALLEL_JOBS", "2")))
PY = Path(sys.executable)
if PY.name.lower() == "pythonw.exe" and PY.with_name("python.exe").exists():
    PY = PY.with_name("python.exe")
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
NAVY = "#1F3A5F"

COUNTRY_GROUPS = ("LATAM", "EUROPE", "CARIBBEAN")
PACKS = "Daily packs"
def groups():
    """(section, tab name) in tab order: Daily packs first, then the sections of build_reports.TABS."""
    import build_reports as B
    return [(PACKS, "Daily packs")] + [(name, short) for name, short, _keys in B.TABS]
SHORT = {   # one line per card; the full description shows when you point at the title
    "flash": "Yesterday's flash, or any business date.",
    "grouprecon": "Group blocks: charges, payments, city ledger and balance, with checks.",
    "groupsinhouse": "Groups in house now: rooms, adults, children, guests per group.",
    "integrity": "Night-audit exceptions that can mean lost income.",
    "rateoverrides": "Who changed rates, discounts and fixed rates.",
    "credits": "Credits and vouchers used and issued, by code and month.",
    "cutoff": "Blocks reaching cut-off with rooms not picked up.",
    "payments": "Money received by method and payment code.",
    "pickup": "Booked and cancelled yesterday, by stay month.",
    "outlook": "Fiscal-year projection, momentum, trends, marketing signals.",
    "grouprecon_reviews": "Reconciliation reviews and who verified them.",
    "commission": "Booking-engine commission: confirmed, paid and outstanding by agent.",
    "frontdesk": "Arrivals, in house and departures in one PDF (guest names).",
    "executive": "The monthly executive pack.",
    "arrivals": "Guests arriving on a date, with room, rate and agent.",
    "inhouse": "Everyone in house now.",
    "departures": "Guests leaving on a date.",
    "notes": "Comments, requests, traces and alerts for arrivals and in-house guests.",
    "deposits": "Deposit postings for a period.",
    "coverage": "Deposits held against future arrivals, by month.",
    "araging": "Open account balances by age.",
    "rooms": "Room and housekeeping status now.",
    "maintenance": "Rooms out of order or out of service.",
    "workorders": "Open and completed maintenance work orders.",
    "ooolost": "Revenue lost to out-of-order rooms on full nights.",
    "upgrades": "Nights stayed in a different room type from the one booked.",
    "managers": "Day, month and year to date vs last year.",
    "statmatrix": "Room nights and revenue by market, rate code, room type and country.",
    "market": "Rooms and revenue per market code.",
    "pace": "On the books now vs the same point last year.",
    "histfc": "Closed nights and the forecast, night by night.",
    "overview": "Four management charts on one page.",
    "blocks": "Group blocks: rooms held vs picked up.",
    "stay": "Length of stay, guests per room, repeat guests.",
    "window": "How far ahead each source books.",
    "cancels": "Cancellations and no-shows by agent.",
    "mregion": "Paid room nights by region, month and year to date.",
    "mcountry": "Room nights by country.",
    "msource": "Paid occupancy by source across the fiscal year.",
    "stays": "Every reservation with nights in the month (guest names).",
    "mroomtype": "Each room type: nights, occupancy, revenue.",
    "mupgrades": "Room type upgrades by booking type.",
    "musa": "US guests by state across the fiscal year.",
    "changes": "Who changed what on reservations and folios, and when.",
    "rooming": "Guests in a group block, by room (guest names).",
    "cancellations": "Cancelled reservations: when, why, revenue lost (guest names).",
    "noshows": "Guests who did not arrive (guest names).",
    "repeat": "First visit vs repeat guests, loyalty bands, coming back.",
    "accompany": "Guests sharing the room, paid vs comp, vs last year.",
    "trialbal": "OPERA's trial balance for a business date.",
    "cashier": "Cashier closures and postings by cashier.",
    "flashcheck": "Why the flash revenue lines and OPERA Total Revenue differ, code by code.",
    "taxcollected": "Tax posted by month and code for filing, per bill, checked against the trial balance.",
    "nightaudit": "Did the day close cleanly: status, steps, flagged reservations.",
    "comps": "Comp and house-use stays, by market.",
    "attendants": "Today's rooms by housekeeping section, one sheet per section.",
    "upgradelog": "Room type changes: who, when, which workstation.",
    "birthdays": "Guests with a birthday during their stay (guest names).",
    "toprepeat": "Guests with the most stays (guest names).",
    "directrepeat": "Repeat guests on direct, full-rate stays only (guest names).",
    "accompanylive": "Accompanying guests staying on a date, with the main guest (guest names).",
    "specials": "Reservations with a special request, by room number then request (guest names).",
    "inhouseacct": "Guests in house by company, block or party, with CRS and folio numbers (guest names).",
    "dailyrates": "The rate for each night by rate code and room type (1-3 adults, extras) - pick room types.",
    "guestcomms": "Guests to e-mail: pre-arrival, arriving today, departing tomorrow (guest names and e-mail).",
    "specialcodes": "The property's special request codes and how many arrivals carry each.",
    "specialstats": "Rooms, persons, arrivals and revenue per special request: day, month and year.",
    "netrate": "Rate per paid night: gross, tax, net, package, accommodation, after commission.",
    "useraccounts": "OPERA logins tied to this property: status and use in the last 90 days.",
}

# ----------------------------------------------------------------- what can be printed
class Item:
    """One Print button. gate = the report key whose Metabase page decides who may print it."""

    def __init__(self, key, title, group, desc, script, args, params, gate, timeout=300):
        self.key, self.title, self.group, self.desc = key, title, group, desc
        self.script, self.args, self.params, self.gate, self.timeout = script, args, params, gate, timeout


def load_items():
    import print_report as P                     # same catalogue as the Control Panel
    built = read_access()["reports"]
    out = [
        Item("flash", "Manager Flash", PACKS, "The daily flash. Leave the date empty for the latest night loaded.",
             "flash_report.py", [], [("date", "Business date", "date")], gate="managers"),
        Item("frontdesk", "Front desk lists", PACKS,
             "All three guest lists in one PDF, live from OPERA. Contains guest names.",
             "print_lists.py", ["--list", "all"], [("date", "Date", "date")], gate="arrivals"),
        Item("executive", "Executive Report", PACKS, "The monthly executive pack. Leave the month empty for the "
             "latest closed night.", "executive_report.py", [], [("month", "Month", "month")], gate="overview", timeout=900),
    ]
    for r in P.catalogue().values():
        if r.key in built:
            out.append(Item(r.key, r.title, r.group, r.desc, "print_report.py", ["--report", r.key],
                            [(s, lab, k) for s, lab, k in r.params], gate=r.key))
    return [i for i in out if i.gate in built]


def whats_new_html(keep=4):
    """v9.2.1: the release notes as a page - the newest versions open, older ones folded. Read from
    docs/RELEASE_NOTES.txt, so it always matches what is installed."""
    import re as _re
    try:
        text = (BASE_DIR / "docs" / "RELEASE_NOTES.txt").read_text(encoding="utf-8")
    except OSError:
        return "<p>The release notes are not on this server.</p>"
    versions, cur = [], None
    for line in text.splitlines():
        m = _re.match(r"^(\d+\.\d+\.\d+)\s*(.*)$", line)
        if m:
            cur = {"v": m.group(1), "when": m.group(2).strip(" ()"), "items": []}
            versions.append(cur)
        elif cur is not None:
            t = line.strip()
            if line.lstrip().startswith("* "):
                cur["items"].append(t[2:])
            elif t and cur["items"] and line.startswith("   "):
                cur["items"][-1] += " " + t
    if not versions:
        return "<p>No release notes found.</p>"
    installed = __import__("version").VERSION

    def item(t):
        kind = "Fix" if t.lower().startswith("fix:") else "New" if _re.match(r"(?i)^new\b", t) else "Improved"
        t = _re.sub(r"(?i)^(fix|new):\s*", "", t)
        head, _, rest = t.partition(": ")
        if not rest or len(head) > 70:          # no short name before a colon: the whole text is the description
            head, rest = "", t
        return (f'<li><span class="wn-tag wn-{kind.lower()}">{kind}</span><div>'
                + (f"<b>{html.escape(head)}</b> " if head else "") + f"{html.escape(rest)}</div></li>")

    out = ['<style>.wn{max-width:900px}.wn h1{font-size:24px;margin:10px 0 2px;color:#1F3A5F}'
           '.wn .sub{color:#5C6B7A;margin:0 0 16px}'
           '.wn details{background:#fff;border:1px solid #C9D2DC;border-radius:10px;margin:0 0 14px;padding:0}'
           '.wn summary{list-style:none;cursor:pointer;padding:14px 18px;display:flex;align-items:center;gap:10px}'
           '.wn summary::-webkit-details-marker{display:none}'
           '.wn summary::before{content:"\\25B8";color:#1F3A5F;transition:transform .15s}'
           '.wn details[open] summary::before{transform:rotate(90deg)}'
           '.wn .ver{font-size:18px;font-weight:700;color:#1F3A5F}.wn .when{color:#5C6B7A;font-size:14px}'
           '.wn .pill{font-size:12px;border-radius:999px;padding:2px 10px;font-weight:600}'
           '.wn .now{background:#1F3A5F;color:#fff}.wn .test{background:#FFF3D6;color:#7A5200}'
           '.wn ul{list-style:none;margin:0;padding:0 18px 12px;border-top:1px solid #EEF2F6}'
           '.wn li{display:flex;gap:12px;padding:10px 0;border-bottom:1px solid #EEF2F6;line-height:1.5;font-size:15px}'
           '.wn li:last-child{border-bottom:0}'
           '.wn-tag{flex:0 0 76px;text-align:center;font-size:12px;font-weight:700;border-radius:6px;padding:3px 0;height:fit-content}'
           '.wn-new{background:#E3EDF9;color:#1F4E8C}.wn-improved{background:#E6F4EA;color:#1E6B34}'
           '.wn-fix{background:#FDECEA;color:#9B2C1F}</style>',
           f'<div class="wn"><h1>What\'s new</h1><p class="sub">Installed: version {html.escape(installed)}. '
           'Newest first; click a version to open or close it.</p>']
    for n, v in enumerate(versions):
        pill = ('<span class="pill now">Installed</span>' if v["v"] == installed else "") + \
               ('<span class="pill test">In testing</span>' if "test" in v["when"].lower() else "")
        when = "" if "test" in v["when"].lower() else v["when"]
        out.append(f'<details{" open" if n < keep else ""}><summary><span class="ver">Version {html.escape(v["v"])}'
                   f'</span><span class="when">{html.escape(when)}</span>{pill}</summary>'
                   f'<ul>{"".join(item(i) for i in v["items"])}</ul></details>')
    out.append("</div>")
    return "".join(out)


def read_access():
    try:
        return json.loads(ACCESS_FILE.read_text())
    except (OSError, ValueError):
        return {"menu": None, "reports": {}}


# ----------------------------------------------------------------- Metabase
def mb(method, path, token=None, body=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Metabase-Session"] = token
    req = urllib.request.Request(MB_URL + path, method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, None


def can_open(token, dash_id):
    return mb("GET", f"/api/dashboard/{dash_id}", token)[0] == 200


def allowed_items(sess, items):
    built = read_access()["reports"]
    if sess["superuser"]:
        return items
    gates = {i.gate for i in items}
    with ThreadPoolExecutor(8) as ex:
        ok = dict(zip(gates, ex.map(lambda g: can_open(sess["token"], built[g]), gates)))
    return [i for i in items if ok.get(i.gate)]


# ----------------------------------------------------------------- sessions
SESSIONS, LOCK = {}, threading.Lock()
FAILS = {}                                       # ip -> [times of failed logins]


def new_session(token, user, sso=False):
    """sso=True: signed in with the browser's existing Metabase log-in (same server name), not the portal form."""
    sid = secrets.token_urlsafe(32)
    now = time.time()
    with LOCK:
        SESSIONS[sid] = {"token": token, "email": user.get("email", ""), "name": user.get("common_name") or
                         user.get("first_name") or user.get("email", ""), "superuser": bool(user.get("is_superuser")),
                         "csrf": secrets.token_urlsafe(24), "start": now, "seen": now, "items": None, "sso": sso,
                         "perms": None}
    return sid


def frame_ancestors():
    """Metabase addresses allowed to show the portal inside a Metabase page (written by build_reports.py)."""
    origins = {"'self'"}
    try:
        cfg = json.loads((BASE_DIR / "config" / "print_page.json").read_text())
        origins |= {o for o in cfg.get("frame_origins", []) if re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d+)?", o)}
    except (OSError, ValueError):
        pass
    return " ".join(sorted(origins))


def get_session(sid):
    now = time.time()
    with LOCK:
        s = SESSIONS.get(sid or "")
        if not s:
            return None
        if now - s["seen"] > IDLE_SECONDS or now - s["start"] > MAX_SECONDS:
            SESSIONS.pop(sid, None)
            return None
        s["seen"] = now
        return s


def too_many_fails(ip):
    now = time.time()
    FAILS[ip] = [t for t in FAILS.get(ip, []) if now - t < 900]
    return len(FAILS[ip]) >= 10


# ----------------------------------------------------------------- printing
def clean_value(kind, raw):
    raw = (raw or "").strip()
    if not raw:
        return None
    if kind == "date":
        if re.fullmatch(r"\d{4}-\d{2}", raw):          # month picker
            raw += "-01"
        return date.fromisoformat(raw).isoformat()
    if kind == "month":
        if not re.fullmatch(r"\d{4}-\d{2}", raw):
            raise ValueError("month must look like 2026-10")
        return raw
    if not re.fullmatch(r"[A-Za-z0-9_ ./-]{1,20}", raw):
        raise ValueError("only letters, numbers, space, . / - _")
    return raw.upper()


def run_print(item, values):
    cmd = [str(PY), str(HERE / item.script), *item.args]
    for slug, v in values.items():
        if v:
            cmd += [f"--{slug}", v]
    res = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=item.timeout,
                         creationflags=NO_WINDOW)
    found = re.findall(r"(?:Saved|written:)\s+(.+?\.pdf)\s*$", res.stdout or "", re.M)
    if res.returncode == 0 and found and Path(found[-1]).exists():
        return Path(found[-1]), None
    log.warning("portal print %s failed (%s): %s %s", item.key, res.returncode, res.stdout[-2000:], res.stderr[-2000:])
    # the error is on stderr (its last line); stdout only carries progress notes
    lines = [x for x in (res.stderr or "").splitlines() if x.strip()] or \
            [x for x in (res.stdout or "").splitlines() if x.strip()]
    return None, lines[-1][:300] if lines else "The report did not produce a PDF."


def audit(sess, item, values, result, seconds):
    try:
        AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)
        new = not AUDIT_FILE.exists()
        with AUDIT_FILE.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "user", "report", "filters", "result", "seconds"])
            w.writerow([f"{datetime.now():%Y-%m-%d %H:%M:%S}", sess["email"], item.title,
                        json.dumps({k: v for k, v in values.items() if v}), result, f"{seconds:.0f}"])
    except OSError as e:
        log.warning("audit write failed: %s", e)


# ----------------------------------------------------------------- print sets
SETS_FILE = BASE_DIR / "config" / "print_sets.json"     # kept on the server; never in an update zip
SETS_LOCK = threading.Lock()
MAX_SETS, MAX_SET_ITEMS = 40, 15


def read_sets():
    try:
        d = json.loads(SETS_FILE.read_text(encoding="utf-8"))
        return d.get("sets", []) if isinstance(d, dict) else []
    except (OSError, ValueError):
        return []


def write_sets(sets):
    SETS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"sets": sets}, indent=1), encoding="utf-8")
    os.replace(tmp, SETS_FILE)


def set_visible(sess, st):
    return st.get("owner") == sess["email"] or st.get("shared") or sess["superuser"]


def set_editable(sess, st):
    return st.get("owner") == sess["email"] or sess["superuser"]


def clean_set_name(raw):
    name = re.sub(r"[^A-Za-z0-9 ()&.,/'-]", "", (raw or "").strip())[:40].strip()
    if not name:
        raise ValueError("give the set a name (letters, numbers, spaces)")
    return name


def filters_label(item, values):
    lab = {slug: label for slug, label, _k in item.params}
    shown = [f"{lab.get(k, k)}: {v}" for k, v in values.items() if v]
    return "; ".join(shown) or "default filters (today / latest night)"


def set_cover(title, who, lines, problems):
    """A contents page for a printed set (reportlab); None if it cannot be made."""
    import io
    try:
        from reportlab.lib.pagesizes import letter
        from reportlab.pdfgen import canvas
    except ImportError:
        return None
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 720
    c.setFillColorRGB(0.12, 0.23, 0.37)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(60, y, title[:60])
    c.setFont("Helvetica", 10)
    c.setFillColorRGB(0.36, 0.40, 0.45)
    y -= 20
    c.drawString(60, y, f"{HOTEL} - print set - printed {datetime.now():%d %b %Y %H:%M} by {who}"[:110])
    y -= 34
    c.setFillColorRGB(0.12, 0.15, 0.19)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(60, y, "Contents")
    c.setFont("Helvetica", 10)
    for n, (t, f) in enumerate(lines, 1):
        y -= 18
        c.drawString(60, y, f"{n}. {t}"[:70])
        c.setFillColorRGB(0.36, 0.40, 0.45)
        c.drawString(330, y, f[:55])
        c.setFillColorRGB(0.12, 0.15, 0.19)
    if problems:
        y -= 34
        c.setFont("Helvetica-Bold", 11)
        c.setFillColorRGB(0.54, 0.12, 0.07)
        c.drawString(60, y, "Not included")
        c.setFont("Helvetica", 10)
        for x in problems[:15]:
            y -= 16
            c.drawString(60, y, x[:105])
    c.setFont("Helvetica", 7)
    c.setFillColorRGB(0.6, 0.6, 0.6)
    c.drawRightString(552, 30, f"{APP} v{VERSION}")
    c.save()
    return buf.getvalue()


def merge_pdfs(pdfs, title, cover=None):
    """One PDF when pypdf is installed, otherwise a .zip of the PDFs. Returns (bytes, content type, file name)."""
    import io
    stamp = f"{datetime.now():%Y%m%d_%H%M}"
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", title)[:40]
    try:
        from pypdf import PdfWriter
        w = PdfWriter()
        if cover:
            w.append(io.BytesIO(cover))
        for _t, pdf in pdfs:
            w.append(str(pdf))
        buf = io.BytesIO()
        w.write(buf)
        return buf.getvalue(), "application/pdf", f"{safe}_{stamp}.pdf"
    except ImportError:
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            if cover:
                z.writestr("00_contents.pdf", cover)
            for n, (_t, pdf) in enumerate(pdfs, 1):
                z.write(pdf, f"{n:02d}_{pdf.name}")
        return buf.getvalue(), "application/zip", f"{safe}_{stamp}.zip"


# ----------------------------------------------------------------- pages
CSS = f"""
*{{box-sizing:border-box}} body{{margin:0;font:15px/1.45 Segoe UI,Arial,sans-serif;background:#F4F6F9;color:#1E2630}}
header{{background:{NAVY};color:#fff;padding:14px 28px;display:flex;justify-content:space-between;align-items:center}}
header h1{{font-size:18px;margin:0;font-weight:600}} header form{{margin:0}}
header .who{{font-size:13px;opacity:.85;margin-right:12px}}
main{{max-width:1100px;margin:0 auto;padding:20px 28px 40px}}
h2{{font-size:15px;color:{NAVY};margin:26px 0 10px;text-transform:uppercase;letter-spacing:.04em}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px}}
.card{{background:#fff;border:1px solid #DDE3EA;border-radius:8px;padding:14px 16px;display:flex;flex-direction:column}}
.card h3{{margin:0 0 4px;font-size:15px}} .card p{{margin:0 0 10px;color:#5B6573;font-size:13px}}
.f{{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px}} .f label{{font-size:12px;color:#5B6573;display:flex;flex-direction:column}}
input,select{{font:inherit;font-size:14px;padding:5px 7px;border:1px solid #C9D2DC;border-radius:5px;background:#fff}}
button{{font:inherit;cursor:pointer;border-radius:6px;border:0;padding:7px 16px}}
.go{{background:{NAVY};color:#fff;align-self:flex-start;margin-top:auto}} .go:hover{{background:#2b4f80}}
.out{{background:transparent;color:#fff;border:1px solid rgba(255,255,255,.5)}}
.login{{max-width:360px;margin:70px auto;background:#fff;border:1px solid #DDE3EA;border-radius:10px;padding:26px 28px}}
.login h1{{font-size:19px;margin:0 0 4px;color:{NAVY}}} .login p{{color:#5B6573;font-size:13px;margin:0 0 16px}}
.login label{{display:block;font-size:13px;color:#5B6573;margin:10px 0 3px}} .login input{{width:100%}}
.login button{{width:100%;margin-top:18px;background:{NAVY};color:#fff;padding:9px}}
.msg{{background:#FDECEA;color:#8A1F11;border-radius:6px;padding:9px 12px;font-size:13px;margin:12px 0}}
.note{{color:#5B6573;font-size:13px}} .busy{{opacity:.6;pointer-events:none}}
footer{{text-align:right;color:{PALE};font-size:10px;padding:0 28px 14px}}
.bar{{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:4px 0 14px}}
.tab{{background:#fff;color:{NAVY};border:1px solid #C9D2DC;border-radius:6px;padding:6px 14px;font-size:14px}}
.tab.on{{background:{NAVY};color:#fff;border-color:{NAVY}}} .tab small{{opacity:.7;margin-left:4px}}
#find{{margin-left:auto;width:230px;border-radius:6px;padding:6px 12px}}
.card h3{{cursor:default}} .card p{{min-height:0}} .hide{{display:none!important}}
.empty{{color:#5B6573;font-size:14px;padding:20px 0}}
.btns{{display:flex;gap:8px;margin-top:auto;align-items:center}} .btns .go{{margin-top:0}}
.add{{background:#fff;color:{NAVY};border:1px solid #C9D2DC}} .add:hover{{background:#EEF2F7}}
.set{{background:#fff;border:1px solid #DDE3EA;border-radius:8px;padding:14px 16px;margin-bottom:12px}}
.set h3{{margin:0 0 2px;font-size:16px;color:{NAVY}}} .set ol{{margin:8px 0 10px 18px;padding:0;font-size:14px}}
.set li{{margin:3px 0}} .set li small{{color:#5B6573}} .inl{{display:inline;margin:0}}
.lnk{{background:none;color:#8A1F11;padding:0 4px;font-size:12px;text-decoration:underline}}
.ok{{background:#E8F3EC;color:#1F5130;border-radius:6px;padding:9px 12px;font-size:13px;margin:12px 0}}
"""
JS = """
const tabs=[...document.querySelectorAll('.tab')], cards=[...document.querySelectorAll('.card')], find=document.getElementById('find');
function show(g){tabs.forEach(t=>t.classList.toggle('on',t.dataset.g===g));
  cards.forEach(c=>c.classList.toggle('hide',c.dataset.g!==g));try{sessionStorage.setItem('tab',g)}catch(e){}
  if(find)find.value='';empty()}
function empty(){const e=document.getElementById('empty');if(e)e.classList.toggle('hide',cards.some(c=>!c.classList.contains('hide')))}
tabs.forEach(t=>t.addEventListener('click',()=>show(t.dataset.g)));
if(find)find.addEventListener('input',()=>{const q=find.value.trim().toLowerCase();
  if(!q){let g='';try{g=sessionStorage.getItem('tab')||''}catch(e){};show(tabs.some(t=>t.dataset.g===g)?g:tabs[0].dataset.g);return}
  tabs.forEach(t=>t.classList.remove('on'));cards.forEach(c=>c.classList.toggle('hide',!c.dataset.k.includes(q)));empty()});
if(tabs.length){let g='';try{g=sessionStorage.getItem('tab')||''}catch(e){};show(tabs.some(t=>t.dataset.g===g)?g:tabs[0].dataset.g)}
document.querySelectorAll('form.pr').forEach(f=>f.addEventListener('submit',e=>{
if(e.submitter&&!e.submitter.classList.contains('go')){f.target='_self';return}const b=f.querySelector('.go');
const n='pdf'+Date.now();const w=window.open('',n);
if(w){f.target=n;w.document.write('<title>Preparing PDF</title><body style="font-family:Segoe UI,Arial;color:#1F3A5F;'+
'padding:40px"><h2>Preparing your PDF...</h2><p>Reports read live from OPERA can take up to a minute or two. '+
'This tab shows the PDF as soon as it is ready - please keep it open.</p><p id=t style="color:#667">0 s</p>'+
'<script>let s=0;setInterval(()=>{document.getElementById("t").textContent=(++s)+" s"},1000)<\\/script></body>');}
const l=b.textContent;b.textContent='Preparing PDF...';f.classList.add('busy');setTimeout(()=>{b.textContent=l;f.classList.remove('busy')},8000)}));"""


def page(title, body, sess=None):
    who = ""
    if sess and sess.get("sso"):     # signed in through Metabase: log out there
        who = (f'<div><span class="who">{html.escape(sess["name"])}</span>'
               '<span class="who" style="opacity:.7"> · signed in through Metabase</span></div>')
    elif sess:
        who = (f'<div><span class="who">{html.escape(sess["name"])}</span><form method="post" action="/logout" '
               f'style="display:inline"><input type="hidden" name="csrf" value="{sess["csrf"]}">'
               f'<button class="out">Log out</button></form></div>')
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title><style>{CSS}</style></head>'
            f'<body><header>{LOGO_TAG}<h1>{html.escape(HOTEL)} · {html.escape(title if title in ("Group reconciliation", "Commission", "Print sets", "Events and holidays", "Birthdays") else "Print reports")}</h1>{who}</header>{body}'
            f'<footer>{APP} v{VERSION} · {CREDIT}</footer><script>{JS}</script></body></html>')


def login_page(msg=""):
    m = f'<div class="msg">{html.escape(msg)}</div>' if msg else ""
    return page("Log in", f"""<div class="login"><h1>Print reports</h1>
<p>Log in with your Metabase e-mail and password.</p>{m}
<form method="post" action="/login"><label>E-mail</label><input name="email" type="email" autocomplete="username" required autofocus>
<label>Password</label><input name="password" type="password" autocomplete="current-password" required>
<button>Log in</button></form></div>""")


def fiscal_years():
    t = date.today()
    cur = APPSET.fy_year(t)
    m = APPSET.fiscal_start_month()
    return [(f"{y}-{m:02d}-01", APPSET.fy_label(date(y, m, 1))) for y in range(cur + 1, cur - 6, -1)]


CHOICES = {}          # filter -> (expires, [(value, label)]) - read from OPERA at most every 10 minutes
CHOICE_SQL = {
    "section": ["""SELECT r.HK_SECTION_CODE, MAX(sec.DESCRIPTION), COUNT(*) FROM {S}.ROOM r
                   LEFT JOIN {S}.RESORT_HK_SECTIONS sec ON sec.RESORT = r.RESORT AND sec.SECTION_CODE = r.HK_SECTION_CODE
                   WHERE r.RESORT = '{R}' AND r.HK_SECTION_CODE IS NOT NULL GROUP BY r.HK_SECTION_CODE ORDER BY 1""",
                """SELECT HK_SECTION_CODE, NULL, COUNT(*) FROM {S}.ROOM WHERE RESORT = '{R}' AND HK_SECTION_CODE IS NOT NULL
                   GROUP BY HK_SECTION_CODE ORDER BY 1"""],
    "block": ["""SELECT ALLOTMENT_CODE, MAX(DESCRIPTION), MIN(TRUNC(BEGIN_DATE)) FROM {S}.V_ANALYTICS_BLOCKS
                 WHERE RESORT = '{R}' AND ALLOTMENT_CODE IS NOT NULL AND END_DATE >= TRUNC(SYSDATE) - 60
                   AND BEGIN_DATE <= TRUNC(SYSDATE) + 180 AND NVL(BOOKING_STATUS, '-') NOT IN ('CAN', 'LOS')
                 GROUP BY ALLOTMENT_CODE ORDER BY 3 DESC"""],
    # 8.x rate code reports: codes, categories and classes as set up in OPERA (no guest data)
    "rate_code": ["""SELECT RATE_CODE, MAX(DESCRIPTION), MIN(CASE WHEN INACTIVE_DATE IS NULL
                                AND (END_BOOKING_DATE IS NULL OR END_BOOKING_DATE >= TRUNC(SYSDATE)) THEN 0 ELSE 1 END)
                     FROM {S}.RATE_HEADER WHERE RESORT = '{R}' GROUP BY RATE_CODE ORDER BY 3, 1"""],
    "rate_category": ["""SELECT h.RATE_CATEGORY, MAX(c.DESCRIPTION), COUNT(*) FROM {S}.RATE_HEADER h
                         LEFT JOIN {S}.RATE_CATEGORY c ON c.RATE_CATEGORY = h.RATE_CATEGORY
                         WHERE h.RESORT = '{R}' AND h.RATE_CATEGORY IS NOT NULL GROUP BY h.RATE_CATEGORY ORDER BY 1""",
                      """SELECT RATE_CATEGORY, NULL, COUNT(*) FROM {S}.RATE_HEADER WHERE RESORT = '{R}'
                         AND RATE_CATEGORY IS NOT NULL GROUP BY RATE_CATEGORY ORDER BY 1"""],
    "rate_class": ["""SELECT h.RATE_CLASS, MAX(c.DESCRIPTION), COUNT(*) FROM {S}.RATE_HEADER h
                      LEFT JOIN {S}.RATE_CLASSES c ON c.RATE_CLASS = h.RATE_CLASS
                      WHERE h.RESORT = '{R}' AND h.RATE_CLASS IS NOT NULL GROUP BY h.RATE_CLASS ORDER BY 1""",
                   """SELECT RATE_CLASS, NULL, COUNT(*) FROM {S}.RATE_HEADER WHERE RESORT = '{R}'
                      AND RATE_CLASS IS NOT NULL GROUP BY RATE_CLASS ORDER BY 1"""],
}


def choices(slug):
    """Values for a text filter (housekeeping sections, group blocks) so staff pick instead of typing. Read-only,
    codes and names of sections / groups only; empty list if OPERA cannot be reached (the box then stays free text)."""
    if slug not in CHOICE_SQL:
        return []
    exp, vals = CHOICES.get(slug, (0, []))
    if time.time() < exp:
        return vals
    vals = []
    try:
        from common import ORACLE_SCHEMA, oracle_connect
        resort = APPSET.default_code()
        with oracle_connect() as ora, ora.cursor() as c:
            for sql in CHOICE_SQL[slug]:
                try:
                    c.execute(sql.format(S=ORACLE_SCHEMA, R=resort))
                    rows = c.fetchall()
                    break
                except Exception:  # noqa: BLE001 - try the simpler query
                    rows = []
        for code, name, extra in rows:
            code = str(code).strip()
            if slug == "section":
                label = f"{code} - {name} ({extra} rooms)" if name else f"{code} ({extra} rooms)"
            elif slug == "rate_code":
                label = f"{code} - {name or ''}" + (" (not on sale)" if extra else "")
            elif slug in ("rate_category", "rate_class"):
                label = f"{code} - {name} ({extra} codes)" if name else f"{code} ({extra} codes)"
            else:
                label = f"{code} - {(name or '').title()}" + (f" ({extra:%d %b %Y})" if extra else "")
            vals.append((code, label))
    except Exception as e:  # noqa: BLE001
        log.warning("portal: list for %s not read: %s", slug, e)
    CHOICES[slug] = (time.time() + (600 if vals else 60), vals)
    return vals


def field(slug, label, kind):
    name = html.escape(slug)
    if kind == "date" and label.startswith("Month (any date"):
        label, inp = "Month", f'<input type="month" name="{name}">'
    elif kind == "date" and label.startswith("Fiscal year"):
        label = "Fiscal year"
        inp = f'<select name="{name}"><option value="">Current</option>' + "".join(
            f'<option value="{v}">{t}</option>' for v, t in fiscal_years()) + "</select>"
    elif kind == "date":
        inp = f'<input type="date" name="{name}">'
    elif kind == "month":
        inp = f'<input type="month" name="{name}">'
    elif slug == "country_group":
        inp = f'<select name="{name}"><option value="">All</option>' + "".join(
            f"<option>{g}</option>" for g in COUNTRY_GROUPS) + "</select>"
        label = "Country group"
    elif slug == "section" and choices("section"):
        inp = f'<select name="{name}"><option value="">All sections</option>' + "".join(
            f'<option value="{html.escape(v)}">{html.escape(t)}</option>' for v, t in choices("section")) + "</select>"
    elif kind.startswith("list:"):     # fixed list; the first value is what an empty filter means
        opts = kind[5:].split("|")
        inp = f'<select name="{name}">' + "".join(
            f'<option value="{"" if i == 0 else html.escape(v)}">{html.escape(v)}</option>' for i, v in enumerate(opts)) + "</select>"
    elif slug in ("rate_category", "rate_class") and choices(slug):
        inp = f'<select name="{name}"><option value="">All</option>' + "".join(
            f'<option value="{html.escape(v)}">{html.escape(t)}</option>' for v, t in choices(slug)) + "</select>"
    elif slug == "rate_code" and choices("rate_code"):
        lid = f"dl-{name}-{secrets.token_hex(3)}"
        inp = (f'<input name="{name}" size="14" list="{lid}" autocomplete="off" placeholder="type to search - all">'
               f'<datalist id="{lid}">' + "".join(f'<option value="{html.escape(v)}">{html.escape(t)}</option>'
                                                  for v, t in choices("rate_code")) + "</datalist>")
    elif slug == "block" and choices("block"):
        lid = f"dl-{name}-{secrets.token_hex(3)}"
        inp = (f'<input name="{name}" size="14" list="{lid}" autocomplete="off" placeholder="type to search - all">'
               f'<datalist id="{lid}">' + "".join(f'<option value="{html.escape(v)}">{html.escape(t)}</option>'
                                                  for v, t in choices("block")) + "</datalist>")
    else:
        inp = f'<input name="{name}" size="9" placeholder="all">'
    return f"<label>{html.escape(label)}{inp}</label>"


def menu_page(sess, items, msg="", nav=""):
    tab_of = dict(groups())
    order = [g for g, _ in groups()]
    present = sorted({i.group for i in items}, key=lambda g: order.index(g) if g in order else 99)
    parts = [nav, f'<div class="msg">{html.escape(msg)}</div>' if msg else ""]
    if not items:
        parts.append('<p class="note">There are no reports for your account yet. Ask the systems administrator '
                     'to give your Metabase group access to the reports you need.</p>')
        return page("Print reports", "<main>" + "".join(parts) + "</main>", sess)
    tabs = "".join(f'<button type="button" class="tab" data-g="{html.escape(g)}">{html.escape(tab_of.get(g, g))}'
                   f'<small>{sum(1 for i in items if i.group == g)}</small></button>' for g in present)
    parts.append(f'<div class="bar">{tabs}<input id="find" type="search" placeholder="Find a report..."></div>'
                 '<p class="note">Leave a filter empty for today / the latest night. The PDF opens in a new tab, '
                 'ready to print.</p>')
    if sess.get("superuser"):                  # v9.2: tell administrators what is not here, and why
        acc = read_access()
        miss = sorted((acc.get("missing") or {}).values())
        import print_report as P
        unknown = [r.title for r in P.catalogue().values() if r.key not in acc.get("reports", {})
                   and r.key not in (acc.get("missing") or {})]
        if unknown:
            miss.append("Not built yet (" + ", ".join(unknown) + ") - run Control Panel > Apply update")
        if acc.get("built_by") not in (None, __import__("version").VERSION):
            miss.insert(0, f"The reports were last built by version {acc.get('built_by')}; this portal is "
                           f"{__import__('version').VERSION} - run Control Panel > Apply update")
        if miss:
            parts.append('<details class="note"><summary>Administrators: ' + str(len(miss)) + ' report(s) not available'
                         '</summary><ul>' + "".join(f"<li>{html.escape(m)}</li>" for m in miss) + '</ul></details>')
    parts.append('<div class="grid">')
    import build_reports as B
    pos = {k: n for _name, _short, keys in B.TABS for n, k in enumerate(keys)}   # cards in the order of build_reports.TABS
    for g in present:
        for i in sorted([x for x in items if x.group == g], key=lambda x: pos.get(x.key, 99)):
            fields = "".join(field(*p) for p in i.params)
            short = SHORT.get(i.key) or (i.desc or "").split(". ")[0]
            keys = f"{i.title} {i.desc or ''} {tab_of.get(g, g)}".lower()
            parts.append(f'<div class="card" data-g="{html.escape(g)}" data-k="{html.escape(keys)}">'
                         f'<h3 title="{html.escape(i.desc or "")}">{html.escape(i.title)}</h3><p>{html.escape(short)}</p>'
                         f'<form class="pr" method="post" action="/print" target="_blank">'
                         f'<input type="hidden" name="csrf" value="{sess["csrf"]}">'
                         f'<input type="hidden" name="item" value="{html.escape(i.key)}">'
                         f'{"<div class=f>" + fields + "</div>" if fields else ""}'
                         f'<div class="btns"><button class="go">Print</button>'
                         f'<button class="add" formaction="/sets/add" formtarget="_self" '
                         f'title="Keep this report with these filters in a print set">Add to set</button></div></form>'
                         + ('<p class="note"><a href="/birthdays">Upload birthday file</a></p>' if i.key == "birthdays" else "")
                         + '</div>')
    parts.append('</div><p id="empty" class="empty hide">No report matches.</p>')
    return page("Print reports", "<main>" + "".join(parts) + "</main>", sess)


# ----------------------------------------------------------------- web server
class Handler(BaseHTTPRequestHandler):
    server_version = "OperaAnalyticsPortal"
    sys_version = ""
    items = []
    stamp = None

    @classmethod
    def refresh_items(cls):
        """Pick up a rebuilt Reports menu without restarting the portal."""
        try:
            m = ACCESS_FILE.stat().st_mtime
        except OSError:
            m = None
        if m != cls.stamp:
            if cls.stamp is not None:          # reports rebuilt since start: reload the report definitions too
                import importlib
                for name in ("live_reports", "build_reports", "print_report"):
                    if name in sys.modules:
                        try:
                            importlib.reload(sys.modules[name])
                        except Exception as e:  # noqa: BLE001 - keep serving the list already loaded
                            log.error("could not reload %s: %s", name, e)
            cls.items, cls.stamp = load_items(), m
            with LOCK:
                for s in SESSIONS.values():
                    s["items"] = None
                    s["perms"] = None

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)

    # helpers
    def sid(self):
        c = SimpleCookie(self.headers.get("Cookie", ""))
        return c["aedn_portal"].value if "aedn_portal" in c else None

    def send(self, code, body, ctype="text/html; charset=utf-8", headers=()):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", f"frame-ancestors {frame_ancestors()}")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, where="/", cookie=None):
        self.send_response(303)
        self.send_header("Location", where)
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def form(self, limit=400000):
        n = min(int(self.headers.get("Content-Length") or 0), limit)   # commission imports can be long
        return {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace")).items()}

    # routes
    def do_GET(self):  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        if path == "/health":
            return self.send(200, "ok", "text/plain")
        if path == "/logo":                    # the organisation's logo (setup wizard, stage 2); no login needed
            lg = __import__("version").logo_path()
            if not lg:
                return self.send(404, "no logo", "text/plain")
            return self.send(200, Path(lg).read_bytes(), "image/png" if lg.lower().endswith(".png") else "image/jpeg")
        if path.startswith("/docs/"):
            return self.docs(path)
        if path not in ("/", "/recon", "/recon/block", "/commission", "/sets", "/events", "/property", "/birthdays",
                        "/whatsnew"):
            return self.send(404, page("Not found", '<main><p>Not found. <a href="/">Back to the reports</a></p></main>'))
        sess = get_session(self.sid())
        extra = ()
        if not sess:
            sess, extra = self.sso()
            if not sess:
                return self.send(200, login_page())
        Handler.refresh_items()
        p = PF.perms(sess, read_access, can_open)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        if path == "/property":   # v9: property switch (several properties only); back to the page it came from
            code = (q.get("code") or "").upper()
            if code in APPSET.codes():
                sess["property"] = code
            back = q.get("back") or "/"
            return self.redirect(back if back.startswith("/") and not back.startswith("//") else "/")
        PF.recon.use_property(sess.get("property"))
        p["_property"] = sess.get("property") or APPSET.default_code()
        if path == "/sets":
            return self.send(200, self.sets_page(sess, p, q.get("msg", ""), q.get("ok", "")), headers=extra)
        if path == "/birthdays":
            return self.birthdays_page(sess, q.get("msg", ""), extra)
        if path == "/whatsnew":
            return self.send(200, page("What's new", f"<main>{PF.nav(p, path)}{whats_new_html()}</main>", sess),
                             headers=extra)
        if path == "/events":
            if not p.get("events"):
                return self.send(403, page("Not allowed", "<main><p>The events list is kept by revenue and management "
                                                          "(Revenue and performance reports).</p></main>", sess))
            try:
                body = PF.events_page(sess, p, q, q.get("msg", ""))
            except Exception as e:  # noqa: BLE001
                log.exception("portal: events failed")
                body = f"<main>{PF.nav(p, path)}<div class='msg'>Events could not be shown: {html.escape(str(e)[:300])}</div></main>"
            return self.send(200, page("Events and holidays", body, sess), headers=extra)
        if path != "/":
            return self.finance_page(sess, p, path, q, extra)
        if sess["items"] is None:
            sess["items"] = [i.key for i in allowed_items(sess, Handler.items)]
        nav = PF.nav(p, "/")
        if sess["superuser"]:
            nav += ('<p class="note">Administrators: <a href="/docs/admin" target="_blank">Admin guide</a> · '
                    '<a href="/docs/security" target="_blank">Data and security policy</a> · '
                    '<a href="/docs/access" target="_blank">Access review</a> · '
                    '<a href="/docs/roles" target="_blank">Roles and access</a></p>')
        return self.send(200, menu_page(sess, [i for i in Handler.items if i.key in sess["items"]], nav=nav),
                         headers=extra)

    DOCS = {"manual": ("manual.html", False), "admin": ("admin_guide.html", True),
            "security": ("data_security_policy.html", True), "access": ("access_review.html", True),
            "roles": ("roles_and_access.html", True)}

    def docs(self, path):
        """Manuals for signed-in staff: the user manual for everyone, the admin guide, security policy and access review
        for Metabase admins only. Files from C:\\OperaAnalytics\\docs."""
        sess = get_session(self.sid())
        extra = ()
        if not sess:
            sess, extra = self.sso()
            if not sess:
                return self.send(200, login_page())
        key = path.rsplit("/", 1)[-1]
        if key not in self.DOCS:
            return self.send(404, page("Not found", "<main><p>Not found.</p></main>", sess))
        name, admin_only = self.DOCS[key]
        if admin_only and not sess["superuser"]:
            return self.send(403, page("Not allowed", "<main><p>This document is for Metabase administrators.</p></main>", sess))
        try:
            return self.send(200, (BASE_DIR / "docs" / name).read_bytes(), headers=extra)
        except OSError:
            return self.send(404, page("Not found", "<main><p>The document is not on the server.</p></main>", sess))

    def finance_page(self, sess, p, path, q, extra=()):
        """Group reconciliation and Commission pages (portal_finance.py)."""
        allowed = (p.get("recon") or p.get("verify")) if path.startswith("/recon") else p.get("commission")
        if not allowed:
            return self.send(403, page("Not allowed", "<main><p>Your Metabase group does not include this page. Ask the "
                                                      "systems administrator (collection 'Finance controls').</p></main>", sess))
        title = "Group reconciliation" if path.startswith("/recon") else "Commission"
        try:
            if path == "/recon":
                body = PF.recon_list(sess, p, q, q.get("msg", ""))
            elif path == "/recon/block":
                body = PF.recon_block(sess, p, q, q.get("msg", ""))
            else:
                body = PF.commission_page(sess, p, q, q.get("msg", ""))
        except Exception as e:  # noqa: BLE001 - show the reason instead of a broken page
            log.exception("portal: %s failed", path)
            body = (f"<main>{PF.nav(p, path)}<div class='msg'>{html.escape(title)} could not be shown: "
                    f"{html.escape(str(e).splitlines()[0][:300])}</div></main>")
        return self.send(200, page(title, body, sess), headers=extra)

    def sso(self):
        """Browsers send the Metabase log-in cookie to every port of the same server name. If it belongs to a live
        Metabase session, sign the person in with it (same account, same permissions) - no second log-in."""
        c = SimpleCookie(self.headers.get("Cookie", ""))
        token = c["metabase.SESSION"].value if "metabase.SESSION" in c else None
        if not token or not re.fullmatch(r"[A-Za-z0-9-]{20,80}", token):
            return None, ()
        code, user = mb("GET", "/api/user/current", token)
        if code != 200 or not user:
            return None, ()
        sid = new_session(token, user, sso=True)
        log.info("portal: %s signed in with the Metabase log-in from %s", user.get("email"), self.client_address[0])
        return get_session(sid), (("Set-Cookie", f"aedn_portal={sid}; Path=/; HttpOnly; SameSite=Strict"),)

    def do_POST(self):  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        f = self.form(30_000_000 if path == "/birthdays/upload" else 400000)   # OPERA birthday files can be large
        if path == "/login":
            return self.login(f)
        sess = get_session(self.sid())
        if not sess or not secrets.compare_digest(f.get("csrf", ""), sess["csrf"]):
            return self.redirect("/")
        if path == "/logout":
            if not sess.get("sso"):          # signed in with the portal form: end that Metabase session too
                mb("DELETE", "/api/session", sess["token"])
            with LOCK:
                SESSIONS.pop(self.sid(), None)
            return self.redirect("/", "aedn_portal=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict")
        if path == "/print":
            return self.print_pdf(sess, f)
        if path == "/birthdays/upload":
            return self.birthdays_upload(sess, f)
        if path.startswith("/sets/"):
            return self.sets_post(sess, path, f)
        if path.startswith("/events/"):
            return self.redirect(PF.events_post(sess, PF.perms(sess, read_access, can_open), path, f))
        if path.startswith("/recon/") or path.startswith("/commission/"):
            p = PF.perms(sess, read_access, can_open)
            PF.recon.use_property(sess.get("property"))
            if path.startswith("/recon/"):
                return self.redirect(PF.recon_post(sess, p, path, f))
            return self.redirect(PF.commission_post(sess, p, path, f))
        return self.send(404, "Not found", "text/plain")

    def login(self, f):
        ip = self.client_address[0]
        if too_many_fails(ip):
            return self.send(429, login_page("Too many failed log-ins. Wait 15 minutes and try again."))
        code, s = mb("POST", "/api/session", body={"username": f.get("email", "").strip(), "password": f.get("password", "")})
        if code == 0:
            return self.send(503, login_page("Metabase is not answering. Try again in a minute or tell the systems administrator."))
        if code != 200 or not s or not s.get("id"):
            FAILS.setdefault(ip, []).append(time.time())
            log.info("portal: failed log-in for %s from %s", f.get("email", "")[:80], ip)
            return self.send(401, login_page("Wrong e-mail or password."))
        code, user = mb("GET", "/api/user/current", s["id"])
        if code != 200:
            return self.send(503, login_page("Could not read your Metabase account. Try again."))
        FAILS.pop(ip, None)
        sid = new_session(s["id"], user)
        log.info("portal: %s logged in from %s", user.get("email"), ip)
        return self.redirect("/", f"aedn_portal={sid}; Path=/; HttpOnly; SameSite=Strict")

    def print_pdf(self, sess, f):
        item = next((i for i in Handler.items if i.key == f.get("item")), None)
        if item is None or (sess["items"] is not None and item.key not in sess["items"]):
            return self.send(403, page("Not allowed", "<main><p>You do not have access to this report.</p></main>", sess))
        built = read_access()["reports"]
        if not sess["superuser"] and not can_open(sess["token"], built.get(item.gate, 0)):   # access may have changed
            return self.send(403, page("Not allowed", "<main><p>Your access to this report was removed in Metabase."
                                                      "</p></main>", sess))
        try:
            values = {slug: clean_value(kind, f.get(slug)) for slug, _l, kind in item.params}
            if values.get("country_group") and values["country_group"] not in COUNTRY_GROUPS:
                raise ValueError("unknown country group")
        except ValueError as e:
            return self.send(400, page("Check the filters", f"<main><div class='msg'>Check the filters: {html.escape(str(e))}"
                                                            "</div><p>Close this tab and try again.</p></main>", sess))
        if not JOBS.acquire(timeout=120):
            return self.send(503, page("Busy", "<main><p>The server is busy printing other reports. Try again in a "
                                               "minute.</p></main>", sess))
        t0 = time.time()
        try:
            pdf, err = run_print(item, values)
        except subprocess.TimeoutExpired:
            pdf, err = None, "The report took too long. Try a shorter date range."
        finally:
            JOBS.release()
        audit(sess, item, values, "ok" if pdf else f"failed: {err}", time.time() - t0)
        if not pdf:
            return self.send(500, page("Could not print", f"<main><div class='msg'>{html.escape(item.title)} could not be "
                                                          f"printed.</div><p class='note'>{html.escape(err or '')}</p>"
                                                          "<p>Close this tab and try again, or tell the systems "
                                                          "administrator.</p></main>", sess))
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", pdf.name)
        return self.send(200, pdf.read_bytes(), "application/pdf",
                         [("Content-Disposition", f'inline; filename="{name}"')])

    # ------------------------------------------------------------- birthday file (v9.1)
    def may_load_birthdays(self, sess):
        """Admins, and anyone whose Metabase group opens the Birthdays report."""
        if sess["superuser"]:
            return True
        if sess["items"] is None:
            sess["items"] = [i.key for i in allowed_items(sess, Handler.items)]
        return "birthdays" in sess["items"]

    def birthdays_page(self, sess, msg="", extra=()):
        if not self.may_load_birthdays(sess):
            return self.send(403, page("Not allowed", "<main><p>Your Metabase group does not open the Birthdays report."
                                                      "</p></main>", sess))
        import load_birthdays as LB
        total, sus, last = LB.status()
        state = (f"{total:,} guests with a birthday on file ({sus:,} marked as possible placeholder dates); last file "
                 f"{last:%d %b %Y}." if total else "No birthday file loaded yet.")
        body = f"""<main><p><a href="/">&larr; Back to the reports</a></p>
<h2>Birthdays: upload OPERA's Birthday report</h2>
<div class="msg">{html.escape(msg)}</div>
<p>{html.escape(state)}</p>
<ol class="note">
<li>In OPERA open <b>Reports &rsaquo; Birthday</b> (PR_BIRTHDAY). From and To birth date: <b>01-01</b> to <b>12-31</b>.
Tick <b>View Unmasked Birth Date</b>. Choose the reservation statuses for arrivals and in-house guests.</li>
<li>Click <b>File</b> and save it as <b>XML</b>.</li>
<li>Choose that file below and click <b>Upload</b>. Once a week is enough; any day after a big group booking helps.</li>
</ol>
<p class="note">Only the OPERA profile number and the day and month of birth are kept. Names, birth year and the rest
of the file are dropped and the file is not stored. Dates that look made up by a booking channel are marked
"Possible placeholder date" in the report. A file can also be dropped in imports\birthdays on the server.</p>
<form method="post" action="/birthdays/upload" id="bdf">
<input type="hidden" name="csrf" value="{sess["csrf"]}">
<textarea name="xml" id="bdx" hidden></textarea>
<input type="file" id="bdfile" accept=".xml,text/xml" required>
<button class="go" id="bdgo">Upload</button></form>
<script>
document.getElementById('bdf').addEventListener('submit', function (e) {{
  var f = document.getElementById('bdfile').files[0];
  if (!f) return;
  if (document.getElementById('bdx').value) return;
  e.preventDefault();
  document.getElementById('bdgo').disabled = true;
  document.getElementById('bdgo').textContent = 'Reading...';
  var r = new FileReader();
  r.onload = function () {{ document.getElementById('bdx').value = r.result; document.getElementById('bdf').submit(); }};
  r.readAsText(f);
}});
</script></main>"""
        return self.send(200, page("Birthdays", body, sess), headers=extra)

    def birthdays_upload(self, sess, f):
        if not self.may_load_birthdays(sess):
            return self.redirect("/")
        import load_birthdays as LB
        data = (f.get("xml") or "").encode("utf-8")
        f.pop("xml", None)
        if not data.strip():
            return self.redirect("/birthdays?msg=" + urllib.parse.quote("Choose the XML file first."))
        try:
            msg = LB.import_bytes(data, f"portal upload by {sess['name']}")
        except ValueError as e:
            msg = f"Not loaded: {e}"
        except Exception as e:  # noqa: BLE001
            log.exception("portal: birthday upload failed")
            msg = f"Not loaded: {str(e).splitlines()[0][:200]}"
        del data
        log.info("portal: birthday file uploaded by %s - %s", sess.get("email") or sess["name"], msg[:120])
        return self.redirect("/birthdays?msg=" + urllib.parse.quote(msg))

    # ------------------------------------------------------------- print sets
    def my_items(self, sess):
        Handler.refresh_items()
        if sess["items"] is None:
            sess["items"] = [i.key for i in allowed_items(sess, Handler.items)]
        return {i.key: i for i in Handler.items if i.key in sess["items"]}

    def sets_page(self, sess, p, msg="", ok=""):
        items = self.my_items(sess)
        sets = [st for st in read_sets() if set_visible(sess, st)]
        csrf = sess["csrf"]
        parts = [PF.nav(p, "/sets"),
                 f'<div class="msg">{html.escape(msg)}</div>' if msg else "",
                 f'<div class="ok">{html.escape(ok)}</div>' if ok else "",
                 '<p class="note">A print set keeps several reports, each with its own filters, and prints them as one '
                 'PDF in one click. Add reports with <b>Add to set</b> on the Print reports page. Leave dates empty when '
                 'you add a report and the set always prints the latest figures. Shared sets can be printed by everyone; '
                 'each person only gets the reports their Metabase group allows.</p>']
        if not sets:
            parts.append('<p class="empty">No print sets yet.</p>')
        for st in sorted(sets, key=lambda x: (x.get("owner") != sess["email"], x.get("name", "").lower())):
            sid = html.escape(st["id"])
            mine = set_editable(sess, st)
            lis = []
            for n, it in enumerate(st.get("items", [])):
                item = items.get(it.get("item"))
                rm = (f'<form class="inl" method="post" action="/sets/remove"><input type="hidden" name="csrf" value="{csrf}">'
                      f'<input type="hidden" name="set" value="{sid}"><input type="hidden" name="n" value="{n}">'
                      f'<button class="lnk">remove</button></form>') if mine else ""
                if item is None:
                    lis.append(f'<li><i>A report you do not have access to</i> - skipped for you {rm}</li>')
                else:
                    lis.append(f'<li>{html.escape(item.title)} <small>({html.escape(filters_label(item, it.get("values", {})))})'
                               f'</small> {rm}</li>')
            who = "yours" if st.get("owner") == sess["email"] else f'by {html.escape(st.get("owner", ""))}'
            parts.append(
                f'<div class="set"><h3>{html.escape(st.get("name", ""))}</h3><p class="note" style="margin:0">'
                f'{len(st.get("items", []))} report(s) - {who}{" - shared" if st.get("shared") else " - private"}</p>'
                f'<ol>{"".join(lis)}</ol><div class="btns">'
                f'<form class="pr inl" method="post" action="/sets/print" target="_blank"><input type="hidden" name="csrf" '
                f'value="{csrf}"><input type="hidden" name="set" value="{sid}"><button class="go">Print set</button></form>'
                + (f'<form class="inl" method="post" action="/sets/share"><input type="hidden" name="csrf" value="{csrf}">'
                   f'<input type="hidden" name="set" value="{sid}"><button class="add">'
                   f'{"Make private" if st.get("shared") else "Share with everyone"}</button></form>'
                   f'<form class="inl" method="post" action="/sets/delete" onsubmit="return confirm(\'Delete this print set?\')">'
                   f'<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="set" value="{sid}">'
                   f'<button class="add">Delete set</button></form>' if mine else "")
                + '</div></div>')
        return page("Print sets", "<main>" + "".join(parts) + "</main>", sess)

    def sets_post(self, sess, path, f):
        items = self.my_items(sess)
        if path == "/sets/add":                      # from a report card: choose the set
            item = items.get(f.get("item"))
            if item is None:
                return self.redirect("/sets?msg=" + urllib.parse.quote("You do not have access to that report."))
            try:
                values = {slug: clean_value(kind, f.get(slug)) for slug, _l, kind in item.params}
            except ValueError as e:
                return self.redirect("/sets?msg=" + urllib.parse.quote(f"Check the filters: {e}"))
            own = [st for st in read_sets() if set_editable(sess, st)]
            hidden = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
                             for k, v in values.items() if v)
            opts = "".join(f'<option value="{html.escape(st["id"])}">{html.escape(st["name"])}</option>' for st in own)
            body = (f'<main>{PF.nav(PF.perms(sess, read_access, can_open), "/sets")}<div class="set">'
                    f'<h3>Add to a print set</h3><p class="note">{html.escape(item.title)} - '
                    f'{html.escape(filters_label(item, values))}</p>'
                    f'<form method="post" action="/sets/save"><input type="hidden" name="csrf" value="{sess["csrf"]}">'
                    f'<input type="hidden" name="item" value="{html.escape(item.key)}">{hidden}<div class="f">'
                    + (f'<label>Existing set<select name="set"><option value="">- new set -</option>{opts}</select></label>'
                       if own else "")
                    + '<label>New set name<input name="name" maxlength="40" placeholder="e.g. Monday management pack">'
                    '</label><label style="flex-direction:row;align-items:center;gap:6px;margin-top:16px">'
                    '<input type="checkbox" name="shared" value="1"> Share with everyone</label></div>'
                    '<div class="btns"><button class="go">Add</button><a href="/" class="note">Cancel</a></div>'
                    '</form></div></main>')
            return self.send(200, page("Add to a print set", body, sess))
        sets = read_sets()
        st = next((x for x in sets if x.get("id") == f.get("set")), None)
        if path == "/sets/save":
            item = items.get(f.get("item"))
            if item is None:
                return self.redirect("/sets?msg=" + urllib.parse.quote("You do not have access to that report."))
            try:
                values = {slug: clean_value(kind, f.get(slug)) for slug, _l, kind in item.params}
                with SETS_LOCK:
                    sets = read_sets()
                    st = next((x for x in sets if x.get("id") == f.get("set")), None) if f.get("set") else None
                    if st is None:
                        if sum(1 for x in sets if x.get("owner") == sess["email"]) >= MAX_SETS:
                            raise ValueError(f"you already have {MAX_SETS} print sets - delete one first")
                        st = {"id": secrets.token_hex(6), "name": clean_set_name(f.get("name")), "owner": sess["email"],
                              "shared": f.get("shared") == "1", "items": [], "created": f"{datetime.now():%Y-%m-%d %H:%M}"}
                        sets.append(st)
                    elif not set_editable(sess, st):
                        raise ValueError("only the person who made this set can change it")
                    if len(st["items"]) >= MAX_SET_ITEMS:
                        raise ValueError(f"a set holds at most {MAX_SET_ITEMS} reports")
                    st["items"].append({"item": item.key, "values": {k: v for k, v in values.items() if v}})
                    write_sets(sets)
            except ValueError as e:
                return self.redirect("/sets?msg=" + urllib.parse.quote(f"Not added: {e}"))
            log.info("portal: %s added %s to print set %s", sess["email"], item.key, st["name"])
            return self.redirect("/sets?ok=" + urllib.parse.quote(f"{item.title} added to '{st['name']}'."))
        if st is None or not set_visible(sess, st):
            return self.redirect("/sets?msg=" + urllib.parse.quote("That print set no longer exists."))
        if path == "/sets/print":
            return self.print_set(sess, st, items)
        if not set_editable(sess, st):
            return self.redirect("/sets?msg=" + urllib.parse.quote("Only the person who made this set can change it."))
        with SETS_LOCK:
            sets = read_sets()
            cur = next((x for x in sets if x.get("id") == st["id"]), None)
            if cur is not None:
                if path == "/sets/delete":
                    sets.remove(cur)
                elif path == "/sets/share":
                    cur["shared"] = not cur.get("shared")
                elif path == "/sets/remove":
                    n = int(f.get("n", -1)) if str(f.get("n", "")).isdigit() else -1
                    if 0 <= n < len(cur["items"]):
                        cur["items"].pop(n)
                write_sets(sets)
        return self.redirect("/sets")

    def print_set(self, sess, st, items):
        built = read_access()["reports"]
        pdfs, problems, lines = [], [], []
        t0 = time.time()
        for it in st.get("items", []):
            item = items.get(it.get("item"))
            if item is None or (not sess["superuser"] and not can_open(sess["token"], built.get(item.gate, 0))):
                problems.append("a report you do not have access to was skipped")
                continue
            values = {slug: it.get("values", {}).get(slug) for slug, _l, _k in item.params}
            if not JOBS.acquire(timeout=300):
                problems.append(f"{item.title}: the server is busy")
                continue
            t1 = time.time()
            try:
                pdf, err = run_print(item, values)
            except subprocess.TimeoutExpired:
                pdf, err = None, "took too long"
            finally:
                JOBS.release()
            audit(sess, item, values, ("ok" if pdf else f"failed: {err}") + f" (set {st.get('name')})", time.time() - t1)
            if pdf:
                pdfs.append((item.title, pdf))
                lines.append((item.title, filters_label(item, it.get("values", {}))))
            else:
                problems.append(f"{item.title}: {err}")
        log.info("portal: %s printed set %s: %s PDFs in %.0fs, %s problems", sess["email"], st.get("name"), len(pdfs),
                 time.time() - t0, len(problems))
        if not pdfs:
            return self.send(500, page("Could not print", "<main><div class='msg'>Nothing in this set could be printed."
                                       "</div><ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in problems) +
                                       "</ul></main>", sess))
        cover = set_cover(st.get("name", "Print set"), sess.get("name") or sess["email"], lines, problems)
        data, ctype, name = merge_pdfs(pdfs, st.get("name", "print_set"), cover)
        hdr = [("Content-Disposition", f'{"inline" if ctype == "application/pdf" else "attachment"}; filename="{name}"')]
        if problems:
            hdr.append(("X-Print-Set-Skipped", str(len(problems))))
        return self.send(200, data, ctype, hdr)


def main():
    Handler.refresh_items()
    if not Handler.items:
        print("No reports found - run 'Build the Reports menu' (build_reports.py) first, then start the portal again.")
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    msg = f"Print portal running on http://<this server>:{PORT}  ({len(Handler.items)} reports). Ctrl+C to stop."
    print(msg)
    log.info(msg)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
