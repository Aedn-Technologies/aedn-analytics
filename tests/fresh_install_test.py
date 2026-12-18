"""Fresh-install test: proves a brand-new server gets a working warehouse, before a Setup.exe is released.

Runs on the build PC (installer/build.ps1 runs it; a failure stops the build). No OPERA, no Metabase needed:
  1. starts a throw-away PostgreSQL (from --pg-bin) on port 55432, or uses --pg-port with trust access
  2. sets it up exactly as setup step 4 does (accounts, sql/00 + sql/01)
  3. runs the whole first load (setup step 8's own step list) against a fake OPERA that has every table and column
     but no rows, and that fails like Oracle on Python left in SQL, missing binds and any write
  4. runs the warehouse build a second time (an update or "Load the missing parts" must not break)
  5. runs every warehouse report query and every dashboard query, with filters empty and filled
  6. checks every live report's Oracle SQL parses (sqlglot, when installed), with all columns present
  7. runs the outcome checks that need no Metabase (KPI, group recon, loads)

    python tests/fresh_install_test.py --pg-bin "C:\\pgsql\\bin"
    python tests/fresh_install_test.py --pg-port 5433            # an existing test server, trust login as postgres
Exit code 0 = passed, 1 = failed. A summary is written to tests/last_result.txt.
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SCRIPTS = ROOT / "scripts"
RESULT = HERE / "last_result.txt"
PORT = 55432
DB = "opera_analytics"     # the name setup uses (sql/01 grants on it); --pg-port uses opera_test instead
VALS = {"report_date": "DATE '{d}'", "date_from": "DATE '{d0}'", "date_to": "DATE '{d}'", "snapshot": "DATE '{d}'",
        "date": "DATE '{d}'", "month": "'{m}'", "market": "'DIRC'", "country_group": "'europe'"}
LINES, FAILS = [], []
FISCAL = [6, "start"]     # --fiscal 4:end tests an April year named by its end


def say(ok, msg):
    line = f"[{'PASS' if ok else 'FAIL'}] {msg}"
    print(line, flush=True)
    LINES.append(line)
    if not ok:
        FAILS.append(msg)


def sh(cmd, env=None, check=True, timeout=1800):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, env=env, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(f"{Path(str(cmd[0])).name} failed: {(r.stderr or r.stdout).strip()[-600:]}")
    return r


class Pg:
    def __init__(self, a):
        self.a, self.tmp, self.port = a, None, a.pg_port or PORT

    def bin(self, name):
        if self.a.pg_bin:
            p = Path(self.a.pg_bin) / (name + (".exe" if os.name == "nt" else ""))
            if p.exists():
                return str(p)
        found = shutil.which(name)
        if not found:
            raise RuntimeError(f"{name} not found - pass --pg-bin (folder with initdb, pg_ctl and psql)")
        return found

    def __enter__(self):
        if self.a.pg_port:
            return self
        # not tempfile.mkdtemp: on Windows (Python 3.12.4+) it locks the folder to its owner, and an elevated
        # PowerShell's owner is the Administrators group, which initdb (run with a restricted token) cannot use
        root = Path(self.a.work_dir or (ROOT / "installer" / "testkit"))
        self.tmp = root / f"pgrun_{os.getpid()}_{int(time.time())}"
        self.tmp.mkdir(parents=True)
        sh([self.bin("initdb"), "-D", self.tmp / "data", "-U", "postgres", "-A", "trust", "-E", "UTF8", "--no-locale"])
        # pg_ctl start leaves the server running with pg_ctl's output handles: never capture them (on Windows the
        # capture would wait for the server to exit, i.e. hang). The server writes to pg.log instead.
        say(True, f"Starting a throw-away PostgreSQL on port {self.port} ({self.tmp})")
        opts = f"-p {self.port} -c listen_addresses=127.0.0.1"
        if os.name != "nt":
            # the socket lock goes in the run folder: /var/run/postgresql is not writable for every user (CI runners)
            opts += f" -c unix_socket_directories='{self.tmp}'"
        r = subprocess.run([self.bin("pg_ctl"), "-D", str(self.tmp / "data"), "-l", str(self.tmp / "pg.log"), "-w",
                            "-t", "120", "-o", opts, "start"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
        if r.returncode != 0:
            tail = (self.tmp / "pg.log").read_text(errors="replace")[-600:] if (self.tmp / "pg.log").exists() else ""
            raise RuntimeError(f"PostgreSQL did not start (pg_ctl exit {r.returncode}): {tail}")
        return self

    def __exit__(self, *exc):
        if self.tmp and not self.a.keep:
            subprocess.run([self.bin("pg_ctl"), "-D", str(self.tmp / "data"), "-m", "fast", "-w", "stop"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
            shutil.rmtree(self.tmp, ignore_errors=True)

    def connect(self, user="postgres", db="postgres", password=None):
        import psycopg
        return psycopg.connect(host="127.0.0.1", port=self.port, user=user, dbname=db, password=password,
                               autocommit=True)


def prepare(pg, base):
    global DB
    if pg.a.pg_port:              # someone's running server: never touch its opera_analytics
        DB = "opera_test"
    with pg.connect() as c:
        c.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        for role in ("opera_etl", "metabase_user"):
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                c.execute(f"CREATE ROLE {role} LOGIN PASSWORD 'test'")
        c.execute(f"CREATE DATABASE {DB} OWNER opera_etl")
    with pg.connect(db=DB) as c:
        for f in ("00_pg_foundation.sql", "01_pg_verify_and_setup.sql"):
            c.execute((ROOT / "sql" / f).read_text(encoding="utf-8").replace("DATABASE opera_analytics", f"DATABASE {DB}"))
    say(True, "Analytics database created as setup step 4 does (accounts, sql/00, sql/01)")
    (base / "config").mkdir(parents=True)
    (base / "logs").mkdir()
    hist = f"{dt.date.today().year - 2}-01-01"
    (base / "config" / "settings.json").write_text(json.dumps({
        "organisation": "Test Resort", "product": "Aedn Analytics", "logo": "", "default_property": "TST",
        "properties": [{"code": "TST", "name": "Test Resort", "fiscal_start_month": FISCAL[0], "fiscal_label": FISCAL[1], "currency": "USD",
                        "time_zone": "America/Jamaica", "holiday_countries": [], "history_from": hist,
                        "active": True, "total_rooms": 280}]}, indent=1))
    env = {"OPERA_BASE": str(base), "OPERA_ENV": str(base / "config" / ".env"), "PG_HOST": "127.0.0.1",
           "PG_PORT": str(pg.port), "PG_DATABASE": DB, "PG_USER": "opera_etl", "PG_PASSWORD": "test",
           "REPORTS_DB_PASSWORD": "test", "ORACLE_HOST": "fake", "ORACLE_PORT": "1521", "ORACLE_SERVICE": "fake",
           "ORACLE_USER": "OPERA_ANALYTICS_RO", "ORACLE_PASSWORD": "x", "OPERA_RESORT": "TST", "HOTEL_NAME": "Test Resort",
           "PG_SUPERUSER_PASSWORD": "", "OPERA_SECRETS_OFF": "1"}
    (base / "config" / ".env").write_text("".join(f"{k}={v}\n" for k, v in env.items()))
    with pg.connect(db=DB) as c:      # rooms to sell, as setup step 6 saves it
        c.execute("INSERT INTO administration.property_settings (resort, property_name, total_rooms) "
                  "VALUES ('TST', 'Test Resort', 280) ON CONFLICT (resort) DO UPDATE SET total_rooms = 280")
    return dict(os.environ, **env, PYTHONIOENCODING="utf-8")


def run_script(env, label, argv, extra=None):
    t0 = time.time()
    r = subprocess.run([sys.executable, str(HERE / "run_with_fake.py"), *argv], capture_output=True, text=True,
                       env=dict(env, **(extra or {})), timeout=3600)
    ok = r.returncode == 0
    tail = [x for x in ((r.stderr or "") + "\n" + (r.stdout or "")).splitlines() if x.strip()]
    say(ok, f"{label} ({time.time() - t0:.0f}s)" + ("" if ok else f": {tail[-1] if tail else r.returncode}"))
    if not ok:
        (HERE / "last_failure.log").write_text(f"{label}\n{r.stdout}\n{r.stderr}", encoding="utf-8")
    return ok


def fill(sql, filled):
    d = dt.date.today() - dt.timedelta(days=1)
    vals = {k: v.format(d=d, d0=d.replace(day=1), m=f"{d:%Y-%m}") for k, v in VALS.items()}

    def rep(m):
        inner = m.group(1)
        if not filled:
            return ""
        for t in re.findall(r"\{\{(\w+)\}\}", inner):
            inner = inner.replace("{{%s}}" % t, vals.get(t, "NULL"))
        return inner
    out = re.sub(r"\[\[(.*?)\]\]", rep, sql, flags=re.S)
    return re.sub(r"\{\{(\w+)\}\}", lambda m: vals.get(m.group(1), "NULL"), out)


def in_process(env):
    """Import the scripts in this process with the test settings and the fake OPERA."""
    os.environ.update({k: v for k, v in env.items() if isinstance(v, str)})
    sys.path[:0] = [str(SCRIPTS), str(HERE)]
    import fakeora
    import common
    common.oracle_connect = fakeora.connect
    return fakeora


def report_queries(pg, env):
    fakeora = in_process(env)
    import build_reports as B
    import live_reports as L
    probe = L.Probe(fakeora.connect())
    rs = B.reports(probe)
    live = [r for r in rs if r.live]
    wh = [r for r in rs if not r.live]
    say(len(rs) > 0, f"Report catalogue: {len(rs)} reports ({len(wh)} warehouse, {len(live)} live)")
    bad = 0
    with pg.connect("metabase_user", DB, "test") as c:      # the read-only reports account, as Metabase uses it
        for r in wh:
            for card in r.cards:
                for filled in (False, True):
                    try:
                        c.execute(fill(card["sql"], filled)).fetchall()
                    except Exception as e:  # noqa: BLE001
                        bad += 1
                        if bad <= 12:
                            say(False, f"Report '{r.title}' / {card.get('title', '')} (filters "
                                       f"{'filled' if filled else 'empty'}): {str(e).splitlines()[0][:200]}")
    n = sum(len(r.cards) for r in wh) * 2
    say(bad == 0, f"Warehouse report queries: {n - bad} of {n} ran as the read-only reports account")
    try:
        import sqlglot
    except ImportError:
        say(True, "Live report SQL parse skipped (sqlglot not installed)")
        return
    badl = 0
    for r in live:
        for card in r.cards:
            for filled in (False, True):
                q = fill(card["sql"], filled)
                try:
                    sqlglot.parse_one(q, read="oracle")
                    fakeora.check(q, (), {})
                except Exception as e:  # noqa: BLE001
                    badl += 1
                    if badl <= 8:
                        say(False, f"Live report '{r.title}' SQL: {str(e).splitlines()[0][:200]}")
    n = sum(len(r.cards) for r in live) * 2
    say(badl == 0, f"Live report SQL (Oracle): {n - badl} of {n} parse and bind cleanly")


def dashboard_queries(pg):
    import build_dashboard as D
    seen = []

    class Fake(D.Builder):
        def card(self, title, sql, display, settings, w, h, desc=None, dated=False, click=None, click_cols=()):
            seen.append((title, sql))
            return {"id": len(seen)}

    D.api = lambda *a, **k: {"id": 1, "data": []}
    b = Fake(1, 1)
    try:
        D.build(b)
    except Exception as e:  # noqa: BLE001
        say(False, f"Dashboard definition could not be read: {str(e)[:200]}")
    bad = 0
    with pg.connect("metabase_user", DB, "test") as c:
        for title, sql in seen:
            for filled in (False, True):
                try:
                    c.execute(fill(sql, filled)).fetchall()
                except Exception as e:  # noqa: BLE001
                    bad += 1
                    if bad <= 10:
                        say(False, f"Dashboard '{title}': {str(e).splitlines()[0][:200]}")
    say(bool(seen) and bad == 0, f"Dashboard queries: {len(seen) * 2 - bad} of {len(seen) * 2} ran")


def module_calls():
    """Every call from one of our scripts into another (settings.product_name, common.x ...) must exist there:
    a renamed or mistyped function only fails when its page or step runs, which may be the last one."""
    import ast
    mods = {p.stem: p for p in SCRIPTS.glob("*.py")}
    defined = {}
    def names(m):
        if m not in defined:
            t, out = ast.parse(mods[m].read_text(encoding="utf-8")), set()
            for x in ast.walk(t):
                if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and x in t.body or \
                        isinstance(x, (ast.FunctionDef, ast.ClassDef)) and any(x in getattr(b, "body", []) + getattr(b, "orelse", []) + sum([h.body for h in getattr(b, "handlers", [])], []) for b in t.body):
                    out.add(x.name)
            for x in t.body:
                for y in ast.walk(x) if isinstance(x, (ast.Try, ast.If)) else [x]:
                    if isinstance(y, ast.Assign):
                        for tg in y.targets:
                            out |= {e.id for e in ast.walk(tg) if isinstance(e, ast.Name)}
                    elif isinstance(y, ast.AnnAssign) and isinstance(y.target, ast.Name):
                        out.add(y.target.id)
                    elif isinstance(y, (ast.Import, ast.ImportFrom)):
                        out |= {(a.asname or a.name).split(".")[0] for a in y.names}
            defined[m] = out
        return defined[m]
    bad, n = [], 0
    for f in sorted(SCRIPTS.glob("*.py")) + sorted(SCRIPTS.glob("*.pyw")):
        t = ast.parse(f.read_text(encoding="utf-8"))
        alias = {(a.asname or a.name): a.name for x in ast.walk(t) if isinstance(x, ast.Import)
                 for a in x.names if a.name in mods}
        for x in ast.walk(t):
            if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id in alias:
                n += 1
                if x.attr not in names(alias[x.value.id]):
                    bad.append(f"{f.name} line {x.lineno}: {x.value.id}.{x.attr} does not exist in {alias[x.value.id]}.py")
    say(not bad, f"Calls between scripts: {n} checked" + ("" if not bad else " - " + "; ".join(bad[:5])))


def main():
    ap = argparse.ArgumentParser(description="Aedn Analytics fresh-install test")
    ap.add_argument("--pg-bin", help="PostgreSQL bin folder (initdb, pg_ctl, psql) for a throw-away server")
    ap.add_argument("--pg-port", type=int, help="use a running PostgreSQL (trust login as postgres) instead")
    ap.add_argument("--keep", action="store_true", help="keep the temporary server and folders (debugging)")
    ap.add_argument("--fiscal", default="6:start", help="fiscal start month and naming, e.g. 4:end")
    ap.add_argument("--work-dir", help="folder for the throw-away database (default installer\\testkit)")
    a = ap.parse_args()
    FISCAL[:] = [int(a.fiscal.split(":")[0]), (a.fiscal.split(":") + ["start"])[1]]
    started = time.time()
    module_calls()
    base = Path(a.work_dir or (ROOT / "installer" / "testkit")) / f"base_{os.getpid()}_{int(time.time())}"
    base.mkdir(parents=True)
    try:
        with Pg(a) as pg:
            env = prepare(pg, base)
            os.environ.update({"OPERA_BASE": env["OPERA_BASE"], "OPERA_ENV": env["OPERA_ENV"]})
            sys.path.insert(0, str(SCRIPTS))
            import settings as APPSET            # noqa: F401 - setup step 8's own list: the test cannot drift
            import importlib
            W = importlib.import_module("setup_wizard")
            steps = W.load_steps()
            for label, argv, extra in steps:
                if not run_script(env, f"First load: {label}", list(argv), extra):
                    break
            if not FAILS:
                run_script(env, "Second build of the warehouse (update / re-run)", ["build_forecast.py"])
                run_script(env, "Final refresh again (--no-ddl)", ["build_forecast.py", "--no-ddl", "--quiet"])
            if not FAILS:
                report_queries(pg, env)
                dashboard_queries(pg)
                r = subprocess.run([sys.executable, str(HERE / "run_with_fake.py"), "acceptance_checks.py", "--json",
                                    "--skip", "live,portal,reports,kpi"], capture_output=True, text=True, env=env)
                try:
                    items = json.loads(r.stdout.strip().splitlines()[-1])
                except (ValueError, IndexError):
                    items = [{"level": "red", "check": "Outcome checks", "message": (r.stderr or r.stdout)[-300:]}]
                for i in items:
                    say(i["level"] != "red", f"Outcome check {i['check']}: {i['message']}")
    except Exception as e:  # noqa: BLE001
        say(False, f"Test could not run: {e}")
    finally:
        if not a.keep:
            shutil.rmtree(base, ignore_errors=True)
    verdict = "PASSED" if not FAILS else f"FAILED ({len(FAILS)} problem(s))"
    LINES.append(f"Fresh-install test {verdict} in {time.time() - started:.0f}s - {dt.datetime.now():%Y-%m-%d %H:%M}")
    print(LINES[-1])
    RESULT.write_text("\n".join(LINES) + "\n", encoding="utf-8")
    sys.exit(0 if not FAILS else 1)


if __name__ == "__main__":
    main()
