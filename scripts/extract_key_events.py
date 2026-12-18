"""Room key history: copies key events from OPERA's activity log into Analytics, every refresh.

Source (read-only): OPERA.RESERVATION_ACTION, the entries OPERA writes when a key is cut through the Visionline VCT
door-lock interface (DLS): KEY CREATE, KEY DUPLICATE (module OF_KEYS), KEY MODIFY (reservation edit) and KEY MOVED
(room move). Confirmed in the check of 28-Nov-2026. The old interface table (IFC_ACT_TABLE) held only 2013 messages.

ONLY the property being loaded, ONLY events from the setting key_data_start (2018-01-01). OPERA itself keeps its activity log for a limited
time, so the copy is what keeps the longer history; housekeeping.py removes events older than key_log_keep_days.

NO GUEST NAMES: OPERA's description text is never stored. The room, number of keys, encoder and valid-until time
are picked out of it; only those fields are kept, with when, OPERA user and workstation.

    python extract_key_events.py           copy new key events
    python extract_key_events.py --check   show how OPERA words its key entries (words masked) and what is picked out
"""
import hashlib
import os
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta

from common import ORACLE_SCHEMA as S, ensure_audit_table, finish_run, get_logger, oracle_connect, pg_connect, start_run

TARGET = "staging.opera_key_events"
TYPES = ("KEY CREATE", "KEY DUPLICATE", "KEY MODIFY", "KEY MOVED")
log = get_logger("extract_key_events")

DDL = f"""
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'staging'
             AND table_name = 'opera_key_events' AND column_name = 'event_id') THEN
    DROP TABLE staging.opera_key_events CASCADE;
  END IF;
END $$;
CREATE TABLE IF NOT EXISTS {TARGET} (
  resort TEXT NOT NULL, action_key TEXT NOT NULL, command TEXT NOT NULL, business_date DATE, event_at TIMESTAMP,
  resv_name_id BIGINT, room TEXT, n_keys INT, encoder TEXT, valid_until TIMESTAMP, station TEXT, login_name TEXT,
  first_seen TIMESTAMP NOT NULL DEFAULT now(), PRIMARY KEY (resort, action_key));
CREATE INDEX IF NOT EXISTS ix_key_events_at ON {TARGET} (event_at);
CREATE TABLE IF NOT EXISTS hotel.key_commands (command TEXT PRIMARY KEY, label TEXT NOT NULL);
DELETE FROM hotel.key_commands WHERE command IN ('0201', '0202', '0301', '0302');
INSERT INTO hotel.key_commands VALUES ('KEY CREATE', 'New key'), ('KEY DUPLICATE', 'Duplicate key'),
  ('KEY MODIFY', 'Key changed'), ('KEY MOVED', 'Key moved (room move)') ON CONFLICT (command) DO NOTHING;
INSERT INTO hotel.forecast_settings (setting, value, note) VALUES ('key_data_start', '2018-01-01',
  'Room key events older than this are not kept') ON CONFLICT (setting) DO NOTHING;
DO $$ BEGIN
  IF to_regclass('reporting.v_key_events') IS NULL THEN
    CREATE VIEW reporting.v_key_events AS
    SELECT resort, command, business_date, event_at, room, n_keys, encoder, valid_until, station, login_name, first_seen
    FROM {TARGET};
    GRANT SELECT ON reporting.v_key_events, hotel.key_commands TO metabase_user;
  END IF;
END $$;
"""

# Fields picked out of OPERA's description (upper-cased). The description itself is never stored.
ROOM = re.compile(r"\bROOM(?:\s*(?:NO\.?|NUMBER|NUM|#))?\s*[:=]?\s*([0-9][0-9A-Z]{0,5}|[A-Z]{1,2}[0-9]{2,5})\b")
NKEYS = [re.compile(p) for p in (r"(?:NUMBER|NO\.?|NUM|#)\s*OF\s*KEYS?\s*[:=]?\s*(\d{1,2})\b",
                                 r"\bKEYS?\s*(?:COUNT|QTY|QUANTITY)?\s*[:=]\s*(\d{1,2})\b",
                                 r"\b(\d{1,2})\s+(?:NEW\s+|DUPLICATE\s+)?KEYS?\b",
                                 r"\bKEYS\s+(\d{1,2})\b")]
