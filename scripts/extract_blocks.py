"""Group blocks for the Occupancy Forecast: block header (code, name, status, dates) and rooms held / picked
up per night, from OPERA's V_ANALYTICS_BLOCKS and V_ANALYTICS_BLOCK_DETAIL. Blocks with nights from 7 days ago to
400 days ahead. No guest data (block names are group / company names).

Targets: staging.opera_blocks, staging.opera_block_nights (full reload of that window each run; small).
Runs from run_etl.py with every refresh (15 minutes) and the daily load.

    python extract_blocks.py
"""
import os

from common import ORACLE_SCHEMA, ensure_audit_table, finish_run, get_logger, oracle_connect, pg_connect, start_run

log = get_logger("extract_blocks")
import settings as APPSET  # v9
RESORT = os.getenv("OPERA_RESORT_RUN") or APPSET.default_code()   # run_etl sets it for each property
S = ORACLE_SCHEMA

DDL = """
CREATE TABLE IF NOT EXISTS staging.opera_blocks (
  resort TEXT, allotment_header_id BIGINT, block_code TEXT, block_name TEXT, booking_status TEXT,
  begin_date DATE, end_date DATE, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_block_nights (
  resort TEXT, allotment_header_id BIGINT, night DATE, to_sell NUMERIC, sold NUMERIC, loaded_at TIMESTAMP DEFAULT now());
"""


def num(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def main():
    with oracle_connect() as ora, pg_connect() as pg:
        ensure_audit_table(pg)
        run_id = start_run(pg, "extract_blocks")
        try:
            with pg.cursor() as c:
                c.execute(DDL)
            pg.commit()
            with ora.cursor() as oc:
                oc.arraysize = 5000
                oc.execute(f"""SELECT h.ALLOTMENT_HEADER_ID, MAX(h.ALLOTMENT_CODE), MAX(h.DESCRIPTION), MAX(h.BOOKING_STATUS),
       TRUNC(MAX(h.BEGIN_DATE)), TRUNC(MAX(h.END_DATE))
FROM {S}.V_ANALYTICS_BLOCKS h
WHERE h.RESORT = :r AND h.INACTIVE_DATE IS NULL AND h.END_DATE >= TRUNC(SYSDATE) - 7 AND h.BEGIN_DATE < TRUNC(SYSDATE) + 400
GROUP BY h.ALLOTMENT_HEADER_ID""", r=RESORT)
                heads = oc.fetchall()
                oc.execute(f"""SELECT d.ALLOTMENT_HEADER_ID, TRUNC(d.ALLOTMENT_DATE), SUM(NVL(d.TO_SELL, 0)), SUM(NVL(d.SOLD, 0))
FROM {S}.V_ANALYTICS_BLOCK_DETAIL d
WHERE d.RESORT = :r AND d.ALLOTMENT_DATE >= TRUNC(SYSDATE) - 7 AND d.ALLOTMENT_DATE < TRUNC(SYSDATE) + 400
GROUP BY d.ALLOTMENT_HEADER_ID, TRUNC(d.ALLOTMENT_DATE)""", r=RESORT)
                nights = oc.fetchall()
            with pg.cursor() as pc:
                pc.execute("DELETE FROM staging.opera_blocks WHERE resort = %s", (RESORT,))   # not TRUNCATE: readers never wait
                pc.execute("DELETE FROM staging.opera_block_nights WHERE resort = %s", (RESORT,))
                with pc.copy("COPY staging.opera_blocks (resort, allotment_header_id, block_code, block_name, "
                             "booking_status, begin_date, end_date) FROM STDIN") as cp:
                    for r in heads:
                        cp.write_row((RESORT, num(r[0]), *[None if v is None else str(v).strip() for v in r[1:4]],
                                      r[4], r[5]))
                with pc.copy("COPY staging.opera_block_nights (resort, allotment_header_id, night, to_sell, sold) "
                             "FROM STDIN") as cp:
                    for r in nights:
                        cp.write_row((RESORT, num(r[0]), r[1], num(r[2]), num(r[3])))
            pg.commit()
            log.info("blocks: %d headers, %d block nights", len(heads), len(nights))
            finish_run(pg, run_id, "success", len(heads) + len(nights))
        except Exception as e:
            pg.rollback()
            finish_run(pg, run_id, "failed", 0, str(e)[:500])
            raise


if __name__ == "__main__":
    main()
