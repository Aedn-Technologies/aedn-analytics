-- =====================================================================
-- OPERA Analytics - Stage 9: forecast, revenue, pace, mix and operations layer
-- Applied automatically by scripts/build_forecast.py (runs as opera_etl, safe to re-run).
--
-- Inputs : staging.opera_room_nights      (extract_otb.py - bookings with booked/cancelled dates)
--          staging.opera_reservation_stat_daily / reporting.v_daily_kpi (actuals = Manager Report)
-- Method : rebuild "rooms on the books" as of every lead day for past stay dates, learn typical
--          pickup (actual - on books) by weekday and lead time, blending recent weeks with the
--          same season last year. Forecast = on the books now + typical pickup; likely range =
--          10th-90th percentile (8 in 10 nights land inside it). Revenue forecast = forecast rooms
--          x ADR on the books (calibrated to audited room revenue), or last year's ADR x trend.
-- =====================================================================

-- ---------- settings you can tune without code ----------
CREATE TABLE IF NOT EXISTS hotel.forecast_settings (
  setting  TEXT PRIMARY KEY,
  value    TEXT NOT NULL,
  note     TEXT
);
INSERT INTO hotel.forecast_settings VALUES
  ('history_weeks',      '26',  'Weeks of recent past stay dates used to learn pickup'),
  ('max_lead_days',      '190', 'Longest daily forecast horizon in nights'),
  ('min_samples',        '6',   'Below this, weekday-specific pickup falls back to all weekdays'),
  ('ly_season_weight',   '0.8', 'Max share of pickup taken from the same season last year; ramps from 20% (tonight) to this by ~5 weeks out'),
  ('excluded_statuses',  'CANCELLED,NO SHOW,WAITLIST,CHECKED OUT', 'Statuses never counted as on the books for tonight onward (CHECKED OUT = early-departure leftovers)'),
  ('excluded_room_classes', '', 'Comma list, e.g. PM for pseudo rooms, if OPERA counts them'),
  ('future_days',        '730', 'How far ahead bookings are copied and shown (nights); the forecast itself stops at max_lead_days')
ON CONFLICT (setting) DO NOTHING;

UPDATE hotel.forecast_settings SET value = '190' WHERE setting = 'max_lead_days' AND value = '90';

CREATE OR REPLACE FUNCTION hotel.setting(p TEXT) RETURNS TEXT LANGUAGE sql STABLE AS
$$ SELECT value FROM hotel.forecast_settings WHERE setting = p $$;

-- ---------- monthly budget (fill in once a year; see README) ----------
CREATE TABLE IF NOT EXISTS hotel.budget_monthly (
  resort                TEXT NOT NULL,
  month                 DATE NOT NULL,          -- first day of the month
  budget_rooms_occupied NUMERIC,
  budget_room_revenue   NUMERIC,
  budget_total_revenue  NUMERIC,
  PRIMARY KEY (resort, month)
);

-- ---------- clean room nights ----------
-- * pseudo rooms (ROOM.PSEUDO_YN = 'Y', or negative room-type ids such as -1 / -3) are not hotel rooms
-- * only nights from arrival up to (not including) departure count - matches the Manager Report
-- * guests sharing one room under separate reservations count as ONE room (each sharer = 1/n room)
-- travel agent / company profile numbers (filled by extract_otb.py from v5)
ALTER TABLE staging.opera_room_nights ADD COLUMN IF NOT EXISTS agent_id BIGINT, ADD COLUMN IF NOT EXISTS company_id BIGINT;
CREATE TABLE IF NOT EXISTS staging.opera_room_types (   -- also in 09a; needed here for pseudo room types
  resort TEXT, room_category TEXT, label TEXT, short_description TEXT, room_class TEXT, number_rooms NUMERIC,
  pseudo_yn TEXT, psuedo_room_type TEXT, meetingroom_yn TEXT, order_by NUMERIC, inactive_date DATE,
  max_occupancy NUMERIC, loaded_at TIMESTAMP DEFAULT now());
