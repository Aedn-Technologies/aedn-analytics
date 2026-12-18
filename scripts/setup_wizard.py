"""Aedn Analytics - setup wizard (local web page, Windows and Linux).

    python setup_wizard.py            -> opens http://127.0.0.1:8099 (this server only)
    python setup_wizard.py --check 0  -> runs one stage's check in the console (support / headless)

Stages run in order; each must pass its check before the next opens. Red stops; amber needs a typed reason;
every stage can be run again safely and resumes where it stopped. The state is kept in config/setup_state.json
(no passwords: those go to the password store, secrets_store.py). Setup.exe starts the wizard after copying the
files and installing PostgreSQL, Java and the HTTPS server; on an upgrade it starts it in upgrade mode.
"""
import argparse
import datetime as dt
import html
import io
import json
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import secrets_store as SS   # noqa: E402
from version import VERSION as APP_VERSION   # noqa: E402
import settings as APPSET    # noqa: E402

BASE = APPSET.BASE_DIR
CFG = BASE / "config"
STATE_FILE = CFG / "setup_state.json"
BRANDING = BASE / "branding"          # the logo lives here (readable by the portal and the reports)
ENV_FILE = Path(os.getenv("OPERA_ENV", CFG / ".env"))
PREREQ = Path(os.getenv("OPERA_PREREQ", BASE / "Prerequisites"))
LOG = BASE / "logs" / "setup_wizard.log"
PORT = 8099
WIZARD_BUILD = "2026-12-07 21:45"   # shown at the bottom of every page: tells which update is running
WIN = os.name == "nt"

# minimum spec (spec section 3, Small); the wizard warns below Recommended
MIN = {"cores": 4, "ram_gb": 15.0, "disk_gb": 100}   # 16 GB servers report ~15.2-15.9 usable
PORTS = {"Metabase": 3000, "Print portal": 8095, "HTTPS": 443, "HTTPS print portal": 8443, "PostgreSQL": 5432}
LICENCE_BOXES = [
    ("lic_app", "I have read and accept the Aedn Analytics licence (GNU AGPL-3.0: free and open source, provided as is, without warranty)."),
    ("lic_opera", "My organisation has confirmed with Oracle or its OPERA support provider that read-only access to "
                  "the OPERA database is allowed under our OPERA licence and support terms."),
    ("lic_parts", "I accept the licences of the bundled components (PostgreSQL, Python, Java runtime, Metabase "
                  "AGPL-3.0, web server); full texts are in the Licences folder."),
    ("lic_oracle", "I accept Oracle's licences for the included Oracle JDBC driver and Instant Client (or for the "
                   "versions I placed in the Prerequisites folder)."),
]


# ------------------------------------------------------------------ state, log, .env
def log(msg):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")


def load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"stages": {}, "values": {}, "mode": None}


def save_state(st):
    CFG.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, default=str), encoding="utf-8")
    tmp.replace(STATE_FILE)


def env_set(**kv):
    """Write non-secret settings into config/.env (keeps other lines)."""
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    keys = set()
    out = []
    for line in lines:
        k = line.split("=", 1)[0].strip()
        if k in kv:
            out.append(f"{k}={kv[k]}")
            keys.add(k)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in kv.items() if k not in keys]
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    ENV_FILE.write_text("\n".join(out) + "\n", encoding="utf-8")
    for k, v in kv.items():
        os.environ[k] = str(v)


def run(cmd, timeout=None, env=None):
    log("run: " + " ".join(map(str, cmd)))
    r = subprocess.run(list(map(str, cmd)), capture_output=True, text=True, timeout=timeout, cwd=HERE,
                       env=dict(os.environ, **(env or {})))
    log(f"  -> {r.returncode}: {(r.stdout + r.stderr)[-800:]}")
    return r


def py(script, *args, timeout=None, env=None):
    return run([sys.executable, HERE / script, *args], timeout=timeout, env=env)


OK, AMBER, RED = "green", "amber", "red"


# ------------------------------------------------------------------ stage 0: licences and pre-flight
def ram_gb():
    try:
        if WIN:
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("l", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong),
                            ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ae", ctypes.c_ulonglong)]
            m = MS()
            m.l = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.total / 2 ** 30
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30
    except Exception:  # noqa: BLE001
        return 0


def is_admin():
    try:
        if WIN:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        return os.geteuid() == 0
    except Exception:  # noqa: BLE001
        return False


def pending_reboot():
    if not WIN:
        return Path("/var/run/reboot-required").exists()
    import winreg
    for key in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending",
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"):
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key))
            return True
        except OSError:
            pass
    return False


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def port_owner(port):
    """What answers on a local port: PostgreSQL (protocol probe), Metabase, another web server, or unknown."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3) as c:   # PostgreSQL SSLRequest
            c.sendall(b"\x00\x00\x00\x08\x04\xd2\x16\x2f")
            if c.recv(1) in (b"S", b"N"):
                return "PostgreSQL"
    except OSError:
        pass
    import urllib.request
    for scheme in ("http", "https"):
        try:
            import ssl
            ctx = ssl._create_unverified_context()   # noqa: S323 - local identification only
            with urllib.request.urlopen(f"{scheme}://127.0.0.1:{port}/api/health", timeout=3, context=ctx) as r:
                if b"ok" in r.read(200).lower():
                    return "Metabase"
                return "web server"
        except urllib.error.HTTPError:
            return "web server"
        except Exception:  # noqa: BLE001
            continue
    return None


def tcp_reach(host, port, timeout=4):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def stage_preflight(st, form):
    res = []
    v = st["values"]
    for key, text in LICENCE_BOXES:
        if form.get("who"):
            v["who"] = form["who"].strip()
        if form.get(key) == "on":
            v[key] = f"accepted {dt.datetime.now():%Y-%m-%d %H:%M} by {form.get('who') or 'admin'}"
        if not v.get(key):
            res.append((RED, "Licence not confirmed: " + text))
    mode = "upgrade" if (CFG / ".env").exists() and not STATE_FILE.exists() else (st.get("mode") or "new")
    st["mode"] = mode
    res.append((OK, f"Install type: {'upgrade of an existing install' if mode == 'upgrade' else 'new install'}"))
    osname = f"{platform.system()} {platform.release()} ({platform.version()})"
    # by Windows build (platform.release() says "2019Server", "2022Server", "10", ...): 17763 = Windows Server 2019 /
    # Windows 10 1809, the oldest supported; every later Windows 10/11 and Server 2022/2025 has a higher build
    try:
        build = int(platform.version().split(".")[2])
    except (IndexError, ValueError):
        build = 0
    supported = (WIN and build >= 17763) or not WIN
    res.append((OK if supported else AMBER, f"Operating system: {osname}"))
    cores = os.cpu_count() or 0
    res.append((OK if cores >= MIN["cores"] else RED, f"CPU cores: {cores} (minimum {MIN['cores']})"))
    ram = ram_gb()
    res.append((OK if ram >= MIN["ram_gb"] else RED, f"Memory: {ram:.1f} GB (minimum 16 GB)"))
    free = shutil.disk_usage(BASE.anchor or "/").free / 2 ** 30
    res.append((OK if free >= MIN["disk_gb"] else RED if free < 40 else AMBER,
                f"Free disk on {BASE.anchor or '/'}: {free:.0f} GB (minimum {MIN['disk_gb']} GB)"))
    res.append((OK if is_admin() else RED, "Running as administrator" if is_admin() else
                "Not running as administrator - close and start Setup again with 'Run as administrator'"))
    res.append((RED if pending_reboot() else OK,
                "A restart is pending - restart the server, then run Setup again" if pending_reboot()
                else "No restart pending"))
    for name, port in PORTS.items():
        if port_free(port):
            res.append((OK, f"Port {port} ({name}): free"))
            continue
        who = port_owner(port)       # a port held by the program that belongs on it is fine (nothing is changed)
        expected = {"PostgreSQL": "PostgreSQL", "Metabase": "Metabase", "Print portal": "web server",
                    "HTTPS": "web server", "HTTPS print portal": "web server"}[name]
        if who == expected:
            res.append((OK, f"Port {port} ({name}): {who} already running there - it is used as it is"))
        else:
            res.append((RED, f"Port {port} ({name}): in use by another program ({who or 'unknown'}) - stop that "
                             "program, or send the support bundle"))
    tz = time.strftime("%Z")
    res.append((OK, f"Time zone of this server: {tz}"))
    res += environment_checks()
    if v.get("oracle_host"):
        ok = tcp_reach(v["oracle_host"], v.get("oracle_port", 1521))
        res.append((OK if ok else RED, f"OPERA database {v['oracle_host']}:{v.get('oracle_port', 1521)} "
                                       + ("reachable" if ok else "not reachable - check the firewall")))
    return res


def reg_value(root, path, name):
    try:
        import winreg
        with winreg.OpenKey(getattr(winreg, root), path) as k:
            return winreg.QueryValueEx(k, name)[0]
    except (OSError, ImportError):
        return None


def environment_checks():
    """Things that broke real installs, found here instead of at step 9: 32-bit Windows, a region Oracle's Java
    driver rejects (ORA-12705, e.g. English (Jamaica)), and UAC settings."""
    res = []
    machine = platform.machine().lower()
    res.append((OK if machine in ("amd64", "x86_64", "arm64", "aarch64") else RED,
                f"64-bit Windows ({machine})" if machine in ("amd64", "x86_64", "arm64", "aarch64") else
                f"This Windows is {machine} - Metabase and PostgreSQL need 64-bit Windows"))
    if not WIN:
        return res
    # services and scheduled tasks run as SYSTEM, which uses the default (.DEFAULT) region, not the admin's
    sysloc = reg_value("HKEY_USERS", r".DEFAULT\Control Panel\International", "LocaleName") or "unknown"
    usrloc = reg_value("HKEY_CURRENT_USER", r"Control Panel\International", "LocaleName") or "unknown"
    import metabase_launch as ML
    fixed = any("-Duser.country" in o for o in getattr(ML, "JAVA_OPTS", []))
    common_ok = {"en-US", "en-GB", "en-CA", "en-AU", "fr-FR", "de-DE", "es-ES"}
    odd = [x for x in {sysloc, usrloc} if x not in common_ok and x != "unknown"]
    if odd and not fixed:
        res.append((RED, f"Region {', '.join(odd)}: Oracle's Java driver may refuse it (ORA-12705) and the live "
                         "reports would fail - update the program files (scripts) to this release"))
    else:
        res.append((OK, f"Region: services {sysloc}, this user {usrloc}" + (
            " - Metabase is started with English (US) settings, so Oracle accepts it (avoids ORA-12705)" if odd else "")))
    lua = reg_value("HKEY_LOCAL_MACHINE", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System", "EnableLUA")
    prompt = reg_value("HKEY_LOCAL_MACHINE", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System",
                       "ConsentPromptBehaviorAdmin")
    if lua == 0:
        res.append((AMBER, "User Account Control is off: Setup and the Control Panel run with full rights without "
                           "asking. Allowed, but your security policy may require it on"))
    else:
        res.append((OK, "User Account Control on: the Setup and Control Panel icons ask for administrator approval "
                        + ("(set to approve without a prompt)" if prompt == 0 else "when opened - this is expected")))
    return res


# ------------------------------------------------------------------ stage 1: runtimes (installed by Setup.exe)
def which(*names):
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def stage_runtimes(st, form):
    res = [(OK if sys.version_info >= (3, 10) else RED, f"Python {platform.python_version()}")]
    psql = which("psql") or next((str(p) for p in Path(r"C:\Program Files\PostgreSQL").glob("*/bin/psql.exe")), None) \
        if WIN else which("psql")
    if psql:
        r = run([psql, "--version"])
        res.append((OK, f"PostgreSQL client: {r.stdout.strip()}"))
        st["values"]["psql"] = psql
    else:
        res.append((RED, "PostgreSQL not found - Setup.exe installs it; run Setup again or install it from Prerequisites"))
    import metabase_launch as ML
    javas = [(j, *ML.java_info(j)) for j in ML.java_candidates()]
    good = [j for j, major, x64 in javas if major >= 21 and x64]
    for j, major, x64 in javas:
        if not (major >= 21 and x64):
            res.append((OK, f"Ignored for Metabase: {j} (Java {major or '?'}, {'64' if x64 else '32'}-bit)"))
    res.append((OK, f"Java for Metabase: {good[0]} (64-bit, Java 21+)") if good else
               (RED, "No 64-bit Java 21 found (needed by Metabase) - run Setup again or install Eclipse Temurin 21 "
                     "JRE x64 from https://adoptium.net"))
    caddy = which("caddy") or (str(PREREQ / "caddy.exe") if (PREREQ / "caddy.exe").exists() else None)
    res.append((OK if caddy else AMBER, "HTTPS web server: " + (caddy or "not found (HTTPS stage will need it)")))
    try:
        import oracledb  # noqa: F401
        import psycopg  # noqa: F401
        res.append((OK, "Python libraries (oracledb, psycopg) present"))
    except ImportError as e:
        res.append((RED, f"Python library missing: {e.name}"))
    return res


# ------------------------------------------------------------------ stage 2: organisation and branding
def logo_size(path):
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size
    except Exception:  # noqa: BLE001
        return (0, 0)


def logo_desc(path):
    w, h = logo_size(path)
    kb = Path(path).stat().st_size / 1024 if Path(path).exists() else 0
    return (f"{w} x {h} px, " if w else "") + f"{kb:.0f} KB"


def stage_branding(st, form):
    s = APPSET.load()
    if form.get("organisation"):
        s["organisation"] = form["organisation"].strip()
        s["product"] = (form.get("product") or APPSET.DEFAULT_PRODUCT).strip()
        s["colour"] = (form.get("colour") or APPSET.DEFAULT_COLOUR).strip()
        up = form.get("logo_file")
        if isinstance(up, tuple) and up[1]:          # (file name, bytes) from the Browse button
            name, data = up
            ext = Path(name).suffix.lower()
            if ext not in (".png", ".jpg", ".jpeg") or not (data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff"):
                APPSET.save(s)
                return [(RED, f"{name} is not a PNG or JPG picture - choose another file")]
            if len(data) > 2 * 2 ** 20:
                APPSET.save(s)
                return [(RED, f"{name} is {len(data) / 2 ** 20:.1f} MB - use a logo under 2 MB")]
            BRANDING.mkdir(parents=True, exist_ok=True)
            for old in list(BRANDING.glob("logo.*")) + list(CFG.glob("logo.*")):
                old.unlink()
            dest = BRANDING / f"logo{'.jpg' if ext == '.jpeg' else ext}"
            dest.write_bytes(data)
            (BRANDING / f"original name - {Path(name).name}.txt").write_text(
                f"Uploaded {dt.datetime.now():%Y-%m-%d %H:%M} from {name}\n", encoding="utf-8")
            for old in BRANDING.glob("original name - *.txt"):
                if old.name != f"original name - {Path(name).name}.txt":
                    old.unlink()
            s["logo"] = str(dest)
        if form.get("logo_remove") == "on":
            s["logo"] = ""
        APPSET.save(s)
    if not (s.get("organisation") or "").strip():
        return [(RED, "Type your organisation's name (as it should appear on reports) and press the button")]
    res = [(OK, f"Organisation: {s['organisation']} · product name: {s['product']} · colour {s['colour']}"),
           (OK, f"Metabase collections will be named '{APPSET.reports_collection()}' and '{APPSET.analytics_collection()}'")]
    if s.get("logo"):
        if not Path(s["logo"]).exists():
            res.append((RED, f"Logo file missing: {s['logo']} - choose it again"))
        else:
            res.append((OK, f"Logo saved in {s['logo']} ({logo_desc(s['logo'])})"))
            w, h = logo_size(s["logo"])
            if w and w < 300:
                res.append((OK, f"Tip: the logo is {w} pixels wide - a 600 x 150 pixel version prints sharper"))
            elif w and h and w / h < 1.5:
                res.append((OK, "Tip: square or tall logos print small in the 1.6 x 0.3 inch corner - a wide version looks better"))
    else:
        res.append((OK, "No logo - reports show the organisation name only (a logo can be added later)"))
    return res


# ------------------------------------------------------------------ stage 3: analytics database
def pg(user, password, db="postgres", host="localhost", port=5432):
    import psycopg
    return psycopg.connect(host=host, port=int(port), user=user, password=password, dbname=db, autocommit=True)


OWNER_FIX = """
DO $$
DECLARE r record; n int := 0;
BEGIN
  IF (SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()) <> 'metabase_app' THEN
    EXECUTE 'ALTER DATABASE ' || quote_ident(current_database()) || ' OWNER TO metabase_app'; n := n + 1;
  END IF;
  FOR r IN SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema'
                                              AND pg_get_userbyid(nspowner) <> 'metabase_app' LOOP
    EXECUTE format('ALTER SCHEMA %I OWNER TO metabase_app', r.nspname); n := n + 1;
  END LOOP;
  FOR r IN SELECT c.relkind, n2.nspname, c.relname FROM pg_class c JOIN pg_namespace n2 ON n2.oid = c.relnamespace
           WHERE n2.nspname NOT LIKE 'pg\\_%' AND n2.nspname <> 'information_schema' AND c.relkind IN ('r','v','m','S','p')
             AND pg_get_userbyid(c.relowner) <> 'metabase_app'
             AND NOT (c.relkind = 'S' AND EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype IN ('a','i')))
             AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e') LOOP
    EXECUTE format(CASE r.relkind WHEN 'S' THEN 'ALTER SEQUENCE %I.%I OWNER TO metabase_app'
                                  WHEN 'v' THEN 'ALTER VIEW %I.%I OWNER TO metabase_app'
                                  WHEN 'm' THEN 'ALTER MATERIALIZED VIEW %I.%I OWNER TO metabase_app'
                                  ELSE 'ALTER TABLE %I.%I OWNER TO metabase_app' END, r.nspname, r.relname);
    n := n + 1;
  END LOOP;
  FOR r IN SELECT p.oid::regprocedure AS sig, p.prokind FROM pg_proc p JOIN pg_namespace n2 ON n2.oid = p.pronamespace
           WHERE n2.nspname NOT LIKE 'pg\\_%' AND n2.nspname <> 'information_schema' AND p.prokind IN ('f','p')
             AND pg_get_userbyid(p.proowner) <> 'metabase_app'
             AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e') LOOP
    EXECUTE format(CASE r.prokind WHEN 'p' THEN 'ALTER PROCEDURE %s OWNER TO metabase_app'
                                  ELSE 'ALTER FUNCTION %s OWNER TO metabase_app' END, r.sig);
    n := n + 1;
  END LOOP;
  PERFORM set_config('aedn.mb_owner_fixed', n::text, false);