ENCODER = re.compile(r"\bENC(?:ODER)?\s*(?:NO\.?|ID|#|NAME)?\s*[:=]?\s*([0-9A-Z][0-9A-Z_.\-]{0,19})\b")
VALID = re.compile(r"\b(?:EXPIR\w*|VALID(?:\s+(?:UNTIL|TO|THRU|THROUGH))?|CHECK\s*OUT|DEPARTURE)\s*(?:DATE)?\s*[:=]?\s*"
                   r"(\d{1,4}[-/.](?:\d{1,2}|[A-Z]{3})[-/.]\d{2,4})(?:\s+(\d{1,2}:\d{2}))?")
DATE_FORMATS = ("%d-%b-%y", "%d-%b-%Y", "%m/%d/%Y", "%m/%d/%y", "%d/%m/%Y", "%Y-%m-%d", "%d.%m.%Y", "%d-%m-%Y")
WORDS = set("""ROOM NO NUMBER NUM OF KEY KEYS ENCODER ENC NEW DUPLICATE CREATE CREATED MODIFY MODIFIED MOVED MOVE FROM TO
EXPIRY EXPIRES EXPIRATION VALID UNTIL THRU DATE TIME TYPE STATION WORKSTATION ADDITIONAL OPTION OPTIONS CARD CARDS ON
FOR AND WITH DEPARTURE ARRIVAL CHECK OUT IN YES Y N MADE ISSUED ENCODED COMMON AREA AREAS ACCESS AUTHORIZATION PERSONAL
COUNT QTY DOOR LOCK OLD MOBILE RFID SUCCESS SUCCESSFUL FAILED FAIL ERROR CANCEL CANCELLED REQUEST REQUESTED BY THE A
JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC AM PM""".split())


def pick(desc):
    d = (desc or "").upper()
    room = ROOM.search(d)
    n = next((m for m in (rx.search(d) for rx in NKEYS) if m), None)
    enc = ENCODER.search(d)
    valid = None
    v = VALID.search(d)
    if v:
        for f in DATE_FORMATS:
            try:
                valid = datetime.strptime(v.group(1), f)
                if v.group(2):
                    h, mi = v.group(2).split(":")
                    valid = valid.replace(hour=int(h), minute=int(mi))
                break
            except ValueError:
                continue
    return (room.group(1) if room else None, int(n.group(1)) if n else None,
            enc.group(1) if enc else None, valid)


def shape(desc):
    """The description with digits as 9 and every word not in the key vocabulary as '~' (so no names show)."""
    d = re.sub(r"[0-9]", "9", (desc or "").upper())
    return re.sub(r"[A-Z][A-Z']*", lambda m: m.group(0) if m.group(0) in WORDS else "~", d)[:150]


def fetch(ora, resort, since):
    with ora.cursor() as oc:
        oc.execute(f"SELECT COUNT(*) FROM all_tab_columns WHERE owner = :o AND table_name = 'V_ANALYTICS_USERS' "
                   "AND column_name IN ('APP_USER_ID', 'APP_USER')", o=S)
        users = oc.fetchone()[0] == 2
        ujoin = f"LEFT JOIN {S}.V_ANALYTICS_USERS u ON u.APP_USER_ID = a.INSERT_USER" if users else ""
        uname = "NVL(u.APP_USER, 'User ' || a.INSERT_USER)" if users else "'User ' || a.INSERT_USER"
        oc.execute(f"""SELECT a.ROOT_RESV_NAME_ID, a.ACTION_TYPE, TRUNC(a.BUSINESS_DATE), a.INSERT_DATE, a.INSERT_USER,
       a.MACHINE, a.ACTION_DESCRIPTION, {uname},
       (SELECT MAX(e.ROOM) FROM {S}.RESERVATION_DAILY_ELEMENT_NAME dn
          JOIN {S}.RESERVATION_DAILY_ELEMENTS e ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ
                                              AND e.RESERVATION_DATE = dn.RESERVATION_DATE
         WHERE dn.RESORT = a.RESORT AND dn.RESV_NAME_ID = a.ROOT_RESV_NAME_ID
           AND TRUNC(dn.RESERVATION_DATE) = TRUNC(a.BUSINESS_DATE)) AS ROOM_THAT_NIGHT
FROM {S}.RESERVATION_ACTION a
{ujoin}
WHERE a.RESORT = :r AND a.ACTION_TYPE LIKE 'KEY%' AND a.BUSINESS_DATE >= TRUNC(:since) - 1
  AND a.INSERT_DATE >= :since""",
                   r=resort, since=since)
        rows = []
        for r in oc.fetchall():
            typ = " ".join((r[1] or "").upper().split())
            if typ in TYPES:
                rows.append((r[0], typ) + tuple(r[2:]))
        return rows


