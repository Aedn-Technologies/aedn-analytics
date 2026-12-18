"""Stage 9: apply the forecast/analytics layer and rebuild today's forecast.

Runs sql/06_forecast_and_analytics.sql as opera_etl (so it owns the objects), then
hotel.refresh_forecast(), and prints the headline forecast. Safe to re-run any time.

    python build_forecast.py            # apply views + refresh forecast
    python build_forecast.py --no-ddl   # just refresh (what the scheduler runs)
"""
import argparse
from pathlib import Path

import schema_catchup
import settings as APPSET  # v9
from common import BASE_DIR, ensure_audit_table, finish_run, get_logger, pg_connect, refresh_discrepancies, start_run

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"
if not (SQL_DIR / "06_forecast_and_analytics.sql").exists():
    SQL_DIR = BASE_DIR / "sql"
# v9: 04 and 05 were applied by hand on 8.x servers; a new server needs them before 06 (reporting.v_daily_kpi).
# They are applied only while reporting.v_daily_kpi does not exist yet (their DROP VIEW would fail once later views
# depend on it).
FIRST_INSTALL_FILES = [SQL_DIR / "04_pg_reporting_views.sql", SQL_DIR / "05_pg_dashboard_views.sql"]
SQL_FILES = [SQL_DIR / "06_forecast_and_analytics.sql", SQL_DIR / "07_executive_analytics.sql",
             SQL_DIR / "08_pg_travel_agents.sql", SQL_DIR / "09_pg_manager_flash.sql",
             SQL_DIR / "09a_pg_rooms_housekeeping.sql", SQL_DIR / "09b_pg_live_flash.sql",
             SQL_DIR / "10_pg_discrepancies.sql", SQL_DIR / "11_pg_reports.sql",
             SQL_DIR / "12_pg_monthly_reports.sql", SQL_DIR / "13_pg_v84_reports.sql",
             SQL_DIR / "14_pg_v85_recon.sql", SQL_DIR / "15_pg_v86_outlook.sql",
             SQL_DIR / "16_pg_v88_operations.sql", SQL_DIR / "17_pg_v89_rates.sql",
             SQL_DIR / "17a_pg_v92_specials.sql",                 # 9.2.24: guest special requests
             SQL_DIR / "18_pg_v9_property_access.sql"]            # last: the property filter covers every table
log = get_logger("build_forecast")


def live_flash(pg, days=7):
    """Rebuild the live Manager Flash for the last few closed nights (never fails the forecast)."""
    try:
        with pg.cursor() as c:
            c.execute("SELECT to_regproc('hotel.build_live_flash') IS NOT NULL AND EXISTS (SELECT 1 FROM staging.opera_fin_daily)")
            if not c.fetchone()[0]:
                return
            c.execute("SELECT hotel.build_live_flash((SELECT MAX(business_date) FROM hotel.daily_actuals) - %s, "
                      "(SELECT MAX(business_date) FROM hotel.daily_actuals))", (days - 1,))
            log.info(c.fetchone()[0])
        pg.commit()
    except Exception as e:  # noqa: BLE001
        pg.rollback()
        log.warning("Live Manager Flash skipped: %s", e)


def specials(pg, fast=False):
    """9.2.24: Specials Statistics from the night-audit figures (its own transaction: never stops the other tables)."""
    try:
        with pg.cursor() as c:
            c.execute("SELECT to_regproc('reporting.refresh_specials') IS NOT NULL")
            go = c.fetchone()[0]
            if go and fast:   # intraday run: once a day is enough (night-audit figures)
                c.execute("SELECT NOT EXISTS (SELECT 1 FROM reporting.rpt_specials_daily WHERE built_at >= CURRENT_DATE)")
                go = c.fetchone()[0]
            if go:
                c.execute("SELECT reporting.refresh_specials()")
                log.info(c.fetchone()[0])
        pg.commit()
    except Exception as e:  # noqa: BLE001
        pg.rollback()
        log.warning("Specials statistics skipped: %s", e)