END $$;
"""


def stage_database(st, form):
    v = st["values"]
    host = form.get("pg_host") or v.get("pg_host") or "localhost"
    port = form.get("pg_port") or v.get("pg_port") or "5432"
    if form.get("pg_super"):
        SS.set("PG_SUPERUSER_PASSWORD", form["pg_super"])
    sup = SS.get("PG_SUPERUSER_PASSWORD")
    if not sup:
        return [(RED, "Type the PostgreSQL administrator (postgres) password set during installation")]
    v.update(pg_host=host, pg_port=port)
    res = []
    from psycopg import sql as Q      # a password cannot be a bind parameter in CREATE/ALTER ROLE
    try:
        with pg("postgres", sup, host=host, port=port) as c:
            ver = c.execute("SHOW server_version").fetchone()[0]
            res.append((OK, f"PostgreSQL {ver} answers on {host}:{port}"))
            if int(ver.split(".")[0]) < 15 and APPSET.multi_property():
                res.append((RED, "Several properties need PostgreSQL 15 or later"))
            # upgrade safety net: existing databases are backed up, and the backup proven restorable, BEFORE this
            # step changes anything in them (accounts, SQL 00/01). Done once per install.
            has_data = c.execute("SELECT 1 FROM pg_database WHERE datname = 'opera_analytics'").fetchone()
            if has_data and not v.get("pre_upgrade_backup"):
                # as the administrator just proven above: the program's own account (opera_etl) may still have a
                # password the store does not know (8.x kept it in .env); this step sets it right after the backup
                r = py("backup.py", "--test-restore", "--tag", "pre-upgrade", "--as-admin", timeout=7200,
                       env={"PG_HOST": host, "PG_PORT": str(port), "PG_DATABASE": "opera_analytics"})
                last = ((r.stdout or "").strip().splitlines() or [""])[-1]
                if r.returncode != 0:
                    return res + [(RED, "Safety backup of the existing databases failed, so nothing was changed: "
                                        + ((r.stderr or r.stdout or "").strip().splitlines() or ["no output"])[-1][:300]
                                        + " - fix it (support bundle if unsure) and press the button again")]
                v["pre_upgrade_backup"] = f"{dt.datetime.now():%Y-%m-%d %H:%M} {last[:250]}"
                res.append((OK, f"Existing databases backed up and test-restored before any change: {last[:300]}"))
            elif v.get("pre_upgrade_backup"):
                res.append((OK, f"Safety backup before changes: {v['pre_upgrade_backup'][:200]}"))
            for role, name in (("opera_etl", "PG_PASSWORD"), ("metabase_user", "REPORTS_DB_PASSWORD")):
                pw = SS.get(name) or secrets.token_urlsafe(24)
                exists = c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
                c.execute(Q.SQL("{} ROLE {} LOGIN PASSWORD {}").format(Q.SQL("ALTER" if exists else "CREATE"),
                                                                       Q.Identifier(role), Q.Literal(pw)))
                SS.set(name, pw)
            if not c.execute("SELECT 1 FROM pg_database WHERE datname = 'opera_analytics'").fetchone():
                c.execute("CREATE DATABASE opera_analytics OWNER opera_etl")
                res.append((OK, "Database opera_analytics created"))
            # Metabase's own application database (dashboards, users) - separate from the warehouse
            pw = SS.get("METABASE_APP_DB_PASSWORD") or secrets.token_urlsafe(24)
            exists = c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'metabase_app'").fetchone()
            c.execute(Q.SQL("{} ROLE metabase_app LOGIN PASSWORD {}").format(
                Q.SQL("ALTER" if exists else "CREATE"), Q.Literal(pw)))
            SS.set("METABASE_APP_DB_PASSWORD", pw)
            if not c.execute("SELECT 1 FROM pg_database WHERE datname = 'metabase_app_db'").fetchone():
                c.execute("CREATE DATABASE metabase_app_db OWNER metabase_app ENCODING 'UTF8' TEMPLATE template0")
                res.append((OK, "Metabase application database metabase_app_db created"))
        # upgrade: an older install may have made Metabase's database under another account; Metabase now signs in as
        # metabase_app, so it must own its database and every table in it (otherwise its checks fail)
        with pg("postgres", sup, "metabase_app_db", host, port) as c:
            todo = c.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                             "WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema' "
                             "AND c.relkind IN ('r','v','m','p') AND pg_get_userbyid(c.relowner) <> 'metabase_app'").fetchone()[0]
            if todo:
                # changing a table's owner waits for everyone using it: stop Metabase first (the Metabase step starts it
                # again), and never wait longer than a minute
                if WIN and metabase_running():
                    run(["schtasks", "/end", "/tn", MB_TASK])
                    run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name LIKE 'java%'\" | "
                         "Where-Object { $_.CommandLine -like '*metabase.jar*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"])
                    time.sleep(3)
                c.execute("SET lock_timeout = '60s'")
                try:
                    c.execute(OWNER_FIX)
                except Exception as e:  # noqa: BLE001
                    return res + [(RED, f"Metabase's database is in use, so its tables could not be handed to metabase_app "
                                        f"({str(e)[:150]}). Control Panel > Metabase > Stop, then press the button again.")]
                n = int(c.execute("SELECT current_setting('aedn.mb_owner_fixed')").fetchone()[0])
                res.append((OK, f"Metabase's database: {n} objects made by an older version now belong to metabase_app"))
        with pg("postgres", sup, "opera_analytics", host, port) as c:
            import schema_catchup   # tables an older version made: add the columns this version uses first
            for f in ("00_pg_foundation.sql", "01_pg_verify_and_setup.sql"):
                text = (HERE.parent / "sql" / f).read_text(encoding="utf-8")
                schema_catchup.catch_up(c, text)
                c.execute(text)
        # upgrade: objects an older version made under another account (8.x made some as postgres) are handed to the
        # loader account, which owns everything in a new install - otherwise its loads and the backup fail with
        # "permission denied" (e.g. for sequence refresh_settings_setting_id_seq)
        with pg("postgres", sup, "opera_analytics", host, port) as c:
            c.execute("SET lock_timeout = '60s'")
            try:
                c.execute(OWNER_FIX.replace("metabase_app", "opera_etl"))
                n = int(c.execute("SELECT current_setting('aedn.mb_owner_fixed')").fetchone()[0])
                if n:
                    res.append((OK, f"Warehouse: {n} objects made by an older version now belong to opera_etl"))
            except Exception as e:  # noqa: BLE001
                res.append((AMBER, f"Warehouse objects are in use (a load is running?) - press the button again in a "
                                   f"few minutes ({str(e).splitlines()[0][:120]})"))
        env_set(PG_HOST=host, PG_PORT=port, PG_DATABASE="opera_analytics", PG_USER="opera_etl")
        with pg("opera_etl", SS.get("PG_PASSWORD"), "opera_analytics", host, port) as c:
            c.execute("SELECT 1")
        res.append((OK, f"Loader account opera_etl connects; passwords kept in {SS.where()}"))
        with pg("metabase_user", SS.get("REPORTS_DB_PASSWORD"), "opera_analytics", host, port) as c:
            try:
                c.execute("CREATE TABLE hotel.wizard_write_test (x int)")
                c.execute("DROP TABLE hotel.wizard_write_test")
                res.append((RED, "The reports account can create tables - it must be read-only"))
            except Exception:  # noqa: BLE001 - expected: permission denied
                res.append((OK, "Reports account metabase_user connects and cannot write"))
    except Exception as e:  # noqa: BLE001
        res.append((RED, f"Database step failed: {str(e).splitlines()[0][:300]}"))
    return res


# ------------------------------------------------------------------ stage 4: OPERA read-only link
WRITE_PRIVS = ("INSERT", "UPDATE", "DELETE", "ALTER", "DROP", "CREATE", "EXECUTE ANY", "GRANT")


def oracle_version_tuple(text):
    import re
    m = re.search(r"(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def stage_opera(st, form):
    v = st["values"]
    for k in ("oracle_host", "oracle_port", "oracle_service", "oracle_user"):
        if form.get(k):
            v[k] = form[k].strip()
    if form.get("oracle_password"):
        SS.set("ORACLE_PASSWORD", form["oracle_password"])
    if not all(v.get(k) for k in ("oracle_host", "oracle_port", "oracle_service", "oracle_user")):
        return [(RED, "Fill in the OPERA database host, port, service name and read-only account")]
    env_set(ORACLE_HOST=v["oracle_host"], ORACLE_PORT=v["oracle_port"], ORACLE_SERVICE=v["oracle_service"],
            ORACLE_USER=v["oracle_user"])
    if not tcp_reach(v["oracle_host"], v["oracle_port"]):
        return [(RED, f"Cannot reach {v['oracle_host']}:{v['oracle_port']} - check the firewall and the listener")]
    import oracledb
    res = []
    ic = next((p for p in [Path(os.getenv("ORACLE_CLIENT_DIR", "") or "x"), *PREREQ.glob("instantclient*")]
               if p.is_dir()), None)
    dsn = f"{v['oracle_host']}:{int(v['oracle_port'])}/{v['oracle_service']}"
    try:
        try:
            conn = oracledb.connect(user=v["oracle_user"], password=SS.get("ORACLE_PASSWORD"), dsn=dsn)
            mode = "Thin (no Oracle software needed)"
        except oracledb.Error as e:
            if "DPY-3010" not in str(e) and "DPY-3015" not in str(e):   # not "version not supported in Thin"
                raise
            if not ic:
                return [(RED, "This OPERA database is older than Oracle 12.1 and needs Oracle Instant Client 19: "
                              "download 'Basic Light, Windows x64' from https://www.oracle.com/database/technologies/"
                              "instant-client/winx64-64-downloads.html, unzip it into the Prerequisites folder, "
                              "then run this check again")]
            oracledb.init_oracle_client(lib_dir=str(ic))
            env_set(ORACLE_CLIENT_DIR=str(ic))
            conn = oracledb.connect(user=v["oracle_user"], password=SS.get("ORACLE_PASSWORD"), dsn=dsn)
            mode = f"Thick, Instant Client in {ic}"
        with conn, conn.cursor() as c:
            c.execute("SELECT version FROM product_component_version WHERE product LIKE 'Oracle Database%'")
            row = c.fetchone()
            ver = row[0] if row else conn.version
            v["oracle_version"] = ver
            res.append((OK, f"Connected to Oracle {ver} - {mode}"))
            c.execute("SELECT privilege FROM session_privs")
            bad = [p for (p,) in c.fetchall() if p.startswith(WRITE_PRIVS) and p not in ("CREATE SESSION",)]
            # rights GIVEN TO this account on other schemas' objects. user_tab_privs also lists rights ON the account
            # itself (Oracle 12c+ grants INHERIT PRIVILEGES on every new user to PUBLIC) - those are not write rights.
            c.execute("SELECT privilege, owner, table_name FROM user_tab_privs WHERE grantee = USER AND owner <> USER "
                      "AND privilege NOT IN ('SELECT', 'READ', 'INHERIT PRIVILEGES', 'INHERIT REMOTE PRIVILEGES')")
            bad += [f"{p} on {o}.{t}" for p, o, t in c.fetchall()]
            res.append((RED, "The OPERA account can change data: " + ", ".join(bad[:8]) + " - the DBA must remove "
                             "these rights (DBA kit: 03_verify.sql lists them)") if bad
                       else (OK, "Read-only confirmed: the account holds no right to change OPERA"))
            need = ["RESERVATION_NAME", "RESERVATION_DAILY_ELEMENTS", "RESERVATION_DAILY_ELEMENT_NAME",
                    "BUSINESSDATE", "RESERVATION_STAT_DAILY"]
            c.execute("SELECT table_name FROM all_tables WHERE owner = 'OPERA' UNION "
                      "SELECT view_name FROM all_views WHERE owner = 'OPERA'")
            have = {r[0] for r in c.fetchall()}
            miss = [t for t in need if t not in have]
            res.append((RED, "Tables not readable yet: " + ", ".join(miss) + " - the DBA runs "
                             "dba_kit\\02_grants_and_views.sql, then 03_verify.sql") if miss else
                       (OK, f"All required OPERA tables readable ({len(have)} objects visible)"))
            for opt in ("V_ANALYTICS_GUEST", "V_ANALYTICS_BIRTHDAYS"):
                if opt not in have:
                    res.append((AMBER, f"Optional view {opt} missing - guest names in live lists / duplicate-profile "
                                       f"matching will be limited (DBA kit step 2, options G and B)"))
        jdbc = next(PREREQ.glob("ojdbc*.jar"), None)
        if oracle_version_tuple(ver) >= (19, 0):
            res.append((OK if jdbc else RED, f"Oracle JDBC driver for Metabase: {jdbc.name if jdbc else 'missing - put ojdbc8.jar (19c) in the Prerequisites folder'}"))
        elif oracle_version_tuple(ver) >= (12, 1):
            res.append((OK if jdbc else RED,
                        f"Oracle 12.x: Metabase uses the 19c JDBC driver ({jdbc.name if jdbc else 'missing'}); it works "
                        "with 12.2 - step 9 proves it by connecting Metabase to OPERA" if jdbc else
                        "Oracle JDBC driver missing - put ojdbc8.jar (19c) in the Prerequisites folder"))
        else:
            res.append((AMBER, "Oracle 11.2: Metabase cannot show live OPERA reports; they run through the Print portal"))
    except Exception as e:  # noqa: BLE001
        res.append((RED, f"OPERA connection failed: {str(e).splitlines()[0][:300]}"))
    return res


# ------------------------------------------------------------------ stage 5: properties
def oracle():
    import common
    try:
        return common.oracle_connect()
    except SystemExit as e:          # missing settings: report it on the page instead of stopping the wizard
        raise RuntimeError(str(e)) from None


def stage_properties(st, form):
    res = []
    try:
        with oracle() as conn, conn.cursor() as c:
            c.execute("SELECT resort, MAX(business_date), MIN(business_date) FROM OPERA.BUSINESSDATE GROUP BY resort "
                      "ORDER BY resort")
            found = [(r, b, f) for r, b, f in c.fetchall()]
            names = {}
            try:
                c.execute("SELECT resort, name FROM OPERA.RESORT")
                names = dict(c.fetchall())
            except Exception:  # noqa: BLE001 - optional
                pass
        st["values"]["opera_properties"] = [{"code": r, "name": names.get(r) or r, "open": str(b)[:10],
                                             "first": str(f)[:10]} for r, b, f in found]
    except Exception as e:  # noqa: BLE001
        return [(RED, f"Could not list the OPERA properties: {str(e).splitlines()[0][:300]}")]
    if form.get("props_table"):        # the table on the page: ticked properties, main one first
        ticked = [k[5:] for k in form if k.startswith("pick_") and form[k] == "on"]
        main = form.get("default") if form.get("default") in ticked else (ticked[0] if ticked else None)
        if not ticked:
            return [(RED, "Tick at least one property")]
        form = dict(form, pick=",".join([main] + [c for c in ticked if c != main]))
    if form.get("pick"):
        picked = [x.strip().upper() for x in form.get("pick", "").split(",") if x.strip()]
        s = APPSET.load()
        old = {p["code"]: p for p in s["properties"]}
        props = []
        for code in picked:
            p = old.get(code, {"code": code})
            p["name"] = form.get(f"name_{code}") or p.get("name") or names.get(code) or code
            p["fiscal_start_month"] = int(form.get(f"fy_{code}") or p.get("fiscal_start_month") or APPSET.fiscal_start_month())
            p["fiscal_label"] = form.get(f"fyl_{code}") if form.get(f"fyl_{code}") in ("start", "end") else \
                p.get("fiscal_label", "start")
            p["currency"] = form.get(f"cur_{code}") or p.get("currency") or "USD"
            p["time_zone"] = form.get(f"tz_{code}") or p.get("time_zone") or "UTC"
            p["holiday_countries"] = [x.strip().upper() for x in (form.get(f"hol_{code}") or
                                      ",".join(p.get("holiday_countries", []))).split(",") if x.strip()]
            if (form.get(f"rooms_{code}") or "").strip().isdigit():
                p["total_rooms"] = int(form[f"rooms_{code}"])
            p["active"] = True
            props.append(p)
        s["properties"] = props
        s["default_property"] = picked[0] if picked else s.get("default_property")
        APPSET.save(s)
    res.append((OK, "OPERA properties: " + ", ".join(f"{p['code']} ({p['name']})" for p in st["values"]["opera_properties"])))
    chosen = APPSET.codes()
    unknown = [c for c in chosen if c not in {p["code"] for p in st["values"]["opera_properties"]}]
    if unknown:
        res.append((RED, f"Not found in OPERA: {', '.join(unknown)}"))
    try:
        with oracle() as conn, conn.cursor() as c:
            for code in chosen:          # rooms to sell: real rooms in OPERA (no pseudo rooms, no meeting rooms)
                try:
                    c.execute("SELECT COUNT(*) FROM OPERA.ROOM WHERE resort = :r AND NVL(pseudo_yn, 'N') <> 'Y' "
                              "AND NVL(meetingroom_yn, 'N') <> 'Y'", r=code)
                    n_rooms = c.fetchone()[0]
                except Exception:  # noqa: BLE001
                    n_rooms = None
                for op in st["values"].get("opera_properties", []):
                    if op["code"] == code:
                        op["rooms"] = n_rooms
                s2 = APPSET.load()
                for pp in s2["properties"]:
                    if pp["code"] == code and not pp.get("total_rooms") and n_rooms:
                        pp["total_rooms"] = n_rooms          # suggestion from OPERA; can be changed in the table
                APPSET.save(s2)
                c.execute("SELECT COUNT(*) FROM OPERA.RESERVATION_NAME WHERE resort = :r AND TRUNC_BEGIN_DATE = "
                          "(SELECT MAX(business_date) FROM OPERA.BUSINESSDATE WHERE resort = :r)", r=code)
                n = c.fetchone()[0]
                res.append((OK, f"{code} {APPSET.prop_name(code)}: {n} reservation records arriving on its business "
                                f"date read · {APPSET.fy_text(code)}, this year {APPSET.fy_label(dt.date.today(), code)}"))
    except Exception as e:  # noqa: BLE001
        res.append((RED, f"Sample read failed: {str(e).splitlines()[0][:300]}"))
    res += save_room_counts()
    return res


def save_room_counts():
    """Rooms to sell per property -> administration.property_settings, which every occupancy figure divides by.
    (8.x servers had it typed in by hand; without it the dashboard and occupancy reports stay empty.)"""
    out = []
    missing = [p["code"] for p in APPSET.properties() if not p.get("total_rooms")]
    if missing:
        out.append((RED, f"Rooms to sell missing for {', '.join(missing)} - type it in the table (occupancy needs it)"))
    sup = _try(lambda: SS.get("PG_SUPERUSER_PASSWORD"))
    if not sup:
        return out + [(AMBER, "Rooms to sell not written to the warehouse yet: the PostgreSQL administrator password "
                              "is not saved (step 4)")]
    try:
        with pg("postgres", sup, "opera_analytics", os.getenv("PG_HOST", "localhost"), os.getenv("PG_PORT", "5432")) as c:
            if not c.execute("SELECT to_regclass('administration.property_settings')").fetchone()[0]:
                return out          # the database is created in step 4; this runs again then
            c.execute("GRANT SELECT, INSERT, UPDATE ON administration.property_settings TO opera_etl")
            changed = False
            for p in APPSET.properties():
                if not p.get("total_rooms"):
                    continue
                old = c.execute("SELECT total_rooms FROM administration.property_settings WHERE resort = %s",
                                (p["code"],)).fetchone()
                c.execute("INSERT INTO administration.property_settings (resort, property_name, total_rooms) "
                          "VALUES (%s, %s, %s) ON CONFLICT (resort) DO UPDATE SET property_name = EXCLUDED.property_name, "
                          "total_rooms = EXCLUDED.total_rooms, updated_at = now()",
                          (p["code"], p["name"], int(p["total_rooms"])))
                changed = changed or not old or old[0] != int(p["total_rooms"])
                out.append((OK, f"{p['code']}: {p['total_rooms']} rooms to sell - used for occupancy, ADR and RevPAR"))
            has_data = c.execute("SELECT to_regclass('hotel.daily_actuals') IS NOT NULL").fetchone()[0]
        if changed and has_data and not JOBS.get("refresh", {}).get("running"):
            JOBS["refresh"] = {"running": True}

            def go():
                py("build_forecast.py", "--no-ddl", "--quiet", timeout=7200)
                JOBS["refresh"]["running"] = False
            threading.Thread(target=go, daemon=True).start()
            out.append((OK, "Figures are being recalculated with the room count in the background (5-15 minutes); "
                            "the dashboard fills in when it finishes"))
    except Exception as e:  # noqa: BLE001
        out.append((RED, f"Could not write rooms to sell to the warehouse: {str(e).splitlines()[0][:200]}"))
    return out


# ------------------------------------------------------------------ stage 6: history and size
BYTES_PER_RES = 15000     # whole warehouse per reservation record: measured on a 280-room resort (2.18 GB for 150,532)


def stage_history(st, form):
    v = st["values"]
    if form.get("history"):
        v["history"] = form["history"]
    choice = v.get("history", "all")      # decision: load everything OPERA has unless the admin picks less
    counts = {}
    try:
        with oracle() as conn, conn.cursor() as c:
            for code in APPSET.codes():
                c.execute("SELECT EXTRACT(YEAR FROM TRUNC_BEGIN_DATE), COUNT(*) FROM OPERA.RESERVATION_NAME "
                          "WHERE resort = :r GROUP BY EXTRACT(YEAR FROM TRUNC_BEGIN_DATE)", r=code)
                counts[code] = {int(y): n for y, n in c.fetchall() if y}
    except Exception as e:  # noqa: BLE001
        return [(RED, f"Could not count OPERA records: {str(e).splitlines()[0][:300]}")]
    this = dt.date.today().year
    first = {c: min(y) for c, y in counts.items() if y}
    start = {c: {"2y": this - 2, "3y": this - 3, "5y": this - 5, "all": first.get(c, this)}.get(choice, this - 3)
             for c in counts}
    if choice.startswith("from:"):
        start = {c: int(choice[5:9]) for c in counts}
    recs = sum(n for c, ys in counts.items() for y, n in ys.items() if y >= start[c])
    per_year = sum(ys.get(this - 1, 0) for ys in counts.values())
    gb = recs * BYTES_PER_RES / 2 ** 30
    grow = per_year * BYTES_PER_RES / 2 ** 30
    copies = int(v.get("backup_copies", 14))
    backup_gb = gb * 0.3 * copies
    free = shutil.disk_usage(BASE.anchor or "/").free / 2 ** 30
    need = gb * 2 + 10 + (0 if v.get("backup_dir") else backup_gb)
    v["size_estimate_gb"] = round(gb, 2)
    res = [(OK, f"OPERA has data from {', '.join(f'{c} {y}' for c, y in first.items())}; loading from "
                f"{', '.join(f'{c} {y}' for c, y in start.items())} = {recs:,} reservation records")]
    res.append((OK, f"Estimated analytics database: {gb:.1f} GB now, about {grow:.2f} GB more per year; "
                    f"backups about {backup_gb:.1f} GB for {copies} copies"))
    res.append((OK if free >= need else RED, f"Free space {free:.0f} GB against about {need:.0f} GB needed"))
    if free >= need and free < need + grow * 2:
        res.append((AMBER, "The disk fills within about 2 years at this growth - plan more space"))
    for code, y in start.items():
        s = APPSET.load()
        for p in s["properties"]:
            if p["code"] == code:
                p["history_from"] = f"{y}-01-01"
        APPSET.save(s)
    if choice in ("2y",):
        res.append((AMBER, "Two years is enough for last-year comparisons; loyalty and the forecast improve with more"))
    return res


def review_html(st):
    """Step 8: one look at everything the first load will use, before it runs for hours."""
    v = st["values"]
    title = dict((s, t) for s, t, _f in STAGES)
    rows = [("Organisation", APPSET.org_name(), "3"),
            ("Analytics database", f"{v.get('pg_host', 'localhost')}:{v.get('pg_port', 5432)} / opera_analytics", "4"),
            ("OPERA (read-only)", f"{v.get('oracle_user', '')} @ {v.get('oracle_host', '')}:{v.get('oracle_port', '')}/"
                                  f"{v.get('oracle_service', '')}", "5")]
    for p in APPSET.properties():
        rows.append((f"Property {p['code']}", f"{p['name']} · rooms to sell: {p.get('total_rooms') or 'NOT SET'} · "
                                              f"history from {str(p.get('history_from') or 'all')[:4]}", "6"))
    if v.get("size_estimate_gb") is not None:
        rows.append(("Estimated size", f"about {v['size_estimate_gb']} GB", "7"))
    trs = "".join(f"<tr><td>{html.escape(a)}</td><td>{html.escape(str(b))}</td>"
                  f"<td><a href='/?s={int(s) - 1}'>change (step {s}: {html.escape(title[str(int(s) - 1)])})</a></td></tr>"
                  for a, b, s in rows)
    return ("<div class='found'><b>Before the load starts</b> - the load runs for hours, so check these once:"
            f"<table class='rev'>{trs}</table><label><input type='checkbox' name='reviewed' value='1' required> "
            "These settings are right</label></div>")


# ------------------------------------------------------------------ stage 7: first data load (background, resumable)
JOBS = {}
BUSY = "busy"                          # a long job is running: not a warning, just "please wait"
LOAD_FILE = CFG / "first_load.json"    # progress of the first load; survives closing the wizard (resume)


def load_progress():
    if JOBS.get("load", {}).get("progress"):
        return JOBS["load"]["progress"]
    try:
        return json.loads(LOAD_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_json_safely(path, data):
    """Windows refuses to replace a file another program has open for a moment (the page reading it, antivirus):
    retry instead of letting the background job die."""
    text = json.dumps(data, indent=1)
    tmp = path.with_suffix(".tmp")
    for attempt in range(10):
        try:
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
            return
        except OSError:
            try:                              # replace refused (WinError 5): overwrite the file in place instead
                path.write_text(text, encoding="utf-8")
                return
            except OSError:
                time.sleep(0.3 * (attempt + 1))
    log(f"could not write {path} (progress kept in memory)")


def save_progress(pr):
    JOBS.setdefault("load", {})["progress"] = pr      # the page reads this copy; the file is for resuming
    write_json_safely(LOAD_FILE, pr)


def load_steps():
    """The first load: everything the daily refresh loads, with history, in an order that works on an empty database
    (every staging table exists before build_forecast creates the views; key events and group reconciliation need
    tables made by those views). Labels of steps already done are kept, so a re-run only does what is missing."""
    steps = []
    fy_ly = f"{dt.date.today().year - 2}-01-01"          # finance and Manager Report lines: this and last year
    for code in APPSET.codes():
        frm = APPSET.prop(code).get("history_from") or f"{dt.date.today().year - 3}-01-01"
        env = {"OPERA_RESORT_RUN": code}
        fin = max(frm, fy_ly)
        steps += [(f"{code}: night-audit statistics from {frm[:4]}", ("extract_stat_daily.py", "--from", frm), env),
                  (f"{code}: reservations from {frm[:4]}", ("extract_guest_history.py", "--since", frm), env),
                  (f"{code}: bookings on the books", ("extract_otb.py",), env),
                  (f"{code}: rooms and room types", ("extract_rooms.py",), env),
                  (f"{code}: group blocks", ("extract_blocks.py",), env),
                  (f"{code}: rate codes", ("extract_rates.py",), env),
                  (f"{code}: revenue by transaction code from {fin[:4]}", ("extract_finance.py", "--from", fin), env),
                  (f"{code}: Manager Report lines from {fin[:4]}", ("extract_rep_manager.py", "--from", fin), env)]
    steps += [("Travel agents and companies", ("extract_accounts.py",), {}),
              ("Warehouse views (all reports and dashboards) and forecast", ("build_forecast.py",), {})]
    for code in APPSET.codes():
        env = {"OPERA_RESORT_RUN": code}
        steps += [(f"{code}: room key history", ("extract_key_events.py",), env),
                  (f"{code}: group reconciliation figures", ("extract_group_recon.py",), env)]
    steps += [("Final refresh of all figures", ("build_forecast.py", "--no-ddl", "--quiet"), {})]
    return steps


def start_load():
    """Run the load steps in a background thread; finished steps are skipped (resume after an interruption)."""
    if JOBS.get("load", {}).get("running"):
        return
    steps = load_steps()
    pr = load_progress()
    labels = [x[0] for x in steps]
    done = {k: v for k, v in pr.get("done", {}).items() if k in labels}    # finished steps are not repeated
    pr = {"labels": [x[0] for x in steps], "done": done, "failed": {}, "current": None,
          "started": pr.get("started") or time.time(), "run_started": time.time(), "finished": None}
    todo = [x for x in steps if x[0] not in done]
    if todo:                                           # shown at once, before the thread starts
        pr["current"], pr["current_since"] = todo[0][0], time.time()
    JOBS["load"] = {"running": True, "progress": pr}
    save_progress(pr)

    def go():
        try:
            for label, argv, env in steps:
                if label in pr["done"]:
                    continue
                pr["current"], pr["current_since"] = label, time.time()
                save_progress(pr)
                t0 = time.time()
                r = py(*argv, env=env)
                if r.returncode == 0:
                    pr["done"][label] = round(time.time() - t0)
                else:
                    lines = [ln for ln in (r.stderr or r.stdout or "").strip().splitlines() if ln.strip()]
                    pr["failed"][label] = (lines[-1] if lines else f"exit code {r.returncode}")[:300]
                save_progress(pr)
        except Exception as e:  # noqa: BLE001 - never leave the page waiting forever
            log(f"first load stopped: {e!r}")
            pr["failed"][pr.get("current") or "first load"] = f"stopped: {str(e)[:250]}"
        pr["current"], pr["finished"] = None, time.time()
        save_progress(pr)
        JOBS["load"]["running"] = False
    threading.Thread(target=go, daemon=True).start()


def mins(sec):
    sec = int(sec or 0)
    return f"{sec // 3600} h {sec % 3600 // 60} min" if sec >= 3600 else f"{sec // 60} min {sec % 60} s" if sec >= 60 else f"{sec} s"


def existing_data():
    """{property: (first arrival, last arrival, reservations)} already in the warehouse."""
    import common
    try:
        conn = common.pg_connect()
    except SystemExit as e:
        raise RuntimeError(str(e)) from None
    with conn as c, c.cursor() as cur:
        cur.execute("SELECT resort, min(arrival_date), max(arrival_date), count(*) FROM staging.opera_reservations "
                    "GROUP BY resort")
        return {r: (a, b, n) for r, a, b, n in cur.fetchall()}


def stage_first_load(st, form):
    running = JOBS.get("load", {}).get("running")
    if form.get("keep") and not running:        # an earlier install already loaded the history: keep it
        have = _try(existing_data, {}) or {}
        missing = [c for c in APPSET.codes() if c not in have]
        if missing:
            return [(RED, f"No data loaded yet for {', '.join(missing)} - run the first load instead")]
        return [(OK, f"Kept the data already loaded: {c} {a:%b %Y} - {b:%b %Y}, {n:,} reservations "
                     "(the 15-minute refresh keeps it current)") for c, (a, b, n) in have.items() if c in APPSET.codes()]
    pr0 = load_progress()
    missing_steps = [lb for lb, _a, _e in load_steps() if lb not in pr0.get("done", {})]
    if form.get("start") and not running and not pr0.get("labels") and not form.get("reviewed"):
        return [(RED, "Check the settings in 'Before the load starts' and tick 'These settings are right' - the load "
                      "takes hours, so a wrong property or room count is best caught now")]
    if form.get("start") and not running and (missing_steps or not pr0.get("labels")):
        start_load()
        running = True
    pr = load_progress()
    labels = pr.get("labels", [])
    if not labels:
        return [(RED, "Not started yet - press 'Start the first load'.")]
    done, failed = pr.get("done", {}), pr.get("failed", {})
    if running:
        res = [(BUSY, f"Step {len(done) + len(failed) + 1} of {len(labels)}: {pr.get('current') or 'starting'} "
                      f"(running {mins(time.time() - pr.get('current_since', time.time()))})")]
        res += [(OK, f"{lb} - done in {mins(done[lb])}") for lb in labels if lb in done]
        res += [(RED, f"{lb} - failed: {failed[lb]}") for lb in labels if lb in failed]
        return res
    if not pr.get("finished"):
        return [(RED, f"The load was interrupted after {len(done)} of {len(labels)} steps (the wizard was closed or the "
                      "server restarted). Press 'Continue the load' - finished steps are not repeated.")]
    res = [(OK, f"{lb} - done in {mins(done[lb])}") for lb in labels if lb in done]
    res += [(RED, f"{lb} - failed: {failed[lb]} (press 'Continue the load' to retry the failed steps)")
            for lb in labels if lb in failed]
    res.insert(0, (OK if not failed else RED, f"{len(done)} of {len(labels)} load steps finished"
                                              + (f" - this run took {mins(pr['finished'] - pr['run_started'])}"
                                                 if pr.get("run_started") else "")))
    # spot check: one month per property, OPERA against the warehouse
    try:
        import common
        m = (dt.date.today().replace(day=1) - dt.timedelta(days=40)).replace(day=1)
        m2 = (m + dt.timedelta(days=32)).replace(day=1)
        try:
            pgc = common.pg_connect()
        except SystemExit as e:
            raise RuntimeError(str(e)) from None
        with oracle() as o, o.cursor() as oc, pgc as p, p.cursor() as pc:
            for code in APPSET.codes():
                oc.execute("SELECT COUNT(*) FROM OPERA.RESERVATION_NAME WHERE resort = :r AND TRUNC_BEGIN_DATE >= :a "
                           "AND TRUNC_BEGIN_DATE < :b", r=code, a=m, b=m2)
                pc.execute("SELECT COUNT(*) FROM staging.opera_reservations WHERE resort = %s AND arrival_date >= %s "
                           "AND arrival_date < %s", (code, m, m2))
                a, b = oc.fetchone()[0], pc.fetchone()[0]
                res.append((OK if a == b else RED, f"{code} {m:%b %Y}: OPERA {a:,} reservation records, warehouse {b:,}"))
            pc.execute("SELECT pg_database_size(current_database())")
            size = pc.fetchone()[0] / 2 ** 30
            res.append((OK, f"Analytics database size after the load: {size:.2f} GB (estimate was "
                            f"{st['values'].get('size_estimate_gb', '?')} GB)"))
    except Exception as e:  # noqa: BLE001
        res.append((RED, f"Spot check failed: {str(e).splitlines()[0][:300]}"))
    return res


# ------------------------------------------------------------------ stage 8: Metabase
def mb(method, path, body=None, key=None, session=None):
    import urllib.request
    req = urllib.request.Request(f"http://127.0.0.1:3000{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json",
                                          **({"X-API-Key": key} if key else {}),
                                          **({"X-Metabase-Session": session} if session else {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            t = r.read()
            return json.loads(t) if t else {}
    except urllib.error.HTTPError as e:      # show Metabase's own reason ("password is too common", ...)
        raw = e.read().decode("utf-8", "replace")
        try:
            j = json.loads(raw)
            if isinstance(j, dict):
                errs = j.get("errors")
                msg = ("; ".join(f"{k}: {v}" for k, v in errs.items()) if isinstance(errs, dict) and errs else
                       j.get("message") or j.get("cause") or raw)
            else:
                msg = str(j)
        except ValueError:
            msg = raw.strip() or e.reason
        raise MBError(e.code, str(msg)[:300]) from None


class MBError(Exception):
    def __init__(self, code, msg):
        super().__init__(f"Metabase said ({code}): {msg}")
        self.code, self.msg = code, msg


BAT = """@echo off
rem Aedn Analytics - start Metabase (written by the setup wizard). Settings: config\\.env; password: encrypted store.
rem Any start-up problem is written to launcher.log in this folder.
cd /d "%~dp0"
"{py}" "{launcher}" >> "%~dp0launcher.log" 2>&1
"""


def write_launcher(mbdir, res):
    """start-metabase.bat without a password; a 8.x bat's app-database password moves into the encrypted store."""
    bat = mbdir / "start-metabase.bat"
    if bat.exists():
        text = bat.read_text(encoding="utf-8", errors="replace")
        if "metabase_launch.py" in text and "launcher.log" in text:
            return
        if "metabase_launch.py" not in text:      # a 8.x start file: keep a copy (without the password) once
            for line in text.splitlines():
                k, _, val = line.replace("set ", "", 1).replace("SET ", "", 1).strip().strip('"').partition("=")
                if k.strip() == "MB_DB_PASS" and val.strip() and not SS.get("METABASE_APP_DB_PASSWORD"):
                    SS.set("METABASE_APP_DB_PASSWORD", val.strip())
            old_copy = bat.with_suffix(".bat.v89")
            if not old_copy.exists():
                old_copy.write_text("rem v8.9 start file kept for reference; password removed\n" +
                                    "\n".join(ln for ln in text.splitlines() if "MB_DB_PASS" not in ln))
            res.append((OK, "start-metabase.bat replaced: the Metabase database password moved into the encrypted store"))
    mbdir.mkdir(parents=True, exist_ok=True)
    bat.write_text(BAT.format(py=sys.executable, launcher=HERE / "metabase_launch.py"), encoding="utf-8")


