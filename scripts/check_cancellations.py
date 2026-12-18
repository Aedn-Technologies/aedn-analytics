"""Cancellation check - why the dashboard's cancellation figures differ from OPERA (read-only, counts only).

Reads OPERA with SELECT only and the warehouse, for ONE arrival month, and writes the counts to
C:\\OperaAnalytics\\logs\\cancellation_check_<month>.txt. No guest names, profiles or card data are read or written.

    python check_cancellations.py --month 2026-10

Send the .txt file back. It answers:
  1. How many cancelled reservations OPERA has for that month (records, confirmation numbers, nights)
  2. Shared rooms: records per confirmation / room
  3. Accompanying guests and other name usage types
  4. Group / block reservations among them
  5. Cancel-and-rebook: the same guest has a live booking for overlapping dates
  6. Cancelled on the day they were made (often interface changes)
  7. Cancellation reasons, booking origins and channels (top 15 each)
  8. Booked room type (placeholder / pseudo types)
  9. What the warehouse and the dashboard show for the same month
 10. Night-audit cancellation counts for the same month (OPERA's own daily figure)
"""
import argparse
import os
from datetime import date, datetime

from common import BASE_DIR, ORACLE_SCHEMA, oracle_connect, pg_connect

S = ORACLE_SCHEMA


