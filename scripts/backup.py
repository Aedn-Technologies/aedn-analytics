"""Aedn Analytics - nightly backup of the analytics database and settings.

    python backup.py                 -> pg_dump (custom format) + config copy (no passwords), keeps BACKUP_COPIES
    python backup.py --test-restore  -> also restores both dumps into scratch databases, compares row counts,
                                        then drops the scratch databases (the setup wizard runs this once)
    python backup.py --test-restore --tag pre-upgrade [--as-admin] [--dest D:\\Backups]
                                     -> safety copy before an upgrade or update: kept apart from the nightly copies
                                        (never rotated away); used by the setup wizard (step 4) and apply_update.py

The warehouse (opera_analytics) and Metabase's own database (metabase_app_db: dashboards, users) are backed up;
OPERA itself is never touched and can always reload the data.
The password store (config\\secrets.dat / secrets.json) is not copied; after a restore on a new server the
setup wizard asks for the passwords again. Exit code 1 = failed (the scheduled task's alert picks it up).
"""
import argparse
import datetime as dt
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common          # noqa: E402
import settings as APPSET   # noqa: E402

BASE = APPSET.BASE_DIR
TABLES_CHECKED = ["staging.opera_reservations", "staging.opera_reservation_stat_daily", "hotel.properties"]
MB_TABLES = ["core_user", "report_card", "report_dashboard"]


def tool(name):
    p = shutil.which(name)
    if p:
        return p
    if os.name == "nt":
        found = sorted(Path(r"C:\Program Files\PostgreSQL").glob(f"*/bin/{name}.exe"))
        if found:
            return str(found[-1])
    raise SystemExit(f"{name} not found - install the PostgreSQL client tools")


def pg_env(user=None, password=None):
    return dict(os.environ, PGHOST=os.getenv("PG_HOST", "localhost"), PGPORT=os.getenv("PG_PORT", "5432"),
                PGUSER=user or os.getenv("PG_USER", "opera_etl"),
                PGPASSWORD=password or common.setting("PG_PASSWORD") or "")


