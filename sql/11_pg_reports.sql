-- =====================================================================
-- OPERA Analytics - Reports menu (warehouse reports)
-- Statistics Matrix, Revenue by Market Code, Booking Pace, History & Forecast.
-- Applied by build_forecast.py (safe to re-run). Front-desk lists with guest names are NOT here:
-- they are read live from OPERA by Metabase and print_lists.py and never stored in this database.
-- =====================================================================

-- Columns these reports use. extract_stat_daily.py fills them; dates loaded before this file was applied
-- stay empty in them until history is reloaded once:  python extract_stat_daily.py --from 2025-01-01
ALTER TABLE staging.opera_reservation_stat_daily
  ADD COLUMN IF NOT EXISTS rate_code          TEXT,
  ADD COLUMN IF NOT EXISTS region_code        TEXT,
  ADD COLUMN IF NOT EXISTS day_use_rooms      NUMERIC,
  ADD COLUMN IF NOT EXISTS single_occupancy   NUMERIC,
  ADD COLUMN IF NOT EXISTS multiple_occupancy NUMERIC,
  ADD COLUMN IF NOT EXISTS cribs              NUMERIC,
  ADD COLUMN IF NOT EXISTS extra_beds         NUMERIC,
  ADD COLUMN IF NOT EXISTS non_revenue        NUMERIC;

-- ---------------------------------------------------------------------
-- Night-audit statistics by date and code. Stored as tables (rebuilt by
-- reporting.refresh_report_tables() after each daily load) so report pages open instantly.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS reporting.rpt_stats (
  resort TEXT, business_date DATE, month DATE, market_code TEXT, market TEXT, rate_code TEXT, room_type TEXT,
  country TEXT, source_code TEXT, origin TEXT, region_code TEXT,
  room_nights NUMERIC, paid_room_nights NUMERIC, guests NUMERIC, arrival_rooms NUMERIC, departure_rooms NUMERIC,
  day_use_rooms NUMERIC, cancelled_rooms NUMERIC, no_show_rooms NUMERIC, room_revenue NUMERIC, food_revenue NUMERIC,
  other_revenue NUMERIC, total_revenue NUMERIC, non_revenue NUMERIC);
CREATE INDEX IF NOT EXISTS ix_rpt_stats_date ON reporting.rpt_stats (business_date);

CREATE TABLE IF NOT EXISTS reporting.rpt_day_extra (
  resort TEXT, business_date DATE, day_use_rooms NUMERIC, single_occ NUMERIC, multiple_occ NUMERIC,
  cribs NUMERIC, extra_beds NUMERIC, adults NUMERIC, children NUMERIC, PRIMARY KEY (resort, business_date));

