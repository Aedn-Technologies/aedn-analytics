"""Stage 9: reservations on the books (past and future) -> PostgreSQL, for forecasting and pace.

One row per reservation room-night (OPERA daily element) with when it was booked and when
(if ever) it was cancelled. From this we can rebuild "what was on the books on any past date",
which drives pickup, pace vs last year and the occupancy forecast.

Source (read-only): RESERVATION_DAILY_ELEMENTS + RESERVATION_DAILY_ELEMENT_NAME + RESERVATION_NAME
Target: staging.opera_room_nights  (delete-and-reload by stay date, safe to re-run)
No guest names or personal data are read.

    python extract_otb.py --check            # first run: show what OPERA holds, load nothing
    python extract_otb.py                    # stay dates from 400 days ago to future_days ahead (730)
    python extract_otb.py --future-only      # today .. +future_days (fast; used for intraday refresh)
"""
import argparse
import os
from datetime import date, timedelta

from common import (ORACLE_SCHEMA, ensure_audit_table, finish_run, get_logger, oracle_connect,
                    pg_connect, start_run)

TARGET = "staging.opera_room_nights"
log = get_logger("extract_otb")

DDL = f"""
CREATE TABLE IF NOT EXISTS {TARGET} (
  resort          TEXT NOT NULL,
  stay_date       DATE NOT NULL,
  el_seq          BIGINT NOT NULL,
  resv_name_id    BIGINT,
  status          TEXT,
  rooms           NUMERIC,
  room_category   TEXT,
  room_class      TEXT,
  market_code     TEXT,
  source_code     TEXT,
  channel         TEXT,
  rate_code       TEXT,
  room_revenue    NUMERIC,
  day_use_yn      TEXT,
  booked_at       TIMESTAMP,
  cancelled_at    TIMESTAMP,
  arrival_date    DATE,
  departure_date  DATE,
  room            TEXT,
  pseudo_yn       TEXT,
  guarantee_code  TEXT,
  block_id        BIGINT,
  persons         NUMERIC,
  profile_id      BIGINT,
  agent_id        BIGINT,
  company_id      BIGINT,
  etl_run_id      BIGINT,
  loaded_at       TIMESTAMP DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_room_nights_stay ON {TARGET} (resort, stay_date);
ALTER TABLE {TARGET} ADD COLUMN IF NOT EXISTS room TEXT, ADD COLUMN IF NOT EXISTS pseudo_yn TEXT,
  ADD COLUMN IF NOT EXISTS guarantee_code TEXT, ADD COLUMN IF NOT EXISTS block_id BIGINT, ADD COLUMN IF NOT EXISTS persons NUMERIC,
  ADD COLUMN IF NOT EXISTS profile_id BIGINT, ADD COLUMN IF NOT EXISTS agent_id BIGINT,
  ADD COLUMN IF NOT EXISTS company_id BIGINT;
CREATE INDEX IF NOT EXISTS ix_room_nights_booked ON {TARGET} (resort, booked_at);
"""
COLS = ["resort", "stay_date", "el_seq", "resv_name_id", "status", "rooms", "room_category", "room_class",
        "market_code", "source_code", "channel", "rate_code", "room_revenue", "day_use_yn", "booked_at",
        "cancelled_at", "arrival_date", "departure_date", "room", "pseudo_yn", "guarantee_code", "block_id", "persons", "profile_id",
        "agent_id", "company_id"]


def table_columns(ora, table):
    with ora.cursor() as cur:
        cur.execute("SELECT column_name FROM all_tab_columns WHERE owner = :o AND table_name = :t",
                    o=ORACLE_SCHEMA, t=table)
        return {r[0] for r in cur.fetchall()}


