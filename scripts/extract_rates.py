"""Rate codes and their prices: copies OPERA's rate code set-up into the warehouse, read-only.

Sources (read-only):
  RATE_HEADER   rate codes and their settings (granted in 8.x, dba_kit/02_grants_and_views.sql)
  RATE_SET      seasons of each rate code with their prices (AMOUNT_1 = 1 adult ... ADULT_CHARGE)
                                                                (DBA script dba_kit/02_grants_and_views.sql)
  room types of each season: the OPERA table that links RATE_SET_ID to room types (found by its columns;
                DBA script dba_kit/02_grants_and_views.sql grants it). Older OPERA versions call it RATE_DETAIL.
Targets: staging.opera_rate_codes, staging.opera_rate_sets, staging.opera_rate_details (full reload, safe to re-run).

OPERA versions name some columns differently, so every readable column is kept as it is (JSON, no text or binary
columns over 4000 characters); the reports pick the names they know. Rate tables hold no guest data.
Seasons ending more than 400 days ago are left out. Runs daily from run_etl.py and from Apply update.

    python extract_rates.py
"""
import json
import os
from datetime import date, datetime
from decimal import Decimal

from common import ORACLE_SCHEMA as S, ensure_audit_table, finish_run, get_logger, oracle_connect, pg_connect, start_run

import settings as APPSET  # v9
RESORT = os.getenv("OPERA_RESORT_RUN") or APPSET.default_code()   # run_etl sets it for each property
log = get_logger("extract_rates")
SKIP_TYPES = ("LONG", "LONG RAW", "CLOB", "NCLOB", "BLOB", "BFILE", "RAW", "XMLTYPE")

DDL = """
CREATE TABLE IF NOT EXISTS staging.opera_rate_codes (
  resort TEXT, rate_code TEXT, attrs JSONB, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_rate_sets (
  resort TEXT, rate_set_id BIGINT, rate_code TEXT, begin_date DATE, end_date DATE, attrs JSONB,
  loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_rate_details (
  resort TEXT, rate_set_id BIGINT, attrs JSONB, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_rate_categories (
  resort TEXT, kind TEXT, attrs JSONB, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_rate_restrictions (
  resort TEXT, restriction_date DATE, attrs JSONB, loaded_at TIMESTAMP DEFAULT now());
CREATE INDEX IF NOT EXISTS ix_opera_rate_restrictions ON staging.opera_rate_restrictions (resort, restriction_date);
CREATE INDEX IF NOT EXISTS ix_opera_rate_sets ON staging.opera_rate_sets (resort, rate_code, begin_date);
CREATE INDEX IF NOT EXISTS ix_opera_rate_details ON staging.opera_rate_details (resort, rate_set_id);
"""


def columns(oc, table):
    oc.execute("SELECT column_name, data_type FROM all_tab_columns WHERE owner = :o AND table_name = :t "
               "ORDER BY column_id", o=S, t=table)
    cols = [(c, t) for c, t in oc.fetchall()]
    if not cols:
        return None
    try:
        oc.execute(f'SELECT 1 FROM {S}."{table}" WHERE 1 = 0')
        oc.fetchall()
    except Exception:  # noqa: BLE001 - visible but not granted
        return None
    return [c for c, t in cols if not any(t.upper().startswith(x) for x in SKIP_TYPES)]


def first_readable(oc, names):
    for t in names:
        cols = columns(oc, t)
        if cols:
            return t, cols
    return None, None


def restriction_table(oc):
    """OPERA's rate restrictions (closed, closed to arrival, min / max stay ...). On this OPERA they are in
    RESERVATION_RESTRICTIONS (no guest data despite the name; granted by dba_kit/02_grants_and_views.sql). Other names are tried after it."""
    return first_readable(oc, ["RESERVATION_RESTRICTIONS", "RESV_RESTRICTION_VW", "RESTRICTIONS"])