MB_TASK = "OPERA Analytics Metabase"
MB_RESTARTED = {"at": 0.0}                 # when this wizard last (re)started Metabase


def restart_metabase():
    """Stop Metabase and start it again through its task, reliably: 'schtasks /run' is ignored while the task still
    shows Running (its start file waits for Java to exit), which left Metabase stopped. So: end the task, stop Java,
    wait until the task is no longer running, start it, and start it once more if Java did not appear."""
    run(["schtasks", "/end", "/tn", MB_TASK])
    run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name LIKE 'java%'\" | "
         "Where-Object { $_.CommandLine -like '*metabase.jar*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"])
    for _ in range(30):
        q = run(["schtasks", "/query", "/tn", MB_TASK, "/fo", "csv", "/nh"])
        if "Running" not in (q.stdout or ""):
            break
        time.sleep(1)
    run(["schtasks", "/change", "/tn", MB_TASK, "/enable"])
    run(["schtasks", "/run", "/tn", MB_TASK])
    for _ in range(20):
        time.sleep(2)
        if metabase_running():
            break
    else:
        run(["schtasks", "/run", "/tn", MB_TASK])
    MB_RESTARTED["at"] = time.time()


def metabase_health():
    """Metabase's own start-up state for the live progress bar: {"state": "down"|"loading"|"ok", "progress": 0-100,
    "secs": seconds since this wizard started it}. Metabase answers 503 {"status": "initializing", "progress": 0.4}
    while it loads and 200 {"status": "ok"} when it is up."""
    import json as _json
    import urllib.error
    import urllib.request
    since = max(load_state()["values"].get("mb_start_at", 0), MB_RESTARTED["at"])
    out = {"state": "down", "progress": 0, "secs": int(time.time() - since) if since else 0}
    try:
        with urllib.request.urlopen("http://127.0.0.1:3000/api/health", timeout=2) as r:
            body = _json.loads(r.read() or b"{}")
            if body.get("status") == "ok":
                out.update(state="ok", progress=100)
    except urllib.error.HTTPError as e:
        try:
            body = _json.loads(e.read() or b"{}")
        except ValueError:
            body = {}
        out.update(state="loading", progress=int(float(body.get("progress") or 0) * 100))
    except Exception:  # noqa: BLE001 - not listening yet: Java is starting
        pass
    return out


def metabase_running():
    if not WIN:
        return False
    r = run(["powershell", "-NoProfile", "-Command",
             "@(Get-CimInstance Win32_Process -Filter \"Name LIKE 'java%'\" | "
             "Where-Object { $_.CommandLine -like '*metabase.jar*' }).Count"], timeout=60)
    return r.stdout.strip().isdigit() and int(r.stdout.strip()) > 0


def last_lines(path, n=40):
    try:
        return [ln for ln in Path(path).read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()][-n:]
    except OSError:
        return []


def metabase_reason(mbdir):
    """The most useful line explaining why Metabase is not up: launcher problems first, then Metabase's own log."""
    for ln in reversed(last_lines(mbdir / "launcher.log")):
        if "not started" in ln.lower() or "error" in ln.lower() or "exception" in ln.lower():
            return ln[-300:]
    log_lines = last_lines(mbdir / "metabase.log", 200)
    for ln in reversed(log_lines):
        low = ln.lower()
        if "object heap" in low:
            return "Java could not get the memory (32-bit or old Java) - run step 2 to see which Java is used"
        if any(w in low for w in ("error", "exception", "failed", "fatal")):
            return ln[-300:]
    return log_lines[-1][-300:] if log_lines else ""


def metabase_log_lines(mbdir, words, n=3):
    """The last lines of metabase.log that mention any of the words (for a reason shown on the step)."""
    try:
        lines = (mbdir / "metabase.log").read_text(encoding="utf-8", errors="replace").splitlines()[-4000:]
    except OSError:
        return ""
    hits = [ln.strip() for ln in lines if any(w in ln.lower() for w in words)]
    return " | ".join(hits[-n:])


def metabase_not_up(st, mbdir):
    """Start Metabase through its scheduled task (SYSTEM, at start-up) and report progress or the reason it stopped."""
    if not WIN:
        return [(RED, "Metabase does not answer on port 3000 - start it (Linux: systemctl start opera-analytics-metabase)")]
    v = st["values"]
    since = max(v.get("mb_start_at", 0), MB_RESTARTED["at"])
    if metabase_running() and since and time.time() - since > 240 and metabase_health()["state"] == "down":
        # Java runs but Metabase has not opened its port for 4+ minutes: show why instead of waiting on
        tail = metabase_log_lines(mbdir, ("error", "exception", "fail", "warn"), 3) or "nothing in metabase.log yet"
        return [(RED, f"Metabase is running but has not answered for {int((time.time() - since) / 60)} min. Its log: "
                      f"{tail[:400]} - send the support bundle (bottom of this page)")]
    if metabase_running():
        mins_ = int((time.time() - since) / 60) if since else 0
        so_far = f"{mins_} min so far" if since and mins_ < 60 else "started recently"
        return [(BUSY, f"Metabase is starting ({so_far}; a start takes 2-5 minutes) - this step continues by itself when it is up")]
    reason = metabase_reason(mbdir) if since else ""
    bat = mbdir / "start-metabase.bat"
    r = run(["schtasks", "/create", "/f", "/tn", MB_TASK, "/ru", "SYSTEM", "/rl", "HIGHEST", "/sc", "onstart",
             "/delay", "0000:30", "/tr", f'cmd.exe /c "{bat}"'])
    if r.returncode != 0:
        return [(RED, f"Could not register the Metabase task: {(r.stderr or r.stdout).strip()[:250]}")]
    run(["schtasks", "/change", "/tn", MB_TASK, "/enable"])
    r = run(["schtasks", "/run", "/tn", MB_TASK])
    v["mb_start_at"] = MB_RESTARTED["at"] = time.time()
    res = []
    if reason:
        res.append((RED, f"The previous start stopped: {reason}"))
    if r.returncode != 0:
        res.append((RED, f"Could not start the Metabase task: {(r.stderr or r.stdout).strip()[:250]}"))
        return res
    time.sleep(8)
    if not metabase_running():
        why = metabase_reason(mbdir) or ("no log was written - open Task Scheduler, task 'OPERA Analytics Metabase', "
                                         "and look at Last Run Result")
        return res + [(RED, f"Metabase stopped straight away: {why}")]
    return [(BUSY, "Metabase is starting (the first start takes 2-5 minutes) - this step continues by itself when it is up")]


ACCESS_NOTE = {}                           # one-time message shown after "Set password now"
RESET_JOB = {}                             # the password reset runs in the background (Metabase's own reset: 1-3 min)


def start_reset(email, pw, back):
    RESET_JOB.clear()
    RESET_JOB.update(running=True, started=time.time(), email=email,
                     how="quick (build key)" if SS.get("MB_API_KEY") else "Metabase's own reset - 1 to 3 minutes")

    def go():
        try:
            out = reset_mb_password(email, pw)
        except Exception as e:  # noqa: BLE001
            out = [(RED, f"Could not set the password: {str(e)[:250]}")]
        ok = not any(lv == RED for lv, _ in out)
        msg = html.escape(out[-1][1])
        if ok:
            st = load_state()
            st["values"]["mb_email"] = email
            save_state(st)
            msg += f' - <a href="{html.escape(access_links(st)[2])}" target="_blank">open Metabase</a>'
        ACCESS_NOTE[back] = ("&#10003; " if ok else "&#10005; ") + msg
        RESET_JOB["running"] = False
    threading.Thread(target=go, daemon=True).start()
BUILD_FILE = CFG / "metabase_build.json"   # progress of the report and dashboard builds (step 8)


def build_steps():
    steps = []
    for target in APPSET.build_targets():
        env = {"OPERA_BUILD_PROPERTY": target} if target else {}
        who = f" - {target}" if target else ""
        steps += [(f"Reports menu and reports{who}", ("build_reports.py",), env),
                  (f"Executive Dashboard{who}", ("build_dashboard.py",), env)]
    return steps


def build_live():
    """What the running build is doing right now: {"done", "total", "name", "what"} or {}."""
    f = (JOBS.get("build", {}).get("progress") or {}).get("live_file")
    try:
        return json.loads(Path(f).read_text(encoding="utf-8")) if f else {}
    except (OSError, ValueError):
        return {}


def build_overall():
    """For the live bar: overall percentage and a line naming the item being built."""
    pr = build_progress()
    running = bool(JOBS.get("build", {}).get("running"))
    total_steps = len(pr.get("labels", [])) or 1
    n = len(pr.get("done", {})) + len(pr.get("failed", {}))
    lv = build_live() if running else {}
    frac = 0.0
    if lv.get("total"):
        frac = min(1.0, lv.get("done", 0) / lv["total"])
    text = pr.get("current") or ""
    if lv.get("name"):
        what = "Report" if lv.get("what") == "report" else "Chart"
        count = f"{min(lv.get('done', 0) + (1 if what == 'Report' else 0), lv['total'])} of {lv['total']}" \
            if lv.get("total") else f"{lv.get('done', 0)}"
        text = f"{text} - {what} {count}: {lv['name']}"
    return {"running": running, "finished": bool(pr.get("finished")) and not running,
            "pct": int(min(100, (n + frac) * 100 / total_steps)), "step": min(n + 1, total_steps),
            "steps": total_steps, "text": text,
            "secs": int(time.time() - pr.get("current_since", time.time())) if running else 0}