def build_select(ora):
    rde = table_columns(ora, "RESERVATION_DAILY_ELEMENTS")
    rden = table_columns(ora, "RESERVATION_DAILY_ELEMENT_NAME")
    rn = table_columns(ora, "RESERVATION_NAME")
    room_tbl = table_columns(ora, "ROOM")
    for name, cols, need in [("RESERVATION_DAILY_ELEMENTS", rde, {"RESORT", "RESERVATION_DATE", "RESV_DAILY_EL_SEQ"}),
                             ("RESERVATION_DAILY_ELEMENT_NAME", rden, {"RESORT", "RESERVATION_DATE", "RESV_DAILY_EL_SEQ", "RESV_NAME_ID"}),
                             ("RESERVATION_NAME", rn, {"RESORT", "RESV_NAME_ID", "INSERT_DATE"})]:
        if not cols:
            raise SystemExit(f"{name} is not readable - check the SELECT grant for OPERA_ANALYTICS_RO.")
        if need - cols:
            raise SystemExit(f"{name} lacks {sorted(need - cols)}. Columns available: {sorted(cols)}")

    def pick(alias, cols, options, fallback, agg="MAX"):
        for c in options:
            if c in cols:
                return f"{agg}({alias}.{c})" if agg else f"{alias}.{c}"
        return fallback

    used = {
        "status": pick("e", rde, ["RESV_STATUS"], pick("n", rn, ["RESV_STATUS"], "CAST(NULL AS VARCHAR2(20))")),
        "rooms": pick("e", rde, ["QUANTITY"], "1"),
        "room_category": pick("e", rde, ["ROOM_CATEGORY_LABEL", "ROOM_CATEGORY"], "CAST(NULL AS VARCHAR2(20))"),
        "room_class": pick("e", rde, ["ROOM_CLASS"], "CAST(NULL AS VARCHAR2(20))"),
        "market_code": pick("e", rde, ["MARKET_CODE"], "CAST(NULL AS VARCHAR2(20))"),
        "source_code": pick("e", rde, ["SOURCE_CODE", "ORIGIN_OF_BOOKING"], "CAST(NULL AS VARCHAR2(20))"),
        "channel": pick("n", rn, ["CHANNEL"], "CAST(NULL AS VARCHAR2(40))"),
        "rate_code": pick("dn", rden, ["RATE_CODE"], "CAST(NULL AS VARCHAR2(20))"),
        # NET_ROOM_AMT is only filled at night audit; future nights carry the booked rate in SHARE_AMOUNT
        "room_revenue": "SUM(COALESCE(" + ", ".join(
            [f"NULLIF(dn.{c}, 0)" for c in ("NET_ROOM_AMT", "SHARE_AMOUNT", "BASE_RATE_AMOUNT") if c in rden] + ["0"]) + "))",
        "day_use_yn": pick("e", rde, ["DAY_USE_YN"], "'N'"),
        "booked_at": "MIN(n.INSERT_DATE)",
        "cancelled_at": pick("e", rde, ["CANCELLATION_DATE"], pick("n", rn, ["CANCELLATION_DATE"], "CAST(NULL AS DATE)")),
        "arrival_date": pick("n", rn, ["TRUNC_BEGIN_DATE", "BEGIN_DATE"], "CAST(NULL AS DATE)", "MIN"),
        "departure_date": pick("n", rn, ["TRUNC_END_DATE", "END_DATE"], "CAST(NULL AS DATE)"),
        "room": pick("e", rde, ["ROOM"], "CAST(NULL AS VARCHAR2(20))"),
        "pseudo_yn": ("MAX(rm.PSEUDO_YN)" if "PSEUDO_YN" in room_tbl and "ROOM" in rde
                      else "CAST(NULL AS VARCHAR2(1))"),
    }
    used["guarantee_code"] = pick("n", rn, ["GUARANTEE_CODE"], "CAST(NULL AS VARCHAR2(20))")
    used["block_id"] = pick("e", rde, ["ALLOTMENT_HEADER_ID", "BLOCK_ID"], "CAST(NULL AS NUMBER)")
    used["persons"] = ("SUM(" + " + ".join(f"NVL(dn.{c}, 0)" for c in ("ADULTS", "CHILDREN") if c in rden) + ")"
                       if {"ADULTS", "CHILDREN"} & rden else "CAST(NULL AS NUMBER)")
    used["profile_id"] = pick("n", rn, ["NAME_ID"], "CAST(NULL AS NUMBER)", "MIN")  # anonymous profile number only
    # travel agent / company profile numbers (business accounts, not guests)
    # per-night profile links live on RESERVATION_DAILY_ELEMENT_NAME on this install (header as fallback)
    used["agent_id"] = pick("dn", rden, ["TRAVEL_AGENT_ID"], pick("n", rn, ["TRAVEL_AGENT_ID"], "CAST(NULL AS NUMBER)"))
    used["company_id"] = pick("dn", rden, ["COMPANY_ID"], pick("n", rn, ["COMPANY_ID"], "CAST(NULL AS NUMBER)"))
    room_join = (f"LEFT JOIN {ORACLE_SCHEMA}.ROOM rm ON rm.RESORT = e.RESORT AND rm.ROOM = e.ROOM"
                 if "PSEUDO_YN" in room_tbl and "ROOM" in rde else "")
    sql = f"""
SELECT e.RESORT AS c_resort, TRUNC(e.RESERVATION_DATE) AS c_date, e.RESV_DAILY_EL_SEQ AS c_seq,
       MIN(dn.RESV_NAME_ID) AS c_rid, {used['status']} AS c_status, {used['rooms']} AS c_rooms,
       {used['room_category']} AS c_cat, {used['room_class']} AS c_class, {used['market_code']} AS c_mkt,
       {used['source_code']} AS c_src, {used['channel']} AS c_chn, {used['rate_code']} AS c_rate,
       {used['room_revenue']} AS c_rev, {used['day_use_yn']} AS c_day, {used['booked_at']} AS c_booked,
       {used['cancelled_at']} AS c_canc, {used['arrival_date']} AS c_arr, {used['departure_date']} AS c_dep,
       {used['room']} AS c_room, {used['pseudo_yn']} AS c_pseudo,
       {used['guarantee_code']} AS c_gtd, {used['block_id']} AS c_block, {used['persons']} AS c_persons,
       {used['profile_id']} AS c_profile, {used['agent_id']} AS c_agent, {used['company_id']} AS c_company
FROM {ORACLE_SCHEMA}.RESERVATION_DAILY_ELEMENTS e
JOIN {ORACLE_SCHEMA}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = e.RESORT AND dn.RESV_DAILY_EL_SEQ = e.RESV_DAILY_EL_SEQ
 AND dn.RESERVATION_DATE = e.RESERVATION_DATE
JOIN {ORACLE_SCHEMA}.RESERVATION_NAME n
  ON n.RESORT = dn.RESORT AND n.RESV_NAME_ID = dn.RESV_NAME_ID
{room_join}
WHERE e.RESORT = :resort AND e.RESERVATION_DATE >= :d1 AND e.RESERVATION_DATE < :d2
GROUP BY e.RESORT, TRUNC(e.RESERVATION_DATE), e.RESV_DAILY_EL_SEQ"""
    missing = [k for k, v in used.items()
               if v.startswith("CAST(NULL") or v in ("1", "'N'") or v == "SUM(COALESCE(0))"]
    return sql, missing


