"""Group reconciliation figures: reads every group block staying from 45 days ago to 14 days ahead live from OPERA
(read-only) and keeps a copy in hotel.group_recon_figures, so the portal page and the report open at once.
Once a week (recon_year_refresh_days, default 7; and on the first run after an update) it also reads the older blocks
back to recon_lookback_days (default 365), so a group that left months ago with a balance still shows.

Runs with the refresh (run_etl.py) at most every recon_refresh_minutes (default 60); the portal's "Refresh from OPERA"
button updates one block in seconds.
    python extract_group_recon.py            refresh now (if due)
    python extract_group_recon.py --force    refresh now regardless
"""
import sys
from datetime import date, timedelta

import recon
from common import ensure_audit_table, finish_run, get_logger, oracle_connect, pg_connect, start_run

log = get_logger("extract_group_recon")


def main(force=False):
    with pg_connect() as pg:
        ensure_audit_table(pg)
        every = int(recon._setting(pg, "recon_refresh_minutes", "1440") or 1440)
        with pg.cursor() as c:
            c.execute("SELECT EXTRACT(EPOCH FROM now() - MAX(refreshed_at)) / 60 FROM hotel.group_recon_figures "
                      "WHERE resort = %s", (recon.RESORT,))
            age = c.fetchone()[0]
        if not force and age is not None and age < every:
            print(f"Group figures are {int(age)} min old (refresh every {every} min) - nothing to do.")
            return
        with pg.cursor() as c:   # never two refreshes at once (they pile up on OPERA's largest table)
            c.execute("SELECT pg_try_advisory_lock(85085)")
            if not c.fetchone()[0]:
                print("A group refresh is already running - skipped.")
                return
        run_id = start_run(pg, "extract_group_recon")
        try:
            t = date.today()
            back = max(45, int(recon._setting(pg, "recon_lookback_days", "365") or 365))
            year_every = int(recon._setting(pg, "recon_year_refresh_days", "7") or 7)
            year_job = f"extract_group_recon_year {recon.RESORT}"
            with pg.cursor() as c:
                c.execute("SELECT EXTRACT(EPOCH FROM now() - MAX(finished_at)) / 86400 FROM audit.etl_runs "
                          "WHERE job_name = %s AND status = 'success'", (year_job,))
                year_age = c.fetchone()[0]
            deep = back > 45 and (force or year_age is None or year_age >= year_every)
            with oracle_connect() as ora:
                rows = recon.block_figures(ora, pg, t - timedelta(days=45), t + timedelta(days=14))
                older = recon.block_figures(ora, pg, t - timedelta(days=back), t - timedelta(days=46)) if deep else []
            seen = {r["bid"] for r in rows}
            rows += [r for r in older if r["bid"] not in seen]
            recon.save_copy(pg, rows)
            msg = f"{len(rows)} group blocks refreshed from OPERA" + (f" (incl. {len(older)} from the last {back} days)" if deep else "")
            if deep:
                yid = start_run(pg, year_job, t - timedelta(days=back), t - timedelta(days=46))
                finish_run(pg, yid, "success", len(older), f"{len(older)} older blocks (back to {back} days)")
            finish_run(pg, run_id, "success", len(rows), msg)
            log.info(msg)
            print(msg)
        except BaseException as e:
            pg.rollback()
            finish_run(pg, run_id, "failed", 0, repr(e))
            raise


if __name__ == "__main__":
    main("--force" in sys.argv)
