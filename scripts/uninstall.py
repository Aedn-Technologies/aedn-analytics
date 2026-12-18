"""Aedn Analytics - remove everything the installer and the setup wizard added (run by the uninstaller).

    python uninstall.py --keep-data      services, tasks, firewall rules, certificate, Metabase folder, HTTPS server
    python uninstall.py --remove-data    the same, then a final backup (if a backup folder is set) and the analytics
                                         databases, their accounts, settings, logs and reports
    python uninstall.py --list           show what would be removed, change nothing

Never touches OPERA. Backups in the backup folder are always kept. Runtimes (PostgreSQL, Python, Java) are removed
separately by uninstall_runtimes.ps1, only when chosen in the uninstaller. A removal log is written to
%TEMP%\\OperaAnalytics_uninstall_<date>.log.
"""
import argparse
import datetime as dt
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = Path(os.getenv("OPERA_BASE", r"C:\OperaAnalytics"))
MB_DIR = Path(os.getenv("METABASE_DIR", r"C:\Metabase"))
LOG = Path(tempfile.gettempdir()) / f"OperaAnalytics_uninstall_{dt.datetime.now():%Y%m%d_%H%M}.log"
TASKS = ["OPERA Analytics - ETL", "OPERA Analytics - Backup", "OPERA Analytics - HTTPS", "OPERA Analytics - Executive report",
         "OPERA Analytics Print Portal", "OPERA Analytics Metabase"]
FIREWALL = ["OPERA Analytics HTTPS 443", "OPERA Analytics HTTPS 8443", "OPERA Analytics Print Portal (TCP 8095)"]


def say(msg):
    print(msg)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{dt.datetime.now():%H:%M:%S}  {msg}\n")


def run(cmd, timeout=120):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, (r.stdout + r.stderr).strip()
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def plan(remove_data):
    items = [f"Scheduled task: {t}" for t in TASKS]
    items += ["Running Metabase, Print portal and HTTPS server processes (stopped)"]
    items += [f"Firewall rule: {r}" for r in FIREWALL]
    items += ["Certificate 'OPERA Analytics' in the Trusted Root store of this server",
              f"{MB_DIR} (Metabase program, start file, Oracle driver, log)",
              f"{BASE}\\scripts\\__pycache__ and other files created after installation"]
    if remove_data:
        items += ["A final backup first (when a backup folder is set)",
                  "PostgreSQL databases opera_analytics and metabase_app_db; accounts opera_etl, metabase_user, metabase_app",
                  f"{BASE}\\config (settings, encrypted passwords), logs, reports, exports, branding (logo)"]
    else:
        items += ["KEPT: databases, settings and passwords, logs, reports - a new install picks them up again"]
    items += ["KEPT always: backups in the backup folder; OPERA is never touched"]
    return items


def stop_and_remove_tasks():
    for t in TASKS:
        run(["schtasks", "/end", "/tn", t])
        ok, _ = run(["schtasks", "/delete", "/f", "/tn", t])
        say(f"{'removed' if ok else 'not found'}: scheduled task {t}")
    for image, match in (("caddy.exe", None), ("java.exe", "metabase.jar"), ("javaw.exe", "metabase.jar"),
                         ("python.exe", "portal.py"), ("pythonw.exe", "portal.py")):
        ps = (f"Get-CimInstance Win32_Process -Filter \"Name = '{image}'\" | "
              + (f"Where-Object {{ $_.CommandLine -like '*{match}*' }} | " if match else "")
              + "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
        run(["powershell", "-NoProfile", "-Command", ps])
    say("stopped: Metabase, Print portal and HTTPS server processes")


def remove_firewall_and_certificate():
    for r in FIREWALL:
        ok, _ = run(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={r}"])
        say(f"{'removed' if ok else 'not found'}: firewall rule {r}")
    thumb_file = BASE / "config" / "trust" / "thumbprint.txt"
    if thumb_file.exists():
        thumb = thumb_file.read_text().strip()
        ok, _ = run(["powershell", "-NoProfile", "-Command",
                     f"Remove-Item -Path Cert:\\LocalMachine\\Root\\{thumb} -ErrorAction Stop"])
        say(f"{'removed' if ok else 'not found'}: certificate {thumb[:12]}... from Trusted Root")
    else:
        say("not found: no HTTPS certificate was installed")
    say("note: staff PCs that ran 'Trust this server.cmd' keep the certificate; it is harmless once the server is gone")


def remove_metabase_folder():
    if MB_DIR.exists():
        shutil.rmtree(MB_DIR, ignore_errors=True)
        say(f"removed: {MB_DIR}" if not MB_DIR.exists() else f"partly removed: {MB_DIR} (files in use - delete after a restart)")


def remove_generated_files():
    for d in BASE.rglob("__pycache__"):
        shutil.rmtree(d, ignore_errors=True)
    for f in (BASE / "config").glob("*.tmp") if (BASE / "config").exists() else []:
        f.unlink(missing_ok=True)
    say("removed: cached program files")


def remove_data():
    sys.path.insert(0, str(HERE))
    try:
        import common
        sup = common.setting("PG_SUPERUSER_PASSWORD")
    except Exception:  # noqa: BLE001
        common, sup = None, None
    if os.getenv("BACKUP_DIR") or (BASE / "config" / ".env").exists():
        ok, out = run([sys.executable, str(HERE / "backup.py")], timeout=3600)
        say(("final backup: " + out.splitlines()[-1]) if ok else "final backup skipped (no backup folder set or it failed)")
    psql = shutil.which("psql") or next((str(p) for p in sorted(Path(r"C:\Program Files\PostgreSQL").glob("*/bin/psql.exe"))), None)
    if psql and sup:
        env = dict(os.environ, PGPASSWORD=sup, PGHOST=os.getenv("PG_HOST", "localhost"), PGPORT=os.getenv("PG_PORT", "5432"))
        for sql in ("DROP DATABASE IF EXISTS opera_analytics WITH (FORCE)", "DROP DATABASE IF EXISTS metabase_app_db WITH (FORCE)",
                    "DROP ROLE IF EXISTS metabase_user", "DROP ROLE IF EXISTS opera_etl", "DROP ROLE IF EXISTS metabase_app"):
            r = subprocess.run([psql, "-U", "postgres", "-d", "postgres", "-c", sql], env=env, capture_output=True, text=True)
            say(("done: " if r.returncode == 0 else "failed: ") + sql + ("" if r.returncode == 0 else f" ({r.stderr.strip()[:150]})"))
    else:
        say("skipped: databases not dropped (PostgreSQL or its administrator password not available) - "
            "drop opera_analytics and metabase_app_db in pgAdmin if wanted, or remove PostgreSQL itself")
    for sub in ("config", "logs", "reports", "exports", "branding"):
        shutil.rmtree(BASE / sub, ignore_errors=True)
        say(f"removed: {BASE / sub}")


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--keep-data", action="store_true")
    g.add_argument("--remove-data", action="store_true")
    g.add_argument("--list", action="store_true")
    a = ap.parse_args()
    if a.list:
        print("\n".join(plan(True)))
        return
    say(f"Aedn Analytics uninstall - {'removing' if a.remove_data else 'keeping'} the data")
    stop_and_remove_tasks()
    remove_firewall_and_certificate()
    remove_metabase_folder()
    if a.remove_data:
        remove_data()
    remove_generated_files()
    say(f"finished - log: {LOG}")


if __name__ == "__main__":
    main()