DROP VIEW IF EXISTS hotel.v_room_nights CASCADE;
CREATE VIEW hotel.v_room_nights AS
WITH base AS (
  SELECT r.*,
         (COALESCE(r.pseudo_yn, 'N') = 'Y' OR r.room_category LIKE '-%'
          -- pseudo room TYPES too (PM, PF, PDP, CATER ...), also when no room number is assigned yet
          OR r.room_category IN (SELECT t.label FROM staging.opera_room_types t
                                 WHERE COALESCE(t.pseudo_yn, 'N') = 'Y' OR TRIM(t.room_category) LIKE '-%'
                                 UNION SELECT t.room_category FROM staging.opera_room_types t
                                 WHERE COALESCE(t.pseudo_yn, 'N') = 'Y' OR TRIM(t.room_category) LIKE '-%')) AS is_pseudo,
         (r.cancelled_at IS NULL AND COALESCE(r.status, '') NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST')) AS live
  FROM staging.opera_room_nights r
  WHERE COALESCE(r.day_use_yn, 'N') <> 'Y'
    -- OPERA keeps a nightly record on the departure date; the guest does not occupy the room that night
    AND (r.departure_date IS NULL OR r.stay_date <  r.departure_date)
    AND (r.arrival_date   IS NULL OR r.stay_date >= r.arrival_date)
    AND COALESCE(r.status, '') <> 'WAITLIST'
    AND COALESCE(r.room_class, '~') <> ALL (COALESCE(string_to_array(NULLIF(hotel.setting('excluded_room_classes'), ''), ','), '{}'::TEXT[]))
)
SELECT resort, stay_date, el_seq, resv_name_id, status,
       -- guests sharing a room count it once (as OPERA): same room number, or - before a room is assigned - the
       -- same nightly record (8.x; until then future shares without a room number counted once per guest)
       CASE WHEN live AND (room IS NOT NULL OR el_seq IS NOT NULL)
            THEN rooms / NULLIF(SUM(CASE WHEN live THEN 1 ELSE 0 END)
                                OVER (PARTITION BY resort, stay_date, COALESCE('R' || room, 'S' || el_seq::text)), 0)
            ELSE rooms END AS rooms,
       rooms AS raw_rooms, room, room_category, room_class, market_code, source_code, channel, rate_code,
       room_revenue, day_use_yn, booked_at, cancelled_at, arrival_date, departure_date, etl_run_id, loaded_at,
       guarantee_code, block_id, persons, profile_id, agent_id, company_id
FROM base
WHERE NOT is_pseudo;

-- Business "today" = day after the latest closed night-audit date
CREATE OR REPLACE VIEW hotel.v_today AS
SELECT resort, MAX(business_date) + 1 AS today FROM reporting.v_daily_kpi GROUP BY resort;

-- ---------- tables rebuilt by hotel.refresh_forecast() ----------
CREATE TABLE IF NOT EXISTS hotel.otb_history (
  resort TEXT, stay_date DATE, lead INT, otb_rooms NUMERIC, PRIMARY KEY (resort, stay_date, lead));
ALTER TABLE hotel.otb_history ADD COLUMN IF NOT EXISTS cancelled_later NUMERIC;  -- of those on the books, later cancelled
CREATE TABLE IF NOT EXISTS hotel.pickup_curve (
  resort TEXT, dow INT, lead INT, samples INT, p_low NUMERIC, p50 NUMERIC, p_high NUMERIC);
CREATE TABLE IF NOT EXISTS hotel.forecast_daily (
  resort TEXT, stay_date DATE, lead INT, total_rooms INT, otb_rooms NUMERIC, otb_revenue NUMERIC,
  forecast_rooms NUMERIC, forecast_low NUMERIC, forecast_high NUMERIC,
  stly_otb_rooms NUMERIC, ly_actual_rooms NUMERIC, built_at TIMESTAMP,
  PRIMARY KEY (resort, stay_date));
ALTER TABLE hotel.forecast_daily
  ADD COLUMN IF NOT EXISTS otb_persons       NUMERIC,
  ADD COLUMN IF NOT EXISTS stly_otb_revenue  NUMERIC,
  ADD COLUMN IF NOT EXISTS ly_actual_revenue NUMERIC,
  ADD COLUMN IF NOT EXISTS forecast_adr      NUMERIC,
  ADD COLUMN IF NOT EXISTS forecast_revenue  NUMERIC;
CREATE TABLE IF NOT EXISTS hotel.forecast_snapshot (
  snapshot_date DATE, resort TEXT, stay_date DATE, lead INT, otb_rooms NUMERIC,
  forecast_rooms NUMERIC, forecast_low NUMERIC, forecast_high NUMERIC, built_at TIMESTAMP,
  PRIMARY KEY (snapshot_date, resort, stay_date));
ALTER TABLE hotel.forecast_snapshot ADD COLUMN IF NOT EXISTS forecast_revenue NUMERIC;
CREATE TABLE IF NOT EXISTS hotel.forecast_run_info (
  resort TEXT PRIMARY KEY, built_at TIMESTAMP, revenue_calibration NUMERIC, adr_trend_vs_ly NUMERIC,
  trailing_adr NUMERIC);

DROP FUNCTION IF EXISTS hotel.refresh_forecast();
CREATE OR REPLACE FUNCTION hotel.refresh_forecast(p_full BOOLEAN DEFAULT TRUE) RETURNS TEXT LANGUAGE plpgsql AS $fn$
DECLARE
  v_weeks  INT := hotel.setting('history_weeks')::INT;
  v_lead   INT := hotel.setting('max_lead_days')::INT;
  v_future INT := COALESCE(hotel.setting('future_days'), '730')::INT;   -- v9.2: was a fixed 365
  v_min    INT := hotel.setting('min_samples')::INT;
  v_lyw    NUMERIC := COALESCE(hotel.setting('ly_season_weight'), '0.8')::NUMERIC;
  v_excl   TEXT[] := string_to_array(hotel.setting('excluded_statuses'), ',');
  v_calib  NUMERIC;
  v_growth NUMERIC;
  v_adr90  NUMERIC;
  v_rows   INT;
BEGIN
  -- Work from snapshot tables so the heavy views are calculated once per run
  DROP TABLE IF EXISTS tmp_act, tmp_today, tmp_rn;
  CREATE TEMP TABLE tmp_act AS
    SELECT resort, business_date, rooms_occupied, room_revenue, total_rooms FROM reporting.v_daily_kpi;
  CREATE INDEX ON tmp_act (resort, business_date);
  ANALYZE tmp_act;
  CREATE TEMP TABLE tmp_today AS SELECT resort, MAX(business_date) + 1 AS today FROM tmp_act GROUP BY resort;
  CREATE TEMP TABLE tmp_rn AS
    SELECT v.* FROM hotel.v_room_nights v JOIN tmp_today t ON t.resort = v.resort
    WHERE v.stay_date >= t.today - 400 AND v.stay_date <= t.today + v_future;
  CREATE INDEX ON tmp_rn (resort, stay_date);
  ANALYZE tmp_rn;

  -- 0. Revenue calibration: booked room amounts vs audited room revenue over the last 30 nights
  SELECT SUM(k.room_revenue) / NULLIF(SUM(e.rev), 0) INTO v_calib
  FROM (SELECT r.resort, r.stay_date, SUM(r.room_revenue) AS rev
        FROM tmp_rn r JOIN tmp_today t ON t.resort = r.resort
        WHERE r.stay_date BETWEEN t.today - 30 AND t.today - 1 AND r.cancelled_at IS NULL
          AND COALESCE(r.status, '') NOT IN ('CANCELLED', 'NO SHOW')
        GROUP BY r.resort, r.stay_date) e
  JOIN tmp_act k ON k.resort = e.resort AND k.business_date = e.stay_date;
  IF v_calib IS NULL OR v_calib NOT BETWEEN 0.5 AND 2 THEN v_calib := 1; END IF;

  -- ADR trend: last 90 nights vs the same weekdays last year
  SELECT SUM(c.room_revenue) / NULLIF(SUM(c.rooms_occupied), 0),
         (SUM(c.room_revenue) / NULLIF(SUM(c.rooms_occupied), 0)) /
         NULLIF(SUM(l.room_revenue) / NULLIF(SUM(l.rooms_occupied), 0), 0)
    INTO v_adr90, v_growth
  FROM tmp_act c JOIN tmp_today t ON t.resort = c.resort
  LEFT JOIN tmp_act l ON l.resort = c.resort AND l.business_date = c.business_date - 364
  WHERE c.business_date >= t.today - 90;
  IF v_growth IS NULL OR v_growth NOT BETWEEN 0.5 AND 2 THEN v_growth := 1; END IF;

  -- Steps 1-2 learn booking patterns; intraday refreshes (p_full = false) reuse the last result
  IF p_full OR NOT EXISTS (SELECT 1 FROM hotel.pickup_curve) THEN
  -- 1. What was on the books N days before each past stay date (last 400 nights)
  DELETE FROM hotel.otb_history;   -- DELETE, not TRUNCATE: open dashboards keep reading the old rows until this run commits (no lock-outs or deadlocks)
  INSERT INTO hotel.otb_history (resort, stay_date, lead, otb_rooms, cancelled_later)
  SELECT r.resort, r.stay_date, l.lead,
         COALESCE(SUM(r.rooms) FILTER (
           WHERE r.booked_at::date <= r.stay_date - l.lead
             AND (r.cancelled_at IS NULL OR r.cancelled_at::date > r.stay_date - l.lead)
             AND NOT (r.status = 'CANCELLED' AND r.cancelled_at IS NULL)), 0),
         COALESCE(SUM(r.rooms) FILTER (
           WHERE r.booked_at::date <= r.stay_date - l.lead
             AND r.cancelled_at::date > r.stay_date - l.lead), 0)
  FROM tmp_rn r
  JOIN tmp_today t ON t.resort = r.resort
  CROSS JOIN generate_series(0, v_lead) AS l(lead)
  WHERE r.stay_date < t.today AND r.stay_date >= t.today - 400
  GROUP BY r.resort, r.stay_date, l.lead;

  -- 2. Typical pickup (recent weeks) by weekday and lead; dow 0 = all weekdays
  DELETE FROM hotel.pickup_curve;   -- DELETE, not TRUNCATE: open dashboards keep reading the old rows until this run commits (no lock-outs or deadlocks)
  INSERT INTO hotel.pickup_curve
  SELECT h.resort, COALESCE(EXTRACT(ISODOW FROM h.stay_date)::INT, 0), h.lead, COUNT(*),
         percentile_cont(0.10) WITHIN GROUP (ORDER BY k.rooms_occupied - h.otb_rooms),
         percentile_cont(0.50) WITHIN GROUP (ORDER BY k.rooms_occupied - h.otb_rooms),
         percentile_cont(0.90) WITHIN GROUP (ORDER BY k.rooms_occupied - h.otb_rooms)
  FROM hotel.otb_history h
  JOIN tmp_act k ON k.resort = h.resort AND k.business_date = h.stay_date
  JOIN tmp_today t ON t.resort = h.resort
  WHERE h.stay_date >= t.today - 7 * v_weeks
  GROUP BY GROUPING SETS ((h.resort, EXTRACT(ISODOW FROM h.stay_date), h.lead), (h.resort, h.lead));
  END IF;

  -- 3. Rooms: on the books now, forecast + range (next v_lead nights), pace vs last year (365 nights)
  DELETE FROM hotel.forecast_daily;   -- DELETE, not TRUNCATE: open dashboards keep reading the old rows until this run commits (no lock-outs or deadlocks)
  INSERT INTO hotel.forecast_daily
    (resort, stay_date, lead, total_rooms, otb_rooms, otb_revenue, forecast_rooms, forecast_low,
     forecast_high, stly_otb_rooms, ly_actual_rooms, built_at, stly_otb_revenue, ly_actual_revenue, otb_persons)
  WITH now_otb AS (
    SELECT r.resort, r.stay_date, SUM(r.rooms) AS otb_rooms, SUM(r.room_revenue) * v_calib AS otb_revenue,
           SUM(r.persons) AS otb_persons
    FROM tmp_rn r JOIN tmp_today t ON t.resort = r.resort
    WHERE r.stay_date >= t.today AND r.stay_date <= t.today + v_future
      AND r.cancelled_at IS NULL AND COALESCE(r.status, '') <> ALL (v_excl)
    GROUP BY r.resort, r.stay_date
  ),
  stly AS (   -- on the books at this point last year, same weekday last year
    SELECT r.resort, r.stay_date + 364 AS ty_stay_date, SUM(r.rooms) AS stly_rooms,
           SUM(r.room_revenue) * v_calib AS stly_revenue
    FROM tmp_rn r JOIN tmp_today t ON t.resort = r.resort
    WHERE r.stay_date >= t.today - 364 AND r.stay_date < t.today + 2
      AND r.booked_at::date <= t.today - 364
      AND (r.cancelled_at IS NULL OR r.cancelled_at::date > t.today - 364)
      AND NOT (r.status = 'CANCELLED' AND r.cancelled_at IS NULL)
    GROUP BY r.resort, r.stay_date + 364
  ),
  days AS (
    SELECT t.resort, (t.today + g)::date AS stay_date, g AS lead
    FROM tmp_today t CROSS JOIN generate_series(0, v_future) g
  ),
  base AS (
    SELECT d.resort, d.stay_date, d.lead, p.total_rooms,
           COALESCE(o.otb_rooms, 0) AS otb_rooms, COALESCE(o.otb_revenue, 0) AS otb_revenue,
           COALESCE(o.otb_persons, 0) AS otb_persons,
           s.stly_rooms, s.stly_revenue, k.rooms_occupied AS ly_rooms, k.room_revenue AS ly_revenue,
           pk.p_low AS r_low, pk.p50 AS r_mid, pk.p_high AS r_high,
           ly.n AS ly_n, ly.p_low AS l_low, ly.p50 AS l_mid, ly.p_high AS l_high,
           LEAST(v_lyw, 0.2 + d.lead / 60.0) AS w
    FROM days d
    JOIN administration.property_settings p ON p.resort = d.resort
    LEFT JOIN now_otb o ON o.resort = d.resort AND o.stay_date = d.stay_date
    LEFT JOIN stly s    ON s.resort = d.resort AND s.ty_stay_date = d.stay_date
    LEFT JOIN tmp_act k ON k.resort = d.resort AND k.business_date = d.stay_date - 364
    LEFT JOIN LATERAL (
      SELECT c.p_low, c.p50, c.p_high FROM hotel.pickup_curve c
      WHERE c.resort = d.resort AND c.lead = LEAST(d.lead, v_lead)
        AND (c.dow = EXTRACT(ISODOW FROM d.stay_date)::INT OR c.dow = 0)
      ORDER BY (c.dow <> 0 AND c.samples >= v_min) DESC, c.dow DESC
      LIMIT 1) pk ON TRUE
    LEFT JOIN LATERAL (   -- pickup seen in the same season last year (+/- 10 nights), same lead
      SELECT COUNT(*) AS n,
             percentile_cont(0.10) WITHIN GROUP (ORDER BY kk.rooms_occupied - hh.otb_rooms) AS p_low,
             percentile_cont(0.50) WITHIN GROUP (ORDER BY kk.rooms_occupied - hh.otb_rooms) AS p50,
             percentile_cont(0.90) WITHIN GROUP (ORDER BY kk.rooms_occupied - hh.otb_rooms) AS p_high
      FROM hotel.otb_history hh
      JOIN tmp_act kk ON kk.resort = hh.resort AND kk.business_date = hh.stay_date
      WHERE hh.resort = d.resort AND hh.lead = LEAST(d.lead, v_lead)
        AND hh.stay_date BETWEEN d.stay_date - 374 AND d.stay_date - 354) ly ON d.lead <= v_lead
  )
  SELECT resort, stay_date, lead, total_rooms, otb_rooms, otb_revenue,
         CASE WHEN lead <= v_lead THEN LEAST(total_rooms, GREATEST(0, otb_rooms +
              CASE WHEN ly_n >= v_min THEN (1 - w) * r_mid + w * l_mid ELSE r_mid END)) END,
         CASE WHEN lead <= v_lead THEN LEAST(total_rooms, GREATEST(0, otb_rooms +
              CASE WHEN ly_n >= v_min THEN (1 - w) * r_low + w * l_low ELSE r_low END)) END,
         CASE WHEN lead <= v_lead THEN LEAST(total_rooms, GREATEST(0, otb_rooms +
              CASE WHEN ly_n >= v_min THEN (1 - w) * r_high + w * l_high ELSE r_high END)) END,
         stly_rooms, ly_rooms, now(), stly_revenue, ly_revenue, otb_persons
  FROM base;
  GET DIAGNOSTICS v_rows = ROW_COUNT;

  -- 4. Revenue: forecast ADR = ADR on the books (if enough booked), else last year's ADR x trend
  UPDATE hotel.forecast_daily f
     SET forecast_adr = COALESCE(
           CASE WHEN f.otb_rooms >= 10 THEN f.otb_revenue / f.otb_rooms END,
           f.ly_actual_revenue / NULLIF(f.ly_actual_rooms, 0) * v_growth,
           v_adr90);
  UPDATE hotel.forecast_daily SET forecast_revenue = forecast_rooms * forecast_adr
   WHERE forecast_rooms IS NOT NULL;

  INSERT INTO hotel.forecast_run_info
  SELECT resort, now(), ROUND(v_calib, 4), ROUND(v_growth, 4), ROUND(v_adr90, 2) FROM tmp_today
  ON CONFLICT (resort) DO UPDATE SET built_at = EXCLUDED.built_at,
    revenue_calibration = EXCLUDED.revenue_calibration, adr_trend_vs_ly = EXCLUDED.adr_trend_vs_ly,
    trailing_adr = EXCLUDED.trailing_adr;

  -- 5. Keep today's forecast so accuracy can be measured later
  INSERT INTO hotel.forecast_snapshot
    (snapshot_date, resort, stay_date, lead, otb_rooms, forecast_rooms, forecast_low, forecast_high,
     built_at, forecast_revenue)
  SELECT t.today - 1, f.resort, f.stay_date, f.lead, f.otb_rooms, f.forecast_rooms, f.forecast_low,
         f.forecast_high, f.built_at, f.forecast_revenue
  FROM hotel.forecast_daily f JOIN tmp_today t ON t.resort = f.resort
  WHERE f.forecast_rooms IS NOT NULL
  ON CONFLICT (snapshot_date, resort, stay_date) DO UPDATE
    SET otb_rooms = EXCLUDED.otb_rooms, forecast_rooms = EXCLUDED.forecast_rooms,
        forecast_low = EXCLUDED.forecast_low, forecast_high = EXCLUDED.forecast_high,
        built_at = EXCLUDED.built_at, lead = EXCLUDED.lead, forecast_revenue = EXCLUDED.forecast_revenue;

  RETURN format('forecast rows: %s, revenue calibration %s, ADR trend vs LY %s',
                v_rows, ROUND(v_calib, 3), ROUND(v_growth, 3));
END $fn$;

-- =====================================================================
-- Dashboard-facing views (reporting schema)
-- =====================================================================

-- ---------- REVENUE ACTUALS ----------
DROP VIEW IF EXISTS reporting.v_revenue_daily CASCADE;
CREATE VIEW reporting.v_revenue_daily AS
WITH r AS (
  SELECT resort, business_date::date AS business_date,
         SUM(COALESCE(room_revenue, 0))  AS room_revenue,
         SUM(COALESCE(food_revenue, 0))  AS fb_revenue,
         SUM(COALESCE(other_revenue, 0)) AS other_revenue,
         SUM(COALESCE(room_revenue, 0)) + SUM(COALESCE(food_revenue, 0)) + SUM(COALESCE(other_revenue, 0)) AS total_revenue
  FROM staging.opera_reservation_stat_daily GROUP BY resort, business_date::date)
SELECT r.*, k.rooms_occupied, k.total_rooms, k.adr, k.revpar,
       ROUND(r.total_revenue / NULLIF(k.total_rooms, 0), 2)    AS trevpar,
       ROUND(r.total_revenue / NULLIF(k.rooms_occupied, 0), 2) AS trevpor
FROM r JOIN reporting.v_daily_kpi k ON k.resort = r.resort AND k.business_date = r.business_date;

-- MTD / YTD revenue scorecard vs last year (calendar dates, like the Manager Report)
CREATE VIEW reporting.v_revenue_period_vs_ly AS
WITH latest AS (SELECT resort, MAX(business_date) AS d FROM reporting.v_revenue_daily GROUP BY resort),
w AS (
  SELECT resort, 1 AS sort, 'MTD' AS period, 'This year' AS year_label, date_trunc('month', d)::date AS d_from, d AS d_to FROM latest
  UNION ALL SELECT resort, 2, 'MTD', 'Last year', date_trunc('month', d - INTERVAL '1 year')::date, (d - INTERVAL '1 year')::date FROM latest
  UNION ALL SELECT resort, 3, 'YTD', 'This year', date_trunc('year', d)::date, d FROM latest
  UNION ALL SELECT resort, 4, 'YTD', 'Last year', date_trunc('year', d - INTERVAL '1 year')::date, (d - INTERVAL '1 year')::date FROM latest)
SELECT w.resort, w.sort, w.period, w.year_label, w.d_from, w.d_to,
       SUM(v.rooms_occupied) AS rooms_occupied,
       ROUND(100.0 * SUM(v.rooms_occupied) / NULLIF(SUM(v.total_rooms), 0), 2) AS occupancy_pct,
       ROUND(SUM(v.room_revenue))  AS room_revenue,
       ROUND(SUM(v.fb_revenue))    AS fb_revenue,
       ROUND(SUM(v.other_revenue)) AS other_revenue,
       ROUND(SUM(v.total_revenue)) AS total_revenue,
       ROUND(SUM(v.room_revenue)  / NULLIF(SUM(v.rooms_occupied), 0), 2) AS adr,
       ROUND(SUM(v.room_revenue)  / NULLIF(SUM(v.total_rooms), 0), 2)    AS revpar,
       ROUND(SUM(v.total_revenue) / NULLIF(SUM(v.total_rooms), 0), 2)    AS trevpar
FROM w LEFT JOIN reporting.v_revenue_daily v ON v.resort = w.resort AND v.business_date BETWEEN w.d_from AND w.d_to
GROUP BY w.resort, w.sort, w.period, w.year_label, w.d_from, w.d_to;

-- Monthly revenue vs last year (same days of the month, so a part-month compares fairly) and budget
CREATE VIEW reporting.v_revenue_monthly AS
WITH m AS (
  SELECT resort, date_trunc('month', business_date)::date AS month, COUNT(*) AS days,
         MAX(EXTRACT(DAY FROM business_date))::INT AS last_day,
         SUM(rooms_occupied) AS rooms_occupied, SUM(total_rooms) AS room_nights_available,
         SUM(room_revenue) AS room_revenue, SUM(total_revenue) AS total_revenue
  FROM reporting.v_revenue_daily GROUP BY resort, date_trunc('month', business_date)),
l AS (
  SELECT m.resort, m.month, SUM(v.rooms_occupied) AS rooms_occupied, SUM(v.total_rooms) AS room_nights_available,
         SUM(v.room_revenue) AS room_revenue, SUM(v.total_revenue) AS total_revenue
  FROM m JOIN reporting.v_revenue_daily v ON v.resort = m.resort
   AND date_trunc('month', v.business_date) = (m.month - INTERVAL '1 year')
   AND EXTRACT(DAY FROM v.business_date) <= m.last_day
  GROUP BY m.resort, m.month)
SELECT m.resort, m.month, m.days,
       (m.days < EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))) AS month_in_progress,
       m.rooms_occupied,
       ROUND(100.0 * m.rooms_occupied / NULLIF(m.room_nights_available, 0), 2) AS occupancy_pct,
       ROUND(m.room_revenue) AS room_revenue, ROUND(m.total_revenue) AS total_revenue,
       ROUND(m.room_revenue / NULLIF(m.rooms_occupied, 0), 2) AS adr,
       ROUND(m.room_revenue / NULLIF(m.room_nights_available, 0), 2) AS revpar,
       ROUND(100.0 * l.rooms_occupied / NULLIF(l.room_nights_available, 0), 2) AS ly_occupancy_pct,
       ROUND(l.room_revenue) AS ly_room_revenue, ROUND(l.total_revenue) AS ly_total_revenue,
       ROUND(l.room_revenue / NULLIF(l.rooms_occupied, 0), 2) AS ly_adr,
       ROUND(l.room_revenue / NULLIF(l.room_nights_available, 0), 2) AS ly_revpar,
       ROUND(100 * (m.room_revenue / NULLIF(l.room_revenue, 0) - 1), 1) AS room_revenue_pct_vs_ly,
       b.budget_room_revenue, b.budget_total_revenue,
       CASE WHEN m.days = EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))
            THEN ROUND(100 * (m.room_revenue / NULLIF(b.budget_room_revenue, 0) - 1), 1) END AS room_revenue_pct_vs_budget