def counts(dbname, env, tables=None):
    out = {}
    for t in tables or TABLES_CHECKED:
        r = subprocess.run([tool("psql"), "-d", dbname, "-tAc", f"SELECT count(*) FROM {t}"], env=env,
                           capture_output=True, text=True)
        out[t] = r.stdout.strip() if r.returncode == 0 else "missing"
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test-restore", action="store_true")
    ap.add_argument("--tag", default="", help="e.g. pre-upgrade: a safety copy kept apart from the nightly ones")
    ap.add_argument("--as-admin", action="store_true",
                    help="dump as the PostgreSQL administrator (postgres) - the setup wizard's safety copy before an "
                         "upgrade, when the program's own account password may not match yet")
    ap.add_argument("--dest", default="", help="folder (default BACKUP_DIR; with --tag: BACKUP_DIR or <install>\\backups)")
    a = ap.parse_args()
    tag = "".join(ch for ch in a.tag if ch.isalnum() or ch in "-_")
    dest = Path(a.dest or os.getenv("BACKUP_DIR") or (str(BASE / "backups") if tag else ""))
    if not str(dest) or str(dest) == ".":
        raise SystemExit("BACKUP_DIR is not set - run the setup wizard, stage Backup")
    if tag:
        dest = dest / tag
    dest.mkdir(parents=True, exist_ok=True)
    keep = int(os.getenv("BACKUP_COPIES", "14")) if not tag else 3
    db = os.getenv("PG_DATABASE", "opera_analytics")
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M")
    dump = dest / f"opera_analytics_{stamp}.dump"
    sup = common.setting("PG_SUPERUSER_PASSWORD")
    # as the PostgreSQL administrator whenever its password is stored (the wizard keeps it): it can read every object,
    # also ones an older version made under another account; otherwise as the program's own account
    env = pg_env("postgres", sup) if sup else pg_env()
    r = subprocess.run([tool("pg_dump"), "-Fc", "-Z", "6", "-d", db, "-f", dump], env=env, capture_output=True, text=True)
    if r.returncode != 0:
        dump.unlink(missing_ok=True)
        raise SystemExit(f"pg_dump failed: {r.stderr.strip()[-400:]}")
    mbpw = common.setting("METABASE_APP_DB_PASSWORD")    # Metabase's dashboards, users and settings
    mbdump = dest / f"metabase_app_db_{stamp}.dump"
    mbenv = pg_env("metabase_app", mbpw) if mbpw else (pg_env("postgres", sup) if sup else None)
    if mbenv:
        r = subprocess.run([tool("pg_dump"), "-Fc", "-Z", "6", "-d", "metabase_app_db", "-f", mbdump],
                           env=mbenv, capture_output=True, text=True)
        if r.returncode != 0:
            mbdump.unlink(missing_ok=True)
            raise SystemExit(f"pg_dump of metabase_app_db failed: {r.stderr.strip()[-400:]}")
    cfg = dest / f"opera_analytics_config_{stamp}.zip"
    with zipfile.ZipFile(cfg, "w", zipfile.ZIP_DEFLATED) as z:
        for f in (BASE / "config").glob("*"):
            if f.is_file() and f.name not in ("secrets.json", "secrets.dat") and not f.name.endswith(".tmp"):
                if f.name == ".env":
                    lines = [ln.split("=")[0] + "=(set again after restore)"
                             if any(w in ln.upper() for w in ("PASSWORD", "KEY", "SECRET")) else ln
                             for ln in f.read_text(encoding="utf-8").splitlines()]
                    z.writestr(".env", "\n".join(lines) + "\n")
                else:
                    z.write(f, f.name)
        for f in (BASE / "branding").glob("logo.*"):
            z.write(f, "branding/" + f.name)
    for pattern in ("opera_analytics_2*.dump", "metabase_app_db_2*.dump", "opera_analytics_config_*.zip"):
        old = sorted(dest.glob(pattern))[:-keep]
        for f in old:
            f.unlink()
    size = dump.stat().st_size / 2 ** 20
    msg = (f"Backup {dump.name} ({size:.0f} MB)" + (f", {mbdump.name}" if mbdump.exists() else
           " (Metabase database not backed up: no password for it in the store)") +
           f" and settings saved in {dest}; {keep} copies kept")
    if a.test_restore:
        senv = pg_env("postgres", sup) if sup else env
        scratch = "opera_restore_test"
        subprocess.run([tool("dropdb"), "--if-exists", scratch], env=senv, capture_output=True)
        r = subprocess.run([tool("createdb"), "-O", env["PGUSER"], scratch], env=senv, capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit(f"Test restore: cannot create the scratch database: {r.stderr.strip()[-300:]}")
        try:
            r = subprocess.run([tool("pg_restore"), "--no-owner", "-d", scratch, dump], env=senv,
                               capture_output=True, text=True)
            a1, a2 = counts(db, env), counts(scratch, senv)
            if a1 != a2:
                raise SystemExit(f"Test restore differs: live {a1} restored {a2}")
            msg += " · test restore OK (" + ", ".join(f"{t.split('.')[-1]} {n}" for t, n in a2.items()) + ")"
        finally:
            subprocess.run([tool("dropdb"), "--if-exists", scratch], env=senv, capture_output=True)
        if mbdump.exists() and sup:          # Metabase's database too: dashboards and users must come back
            scratch = "metabase_restore_test"
            subprocess.run([tool("dropdb"), "--if-exists", scratch], env=senv, capture_output=True)
            r = subprocess.run([tool("createdb"), scratch], env=senv, capture_output=True, text=True)
            if r.returncode != 0:
                raise SystemExit(f"Test restore (Metabase): cannot create the scratch database: {r.stderr.strip()[-300:]}")
            try:
                subprocess.run([tool("pg_restore"), "--no-owner", "-d", scratch, mbdump], env=senv,
                               capture_output=True, text=True)
                b1 = counts("metabase_app_db", mbenv, MB_TABLES)
                b2 = counts(scratch, senv, MB_TABLES)
                if b1 != b2:
                    raise SystemExit(f"Test restore of Metabase differs: live {b1} restored {b2}")
                msg += " · Metabase restore OK (users " + b2["core_user"] + ", reports " + b2["report_card"] + ")"
            finally:
                subprocess.run([tool("dropdb"), "--if-exists", scratch], env=senv, capture_output=True)
    print(msg)


if __name__ == "__main__":
    main()