def build_progress():
    if JOBS.get("build", {}).get("progress"):
        return JOBS["build"]["progress"]
    try:
        return json.loads(BUILD_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def start_build():
    if JOBS.get("build", {}).get("running"):
        return
    steps = build_steps()
    old = build_progress()
    pr = {"labels": [x[0] for x in steps], "done": {}, "failed": {}, "current": None, "started": time.time(),
          "finished": None, "counts": dict(old.get("counts") or {})}   # items per step last time: the chart total

    def save():
        JOBS.setdefault("build", {})["progress"] = pr
        write_json_safely(BUILD_FILE, pr)
    pr["current"], pr["current_since"] = steps[0][0], time.time()
    JOBS["build"] = {"running": True, "progress": pr}
    save()

    def go():
      try:
        for i, (label, argv, env) in enumerate(steps):
            pr["current"], pr["current_since"] = label, time.time()
            live = CFG / f"build_live_{i}.json"          # the script writes "item n of N: name" here as it goes
            try:
                live.unlink()
            except OSError:
                pass
            pr["live_file"] = str(live)
            save()
            t0 = time.time()
            env = {**env, "OPERA_BUILD_PROGRESS": str(live),
                   "OPERA_BUILD_TOTAL_HINT": str(pr["counts"].get(label, 0))}
            r = py(*argv, env=env, timeout=7200)
            try:
                pr["counts"][label] = int(json.loads(live.read_text(encoding="utf-8")).get("done", 0)) or \
                    pr["counts"].get(label, 0)
            except (OSError, ValueError):
                pass
            notes = [ln.strip() for ln in (r.stdout or "").splitlines()
                     if "skipped" in ln.lower() or "(note)" in ln.lower() or "could not connect" in ln.lower()]
            if notes:
                pr.setdefault("notes", {})[label] = notes[:6]
            if r.returncode == 0:
                pr["done"][label] = round(time.time() - t0)
            else:
                lines = [ln for ln in (r.stderr or r.stdout or "").strip().splitlines() if ln.strip()]
                pr["failed"][label] = (lines[-1] if lines else f"exit code {r.returncode}")[:300]
            save()
      except Exception as e:  # noqa: BLE001
        log(f"report build stopped: {e!r}")
        pr["failed"][pr.get("current") or "build"] = f"stopped: {str(e)[:250]}"
      pr["current"], pr["finished"] = None, time.time()
      save()
      JOBS["build"]["running"] = False
    threading.Thread(target=go, daemon=True).start()


def build_status(form):
    """Step 8's builds run in the background (10-30 minutes); this reports progress or the result."""
    running = JOBS.get("build", {}).get("running")
    pr = build_progress()
    labels = [x[0] for x in build_steps()]
    if not running and not form.get("_poll"):     # a button press (never the page's own refresh) starts a build
        live_skipped = any("skipped" in n.lower() for ns in pr.get("notes", {}).values() for n in ns)   # live reports
        # or the Print reports page: build again now that the reason is fixed
        if form.get("rebuild") or not pr.get("finished") or pr.get("failed") or pr.get("labels") != labels or live_skipped:
            start_build()
            running = True
            pr = build_progress()
    if not running and not pr.get("labels"):
        return [(RED, "Reports and dashboards not built yet - press the button to build them (10-30 minutes)")]
    if not running and not pr.get("finished"):
        return [(RED, "The build was interrupted (the wizard was closed) - press the button to build again")]
    done, failed = pr.get("done", {}), pr.get("failed", {})
    if running:
        out = [(BUSY, f"Building {len(done) + len(failed) + 1} of {len(pr['labels'])}: {pr.get('current') or 'starting'} "
                      f"(running {mins(time.time() - pr.get('current_since', time.time()))}) - about 10-30 minutes in all")]
        out += [(OK, f"{lb} - built in {mins(done[lb])}") for lb in pr["labels"] if lb in done]
        out += [(RED, f"{lb} - failed: {failed[lb]}") for lb in pr["labels"] if lb in failed]
        return out
    out = [(OK, f"{lb} - built in {mins(done[lb])}") for lb in pr["labels"] if lb in done]
    out += [(RED, f"{lb} - failed: {failed[lb]} (press the button to try again)") for lb in pr["labels"] if lb in failed]
    # live OPERA reports need Metabase's OPERA connection: say so clearly when they were skipped
    for lb, notes in pr.get("notes", {}).items():
        if any("live reports skipped" in n.lower() for n in notes):
            out.append((RED, f"{lb}: the live OPERA reports (arrivals, in-house, groups...) were skipped - "
                             + " ".join(notes)[:250] + " - tick 'Build again' and press the button once the reason "
                             "is fixed"))
        else:
            out += [(AMBER, f"{lb}: {n[:200]}") for n in notes]
    return out


def mb_admins():
    key = SS.get("MB_API_KEY")
    if not key:
        return []
    users = mb("GET", "/api/user", key=key)
    users = users.get("data", users) if isinstance(users, dict) else users
    return [u for u in users if u.get("is_superuser") and u.get("is_active", True)]


def reset_mb_password(email, new_pw):
    """Set a new password for a Metabase administrator: through the build key when there is one, else with
    Metabase's own reset-password command (reset token) - the account and its dashboards are kept."""
    if len(new_pw) < 8 or not any(ch.isdigit() for ch in new_pw) or not any(ch.isalpha() for ch in new_pw):
        return [(RED, "Choose a password of at least 8 characters with letters and a number")]
    def works():                              # the only proof that counts: Metabase accepts this login
        try:
            mb("POST", "/api/session", {"username": email, "password": new_pw})
            return True, ""
        except Exception as e:  # noqa: BLE001
            return False, str(e)[:250]
    key = SS.get("MB_API_KEY")
    tried = []
    if key:
        found = [u for u in mb_admins() if u.get("email", "").lower() == email.lower()]
        if not found:
            names = ", ".join(u.get("email", "") for u in mb_admins()) or "none found"
            return [(RED, f"{email} is not a Metabase administrator here. Administrators: {names}")]
        if not found[0].get("is_active", True):
            return [(RED, f"{email} is deactivated in Metabase - use another administrator account")]
        try:
            RESET_JOB["phase"] = "setting the password through the build key"
            mb("PUT", f"/api/user/{found[0]['id']}/password", {"password": new_pw}, key=key)
            tried.append("API key")
        except MBError as e:
            if e.code == 400:                 # Metabase rejects the password itself: say why, no other route helps
                return [(RED, f"Metabase did not accept this password: {e.msg}. Choose another one (longer, not a "
                              "common word, with letters and numbers).")]
            tried.append(f"API key refused ({str(e)[:80]})")
        except Exception as e:  # noqa: BLE001
            tried.append(f"API key refused ({str(e)[:80]})")
    RESET_JOB["phase"] = "testing the new password by signing in"
    ok, why = works() if tried and tried[-1] == "API key" else (False, "")
    if not ok:                                # Metabase's own reset (token) - also works without a key
        log(f"password reset: key route did not take ({tried}, {why}) - using Metabase's reset command")
        RESET_JOB["phase"] = "Metabase's own reset command (starts a second Metabase briefly: 1-3 minutes)"
        import metabase_launch as ML
        token = ML.reset_token(email)
        RESET_JOB["phase"] = "applying the reset and testing the sign-in"
        mb("POST", "/api/session/reset_password", {"token": token, "password": new_pw})
        tried.append("reset token")
        ok, why = works()
    if not ok:
        return [(RED, f"Metabase still refuses {email} with the new password ({why}); tried: {', '.join(tried)}. "
                      "Send this line to support.")]
    SS.set("MB_ADMIN_PASSWORD", new_pw)
    if not SS.get("MB_API_KEY"):              # signed in now: create the build key, so builds and resets are quick
        try:
            sess = mb("POST", "/api/session", {"username": email, "password": new_pw}).get("id")
            k = mb("POST", "/api/api-key", {"name": f"OPERA Analytics builds {dt.date.today()}", "group_id": 2},
                   session=sess)
            SS.set("MB_API_KEY", k.get("unmasked_key") or k.get("key"))
        except Exception as e:  # noqa: BLE001
            log(f"could not create the build key: {e!r}")
    host, https, mb_url, _p, _d = access_links(load_state())
    return [(OK, f"New password set and tested: Metabase accepted {email}. Sign in at {mb_url} "
                 "(this server - not another Metabase). If the browser still refuses, wait 1 minute: Metabase "
                 "briefly blocks an account after several wrong attempts.")]
    return [(OK, f"New password set for {email} - sign in to Metabase with this e-mail and the new password")]


def stage_metabase(st, form):
    res = []
    if form.get("reset_email") and form.get("reset_password"):
        try:
            out = reset_mb_password(form["reset_email"].strip(), form["reset_password"])
        except Exception as e:  # noqa: BLE001
            out = [(RED, f"Password reset failed: {str(e)[:250]}")]
        if any(lv == RED for lv, _ in out):
            return out
        res += out                            # then carry on with the normal checks of this step
    mbdir = Path(os.getenv("METABASE_DIR", r"C:\Metabase" if WIN else "/opt/metabase"))
    write_launcher(mbdir, res)
    plugins = mbdir / "plugins"
    jdbc = next(PREREQ.glob("ojdbc*.jar"), None)
    if jdbc:
        plugins.mkdir(parents=True, exist_ok=True)
        if not (plugins / jdbc.name).exists():
            shutil.copy2(jdbc, plugins / jdbc.name)
            res.append((AMBER, f"Oracle JDBC driver copied into {plugins} - restart Metabase, then check again"))
    try:
        # signed in with the build key when there is one: Metabase lists its database drivers ("engines") only then -
        # without it the Oracle driver looked missing although it was loaded (and Metabase was restarted for nothing)
        props = None
        if SS.get("MB_API_KEY"):
            try:
                props = mb("GET", "/api/session/properties", key=SS.get("MB_API_KEY"))
            except MBError:
                props = None             # key not accepted: handled further down (a new key is made)
        if props is None:
            props = mb("GET", "/api/session/properties")
    except Exception as e:  # noqa: BLE001 - not running (yet): the wizard starts it itself and watches it
        if metabase_health()["state"] == "ok":
            # Metabase is up but answered this check with an error: say so (it is not "still starting")
            return res + [(RED, f"Metabase is running but its settings check failed: {str(e)[:300]} - send the "
                                "support bundle (bottom of this page)")]
        return res + metabase_not_up(st, mbdir)
    jar_in = list(plugins.glob("ojdbc*.jar")) if plugins.exists() else []
    tried = st["values"].get("oracle_restart_at", 0)
    ora = oracle_loaded(props)
    if jar_in and not ora and WIN and tried:
        # restarted once for the driver already and Metabase still has no Oracle: never restart again (that looped) -
        # say why, from Metabase's own log, and carry on with the rest of the step
        why = metabase_log_lines(mbdir, ("ojdbc", "oracle", "plugin")) or "no line about the driver in metabase.log"
        res.append((AMBER, f"Metabase is up but did not load the Oracle driver {jar_in[0].name} (needed for the live OPERA "
                         f"reports; the warehouse reports are not affected). Metabase's log: {why[:300]}"))
    if jar_in and not ora and WIN and not tried:
        # the driver was copied after Metabase started: restart it once so it loads (otherwise no live OPERA reports)
        st["values"]["oracle_restart_at"] = time.time()
        restart_metabase()
        st["values"]["mb_start_at"] = MB_RESTARTED["at"] = time.time()
        return res + [(BUSY, "Metabase is starting again to load the Oracle driver (needed for the live OPERA reports) "
                             "- this step continues by itself when it is up")]
    if jar_in and ora:
        res.append((OK, f"Oracle driver loaded in Metabase ({jar_in[0].name}) - live OPERA reports can be built"))
    key_note = new_key_if_rejected(form, res)
    if key_note:
        return res + [key_note]
    if props.get("has-user-setup") and form.get("mb_password") and not form.get("reset_password") \
            and not any(m.startswith("New Metabase build key") for _lv, m in res):
        admins = ", ".join(u.get("email", "") for u in _try(mb_admins, [])) or "see Metabase"
        res.append((AMBER, "Metabase already had an administrator, so the e-mail and password typed here were NOT "
                           f"applied. Sign in as: {admins}. Forgotten that password? Use 'Set password now' at the top of "
                           "this step."))
    if props.get("setup-token") and not props.get("has-user-setup"):
        email = form.get("mb_email")
        if not email or not form.get("mb_password"):
            return res + [(RED, "Metabase is new: type the administrator e-mail and a password")]
        r = mb("POST", "/api/setup", {"token": props["setup-token"],
                                      "user": {"email": email, "password": form["mb_password"], "first_name": "Admin",
                                               "last_name": APPSET.org_name(), "site_name": APPSET.org_name()},
                                      "prefs": {"site_name": APPSET.org_name(), "allow_tracking": False}})
        SS.set("MB_ADMIN_PASSWORD", form["mb_password"])
        st["values"]["mb_email"] = email
        sess = r.get("id")
        key = mb("POST", "/api/api-key", {"name": "OPERA Analytics builds", "group_id": 2}, session=sess)
        SS.set("MB_API_KEY", key.get("unmasked_key") or key.get("key"))
        res.append((OK, "Metabase administrator and build key created"))
    key = SS.get("MB_API_KEY")
    if not key:
        return res + [(RED, "No Metabase API key yet: create one in Metabase (Admin > Settings > API keys, group "
                            "Administrators) and type it here")] if not form.get("mb_key") else \
            res + [(OK, f"API key saved in {SS.where()}")] if SS.set("MB_API_KEY", form["mb_key"]) else res
    dbs = {d["name"]: d["id"] for d in mb("GET", "/api/database", key=key).get("data", [])}
    if "OPERA Analytics" not in dbs:
        mb("POST", "/api/database", {"engine": "postgres", "name": "OPERA Analytics",
                                     "details": {"host": os.getenv("PG_HOST", "localhost"),
                                                 "port": int(os.getenv("PG_PORT", "5432")), "dbname": "opera_analytics",
                                                 "user": "metabase_user", "password": SS.get("REPORTS_DB_PASSWORD")},
                                     "is_full_sync": False}, key=key)
        res.append((OK, "Metabase connection 'OPERA Analytics' created (reports account, read-only)"))
    else:
        # the reports account's password is set by step 4 (on an upgrade a new one): give Metabase's connection the
        # same, otherwise every warehouse report fails with "password authentication failed for user metabase_user"
        details = {"host": os.getenv("PG_HOST", "localhost"), "port": int(os.getenv("PG_PORT", "5432")),
                   "dbname": "opera_analytics", "user": "metabase_user", "password": SS.get("REPORTS_DB_PASSWORD"),
                   "ssl": False}
        try:
            mb("PUT", f"/api/database/{dbs['OPERA Analytics']}", {"details": details}, key=key)
            res.append((OK, "Metabase connection 'OPERA Analytics' (warehouse) in place, signed in with the reports "
                            "account's current password"))
        except MBError as e:
            res.append((RED, f"Metabase connection 'OPERA Analytics' could not be updated: {e.msg[:200]}"))
    res.append(ensure_live_connection(key, dbs, props))
    res.append(set_public_urls(key))
    return res + build_status(form)


def oracle_loaded(props):
    """Metabase has its Oracle driver: listed in its engines, or an Oracle connection it already serves (a database
    whose driver is missing has no features)."""
    if "oracle" in (props.get("engines") or {}):
        return True
    key = SS.get("MB_API_KEY")
    if not key:
        return False
    try:
        dbs = mb("GET", "/api/database", key=key).get("data", [])
    except Exception:  # noqa: BLE001
        return False
    return any(d.get("engine") == "oracle" and d.get("features") for d in dbs)


def new_key_if_rejected(form, res):
    """An upgrade keeps the old build key; if Metabase no longer accepts it (401), make a new one with the
    administrator's e-mail and password typed on this step. Returns a red line when that is still needed."""
    key = SS.get("MB_API_KEY")
    if not key:
        return None                      # the normal flow below asks for one / makes one for a new Metabase
    try:
        mb("GET", "/api/user/current", key=key)
        return None
    except MBError as e:
        if e.code not in (401, 403):
            raise
    email, pw = (form.get("mb_email") or "").strip(), form.get("mb_password") or ""
    if not email or not pw:
        return (RED, "Metabase does not accept the saved build key (the one from the older version). Type a Metabase "
                     "administrator e-mail and password in the two boxes above and press Check and continue: a new key "
                     "is made and saved encrypted. The account and its password are not changed.")
    try:
        sess = mb("POST", "/api/session", {"username": email, "password": pw}).get("id")
    except MBError as e:
        return (RED, f"Metabase did not accept that e-mail and password ({str(e)[:120]}). Use the account you sign in "
                     "to Metabase with as an administrator, or set a new password with 'Set password now' at the top")
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    k = mb("POST", "/api/api-key", {"name": f"Aedn Analytics builds {stamp}", "group_id": 2}, session=sess)
    new = k.get("unmasked_key") or k.get("key")
    if not new:
        return (RED, "Metabase made no key - is that account an administrator?")
    SS.set("MB_API_KEY", new)
    res.append((OK, f"New Metabase build key made with {email}'s sign-in and saved encrypted (the old one was not "
                    "accepted); the account is unchanged"))
    return None


def set_public_urls(key, https=None):
    """The addresses staff use: Metabase's Site URL (links in e-mails and the Print reports page) and the Print portal
    address (PORTAL_PUBLIC_URL). Plain http until step 11 (HTTPS) has run, then https."""
    host = socket.gethostname().lower()
    if https is None:
        https = (CFG / "trust" / "thumbprint.txt").exists() and load_state()["values"].get("https") != "off"
    site = f"https://{host}" if https else f"http://{host}:3000"
    portal = f"https://{host}:8443" if https else f"http://{host}:8095"
    try:
        mb("PUT", "/api/setting/site-url", {"value": site}, key=key)
        env_set(PORTAL_PUBLIC_URL=portal)
        return (OK, f"Staff addresses set: dashboards {site}/ · Print portal {portal}/")
    except Exception as e:  # noqa: BLE001
        return (AMBER, f"Metabase Site URL not set ({str(e)[:150]}) - the Print reports page in Metabase is skipped")


LIVE_DB = os.getenv("MB_LIVE_DATABASE_NAME", "OPERA Live (read-only)")


def ensure_live_connection(key, dbs, props):
    """Metabase's read-only connection to OPERA, needed by the 33 live reports. Made here (before the builds) so a
    problem shows on this step with Metabase's own reason, instead of the live reports silently missing."""
    if any(n.strip().lower() == LIVE_DB.lower() for n in dbs):
        return (OK, f"Metabase connection '{LIVE_DB}' in place (live OPERA reports)")
    if not oracle_loaded(props):
        return (RED, f"Metabase connection '{LIVE_DB}' missing: Metabase has not loaded the Oracle driver yet - press "
                     "the button again (it restarts Metabase to load it)")
    import live_reports as L
    body = {"engine": "oracle", "name": LIVE_DB,
            "details": {"host": os.getenv("ORACLE_HOST"), "port": int(os.getenv("ORACLE_PORT") or 1521),
                        "service-name": os.getenv("ORACLE_SERVICE"), "user": os.getenv("ORACLE_USER"),
                        "password": SS.get("ORACLE_PASSWORD"), "ssl": False,
                        "schema-filters-type": "inclusion", "schema-filters-patterns": L.S},
            "is_full_sync": False, "is_on_demand": False, "auto_run_queries": True}   # never scans guest names
    try:
        mb("POST", "/api/database", body, key=key)
        return (OK, f"Metabase connection '{LIVE_DB}' created (read-only OPERA account, value scanning off)")
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if ("ORA-12705" in msg or "ORA-01882" in msg) and WIN and not JOBS.get("build", {}).get("running"):
            # Metabase still runs with the server's own language setting (en-JM): restart it with the fixed one
            restart_metabase()
            MB_RESTARTED["at"] = time.time()
            return (BUSY, "Restarting Metabase with the language setting Oracle accepts (the server is set to Jamaica, "
                          "which Oracle's driver does not know) - press the button again in 2-5 minutes")
        if "ORA-12705" in msg or "ORA-01882" in msg:
            return (RED, "Metabase's OPERA login was refused because of the server's language setting (ORA-12705). "
                         "When the build below has finished, press the button: the wizard restarts Metabase with the "
                         "fixed setting and connects")
        return (RED, f"Metabase could not connect to OPERA for the live reports: {msg[:250]} - check step 5 "
                     "(OPERA link) and that this server can reach the OPERA database")


# ------------------------------------------------------------------ stage 9: services and schedules
def stage_services(st, form):
    res = []
    if WIN:
        ps = ["powershell", "-ExecutionPolicy", "Bypass", "-File"]
        if metabase_running() and task_info([MB_TASK]):
            res.append((OK, "Metabase: running, starts with Windows (task 'OPERA Analytics Metabase')"))
        else:
            r = run(ps + [HERE / "metabase_service.ps1", "install"], timeout=420)
            res.append((OK if r.returncode == 0 else RED, "Metabase service: " + ("installed, starts with Windows"
                        if r.returncode == 0 else (r.stderr or r.stdout).strip()[-250:])))
        r = run(ps + [HERE / "install_portal.ps1"], timeout=300)
        res.append((OK if r.returncode == 0 else RED, "Print portal: " + (
            f"installed, starts with Windows - staff open http://{socket.gethostname().lower()}:8095 "
            "(https after step 11)" if r.returncode == 0 else (r.stderr or r.stdout).strip()[-250:])))
        # desktop icons for every user: "Aedn Analytics" (Control Panel) and "Aedn Analytics Setup" (older "OPERA Analytics" icons removed)
        run(ps + [HERE / "create_shortcut.ps1"], timeout=60)
        public = Path(os.getenv("PUBLIC", r"C:\Users\Public")) / "Desktop"
        for name in ("Aedn Analytics.lnk", "Aedn Analytics Setup.lnk"):
            res.append((OK if (public / name).exists() else RED,
                        f"Desktop icon {name[:-4]}: " + ("on every user's desktop" if (public / name).exists()
                                                         else "could not be created - run create_shortcut.ps1 as administrator")))
        exe = sys.executable
        for name, sched in (("OPERA Analytics - ETL", ["/sc", "minute", "/mo", "15"]),
                            ("OPERA Analytics - Backup", ["/sc", "daily", "/st", st["values"].get("backup_time", "02:30")])):
            script = "run_etl.py" if "ETL" in name else "backup.py"
            r = run(["schtasks", "/create", "/f", "/tn", name, "/ru", "SYSTEM", "/rl", "HIGHEST", *sched,
                     "/tr", f'"{exe}" "{HERE / script}"'])
            res.append((OK if r.returncode == 0 else RED, f"Scheduled task '{name}': " +
                        ("registered" if r.returncode == 0 else r.stderr.strip()[:200])))
    else:
        res.append((AMBER, "Linux: services and timers come with the Linux package (a later stage); set them up by hand for now"))
    ok = not port_free(8095)
    res.append((OK if ok else RED, "Print portal answers on port 8095" if ok else "Print portal not answering yet"))
    return res


# ------------------------------------------------------------------ stage 10: HTTPS with the local authority
CADDYFILE = """# OPERA Analytics - HTTPS (written by the setup wizard). Local certificate authority, renews itself, offline.
# Dashboards: https://<server>/   Print portal: https://<server>:8443/
{{
    local_certs
}}
{names} {{
    tls internal
    reverse_proxy 127.0.0.1:3000
}}
{names_portal} {{
    tls internal
    reverse_proxy 127.0.0.1:8095
}}
"""


def stage_https(st, form):
    v = st["values"]
    if form.get("https") == "off":
        v["https"] = "off"
        return [(AMBER, "HTTPS switched off: logins and guest names cross the network unencrypted (small sites only)")]
    host = socket.gethostname()
    fqdn = socket.getfqdn()
    try:
        ip = socket.gethostbyname(host)
    except OSError:
        ip = "127.0.0.1"
    hosts = list(dict.fromkeys([host.lower(), fqdn.lower(), ip, "localhost"]))
    names = ", ".join(hosts)
    (CFG / "Caddyfile").write_text(CADDYFILE.format(names=names, names_portal=", ".join(f"{h}:8443" for h in hosts)),
                                   encoding="utf-8")
    res = [(OK, f"HTTPS names: {names}")]
    caddy = which("caddy") or (str(PREREQ / "caddy.exe") if (PREREQ / "caddy.exe").exists() else None)
    if not caddy:
        return res + [(RED, "HTTPS web server (caddy) missing from Prerequisites")]
    # one fixed folder for the HTTPS server's certificate authority, whoever runs it (the wizard as administrator,
    # the scheduled task as SYSTEM) - otherwise each account creates its own authority and they do not match
    data = CFG / "https-data"
    data.mkdir(exist_ok=True)
    cenv = {"XDG_DATA_HOME": str(data), "XDG_CONFIG_HOME": str(data)}
    r = run([caddy, "validate", "--config", CFG / "Caddyfile", "--adapter", "caddyfile"], env=cenv)
    res.append((OK if r.returncode == 0 else RED, "HTTPS configuration valid" if r.returncode == 0
                else "HTTPS configuration error: " + (r.stderr or r.stdout).strip()[-250:]))
    if r.returncode != 0:
        return res
    root = data / "caddy" / "pki" / "authorities" / "local" / "root.crt"
    if WIN:
        start = CFG / "https_start.cmd"
        start.write_text(f'@echo off\r\nrem Aedn Analytics HTTPS server (written by the setup wizard)\r\n'
                         f'set "XDG_DATA_HOME={data}"\r\nset "XDG_CONFIG_HOME={data}"\r\n'
                         f'"{caddy}" run --config "{CFG / "Caddyfile"}" --adapter caddyfile >> "{BASE / "logs" / "https.log"}" 2>&1\r\n',
                         encoding="utf-8")
        run(["schtasks", "/end", "/tn", "OPERA Analytics - HTTPS"])
        run(["taskkill", "/f", "/im", "caddy.exe"])
        r = run(["schtasks", "/create", "/f", "/tn", "OPERA Analytics - HTTPS", "/ru", "SYSTEM", "/rl", "HIGHEST",
                 "/sc", "onstart", "/tr", f'cmd.exe /c "{start}"'])
        if r.returncode != 0:
            return res + [(RED, f"Could not register the HTTPS task: {(r.stderr or r.stdout).strip()[:250]}")]
        run(["schtasks", "/run", "/tn", "OPERA Analytics - HTTPS"])
        for _ in range(30):                  # the authority is created on the first start
            if root.exists():
                break
            time.sleep(2)
        for port in (443, 8443):
            run(["netsh", "advfirewall", "firewall", "delete", "rule", f"name=OPERA Analytics HTTPS {port}"])
            run(["netsh", "advfirewall", "firewall", "add", "rule", f"name=OPERA Analytics HTTPS {port}", "dir=in",
                 "action=allow", "protocol=TCP", f"localport={port}"])
        res.append((OK, "HTTPS server runs in the background and starts with Windows; firewall open on 443 and 8443"))
    if not root.exists():
        return res + [(RED, f"The HTTPS server did not create its certificate authority - see {BASE / 'logs' / 'https.log'}")]
    trust = CFG / "trust"
    trust.mkdir(exist_ok=True)
    shutil.copy2(root, trust / "OPERA_Analytics_CA.crt")
    (trust / "Trust this server.cmd").write_text(
        '@echo off\r\nrem Run once on each staff PC (as administrator) to trust the Aedn Analytics server\r\n'
        'certutil -addstore -f Root "%~dp0OPERA_Analytics_CA.crt"\r\npause\r\n', encoding="utf-8")
    import base64
    import hashlib
    pem = (trust / "OPERA_Analytics_CA.crt").read_text()
    der = base64.b64decode("".join(ln for ln in pem.splitlines() if ln and "-----" not in ln))
    thumb = hashlib.sha1(der).hexdigest().upper()
    old = (trust / "thumbprint.txt").read_text().strip() if (trust / "thumbprint.txt").exists() else ""
    if WIN and old and old != thumb:          # an authority from an earlier attempt: take it out of the store
        run(["powershell", "-NoProfile", "-Command", f"Remove-Item Cert:\\LocalMachine\\Root\\{old} -ErrorAction SilentlyContinue"])
    (trust / "thumbprint.txt").write_text(thumb)          # the uninstaller removes it from the store
    if WIN:
        run(["certutil", "-addstore", "-f", "Root", trust / "OPERA_Analytics_CA.crt"])
    res.append((OK, f"Certificate for staff PCs: {trust} - run 'Trust this server.cmd' on each PC, or deploy "
                    "OPERA_Analytics_CA.crt by Group Policy"))
    import ssl
    import urllib.request
    ctx = ssl.create_default_context(cafile=str(trust / "OPERA_Analytics_CA.crt"))
    last = None
    for _ in range(10):                       # the site certificate is issued a few seconds after start-up
        try:
            urllib.request.urlopen("https://localhost/api/health", timeout=10, context=ctx)
            last = None
            break
        except urllib.error.HTTPError as e:
            # 502/503/504: the trusted certificate worked and the HTTPS server answered - only Metabase behind it is
            # still starting (it is restarted below or was just restarted); this step waits for it further down
            if e.code in (502, 503, 504):
                last = None
                break
            last = e
            time.sleep(3)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3)
    if last is not None:
        return res + [(RED, f"HTTPS check failed: {str(last)[:200]} - see {BASE / 'logs' / 'https.log'}")]
    res.append((OK, "https://localhost answers with a trusted certificate"))
    if os.getenv("MB_JETTY_HOST") != "127.0.0.1":
        env_set(MB_JETTY_HOST="127.0.0.1")    # Metabase reached only through HTTPS from now on
        if WIN:
            restart_metabase()
            st["values"]["mb_start_at"] = MB_RESTARTED["at"] = time.time()
        res.append((OK, "Metabase restarted to answer through HTTPS only"))
    res.append((OK, f"Staff open https://{host.lower()}/ (dashboards) and https://{host.lower()}:8443/ (print portal)"))
    if WIN and metabase_health()["state"] != "ok":
        # Metabase's address and the menu links can only be set once it answers again: wait for it (live progress bar),
        # then this step checks itself again and finishes - never "Site URL not set" or a build against a stopped Metabase
        return res + [(BUSY, "Metabase is starting again to answer through HTTPS only - this step continues by itself "
                             "when it is up")]
    key = SS.get("MB_API_KEY")
    if key:
        res.append(set_public_urls(key, https=True))
        if not JOBS.get("build", {}).get("running"):
            start_build()                    # menu and Print reports links now point at the https addresses
            res.append((OK, "Reports menu links are being updated to the https addresses in the background "
                            "(10-30 minutes; progress on step 9)"))
    return res


