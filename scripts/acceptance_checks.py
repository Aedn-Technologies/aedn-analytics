"""Outcome checks: does the installation actually deliver what staff need? (setup step 14, Control Panel, build test)

Each check proves a result, not just that a step ran:
  1. KPI       last night's occupancy and revenue are on the dashboard (per property)
  2. Reports   every report this OPERA supports is built in Metabase
  3. Live      a live OPERA report runs through Metabase and returns rows
  4. Portal    the Print portal answers, and a test report prints to PDF (the test PDF is then deleted)
  5. Recon     group reconciliation reads OPERA without errors (per property)
  6. Loads     the latest scheduled load succeeded recently

    python acceptance_checks.py           # readable list; exit code 1 when any check is red
    python acceptance_checks.py --json    # for the setup wizard
    python acceptance_checks.py --skip live,portal   # e.g. the build test, which has no Metabase

Read-only everywhere: OPERA is only read, the warehouse is only read.
"""
import argparse
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import settings as APPSET  # noqa: E402
from common import BASE_DIR, oracle_connect, pg_connect, setting  # noqa: E402

OK, AMBER, RED = "ok", "amber", "red"
CFG = BASE_DIR / "config"
LIVE_PREFERRED = ("inhouse", "arrivals", "departures")
GUEST_KEYS = {"arrivals", "inhouse", "departures", "rooming"}
FRESH_MINUTES = int(os.getenv("ACCEPT_LOAD_MINUTES", "60"))     # refresh runs every 15 minutes
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # this server's own services: never via a proxy


def local_open(url, data=None, headers=None, timeout=20, context=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    if context is not None:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                           urllib.request.HTTPSHandler(context=context)).open(req, timeout=timeout)
    return LOCAL.open(req, timeout=timeout)


def check_kpi(pg):
    out = []
    yesterday = date.today() - timedelta(days=1)
    with pg.cursor() as c:
        for p in APPSET.properties():
            c.execute("SELECT business_date, occupancy_pct, room_revenue FROM reporting.v_daily_kpi "
                      "WHERE resort = %s AND business_date <= current_date ORDER BY business_date DESC LIMIT 1",
                      (p["code"],))
            row = c.fetchone()
            name = f"{p['code']}"
            if not row:
                out.append((RED, "KPI", f"{name}: no nights in the warehouse - run setup step 8 (first load)"))
            elif row[1] is None:
                out.append((RED, "KPI", f"{name}: occupancy blank for {row[0]:%d %b %Y} - set rooms to sell in setup "
                                         "step 6"))
            elif row[0] >= yesterday:
                out.append((OK, "KPI", f"{name}: last night {row[0]:%d %b %Y} on the dashboard - occupancy "
                                        f"{row[1]}%, room revenue {(row[2] or 0):,.2f}"))
            elif row[0] >= yesterday - timedelta(days=1):
                out.append((AMBER, "KPI", f"{name}: latest night is {row[0]:%d %b %Y} - normal before the night "
                                           "audit and the 06:00 load; check again after 06:00"))
            else:
                out.append((RED, "KPI", f"{name}: latest night is {row[0]:%d %b %Y} - the loads are behind; see "
                                         "check 6 and the Control Panel"))
    return out


def access_files():
    files = sorted(CFG.glob("report_access*.json"))
    out = {}
    for f in files:
        try:
            out[f.name] = json.loads(f.read_text())
        except (OSError, ValueError):
            out[f.name] = {}
    return out


def expected_reports(ora):
    import build_reports as B
    import live_reports as L
    probe = L.Probe(ora)
    return B.reports(probe)


def check_reports(ora):
    acc = access_files()
    if not acc:
        return [(RED, "Reports", "No reports built yet - run setup step 9 (Metabase)")], {}
    try:
        exp = expected_reports(ora)
    except Exception as e:  # noqa: BLE001
        exp = None
        note = str(e)[:150]
    out = []
    for name, a in acc.items():
        built = a.get("reports") or {}
        if exp is None:
            out.append((AMBER, "Reports", f"{len(built)} reports built ({name}); could not list what this OPERA "
                                           f"supports to compare: {note}"))
            continue
        # a report this OPERA cannot support yet (a DBA grant is missing) is not a build failure: listed apart
        blocked = {r.key: r.missing for r in exp if r.missing and r.key not in built}
        want = {r.key for r in exp} - set(blocked)
        live = {r.key for r in exp if r.live}
        missing = sorted(want - set(built))
        n_live = len([k for k in built if k in live])
        msg = (f"{len(built)} of {len(want)} reports built ({len(built) - n_live} warehouse, {n_live} live)"
               + ("" if len(acc) == 1 else f" - {name}"))
        if not missing:
            out.append((OK, "Reports", msg))
        else:
            lvl = RED if set(missing) & live == set(missing) or len(missing) > 3 else AMBER
            out.append((lvl, "Reports", f"{msg}; missing: {', '.join(missing[:10])} - run setup step 9 with "
                                         "'Build again'"))
        for key, why in sorted(blocked.items()):
            out.append((AMBER, "Reports", f"'{key}' not available on this OPERA yet: {why} - ask the DBA to run "
                                          "dba_kit\\02_grants_and_views.sql, then setup step 9 'Build again'"))
    return out, acc


