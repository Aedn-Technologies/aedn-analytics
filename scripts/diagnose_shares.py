"""Diagnose why future nights show more rooms than OPERA (read-only; prints counts and IDs only).

For the next 14 nights (real rooms only, pseudo rooms excluded) it shows assigned rooms,
unassigned bookings, and how many look like room-shares. Then, for the busiest night, it breaks
bookings down by guarantee code and block, and lists a few rooms with 2+ bookings so we can see
how OPERA links sharers.

    python diagnose_shares.py
"""
import os
from datetime import date, timedelta

from common import ORACLE_SCHEMA, oracle_connect

import settings as APPSET  # v9
RESORT = os.getenv("OPERA_RESORT_RUN") or APPSET.default_code()   # run_etl sets it for each property
S = ORACLE_SCHEMA

BASE = f"""
SELECT TRUNC(e.RESERVATION_DATE) AS night, e.RESV_DAILY_EL_SEQ AS el_seq, e.ROOM AS room,
       e.ROOM_CATEGORY AS cat, e.ALLOTMENT_HEADER_ID AS block_id,
       MIN(dn.RESV_NAME_ID) AS rid, COUNT(DISTINCT dn.RESV_NAME_ID) AS names_on_element,
       MAX(n.GUARANTEE_CODE) AS gtd, MAX(n.SHARE_SEQ_NO) AS share_seq, MAX(n.MASTER_SHARE) AS master_share,
       MAX(n.PARENT_RESV_NAME_ID) AS parent_id, MAX(n.CONFIRMATION_NO) AS conf_no
FROM {S}.RESERVATION_DAILY_ELEMENTS e
JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn
  ON dn.RESORT = e.RESORT AND dn.RESV_DAILY_EL_SEQ = e.RESV_DAILY_EL_SEQ AND dn.RESERVATION_DATE = e.RESERVATION_DATE
JOIN {S}.RESERVATION_NAME n ON n.RESORT = dn.RESORT AND n.RESV_NAME_ID = dn.RESV_NAME_ID
LEFT JOIN {S}.ROOM rm ON rm.RESORT = e.RESORT AND rm.ROOM = e.ROOM
WHERE e.RESORT = :r AND e.RESERVATION_DATE >= :d1 AND e.RESERVATION_DATE < :d2
  AND e.RESV_STATUS IN ('RESERVED', 'CHECKED IN')
  AND NVL(rm.PSEUDO_YN, 'N') <> 'Y' AND e.ROOM_CATEGORY >= 0
GROUP BY TRUNC(e.RESERVATION_DATE), e.RESV_DAILY_EL_SEQ, e.ROOM, e.ROOM_CATEGORY, e.ALLOTMENT_HEADER_ID"""

today = date.today()
with oracle_connect() as ora, ora.cursor() as cur:
    cur.execute(f"""
SELECT night, COUNT(*) elements, COUNT(DISTINCT room) assigned_rooms,
       SUM(CASE WHEN room IS NULL THEN 1 ELSE 0 END) unassigned,
       SUM(CASE WHEN room IS NULL AND (share_seq IS NOT NULL OR master_share IS NOT NULL) THEN 1 ELSE 0 END) unassigned_shareflag,
       SUM(CASE WHEN names_on_element > 1 THEN 1 ELSE 0 END) multi_name_elements,
       SUM(CASE WHEN block_id IS NOT NULL THEN 1 ELSE 0 END) in_block
FROM ({BASE}) GROUP BY night ORDER BY night""", r=RESORT, d1=today, d2=today + timedelta(days=14))
    rows = cur.fetchall()
    print("NEXT 14 NIGHTS (real rooms only)")
    print("  night        elements  assigned_rooms  unassigned  unassigned_w_share_flag  multi_name_elements  in_block")
    for r in rows:
        print(f"  {r[0]:%Y-%m-%d}  " + "  ".join(f"{v!s:>10}" for v in r[1:]))
    busiest = max(rows, key=lambda r: r[1])[0]
    d1, d2 = busiest, busiest + timedelta(days=1)

    print(f"\nBUSIEST NIGHT {busiest:%Y-%m-%d}: by guarantee code / assigned? / in block")
    cur.execute(f"""SELECT NVL(gtd, '(none)'), CASE WHEN room IS NULL THEN 'unassigned' ELSE 'assigned' END,
                           CASE WHEN block_id IS NULL THEN 'no block' ELSE 'block' END, COUNT(*)
                    FROM ({BASE}) GROUP BY NVL(gtd, '(none)'), CASE WHEN room IS NULL THEN 'unassigned' ELSE 'assigned' END,
                           CASE WHEN block_id IS NULL THEN 'no block' ELSE 'block' END ORDER BY 4 DESC""",
                r=RESORT, d1=d1, d2=d2)
    for g, a, b, n in cur.fetchall():
        print(f"  {g:<14} {a:<11} {b:<9} {n:>5}")

    print(f"\nROOMS WITH 2+ BOOKINGS ON {busiest:%Y-%m-%d} (IDs only): room / el_seq / resv id / share seq / master share / parent id / names on element")
    cur.execute(f"""SELECT room, el_seq, rid, share_seq, master_share, parent_id, names_on_element FROM ({BASE})
                    WHERE room IN (SELECT room FROM ({BASE}) WHERE room IS NOT NULL GROUP BY room HAVING COUNT(*) > 1)
                    ORDER BY room, el_seq FETCH FIRST 16 ROWS ONLY""", r=RESORT, d1=d1, d2=d2)
    for row in cur.fetchall():
        print("  " + " | ".join(str(v) for v in row))

    print(f"\nUNASSIGNED SAMPLE ON {busiest:%Y-%m-%d}: el_seq / resv id / share seq / master share / parent id / conf no / gtd")
    cur.execute(f"""SELECT el_seq, rid, share_seq, master_share, parent_id, conf_no, gtd FROM ({BASE})
                    WHERE room IS NULL ORDER BY conf_no FETCH FIRST 12 ROWS ONLY""", r=RESORT, d1=d1, d2=d2)
    for row in cur.fetchall():
        print("  " + " | ".join(str(v) for v in row))
print("\nPlease also note OPERA's rooms sold / occupancy for the busiest night (House Status or availability screen).")