def check(ora, resort):
    with ora.cursor() as oc:      # every activity type that mentions KEY, as OPERA stores it (spaces shown as _)
        print(f"[step 1/2] Reading key activity types from OPERA ({datetime.now():%H:%M:%S})", flush=True)
        oc.execute(f"SELECT REPLACE(ACTION_TYPE, ' ', '_'), COUNT(*) FROM {S}.RESERVATION_ACTION WHERE RESORT = :r "
                   "AND ACTION_TYPE LIKE 'KEY%' AND BUSINESS_DATE >= TRUNC(SYSDATE) - 31 AND INSERT_DATE >= SYSDATE - 30 "
                   "GROUP BY ACTION_TYPE ORDER BY 2 DESC", r=resort)
        print("Activity types with KEY in OPERA, last 30 days:")
        for t, n in oc.fetchall():
            print(f"  {t!r:<30}{n:>6}")
        print()
    print(f"[step 2/2] Reading the key entries ({datetime.now():%H:%M:%S})", flush=True)
    rows = fetch(ora, resort, datetime.now() - timedelta(days=30))
    print(f"{len(rows)} key entries for {resort} in the last 30 days (OPERA activity log)\n")
    for t, n in Counter(r[1] for r in rows).most_common():
        print(f"  {t:<15}{n:>6}")
    got = [pick(r[6]) for r in rows]
    n = len(rows) or 1
    print(f"\nPicked out of the description: room {sum(1 for g in got if g[0]) * 100 // n}%, "
          f"number of keys {sum(1 for g in got if g[1] is not None) * 100 // n}%, "
          f"encoder {sum(1 for g in got if g[2]) * 100 // n}%, valid until {sum(1 for g in got if g[3]) * 100 // n}%; "
          f"room from the reservation {sum(1 for r in rows if r[8]) * 100 // n}%, "
          f"workstation {sum(1 for r in rows if r[5]) * 100 // n}%")
    print("\nHow OPERA words them (digits shown as 9, other words as ~; no names):")
    for (t, sh), c in Counter((r[1], shape(r[6])) for r in rows).most_common(20):
        print(f"  {c:>5}  {t:<14} {sh}")


def main():
    resort = os.getenv("OPERA_RESORT_RUN") or __import__("settings").default_code()
    with oracle_connect() as ora, pg_connect() as pg:
        if "--check" in sys.argv:
            return check(ora, resort)
        ensure_audit_table(pg)
        with pg.cursor() as c:
            c.execute(DDL)
            c.execute("SELECT value FROM hotel.forecast_settings WHERE setting = 'key_data_start'")
            start = date.fromisoformat(c.fetchone()[0].strip())
            c.execute(f"DELETE FROM {TARGET} WHERE resort <> %s OR event_at < %s", (resort, start))
            if c.rowcount:
                log.info("Removed %d stored key events older than %s or not from %s", c.rowcount, start, resort)
            c.execute(f"SELECT MAX(event_at) FROM {TARGET} WHERE resort = %s", (resort,))
            last = c.fetchone()[0]
        pg.commit()
        since = max(datetime.combine(start, datetime.min.time()), (last - timedelta(days=2)) if last else datetime.min)
        run_id = start_run(pg, "extract_key_events")
        new = 0
        try:
            print(f"[step 1/2] Reading key entries from OPERA since {since:%Y-%m-%d} ({datetime.now():%H:%M:%S})", flush=True)
            rows = fetch(ora, resort, since)
            print(f"[step 2/2] Saving {len(rows)} key entries ({datetime.now():%H:%M:%S})", flush=True)
            with pg.cursor() as c:
                for resv, typ, bdate, at, uid, machine, desc, login, room_night in rows:
                    room, n_keys, enc, valid = pick(desc)
                    key = hashlib.md5("|".join(str(x) for x in (resv, typ, at, uid, machine,
                                                                 hashlib.md5((desc or "").encode()).hexdigest()))
                                      .encode()).hexdigest()
                    c.execute(f"INSERT INTO {TARGET} (resort, action_key, command, business_date, event_at, resv_name_id, "
                              "room, n_keys, encoder, valid_until, station, login_name) "
                              "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                              (resort, key, typ, bdate, at, resv, room or (str(room_night).strip() if room_night else None),
                               n_keys, enc, valid, (machine or "").strip() or None, login))
                    new += c.rowcount
            pg.commit()
            msg = f"{len(rows)} key events in OPERA since {since:%Y-%m-%d %H:%M}, {new} new"
            finish_run(pg, run_id, "success", new, msg)
            log.info(msg)
            print(msg)
        except BaseException as e:
            pg.rollback()
            finish_run(pg, run_id, "failed", new, repr(e))
            raise


if __name__ == "__main__":
    main()
