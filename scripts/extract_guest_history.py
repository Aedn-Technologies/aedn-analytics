"""Repeat-guest history: one row per reservation (anonymous profile number only - no names,
contact details, birth dates or card data).

Source (read-only): OPERA.RESERVATION_NAME
Target: staging.opera_reservations (full reload, safe to re-run). Runs daily from run_etl.py.

    python extract_guest_history.py              # arrivals since the setting guest_history_start (2013-01-01)
    python extract_guest_history.py --since 2019-01-01
"""
import argparse
import os
from datetime import date

from common import ORACLE_SCHEMA, ensure_audit_table, finish_run, get_logger, oracle_connect, pg_connect, start_run

TARGET = "staging.opera_reservations"
log = get_logger("extract_guest_history")
WANT = [("RESV_NAME_ID", "resv_id", "BIGINT"), ("NAME_ID", "profile_id", "BIGINT"),
        ("TRUNC_BEGIN_DATE", "arrival_date", "DATE"), ("TRUNC_END_DATE", "departure_date", "DATE"),
        ("RESV_STATUS", "status", "TEXT"), ("INSERT_DATE", "booked_at", "TIMESTAMP"),
        ("CANCELLATION_DATE", "cancelled_at", "TIMESTAMP"), ("CHANNEL", "channel", "TEXT"),
        ("GUARANTEE_CODE", "guarantee_code", "TEXT"), ("NAME_USAGE_TYPE", "name_usage_type", "TEXT"),
        ("PARENT_RESV_NAME_ID", "parent_resv_id", "BIGINT"),   # accompanying guests (usage type AG) -> main reservation
        ("CANCELLATION_REASON_CODE", "cancel_reason", "TEXT")]  # RECAP = agent (phone / e-mail), others = online


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--resort", default=os.getenv("OPERA_RESORT_RUN") or __import__("settings").default_code())
    ap.add_argument("--since", type=date.fromisoformat, help="default: setting guest_history_start (2013-01-01)")
    a = ap.parse_args()
    with oracle_connect() as ora, pg_connect() as pg:
        if a.since is None:      # history starts at the setting (older records from before the cut-off are left out)
            with pg.cursor() as c:
                c.execute("INSERT INTO hotel.forecast_settings (setting, value, note) VALUES ('guest_history_start', "
                          "'2013-01-01', 'Earliest arrival date loaded for guest history (repeat guests, loyalty)') "
                          "ON CONFLICT (setting) DO NOTHING")
                c.execute("SELECT value FROM hotel.forecast_settings WHERE setting = 'guest_history_start'")
                a.since = date.fromisoformat(c.fetchone()[0].strip())
            pg.commit()
        with ora.cursor() as oc:
            oc.execute("SELECT column_name FROM all_tab_columns WHERE owner = :o AND table_name = 'RESERVATION_NAME'",
                       o=ORACLE_SCHEMA)
            have = {r[0] for r in oc.fetchall()}
        cols = [w for w in WANT if w[0] in have]
        if not {"RESV_NAME_ID", "NAME_ID", "TRUNC_BEGIN_DATE"} <= {c[0] for c in cols}:
            raise SystemExit("RESERVATION_NAME lacks RESV_NAME_ID / NAME_ID / TRUNC_BEGIN_DATE")
        ensure_audit_table(pg)
        with pg.cursor() as c:
            c.execute(f"CREATE TABLE IF NOT EXISTS {TARGET} (resort TEXT, " +
                      ", ".join(f"{t} {typ}" for _, t, typ in WANT) + ", loaded_at TIMESTAMP DEFAULT now())")
            c.execute(f"CREATE INDEX IF NOT EXISTS ix_res_profile ON {TARGET} (resort, profile_id, arrival_date)")
            for _, t, typ in WANT:      # columns added in later versions
                c.execute(f"ALTER TABLE {TARGET} ADD COLUMN IF NOT EXISTS {t} {typ}")
        pg.commit()
        run_id = start_run(pg, "extract_guest_history", a.since, None)
        rows = 0
        try:
            with ora.cursor() as oc, pg.cursor() as pc:
                oc.arraysize = 10000
                oc.execute(f"SELECT RESORT, {', '.join(c[0] for c in cols)} FROM {ORACLE_SCHEMA}.RESERVATION_NAME "
                           f"WHERE RESORT = :r AND TRUNC_BEGIN_DATE >= :d", r=a.resort, d=a.since)
                pc.execute(f"DELETE FROM {TARGET} WHERE resort = %s", (a.resort,))
                with pc.copy(f"COPY {TARGET} (resort, {', '.join(c[1] for c in cols)}) FROM STDIN") as cp:
                    while True:
                        batch = oc.fetchmany()
                        if not batch:
                            break
                        for r in batch:
                            cp.write_row(r)
                        rows += len(batch)
            pg.commit()
            finish_run(pg, run_id, "success", rows)
            log.info("Loaded %d reservations for %s since %s", rows, a.resort, a.since)
            person_map(ora, pg, a.resort, a.since)
            with pg.cursor() as c:
                c.execute("SELECT to_regproc('reporting.refresh_guest_loyalty') IS NOT NULL")
                if c.fetchone()[0]:
                    c.execute("SELECT reporting.refresh_guest_loyalty()")
                    log.info("Guest loyalty rebuilt: %s", c.fetchone()[0])
            pg.commit()
        except BaseException as e:
            pg.rollback()
            finish_run(pg, run_id, "failed", rows, repr(e))
            raise


