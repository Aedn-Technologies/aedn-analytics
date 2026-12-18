"""Keeps the analytics server tidy: removes old room-key history and old log files, and archives the Print
portal audit log by year. Runs every day from run_etl.py (after the 06:00 load); can also be run by hand or
from the Control Panel ("Clear old history and logs...").

Settings (hotel.forecast_settings; change with:  python settings.py key_log_keep_days 365):
    key_log_keep_days  395   room key events kept (days, by the day they were copied from OPERA)
    log_keep_days       90   daily log files (logs\\*.log) kept
Old Metabase logs (C:\\Metabase\\metabase_<date>.log, made when Metabase restarts) follow log_keep_days.
The portal audit log (who printed what) is never deleted: rows from earlier years move to
logs\\portal_audit_<year>.csv, so the current file stays small.

    python housekeeping.py                     # use the settings
    python housekeeping.py --dry-run           # only count what would be removed
    python housekeeping.py --key-days 180 --log-days 30
"""
import argparse
import csv
import os
import time
from datetime import datetime
from pathlib import Path

from common import LOG_DIR, ensure_audit_table, finish_run, get_logger, pg_connect, start_run

log = get_logger("housekeeping")
DEFAULTS = {"key_log_keep_days": ("395", "Room key events kept in Analytics (days); older ones are removed daily"),
            "log_keep_days": ("90", "Daily log files kept in C:\\OperaAnalytics\\logs (days)")}
KEY_TABLE = "staging.opera_key_events"


def setting(cur, name):
    cur.execute("INSERT INTO hotel.forecast_settings (setting, value, note) VALUES (%s, %s, %s) "
                "ON CONFLICT (setting) DO NOTHING", (name, *DEFAULTS[name]))
    cur.execute("SELECT value FROM hotel.forecast_settings WHERE setting = %s", (name,))
    return int(cur.fetchone()[0])


def purge_keys(cur, days, dry):
    cur.execute("SELECT to_regclass(%s)", (KEY_TABLE,))
    if cur.fetchone()[0] is None:
        return 0
    if dry:
        cur.execute(f"SELECT COUNT(*) FROM {KEY_TABLE} WHERE COALESCE(event_at, first_seen) < now() - make_interval(days => %s)", (days,))
        return cur.fetchone()[0]
    cur.execute(f"DELETE FROM {KEY_TABLE} WHERE COALESCE(event_at, first_seen) < now() - make_interval(days => %s)", (days,))
    return cur.rowcount


def purge_logs(days, dry):
    cutoff = time.time() - days * 86400
    n, size = 0, 0
    for f in LOG_DIR.glob("*.log"):
        try:
            st = f.stat()
            if st.st_mtime < cutoff:
                n, size = n + 1, size + st.st_size
                if not dry:
                    f.unlink()
        except OSError:
            pass
    return n, size


def purge_metabase_logs(days, dry):
    """Old Metabase logs (metabase_<date>.log, made at each restart) and a warning when the live log is large."""
    mdir = Path(os.getenv("METABASE_DIR", r"C:\Metabase"))
    cutoff = time.time() - days * 86400
    n = 0
    for f in mdir.glob("metabase_*.log"):
        try:
            if f.stat().st_mtime < cutoff:
                n += 1
                if not dry:
                    f.unlink()
        except OSError:
            pass
    live = mdir / "metabase.log"
    big = live.exists() and live.stat().st_size > 500 * 1048576
    return n, (f" Note: {live} is {live.stat().st_size / 1048576:.0f} MB - restart Metabase (Control Panel) to start a "
               "fresh log." if big else "")


def archive_audit(dry):
    """Move portal audit rows from earlier years to portal_audit_<year>.csv."""
    f = LOG_DIR / "portal_audit.csv"
    if not f.exists():
        return 0
    year = str(datetime.now().year)
    with f.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        return 0
    head, body = rows[0], rows[1:]
    old = [r for r in body if r and not r[0].startswith(year)]
    if not old or dry:
        return len(old)
    by_year = {}
    for r in old:
        by_year.setdefault(r[0][:4], []).append(r)
    for y, rs in by_year.items():
        dest = LOG_DIR / f"portal_audit_{y}.csv"
        new = not dest.exists()
        with dest.open("a", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(head)
            w.writerows(rs)
    tmp = f.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(head)
        w.writerows(r for r in body if r and r[0].startswith(year))
    os.replace(tmp, f)
    return len(old)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key-days", type=int, help="override key_log_keep_days for this run")
    ap.add_argument("--log-days", type=int, help="override log_keep_days for this run")
    ap.add_argument("--dry-run", action="store_true", help="only count, remove nothing")
    a = ap.parse_args()
    with pg_connect() as pg:
        ensure_audit_table(pg)
        with pg.cursor() as cur:
            key_days = a.key_days if a.key_days is not None else setting(cur, "key_log_keep_days")
            log_days = a.log_days if a.log_days is not None else setting(cur, "log_keep_days")
        pg.commit()
        key_days, log_days = max(key_days, 1), max(log_days, 7)       # never wipe today's work
        run_id = None if a.dry_run else start_run(pg, "housekeeping")
        try:
            with pg.cursor() as cur:
                keys = purge_keys(cur, key_days, a.dry_run)
            pg.commit()
            logs, size = purge_logs(log_days, a.dry_run)
            mb_logs, mb_note = purge_metabase_logs(log_days, a.dry_run)
            audit = archive_audit(a.dry_run)
            verb = "would remove" if a.dry_run else "removed"
            msg = (f"{verb}: {keys} room key events older than {key_days} days, {logs} log files older than {log_days} "
                   f"days ({size / 1048576:.1f} MB), {mb_logs} old Metabase logs; {audit} portal audit rows from "
                   f"earlier years {'to archive' if a.dry_run else 'archived'}.{mb_note}")
            print(msg)
            log.info(msg)
            if run_id:
                finish_run(pg, run_id, "success", keys + logs, msg)
        except BaseException as e:
            pg.rollback()
            if run_id:
                finish_run(pg, run_id, "failed", None, repr(e))
            raise


if __name__ == "__main__":
    main()