CREATE OR REPLACE FUNCTION reporting.refresh_report_tables() RETURNS TEXT LANGUAGE plpgsql AS $fn$
DECLARE n INT;
BEGIN
  DELETE FROM reporting.rpt_stats;   -- DELETE, not TRUNCATE: open dashboards keep reading the old rows until this run commits (no lock-outs or deadlocks)
  INSERT INTO reporting.rpt_stats
  SELECT s.resort, s.business_date::date, date_trunc('month', s.business_date)::date,
         COALESCE(s.market_code, '?'), COALESCE(m.description, s.market_code, '?'),
         COALESCE(s.rate_code, '-'), COALESCE(s.room_category, '?'), COALESCE(s.country, s.nationality, '-'),
         COALESCE(s.source_code, '?'), COALESCE(s.channel, '-'), COALESCE(s.region_code, '-'),
         SUM(COALESCE(s.nights, 0)),
         SUM(CASE WHEN COALESCE(s.complimentary_yn, 'N') <> 'Y' AND COALESCE(s.house_use_yn, 'N') <> 'Y'
                  THEN COALESCE(s.nights, 0) ELSE 0 END),
         SUM(CASE WHEN COALESCE(s.nights, 0) > 0 THEN COALESCE(s.adults, 0) + COALESCE(s.children, 0) ELSE 0 END),
         SUM(COALESCE(s.arr_rooms, 0)), SUM(COALESCE(s.dep_rooms, 0)), SUM(COALESCE(s.day_use_rooms, 0)),
         SUM(COALESCE(s.cancelled_rooms, 0)), SUM(COALESCE(s.no_show_rooms, 0)),
         SUM(COALESCE(s.room_revenue, 0)), SUM(COALESCE(s.food_revenue, 0)), SUM(COALESCE(s.other_revenue, 0)),
         SUM(COALESCE(s.room_revenue, 0) + COALESCE(s.food_revenue, 0) + COALESCE(s.other_revenue, 0)),
         SUM(COALESCE(s.non_revenue, 0))
  FROM staging.opera_reservation_stat_daily s
  LEFT JOIN staging.opera_market_codes m ON m.market_code = s.market_code
  GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11;
  GET DIAGNOSTICS n = ROW_COUNT;

  DELETE FROM reporting.rpt_day_extra;   -- DELETE, not TRUNCATE: open dashboards keep reading the old rows until this run commits (no lock-outs or deadlocks)
  INSERT INTO reporting.rpt_day_extra
  SELECT resort, business_date::date,
         SUM(COALESCE(day_use_rooms, 0)), SUM(COALESCE(single_occupancy, 0)), SUM(COALESCE(multiple_occupancy, 0)),
         SUM(COALESCE(cribs, 0)), SUM(COALESCE(extra_beds, 0)),
         SUM(CASE WHEN COALESCE(nights, 0) > 0 THEN COALESCE(adults, 0) ELSE 0 END),
         SUM(CASE WHEN COALESCE(nights, 0) > 0 THEN COALESCE(children, 0) ELSE 0 END)
  FROM staging.opera_reservation_stat_daily GROUP BY 1, 2;
  ANALYZE reporting.rpt_stats; ANALYZE reporting.rpt_day_extra;
  RETURN format('report tables: %s rows', n);
END $fn$;

CREATE OR REPLACE VIEW reporting.v_rpt_stats AS SELECT * FROM reporting.rpt_stats;

-- ---------------------------------------------------------------------
-- History & Forecast: closed nights from the night audit, then the forecast
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW reporting.v_rpt_history_forecast AS
WITH extra AS (SELECT resort, business_date AS d, day_use_rooms, single_occ, multiple_occ, cribs, extra_beds,
                        adults, children FROM reporting.rpt_day_extra),
otb_moves AS (   -- arrivals / departures on the books for future dates
  SELECT r.resort, r.stay_date,
         SUM(CASE WHEN r.stay_date = r.arrival_date THEN r.rooms ELSE 0 END) AS arrivals,
         SUM(CASE WHEN r.stay_date = r.departure_date - 1 THEN r.rooms ELSE 0 END) AS departures
  FROM hotel.v_room_nights r JOIN hotel.v_today t ON t.resort = r.resort
  WHERE r.stay_date >= t.today AND r.cancelled_at IS NULL
    AND COALESCE(r.status, '') <> ALL (string_to_array(hotel.setting('excluded_statuses'), ','))
  GROUP BY 1, 2)
SELECT a.resort, a.business_date AS date, 'Actual'::TEXT AS kind,
       a.total_rooms, a.rooms_occupied AS total_occupied, a.arrival_rooms AS arrivals, a.departure_rooms AS departures,
       a.comp_rooms, a.hu_rooms AS house_use_rooms, COALESCE(o.out_of_order_rooms, 0) AS ooo_rooms,
       ROUND(100.0 * a.rooms_occupied / NULLIF(a.total_rooms, 0), 1) AS occupancy_pct,
       a.room_revenue, ROUND(a.room_revenue / NULLIF(a.paid_rooms, 0), 2) AS avg_rate,
       e.day_use_rooms, a.no_show_rooms, a.guest_nights AS guests, e.adults, e.children,
       e.single_occ, e.multiple_occ, e.cribs, e.extra_beds, a.fb_revenue AS food_revenue, a.other_revenue,
       a.total_revenue