FROM m
LEFT JOIN l ON l.resort = m.resort AND l.month = m.month
LEFT JOIN hotel.budget_monthly b ON b.resort = m.resort AND b.month = m.month;

-- ---------- FORECAST ----------
DROP VIEW IF EXISTS reporting.v_forecast_daily;
CREATE VIEW reporting.v_forecast_daily AS
SELECT resort, stay_date, to_char(stay_date, 'Dy') AS weekday, lead AS days_ahead, total_rooms,
       otb_rooms, ROUND(forecast_rooms) AS forecast_rooms,
       ROUND(100.0 * otb_rooms       / total_rooms, 1) AS otb_occupancy_pct,
       ROUND(100.0 * forecast_rooms  / total_rooms, 1) AS forecast_occupancy_pct,
       ROUND(100.0 * forecast_low    / total_rooms, 1) AS forecast_low_pct,
       ROUND(100.0 * forecast_high   / total_rooms, 1) AS forecast_high_pct,
       ROUND(100.0 * stly_otb_rooms  / total_rooms, 1) AS stly_otb_occupancy_pct,
       ROUND(100.0 * ly_actual_rooms / total_rooms, 1) AS ly_actual_occupancy_pct,
       ROUND(otb_revenue) AS otb_room_revenue,
       ROUND(forecast_revenue) AS forecast_room_revenue,
       ROUND(forecast_adr, 2) AS forecast_adr,
       ROUND(forecast_revenue / total_rooms, 2) AS forecast_revpar,
       ROUND(ly_actual_revenue) AS ly_room_revenue,
       ROUND(ly_actual_revenue / NULLIF(ly_actual_rooms, 0), 2) AS ly_adr,
       ROUND(ly_actual_revenue / total_rooms, 2) AS ly_revpar,
       built_at
