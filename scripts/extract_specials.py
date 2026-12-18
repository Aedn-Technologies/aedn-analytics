"""9.2.24: guest special requests -> PostgreSQL staging, for the Specials Statistics and the dashboard.

Source (read-only): OPERA.RESERVATION_SPECIAL_REQUESTS (reservation number + special request number) and
                    OPERA.SPECIAL_REQUESTS (the property's codes and descriptions)
Targets: staging.opera_resv_specials, staging.opera_special_codes
Codes and numbers only: no guest names and no free-text comments are copied. Full reload of this property each run
(small tables). When a table is not readable yet (dba_kit\\02_grants_and_views.sql), it is skipped with a note.

    python extract_specials.py
"""
import os

from common import ORACLE_SCHEMA, ensure_audit_table, finish_run, get_logger, oracle_connect, pg_connect, start_run

log = get_logger("extract_specials")
import settings as APPSET  # noqa: E402
RESORT = os.getenv("OPERA_RESORT_RUN") or APPSET.default_code()   # run_etl sets it for each property

DDL = """
CREATE TABLE IF NOT EXISTS staging.opera_resv_specials (
  resort TEXT NOT NULL, resv_name_id BIGINT NOT NULL, special_request_id BIGINT NOT NULL, loaded_at TIMESTAMP DEFAULT now());
CREATE INDEX IF NOT EXISTS ix_resv_specials ON staging.opera_resv_specials (resort, resv_name_id);
CREATE TABLE IF NOT EXISTS staging.opera_special_codes (
  resort TEXT, special_request_id BIGINT, special_request TEXT, description TEXT, order_by NUMERIC, inactive_date DATE,
  loaded_at TIMESTAMP DEFAULT now());
"""


def readable(ora, table, cols):
    """The table can be read and has the columns (no row is read)."""
    with ora.cursor() as c:
        c.execute("SELECT column_name FROM all_tab_columns WHERE owner = :o AND table_name = :t",
                  o=ORACLE_SCHEMA, t=table)
        have = {r[0] for r in c.fetchall()}
        if not set(cols) <= have:
            return set()
        try:
            c.execute(f"SELECT 1 FROM {ORACLE_SCHEMA}.{table} WHERE 1 = 0")
            c.fetchall()
        except Exception:  # noqa: BLE001
            return set()
    return have


def main():
    with oracle_connect() as ora, pg_connect() as pg:
        ensure_audit_table(pg)
        run_id = start_run(pg, "extract_specials")
        total, notes = 0, []
        try:
            with pg.cursor() as pc:
                pc.execute(DDL)
            pg.commit()
            have = readable(ora, "SPECIAL_REQUESTS", ["SPECIAL_REQUEST_ID", "SPECIAL_REQUEST", "RESORT"])
            if have:
                pick = lambda c: c if c in have else "NULL"  # noqa: E731
                with ora.cursor() as oc:
                    oc.execute(f"SELECT SPECIAL_REQUEST_ID, SPECIAL_REQUEST, {pick('DESCRIPTION')}, {pick('ORDER_BY')}, "
                               f"{pick('INACTIVE_DATE')} FROM {ORACLE_SCHEMA}.SPECIAL_REQUESTS WHERE RESORT = :r",
                               r=RESORT)
                    rows = oc.fetchall()
                with pg.cursor() as pc:
                    pc.execute("DELETE FROM staging.opera_special_codes WHERE resort = %s", (RESORT,))
                    with pc.copy("COPY staging.opera_special_codes (resort, special_request_id, special_request, "
                                 "description, order_by, inactive_date) FROM STDIN") as cp:
                        for i, code, desc, order, inact in rows:
                            cp.write_row((RESORT, int(i), None if code is None else str(code).strip(),
                                          desc, order, inact))
                pg.commit()
                total += len(rows)
                log.info("SPECIAL_REQUESTS: %d codes", len(rows))
            else:
                notes.append("SPECIAL_REQUESTS not readable - codes show as numbers (grant in dba_kit\\02)")
                log.warning(notes[-1])
            if readable(ora, "RESERVATION_SPECIAL_REQUESTS", ["RESORT", "RESV_NAME_ID", "SPECIAL_REQUEST_ID"]):
                with ora.cursor() as oc:
                    oc.arraysize = 5000
                    oc.execute(f"SELECT DISTINCT RESV_NAME_ID, SPECIAL_REQUEST_ID FROM "
                               f"{ORACLE_SCHEMA}.RESERVATION_SPECIAL_REQUESTS WHERE RESORT = :r "
                               f"AND RESV_NAME_ID IS NOT NULL AND SPECIAL_REQUEST_ID IS NOT NULL", r=RESORT)
                    rows = oc.fetchall()
                with pg.cursor() as pc:
                    pc.execute("DELETE FROM staging.opera_resv_specials WHERE resort = %s", (RESORT,))
                    with pc.copy("COPY staging.opera_resv_specials (resort, resv_name_id, special_request_id) "
                                 "FROM STDIN") as cp:
                        for rid, sid in rows:
                            cp.write_row((RESORT, int(rid), int(sid)))
                pg.commit()
                total += len(rows)
                log.info("RESERVATION_SPECIAL_REQUESTS: %d reservation specials", len(rows))
            else:
                notes.append("RESERVATION_SPECIAL_REQUESTS not readable - nothing loaded (grant in dba_kit\\02)")
                log.warning(notes[-1])
            finish_run(pg, run_id, "success", total, "; ".join(notes))
        except BaseException as e:
            pg.rollback()
            finish_run(pg, run_id, "failed", total, repr(e))
            log.error("Run %s failed: %r", run_id, e)
            raise


if __name__ == "__main__":
    main()