# ------------------------------------------------------------------ stage 11: backup
def stage_backup(st, form):
    v = st["values"]
    for k in ("backup_dir", "backup_copies", "backup_time"):
        if form.get(k):
            v[k] = form[k].strip()
    if not v.get("backup_dir"):
        return [(RED, "Choose a backup location: another drive or a network share (\\\\server\\share\\folder)")]
    d = Path(v["backup_dir"])
    res = []
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / "write_test.tmp").write_text("ok")
        (d / "write_test.tmp").unlink()
        res.append((OK, f"Backup location writable: {d}"))
    except OSError as e:
        return [(RED, f"Cannot write to {d}: {e}")]
    if Path(d.anchor).resolve() == Path(BASE.anchor).resolve():
        res.append((AMBER, "The backups are on the same disk as the data - a disk failure would lose both. Fine to "
                           "finish setup; change the folder here later (another disk or a network share)"))
    env_set(BACKUP_DIR=str(d), BACKUP_COPIES=v.get("backup_copies", "14"))
    when = v.get("backup_time") or "02:30"
    if WIN:
        r = run(["schtasks", "/create", "/f", "/tn", "OPERA Analytics - Backup", "/ru", "SYSTEM", "/rl", "HIGHEST",
                 "/sc", "daily", "/st", when, "/tr", f'"{sys.executable}" "{HERE / "backup.py"}"'])
        res.append((OK if r.returncode == 0 else RED, f"Nightly backup at {when}, {v.get('backup_copies', '14')} copies kept"
                    if r.returncode == 0 else f"Nightly backup task not registered: {r.stderr.strip()[:200]}"))
    if form.get("backup_now"):
        r = py("backup.py", "--test-restore", timeout=3600)
        res.append((OK if r.returncode == 0 else RED, (r.stdout.strip().splitlines() or ["backup"])[-1][:300]
                    if r.returncode == 0 else f"Backup / test restore failed: {(r.stderr or r.stdout)[-300:]}"))
    else:
        res.append((OK, f"First backup tonight at {when} (tick 'Make a backup now' to make and test one now; the "
                         "Control Panel shows each night's result)"))
    return res


# ------------------------------------------------------------------ stage 12: alerts (e-mail)
def stage_alerts(st, form):
    v = st["values"]
    if form.get("later"):                     # mail details not to hand: finish setup now, add them any time later
        v["alerts"] = "later"
        return [(OK, "E-mail alerts: to be set up later - open the setup wizard again (desktop icon) and go to step 13. "
                     "Until then problems show in the Control Panel and the logs, but nobody is e-mailed.")]
    v["alerts"] = "on"
    for k in ("smtp_host", "smtp_port", "smtp_user", "smtp_from", "alert_to"):
        if form.get(k):
            v[k] = form[k].strip()
    if form.get("smtp_password"):
        SS.set("SMTP_PASSWORD", form["smtp_password"])
    if not v.get("smtp_host") or not v.get("alert_to"):
        return [(RED, "Type the mail server and who receives alerts")]
    env_set(SMTP_HOST=v["smtp_host"], SMTP_PORT=v.get("smtp_port", "587"), SMTP_USER=v.get("smtp_user", ""),
            SMTP_FROM=v.get("smtp_from") or v.get("smtp_user", ""), ALERT_TO=v["alert_to"])
    import smtplib
    from email.message import EmailMessage
    m = EmailMessage()
    m["Subject"] = f"{APPSET.product_name()} - test alert from {socket.gethostname()}"
    m["From"] = v.get("smtp_from") or v.get("smtp_user")
    m["To"] = v["alert_to"]
    m.set_content("This is the setup wizard's test alert. Failed loads, disk space and backup problems arrive like this.")
    try:
        with smtplib.SMTP(v["smtp_host"], int(v.get("smtp_port", 587)), timeout=30) as s:
            s.starttls()
            if v.get("smtp_user"):
                s.login(v["smtp_user"], SS.get("SMTP_PASSWORD") or "")
            s.send_message(m)
        return [(OK, f"Test e-mail sent to {v['alert_to']} - confirm it arrived")]
    except Exception as e:  # noqa: BLE001
        return [(RED, f"Test e-mail failed: {str(e)[:250]}")]


# ------------------------------------------------------------------ stage 13: acceptance
def outcome_checks():
    """acceptance_checks.py: proves the results staff need (last night's KPI, every report, a live report, a test
    print, group recon, the loads). Any red = the installation is not finished."""
    r = py("acceptance_checks.py", "--json", timeout=3600)
    try:
        items = json.loads((r.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return [(RED, f"Outcome checks could not run: {(r.stderr or r.stdout or '')[-300:]}")]
    lv = {"ok": OK, "amber": AMBER, "red": RED}
    return [(lv.get(i["level"], RED), f"{i['check']}: {i['message']}") for i in items]


def stage_acceptance(st, form):
    res = outcome_checks()
    st["values"]["outcomes"] = [[lv, m] for lv, m in res]
    r = py("collect_reports_info.py", timeout=3600)
    res.append((OK if r.returncode == 0 else AMBER, "Data check run" if r.returncode == 0 else
                "Data check finished with warnings - see the data check file"))
    reds = sum(1 for lv, _ in res if lv == RED)
    pdf = acceptance_pdf(st)
    st["values"]["acceptance_pdf"] = str(pdf)
    res.append((OK if not reds else RED, f"Acceptance report saved: {pdf}" if not reds else
                f"Acceptance report saved, marked NOT ACCEPTED: {reds} check(s) red - fix them and press the button "
                f"again ({pdf})"))
    return res


def acceptance_pdf(st):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    out = BASE / "reports" / f"Acceptance report {dt.date.today():%Y-%m-%d}.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    ss = getSampleStyleSheet()
    story = [Paragraph(f"{APPSET.product_name()} - acceptance report", ss["Title"]),
             Paragraph(f"{APPSET.org_name()} · server {socket.gethostname()} · {dt.datetime.now():%d %b %Y %H:%M}",
                       ss["Normal"]),
             Paragraph("Properties: " + ", ".join(f"{p['code']} {p['name']}" for p in APPSET.properties()), ss["Normal"]),
             Spacer(1, 10)]
    outs = st["values"].get("outcomes") or []
    verdict = "ACCEPTED" if outs and not any(lv == RED for lv, _ in outs) else "NOT ACCEPTED"
    story += [Paragraph(f"Result: <b>{verdict}</b>", ss["Heading2"]), Paragraph("Outcome checks", ss["Heading3"])]
    orows = [["Result", "Check"]] + [[lv, Paragraph(html.escape(m), ss["BodyText"])] for lv, m in outs]
    ot = Table(orows, colWidths=[60, 470], repeatRows=1)
    ot.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")),
                            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 8)] +
                           [("TEXTCOLOR", (0, i), (0, i), colors.red) for i, (lv, _m) in enumerate(outs, 1) if lv == RED]))
    story += [ot, Spacer(1, 10), Paragraph("Setup steps", ss["Heading3"])]
    rows = [["Stage", "Result", "Checks"]]
    for sid, title, _f in STAGES:
        s = st["stages"].get(sid, {})
        checks = "<br/>".join(html.escape(f"[{lv}] {msg}") for lv, msg in s.get("results", []))
        if s.get("amber_reason"):
            checks += "<br/>Reason given: " + html.escape(s["amber_reason"])
        rows.append([f"{int(sid) + 1}. {title}", s.get("status", "not run"), Paragraph(checks or "-", ss["BodyText"])])
    t = Table(rows, colWidths=[130, 60, 340], repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")),
                           ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 8)]))
    story.append(t)
    lic = [f"{text} - {st['values'].get(k, 'not confirmed')}" for k, text in LICENCE_BOXES]
    story += [Spacer(1, 10), Paragraph("Licence confirmations", ss["Heading3"])] + \
             [Paragraph(html.escape(x), ss["BodyText"]) for x in lic]
    SimpleDocTemplate(str(out), pagesize=letter, title="Acceptance report").build(story)
    return out


STAGES = [("0", "Licences and pre-flight", stage_preflight), ("1", "Runtimes", stage_runtimes),
          ("2", "Organisation and branding", stage_branding), ("3", "Analytics database", stage_database),
          ("4", "OPERA read-only link", stage_opera), ("5", "Properties", stage_properties),
          ("6", "History and size", stage_history), ("7", "First data load", stage_first_load),
          ("8", "Metabase", stage_metabase), ("9", "Services and schedules", stage_services),
          ("10", "HTTPS", stage_https), ("11", "Backup", stage_backup), ("12", "Alerts", stage_alerts),
          ("13", "Acceptance", stage_acceptance)]


# a change saved on one step can make later, already-checked steps out of date: they are marked "needs re-check"
DEPENDS = {"2": ["13"],                            # branding -> acceptance report
           "3": ["7", "8", "13"],                  # analytics database -> first load, Metabase
           "4": ["5", "7", "8", "13"],             # OPERA link -> properties, first load, live reports
           "5": ["6", "7", "8", "13"],             # properties / rooms to sell -> size, load, reports per property
           "6": ["7", "13"],                       # history years -> first load
           "8": ["9", "13"],                       # Metabase -> services (portal uses its key)
           "10": ["8", "9", "13"],                 # HTTPS -> staff addresses (Site URL, portal URL)
           "11": ["13"], "12": ["13"]}
VOLATILE = {"acceptance_pdf", "outcomes", "pre_upgrade_backup", "mb_start_at", "opera_properties", "size_estimate_gb", "psql",
            "oracle_version"}   # recorded facts, not settings: never trigger a re-check