FROM hotel.forecast_daily
WHERE lead <= hotel.setting('max_lead_days')::INT;

-- Headline horizons: next 7 / 14 / 30 / 60 / 90 nights - occupancy AND revenue
DROP VIEW IF EXISTS reporting.v_forecast_horizons;
CREATE VIEW reporting.v_forecast_horizons AS
SELECT f.resort, h.days AS horizon_days, 'Next ' || h.days || ' nights' AS horizon,
       ROUND(100.0 * SUM(f.otb_rooms)       / SUM(f.total_rooms), 1) AS on_books_pct,
       ROUND(100.0 * SUM(f.forecast_rooms)  / SUM(f.total_rooms), 1) AS forecast_pct,
       ROUND(100.0 * SUM(f.forecast_low)    / SUM(f.total_rooms), 1) AS forecast_low_pct,
       ROUND(100.0 * SUM(f.forecast_high)   / SUM(f.total_rooms), 1) AS forecast_high_pct,
       ROUND(100.0 * SUM(f.stly_otb_rooms)  / SUM(f.total_rooms), 1) AS stly_on_books_pct,
       ROUND(100.0 * SUM(f.ly_actual_rooms) / SUM(f.total_rooms), 1) AS ly_actual_pct,
       ROUND(SUM(f.otb_revenue))        AS on_books_revenue,
       ROUND(SUM(f.forecast_revenue))   AS forecast_revenue,
       ROUND(SUM(f.stly_otb_revenue))   AS stly_on_books_revenue,
       ROUND(SUM(f.ly_actual_revenue))  AS ly_actual_revenue,
       ROUND(SUM(f.forecast_revenue) / NULLIF(SUM(f.forecast_rooms), 0), 2) AS forecast_adr,
       ROUND(SUM(f.forecast_revenue) / SUM(f.total_rooms), 2)              AS forecast_revpar,
       ROUND(SUM(f.ly_actual_revenue) / NULLIF(SUM(f.ly_actual_rooms), 0), 2) AS ly_adr,
       ROUND(SUM(f.ly_actual_revenue) / SUM(f.total_rooms), 2)              AS ly_revpar
