"""Scheduler entry point: one Task Scheduler job every 15 minutes runs this.

It reads administration.refresh_settings, so the refresh rate is changed in the database,
not in code or in Task Scheduler:
    refresh_interval_minutes   15 / 30 / 60 / 1440  -> how often bookings & forecast refresh
    automatic_refresh_enabled  true / false
    daily_load_hour            (optional, default 6) -> hour after which the nightly-audit load runs

Each run:
  * once per day, after daily_load_hour: night-audit actuals (last 7 days), the full booking
    history window, then the forecast
  * otherwise, if the interval has passed: future bookings only, then the forecast
"""
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from common import get_logger, pg_connect

HERE = Path(__file__).resolve().parent
log = get_logger("run_etl")


def settings(cur):
    cur.execute("SELECT setting_name, setting_value FROM administration.refresh_settings")
    return {k: v for k, v in cur.fetchall()}


def last_success(cur, job):
    cur.execute("SELECT MAX(started_at) FROM audit.etl_runs WHERE job_name = %s AND status = 'success'", (job,))
    return cur.fetchone()[0]


# v9: loads that read one OPERA property at a time run once per property (settings.json); each run gets the
# property in OPERA_RESORT_RUN and replaces only that property's rows
PER_PROPERTY = {"extract_key_events.py", "extract_group_recon.py", "extract_rates.py", "extract_stat_daily.py",
                "extract_otb.py", "extract_guest_history.py", "extract_rooms.py", "extract_blocks.py",
                "extract_finance.py", "extract_rep_manager.py", "extract_specials.py"}


def run(*args):
    import os
    import settings as APPSET
    props = APPSET.codes() if args[0] in PER_PROPERTY else [None]
    for code in props:
        cmd = [sys.executable, str(HERE / args[0]), *args[1:]]
        env = dict(os.environ)
        if code:
            env["OPERA_RESORT_RUN"] = code
        log.info("Running %s%s", " ".join(args), f" for {code}" if code and len(props) > 1 else "")
        res = subprocess.run(cmd, cwd=HERE, env=env)
        if res.returncode != 0:
            raise SystemExit(f"{args[0]} failed with exit code {res.returncode}" + (f" ({code})" if code else ""))


def refresh_year_labels():
    """Table headers carry the year (e.g. 'Last year 2025'). On 2 Jan and 2 Jun the years move on:
    rebuild the dashboard automatically (needs MB_API_KEY in .env), otherwise log a reminder."""
    import os
    from common import BASE_DIR
    from build_dashboard import LABELS_KEY
    f = BASE_DIR / "config" / "dashboard_labels.txt"
    try:
        current = f.read_text().strip()
    except OSError:
        return                                 # dashboard not built by this version yet
    if current == LABELS_KEY:
        return
    if not __import__("common").setting("MB_API_KEY"):
        log.warning("The years in the dashboard headers are out of date (%s -> %s). Press 'Rebuild the dashboard' in the "
                    "Control Panel, or add MB_API_KEY to .env so it happens automatically.", current, LABELS_KEY)
        return
    try:
        run("build_dashboard.py")
    except SystemExit as e:
        log.error("Automatic dashboard rebuild for the new year failed: %s", e)


def key_events():
    """Copy Visionline key events from OPERA's activity log, per property, from key_data_start (no guest names)."""
    try:
        run("extract_key_events.py")
    except SystemExit as e:
        log.warning("Room key history not copied: %s", e)


def group_recon():
    """Group reconciliation figures: refreshed from OPERA at most every recon_refresh_minutes."""
    try:
        run("extract_group_recon.py")
    except SystemExit as e:
        log.warning("Group reconciliation figures not refreshed: %s", e)


def rates():
    """Rate codes and their prices, daily: no guest data."""
    try:
        run("extract_rates.py")
    except SystemExit as e:
        log.warning("Rate codes not copied: %s", e)



def keep_https_running():
    """The HTTPS server (dashboards on 443, Print portal on 8443) is set up once by the wizard. If it has stopped,
    start it again: otherwise the normal https links stop working while Metabase and the portal still run."""
    import json
    import os
    import socket
    if os.name != "nt":
        return
    cfg = Path(__file__).resolve().parent.parent / "config"
    try:
        off = json.loads((cfg / "setup_state.json").read_text(encoding="utf-8")).get("values", {}).get("https") == "off"
    except (OSError, ValueError):
        off = False
    if off or not (cfg / "Caddyfile").exists():
        return
    for port in (443, 8443):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                continue
        except OSError:
            log.warning("HTTPS server not answering on port %s - starting it again", port)
            subprocess.run(["schtasks", "/run", "/tn", "OPERA Analytics - HTTPS"], capture_output=True, text=True)
            return