def settings_fp():
    """The organisation and property settings (settings.json): names, codes, rooms to sell, history start."""
    try:
        s = APPSET.load()
        return json.dumps({"org": s.get("organisation"), "props": [{k: p.get(k) for k in ("code", "name", "total_rooms",
                          "history_from", "active")} for p in s.get("properties", [])]}, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001
        return ""


def mark_recheck(st, sid, changed_keys):
    title = dict((s, t) for s, t, _f in STAGES)[sid]
    marked = []
    for d in DEPENDS.get(sid, []):
        ds = st["stages"].get(d)
        if not ds or ds.get("status") not in (OK, AMBER) or ds.get("recheck"):
            continue
        ds["status"], ds["amber_reason"], ds["recheck"] = AMBER, None, sid
        ds["results"] = [(AMBER, f"Needs re-check: step {int(sid) + 1} ({title}) was changed "
                                 f"({', '.join(sorted(changed_keys))[:120]}) - press the button to check this step again")] \
            + list(ds.get("results", []))
        marked.append(str(int(d) + 1))
    if marked:
        log(f"stage {sid} changed {sorted(changed_keys)}: re-check {marked}")
    return marked


def run_stage(sid, form):
    st = load_state()
    before = {k: v for k, v in st["values"].items()}
    before["_settings"] = settings_fp()
    fn = dict((s, f) for s, _t, f in STAGES)[sid]
    try:
        results = fn(st, form)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - a check never stops the wizard
        results = [(RED, f"Unexpected error: {e}")]
        log(f"stage {sid} crashed: {e!r}")
    status = (BUSY if any(lv == BUSY for lv, _ in results) else RED if any(lv == RED for lv, _ in results)
              else AMBER if any(lv == AMBER for lv, _ in results) else OK)
    prev = st["stages"].get(sid, {})
    reason = form.get("amber_reason") or (prev.get("amber_reason") if status == AMBER else None)
    st["stages"][sid] = {"status": status, "results": results, "at": dt.datetime.now().isoformat(timespec="seconds"),
                         "amber_reason": reason}
    after = dict(st["values"], _settings=settings_fp())
    if not form.get("_poll") and status in (OK, AMBER) and prev.get("status") and before != after:
        changed = {("properties and rooms" if k == "_settings" else k) for k in set(before) | set(after)
                   if k not in VOLATILE and before.get(k) != after.get(k)}
        marked = mark_recheck(st, sid, changed)
        if marked:
            results.append((OK, f"Step{'s' if len(marked) > 1 else ''} {', '.join(marked)} use{'' if len(marked) > 1 else 's'} this setting and are marked 'needs re-check'"))
    save_state(st)
    log(f"stage {sid}: {status}")
    return st["stages"][sid]


def passed(st, sid):
    s = st["stages"].get(sid, {})
    return s.get("status") == OK or (s.get("status") == AMBER and s.get("amber_reason"))


def open_stage(st):
    for sid, _t, _f in STAGES:
        if not passed(st, sid):
            return sid
    return None


# ------------------------------------------------------------------ support bundle (never passwords or guest data)
SECRET_RX = re.compile(r"(?i)(password|passwd|pwd|secret|api[_-]?key|token|x-api-key)(\W{0,3}[:=]\W{0,3})\S+")


def scrub(text):
    """Remove anything that looks like a password, key or token from a log line."""
    return SECRET_RX.sub(lambda m: m.group(1) + m.group(2) + "(removed)", text)


def tail_text(path, max_bytes=2_000_000):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            return scrub(f.read().decode("utf-8", "replace"))
    except OSError as e:
        return f"(could not read {path}: {e})"


def support_bundle():
    """Everything support needs to see what happened - never passwords, keys or guest data."""
    import version
    buf = io.BytesIO()
    mbdir = Path(os.getenv("METABASE_DIR", r"C:\Metabase" if WIN else "/opt/metabase"))
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in [STATE_FILE, CFG / "settings.json", CFG / "Caddyfile", LOAD_FILE, BUILD_FILE,
                  CFG / "https_start.cmd", CFG / "reports_url.txt", CFG / "dashboard_url.txt"]:
            if f.exists():
                z.writestr(f.name, scrub(f.read_text(encoding="utf-8", errors="replace")))
        for f in sorted(CFG.glob("report_access*.json")):
            z.write(f, f.name)
        if ENV_FILE.exists():   # settings only; any password-like line is blanked
            lines = [ln if not any(w in ln.upper() for w in ("PASSWORD", "KEY", "SECRET", "TOKEN")) else
                     ln.split("=")[0] + "=(removed)" for ln in ENV_FILE.read_text(encoding="utf-8").splitlines()]
            z.writestr("env_settings.txt", "\n".join(lines))
        logs = BASE / "logs"
        for f in sorted(logs.glob("*.log"), key=lambda x: x.stat().st_mtime)[-25:] if logs.exists() else []:
            z.writestr("logs/" + f.name, tail_text(f))
        for f in (mbdir / "launcher.log", mbdir / "metabase.log", mbdir / "metabase.err.log"):
            if f.exists():
                z.writestr("metabase/" + f.name, tail_text(f))
        for f in list((CFG / "https-data").rglob("*.log"))[:5] if (CFG / "https-data").exists() else []:
            z.writestr("https/" + f.name, tail_text(f))
        try:                     # load history: job names, times, row counts, messages (no guest data)
            import common
            with common.pg_connect() as pc, pc.cursor() as c:
                c.execute("SELECT run_id, job_name, started_at, finished_at, status, rows_loaded, left(message, 500) "
                          "FROM audit.etl_runs ORDER BY run_id DESC LIMIT 200")
                z.writestr("etl_runs.csv", "run_id,job,started,finished,status,rows,message\n" + "\n".join(
                    ",".join('"' + scrub(str(x if x is not None else "")).replace('"', "'") + '"' for x in r)
                    for r in c.fetchall()))
        except Exception as e:  # noqa: BLE001
            z.writestr("etl_runs.csv", f"(not available: {str(e)[:200]})")
        tasks = task_info(["OPERA Analytics Metabase", "OPERA Analytics Print Portal", "OPERA Analytics - ETL",
                           "OPERA Analytics - Backup", "OPERA Analytics - HTTPS"])
        z.writestr("system.txt", f"{version.APP} {version.VERSION} · wizard build {WIZARD_BUILD}\n"
                                 f"{platform.platform()}\nPython {platform.python_version()}\nCPU {os.cpu_count()}\n"
                                 f"RAM {ram_gb():.1f} GB\nFree disk {shutil.disk_usage(BASE.anchor or '/').free / 2 ** 30:.0f} GB\n"
                                 + "".join(f"Task {n}: {i}\n" for n, i in tasks)
                                 + "".join(f"[{lv}] {m}\n" for lv, m in environment_checks()))
        st = load_state()
        z.writestr("outcomes.txt", "".join(f"[{lv}] {m}\n" for lv, m in st["values"].get("outcomes", [])) or
                   "Outcome checks not run yet (setup step 14)\n")
    return buf.getvalue()


# ------------------------------------------------------------------ web page
# ------------------------------------------------------------------ the page: one stage at a time, plain language
INTRO = {   # stage: (what happens, what to have ready, about how long)
    "0": ("Confirms the licences and checks that this server is ready: processor, memory, disk, administrator "
          "rights, a pending restart and the network ports.", "Nothing - just tick the boxes and type your name.", "1 minute"),
    "1": ("Checks the programs Setup installed: Python, PostgreSQL, Java and the HTTPS web server.", "Nothing.", "seconds"),
    "2": ("Your organisation's name, colour and logo. They appear on every printed report, the Print portal and "
          "the Metabase menus.", "Your logo as a PNG (best) or JPG file.", "2 minutes"),
    "3": ("Creates the analytics database and its accounts. Their passwords are generated and stored encrypted - "
          "nobody needs to remember them.", "The PostgreSQL administrator password chosen in Setup.", "1 minute"),
    "4": ("Connects to OPERA with the read-only account and proves it cannot change anything.",
          "From your DBA: host, port, service name, account and password (DBA kit, 03_verify.sql = PASS).", "2 minutes"),
    "5": ("Lists the properties in OPERA. Tick the ones to report on and check each one's fiscal year and holidays. Fiscal year: the month your company's financial year starts (e.g. June for Jamaican businesses (June-May), January for a calendar year, April in the UK and India, July in Australia, October for a US federal-style year). An upgrade keeps the fiscal year already set; a property added later starts with the main property's and how years are named - FY2026/27 (both years) or FY2027 (the year it ends). Reports, year-to-date figures and budgets follow it; months are the reporting periods.",
          "Each property's fiscal-year start month, and how your company names its years.", "2 minutes"),
    "6": ("Chooses how much history to load and checks it fits on the disk, with room to grow and for backups.",
          "Nothing.", "1 minute"),
    "7": ("Copies the history from OPERA into the analytics database, property by property, then compares a "
          "sample month with OPERA.", "Nothing. You can leave this page; it carries on.", "minutes to a few hours"),
    "8": ("Sets up Metabase, then builds the reports and dashboards for every property in the background "
          "(10-30 minutes, with a progress bar).",
          "An e-mail address and password for the Metabase administrator.", "10-30 minutes"),
    "9": ("Starts Metabase and the Print portal with Windows and schedules the 15-minute refresh and nightly backup.",
          "Nothing.", "2 minutes"),
    "10": ("Secures the web pages with HTTPS and prepares a file so staff PCs trust this server.", "Nothing.", "2 minutes"),
    "11": ("Sets up the nightly backup, makes the first one and proves it can be restored.",
           "A folder on another disk or a network share.", "5-15 minutes"),
    "12": ("Sets up e-mail alerts for failed loads, low disk space and backup problems, and sends a test. "
           "No mail details yet? Press 'Set up later' and come back to this step any time.",
           "Your mail server details (as used by other systems).", "2 minutes"),
    "13": ("Proves the results: last night's KPI on the dashboard, every report built, a live OPERA report returning rows, a test print, group reconciliation and the latest load. Any red check = not finished. Then writes the acceptance report (PDF).", "Nothing.", "5-10 minutes"),
}


def field(label, inner, help_text=""):
    return (f'<label class="f"><span class="lab">{label}</span>{inner}'
            + (f'<small>{help_text}</small>' if help_text else "") + "</label>")


def inp(name, value="", typ="text", ph="", extra=""):
    return f'<input type="{typ}" name="{name}" value="{value}" placeholder="{ph}" {extra}>'


LOGO_HELP = ("Best: PNG with a transparent background, wide format about <b>600 x 150 pixels</b> (4:1). At least "
             "300 pixels wide; up to 2 MB. Square or tall logos work but appear smaller. Printed size: 1.6 x 0.3 inch "
             "in the top-right corner of each page.")

FORMS = {
    "0": '<div class="lic">' + "".join(
        f'<label class="cb"><input type="checkbox" name="{k}" {{chk_{k}}}> <span>{html.escape(t)}</span></label>'
        for k, t in LICENCE_BOXES) + '</div>' + field("Your name", inp("who", "{who}", extra="required"),
                                                    "Recorded with the licence confirmations in the acceptance report."),
    "2": '<div class="two"><div>'
         + field("Organisation name", inp("organisation", "{org}", extra='required id="org"'),
                 "As it should appear on reports, e.g. Example Bay Resort.")
         + field("Product name", inp("product", "{product}", extra='id="prod"'), "Shown in page titles. Usually left as it is.")
         + field("Brand colour", '<input type="color" name="colour" value="{colour}" id="col">',
                 "Used for report headers and the portal bar.")
         + '<div class="f"><span class="lab">Logo</span><input type="file" name="logo_file" id="logo" '
         'accept=".png,.jpg,.jpeg,image/png,image/jpeg" style="display:none"><label for="logo" class="btn ghost browse">'
         'Browse...</label> <span id="logoname" class="hint">{logo_name}</span><div id="logoinfo"></div>'
         f'<small>{LOGO_HELP}</small></div>'
         + '{logo_current}</div><div><div class="hint">Preview</div><div class="prev" id="prev">'
         '<div class="pbar" id="pbar"><span id="porg">{org}</span><img id="plogo" src="{logo_src}" {logo_vis}></div>'
         '<div class="pbody"><b>Arrivals</b><br><span class="hint">Printed report - logo top right</span></div></div>'
         '<p class="hint">The logo is copied into <code>{branding_dir}</code> when you press Check.</p></div></div>',
    "3": field("PostgreSQL server", inp("pg_host", "{pg_host}"), "Leave <b>localhost</b> when PostgreSQL runs on this server.")
         + field("Port", inp("pg_port", "{pg_port}", extra='style="width:120px"'), "5432 unless your PostgreSQL uses another port.")
         + field("PostgreSQL administrator password", inp("pg_super", typ="password", ph="{ph_pg_super}"),
                 "The password chosen for the <b>postgres</b> account during Setup. Asked once; stored encrypted."),
    "4": field("OPERA database server", inp("oracle_host", "{oracle_host}", ph="e.g. opera-db01 or 10.0.0.15"))
         + field("Port", inp("oracle_port", "{oracle_port}", extra='style="width:120px"'), "Usually 1521.")
         + field("Service name", inp("oracle_service", "{oracle_service}", ph="e.g. OPERA or opera.hotel.local"),
                 "From the DBA (the database or PDB service, not the SID if they differ).")
         + field("Read-only account", inp("oracle_user", "{oracle_user}"), "Created with the DBA kit; normally OPERA_ANALYTICS_RO.")
         + field("Password", inp("oracle_password", typ="password", ph="{ph_oracle}"), "Typed here only; stored encrypted on this server."),
    "5": "{props_form}",
    "6": field("How far back to load",
               '<select name="history"><option value="all" {h_all}>Everything OPERA has (recommended)</option>'
               '<option value="5y" {h_5y}>Last 5 years</option><option value="3y" {h_3y}>Last 3 years</option>'
               '<option value="2y" {h_2y}>Last 2 years</option></select>',
               "More history = better last-year comparisons, loyalty and forecasts. The size estimate appears after Check."),
    "7": '<input type="hidden" name="start" value="1"><p>Press the button to start. The page refreshes itself and shows '
         'each step; you can close the browser and come back.</p>',
    "8": field("Metabase administrator e-mail", inp("mb_email", typ="email"), "For a new Metabase, or when this step asks for it to make a new build key (an existing account is not changed). For a new Metabase it becomes the Metabase login. If staff will sign in with their Windows (LDAP) accounts, use an address that is <b>not</b> anyone's domain e-mail (for example metabase.admin@yourhotel.com): when LDAP is switched on, a domain login with the same e-mail takes over this account and the local administrator password stops working.")
         + field("Administrator password", inp("mb_password", typ="password", ph="{ph_mb_admin}"), "At least 8 characters with a number.")
         + '<label class="cb" style="max-width:520px"><input type="checkbox" name="rebuild"> <span>Build the reports and '
         'dashboards again (after an update or a change of properties; 10-30 minutes)</span></label>'
         + '{mb_key_block}<details {mb_key_hide}><summary>Metabase already set up? Use an API key instead</summary>'
         + field("API key", inp("mb_key", typ="password", ph="{ph_mb_key}"), "Metabase &gt; Admin &gt; Settings &gt; Authentication &gt; API keys "
                 "(group Administrators).") + "</details>",
    "10": '<label class="opt"><input type="radio" name="https" value="on" checked> <b>HTTPS</b> (recommended) '
          '<small>Encrypted pages; staff open https://server/</small></label>'
          '<label class="opt"><input type="radio" name="https" value="off"> <b>Plain HTTP</b> '
          '<small>Small sites on a closed network only</small></label>',
    "11": field("Backup folder", inp("backup_dir", "{backup_dir}", ph="D:\\Backups  or  \\\\server\\share\\OperaAnalytics"),
                "Best on another disk or a network share. The C: drive works too (you are warned: one disk failure would "
                "lose both) and you can change it here any time.")
          + field("Copies kept", inp("backup_copies", "{backup_copies}", typ="number", extra='min="3" max="90" style="width:120px"'),
                  "One per night; 14 = two weeks.")
          + field("Time", inp("backup_time", "{backup_time}", typ="time", extra='style="width:140px"'),
                  "Outside the night audit and the 06:00 daily load.")
          + '<label class="cb" style="max-width:560px"><input type="checkbox" name="backup_now"> <span>Make a backup now '
            'and prove it can be restored (5-15 minutes). Not needed to finish setup: the first backup runs tonight at '
            'the time above.</span></label>',
    "12": field("Mail server", inp("smtp_host", "{smtp_host}", ph="e.g. smtp.office365.com"))
          + field("Port", inp("smtp_port", "{smtp_port}", extra='style="width:120px"'), "587 for most servers (STARTTLS).")
          + field("Account", inp("smtp_user", "{smtp_user}", ph="alerts@yourhotel.com"))
          + field("Password", inp("smtp_password", typ="password", ph="{ph_smtp}"))
          + field("From address", inp("smtp_from", "{smtp_from}"), "Leave empty to use the account.")
          + field("Alerts go to", inp("alert_to", "{alert_to}", ph="it@yourhotel.com"), "One or more addresses, separated by commas."),
}

CSS = """<style>
*{box-sizing:border-box}body{font:15px 'Segoe UI',Arial,sans-serif;margin:0;background:#eef1f5;color:#1d2733}
header{background:var(--brand,#1F3A5F);color:#fff;padding:14px 28px;display:flex;align-items:center;gap:18px}
header .t{font-size:19px;font-weight:600}header .s{opacity:.8;font-size:13px}
.prog{flex:1;max-width:420px;margin-left:auto}.prog div{height:8px;background:rgba(255,255,255,.25);border-radius:4px}
.prog div i{display:block;height:8px;background:#7ee08a;border-radius:4px}.prog span{font-size:12px;opacity:.85}
main{display:flex;gap:22px;padding:22px 28px;max-width:1280px;margin:auto}
nav{width:270px;flex:none}nav a{display:flex;align-items:center;gap:10px;padding:9px 12px;margin:2px 0;border-radius:8px;
text-decoration:none;color:#1d2733;font-size:14px}nav a:hover{background:#fff}nav a.cur{background:#fff;box-shadow:0 1px 3px #0002;font-weight:600}
nav a.lock{color:#9aa4ae}.ic{width:22px;height:22px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;
font-size:12px;font-weight:700;flex:none;background:#d5dbe2;color:#5b6773}.ic.green{background:#2e7d32;color:#fff}
.ic.amber{background:#e0a100;color:#fff}.ic.busy{background:#3d6fb6;color:#fff}
.access{background:#f0f5fc;border:1px solid #d3def0;border-radius:8px;padding:12px 14px;margin:12px 0;font-size:14px}
.access .row{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}.access .row input{flex:1;min-width:200px;max-width:none}
.access small{color:#68737d}.found{background:#eef7ee;border:1px solid #cfe5cf;border-radius:8px;padding:10px 14px;margin:12px 0;font-size:14px}
.found table{border-collapse:collapse;margin-top:6px;width:100%}.found td{padding:3px 10px 3px 0;vertical-align:top}
.found td:first-child{color:#4a5865;white-space:nowrap;width:1%}.loadbox{background:#f0f5fc;border-radius:8px;padding:14px 16px;margin:14px 0}.lbar{height:10px;background:#d9e3f0;border-radius:5px;margin:8px 0}
.lbar i{display:block;height:10px;background:#3d6fb6;border-radius:5px}.ic.red{background:#c62828;color:#fff}
section{flex:1;background:#fff;padding:24px 30px;border-radius:12px;box-shadow:0 1px 4px #0001;min-width:0}
h2{margin:0 0 4px;font-size:22px}.intro{background:#f5f8fb;border-radius:8px;padding:12px 16px;margin:12px 0 18px;font-size:14px}
.intro b{color:#1F3A5F}label.f{display:block;margin:14px 0}label.f .lab{display:block;font-weight:600;margin-bottom:4px}
label.f small,label.opt small{display:block;color:#68737d;font-size:12.5px;margin-top:3px}
input[type=text],input[type=password],input[type=email],input[type=number],input[type=time],select{width:100%;max-width:460px;
padding:8px 10px;border:1px solid #c5ccd4;border-radius:6px;font-size:15px}input:focus,select:focus{outline:2px solid #4a7bd0;border-color:#4a7bd0}
input[type=color]{width:70px;height:36px;border:1px solid #c5ccd4;border-radius:6px;padding:2px}
label.cb{display:flex;gap:10px;align-items:flex-start;padding:10px 12px;border:1px solid #e1e6eb;border-radius:8px;margin:8px 0;cursor:pointer}
label.cb:hover{background:#f8fafc}label.opt{display:block;padding:12px;border:1px solid #e1e6eb;border-radius:8px;margin:8px 0;cursor:pointer}
.pw{position:relative;display:inline-block;width:100%;max-width:460px}.pw button{position:absolute;right:4px;top:4px;background:none;
color:#4a5865;border:0;padding:4px 8px;font-size:12px;cursor:pointer}
.bar{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-top:24px;padding-top:16px;border-top:1px solid #eef1f4}
button.go,a.btn,span.btn{display:inline-block;background:#1F3A5F;color:#fff;border:0;padding:10px 20px;border-radius:8px;
text-decoration:none;font-size:15px;cursor:pointer}a.btn.next{background:#2e7d32}span.btn.off{background:#c3cad1;cursor:not-allowed}
a.btn.ghost{background:#fff;color:#1F3A5F;border:1px solid #c5ccd4}button.go:disabled{opacity:.7;cursor:wait}
.why{color:#68737d;font-size:13px}.banner{background:#e8f5e9;color:#1b5e20;border-radius:8px;padding:10px 14px;margin-bottom:12px}
.res{margin-top:22px}.sum span{display:inline-block;padding:3px 10px;border-radius:12px;font-size:13px;margin-right:6px}
.sum .g{background:#e8f5e9;color:#1b5e20}.sum .a{background:#fff6dd;color:#8a6100}.sum .r{background:#fdecea;color:#b71c1c}
ul.r{padding:0;margin:10px 0}ul.r li{list-style:none;display:flex;gap:10px;align-items:flex-start;padding:8px 10px;border-bottom:1px solid #f0f2f5}
ul.r li .ic{width:20px;height:20px;font-size:11px}label.reason{display:block;background:#fff8e1;padding:12px;border-radius:8px;margin-top:14px}
.two{display:flex;gap:30px;flex-wrap:wrap}.two>div:first-child{flex:1;min-width:320px}.two>div:last-child{width:320px}
.prev{border:1px solid #dde3e9;border-radius:8px;overflow:hidden}.pbar{background:#1F3A5F;color:#fff;padding:10px 12px;display:flex;
align-items:center;gap:10px;font-weight:600}div.f{margin:14px 0}div.f .lab{display:block;font-weight:600;margin-bottom:6px}div.f small{display:block;color:#68737d;font-size:12.5px;margin-top:6px}
label.browse{display:inline-block;cursor:pointer;padding:8px 18px;background:#fff;color:#1F3A5F;border:1px solid #1F3A5F;border-radius:8px;font-weight:600}label.browse:hover{background:#f0f4f9}#logoinfo{margin-top:6px;font-size:13px}
.pbar{justify-content:space-between}.pbar img{max-height:30px;max-width:120px;background:#fff;padding:2px;border-radius:3px}
.pbody{padding:14px 12px;height:90px}code{background:#f1f4f7;padding:1px 5px;border-radius:4px;font-size:13px}
.hint{color:#68737d;font-size:13px}.foot{margin-top:28px;font-size:13px;color:#68737d}.foot a{color:#4a5865}
table.props{border-collapse:collapse;width:100%;font-size:14px}table.props th{text-align:left;font-weight:600;padding:6px;border-bottom:2px solid #e1e6eb}
table.props td{padding:6px;border-bottom:1px solid #f0f2f5}table.props input,table.props select{width:100%;max-width:none;padding:5px 6px;font-size:14px}
#busy{display:none;position:fixed;inset:0;background:#fff9;z-index:9;align-items:center;justify-content:center;flex-direction:column;gap:12px}
#busy i{width:42px;height:42px;border:4px solid #c5ccd4;border-top-color:#1F3A5F;border-radius:50%;animation:sp 1s linear infinite}
@keyframes sp{to{transform:rotate(360deg)}}details{margin:12px 0}summary{cursor:pointer;color:#1F3A5F}
</style>"""

BUILD_PROGRESS_JS = """<script>(function(){function t(){fetch('/buildprog').then(function(r){return r.json();}).then(function(b){
document.getElementById('bbar').style.width=b.pct+'%';
document.getElementById('bstep').textContent='Building reports and dashboards - '+b.step+' of '+b.steps;
document.getElementById('btext').textContent=b.text;
var m=Math.floor(b.secs/60),s=b.secs%60;document.getElementById('btime').textContent=b.running?(m+':'+(s<10?'0':'')+s+' on this part;'):'';
if(b.finished){location.replace(location.href);}else{setTimeout(t,3000);}
}).catch(function(){setTimeout(t,5000);});}setTimeout(t,1500);})();</script>"""

MB_PROGRESS = """<div id="mbprog" style="margin:14px 0;padding:12px 14px;border:1px solid #d6dee8;border-radius:8px;background:#f7f9fc">
<div id="mbstage" style="font-weight:600">Starting Java...</div>
<div style="height:12px;background:#e3e9f1;border-radius:6px;margin:8px 0;overflow:hidden"><div id="mbbar" style="height:100%;width:2%;background:var(--brand,#1F3A5F);transition:width .8s"></div></div>
<div id="mbinfo" style="color:#5b6b7f;font-size:.9em">Checking...</div></div><!-- not answering after 4 minutes: the step is checked again, which shows why Metabase stopped -->
<script>(function(){var done=false;function t(){fetch('/mbhealth').then(function(r){return r.json();}).then(function(h){
var pct=h.state==='ok'?100:(h.state==='loading'?10+Math.round(h.progress*0.88):Math.min(10,Math.round(h.secs/6)));
document.getElementById('mbbar').style.width=pct+'%';
document.getElementById('mbstage').textContent=h.state==='ok'?'Metabase is up - checking the step...':(h.state==='loading'?'Loading Metabase: '+h.progress+'%':'Starting Java...');
var m=Math.floor(h.secs/60),s=h.secs%60;document.getElementById('mbinfo').textContent=m+':'+(s<10?'0':'')+s+' so far (usually 2-5 minutes)'+(h.secs>420?' - taking longer than usual; the support bundle includes the Metabase log':'');
if((h.state==='ok'||(DOWNRECHECK&&h.state==='down'&&h.secs>240))&&!done){done=true;var b=document.querySelector('#stageform button.go');if(b){b.click();}}else if(!done){setTimeout(t,2000);}
}).catch(function(){setTimeout(t,3000);});}t();})();</script>"""

JS = """<script>
document.querySelectorAll('input[type=password]').forEach(function(i){var w=document.createElement('span');w.className='pw';
i.parentNode.insertBefore(w,i);w.appendChild(i);var b=document.createElement('button');b.type='button';b.textContent='Show';
b.onclick=function(){i.type=i.type==='password'?'text':'password';b.textContent=i.type==='password'?'Show':'Hide';};w.appendChild(b);});
if(document.body.dataset.live==='1'){setInterval(function(){var a=document.activeElement;
var typing=(a&&(a.tagName==='INPUT'||a.tagName==='SELECT'||a.tagName==='TEXTAREA'));
var filled=[].some.call(document.querySelectorAll('input[type=password],input[type=email],input[type=text]'),function(i){return i.value&&i.defaultValue!==i.value;});
if(!typing&&!filled){location.reload();}},10000);}
var f=document.getElementById('stageform');if(f){f.addEventListener('submit',function(){var b=f.querySelector('button.go');
if(b){b.disabled=true;b.textContent='Checking...';}document.getElementById('busy').style.display='flex';});}
function upd(){var c=document.getElementById('col'),o=document.getElementById('org');if(c){document.getElementById('pbar').style.background=c.value;}
if(o){document.getElementById('porg').textContent=o.value;}}
['col','org'].forEach(function(x){var e=document.getElementById(x);if(e){e.addEventListener('input',upd);}});upd();
var lg=document.getElementById('logo');if(lg){lg.addEventListener('change',function(){var fl=lg.files[0],info=document.getElementById('logoinfo');
if(!fl){return;}document.getElementById('logoname').textContent=fl.name;var kb=Math.round(fl.size/1024);var url=URL.createObjectURL(fl);var im=new Image();im.onload=function(){
var w=im.naturalWidth,h=im.naturalHeight,msg=w+' x '+h+' px, '+kb+' KB',ok=true;
if(fl.size>2097152){msg+=' - too large (max 2 MB)';ok=false;}else if(w<300){msg+=' - small: it may print blurred (300+ px wide recommended)';}
else if(w/h<1.5){msg+=' - square or tall: it will appear small (wide logos look best)';}else{msg+=' - good';}
info.textContent=msg;info.style.color=ok?(msg.endsWith('good')?'#1b5e20':'#8a6100'):'#b71c1c';
var p=document.getElementById('plogo');p.src=url;p.style.display='inline';};im.src=url;});}
</script>"""


# ------------------------------------------------------------------ what this server already has (shown per step)
def _try(fn, default=None):
    try:
        return fn()
    except (Exception, SystemExit):  # noqa: BLE001 - detection never breaks the page
        return default


def pg_install_info():
    """PostgreSQL installed on this server (Windows registry): version, folders, service and its state."""
    if not WIN:
        return {}
    import winreg
    out = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\PostgreSQL\Installations") as root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                name = winreg.EnumKey(root, i)
                with winreg.OpenKey(root, name) as k:
                    def val(n):
                        try:
                            return winreg.QueryValueEx(k, n)[0]
                        except OSError:
                            return ""
                    out = {"version": val("Version"), "base": val("Base Directory"), "data": val("Data Directory"),
                           "service": val("Service ID") or name}
    except OSError:
        return {}
    if out.get("service"):
        r = run(["sc", "query", out["service"]], timeout=20)
        out["state"] = "running" if "RUNNING" in r.stdout else "stopped" if "STOPPED" in r.stdout else "unknown"
    return out


def pg_databases():
    """Existing analytics databases with size, tables and the period of data (needs the stored admin password)."""
    sup = SS.get("PG_SUPERUSER_PASSWORD")
    if not sup:
        return None
    host, port = os.getenv("PG_HOST", "localhost"), os.getenv("PG_PORT", "5432")
    rows = []
    with pg("postgres", sup, host=host, port=port) as c:
        for name, size in c.execute("SELECT datname, pg_size_pretty(pg_database_size(datname)) FROM pg_database "
                                    "WHERE datname IN ('opera_analytics', 'metabase_app_db') ORDER BY 1").fetchall():
            rows.append([name, size, ""])
        roles = [r[0] for r in c.execute("SELECT rolname FROM pg_roles WHERE rolname IN "
                                         "('opera_etl', 'metabase_user', 'metabase_app') ORDER BY 1").fetchall()]
    for r in rows:
        if r[0] == "opera_analytics":
            with pg("postgres", sup, "opera_analytics", host, port) as c:
                t = c.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema IN "
                              "('staging','hotel','reporting')").fetchone()[0]
                per = _try(lambda: c.execute("SELECT resort, min(arrival_date), max(arrival_date) FILTER (WHERE "
                                             "arrival_date < current_date + 1100), count(*) FROM "
                                             "staging.opera_reservations GROUP BY resort ORDER BY 1").fetchall(), [])
                r[2] = f"{t} tables" + "".join(f"; {p}: {a:%b %Y} - {b:%b %Y}, {n:,} reservations" for p, a, b, n in per)
        elif r[0] == "metabase_app_db":
            r[2] = "Metabase's dashboards, users and settings"
    return rows, roles