FROM hotel.forecast_daily f
CROSS JOIN (VALUES (7), (14), (30), (60), (90)) AS h(days)
WHERE f.lead < h.days
GROUP BY f.resort, h.days;

-- Month-end outlook: actual so far + forecast for the rest of the month, vs budget and last year
DROP VIEW IF EXISTS reporting.v_month_end_outlook;
CREATE VIEW reporting.v_month_end_outlook AS
WITH t AS (SELECT resort, today FROM hotel.v_today),
months AS (
  SELECT t.resort, (date_trunc('month', t.today) + (g || ' months')::INTERVAL)::date AS month
  FROM t CROSS JOIN generate_series(0, 2) g),
act AS (
  SELECT m.resort, m.month, SUM(v.rooms_occupied) AS rooms, SUM(v.room_revenue) AS revenue
  FROM months m JOIN reporting.v_revenue_daily v ON v.resort = m.resort
   AND date_trunc('month', v.business_date) = m.month GROUP BY m.resort, m.month),
fc AS (
  SELECT m.resort, m.month, SUM(f.forecast_rooms) AS rooms, SUM(f.forecast_revenue) AS revenue,
         SUM(f.otb_rooms) AS otb_rooms, COUNT(*) FILTER (WHERE f.forecast_rooms IS NULL) AS nights_beyond_horizon
  FROM months m JOIN hotel.forecast_daily f ON f.resort = m.resort
   AND date_trunc('month', f.stay_date) = m.month GROUP BY m.resort, m.month),
