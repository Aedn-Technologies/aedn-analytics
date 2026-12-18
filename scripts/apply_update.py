"""Apply an update in one go: pause the 15-minute refresh, rebuild, resume.

  1. pauses the scheduled task "OPERA Analytics - ETL" and waits for a running refresh to finish
  1b. backs up both databases (warehouse + Metabase) and test-restores them; stops if that fails
      (python apply_update.py --no-backup skips it)
  2. extract_rates.py    (rate codes and prices from OPERA, 8.x) and build_forecast.py (warehouse SQL and views)
  2b. extract_guest_history.py (reservation records with cancellation reasons, 8.x)
  3. extract_key_events.py (room keys from OPERA's activity log)
  4. build_reports.py    (Reports menu and print page in Metabase; uses MB_API_KEY from .env)
  5. extract_group_recon.py (group reconciliation figures)
  6. build_dashboard.py (Executive dashboard; uses MB_API_KEY)
  7. turns the refresh back on - always, even if a step failed

Needs to run as administrator (the Control Panel started with "Run as administrator", or an admin PowerShell).
    python apply_update.py
    python apply_update.py --changed     # v9.2.1: only the steps the changed files need (see plan_changed)
"""
import os
import subprocess
import sys
import time
from pathlib import Path

TASK = "OPERA Analytics - ETL"
HERE = Path(__file__).resolve().parent
LABELS = {"extract_rates.py": "Copying rate codes and prices from OPERA (extract_rates.py)",
          "build_forecast.py": "Rebuilding the warehouse (build_forecast.py)",
          "extract_guest_history.py": "Copying reservation records incl. cancellation reasons from OPERA (extract_guest_history.py)",
          "extract_key_events.py": "Copying room keys from OPERA (extract_key_events.py)",
          "extract_group_recon.py": "Reading group reconciliation figures from OPERA (extract_group_recon.py)",
          "build_reports.py": "Rebuilding the Reports menu (build_reports.py)",
          "build_dashboard.py": "Rebuilding the dashboard (build_dashboard.py)"}
STEPS = [["extract_rates.py"], ["build_forecast.py"], ["extract_guest_history.py"], ["extract_key_events.py"], ["extract_group_recon.py", "--force"],
         ["build_reports.py"], ["build_dashboard.py"]]
# v9: with several properties the reports and the dashboard are built once per property and once for all
PER_BUILD = {"build_reports.py", "build_dashboard.py"}
PER_PROPERTY = {"extract_rates.py", "extract_guest_history.py", "extract_key_events.py", "extract_group_recon.py"}
TOTAL = len(STEPS) + 2
OPTIONAL = {"extract_rates.py", "extract_guest_history.py"}   # a failure here must not stop the rebuild


def schtasks(*args):
    return subprocess.run(["schtasks", *args], capture_output=True, text=True)


def task_status():
    r = schtasks("/query", "/tn", TASK, "/fo", "csv", "/nh")
    if r.returncode != 0:
        return None
    parts = [x.strip('"') for x in r.stdout.strip().splitlines()[-1].split('","')]
    return parts[-1].strip('"') if parts else None


# ---------------------------------------------------------------- v9.2.1: update only what changed
BASE = HERE.parent
STATE = BASE / "config" / "update_state.json"
# a change in one of these can affect every step: always the full update
CORE = {"scripts/common.py", "scripts/settings.py", "scripts/secrets_store.py", "scripts/apply_update.py"}
# step -> the files whose change needs it ("sql/" = any warehouse SQL file)
NEEDS = {
    "extract_rates.py": {"scripts/extract_rates.py"},
    "build_forecast.py": {"sql/", "config/property/", "scripts/build_forecast.py"},
    "extract_guest_history.py": {"scripts/extract_guest_history.py"},
    "extract_key_events.py": {"scripts/extract_key_events.py"},
    "extract_group_recon.py": {"scripts/extract_group_recon.py", "scripts/recon.py"},
    "build_reports.py": {"sql/", "scripts/build_reports.py", "scripts/live_reports.py", "scripts/print_report.py",
                         "scripts/recon.py", "scripts/currency.py", "scripts/version.py"},
    "build_dashboard.py": {"sql/", "scripts/build_dashboard.py", "scripts/version.py"},
}