def task_info(names):
    if not WIN:
        return []
    out = []
    for n in names:
        r = run(["schtasks", "/query", "/tn", n, "/fo", "list", "/v"], timeout=20)
        if r.returncode != 0:
            continue
        info = {ln.split(":", 1)[0].strip(): ln.split(":", 1)[1].strip() for ln in r.stdout.splitlines() if ":" in ln}
        out.append((n, f"{info.get('Status', '?')} · next run {info.get('Next Run Time', '?')} · last run "
                       f"{info.get('Last Run Time', '?')}"))
    return out


def detect(sid, st):
    """(label, value) rows describing what is already in place for this step."""
    rows = []
    env = lambda n: os.getenv(n) or ""   # noqa: E731
    if sid == "0":
        if ENV_FILE.exists():
            rows.append(("Existing settings file", str(ENV_FILE)))
        if (CFG / "settings.json").exists():
            rows.append(("Organisation and properties", f"{APPSET.org_name()} - {', '.join(APPSET.codes())} "
                                                         f"({CFG / 'settings.json'})"))
        if SS.FILE.exists():
            rows.append(("Encrypted password store", str(SS.FILE)))
        rows += [("Scheduled task", f"{n}: {i}") for n, i in task_info(["OPERA Analytics - ETL", "OPERA Analytics Metabase",
                                                                         "OPERA Analytics Print Portal"])]
    elif sid == "2":
        s = APPSET.load()
        if (CFG / "settings.json").exists():
            rows.append(("Current settings", f"{s['organisation']} · {s['product']} · colour {s['colour']}"))
        if s.get("logo"):
            rows.append(("Current logo", f"{s['logo']} ({logo_desc(s['logo'])})" if Path(s["logo"]).exists()
                         else f"{s['logo']} (file missing)"))
    elif sid == "3":
        pi = _try(pg_install_info, {})
        if pi:
            rows.append(("PostgreSQL on this server", f"version {pi.get('version')} · service {pi.get('service')} "
                                                       f"({pi.get('state', '?')})"))
            rows.append(("Program folder", pi.get("base", "")))
            rows.append(("Data folder (databases)", pi.get("data", "")))
        if env("PG_HOST"):
            rows.append(("Analytics database settings", f"{env('PG_DATABASE') or 'opera_analytics'} on "
                                                        f"{env('PG_HOST')}:{env('PG_PORT') or '5432'}, loader {env('PG_USER')}"))
        dbs = _try(pg_databases)
        if dbs:
            for name, size, note in dbs[0]:
                rows.append((f"Existing database {name}", f"{size}" + (f" - {note}" if note else "")))
            if dbs[1]:
                rows.append(("Existing accounts", ", ".join(dbs[1]) + " (kept; passwords refreshed and stored encrypted)"))
            if dbs[0]:
                rows.append(("What happens", "Existing databases and their data are kept - nothing is deleted"))
        elif SS.get("PG_SUPERUSER_PASSWORD") is None and pi:
            rows.append(("Existing databases", "type the administrator password and press the button to see them"))
    elif sid == "4":
        if env("ORACLE_HOST"):
            rows.append(("OPERA connection already set", f"{env('ORACLE_USER')} @ {env('ORACLE_HOST')}:"
                                                         f"{env('ORACLE_PORT')}/{env('ORACLE_SERVICE')}"))
            rows.append(("Password", "saved (encrypted)" if SS.get("ORACLE_PASSWORD") else "not saved yet"))
        if st["values"].get("oracle_version"):
            rows.append(("Oracle version", st["values"]["oracle_version"]))
        if env("ORACLE_CLIENT_DIR"):
            rows.append(("Oracle Instant Client", env("ORACLE_CLIENT_DIR")))
    elif sid == "5":
        props = APPSET.properties()
        if (CFG / "settings.json").exists() and props:
            rows += [(f"Property {p['code']}", f"{p['name']} · {APPSET.fy_text(p['code'])} ({APPSET.fy_label(dt.date.today(), p['code'])}) · "
                                               f"{p.get('currency', '')} · {p.get('time_zone', '')}") for p in props]
    elif sid in ("6", "7"):
        dbs = _try(pg_databases)
        if dbs:
            for name, size, note in dbs[0]:
                if name == "opera_analytics":
                    rows.append(("Already in the analytics database", f"{size} - {note}"))
        pr = load_progress()
        if sid == "7" and pr.get("labels"):
            todo = [lb for lb, _a, _e in load_steps() if lb not in pr.get("done", {})]
            rows.append(("Previous first load", f"{len(pr.get('done', {}))} steps done"
                                                + (" - finished" if pr.get("finished") else "")))
            if todo:
                rows.append(("Still to load", "; ".join(todo)))
    elif sid == "8":
        mbdir = Path(os.getenv("METABASE_DIR", r"C:\Metabase" if WIN else "/opt/metabase"))
        if (mbdir / "metabase.jar").exists():
            rows.append(("Metabase program", str(mbdir / "metabase.jar")))
        jars = list((mbdir / "plugins").glob("ojdbc*.jar")) if (mbdir / "plugins").exists() else []
        if jars:
            rows.append(("Oracle driver for Metabase", str(jars[0])))
        up = _try(lambda: mb("GET", "/api/session/properties"))
        if up is not None:
            rows.append(("Metabase", "running on port 3000 - " + ("administrator set up" if up.get("has-user-setup")
                                                                  else "new, not set up yet")))
        if SS.get("MB_API_KEY"):
            rows.append(("Build API key", "saved (encrypted)"))
            admins = _try(mb_admins, [])
            if admins:
                rows.append(("Metabase administrator(s) - sign in with",
                             ", ".join(u.get("email", "") for u in admins)))
        rows += [("Scheduled task", f"{n}: {i}") for n, i in task_info(["OPERA Analytics Metabase"])]
    elif sid == "9":
        rows += [("Scheduled task", f"{n}: {i}") for n, i in task_info(
            ["OPERA Analytics Metabase", "OPERA Analytics Print Portal", "OPERA Analytics - ETL", "OPERA Analytics - Backup"])]
    elif sid == "10":
        if (CFG / "Caddyfile").exists():
            rows.append(("HTTPS configuration", str(CFG / "Caddyfile")))
        if (CFG / "trust" / "OPERA_Analytics_CA.crt").exists():
            rows.append(("Certificate for staff PCs", str(CFG / "trust")))
    elif sid == "11":
        bd = st["values"].get("backup_dir") or env("BACKUP_DIR")
        if bd:
            rows.append(("Backup folder", bd))
            last = _try(lambda: sorted(Path(bd).glob("opera_analytics_2*.dump"))[-1])
            if last:
                rows.append(("Latest backup", f"{last.name} ({last.stat().st_size / 2 ** 20:.0f} MB, "
                                              f"{dt.datetime.fromtimestamp(last.stat().st_mtime):%d %b %Y %H:%M})"))
    elif sid == "12":
        if env("SMTP_HOST"):
            rows.append(("Mail server", f"{env('SMTP_HOST')}:{env('SMTP_PORT') or '587'} as {env('SMTP_USER')}"))
            rows.append(("Alerts go to", env("ALERT_TO")))
            rows.append(("Password", "saved (encrypted)" if SS.get("SMTP_PASSWORD") else "not saved yet"))
    return [(a, b) for a, b in rows if b]


def found_box(sid, st):
    rows = _try(lambda: detect(sid, st), [])
    if not rows:
        return ""
    return ('<div class="found"><b>Already on this server</b><table>' + "".join(
        f"<tr><td>{html.escape(a)}</td><td>{html.escape(str(b))}</td></tr>" for a, b in rows) + "</table></div>")


def props_form(v):
    found = v.get("opera_properties", [])
    if not found:
        return '<p>Press <b>Check and continue</b> to list the properties found in OPERA.</p>'
    chosen = {p["code"]: p for p in APPSET.properties()}
    default = APPSET.default_code()
    months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
              "November", "December"]
    rows = []
    for p in found:
        c = p["code"]
        cp = chosen.get(c, {})
        fy = int(cp.get("fiscal_start_month") or APPSET.fiscal_start_month())   # new property: the main property's year
        rows.append(
            f'<tr><td><input type="checkbox" name="pick_{c}" {"checked" if c in chosen else ""}></td>'
            f'<td><input type="radio" name="default" value="{c}" {"checked" if c == default else ""}></td>'
            f'<td><b>{html.escape(c)}</b><br><span class="hint" style="white-space:nowrap">business date {p["open"]}</span></td>'
            f'<td><input name="name_{c}" value="{html.escape(cp.get("name") or p["name"])}"></td>'
            f'<td><select name="fy_{c}">' + "".join(f'<option value="{i}" {"selected" if i == fy else ""}>{m}</option>'
                                                    for i, m in enumerate(months, 1)) + '</select><br>'
            f'<select name="fyl_{c}" title="How the fiscal year is named on reports">'
            + "".join(f'<option value="{v}" {"selected" if cp.get("fiscal_label", APPSET.fiscal_label_style()) == v else ""}>{t}</option>'
                      for v, t in (("start", "named FY2026/27"), ("end", "named FY2027 (year it ends)")))
            + '</select></td>'
            f'<td><input name="cur_{c}" value="{html.escape(cp.get("currency", "USD"))}" style="width:70px"></td>'
            f'<td><input name="rooms_{c}" value="{cp.get("total_rooms") or p.get("rooms") or ""}" style="width:70px" '
            f'placeholder="rooms"></td>'
            f'<td><input name="tz_{c}" value="{html.escape(cp.get("time_zone", "UTC"))}"></td>'
            f'<td><input name="hol_{c}" value="{html.escape(",".join(cp.get("holiday_countries", [])))}" placeholder="JM,US"></td></tr>')
    return ('<input type="hidden" name="props_table" value="1"><table class="props"><tr><th>Use</th><th>Main</th><th>Code</th>'
            '<th>Name on reports</th><th>Fiscal year</th><th>Currency</th><th>Rooms to sell</th><th>Time zone</th>'
            '<th>Holidays</th></tr>'
            + "".join(rows) + '</table><p class="hint">Tick each property to report on; <b>Main</b> is the one shown first. '
            'Time zone like America/Jamaica; holidays as country codes (JM, US, ...).</p>')


def _listening(port):
    """True when something answers on this server's port (the HTTPS server, Metabase, the portal)."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.5):
            return True
    except OSError:
        return False


def server_ip():
    """This server's own network address (the one staff PCs reach), not 127.0.0.1."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
            u.connect(("10.255.255.255", 1))           # no packet is sent: only picks the outgoing interface
            return u.getsockname()[0]
    except OSError:
        return _try(lambda: socket.gethostbyname(socket.gethostname()), "") or ""


HTTPS_STATE = {"down": False}


def access_links(st):
    """The addresses staff use, as they work right now, plus the Metabase dashboards found by name. HTTPS addresses
    only when the HTTPS server really answers on 443 and 8443; otherwise the direct addresses with their ports."""
    host = socket.gethostname().lower()
    configured = st["values"].get("https") != "off" and (CFG / "Caddyfile").exists()
    https = configured and _listening(443) and _listening(8443)
    HTTPS_STATE["down"] = configured and not https
    mb_url = f"https://{host}/" if https else f"http://{host}:3000/"
    portal = f"https://{host}:8443/" if https else f"http://{host}:8095/"
    dashes = []
    key = _try(lambda: SS.get("MB_API_KEY"))
    if key:
        found = _try(lambda: mb("GET", "/api/search?models=dashboard&q=" + urllib.parse.quote(APPSET.org_name()), key=key), {})
        for d in (found or {}).get("data", []):
            if any(w in d.get("name", "") for w in ("Reports Menu", "Executive Dashboard")):
                dashes.append((d["name"], f"{mb_url}dashboard/{d['id']}"))
    return host, https, mb_url, portal, sorted(dashes)


def page_done():
    st = load_state()
    if open_stage(st) is not None:
        return page(open_stage(st))
    s = APPSET.load()
    host, https, mb_url, portal, dashes = access_links(st)
    v = st["values"]
    logo = '<img src="/logo" style="max-height:44px;margin-right:16px">' if s.get("logo") and Path(s["logo"]).exists() else ""
    ambers = [(t, st["stages"][i].get("amber_reason")) for i, t, _f in STAGES if st["stages"].get(i, {}).get("status") == AMBER]
    later = v.get("alerts") == "later"
    card = lambda title, body, link=None, btn=None: (   # noqa: E731
        f'<div class="card"><h3>{title}</h3>{body}' + (f'<p><a class="btn next" href="{link}" target="_blank">{btn}</a></p>'
                                                       if link else "") + "</div>")
    ip = server_ip()
    alt = lambda u: (f'<p class="hint">If PCs cannot find the name <b>{html.escape(host)}</b>, use the address: '   # noqa: E731
                     f'<span class="url">{html.escape(u.replace("//" + host, "//" + ip, 1))}</span></p>' if ip else "")
    dash_list = "".join(f'<li><a href="{html.escape(u)}" target="_blank">{html.escape(n)}</a></li>' for n, u in dashes)
    staff_mail = urllib.parse.quote(f"{APPSET.product_name()} is ready for {s['organisation']}.\r\n\r\n"
                                    f"Dashboards and reports: {mb_url}\r\nPrint portal: {portal}\r\n"
                                    + (f"(or by address: {mb_url.replace('//' + host, '//' + ip, 1)} and "
                                       f"{portal.replace('//' + host, '//' + ip, 1)})\r\n" if ip else "") + "\r\n"
                                    "Log in with the Metabase account your administrator created for you.")
    body = (
        f'<section class="done"><div class="hero">{logo}<div><h2>Setup complete</h2>'
        f'<p>{html.escape(APPSET.product_name())} is installed and running for <b>{html.escape(s["organisation"])}</b> '
        f'({", ".join(html.escape(p["code"] + " " + p["name"]) for p in APPSET.properties())}).</p></div></div>'
        + ('<div class="amberlist"><b>The HTTPS server is not running</b>, so the addresses below are the direct ones '
           '(with port numbers). To bring back the https addresses: Control Panel &gt; <b>Restart HTTPS</b>, or reopen '
           '<a href="/?s=10">step 11 (HTTPS)</a> and press Check.</div>' if HTTPS_STATE["down"] else "")
        + '<div class="cards">'
        + card("Dashboards and reports (Metabase)",
               f'<p class="url">{html.escape(mb_url)}</p><p class="hint">Sign in with the administrator account'
               + (f' <b>{html.escape(v["mb_email"])}</b>' if v.get("mb_email") else "") + '.</p>'
               + (f'<ul class="dl">{dash_list}</ul>' if dash_list else "") + alt(mb_url), mb_url, "Open Metabase")
        + card("Print portal", f'<p class="url">{html.escape(portal)}</p><p class="hint">Staff print reports and lists '
               'here with their Metabase login.</p>' + alt(portal), portal, "Open the Print portal")
        + card("Control Panel", '<p>Desktop icon <b>Aedn Analytics</b>, or Start menu &gt; Aedn Analytics &gt; Control Panel.'
               '</p><p class="hint">Refresh data, restart services, report permissions, passwords, Apply update.</p>')
        + card("Acceptance report", '<p>Every check and licence confirmation, for your records.</p>',
               "/acceptance", "Open the acceptance report")
        + '</div>' + access_form(ACCESS_NOTE.pop("finish", "")) + '<h3>Next steps</h3><ol class="next">'
        + f'<li><b>Add your staff</b> in Metabase: <a href="{mb_url}admin/people" target="_blank">Admin &gt; People</a> '
          '&gt; Invite someone; then choose what each can open in the Control Panel &gt; Report permissions.</li>'
        + ('<li><b>Trust this server on staff PCs</b>: run <code>' + html.escape(str(CFG / "trust" / "Trust this server.cmd"))
           + '</code> once on each PC (as administrator), or deploy <code>OPERA_Analytics_CA.crt</code> by Group Policy. '
             'Until then browsers show a certificate warning.</li>' if https else "")
        + (f'<li><b>Set up e-mail alerts</b>: reopen this wizard and go to <a href="/?s=12">step 13</a>.</li>' if later else "")
        + f'<li><b>Tell your team</b>: <a href="mailto:?subject={urllib.parse.quote(s["organisation"] + " - " + APPSET.product_name())}'
          f'&body={staff_mail}">e-mail the addresses</a> (opens your mail program with the links filled in).</li>'
        + f'<li><b>Backups</b> run nightly to <code>{html.escape(v.get("backup_dir") or os.getenv("BACKUP_DIR") or "-")}</code>; '
          'the data refreshes from OPERA every 15 minutes.</li></ol>'
        + ('<div class="amberlist"><b>Accepted with a reason:</b><ul>' + "".join(
            f"<li>{html.escape(t)}: {html.escape(r or '')}</li>" for t, r in ambers) + "</ul></div>" if ambers else "")
        + '<div class="foot">You can close this window and the black wizard window now. The wizard stays available from '
          'the desktop icon <b>Aedn Analytics Setup</b> to change settings or add mail later. &nbsp;·&nbsp; '
          f'v{APP_VERSION} · wizard build {WIZARD_BUILD}</div></section>')
    navs = "".join(f'<a href="/?s={i}"><span class="ic green">&#10003;</span>{int(i) + 1}. {html.escape(t)}</a>' for i, t, _f in STAGES)
    extra = """<style>.done .hero{display:flex;align-items:center;background:linear-gradient(90deg,#e8f5e9,#fff);
border-radius:10px;padding:18px 20px;margin-bottom:18px}.done .hero h2{font-size:26px;color:#1b5e20}.done .hero p{margin:4px 0 0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px}.card{border:1px solid #e1e6eb;
border-radius:10px;padding:16px 18px}.card h3{margin:0 0 8px;font-size:17px}.card .url{font:600 15px Consolas,monospace;
color:#1F3A5F;word-break:break-all}.dl{margin:6px 0;padding-left:18px;font-size:14px}ol.next li{margin:8px 0;line-height:1.45}
.amberlist{background:#fff8e1;border-radius:8px;padding:10px 14px;margin-top:14px;font-size:14px}</style>"""
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(APPSET.product_name())} - setup complete"
            f"</title>{CSS}{extra}</head><body style='--brand:{s['colour']}' data-live='{1 if RESET_JOB.get("running") else 0}'><header><div><div class='t'>"
            f"{html.escape(APPSET.product_name())} setup</div><div class='s'>{html.escape(APPSET.org_name())}</div></div>"
            f"<div class='prog'><span>All {len(STAGES)} steps complete</span><div><i style='width:100%'></i></div></div></header>"
            f"<main><nav>{navs}<a href='/finish' class='cur'><span class='ic green'>&#9733;</span>Finished</a></nav>{body}</main>"
            f"{JS}</body></html>")