def check(ora, resort):
    """Show statuses and room classes for the next 14 nights so the forecast rules can be confirmed."""
    sql, missing = build_select(ora)
    print("Fields not available on this install (left empty):", ", ".join(missing) or "none")
    today = date.today()
    with ora.cursor() as cur:
        cur.execute(f"SELECT c_status, c_class, COUNT(*), SUM(c_rooms) FROM ({sql}) "
                    f"GROUP BY c_status, c_class ORDER BY 4 DESC NULLS LAST",
                    resort=resort, d1=today, d2=today + timedelta(days=14))
        print(f"\nNext 14 nights for {resort}: status / room class / room-nights")
        for st, rc, n, rooms in cur.fetchall():
            print(f"  {str(st):<14} {str(rc):<10} {n:>7} elements {rooms or 0:>8} room-nights")
    print("\nSend me this list: it confirms which statuses count as 'on the books'.")


def future_days():
    """v9.2: how far ahead to copy bookings - the warehouse setting future_days (730 = two years); was a fixed 365,
    so a dashboard in December could not show anything past December of the next year."""
    try:
        with pg_connect() as pg, pg.cursor() as c:
            c.execute("SELECT value FROM hotel.forecast_settings WHERE setting = 'future_days'")
            row = c.fetchone()
            return max(30, int(row[0])) if row else 730
    except Exception:  # noqa: BLE001 - table not there yet (first install): the default
        return 730


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--resort", default=os.getenv("OPERA_RESORT_RUN") or __import__("settings").default_code())
    ap.add_argument("--past-days", type=int, default=400)
    ap.add_argument("--future-days", type=int, default=None,
                    help="nights ahead (default: hotel.forecast_settings future_days, 730)")
    ap.add_argument("--future-only", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if not a.resort:
        raise SystemExit("No property set up - run the setup wizard, or pass --resort.")

    if a.future_days is None:
        a.future_days = future_days()
    today = date.today()
    d_from = today if a.future_only else today - timedelta(days=a.past_days)
    d_to = today + timedelta(days=a.future_days)

    with oracle_connect() as ora:
        if a.check:
            check(ora, a.resort)
            return
        sql, missing = build_select(ora)
        if missing:
            log.info("Fields not available on this install (left empty): %s", ", ".join(missing))
        with pg_connect() as pg:
            ensure_audit_table(pg)
            with pg.cursor() as c:
                c.execute(DDL)
            pg.commit()
            run_id = start_run(pg, "extract_otb_future" if a.future_only else "extract_otb", d_from, d_to)
            rows = 0
            try:
                with ora.cursor() as oc, pg.cursor() as pc:
                    oc.arraysize = 5000
                    oc.prefetchrows = 5001
                    oc.execute(sql, resort=a.resort, d1=d_from, d2=d_to + timedelta(days=1))
                    pc.execute(f"DELETE FROM {TARGET} WHERE resort = %s AND stay_date BETWEEN %s AND %s",
                               (a.resort, d_from, d_to))
                    deleted = pc.rowcount
                    with pc.copy(f"COPY {TARGET} ({', '.join(COLS)}, etl_run_id) FROM STDIN") as cp:
                        while True:
                            batch = oc.fetchmany()
                            if not batch:
                                break
                            for r in batch:
                                cp.write_row((*r, run_id))
                            rows += len(batch)
                pg.commit()
                finish_run(pg, run_id, "success", rows)
                log.info("Run %s: %s %s to %s - replaced %d rows with %d", run_id, a.resort, d_from, d_to, deleted, rows)
            except BaseException as e:
                pg.rollback()
                finish_run(pg, run_id, "failed", rows, repr(e))
                log.error("Run %s failed: %r", run_id, e)
                raise


if __name__ == "__main__":
    main()