def cols(ora, table):
    with ora.cursor() as c:
        c.execute("SELECT column_name FROM all_tab_columns WHERE owner = :o AND table_name = :t", o=S, t=table)
        return {r[0] for r in c.fetchall()}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month", required=True, help="arrival month, e.g. 2026-10")
    ap.add_argument("--resort", default=os.getenv("OPERA_RESORT_RUN") or __import__("settings").default_code())
    a = ap.parse_args()
    y, m = (int(x) for x in a.month.split("-"))
    d1 = date(y, m, 1)
    d2 = date(y + (m == 12), m % 12 + 1, 1)
    out = []

    def say(line=""):
        print(line)
        out.append(line)

    def table(title, ora_or_pg, sql, binds, note=""):
        say(f"\n== {title}")
        if note:
            say(f"   ({note})")
        try:
            with ora_or_pg.cursor() as c:
                c.execute(sql, binds)
                names = [x[0] for x in c.description]
                rows = c.fetchall()
            w = [max(len(str(n)), *(len(str(r[i])) for r in rows)) if rows else len(str(n)) for i, n in enumerate(names)]
            say("   " + "  ".join(str(n).ljust(w[i]) for i, n in enumerate(names)))
            for r in rows:
                say("   " + "  ".join(str("" if v is None else v).ljust(w[i]) for i, v in enumerate(r)))
            if not rows:
                say("   (no rows)")
        except Exception as e:  # noqa: BLE001 - one failed check must not stop the others
            say(f"   could not run: {str(e).splitlines()[0][:200]}")

    say(f"Cancellation check - arrivals {d1:%b %Y} - resort {a.resort} - run {datetime.now():%d %b %Y %H:%M}")
    with oracle_connect() as ora:
        ora.call_timeout = 270000
        rn = cols(ora, "RESERVATION_NAME")
        rde = cols(ora, "RESERVATION_DAILY_ELEMENTS")
        arr = "n.TRUNC_BEGIN_DATE" if "TRUNC_BEGIN_DATE" in rn else "TRUNC(n.BEGIN_DATE)"
        dep = "n.TRUNC_END_DATE" if "TRUNC_END_DATE" in rn else "TRUNC(n.END_DATE)"
        b = {"r": a.resort, "d1": d1, "d2": d2}
        base = f"FROM {S}.RESERVATION_NAME n WHERE n.RESORT = :r AND {arr} >= :d1 AND {arr} < :d2"
        canc = base + " AND n.RESV_STATUS = 'CANCELLED'"
        say("Columns found on RESERVATION_NAME: " + ", ".join(sorted(c for c in rn if c in {
            "CANCELLATION_DATE", "NAME_USAGE_TYPE", "ALLOTMENT_HEADER_ID", "CANCELLATION_REASON_CODE", "ORIGIN_OF_BOOKING",
            "CHANNEL", "CONFIRMATION_NO", "PARENT_RESV_NAME_ID", "INSERT_DATE", "NAME_ID"})))

        table("1. All reservations arriving in the month, by status", ora,
              f"SELECT n.RESV_STATUS AS status, COUNT(*) AS records, COUNT(DISTINCT n.CONFIRMATION_NO) AS confirmations, "
              f"SUM({dep} - {arr}) AS nights {base} GROUP BY n.RESV_STATUS ORDER BY 2 DESC", b,
              "records = one per guest name; confirmations = bookings; nights = departure - arrival, added up")

        if "NAME_USAGE_TYPE" in rn:
            table("2/3. Cancelled records by name usage type (AG = accompanying guest)", ora,
                  f"SELECT NVL(n.NAME_USAGE_TYPE, '(none)') AS usage_type, COUNT(*) AS records, "
                  f"COUNT(DISTINCT n.CONFIRMATION_NO) AS confirmations, SUM({dep} - {arr}) AS nights "
                  f"{canc} GROUP BY n.NAME_USAGE_TYPE ORDER BY 2 DESC", b)

        table("2. Shared rooms: cancelled guest records per confirmation number", ora,
              f"SELECT per_conf AS records_on_confirmation, COUNT(*) AS confirmations FROM ("
              f"SELECT n.CONFIRMATION_NO, COUNT(*) AS per_conf {canc} GROUP BY n.CONFIRMATION_NO) "
              f"GROUP BY per_conf ORDER BY 1", b, "2 = two guest records on one booking (sharers) and so on")

        if {"RESV_DAILY_EL_SEQ"} <= rde:
            table("2. Shared rooms: cancelled records that still have nightly rows, and the rooms they hold", ora,
                  f"SELECT COUNT(DISTINCT dn.RESV_NAME_ID) AS records_with_nightly_rows, "
                  f"COUNT(DISTINCT dn.RESV_DAILY_EL_SEQ || '-' || TO_CHAR(dn.RESERVATION_DATE, 'YYYYMMDD')) AS room_nights "
                  f"FROM {S}.RESERVATION_DAILY_ELEMENT_NAME dn JOIN {S}.RESERVATION_NAME n "
                  f"ON n.RESORT = dn.RESORT AND n.RESV_NAME_ID = dn.RESV_NAME_ID "
                  f"WHERE n.RESORT = :r AND {arr} >= :d1 AND {arr} < :d2 AND n.RESV_STATUS = 'CANCELLED'", b,
                  "room_nights counts each room once even when two guests share it")

        if "ALLOTMENT_HEADER_ID" in rn:
            table("4. Group / block reservations among the cancelled", ora,
                  f"SELECT CASE WHEN n.ALLOTMENT_HEADER_ID IS NULL THEN 'Individual' ELSE 'Group / block' END AS kind, "
                  f"COUNT(*) AS records, COUNT(DISTINCT n.CONFIRMATION_NO) AS confirmations, SUM({dep} - {arr}) AS nights "
                  f"{canc} GROUP BY CASE WHEN n.ALLOTMENT_HEADER_ID IS NULL THEN 'Individual' ELSE 'Group / block' END", b)

        if "NAME_ID" in rn:
            table("5. Cancel-and-rebook: same guest has a live booking overlapping the cancelled dates", ora,
                  f"SELECT CASE WHEN EXISTS (SELECT 1 FROM {S}.RESERVATION_NAME x WHERE x.RESORT = n.RESORT "
                  f"AND x.NAME_ID = n.NAME_ID AND x.RESV_NAME_ID <> n.RESV_NAME_ID "
                  f"AND x.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST', 'PROSPECT') "
                  f"AND TRUNC(x.BEGIN_DATE) < {dep} + 7 AND TRUNC(x.END_DATE) > {arr} - 7) "
                  f"THEN 'Rebooked (within a week of the dates)' ELSE 'Not rebooked' END AS outcome, "
                  f"COUNT(*) AS records, SUM({dep} - {arr}) AS nights {canc} GROUP BY CASE WHEN EXISTS ("
                  f"SELECT 1 FROM {S}.RESERVATION_NAME x WHERE x.RESORT = n.RESORT AND x.NAME_ID = n.NAME_ID "
                  f"AND x.RESV_NAME_ID <> n.RESV_NAME_ID AND x.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST', 'PROSPECT') "
                  f"AND TRUNC(x.BEGIN_DATE) < {dep} + 7 AND TRUNC(x.END_DATE) > {arr} - 7) "
                  f"THEN 'Rebooked (within a week of the dates)' ELSE 'Not rebooked' END", b,
                  "the guest profile number is used inside OPERA only; nothing about the guest is written out")

        if {"INSERT_DATE", "CANCELLATION_DATE"} <= rn:
            table("6. How long after booking they were cancelled", ora,
                  f"SELECT CASE WHEN TRUNC(n.CANCELLATION_DATE) = TRUNC(n.INSERT_DATE) THEN 'Same day as booked' "
                  f"WHEN n.CANCELLATION_DATE IS NULL THEN 'No cancellation date' ELSE 'Later' END AS cancelled, "
                  f"COUNT(*) AS records, SUM({dep} - {arr}) AS nights {canc} GROUP BY CASE WHEN TRUNC(n.CANCELLATION_DATE) "
                  f"= TRUNC(n.INSERT_DATE) THEN 'Same day as booked' WHEN n.CANCELLATION_DATE IS NULL THEN "
                  f"'No cancellation date' ELSE 'Later' END", b)

        for col, label in [("CANCELLATION_REASON_CODE", "7. Cancellation reason codes"),
                           ("ORIGIN_OF_BOOKING", "7. Booking origin (how the booking came in)"),
                           ("CHANNEL", "7. Channel")]:
            if col in rn:
                table(f"{label} - top 15", ora,
                      f"SELECT * FROM (SELECT NVL(TO_CHAR(n.{col}), '(none)') AS value, COUNT(*) AS records, "
                      f"SUM({dep} - {arr}) AS nights {canc} GROUP BY n.{col} ORDER BY 2 DESC) WHERE ROWNUM <= 15", b)

        if {"ROOM_CATEGORY", "RESV_DAILY_EL_SEQ"} <= rde:
            table("8. Booked room type of the cancelled (arrival night, where OPERA kept nightly rows) - top 20", ora,
                  f"SELECT * FROM (SELECT TO_CHAR(e.ROOM_CATEGORY) AS room_type, COUNT(DISTINCT n.RESV_NAME_ID) AS records "
                  f"FROM {S}.RESERVATION_NAME n JOIN {S}.RESERVATION_DAILY_ELEMENT_NAME dn ON dn.RESORT = n.RESORT "
                  f"AND dn.RESV_NAME_ID = n.RESV_NAME_ID AND TRUNC(dn.RESERVATION_DATE) = {arr} "
                  f"JOIN {S}.RESERVATION_DAILY_ELEMENTS e ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = "
                  f"dn.RESV_DAILY_EL_SEQ AND e.RESERVATION_DATE = dn.RESERVATION_DATE "
                  f"WHERE n.RESORT = :r AND {arr} >= :d1 AND {arr} < :d2 AND n.RESV_STATUS = 'CANCELLED' "
                  f"GROUP BY e.ROOM_CATEGORY ORDER BY 2 DESC) WHERE ROWNUM <= 20", b,
                  "negative numbers are placeholder types: -1 PM, -2 PF, -3 PDP, -370 CATER")

    with pg_connect() as pg:
        pb = {"r": a.resort, "d1": d1, "d2": d2}
        table("9. Warehouse copy (staging.opera_reservations), same arrival month", pg,
              "SELECT status, COUNT(*) AS records, SUM(GREATEST(departure_date - arrival_date, 0)) AS nights "
              "FROM staging.opera_reservations WHERE resort = %(r)s AND arrival_date >= %(d1)s AND arrival_date < %(d2)s "
              "GROUP BY status ORDER BY 2 DESC", pb)
        table("9. Dashboard figure (reporting.v_cancellation_impact) - by arrival month", pg,
              "SELECT stay_month AS arrival_month, all_cancelled_in_opera, cancelled_reservations AS lost_bookings, "
              "lost_by_agent, lost_online, rebooked, duplicates, block_cancelled, placeholders, cancelled_room_nights, "
              "no_show_bookings FROM reporting.v_cancellation_impact "
              "WHERE resort = %(r)s AND stay_month >= %(d1)s AND stay_month < %(d2)s ORDER BY 1", pb)
        table("10. Night audit (hotel.daily_actuals) - cancellations counted by OPERA each business day of the month", pg,
              "SELECT SUM(cancelled_rooms) AS cancelled_rooms, SUM(no_show_rooms) AS no_show_rooms, "
              "SUM(arrival_rooms) AS arrival_rooms FROM hotel.daily_actuals WHERE resort = %(r)s "
              "AND business_date >= %(d1)s AND business_date < %(d2)s", pb,
              "by the day the cancellation was made, not the arrival date - a different basis, for scale only")

    f = BASE_DIR / "logs" / f"cancellation_check_{d1:%Y-%m}.txt"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("\n".join(out), encoding="utf-8")
    print(f"\nSaved {f} - send this file back (counts only, no guest details).")


if __name__ == "__main__":
    main()