def fingerprints():
    """sha256 of every program and warehouse SQL file, incl. the property's own config/property/*.sql (not settings, not data)."""
    import hashlib
    out = {}
    for pat in ("scripts/*.py", "scripts/*.pyw", "scripts/*.ps1", "sql/*.sql", "config/property/*.sql"):
        for p in sorted(BASE.glob(pat)):
            out[p.relative_to(BASE).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def save_state():
    import json
    try:
        STATE.write_text(json.dumps({"version": __import__("version").VERSION, "at": time.strftime("%Y-%m-%d %H:%M"),
                                     "files": fingerprints()}, indent=0))
    except OSError as e:
        print(f"  (note) could not record this update ({e}) - the next 'only what changed' update runs in full.")


def plan_changed():
    """(steps, changed files, reason). steps None = run the full update."""
    import json
    try:
        old = json.loads(STATE.read_text())["files"]
    except (OSError, ValueError, KeyError):
        return None, [], "no record of the last update on this server yet - running the full update once"
    now = fingerprints()
    changed = sorted(k for k in set(old) | set(now) if old.get(k) != now.get(k))
    if CORE & set(changed):
        return None, changed, "a core file changed (" + ", ".join(sorted(CORE & set(changed))) + ") - running the full update"
    def hit(rules):
        return any(c in rules or any(c.startswith(d) and d in rules for d in ("sql/", "config/property/"))
                   for c in changed)
    steps = [st for st in STEPS if hit(NEEDS.get(st[0], set()))]
    return steps, changed, None



def main():
    sys.stdout.reconfigure(line_buffering=True)
    global STEPS, TOTAL
    if "--changed" in sys.argv:
        steps, changed, reason = plan_changed()
        print(f"Files changed since the last update: {len(changed)}" + (" - " + ", ".join(changed[:12]) +
              (" ..." if len(changed) > 12 else "") if changed else ""))
        if steps is None:
            print(f"Full update: {reason}.")
        elif not steps:
            print("Nothing needs rebuilding: the changed files are used as they are from the next run.")
            restart_portal()
            save_state()
            print("Update applied.")
            return
        else:
            print("Running only: " + ", ".join(st[0] for st in steps))
            STEPS = steps
            TOTAL = len(STEPS) + 2
            if not any(st[0] == "build_forecast.py" for st in STEPS) and "--no-backup" not in sys.argv:
                sys.argv.append("--no-backup")      # the warehouse is not changed: no safety backup needed
                print("The warehouse is not changed by these steps - no safety backup needed.")
    status = task_status()
    paused = False
    if status is None:
        print(f"Scheduled task '{TASK}' not found - continuing without pausing it.")
    else:
        print(f"[step 1/{TOTAL}] Pausing the 15-minute refresh")
        r = schtasks("/change", "/tn", TASK, "/disable")
        if r.returncode != 0:
            raise SystemExit("Could not pause the refresh task - run as administrator.\n" + (r.stderr or r.stdout).strip())
        paused = True
        print("Refresh paused.")
        waited = 0
        while task_status() == "Running" and waited < 1800:
            if waited % 60 == 0:
                print("  waiting for the refresh that is running to finish ...", flush=True)
            time.sleep(10)
            waited += 10
    if "--no-backup" not in sys.argv:      # v9.0.x safety net: a restorable copy of both databases first
        print(f"\n[safety] Backing up both databases and test-restoring them before the update  ({time.strftime('%H:%M:%S')})",
              flush=True)
        r = subprocess.run([sys.executable, str(HERE / "backup.py"), "--test-restore", "--tag", "pre-update"],
                           cwd=HERE, capture_output=True, text=True)
        if r.returncode != 0:
            if paused:
                schtasks("/change", "/tn", TASK, "/enable")
            raise SystemExit("Stopped before changing anything: the safety backup failed - "
                             + ((r.stderr or r.stdout).strip().splitlines() or ["no output"])[-1][:400]
                             + "\nFix the backup (setup step 12), or run  python apply_update.py --no-backup  to update "
                               "without one.")
        print("  " + ((r.stdout or "").strip().splitlines() or ["backup done"])[-1])
    try:   # upgrade from 8.x: objects the older version made as postgres belong to the loader account (as in a new install)
        import common
        import schema_catchup
        import psycopg
        sup = common.setting("PG_SUPERUSER_PASSWORD")
        if sup:
            with psycopg.connect(host=os.getenv("PG_HOST", "localhost"), port=os.getenv("PG_PORT", "5432"),
                                 dbname=os.getenv("PG_DATABASE", "opera_analytics"), user="postgres", password=sup,
                                 autocommit=True) as c:
                n = schema_catchup.owner_fix(c, os.getenv("PG_USER", "opera_etl"))
                if n:
                    print(f"  {n} warehouse objects made by an older version now belong to the loader account")
    except Exception as e:  # noqa: BLE001 - never stops the update: the SQL steps below say so if it matters
        print(f"  (note) warehouse ownership not checked: {str(e).splitlines()[0][:200]}")
    try:                                   # 8.x print sets: one merged PDF (without it the portal sends a .zip)
        import pypdf  # noqa: F401
    except ImportError:
        print("Installing pypdf for print sets (optional) ...")
        if subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "pypdf"]).returncode != 0:
            print("  (note) pypdf could not be installed - print sets will download as a .zip of PDFs instead.")
    failed = None
    try:
        import settings as APPSET
        for i, step in enumerate(STEPS, start=2):
            print(f"\n[step {i}/{TOTAL}] {LABELS[step[0]]}  ({time.strftime('%H:%M:%S')})", flush=True)
            if step[0] in PER_BUILD:
                runs = [("OPERA_BUILD_PROPERTY", t) for t in APPSET.build_targets()]
            elif step[0] in PER_PROPERTY:
                runs = [("OPERA_RESORT_RUN", c) for c in APPSET.codes()]
            else:
                runs = [(None, None)]
            for key, val in runs:
                env = dict(os.environ, PYTHONUNBUFFERED="1")
                if key and val:
                    env[key] = val
                    if len(runs) > 1:
                        print(f"  - {val}", flush=True)
                if subprocess.run([sys.executable, str(HERE / step[0]), *step[1:]], cwd=HERE, env=env).returncode != 0:
                    if step[0] in OPTIONAL:
                        print(f"  (note) {step[0]} failed - carrying on; it runs again with the nightly refresh.")
                        continue
                    failed = step[0] + (f" ({val})" if val else "")
                    break
            if failed:
                break
    finally:
        if paused:
            print(f"\n[step {TOTAL}/{TOTAL}] Turning the refresh back on")
            r = schtasks("/change", "/tn", TASK, "/enable")
            print("\nRefresh turned back on." if r.returncode == 0 else
                  f"\nCOULD NOT turn the refresh back on - run:  schtasks /change /tn \"{TASK}\" /enable")
    if failed:
        raise SystemExit(f"Stopped: {failed} failed (see above). Nothing after it was run.")
    restart_portal()
    save_state()
    print("Update applied.")


def restart_portal():
    """v9.2: the Print portal keeps its code and report list in memory - restart it so new and changed reports show."""
    if os.name != "nt":
        return
    ps = HERE / "portal_service.ps1"
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps), "Restart"],
                       capture_output=True, text=True)
    print("\nPrint portal restarted (new reports and tabs are live)." if r.returncode == 0 else
          "\n(note) The Print portal could not be restarted - use Control Panel > Restart the Print portal.")


if __name__ == "__main__":
    main()