def person_map(ora, pg, resort, since):
    """one person, several OPERA profiles. Profiles with the same surname, first name (first word) and birthday
    (day and month) are matched INSIDE OPERA; only the profile numbers come out (staging.opera_person_map:
    profile -> lowest matching profile number). Names and birthdays never leave OPERA. Needs the DBA views
    V_ANALYTICS_GUEST and V_ANALYTICS_BIRTHDAYS (scripts 03d and 03j); without them every profile stands alone."""
    try:
        with ora.cursor() as oc:
            oc.execute("SELECT table_name FROM all_tab_columns WHERE owner = :o AND table_name IN "
                       "('V_ANALYTICS_GUEST', 'V_ANALYTICS_BIRTHDAYS') AND column_name = 'NAME_ID'", o=ORACLE_SCHEMA)
            if len({r[0] for r in oc.fetchall()}) < 2:
                log.info("Person matching skipped: needs V_ANALYTICS_GUEST and V_ANALYTICS_BIRTHDAYS")
                return
            oc.arraysize = 10000
            oc.execute(f"""SELECT NAME_ID, PERSON_ID FROM (
  SELECT g.NAME_ID, MIN(g.NAME_ID) OVER (PARTITION BY UPPER(TRIM(g.LAST)),
           REGEXP_SUBSTR(UPPER(g.FIRST), '[A-Z]+'), b.BIRTH_MMDD) AS PERSON_ID,
         COUNT(*) OVER (PARTITION BY UPPER(TRIM(g.LAST)), REGEXP_SUBSTR(UPPER(g.FIRST), '[A-Z]+'), b.BIRTH_MMDD) AS N
  FROM (SELECT DISTINCT NAME_ID FROM {ORACLE_SCHEMA}.RESERVATION_NAME
        WHERE RESORT = :r AND TRUNC_BEGIN_DATE >= :d AND NAME_ID IS NOT NULL) x
  JOIN {ORACLE_SCHEMA}.V_ANALYTICS_GUEST g ON g.NAME_ID = x.NAME_ID
  JOIN {ORACLE_SCHEMA}.V_ANALYTICS_BIRTHDAYS b ON b.NAME_ID = x.NAME_ID
  WHERE TRIM(g.LAST) IS NOT NULL AND REGEXP_SUBSTR(UPPER(g.FIRST), '[A-Z]+') IS NOT NULL)
WHERE N > 1""", r=resort, d=since)
            rows = oc.fetchall()
        with pg.cursor() as c:
            c.execute("CREATE TABLE IF NOT EXISTS staging.opera_person_map (resort TEXT, profile_id BIGINT, "
                      "person_id BIGINT, loaded_at TIMESTAMP DEFAULT now(), PRIMARY KEY (resort, profile_id))")
            c.execute("DELETE FROM staging.opera_person_map WHERE resort = %s", (resort,))
            with c.copy("COPY staging.opera_person_map (resort, profile_id, person_id) FROM STDIN") as cp:
                for name_id, person_id in rows:
                    cp.write_row((resort, name_id, person_id))
        pg.commit()
        log.info("Person matching: %d profiles belong to %d people with more than one profile",
                 len(rows), len({r[1] for r in rows}))
    except Exception as e:  # noqa: BLE001 - loyalty still works per profile
        pg.rollback()
        log.warning("Person matching skipped: %s", str(e).splitlines()[0][:200])


if __name__ == "__main__":
    main()