ly AS (
  SELECT m.resort, m.month, SUM(v.rooms_occupied) AS rooms, SUM(v.room_revenue) AS revenue
  FROM months m JOIN reporting.v_revenue_daily v ON v.resort = m.resort
   AND date_trunc('month', v.business_date) = (m.month - INTERVAL '1 year') GROUP BY m.resort, m.month)
SELECT m.resort, m.month,
       COALESCE(a.rooms, 0) AS actual_rooms_to_date, ROUND(COALESCE(a.revenue, 0)) AS actual_revenue_to_date,
       ROUND(COALESCE(a.rooms, 0) + COALESCE(f.rooms, 0)) AS projected_rooms,
       ROUND(COALESCE(a.revenue, 0) + COALESCE(f.revenue, 0)) AS projected_room_revenue,
       ROUND(100.0 * (COALESCE(a.rooms, 0) + COALESCE(f.rooms, 0)) /
             (p.total_rooms * EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))), 1) AS projected_occupancy_pct,
       ROUND((COALESCE(a.revenue, 0) + COALESCE(f.revenue, 0)) / NULLIF(COALESCE(a.rooms, 0) + COALESCE(f.rooms, 0), 0), 2) AS projected_adr,
       ly.rooms AS ly_rooms, ROUND(ly.revenue) AS ly_room_revenue,
       b.budget_rooms_occupied, b.budget_room_revenue,
       ROUND(COALESCE(a.revenue, 0) + COALESCE(f.revenue, 0) - b.budget_room_revenue) AS projected_vs_budget,
       ROUND(COALESCE(a.revenue, 0) + COALESCE(f.revenue, 0) - ly.revenue) AS projected_vs_ly,
       COALESCE(f.nights_beyond_horizon, 0) AS nights_not_yet_forecast
FROM months m
JOIN administration.property_settings p ON p.resort = m.resort
LEFT JOIN act a ON a.resort = m.resort AND a.month = m.month
LEFT JOIN fc f  ON f.resort = m.resort AND f.month = m.month
LEFT JOIN ly    ON ly.resort = m.resort AND ly.month = m.month
LEFT JOIN hotel.budget_monthly b ON b.resort = m.resort AND b.month = m.month;

-- 12-month pace: rooms AND revenue on the books now vs same time last year, by month
DROP VIEW IF EXISTS reporting.v_pace_monthly;
CREATE VIEW reporting.v_pace_monthly AS
SELECT resort, date_trunc('month', stay_date)::date AS month,
       COUNT(*) AS nights_remaining,
       SUM(otb_rooms) AS on_books_rooms, SUM(stly_otb_rooms) AS stly_rooms,
       SUM(otb_rooms) - SUM(stly_otb_rooms) AS rooms_vs_stly,
       ROUND(100.0 * SUM(otb_rooms) / SUM(total_rooms), 1) AS on_books_pct,
       ROUND(100.0 * SUM(stly_otb_rooms) / SUM(total_rooms), 1) AS stly_pct,
       ROUND(100.0 * SUM(ly_actual_rooms) / SUM(total_rooms), 1) AS ly_actual_pct,
       ROUND(SUM(otb_revenue)) AS on_books_revenue,
       ROUND(SUM(stly_otb_revenue)) AS stly_revenue,
       ROUND(SUM(otb_revenue) - SUM(stly_otb_revenue)) AS revenue_vs_stly,
       ROUND(100 * (SUM(otb_revenue) / NULLIF(SUM(stly_otb_revenue), 0) - 1), 1) AS revenue_pct_vs_stly,
       ROUND(SUM(otb_revenue) / NULLIF(SUM(otb_rooms), 0), 2) AS on_books_adr,
       ROUND(SUM(stly_otb_revenue) / NULLIF(SUM(stly_otb_rooms), 0), 2) AS stly_adr,
       ROUND(SUM(ly_actual_revenue)) AS ly_actual_revenue
FROM hotel.forecast_daily
GROUP BY resort, date_trunc('month', stay_date);

-- ---------- BOOKING ACTIVITY ----------
DROP VIEW IF EXISTS reporting.v_pickup_recent;
CREATE VIEW reporting.v_pickup_recent AS
SELECT r.resort, date_trunc('month', r.stay_date)::date AS stay_month,
       COALESCE(SUM(r.rooms) FILTER (WHERE r.booked_at >= now() - INTERVAL '1 day'), 0) -
       COALESCE(SUM(r.rooms) FILTER (WHERE r.cancelled_at >= now() - INTERVAL '1 day'), 0)  AS net_rooms_1d,
       COALESCE(SUM(r.rooms) FILTER (WHERE r.booked_at >= now() - INTERVAL '7 days'), 0)    AS rooms_booked_7d,
       COALESCE(SUM(r.rooms) FILTER (WHERE r.cancelled_at >= now() - INTERVAL '7 days'), 0) AS rooms_cancelled_7d,
       COALESCE(SUM(r.rooms) FILTER (WHERE r.booked_at >= now() - INTERVAL '7 days'), 0) -
       COALESCE(SUM(r.rooms) FILTER (WHERE r.cancelled_at >= now() - INTERVAL '7 days'), 0) AS net_rooms_7d,
       ROUND(COALESCE(SUM(r.room_revenue) FILTER (WHERE r.booked_at >= now() - INTERVAL '7 days'), 0) -
             COALESCE(SUM(r.room_revenue) FILTER (WHERE r.cancelled_at >= now() - INTERVAL '7 days'), 0)) AS net_revenue_7d
