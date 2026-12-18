-- =====================================================================
-- OPERA Analytics - daily KPI view, v2 (26 Nov 2026)
-- Definitions aligned with the OPERA Manager Report (checked against a live property, 25 Nov 2026):
--   rooms_occupied   = all occupied room nights INCLUDING comp and house use   (Manager Report "Rooms Occupied")
--   occupancy_pct    = rooms_occupied / total_rooms                            ("% Rooms Occupied")
--   adr              = room_revenue / rooms_occupied                           ("ADR")
--   revpar           = room_revenue / total_rooms                              ("Revenue per Available Room")
--   *_minus_comp_hu  = the same, excluding comp and house use rooms            ("... minus Comp and House")
-- Run in pgAdmin connected to opera_analytics as postgres. Safe to re-run.
-- =====================================================================

DROP VIEW IF EXISTS reporting.v_daily_kpi;

CREATE VIEW reporting.v_daily_kpi AS
WITH d AS (
  SELECT
    s.resort,
    s.business_date::date                                                         AS business_date,
    SUM(COALESCE(s.nights, 0))                                                    AS rooms_occupied,
    SUM(CASE WHEN s.complimentary_yn = 'Y' THEN COALESCE(s.nights, 0) ELSE 0 END) AS comp_rooms,
    SUM(CASE WHEN s.house_use_yn     = 'Y' THEN COALESCE(s.nights, 0) ELSE 0 END) AS house_use_rooms,
    SUM(COALESCE(s.day_use_rooms, 0))                                             AS day_use_rooms,
    SUM(COALESCE(s.room_revenue, 0))                                              AS room_revenue,
    SUM(COALESCE(s.arr_rooms, 0))                                                 AS arrival_rooms,
    SUM(COALESCE(s.dep_rooms, 0))                                                 AS departure_rooms,
    SUM(COALESCE(s.no_show_rooms, 0))                                             AS no_show_rooms,
    SUM(COALESCE(s.cancelled_rooms, 0))                                           AS cancelled_rooms
  FROM staging.opera_reservation_stat_daily s
  GROUP BY s.resort, s.business_date::date
)
SELECT
  d.resort,
  d.business_date,
  p.total_rooms,
  d.rooms_occupied,
  d.comp_rooms,
  d.house_use_rooms,
  d.rooms_occupied - d.comp_rooms - d.house_use_rooms                                          AS rooms_occupied_minus_comp_hu,
  d.day_use_rooms,
  ROUND(100.0 * d.rooms_occupied / NULLIF(p.total_rooms, 0), 2)                                AS occupancy_pct,
  ROUND(100.0 * (d.rooms_occupied - d.comp_rooms - d.house_use_rooms) / NULLIF(p.total_rooms, 0), 2)
                                                                                               AS occupancy_pct_minus_comp_hu,
  d.room_revenue,
  ROUND(d.room_revenue / NULLIF(d.rooms_occupied, 0), 2)                                       AS adr,
  ROUND(d.room_revenue / NULLIF(d.rooms_occupied - d.comp_rooms - d.house_use_rooms, 0), 2)    AS adr_minus_comp_hu,
  ROUND(d.room_revenue / NULLIF(p.total_rooms, 0), 2)                                          AS revpar,
  d.arrival_rooms,
  d.departure_rooms,
  d.no_show_rooms,
  d.cancelled_rooms
FROM d
LEFT JOIN administration.property_settings p ON p.resort = d.resort;

ALTER VIEW reporting.v_daily_kpi OWNER TO opera_etl;
GRANT SELECT ON reporting.v_daily_kpi TO metabase_user;

-- Check against the Manager Report for 25 Nov 2026:
-- expect rooms_occupied 195, comp 1, house use 10, occupancy 69.64, room_revenue 117116.61, adr 600.60, revpar 418.27
SELECT business_date, rooms_occupied, comp_rooms, house_use_rooms, occupancy_pct,
       room_revenue, adr, revpar, occupancy_pct_minus_comp_hu, adr_minus_comp_hu
FROM reporting.v_daily_kpi
WHERE business_date >= DATE '2026-11-20'
ORDER BY business_date DESC;
