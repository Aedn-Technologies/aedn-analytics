-- =====================================================================
-- OPERA Analytics - Stage 8: executive dashboard views
-- Built on reporting.v_daily_kpi (OPERA Manager Report definitions).
-- Run in pgAdmin connected to opera_analytics as postgres. Safe to re-run.
--
-- "Last year" conventions:
--   * daily comparisons use the SAME WEEKDAY last year (364 days back), the hotel norm
--   * MTD / YTD use calendar dates (1 Nov - 25 Nov last year), as the Manager Report does
-- =====================================================================

-- 1. Each day next to the same weekday last year
DROP VIEW IF EXISTS reporting.v_daily_kpi_vs_ly;
CREATE VIEW reporting.v_daily_kpi_vs_ly AS
SELECT
  t.resort,
  t.business_date,
  to_char(t.business_date, 'Dy')                                  AS weekday,
  t.rooms_occupied,
  t.occupancy_pct,
  t.adr,
  t.revpar,
  t.room_revenue,
  t.arrival_rooms,
  t.departure_rooms,
  l.business_date                                                 AS ly_date,
  l.rooms_occupied                                                AS ly_rooms_occupied,
  l.occupancy_pct                                                 AS ly_occupancy_pct,
  l.adr                                                           AS ly_adr,
  l.revpar                                                        AS ly_revpar,
  l.room_revenue                                                  AS ly_room_revenue,
  ROUND(t.occupancy_pct - l.occupancy_pct, 2)                     AS occupancy_pts_vs_ly,
  ROUND(100 * (t.adr    / NULLIF(l.adr, 0)    - 1), 1)            AS adr_pct_vs_ly,
  ROUND(100 * (t.revpar / NULLIF(l.revpar, 0) - 1), 1)            AS revpar_pct_vs_ly
FROM reporting.v_daily_kpi t
LEFT JOIN reporting.v_daily_kpi l
       ON l.resort = t.resort
      AND l.business_date = t.business_date - 364;

-- 2. Monthly totals (occupancy = room nights occupied / room nights available)
DROP VIEW IF EXISTS reporting.v_monthly_kpi;
CREATE VIEW reporting.v_monthly_kpi AS
SELECT
  resort,
  date_trunc('month', business_date)::date                        AS month,
  COUNT(*)                                                        AS days,
  SUM(rooms_occupied)                                             AS rooms_occupied,
  SUM(total_rooms)                                                AS room_nights_available,
  ROUND(100.0 * SUM(rooms_occupied) / NULLIF(SUM(total_rooms), 0), 2) AS occupancy_pct,
  SUM(room_revenue)                                               AS room_revenue,
  ROUND(SUM(room_revenue) / NULLIF(SUM(rooms_occupied), 0), 2)    AS adr,
  ROUND(SUM(room_revenue) / NULLIF(SUM(total_rooms), 0), 2)       AS revpar
FROM reporting.v_daily_kpi
GROUP BY resort, date_trunc('month', business_date);

-- 3. Month-to-date and year-to-date, this year vs last year (to the latest closed business date)
DROP VIEW IF EXISTS reporting.v_period_vs_ly;
CREATE VIEW reporting.v_period_vs_ly AS
WITH latest AS (
  SELECT resort, MAX(business_date) AS d FROM reporting.v_daily_kpi GROUP BY resort
),
windows AS (
  SELECT resort, 1 AS sort, 'MTD' AS period, 'This year' AS year_label,
         date_trunc('month', d)::date AS d_from, d AS d_to FROM latest
  UNION ALL
  SELECT resort, 2, 'MTD', 'Last year',
         date_trunc('month', d - INTERVAL '1 year')::date, (d - INTERVAL '1 year')::date FROM latest
  UNION ALL
  SELECT resort, 3, 'YTD', 'This year', date_trunc('year', d)::date, d FROM latest
  UNION ALL
  SELECT resort, 4, 'YTD', 'Last year',
         date_trunc('year', d - INTERVAL '1 year')::date, (d - INTERVAL '1 year')::date FROM latest
)
SELECT
  w.resort, w.sort, w.period, w.year_label, w.d_from, w.d_to,
  SUM(k.rooms_occupied)                                                AS rooms_occupied,
  SUM(k.total_rooms)                                                   AS room_nights_available,
  ROUND(100.0 * SUM(k.rooms_occupied) / NULLIF(SUM(k.total_rooms), 0), 2) AS occupancy_pct,
  SUM(k.room_revenue)                                                  AS room_revenue,
  ROUND(SUM(k.room_revenue) / NULLIF(SUM(k.rooms_occupied), 0), 2)     AS adr,
  ROUND(SUM(k.room_revenue) / NULLIF(SUM(k.total_rooms), 0), 2)        AS revpar
FROM windows w
LEFT JOIN reporting.v_daily_kpi k
       ON k.resort = w.resort AND k.business_date BETWEEN w.d_from AND w.d_to
GROUP BY w.resort, w.sort, w.period, w.year_label, w.d_from, w.d_to;

ALTER VIEW reporting.v_daily_kpi_vs_ly OWNER TO opera_etl;
ALTER VIEW reporting.v_monthly_kpi     OWNER TO opera_etl;
ALTER VIEW reporting.v_period_vs_ly    OWNER TO opera_etl;
GRANT SELECT ON reporting.v_daily_kpi_vs_ly, reporting.v_monthly_kpi, reporting.v_period_vs_ly TO metabase_user;

-- Check: compare with the Manager Report's MONTH and YEAR columns for the same date
-- (25 Nov 2026 MTD: 5,377 rooms occupied, 76.81%; YTD: 68,193 rooms, 74.03%)
SELECT period, year_label, d_from, d_to, rooms_occupied, occupancy_pct, room_revenue, adr, revpar
FROM reporting.v_period_vs_ly ORDER BY resort, sort;