FROM hotel.daily_actuals a
LEFT JOIN extra e ON e.resort = a.resort AND e.d = a.business_date
LEFT JOIN reporting.v_ooo_daily o ON o.resort = a.resort AND o.night = a.business_date
UNION ALL
SELECT f.resort, f.stay_date, 'Forecast',
       f.total_rooms, ROUND(f.forecast_rooms), mv.arrivals, mv.departures,
       NULL, NULL, COALESCE(o.out_of_order_rooms, 0),
       ROUND(100.0 * f.forecast_rooms / NULLIF(f.total_rooms, 0), 1),
       ROUND(f.forecast_revenue), ROUND(f.forecast_adr, 2),
       NULL, NULL, f.otb_persons, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL
FROM hotel.forecast_daily f
JOIN hotel.v_today t ON t.resort = f.resort AND f.stay_date >= t.today
LEFT JOIN otb_moves mv ON mv.resort = f.resort AND mv.stay_date = f.stay_date
LEFT JOIN reporting.v_ooo_daily o ON o.resort = f.resort AND o.night = f.stay_date;

-- ---------------------------------------------------------------------
-- Booking pace: what was on the books on a chosen date (snapshot), with the
-- same point last year (snapshot - 364 days, stay dates shifted by 364 = same weekday).
-- Rebuilt from booking and cancellation times, so any snapshot inside the loaded
-- history works (extract_otb.py keeps 400 days of past stays).
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION reporting.pace_as_of(p_snapshot DATE, p_from DATE, p_to DATE)
RETURNS TABLE (resort TEXT, stay_date DATE, market_code TEXT, segment TEXT,
               rooms NUMERIC, revenue NUMERIC, ly_rooms NUMERIC, ly_revenue NUMERIC)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
  WITH cal AS (SELECT resort, COALESCE(revenue_calibration, 1) AS k FROM hotel.forecast_run_info),
  ty AS (
    SELECT r.resort, r.stay_date, COALESCE(r.market_code, '?') AS market_code,
           CASE WHEN r.block_id IS NOT NULL THEN 'Group' ELSE 'Individual' END AS segment,
           SUM(r.rooms) AS rooms, SUM(r.room_revenue) AS rev
    FROM hotel.v_room_nights r
    WHERE r.stay_date BETWEEN p_from AND p_to
      AND r.booked_at::date <= p_snapshot
      AND (r.cancelled_at IS NULL OR r.cancelled_at::date > p_snapshot)
      AND NOT (r.status = 'CANCELLED' AND r.cancelled_at IS NULL)
      AND COALESCE(r.status, '') NOT IN ('NO SHOW', 'WAITLIST')
    GROUP BY 1, 2, 3, 4),
  ly AS (
    SELECT r.resort, r.stay_date + 364 AS stay_date, COALESCE(r.market_code, '?') AS market_code,
           CASE WHEN r.block_id IS NOT NULL THEN 'Group' ELSE 'Individual' END AS segment,
           SUM(r.rooms) AS rooms, SUM(r.room_revenue) AS rev
    FROM hotel.v_room_nights r
    WHERE r.stay_date BETWEEN p_from - 364 AND p_to - 364
      AND r.booked_at::date <= p_snapshot - 364
      AND (r.cancelled_at IS NULL OR r.cancelled_at::date > p_snapshot - 364)
      AND NOT (r.status = 'CANCELLED' AND r.cancelled_at IS NULL)
      AND COALESCE(r.status, '') NOT IN ('NO SHOW', 'WAITLIST')
    GROUP BY 1, 2, 3, 4)
  SELECT COALESCE(ty.resort, ly.resort), COALESCE(ty.stay_date, ly.stay_date),
         COALESCE(ty.market_code, ly.market_code), COALESCE(ty.segment, ly.segment),
         COALESCE(ty.rooms, 0), ROUND(COALESCE(ty.rev, 0) * COALESCE(c.k, 1), 2),
         COALESCE(ly.rooms, 0), ROUND(COALESCE(ly.rev, 0) * COALESCE(c.k, 1), 2)
  FROM ty FULL JOIN ly ON ly.resort = ty.resort AND ly.stay_date = ty.stay_date
                      AND ly.market_code = ty.market_code AND ly.segment = ty.segment
  LEFT JOIN cal c ON c.resort = COALESCE(ty.resort, ly.resort)