FROM hotel.v_room_nights r JOIN hotel.v_today t ON t.resort = r.resort
WHERE r.stay_date >= t.today AND r.stay_date <= t.today + COALESCE(hotel.setting('future_days'), '730')::INT
GROUP BY r.resort, date_trunc('month', r.stay_date);

DROP VIEW IF EXISTS reporting.v_booking_activity;
CREATE VIEW reporting.v_booking_activity AS
WITH b AS (
  SELECT resort, booked_at::date AS d, SUM(rooms) AS rooms, SUM(room_revenue) AS rev FROM hotel.v_room_nights
  WHERE booked_at >= now() - INTERVAL '60 days' GROUP BY 1, 2),
c AS (
  SELECT resort, cancelled_at::date AS d, SUM(rooms) AS rooms, SUM(room_revenue) AS rev FROM hotel.v_room_nights
  WHERE cancelled_at >= now() - INTERVAL '60 days' GROUP BY 1, 2)
SELECT COALESCE(b.resort, c.resort) AS resort, COALESCE(b.d, c.d) AS activity_date,
       COALESCE(b.rooms, 0) AS room_nights_booked, COALESCE(c.rooms, 0) AS room_nights_cancelled,
       COALESCE(b.rooms, 0) - COALESCE(c.rooms, 0) AS net_room_nights,
       ROUND(COALESCE(b.rev, 0) - COALESCE(c.rev, 0)) AS net_room_revenue
FROM b FULL JOIN c ON c.resort = b.resort AND c.d = b.d;

DROP VIEW IF EXISTS reporting.v_booking_window;
CREATE VIEW reporting.v_booking_window AS
WITH res AS (
  SELECT resort, resv_name_id, MIN(arrival_date) AS arrival_date, MIN(booked_at) AS booked_at
  FROM hotel.v_room_nights WHERE cancelled_at IS NULL AND resv_name_id IS NOT NULL
  GROUP BY resort, resv_name_id)
SELECT resort, date_trunc('month', arrival_date)::date AS arrival_month, COUNT(*) AS reservations,
       ROUND(AVG(arrival_date - booked_at::date), 1) AS avg_days_booked_ahead,
       ROUND(100.0 * AVG(CASE WHEN arrival_date - booked_at::date <= 7 THEN 1 ELSE 0 END), 1) AS pct_within_7_days,
       ROUND(100.0 * AVG(CASE WHEN arrival_date - booked_at::date > 90 THEN 1 ELSE 0 END), 1) AS pct_over_90_days
FROM res
WHERE arrival_date >= date_trunc('month', now()) - INTERVAL '12 months' AND arrival_date < now()::date
GROUP BY resort, date_trunc('month', arrival_date);

-- ---------- OPERATIONS ----------
DROP VIEW IF EXISTS reporting.v_arrivals_departures;
CREATE VIEW reporting.v_arrivals_departures AS
WITH act AS (
  SELECT * FROM hotel.v_room_nights
  WHERE cancelled_at IS NULL
    AND COALESCE(status, '') <> ALL (string_to_array(hotel.setting('excluded_statuses'), ','))),
arr AS (SELECT resort, stay_date AS day, SUM(rooms) AS rooms FROM act WHERE stay_date = arrival_date GROUP BY 1, 2),
dep AS (SELECT resort, departure_date AS day, SUM(rooms) AS rooms FROM act WHERE stay_date = departure_date - 1 GROUP BY 1, 2)
SELECT f.resort, f.stay_date AS day, to_char(f.stay_date, 'Dy') AS weekday,
       COALESCE(a.rooms, 0) AS arrival_rooms, COALESCE(d.rooms, 0) AS departure_rooms,
       f.otb_rooms AS in_house_rooms, ROUND(f.forecast_rooms) AS forecast_rooms
FROM hotel.forecast_daily f
LEFT JOIN arr a ON a.resort = f.resort AND a.day = f.stay_date
LEFT JOIN dep d ON d.resort = f.resort AND d.day = f.stay_date
WHERE f.lead < 14;

DROP VIEW IF EXISTS reporting.v_cancellations_monthly;
CREATE VIEW reporting.v_cancellations_monthly AS
SELECT resort, date_trunc('month', business_date)::date AS month,
       SUM(cancelled_rooms) AS cancelled_rooms, SUM(no_show_rooms) AS no_show_rooms,
       SUM(arrival_rooms) AS arrival_rooms,
       ROUND(100.0 * SUM(no_show_rooms) / NULLIF(SUM(arrival_rooms) + SUM(no_show_rooms), 0), 2) AS no_show_pct,
       ROUND(100.0 * SUM(cancelled_rooms) / NULLIF(SUM(arrival_rooms) + SUM(cancelled_rooms), 0), 1) AS cancellation_pct
FROM reporting.v_daily_kpi
GROUP BY resort, date_trunc('month', business_date);

-- ---------- BUSINESS MIX (segment economics) ----------
DROP VIEW IF EXISTS reporting.v_business_mix CASCADE;
CREATE VIEW reporting.v_business_mix AS
WITH latest AS (SELECT resort, MAX(business_date) AS d FROM reporting.v_daily_kpi GROUP BY resort),
w AS (
  SELECT resort, 'MTD' AS period, 'This year' AS year_label, date_trunc('month', d)::date AS d_from, d AS d_to FROM latest
  UNION ALL SELECT resort, 'MTD', 'Last year', date_trunc('month', d - INTERVAL '1 year')::date, (d - INTERVAL '1 year')::date FROM latest
  UNION ALL SELECT resort, 'YTD', 'This year', date_trunc('year', d)::date, d FROM latest
  UNION ALL SELECT resort, 'YTD', 'Last year', date_trunc('year', d - INTERVAL '1 year')::date, (d - INTERVAL '1 year')::date FROM latest),
