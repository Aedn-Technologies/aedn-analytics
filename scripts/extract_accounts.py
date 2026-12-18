"""Travel agent / tour operator / company names (business accounts only).

Source (read-only): OPERA.V_ANALYTICS_ACCOUNTS - a view the DBA creates with
dba_kit/02_grants_and_views.sql. It holds only business profiles (no individual guests).
Target: staging.opera_accounts (full reload, safe to re-run). Runs daily from run_etl.py.

If the view does not exist yet, this script says so and exits without error, so the
nightly run carries on; accounts then show as "Profile #<number>" on the dashboard.

    python extract_accounts.py
"""
from common import ORACLE_SCHEMA, ensure_audit_table, finish_run, get_logger, oracle_connect, pg_connect, start_run

VIEW = "V_ANALYTICS_ACCOUNTS"
TARGET = "staging.opera_accounts"
log = get_logger("extract_accounts")


def main():
    with oracle_connect() as ora:
        with ora.cursor() as oc:
            oc.execute("SELECT column_name FROM all_tab_columns WHERE owner = :o AND table_name = :t",
                       o=ORACLE_SCHEMA, t=VIEW)
            have = {r[0] for r in oc.fetchall()}
        if not {"NAME_ID", "NAME_TYPE", "ACCOUNT_NAME"} <= have:
            log.warning("%s.%s is not available yet - travel agents will show as profile numbers. "
                        "Ask the DBA to run dba_kit/02_grants_and_views.sql on the OPERA server.",
                        ORACLE_SCHEMA, VIEW)
            return
        with pg_connect() as pg:
            ensure_audit_table(pg)
            with pg.cursor() as c:
                c.execute(f"""CREATE TABLE IF NOT EXISTS {TARGET} (
                  name_id BIGINT PRIMARY KEY, name_type TEXT, account_name TEXT, loaded_at TIMESTAMP DEFAULT now())""")
            pg.commit()
            run_id = start_run(pg, "extract_accounts", None, None)
            rows = 0
            try:
                with ora.cursor() as oc, pg.cursor() as pc:
                    oc.arraysize = 5000
                    oc.execute(f"SELECT NAME_ID, NAME_TYPE, TRIM(ACCOUNT_NAME) FROM {ORACLE_SCHEMA}.{VIEW} "
                               f"WHERE NAME_ID IS NOT NULL")
                    pc.execute(f"DELETE FROM {TARGET}")   # not TRUNCATE: readers are never locked out
                    with pc.copy(f"COPY {TARGET} (name_id, name_type, account_name) FROM STDIN") as cp:
                        while True:
                            batch = oc.fetchmany()
                            if not batch:
                                break
                            for r in batch:
                                cp.write_row(r)
                            rows += len(batch)
                pg.commit()
                finish_run(pg, run_id, "success", rows)
                log.info("Run %s: loaded %d business accounts (travel agents, companies, sources, groups)", run_id, rows)
            except BaseException as e:
                pg.rollback()
                finish_run(pg, run_id, "failed", rows, repr(e))
                log.error("Run %s failed: %r", run_id, e)
                raise


if __name__ == "__main__":
    main()