def access_form(note=""):
    """Set a Metabase administrator password right away - its own small form, never tied to a step or a build."""
    if RESET_JOB.get("running"):
        sec = int(time.time() - RESET_JOB["started"])
        return ('<div class="access"><b>Setting the password for ' + html.escape(RESET_JOB["email"]) + '...</b>'
                f'<div class="lbar"><i style="width:{min(95, sec * 100 // 180)}%"></i></div>'
                f'<small>{sec} s so far - now: {html.escape(RESET_JOB.get("phase") or "starting")}. This page updates by '
                'itself; the password is tested by signing in before it says done (at most about 4 minutes).</small></div>')
    v = load_state()["values"]
    admins = ", ".join(u.get("email", "") for u in (_try(mb_admins, []) or []))
    return ('<div class="access"><b>Need to get into Metabase? Set a new administrator password</b>'
            + (f'<div class="banner" style="margin-top:8px">{note}</div>' if note else "")
            + '<form method="post" action="/mbreset" class="row">'
            f'<input type="email" name="email" placeholder="administrator e-mail" value="{html.escape(v.get("mb_email", "") or admins.split(",")[0])}" required>'
            '<input type="password" name="password" placeholder="new password (8+ characters, letters and a number)" required>'
            '<button class="go">Set password now</button></form>'
            + (f'<small>Administrator account(s) found: {html.escape(admins)}</small>' if admins else
               '<small>Type the e-mail used to sign in to Metabase. The account, dashboards and reports are kept.</small>')
            + "</div>")


def page(sid, just_done=None):
    st = load_state()
    cur = open_stage(st)
    if sid is None and cur is None:
        return page_done()                    # everything passed: open on the finished page
    sid = sid if sid in dict((i, 1) for i, _t, _f in STAGES) else (cur or "13")
    loading = bool(JOBS.get("load", {}).get("running"))
    building = bool(JOBS.get("build", {}).get("running"))
    if sid == "7" and (loading or st["stages"].get("7", {}).get("status") == BUSY):
        run_stage("7", {})            # live progress; when the load has just finished this runs the final check
        st = load_state()
        cur = open_stage(st)
    if sid == "8" and (building or st["stages"].get("8", {}).get("status") == BUSY) and build_progress().get("labels"):
        run_stage("8", {"_poll": "1"})
        st = load_state()
        cur = open_stage(st)
    busy_now = (sid == "7" and loading) or (sid == "8" and building) or (sid == "8" and bool(RESET_JOB.get("running")))
    s = APPSET.load()
    v = dict(st["values"])
    has_logo = bool(s.get("logo") and Path(s["logo"]).exists())
    vals = {"org": html.escape(s["organisation"]), "product": html.escape(s["product"]), "colour": s["colour"],
            "who": html.escape(v.get("who", "")), "mb_email": html.escape(v.get("mb_email", "")),
            # the build key is created and stored by the wizard: nothing to type, never shown on the page
            "mb_key_block": ('<p class="hint">Build API key: created by this wizard and saved encrypted - used '
                             'automatically for builds and updates; nothing to type.</p>') if _try(lambda: SS.get("MB_API_KEY")) else "",
            "mb_key_hide": 'style="display:none"' if _try(lambda: SS.get("MB_API_KEY")) else "",
            "logo_src": f"/logo?{int(time.time())}" if has_logo else "", "logo_vis": "" if has_logo else 'style="display:none"',
            "logo_current": (f'<label class="cb" style="max-width:460px"><input type="checkbox" name="logo_remove"> '
                             f'<span>Remove the current logo ({html.escape(logo_desc(s["logo"]))})</span></label>') if has_logo else "",
            "branding_dir": html.escape(str(BRANDING)),
            "logo_name": html.escape(f"Current: {Path(s['logo']).name} ({logo_desc(s['logo'])})") if has_logo else "No file chosen",
            "backup_copies": v.get("backup_copies", "14"), "backup_time": v.get("backup_time", "02:30"),
            "props_form": props_form(v)}
    for k, _t in LICENCE_BOXES:
        vals[f"chk_{k}"] = "checked" if v.get(k) else ""
    hist = v.get("history", "all")
    for h in ("all", "5y", "3y", "2y"):
        vals[f"h_{h}"] = "selected" if hist == h else ""
    defaults = {"oracle_port": "1521", "pg_host": "localhost", "pg_port": "5432", "smtp_port": "587"}
    for k in ("oracle_host", "oracle_port", "oracle_service", "oracle_user", "backup_dir", "smtp_host", "smtp_user",
              "smtp_from", "alert_to", "pg_host", "pg_port", "smtp_port"):
        # what was typed in this wizard, else what an earlier install already has in config\.env, else the default
        env_name = {"alert_to": "ALERT_TO"}.get(k, k.upper())
        vals.setdefault(k, html.escape(str(v.get(k) or os.getenv(env_name) or defaults.get(k, ""))))
    saved = "saved - leave empty to keep it"
    for ph, name, empty in (("ph_pg_super", "PG_SUPERUSER_PASSWORD", ""), ("ph_oracle", "ORACLE_PASSWORD", ""),
                            ("ph_mb_admin", "MB_ADMIN_PASSWORD", ""), ("ph_mb_key", "MB_API_KEY", ""),
                            ("ph_smtp", "SMTP_PASSWORD", "")):
        try:
            vals[ph] = saved if SS.get(name) else empty
        except Exception:  # noqa: BLE001
            vals[ph] = empty
    done_n = sum(1 for i, _t, _f in STAGES if passed(st, i))
    pct = int(done_n * 100 / len(STAGES))
    icon = {OK: "&#10003;", AMBER: "!", RED: "&#10005;", BUSY: "&#8987;"}
    navs = ""
    for i, t, _f in STAGES:
        stt = st["stages"].get(i, {}).get("status")
        lock = cur is not None and int(i) > int(cur)
        navs += (f'<a href="/?s={i}" class="{"cur " if i == sid else ""}{"lock" if lock else ""}">'
                 f'<span class="ic {stt or ""}">{icon.get(stt, int(i) + 1)}</span>{int(i) + 1}. {html.escape(t)}</a>')
    title = dict((i, t) for i, t, _f in STAGES)[sid]
    what, ready, dur = INTRO[sid]
    stg = st["stages"].get(sid, {})
    res = stg.get("results", [])
    reds = sum(1 for lv, _ in res if lv == RED)
    ambers = sum(1 for lv, _ in res if lv == AMBER)
    locked = cur is not None and int(sid) > int(cur)
    amber = ('<label class="reason"><b>Some items are amber.</b> You can go on, but type a short reason first '
             '(e.g. "backup disk arrives next week"), then press the button again.'
             f'<br><input type="text" name="amber_reason" value="{html.escape(stg.get("amber_reason") or "")}"></label>') \
        if stg.get("status") == AMBER and not reds else ""
    busy_html = ""
    if sid == "8" and building:
        bp = build_progress()
        total = len(bp.get("labels", [])) or 1
        n = len(bp.get("done", {})) + len(bp.get("failed", {}))
        ov = build_overall()
        busy_html = (f'<div class="loadbox"><b id="bstep">Building reports and dashboards - {ov["step"]} of {ov["steps"]}</b>'
                     f'<div class="lbar"><i id="bbar" style="width:{ov["pct"]}%;transition:width .8s"></i></div>'
                     f'<span class="hint"><span id="btext">{html.escape(ov["text"])}</span> · <span id="btime"></span> '
                     'about 10-30 minutes in all. You can close the browser; keep the black wizard window open.</span></div>'
                     + BUILD_PROGRESS_JS)
    if sid == "7":
        pr = load_progress()
        total = len(pr.get("labels", [])) or 1
        n = len(pr.get("done", {})) + len(pr.get("failed", {}))
        if loading:
            busy_html = (f'<div class="loadbox"><b>Loading - step {min(n + 1, total)} of {total}</b>'
                         f'<div class="lbar"><i style="width:{int(n * 100 / total)}%"></i></div>'
                         f'<span class="hint">{html.escape(pr.get("current") or "")} · this page updates every 10 seconds. '
                         'You can close the browser; keep the black wizard window open (closing it pauses the load - '
                         'it carries on from the same step when you start it again).</span></div>')
    form = FORMS.get(sid, "").format(**vals)
    if sid == "7" and not loading and not load_progress().get("labels"):
        form = review_html(st) + form
    if sid == "13":
        nav_next = '<a class="btn next" href="/finish">Finish &rarr;</a>' if passed(st, "13") else ""
    elif passed(st, sid):
        nav_next = f'<a class="btn next" href="/?s={int(sid) + 1}">Next: {html.escape(dict((i, t) for i, t, _f in STAGES)[str(int(sid) + 1)])} &rarr;</a>'
    else:
        why = ("" if not stg else f"Fix the {reds} red item{'s' if reds > 1 else ''} below, then press the button again."
               if reds else "Type a reason for the amber items above, then press the button again." if ambers else "")
        nav_next = f'<span class="why">{why}</span>' if why else ""
    back = f'<a class="btn ghost" href="/?s={int(sid) - 1}">&larr; Back</a>' if sid != "0" else ""
    label = {"7": "Start the first load", "13": "Create the acceptance report"}.get(sid, "Check and continue")
    if sid == "7" and load_progress().get("labels"):
        todo = [lb for lb, _a, _e in load_steps() if lb not in load_progress().get("done", {})]
        if todo:
            label = f"Load the missing parts ({len(todo)} step{'s' if len(todo) > 1 else ''})"
        elif not passed(st, "7"):
            label = "Continue the load"
    go_btn = (f'<button class="go" disabled>{"Loading" if sid == "7" else "Building"}... please wait</button>'
              if busy_now else f'<button class="go">{label}</button>')
    if sid == "12":
        go_btn += (' <button class="go" name="later" value="1" formnovalidate style="background:#fff;color:#1F3A5F;'
                   'border:1px solid #1F3A5F">Set up later</button>')
    if sid == "7" and not loading and not passed(st, "7"):
        have = _try(existing_data, {}) or {}
        if have and all(c in have for c in APPSET.codes()):
            go_btn += (' <button class="go" name="keep" value="1" formnovalidate style="background:#fff;color:#1F3A5F;'
                       'border:1px solid #1F3A5F">Keep the data already loaded</button>')
    done = f'<div class="banner">&#10003; Step {int(just_done) + 1} is complete. This is the next step.</div>' if just_done is not None else ""
    results = "".join(f'<li><span class="ic {lv}">{icon[lv]}</span><span>{html.escape(m)}</span></li>' for lv, m in res)
    summary = (f'<div class="sum"><span class="g">{len(res) - reds - ambers} OK</span>'
               + (f'<span class="a">{ambers} to review</span>' if ambers else "")
               + (f'<span class="r">{reds} to fix</span>' if reds else "") + "</div>") if stg and stg.get("status") != BUSY else ""
    body = (f'<section>{done}<h2>Step {int(sid) + 1} of {len(STAGES)}: {html.escape(title)}</h2>'
            f'{found_box(sid, st)}{access_form(ACCESS_NOTE.pop(sid, "")) if sid == "8" else ""}<div class="intro">{html.escape(what)}<br><b>Have ready:</b> {html.escape(ready)} &nbsp; '
            f'<b>Takes:</b> {html.escape(dur)}</div>'
            + (f"<p>Please finish step {int(cur) + 1} first.</p><p><a class='btn' href='/?s={cur}'>Go to step {int(cur) + 1}</a></p>" if locked else
               f'<form id="stageform" method="post" action="/run?s={sid}" enctype="multipart/form-data">{form}{amber}'
               f'{busy_html}<div class="bar">{back}{go_btn}{nav_next if not busy_now else ""}</div></form>')
            + (f'<div class="res"><h3>Last check</h3>{summary}<ul class="r">{results}</ul></div>' if stg else "")
            + '<div class="foot">Need help? <a href="/bundle">Download a support bundle</a> (no passwords or guest data) and '
              'send it to support. &nbsp;·&nbsp; v' + APP_VERSION + ' · wizard build ' + WIZARD_BUILD + ' &nbsp;·&nbsp; <a href="/reset" onclick="return confirm(\'Check every step again from '
              'the start? What you typed is kept.\')">Start over</a></div></section>')
    if stg and any(lv == BUSY and m.startswith("Metabase is starting") for lv, m in res):
        # live progress from Metabase itself; when it is up the step is checked again automatically
        # only the Metabase step itself re-checks a Metabase that does not answer (it explains why); others wait
        body = body.replace('<div class="res">', MB_PROGRESS.replace("DOWNRECHECK", "true" if sid == "8" else "false")
                            + '<div class="res">', 1)
    refresh = ""   # live steps refresh through JS (below), which never reloads while something is being typed
    return (f"<!doctype html><html><head><meta charset='utf-8'><meta name=viewport content='width=device-width'>"
            f"<title>{html.escape(APPSET.product_name())} setup</title>{CSS}{refresh}</head><body style='--brand:{s['colour']}' data-live='{1 if busy_now else 0}'>"
            f"<header><div><div class='t'>{html.escape(APPSET.product_name())} setup</div>"
            f"<div class='s'>{html.escape(APPSET.org_name())} · {'upgrade' if st.get('mode') == 'upgrade' else 'new install'}</div></div>"
            f"<div class='prog'><span>{done_n} of {len(STAGES)} steps complete</span><div><i style='width:{pct}%'></i></div></div></header>"
            f"<main><nav>{navs}</nav>{body}</main><div id='busy'><i></i><div>Checking - this can take a minute...</div></div>"
            f"{JS}</body></html>")


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="text/html; charset=utf-8", extra=()):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except Exception as e:  # noqa: BLE001 - show the problem instead of an empty page
            log(f"page error: {e!r}")
            try:
                self.send(500, f"<!doctype html><meta charset=utf-8>{CSS}<header>Setup wizard - error</header><main>"
                               f"<section><h2>Something went wrong</h2><p>{html.escape(str(e))}</p>"
                               f"<p>{html.escape(fix_hint(e))}</p><p><a href='/'>Back to the wizard</a></p>"
                               f"</section></main>")
            except Exception:  # noqa: BLE001
                pass

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        if u.path == "/finish":
            return self.send(200, page_done())
        if u.path == "/acceptance":
            pdf = Path(load_state()["values"].get("acceptance_pdf", ""))
            if pdf.is_file():
                return self.send(200, pdf.read_bytes(), "application/pdf",
                                 [("Content-Disposition", f'inline; filename="{pdf.name}"')])
            return self.send(404, "No acceptance report yet - finish step 14")
        if u.path == "/logo":
            lg = APPSET.load().get("logo")
            if lg and Path(lg).exists():
                return self.send(200, Path(lg).read_bytes(), "image/png" if lg.endswith(".png") else "image/jpeg")
            return self.send(404, "no logo")
        if u.path == "/reset":
            st = load_state()
            st["stages"] = {}          # entries typed in (hosts, choices) are kept; passwords stay in the store
            save_state(st)
            log("setup restarted from stage 0 (start over)")
            self.send_response(303)
            self.send_header("Location", "/?s=0")
            self.end_headers()
            return
        if u.path == "/buildprog":
            import json as _json
            return self.send(200, _json.dumps(build_overall()), "application/json")
        if u.path == "/mbhealth":
            import json as _json
            return self.send(200, _json.dumps(metabase_health()), "application/json")
        if u.path == "/bundle":
            return self.send(200, support_bundle(), "application/zip",
                             [("Content-Disposition", f'attachment; filename="setup_support_{dt.date.today()}.zip"')])
        return self.send(200, page(q.get("s"), q.get("done")))

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/mbreset":
            n = int(self.headers.get("Content-Length") or 0)
            f = read_form(self.headers.get("Content-Type", ""), self.rfile.read(n))
            back = "finish" if open_stage(load_state()) is None else "8"
            if not RESET_JOB.get("running"):
                start_reset(f.get("email", "").strip(), f.get("password", ""), back)
            self.send_response(303)
            self.send_header("Location", "/finish" if back == "finish" else "/?s=8")
            self.end_headers()
            return
        q = dict(urllib.parse.parse_qsl(u.query))
        n = int(self.headers.get("Content-Length") or 0)
        form = read_form(self.headers.get("Content-Type", ""), self.rfile.read(n))
        sid = q.get("s", "0")
        st = load_state()
        cur = open_stage(st)
        if cur is not None and int(sid) > int(cur):
            return self.send(409, page(sid))
        run_stage(sid, form)
        st = load_state()
        go = ("/finish" if sid == "13" and passed(st, sid) else
              f"/?s={int(sid) + 1}&done={sid}" if passed(st, sid) else f"/?s={sid}")
        self.send_response(303)                 # passed: straight on to the next stage; otherwise stay and show why
        self.send_header("Location", go)
        self.end_headers()


def read_form(ctype, body):
    """Form fields as a dict; an uploaded file becomes (file name, bytes)."""
    if not ctype.startswith("multipart/form-data"):
        return dict(urllib.parse.parse_qsl(body.decode()))
    from email.parser import BytesParser
    from email.policy import HTTP
    msg = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
    out = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        fname = part.get_filename()
        data = part.get_payload(decode=True) or b""
        out[name] = (fname, data) if fname is not None else data.decode("utf-8", "replace")
    return out


def fix_hint(e):
    if isinstance(e, PermissionError):
        return ("Windows refused access. Close this window and start the setup wizard again from the desktop or Start "
                "menu icon; answer Yes when Windows asks for administrator rights.")
    return "Download a support bundle from the wizard page and send it to support."


URL_FILE = BASE / "logs" / "setup_wizard_url.txt"


def ensure_admin():
    """The settings folder is for Administrators only: restart elevated (Windows asks Yes / No) when needed.
    The browser is then opened by this first, normal window (a browser started from an elevated program is often
    blocked by Windows), using the address the elevated wizard writes to logs\\setup_wizard_url.txt."""
    if not WIN or is_admin():
        return
    import ctypes
    started = time.time()
    params = " ".join(f'"{a}"' for a in [str(Path(__file__).resolve()), *sys.argv[1:], "--elevated",
                                          "--launcher", str(os.getpid())])
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, str(HERE), 1)
    if rc <= 32:
        print("The setup wizard needs administrator rights: right-click its icon > Run as administrator.")
        input("Press Enter to close.")
        sys.exit(1)
    print("Starting the setup wizard (administrator window)...")
    for _ in range(60):
        time.sleep(0.5)
        try:
            if URL_FILE.stat().st_mtime >= started - 1:
                url = URL_FILE.read_text().strip()
                if "--no-browser" not in sys.argv:
                    webbrowser.open(url)
                print(f"Opened {url} - this window closes by itself.")
                time.sleep(2)
                sys.exit(0)
        except OSError:
            pass
    print("The wizard did not report its address. Look at the other (administrator) window for errors,\n"
          "or open http://127.0.0.1:8099/ in your browser.")
    input("Press Enter to close.")
    sys.exit(1)


def stop_old_wizards(launcher=0):
    """A wizard left running (maybe an older version) would keep port 8099: stop it so this one serves.
    Never stops this wizard or the small window that started it (it is waiting to open the browser)."""
    if not WIN:
        return
    me = os.getpid()
    keep = {me, os.getppid(), int(launcher or 0)}
    ps = ("Get-CimInstance Win32_Process -Filter \"Name LIKE 'python%'\" | Where-Object { $_.CommandLine -like "
          f"'*setup_wizard.py*' -and @({','.join(map(str, keep))}) -notcontains $_.ProcessId -and "
          "$_.CommandLine -notlike '*--check*' } | "
          "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=30)
    except Exception:  # noqa: BLE001
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", help="run one stage's check in the console")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--elevated", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--launcher", type=int, default=0, help=argparse.SUPPRESS)
    a = ap.parse_args()
    ensure_admin()
    if a.check is not None:
        r = run_stage(a.check, {})
        for lv, m in r["results"]:
            print(f"[{lv:5}] {m}")
        sys.exit(0 if r["status"] != RED else 1)
    stop_old_wizards(a.launcher)
    time.sleep(0.5)
    srv = None
    for port in range(PORT, PORT + 10):    # 8099, or the next free port if something else holds it
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), H)   # this server only: never reachable from the network
            break
        except OSError:
            continue
    if srv is None:
        raise SystemExit("Ports 8099-8108 are all in use - restart the server and try again")
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    URL_FILE.parent.mkdir(parents=True, exist_ok=True)
    URL_FILE.write_text(url)
    log(f"wizard started: {url} (version {__import__('version').VERSION})")
    print(f"{APPSET.product_name()} setup wizard is running at {url}")
    print("Keep this window open while you use the wizard; close it when setup is finished.")
    if not a.no_browser and not a.elevated:
        webbrowser.open(url)
    srv.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001 - never vanish: show the error and keep the window open
        import traceback
        tb = traceback.format_exc()
        try:
            log("wizard crashed at start:\n" + tb)
        except Exception:  # noqa: BLE001
            pass
        print("\nThe setup wizard could not start:\n")
        print(tb)
        print(f"The same text is in {LOG}. Send it, or a photo of this window, to support.")
        try:
            input("Press Enter to close.")
        except Exception:  # noqa: BLE001
            pass
        sys.exit(1)