s AS (
  SELECT resort, business_date::date AS bd, COALESCE(nights, 0) AS nights, COALESCE(room_revenue, 0) AS room_revenue,
         COALESCE(market_code, 'Unknown') AS market_code, COALESCE(channel, 'Unknown') AS channel,
         COALESCE(source_code, 'Unknown') AS source_code, COALESCE(room_category, 'Unknown') AS room_category
  FROM staging.opera_reservation_stat_daily),
u AS (
  SELECT resort, bd, nights, room_revenue, 'Market segment' AS dimension, market_code AS value FROM s
  UNION ALL SELECT resort, bd, nights, room_revenue, 'Channel', channel FROM s
  UNION ALL SELECT resort, bd, nights, room_revenue, 'Source', source_code FROM s
  UNION ALL SELECT resort, bd, nights, room_revenue, 'Room type', room_category FROM s)
SELECT w.resort, w.period, w.year_label, u.dimension, u.value,
       SUM(u.nights) AS room_nights, ROUND(SUM(u.room_revenue)) AS room_revenue,
       ROUND(SUM(u.room_revenue) / NULLIF(SUM(u.nights), 0), 2) AS adr,
       ROUND(100.0 * SUM(u.nights) / NULLIF(SUM(SUM(u.nights)) OVER (PARTITION BY w.resort, w.period, w.year_label, u.dimension), 0), 1) AS share_of_nights_pct,
       ROUND(100.0 * SUM(u.room_revenue) / NULLIF(SUM(SUM(u.room_revenue)) OVER (PARTITION BY w.resort, w.period, w.year_label, u.dimension), 0), 1) AS share_of_revenue_pct
FROM w JOIN u ON u.resort = w.resort AND u.bd BETWEEN w.d_from AND w.d_to
GROUP BY w.resort, w.period, w.year_label, u.dimension, u.value;

-- Segment scorecard: this year vs last year side by side (one row per segment/channel/...)
CREATE VIEW reporting.v_mix_vs_ly AS
SELECT t.resort, t.period, t.dimension, t.value,
       t.room_nights, l.room_nights AS ly_room_nights,
       t.room_revenue, l.room_revenue AS ly_room_revenue,
       ROUND(100 * (t.room_revenue / NULLIF(l.room_revenue, 0) - 1), 1) AS revenue_pct_vs_ly,
       t.adr, l.adr AS ly_adr, ROUND(t.adr - l.adr, 2) AS adr_vs_ly,
       t.share_of_revenue_pct, l.share_of_revenue_pct AS ly_share_of_revenue_pct
FROM reporting.v_business_mix t
LEFT JOIN reporting.v_business_mix l ON l.resort = t.resort AND l.period = t.period
  AND l.dimension = t.dimension AND l.value = t.value AND l.year_label = 'Last year'
WHERE t.year_label = 'This year';

-- On the books by market segment, next 90 nights
DROP VIEW IF EXISTS reporting.v_otb_by_segment;
CREATE VIEW reporting.v_otb_by_segment AS
SELECT r.resort, COALESCE(r.market_code, 'Unknown') AS market_code,
       SUM(r.rooms) AS on_books_rooms, ROUND(SUM(r.room_revenue) * COALESCE(MAX(i.revenue_calibration), 1)) AS on_books_revenue,
       ROUND(SUM(r.room_revenue) * COALESCE(MAX(i.revenue_calibration), 1) / NULLIF(SUM(r.rooms), 0), 2) AS on_books_adr
FROM hotel.v_room_nights r JOIN hotel.v_today t ON t.resort = r.resort
LEFT JOIN hotel.forecast_run_info i ON i.resort = r.resort
WHERE r.stay_date >= t.today AND r.stay_date < t.today + 90 AND r.cancelled_at IS NULL
  AND COALESCE(r.status, '') <> ALL (string_to_array(hotel.setting('excluded_statuses'), ','))
GROUP BY r.resort, COALESCE(r.market_code, 'Unknown');

-- ---------- FORECAST ACCURACY ----------
DROP VIEW IF EXISTS reporting.v_forecast_accuracy;
CREATE VIEW reporting.v_forecast_accuracy AS
SELECT s.resort,
       CASE WHEN s.lead <= 7 THEN '1-7 days ahead' WHEN s.lead <= 14 THEN '8-14 days ahead'
            WHEN s.lead <= 30 THEN '15-30 days ahead' ELSE '31-90 days ahead' END AS horizon,
       COUNT(*) AS forecasts_checked,
       ROUND(AVG(ABS(s.forecast_rooms - k.rooms_occupied)), 1) AS avg_error_rooms,
       ROUND(100.0 * AVG(ABS(s.forecast_rooms - k.rooms_occupied)) / NULLIF(AVG(k.total_rooms), 0), 1) AS avg_error_occ_pts,
       ROUND(100.0 * AVG(ABS(s.forecast_revenue - k.room_revenue)) / NULLIF(AVG(k.room_revenue), 0), 1) AS avg_revenue_error_pct,
       ROUND(100.0 * AVG(CASE WHEN k.rooms_occupied BETWEEN s.forecast_low AND s.forecast_high THEN 1 ELSE 0 END), 0) AS pct_within_range
FROM hotel.forecast_snapshot s
JOIN reporting.v_daily_kpi k ON k.resort = s.resort AND k.business_date = s.stay_date
GROUP BY s.resort, 2;

DROP VIEW IF EXISTS reporting.v_forecast_backtest;
CREATE VIEW reporting.v_forecast_backtest AS
SELECT h.resort, h.lead AS days_ahead, COUNT(*) AS nights_tested,
       ROUND(AVG(ABS(h.otb_rooms + c.p50 - k.rooms_occupied)), 1) AS avg_error_rooms,
       ROUND(100.0 * AVG(ABS(h.otb_rooms + c.p50 - k.rooms_occupied)) / AVG(k.total_rooms), 1) AS avg_error_occ_pts,
       ROUND(100.0 * AVG(CASE WHEN k.rooms_occupied BETWEEN h.otb_rooms + c.p_low AND h.otb_rooms + c.p_high THEN 1 ELSE 0 END), 0) AS pct_within_range
FROM hotel.otb_history h
JOIN reporting.v_daily_kpi k ON k.resort = h.resort AND k.business_date = h.stay_date
JOIN hotel.pickup_curve c ON c.resort = h.resort AND c.lead = h.lead AND c.dow = 0
JOIN hotel.v_today t ON t.resort = h.resort
WHERE h.lead IN (1, 3, 7, 14, 30, 60, 90) AND h.stay_date >= t.today - 7 * hotel.setting('history_weeks')::INT
GROUP BY h.resort, h.lead;
