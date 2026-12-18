"""Check whether nightly booking records disagree with their reservation (read-only, counts and IDs only).

For the next 14 nights (real rooms only) it compares the nightly status with the reservation's
own status, and flags nights that fall outside the reservation's arrival-departure dates.

    python diagnose_status.py
"""
import os
from datetime import date, timedelta

from common import ORACLE_SCHEMA, oracle_connect

import settings as APPSET  # v9
RESORT = os.getenv("OPERA_RESORT_RUN") or APPSET.default_code()   # run_etl sets it for each property
S = ORACLE_SCHEMA
BASE = f"""
SELECT TRUNC(e.RESERVATION_DATE) AS night, e.RESV_DAILY_EL_SEQ AS el_seq, e.ROOM AS room, e.RESV_STATUS AS night_status,
       MIN(n.RESV_NAME_ID) AS rid, MAX(n.RESV_STATUS) AS resv_status,
       MAX(n.CANCELLATION_DATE) AS resv_cancelled, MAX(e.CANCELLATION_DATE) AS night_cancelled,
       MIN(n.TRUNC_BEGIN_DATE) AS arr, MAX(n.TRUNC_END_DATE) AS dep
FROM {S}.RESERVATION_DAILY_ELEMENTS e
JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = e.RESORT AND dn.RESV_DAILY_EL_SEQ = e.RESV_DAILY_EL_SEQ AND dn.RESERVATION_DATE = e.RESERVATION_DATE
JOIN {S}.RESERVATION_NAME n ON n.RESORT = dn.RESORT AND n.RESV_NAME_ID = dn.RESV_NAME_ID
LEFT JOIN {S}.ROOM rm ON rm.RESORT = e.RESORT AND rm.ROOM = e.ROOM
WHERE e.RESORT = :r AND e.RESERVATION_DATE >= :d1 AND e.RESERVATION_DATE < :d2
  AND e.RESV_STATUS IN ('RESERVED', 'CHECKED IN')
  AND NVL(rm.PSEUDO_YN, 'N') <> 'Y' AND e.ROOM_CATEGORY >= 0
GROUP BY TRUNC(e.RESERVATION_DATE), e.RESV_DAILY_EL_SEQ, e.ROOM, e.RESV_STATUS"""

today = date.today()
with oracle_connect() as ora, ora.cursor() as cur:
    cur.execute(f"""
SELECT night, COUNT(*) AS nights_booked,
       SUM(CASE WHEN resv_status IN ('RESERVED','CHECKED IN','DUE IN','DUE OUT') THEN 1 ELSE 0 END) AS resv_live,
       SUM(CASE WHEN resv_status = 'CANCELLED' THEN 1 ELSE 0 END) AS resv_cancelled,
       SUM(CASE WHEN resv_status NOT IN ('RESERVED','CHECKED IN','DUE IN','DUE OUT','CANCELLED') THEN 1 ELSE 0 END) AS resv_other,
       SUM(CASE WHEN night < arr OR night >= dep THEN 1 ELSE 0 END) AS outside_stay_dates,
       COUNT(DISTINCT CASE WHEN resv_status IN ('RESERVED','CHECKED IN') AND night >= arr AND night < dep THEN room END) AS clean_assigned_rooms,
       SUM(CASE WHEN room IS NULL AND resv_status IN ('RESERVED','CHECKED IN') AND night >= arr AND night < dep THEN 1 ELSE 0 END) AS clean_unassigned
FROM ({BASE}) GROUP BY night ORDER BY night""", r=RESORT, d1=today, d2=today + timedelta(days=14))
    print("NEXT 14 NIGHTS: nightly records marked booked, checked against their reservation")
    print("  night       booked  resv_live  resv_cancelled  resv_other  outside_stay  clean_assigned  clean_unassigned  => clean total")
    for r in cur.fetchall():
        print(f"  {r[0]:%Y-%m-%d} " + " ".join(f"{v!s:>14}" for v in r[1:]) + f"  => {r[6] + r[7]}")

    cur.execute(f"SELECT resv_status, COUNT(*) FROM ({BASE}) GROUP BY resv_status ORDER BY 2 DESC",
                r=RESORT, d1=today, d2=today + timedelta(days=14))
    print("\nRESERVATION STATUS of nights marked booked (next 14 nights):")
    for st, n in cur.fetchall():
        print(f"  {str(st):<14} {n:>6}")

    d1 = today + timedelta(days=9)
    cur.execute(f"""SELECT room, el_seq, rid, night_status, resv_status, arr, dep, resv_cancelled FROM ({BASE})
                    WHERE room IN (SELECT room FROM ({BASE}) WHERE room IS NOT NULL GROUP BY room HAVING COUNT(*) > 1)
                    ORDER BY room, rid FETCH FIRST 12 ROWS ONLY""", r=RESORT, d1=d1, d2=d1 + timedelta(days=1))
    print(f"\nROOMS WITH 2+ BOOKINGS ON {d1}: room / el_seq / resv id / night status / resv status / arrival / departure / resv cancelled")
    for row in cur.fetchall():
        print("  " + " | ".join(f"{v:%Y-%m-%d}" if hasattr(v, "strftime") else str(v) for v in row))
