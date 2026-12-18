"""Diagnose why rooms on the books exceed the Manager Report (read-only, prints counts only).

For the next 7 nights it shows, per night: booked room-nights, how many have a room number,
distinct room numbers, unassigned, day use, and pseudo rooms (from the ROOM table if it has a
pseudo flag). Then a breakdown by room type for tonight, so non-physical room types stand out.

    python diagnose_otb.py
"""
import os
from datetime import date, timedelta

from common import ORACLE_SCHEMA, oracle_connect

import settings as APPSET  # v9
RESORT = APPSET.default_code()
ACTIVE = "('RESERVED','CHECKED IN')"


def cols(cur, table):
    cur.execute("SELECT column_name FROM all_tab_columns WHERE owner = :o AND table_name = :t", o=ORACLE_SCHEMA, t=table)
    return {r[0] for r in cur.fetchall()}


with oracle_connect() as ora, ora.cursor() as cur:
    rde, room = cols(cur, "RESERVATION_DAILY_ELEMENTS"), cols(cur, "ROOM")
    pseudo_col = next((c for c in ["PSEUDO_ROOM_YN", "PSEUDO_YN", "PSEUDO_ROOM"] if c in room), None)
    cat_col = "ROOM_CATEGORY_LABEL" if "ROOM_CATEGORY_LABEL" in rde else "ROOM_CATEGORY"
    has = lambda c: c in rde  # noqa: E731
    print("RESERVATION_DAILY_ELEMENTS columns of interest:",
          ", ".join(c for c in sorted(rde) if any(k in c for k in ("ROOM", "QUANT", "PSEUDO", "DAY_USE", "BLOCK", "ALLOT", "SHARE"))))
    print("ROOM pseudo flag column:", pseudo_col or "none found")

    pseudo_sql = (f"SUM(CASE WHEN r.{pseudo_col} = 'Y' THEN 1 ELSE 0 END)" if pseudo_col else "NULL")
    room_join = (f"LEFT JOIN {ORACLE_SCHEMA}.ROOM r ON r.RESORT = e.RESORT AND r.ROOM = e.ROOM" if pseudo_col and has("ROOM") else "")
    if not room_join:
        pseudo_sql = "NULL"
    sql = f"""
SELECT TRUNC(e.RESERVATION_DATE) AS night,
       COUNT(*) AS elements,
       {"SUM(e.QUANTITY)" if has("QUANTITY") else "NULL"} AS quantity,
       {"SUM(e.PHYSICAL_QUANTITY)" if has("PHYSICAL_QUANTITY") else "NULL"} AS physical_qty,
       {"SUM(CASE WHEN e.ROOM IS NOT NULL THEN 1 ELSE 0 END)" if has("ROOM") else "NULL"} AS with_room,
       {"COUNT(DISTINCT e.ROOM)" if has("ROOM") else "NULL"} AS distinct_rooms,
       {"SUM(CASE WHEN e.DAY_USE_YN = 'Y' THEN 1 ELSE 0 END)" if has("DAY_USE_YN") else "NULL"} AS day_use,
       {"SUM(CASE WHEN e.ALLOTMENT_HEADER_ID IS NOT NULL THEN 1 ELSE 0 END)" if has("ALLOTMENT_HEADER_ID") else "NULL"} AS in_block,
       {pseudo_sql} AS pseudo
FROM {ORACLE_SCHEMA}.RESERVATION_DAILY_ELEMENTS e
{room_join}
WHERE e.RESORT = :r AND e.RESERVATION_DATE >= :d1 AND e.RESERVATION_DATE < :d2 AND e.RESV_STATUS IN {ACTIVE}
GROUP BY TRUNC(e.RESERVATION_DATE) ORDER BY 1"""
    today = date.today()
    cur.execute(sql, r=RESORT, d1=today, d2=today + timedelta(days=7))
    print(f"\nNEXT 7 NIGHTS ({RESORT}, RESERVED + CHECKED IN)")
    print("  night        elements  quantity  physical  with_room  distinct_rooms  day_use  in_block  pseudo")
    for row in cur.fetchall():
        print(f"  {row[0]:%Y-%m-%d}  " + "  ".join(f"{('-' if v is None else v)!s:>8}" for v in row[1:]))

    cur.execute(f"""
SELECT e.{cat_col}, COUNT(*), {"COUNT(DISTINCT e.ROOM)" if has("ROOM") else "NULL"}
FROM {ORACLE_SCHEMA}.RESERVATION_DAILY_ELEMENTS e
WHERE e.RESORT = :r AND TRUNC(e.RESERVATION_DATE) = :d AND e.RESV_STATUS IN {ACTIVE}
GROUP BY e.{cat_col} ORDER BY 2 DESC""", r=RESORT, d=today)
    print(f"\nTONIGHT ({today}) BY ROOM TYPE: room type / room-nights / distinct room numbers")
    for cat, n, rooms in cur.fetchall():
        print(f"  {str(cat):<12} {n:>6} {rooms!s:>8}")
    print("\nCompare 'tonight' with OPERA's rooms occupied / sold for tonight (e.g. Manager Report 'Rooms Occupied"
          " for Tomorrow' printed last night, or the House Status screen).")
