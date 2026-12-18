"""Rooms, housekeeping status, out-of-order history, room types and market-code names.

Source (read-only): OPERA.ROOM, ROOM_REPAIRS, RESORT_ROOM_CATEGORY, MARKET_CODES_TEMPLATE
Targets: staging.opera_rooms, staging.opera_room_repairs, staging.opera_room_types, staging.opera_market_codes
Full reload each run (small tables). Free-text remarks are not copied.
Runs from run_etl.py at every refresh (room status changes during the day).

    python extract_rooms.py
"""
import os

from common import ORACLE_SCHEMA, ensure_audit_table, finish_run, get_logger, oracle_connect, pg_connect, start_run

log = get_logger("extract_rooms")
import settings as APPSET  # v9
RESORT = os.getenv("OPERA_RESORT_RUN") or APPSET.default_code()   # run_etl sets it for each property

# OPERA table -> (target, [(column, pg type)], filter by resort?)
TABLES = {
    "ROOM": ("staging.opera_rooms", [
        ("RESORT", "TEXT"), ("ROOM", "TEXT"), ("ROOM_CATEGORY", "TEXT"), ("ROOM_CLASS", "TEXT"), ("ROOM_STATUS", "TEXT"),
        ("HK_STATUS", "TEXT"), ("FO_STATUS", "TEXT"), ("SERVICE_STATUS", "TEXT"), ("PSEUDO_YN", "TEXT"),
        ("MEETINGROOM_YN", "TEXT"), ("FLOOR", "TEXT"), ("BUILDING", "TEXT"), ("MAX_OCCUPANCY", "NUMERIC"),
        ("NO_OF_BEDS", "NUMERIC"), ("RM_STATUS_REASON", "TEXT"), ("RM_STATUS_FROM_DATE", "DATE"),
        ("RM_STATUS_TO_DATE", "DATE"), ("HK_SECTION_CODE", "TEXT"), ("LAST_CHECK_OUT_DATE", "DATE")], True),
    "ROOM_REPAIRS": ("staging.opera_room_repairs", [
        ("RESORT", "TEXT"), ("ROOM", "TEXT"), ("SEQ", "NUMERIC"), ("REPAIR_TYPE", "TEXT"), ("REASON_CODE", "TEXT"),
        ("BEGIN_DATE", "DATE"), ("END_DATE", "DATE"), ("ROOM_STATUS", "TEXT"), ("COMPLETED_DATE", "DATE"),
        ("RETURN_STATUS", "TEXT")], True),
    "RESORT_ROOM_CATEGORY": ("staging.opera_room_types", [
        ("RESORT", "TEXT"), ("ROOM_CATEGORY", "TEXT"), ("LABEL", "TEXT"), ("SHORT_DESCRIPTION", "TEXT"),
        ("ROOM_CLASS", "TEXT"), ("NUMBER_ROOMS", "NUMERIC"), ("PSEUDO_YN", "TEXT"), ("PSUEDO_ROOM_TYPE", "TEXT"),
        ("MEETINGROOM_YN", "TEXT"), ("ORDER_BY", "NUMERIC"), ("INACTIVE_DATE", "DATE"), ("MAX_OCCUPANCY", "NUMERIC")], True),
    "MARKET_CODES_TEMPLATE": ("staging.opera_market_codes", [
        ("MARKET_CODE", "TEXT"), ("PARENT_MARKET_CODE", "TEXT"), ("DESCRIPTION", "TEXT"), ("INACTIVE_DATE", "DATE")], False),
}


def as_text(v):
    """Room-type ids come back as numbers; store them exactly as the bookings tables do ('5', not '5.0')."""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return None if v is None else str(v).strip()


def main():
    with oracle_connect() as ora, pg_connect() as pg:
        ensure_audit_table(pg)
        run_id = start_run(pg, "extract_rooms")
        total = 0
        try:
            for src, (target, cols, by_resort) in TABLES.items():
                with ora.cursor() as oc:
                    oc.execute("SELECT column_name FROM all_tab_columns WHERE owner = :o AND table_name = :t",
                               o=ORACLE_SCHEMA, t=src)
                    have = {r[0] for r in oc.fetchall()}
                use = [(c, t) for c, t in cols if c in have]
                if not use:
                    log.warning("%s.%s not readable - skipped (check the SELECT grant)", ORACLE_SCHEMA, src)
                    continue
                with pg.cursor() as pc:
                    pc.execute(f"CREATE TABLE IF NOT EXISTS {target} ("
                               + ", ".join(f"{c.lower()} {t}" for c, t in cols) + ", loaded_at TIMESTAMP DEFAULT now())")
                    for c, t in cols:
                        pc.execute(f"ALTER TABLE {target} ADD COLUMN IF NOT EXISTS {c.lower()} {t}")
                    where = " WHERE RESORT = :r" if by_resort and "RESORT" in have else ""
                    with ora.cursor() as oc:
                        oc.arraysize = 5000
                        oc.execute(f"SELECT {', '.join(c for c, _ in use)} FROM {ORACLE_SCHEMA}.{src}{where}",
                                   {"r": RESORT} if where else {})
                        rows = oc.fetchall()
                    if where and "resort" in {c.lower() for c, _ in use}:   # v9: one property at a time
                        pc.execute(f"DELETE FROM {target} WHERE resort = %s", (RESORT,))
                    else:
                        pc.execute(f"DELETE FROM {target}")   # not TRUNCATE: readers are never locked out
                    with pc.copy(f"COPY {target} ({', '.join(c.lower() for c, _ in use)}) FROM STDIN") as cp:
                        for r in rows:
                            cp.write_row(tuple(as_text(v) if t == "TEXT" else v for v, (_, t) in zip(r, use)))
                pg.commit()
                total += len(rows)
                log.info("%s: %d rows", src, len(rows))
            finish_run(pg, run_id, "success", total)
        except BaseException as e:
            pg.rollback()
            finish_run(pg, run_id, "failed", total, repr(e))
            log.error("Run %s failed: %r", run_id, e)
            raise


if __name__ == "__main__":
    main()