def mb_post(path, key):
    with local_open(f"http://127.0.0.1:3000{path}", data=b"{}", timeout=300,
                    headers={"Content-Type": "application/json", "X-API-Key": key}) as r:
        return json.loads(r.read() or b"{}")


def check_live(acc):
    key = setting("MB_API_KEY")
    if not key:
        return [(RED, "Live", "No Metabase API key - run setup step 9")]
    built = {}
    for a in acc.values():
        built.update(a.get("reports") or {})
    pick = next((k for k in LIVE_PREFERRED if k in built), None)
    if not pick:
        return [(RED, "Live", "No live OPERA report (in-house, arrivals) is built - run setup step 9 with 'Build "
                              "again'")]
    t0 = time.time()
    try:
        r = mb_post(f"/api/card/{built[pick]}/query", key)
    except Exception as e:  # noqa: BLE001
        return [(RED, "Live", f"Live report '{pick}' could not run through Metabase: {str(e)[:200]}")]
    if r.get("status") != "completed":
        err = r.get("error") or r.get("status")
        return [(RED, "Live", f"Live report '{pick}' failed in Metabase: {str(err)[:250]}")]
    n = r.get("row_count", 0)
    secs = round(time.time() - t0, 1)
    if n == 0:
        return [(AMBER, "Live", f"Live report '{pick}' ran through Metabase in {secs}s but returned no rows - check "
                                "in OPERA that there are guests today")]
    return [(OK, "Live", f"Live report '{pick}' ran from OPERA through Metabase in {secs}s: {n} rows")]


def check_portal(acc):
    out = []
    port = os.getenv("PORTAL_PORT", "8095")
    url = (os.getenv("PORTAL_PUBLIC_URL") or f"http://127.0.0.1:{port}").rstrip("/")
    # 1) the portal program itself, on this server
    try:
        with local_open(f"http://127.0.0.1:{port}/health") as r:
            portal_ok = r.status == 200
    except Exception as e:  # noqa: BLE001
        portal_ok = False
        out.append((RED, "Portal", f"Print portal is not running on this server (port {port}: {str(e)[:100]}) - "
                                   "Control Panel: start 'Print portal', or run setup step 10"))
    # 2) the address staff use (HTTPS through the server name, so the certificate's name is sent as it is by browsers)
    if portal_ok and url.startswith("https"):
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE    # trust is the staff PCs' concern, not this check
        try:
            with local_open(url + "/health", context=ctx) as r:
                out.append((OK if r.status == 200 else RED, "Portal", f"Print portal answers at {url}/"))
        except Exception as e:  # noqa: BLE001
            out.append((RED, "Portal", f"Print portal runs, but its HTTPS address {url}/ does not answer "
                                       f"({str(e)[:120]}) - Control Panel: restart 'HTTPS', or run setup step 11"))
    elif portal_ok:
        out.append((OK, "Portal", f"Print portal answers at {url}/"))
    built = {}
    for a in acc.values():
        built.update(a.get("reports") or {})
    import print_report as P
    cat = P.catalogue()
    pick = next((k for k in built if k in cat and not cat[k].live and k not in GUEST_KEYS), None)
    if not pick:
        out.append((RED, "Portal", "No warehouse report available to print - run setup step 9"))
        return out
    args = [sys.executable, str(HERE / "print_report.py"), "--report", pick]
    if APPSET.multi_property() and any(p[0] == "property" for p in cat[pick].params):
        args += ["--property", APPSET.default_code()]
    try:   # a print normally takes under a minute; never leave step 14 spinning for long
        r = subprocess.run(args, cwd=HERE, capture_output=True, text=True, timeout=240)
    except subprocess.TimeoutExpired:
        out.append((RED, "Portal", f"Test print of '{cat[pick].title}' did not finish in 4 minutes - Control Panel: "
                                   "'Restart the Print portal', then print one report from the Print portal to see the "
                                   "reason (logs\\print_report.log)"))
        return out
    found = re.findall(r"Saved\s+(.+?\.pdf)\s*$", r.stdout or "", re.M)
    if r.returncode == 0 and found and Path(found[-1]).exists():
        size = Path(found[-1]).stat().st_size
        try:
            Path(found[-1]).unlink()
        except OSError:
            pass
        out.append((OK, "Portal", f"Test print of '{cat[pick].title}' produced a {size // 1024} KB PDF "
                                  "(test file deleted)"))
    else:
        lines = [x for x in ((r.stderr or "") + "\n" + (r.stdout or "")).splitlines() if x.strip()]
        out.append((RED, "Portal", f"Test print of '{pick}' failed: {(lines[-1] if lines else r.returncode)}"[:300]))
    return out