$fn$;

-- Metabase reads these as metabase_user (the function runs with its owner's rights, read-only)
REVOKE ALL ON FUNCTION reporting.pace_as_of(DATE, DATE, DATE) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION reporting.pace_as_of(DATE, DATE, DATE) TO metabase_user;
GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO metabase_user;

-- =====================================================================
-- Guest, partner and room analysis (OPERA data only)
-- =====================================================================
INSERT INTO hotel.forecast_settings VALUES
  ('full_house_margin', '3', 'Out-of-order revenue lost: a night counts as full when this many sellable rooms or fewer were left')
ON CONFLICT DO NOTHING;
ALTER TABLE staging.opera_reservation_stat_daily ADD COLUMN IF NOT EXISTS booked_room_category TEXT;

-- One row per reservation (booking): stay, lead time, cancellation, partner. Profile numbers only - no names.
CREATE OR REPLACE VIEW reporting.v_rpt_reservations AS
WITH r AS (
  SELECT resort, resv_name_id, MIN(arrival_date) AS arrival_date, MAX(departure_date) AS departure_date,
         MIN(booked_at) AS booked_at, MAX(cancelled_at) AS cancelled_at,
         CASE WHEN bool_or(status = 'CANCELLED') THEN 'CANCELLED' WHEN bool_or(status = 'NO SHOW') THEN 'NO SHOW'
              ELSE MAX(status) END AS status,
         MAX(market_code) AS market_code, MAX(source_code) AS source_code, MAX(agent_id) AS agent_id,
         MAX(company_id) AS company_id, MAX(rate_code) AS rate_code, MAX(room_category) AS room_type,
         MAX(persons) AS persons, SUM(room_revenue) AS room_revenue, MAX(block_id) AS block_id
  FROM hotel.v_room_nights WHERE resv_name_id IS NOT NULL
  GROUP BY 1, 2)
SELECT r.*, GREATEST(r.departure_date - r.arrival_date, 0) AS nights,
       GREATEST(r.arrival_date - r.booked_at::date, 0) AS lead_days,
       CASE WHEN r.status = 'CANCELLED' THEN r.arrival_date - r.cancelled_at::date END AS cancel_days_before,
       (r.status = 'CANCELLED') AS is_cancelled, (r.status = 'NO SHOW') AS is_no_show,
       COALESCE(a.account_name, c.account_name, 'Direct / no agent') AS agent,
       CASE WHEN r.block_id IS NOT NULL THEN 'Groups'
            ELSE COALESCE(sc.category, 'Other (' || COALESCE(r.source_code, 'no code') || ')') END AS source_category,
       CASE WHEN r.arrival_date - r.booked_at::date <= 7 THEN '1. 0-7 days'
            WHEN r.arrival_date - r.booked_at::date <= 30 THEN '2. 8-30 days'
            WHEN r.arrival_date - r.booked_at::date <= 60 THEN '3. 31-60 days'
            WHEN r.arrival_date - r.booked_at::date <= 90 THEN '4. 61-90 days'
            WHEN r.arrival_date - r.booked_at::date <= 180 THEN '5. 91-180 days'
            ELSE '6. over 180 days' END AS booking_window
FROM r
LEFT JOIN hotel.v_account a ON a.account_id = r.agent_id
LEFT JOIN hotel.v_account c ON c.account_id = r.company_id
LEFT JOIN hotel.source_category_map sc ON sc.source_code = r.source_code;

-- Guests per room, revenue per guest night and average stay, by month, with last year
CREATE OR REPLACE VIEW reporting.v_rpt_guest_monthly AS
WITH m AS (
  SELECT resort, date_trunc('month', business_date)::date AS month, SUM(rooms_occupied) AS room_nights,
         SUM(guest_nights) AS guest_nights, SUM(arrival_rooms) AS arrivals, SUM(room_revenue) AS room_revenue,
         SUM(total_revenue) AS total_revenue
  FROM hotel.daily_actuals GROUP BY 1, 2)
SELECT m.resort, m.month, m.room_nights, m.guest_nights,
       ROUND(m.guest_nights / NULLIF(m.room_nights, 0), 2)    AS guests_per_room,
       ROUND(m.room_nights / NULLIF(m.arrivals, 0), 1)        AS avg_stay_nights,
       ROUND(m.room_revenue / NULLIF(m.guest_nights, 0), 2)   AS room_rev_per_guest_night,
       ROUND(m.total_revenue / NULLIF(m.guest_nights, 0), 2)  AS total_rev_per_guest_night,
       ROUND(l.guest_nights / NULLIF(l.room_nights, 0), 2)    AS ly_guests_per_room,
       ROUND(l.room_nights / NULLIF(l.arrivals, 0), 1)        AS ly_avg_stay_nights,
       ROUND(l.total_revenue / NULLIF(l.guest_nights, 0), 2)  AS ly_total_rev_per_guest_night
FROM m LEFT JOIN m l ON l.resort = m.resort AND l.month = (m.month - INTERVAL '1 year')::date;

-- Out of order on full nights: rooms that could have been sold, at that night's average rate
CREATE OR REPLACE VIEW reporting.v_rpt_ooo_lost AS
SELECT a.resort, a.business_date AS night, a.total_rooms, COALESCE(o.out_of_order_rooms, 0) AS ooo_rooms,
       a.rooms_occupied, a.total_rooms - COALESCE(o.out_of_order_rooms, 0) - a.rooms_occupied AS rooms_left,
       ROUND(a.room_revenue / NULLIF(a.paid_rooms, 0), 2) AS adr,
       CASE WHEN a.total_rooms - COALESCE(o.out_of_order_rooms, 0) - a.rooms_occupied
                 <= COALESCE(NULLIF(hotel.setting('full_house_margin'), '')::INT, 3)
            THEN COALESCE(o.out_of_order_rooms, 0) ELSE 0 END AS lost_rooms,
       CASE WHEN a.total_rooms - COALESCE(o.out_of_order_rooms, 0) - a.rooms_occupied
                 <= COALESCE(NULLIF(hotel.setting('full_house_margin'), '')::INT, 3)
            THEN ROUND(COALESCE(o.out_of_order_rooms, 0) * a.room_revenue / NULLIF(a.paid_rooms, 0), 2) ELSE 0 END AS revenue_lost
FROM hotel.daily_actuals a
LEFT JOIN reporting.v_ooo_daily o ON o.resort = a.resort AND o.night = a.business_date;

-- Room upgrades: guest stayed in a different room type from the one booked (night-audit records)
CREATE OR REPLACE VIEW reporting.v_rpt_upgrades AS
SELECT s.resort, s.business_date::date AS night, s.booked_room_category AS booked_type, s.room_category AS stayed_type,
       SUM(COALESCE(s.nights, 0)) AS room_nights, SUM(COALESCE(s.room_revenue, 0)) AS room_revenue
FROM staging.opera_reservation_stat_daily s
WHERE s.booked_room_category IS NOT NULL AND s.room_category IS NOT NULL
  AND s.booked_room_category <> s.room_category AND COALESCE(s.nights, 0) > 0
GROUP BY 1, 2, 3, 4;

GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO metabase_user;