def room_type_table(oc):
    """The readable OPERA table that links a season (RATE_SET_ID) to room types: RATE_DETAIL on some versions, another
    name on others. Picked by its columns, never a reservation or profile table."""
    oc.execute("""SELECT table_name FROM all_tab_columns WHERE owner = :o AND column_name = 'RATE_SET_ID'
                  AND table_name <> 'RATE_SET' AND table_name NOT LIKE 'RESERVATION%' AND table_name NOT LIKE 'NAME%'
                  AND table_name IN (SELECT table_name FROM all_tab_columns WHERE owner = :o
                                     AND (column_name LIKE 'ROOM_TYPE%' OR column_name LIKE 'ROOM_CATEGOR%'
                                          OR column_name LIKE 'ROOM_CLASS%'))
                  ORDER BY CASE WHEN table_name = 'RATE_SET_ROOM_CATEGORIES' THEN 0 WHEN table_name = 'RATE_DETAIL' THEN 1
                                WHEN table_name LIKE 'RATE%ROOM%' THEN 2 ELSE 3 END,
                           table_name""", o=S)
    for (t,) in oc.fetchall():
        cols = columns(oc, t)
        if cols:
            return t, cols
    return None, None


def _json(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()[:10] if not isinstance(v, datetime) or (v.hour, v.minute, v.second) == (0, 0, 0) \
            else v.isoformat(sep=" ")
    if isinstance(v, Decimal):
        return float(v)
    return v


def fetch(oc, table, cols, where, **binds):
    oc.arraysize = 5000
    sel = ", ".join(f'"{c}"' for c in cols)
    binds = {k: v for k, v in binds.items() if f":{k}" in where}   # an unused bind is an Oracle error
    oc.execute(f'SELECT {sel} FROM {S}."{table}" {where}', **binds)
    for row in oc:
        yield {c: _json(v) for c, v in zip(cols, row) if v is not None}


def d(v):
    return date.fromisoformat(str(v)[:10]) if v else None


def main():
    with oracle_connect() as ora, ora.cursor() as oc:
        h_cols, s_cols = columns(oc, "RATE_HEADER"), columns(oc, "RATE_SET")
        d_table, d_cols = room_type_table(oc)
        cat_table, cat_cols = first_readable(oc, ["RATE_CATEGORY", "RESORT_RATE_CATEGORY", "RATE_CATEGORIES"])
        cls_table, cls_cols = first_readable(oc, ["RATE_CLASSES", "RATE_CLASS", "RESORT_RATE_CLASSES"])   # with DESCRIPTION first
        r_table, r_cols = restriction_table(oc)
        rc_table, rc_cols = first_readable(oc, ["RESTRICTION_CODES"])
        if not h_cols:
            log.warning("RATE_HEADER is not readable - ask the DBA to run dba_kit/02_grants_and_views.sql.")
            return
        if not s_cols:
            log.warning("RATE_SET not readable yet - rate codes copied without prices. Ask the DBA to run "
                        "dba_kit/02_grants_and_views.sql on the OPERA server.")
        elif not d_cols:
            log.warning("No readable table links seasons to room types - prices copied without room types. Ask the DBA "
                        "to run dba_kit/02_grants_and_views.sql on the OPERA server.")
        else:
            log.info("Room types of each season read from %s", d_table)
        with pg_connect() as pg:
            ensure_audit_table(pg)
            with pg.cursor() as c:
                c.execute(DDL)
            pg.commit()
            run_id = start_run(pg, "extract_rates")
            n = [0, 0, 0]
            try:
                with pg.cursor() as pc:
                    hw = "WHERE RESORT = :r" if "RESORT" in h_cols else ""
                    pc.execute("DELETE FROM staging.opera_rate_codes WHERE resort = %s", (RESORT,))
                    with pc.copy("COPY staging.opera_rate_codes (resort, rate_code, attrs) FROM STDIN") as cp:
                        for r in fetch(oc, "RATE_HEADER", h_cols, hw, r=RESORT):
                            if r.get("RATE_CODE"):
                                cp.write_row((RESORT, r["RATE_CODE"], json.dumps(r)))
                                n[0] += 1
                    pc.execute("DELETE FROM staging.opera_rate_sets WHERE resort = %s", (RESORT,))
                    pc.execute("DELETE FROM staging.opera_rate_details WHERE resort = %s", (RESORT,))
                    if s_cols and "RATE_SET_ID" in s_cols:
                        sw = ["1 = 1"]
                        if "RESORT" in s_cols:
                            sw.append("RESORT = :r")
                        if "END_DATE" in s_cols:
                            sw.append("END_DATE >= TRUNC(SYSDATE) - 400")
                        sw = " AND ".join(sw)
                        with pc.copy("COPY staging.opera_rate_sets (resort, rate_set_id, rate_code, begin_date, end_date, "
                                     "attrs) FROM STDIN") as cp:
                            for r in fetch(oc, "RATE_SET", s_cols, f"WHERE {sw}", r=RESORT):
                                cp.write_row((RESORT, r.get("RATE_SET_ID"), r.get("RATE_CODE"), d(r.get("BEGIN_DATE")),
                                              d(r.get("END_DATE")), json.dumps(r)))
                                n[1] += 1
                        if d_cols:
                            dw = f'WHERE RATE_SET_ID IN (SELECT RATE_SET_ID FROM {S}."RATE_SET" WHERE {sw})'
                            if "RESORT" in d_cols:
                                dw += " AND RESORT = :r"
                            with pc.copy("COPY staging.opera_rate_details (resort, rate_set_id, attrs) FROM STDIN") as cp:
                                for r in fetch(oc, d_table, d_cols, dw, r=RESORT):
                                    r["_TABLE"] = d_table
                                    cp.write_row((RESORT, r.get("RATE_SET_ID"), json.dumps(r)))
                                    n[2] += 1
                    # rate classes and categories (names), restrictions for the next 400 days
                    pc.execute("DELETE FROM staging.opera_rate_categories WHERE resort = %s", (RESORT,))
                    with pc.copy("COPY staging.opera_rate_categories (resort, kind, attrs) FROM STDIN") as cp:
                        for kind, t, cols in (("category", cat_table, cat_cols), ("class", cls_table, cls_cols),
                                              ("restriction", rc_table, rc_cols)):
                            if cols:
                                w = "WHERE RESORT = :r" if "RESORT" in cols else ""
                                for r in fetch(oc, t, cols, w, r=RESORT):
                                    cp.write_row((RESORT, kind, json.dumps(r)))
                                    n.append(1)
                    pc.execute("DELETE FROM staging.opera_rate_restrictions WHERE resort = %s", (RESORT,))
                    if r_cols:
                        log.info("Restrictions read from %s", r_table)
                        with pc.copy("COPY staging.opera_rate_restrictions (resort, restriction_date, attrs) "
                                     "FROM STDIN") as cp:
                            if "RESTRICTION_DATE" in r_cols and "BEGIN_DATE" not in r_cols:
                                rw = ("WHERE RESORT = :r AND RESTRICTION_DATE >= TRUNC(SYSDATE) - 1 "
                                      "AND RESTRICTION_DATE < TRUNC(SYSDATE) + 400")
                            else:   # date ranges: the warehouse view spreads them over the nights
                                rw = ("WHERE RESORT = :r AND BEGIN_DATE < TRUNC(SYSDATE) + 400"
                                      + (" AND (END_DATE IS NULL OR END_DATE >= TRUNC(SYSDATE) - 1)" if "END_DATE" in r_cols else "")
                                      + (" AND INACTIVE_DATE IS NULL" if "INACTIVE_DATE" in r_cols else ""))
                            for r in fetch(oc, r_table, r_cols, rw, r=RESORT):
                                r["_TABLE"] = r_table
                                cp.write_row((RESORT, d(r.get("RESTRICTION_DATE")), json.dumps(r)))
                                n.append(1)
                    else:
                        log.warning("Rate restrictions not readable - ask the DBA to run dba_kit/02_grants_and_views.sql.")
                pg.commit()
                msg = (f"{n[0]} rate codes, {n[1]} seasons with prices, {n[2]} season room-type lines, "
                       f"{len(n) - 3} categories / classes / restrictions copied")
                finish_run(pg, run_id, "success", n[0] + n[1] + n[2] + len(n) - 3, msg)
                log.info(msg)
                print(msg)
            except BaseException as e:
                pg.rollback()
                finish_run(pg, run_id, "failed", n[0] + n[1] + n[2], repr(e))
                raise


if __name__ == "__main__":
    main()