def check_recon(ora, pg):
    import recon
    out = []
    d_to = date.today()
    d_from = d_to - timedelta(days=30)
    for p in APPSET.properties():
        recon.use_property(p["code"])
        try:
            rows = recon.block_figures(ora, pg, d_from, d_to)
            out.append((OK, "Recon", f"{p['code']}: group reconciliation reads OPERA - {len(rows)} group blocks in "
                                     "the last 30 days"))
        except Exception as e:  # noqa: BLE001
            out.append((RED, "Recon", f"{p['code']}: group reconciliation failed: {str(e)[:220]}"))
        try:
            pg.rollback()
        except Exception:  # noqa: BLE001
            pass
    return out


def check_loads(pg):
    with pg.cursor() as c:
        c.execute("SELECT job_name, status, started_at, finished_at, left(coalesce(message, ''), 200) "
                  "FROM audit.etl_runs ORDER BY started_at DESC LIMIT 1")
        last = c.fetchone()
        c.execute("SELECT max(finished_at) FROM audit.etl_runs WHERE status = 'success'")
        ok_at = c.fetchone()[0]
    if not last:
        return [(RED, "Loads", "No load has run yet - run setup step 8")]
    job, status, started, _fin, msg = last
    age = (datetime.now() - ok_at).total_seconds() / 60 if ok_at else None
    if status not in ("success", "running"):
        return [(RED, "Loads", f"Latest load '{job}' at {started:%d %b %H:%M} ended '{status}': {msg}")]
    if age is None:
        return [(RED, "Loads", "No load has finished successfully yet")]
    if age > FRESH_MINUTES:
        return [(AMBER, "Loads", f"Last successful load was {int(age)} minutes ago - the 15-minute refresh may not be "
                                 "scheduled; check setup step 10 or the Control Panel")]
    return [(OK, "Loads", f"Latest load '{job}' {status} at {started:%d %b %H:%M}; last success {int(age)} min ago")]


def run_all(skip=()):
    results = []

    def safe(name, fn, *a):
        if name.lower() in skip:
            return None
        try:
            r = fn(*a)
            return r
        except Exception as e:  # noqa: BLE001
            results.append((RED, name, f"Check could not run: {str(e)[:220]}"))
            return None

    pg = ora = None
    try:
        pg = pg_connect()
    except Exception as e:  # noqa: BLE001
        results.append((RED, "Warehouse", f"Cannot connect to the analytics database: {str(e)[:200]}"))
    try:
        ora = oracle_connect()
    except Exception as e:  # noqa: BLE001
        results.append((RED, "OPERA", f"Cannot connect to OPERA (read-only): {str(e)[:200]}"))
    acc = {}
    if pg:
        results += safe("KPI", check_kpi, pg) or []
    if ora:
        rr = safe("Reports", check_reports, ora)
        if rr:
            results += rr[0]
            acc = rr[1]
    else:
        acc = access_files()
    results += safe("Live", check_live, acc) or []
    results += safe("Portal", check_portal, acc) or []
    if ora and pg:
        results += safe("Recon", check_recon, ora, pg) or []
    if pg:
        results += safe("Loads", check_loads, pg) or []
    for c in (pg, ora):
        try:
            c and c.close()
        except Exception:  # noqa: BLE001
            pass
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--skip", default="", help="comma list: kpi,reports,live,portal,recon,loads")
    a = ap.parse_args()
    res = run_all({s.strip().lower() for s in a.skip.split(",") if s.strip()})
    if a.json:
        print(json.dumps([{"level": lv, "check": n, "message": m} for lv, n, m in res]))
    else:
        for lv, n, m in res:
            print(f"[{lv.upper():5}] {n:9} {m}")
    sys.exit(1 if any(lv == RED for lv, _n, _m in res) else 0)


if __name__ == "__main__":
    main()