def report_tables(pg, fast):
    """Reports menu tables (night-audit statistics change once a day; skipped on intraday runs once built)."""
    try:
        with pg.cursor() as c:
            c.execute("SELECT to_regproc('reporting.refresh_report_tables') IS NOT NULL")
            if not c.fetchone()[0]:
                return
            if fast:
                c.execute("SELECT EXISTS (SELECT 1 FROM reporting.rpt_stats)")
                if c.fetchone()[0]:
                    return
            c.execute("SELECT reporting.refresh_report_tables()")
            log.info(c.fetchone()[0])
            c.execute("SELECT to_regproc('reporting.refresh_monthly_tables') IS NOT NULL")
            if c.fetchone()[0]:
                c.execute("SELECT reporting.refresh_monthly_tables()")
                log.info(c.fetchone()[0])
            c.execute("SELECT to_regproc('reporting.refresh_v86_tables') IS NOT NULL")
            if c.fetchone()[0]:      # Business Outlook and Daily Pickup
                c.execute("SELECT reporting.refresh_v86_tables()")
                log.info(c.fetchone()[0])
            c.execute("SELECT to_regproc('reporting.refresh_v88_tables') IS NOT NULL")
            if c.fetchone()[0]:      # Guest Forecast for Operations, Revenue from Extras, Channel Value
                c.execute("SELECT reporting.refresh_v88_tables()")
                log.info(c.fetchone()[0])
            c.execute("SELECT to_regproc('reporting.refresh_v89_tables') IS NOT NULL")
            if c.fetchone()[0]:      # Rate Code Performance
                c.execute("SELECT reporting.refresh_v89_tables()")
                log.info(c.fetchone()[0])
        pg.commit()
    except Exception as e:  # noqa: BLE001
        pg.rollback()
        log.warning("Report tables skipped: %s", e)


def other_sessions(pg, older_than="30 seconds"):
    """Other connections to the warehouse with a transaction open longer than `older_than` (who, program, how long,
    what - the warehouse holds no guest names)."""
    with pg.cursor() as c:
        c.execute("""SELECT pid, usename, COALESCE(NULLIF(application_name, ''), '-'), state,
                            date_trunc('second', now() - xact_start)::text,
                            left(regexp_replace(COALESCE(query, ''), '\\s+', ' ', 'g'), 90)
                     FROM pg_stat_activity
                     WHERE datname = current_database() AND pid <> pg_backend_pid()
                       AND backend_type = 'client backend' AND xact_start IS NOT NULL
                       AND now() - xact_start > %s::interval
                     ORDER BY xact_start""", (older_than,))
        rows = c.fetchall()
    pg.commit()
    return rows