def main():
    now = datetime.now()
    try:
        keep_https_running()
    except Exception as e:  # noqa: BLE001 - never stops the data load
        log.error("HTTPS check failed: %s", e)
    with pg_connect() as pg, pg.cursor() as cur:
        cfg = settings(cur)
        if cfg.get("automatic_refresh_enabled", "true").lower() != "true":
            log.info("Automatic refresh disabled in administration.refresh_settings")
            return
        interval = int(cfg.get("refresh_interval_minutes", "30"))
        daily_hour = int(cfg.get("daily_load_hour", "6"))
        last_daily = last_success(cur, "extract_reservation_stat_daily")
        last_fast = max(filter(None, [last_success(cur, "extract_otb_future"), last_success(cur, "extract_otb")]),
                        default=None)

    try:   # Manager Flash: picks up OPERA XML files dropped in imports\\flash (does nothing if none)
        run("load_flash_xml.py")
    except SystemExit as e:
        log.error("Manager Flash load failed: %s", e)
    try:   # Birthdays: OPERA Birthday report files dropped in imports\\birthdays (does nothing if none)
        run("load_birthdays.py")
    except SystemExit as e:
        log.error("Birthday file load failed: %s", e)

    if now.hour >= daily_hour and (last_daily is None or last_daily.date() < now.date()):
        run("extract_stat_daily.py", "--days", "7")
        run("extract_otb.py")
        run("extract_guest_history.py")
        run("extract_accounts.py")
        run("extract_rooms.py")
        try:   # group blocks for the Occupancy Forecast
            run("extract_blocks.py")
        except SystemExit as e:
            log.error("Block extract failed (Occupancy Forecast groups not refreshed): %s", e)
        try:   # 9.2.24: special request codes per reservation (Specials Statistics, dashboard)
            run("extract_specials.py")
        except SystemExit as e:
            log.error("Special requests not loaded (Specials Statistics not refreshed): %s", e)
        rates()                                  # before the forecast run, which rebuilds the rate check
        try:
            run("extract_finance.py", "--days", "7")
        except SystemExit as e:
            log.error("Finance extract failed (live Manager Flash not updated): %s", e)
        try:   # OPERA's own nightly Manager Report figures (statistics lines of the live flash)
            run("extract_rep_manager.py", "--days", "7")
        except SystemExit as e:
            log.error("Manager Report figures not loaded (live flash statistics use the rebuilt values): %s", e)
        run("build_forecast.py", "--no-ddl", "--quiet")
        try:   # Manager Flash PDF for the night just closed (OPERA report if imported, else the live build)
            run("flash_report.py")
        except SystemExit as e:
            log.error("Manager Flash PDF failed: %s", e)
        try:   # morning two-week outlook PDF (settings morning_pack_*; empty report list = off)
            run("morning_pack.py")
        except SystemExit as e:
            log.error("Morning outlook PDF failed: %s", e)
        key_events()
        group_recon()
        try:   # old room-key history, old logs, portal audit by year (settings key_log_keep_days, log_keep_days)
            run("housekeeping.py")
        except SystemExit as e:
            log.error("Housekeeping failed: %s", e)
        refresh_year_labels()
        log.info("Daily load complete")
        return

    if interval < 1440 and (last_fast is None or (now - last_fast).total_seconds() >= interval * 60 - 60):
        run("extract_otb.py", "--future-only")
        run("extract_rooms.py")
        try:   # group blocks for the Occupancy Forecast
            run("extract_blocks.py")
        except SystemExit as e:
            log.error("Block extract failed (Occupancy Forecast groups not refreshed): %s", e)
        run("build_forecast.py", "--no-ddl", "--quiet", "--fast")
        key_events()
        group_recon()
        log.info("Intraday refresh complete (every %s minutes)", interval)
    else:
        log.info("Nothing due (interval %s min)", interval)


if __name__ == "__main__":
    try:
        main()
    finally:   # keep the Discrepancies list current, including any failure just logged
        try:
            from common import refresh_discrepancies
            with pg_connect() as _pg:
                refresh_discrepancies(_pg)
        except Exception:  # noqa: BLE001
            pass