def clear_blockers(pg):
    """Before changing views and tables (updates only): end other connections that have held a transaction open for
    more than 30 seconds - a stuck refresh, a connection left 'idle in transaction', or a long dashboard query. Metabase
    and the Print portal simply reconnect. Returns the sessions it could not end."""
    left = []
    for pid, user, app, state, age, query in other_sessions(pg):
        try:
            with pg.cursor() as c:
                c.execute("SELECT pg_terminate_backend(%s)", (pid,))
                ok = c.fetchone()[0]
            pg.commit()
        except Exception as e:  # noqa: BLE001  (no right to end another user's session)
            pg.rollback()
            ok = False
            log.warning("Could not end session %s (%s): %s", pid, user, str(e).splitlines()[0])
        print(f"  {'ended' if ok else 'COULD NOT END'} session {pid}: user {user}, program {app}, {state}, open {age}"
              f" - {query}", flush=True)
        if not ok:
            left.append((pid, user, app, state, age, query))
    return left


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-ddl", action="store_true")
    ap.add_argument("--fast", action="store_true", help="intraday: reuse learned booking patterns")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    with pg_connect() as pg:
        ensure_audit_table(pg)
        run_id = start_run(pg, "build_forecast")
        try:
            with pg.cursor() as c:
                if not a.no_ddl:
                    # changing views needs each table to itself for a moment: wait at most 60 s for open dashboard
                    # queries instead of queueing every other query behind this one. Up to 3 tries; before each, end
                    # connections that have held a transaction open for more than 30 s.
                    for attempt in (1, 2, 3):
                        clear_blockers(pg)
                        try:
                            c.execute("SET lock_timeout = '60s'")
                            APPSET.sync_to_db(c)   # v9: settings first, so every SQL file sees them
                            c.execute("SELECT to_regclass('reporting.v_daily_kpi') IS NULL")
                            first = c.fetchone()[0]
                            # v9.2.2: then the property's own SQL (e.g. its Manager Flash layout), kept in config\property
                            own = sorted((BASE_DIR / "config" / "property").glob("*.sql"))
                            for f in (FIRST_INSTALL_FILES if first else []) + SQL_FILES + own:
                                if not a.quiet:
                                    print(f"  applying {f.name} ...", flush=True)
                                text = f.read_text(encoding="utf-8")
                                added = schema_catchup.catch_up(c, text)   # tables an older version made
                                if added and not a.quiet:
                                    print(f"    columns added to older tables: {', '.join(added)}", flush=True)
                                c.execute(text)
                            c.execute("SET lock_timeout = 0")
                            n = APPSET.sync_to_db(c)   # v9: properties and fiscal years from config/settings.json
                            if not a.quiet:
                                print(f"  property settings synced ({n} properties)", flush=True)
                            break
                        except Exception as e:  # noqa: BLE001
                            if "lock timeout" not in str(e).lower() or attempt == 3:
                                raise
                            pg.rollback()
                            print(f"  a table was busy (try {attempt} of 3) - ending the sessions holding it and "
                                  f"trying again ...", flush=True)
                if not a.quiet:
                    print("  rebuilding figures (actuals, forecast, live flash, reports) ...", flush=True)
                c.execute("SELECT hotel.refresh_actuals()")
                msg = c.fetchone()[0]
                c.execute("SELECT hotel.refresh_forecast(%s)", (not a.fast,))
                msg += "; " + c.fetchone()[0]
            pg.commit()
            finish_run(pg, run_id, "success", message=msg)
            log.info("Forecast rebuilt (%s)", msg)
            live_flash(pg)
            report_tables(pg, a.fast)
            specials(pg, a.fast)
            refresh_discrepancies(pg)
        except BaseException as e:
            pg.rollback()
            finish_run(pg, run_id, "failed", message=repr(e))
            log.error("Forecast failed: %r", e)
            if "lock timeout" in str(e).lower():
                print("\nA table stayed busy after 3 tries. Nothing was changed. Connections still holding a "
                      "transaction open:")
                try:
                    for pid, user, app, state, age, query in other_sessions(pg, "5 seconds"):
                        print(f"  session {pid}: user {user}, program {app}, {state}, open {age} - {query}")
                except Exception:  # noqa: BLE001
                    pg.rollback()
                print("Send this log to support.")
            raise
        if a.quiet:
            return
        with pg.cursor() as c:
            c.execute("SELECT horizon, on_books_pct, forecast_pct, forecast_low_pct, forecast_high_pct, "
                      "stly_on_books_pct, ly_actual_pct, forecast_revenue, ly_actual_revenue, forecast_adr, "
                      "ly_adr, forecast_revpar, ly_revpar FROM reporting.v_forecast_horizons ORDER BY horizon_days")
            print("\nOUTLOOK            on books  forecast (likely range)  STLY    LY   | fcst room rev   LY room rev  "
                  "fcst ADR  LY ADR  fcst RevPAR  LY RevPAR")
            for h, otb, fc, lo, hi, stly, ly, rev, lyrev, adr, lyadr, rp, lyrp in c.fetchall():
                print(f"  {h:<16} {otb!s:>6}%  {fc!s:>6}% ({lo}-{hi}%)  {stly!s:>5}% {ly!s:>5}% | "
                      f"{rev or 0:>13,.0f} {lyrev or 0:>13,.0f} {adr!s:>9} {lyadr!s:>7} {rp!s:>10} {lyrp!s:>10}")
            c.execute("SELECT stay_date, weekday, otb_rooms, forecast_rooms, otb_occupancy_pct, forecast_occupancy_pct "
                      "FROM reporting.v_forecast_daily ORDER BY stay_date LIMIT 14")
            print("\nNEXT 14 NIGHTS      on books   forecast rooms   on books %   forecast %")
            for d, wd, otb, fr, op, fp in c.fetchall():
                print(f"  {d} {wd}   {float(otb):>8.1f}   {fr!s:>14}   {op!s:>10}%   {fp!s:>8}%")
            c.execute("SELECT days_ahead, nights_tested, avg_error_rooms, avg_error_occ_pts, pct_within_range "
                      "FROM reporting.v_forecast_backtest ORDER BY days_ahead")
            print("\nBACK-TEST (last 26 weeks)  days ahead / nights / avg error rooms / occ pts / within range")
            for row in c.fetchall():
                print("  " + "   ".join(str(x) for x in row))


if __name__ == "__main__":
    main()
