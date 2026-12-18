-- =====================================================================
-- OPERA Analytics - Phase 10: executive analytics layer
-- Applied by scripts/build_forecast.py after 06 (runs as opera_etl, safe to re-run).
--
-- Definitions (confirmed with management, 26 Nov 2026):
--   Fiscal year         : per property (setup step 6), e.g. 1 June - 31 May labelled FY2026/27 or FY2027
--   Paid room nights    : rooms occupied less complimentary and house-use rooms
--   Paid occupancy      : paid room nights / available room nights (280 rooms)
--   Total occupancy     : all occupied rooms (incl. comp & house use) / available - = OPERA Manager Report
--   Avg rate (paid)     : room revenue / paid room nights (before travel-agent commission)
--   RevPAR              : room revenue / available room nights
--   TRevPAR             : total revenue (rooms + F&B + other) / available room nights
--   Guest nights        : adults + children staying each night (basis for cost-per-guest later)
--   "Last year" (LY)    : same weekday 364 days earlier for days/weeks; same calendar dates for months/YTD
--   "LY-2"              : two years earlier (useful while LY is distorted, e.g. Hurricane Melissa, Nov 2025)
-- =====================================================================

-- Re-create cleanly (views below may change shape between versions)
DROP VIEW IF EXISTS reporting.v_exec_daily, reporting.v_exec_weekly, reporting.v_exec_monthly, reporting.v_scorecard,
  reporting.v_scorecard_num, reporting.v_scorecard_budget, reporting.v_fiscal_years, reporting.v_best_periods,
  reporting.v_forecast_monthly, reporting.v_actual_vs_forecast, reporting.v_guest_forecast, reporting.v_otb_security,
  reporting.v_cancellation_impact, reporting.v_ops_daily, reporting.v_mix_paid, reporting.v_glossary,
  reporting.v_demand_alerts, reporting.v_cancellation_forecast, reporting.v_repeat_guests,
  reporting.v_guest_loyalty, reporting.v_events, hotel.v_cancel_curve, hotel.v_periods, hotel.v_paid_share CASCADE;

-- ---------- helpers ----------
-- v9: properties and their settings (written by sync_settings.py from config/settings.json)
CREATE TABLE IF NOT EXISTS hotel.properties (
  resort TEXT PRIMARY KEY, display_name TEXT NOT NULL,
  fiscal_start_month INT NOT NULL DEFAULT 1 CHECK (fiscal_start_month BETWEEN 1 AND 12),
  currency TEXT, time_zone TEXT, holiday_countries TEXT[], history_from DATE,
  is_default BOOLEAN NOT NULL DEFAULT FALSE, active BOOLEAN NOT NULL DEFAULT TRUE, updated_at TIMESTAMP DEFAULT now());
-- v9.1: how the fiscal year is named - 'start' = FY2026/27 (both years), 'end' = FY2027 (the year it ends in)
ALTER TABLE hotel.properties ADD COLUMN IF NOT EXISTS fiscal_label TEXT NOT NULL DEFAULT 'start';

-- the property a report connection is set to (Metabase JDBC option app.property); NULL = all properties
CREATE OR REPLACE FUNCTION hotel.current_property() RETURNS TEXT LANGUAGE sql STABLE AS
$$ SELECT NULLIF(NULLIF(upper(current_setting('app.property', true)), ''), 'ALL') $$;

-- fiscal year start month of a property (the connection's property, else the default property); 6 = June until settings are synced,
-- so an install upgraded from 8.x keeps its June-May fiscal year
CREATE OR REPLACE FUNCTION hotel.fy_start_month(p_resort TEXT DEFAULT NULL) RETURNS INT LANGUAGE sql STABLE AS
$$ SELECT COALESCE((SELECT fiscal_start_month FROM hotel.properties
                    WHERE active AND (resort = COALESCE(p_resort, hotel.current_property())
                                      OR (COALESCE(p_resort, hotel.current_property()) IS NULL AND is_default))
                    ORDER BY (resort = COALESCE(p_resort, hotel.current_property())) DESC NULLS LAST LIMIT 1),
                   (SELECT fiscal_start_month FROM hotel.properties WHERE is_default LIMIT 1), 6) $$;

CREATE OR REPLACE FUNCTION hotel.fy_start(d DATE, p_resort TEXT) RETURNS DATE LANGUAGE sql STABLE AS
$$ SELECT make_date(EXTRACT(YEAR FROM d)::INT
                    - CASE WHEN EXTRACT(MONTH FROM d) < hotel.fy_start_month(p_resort) THEN 1 ELSE 0 END,
                    hotel.fy_start_month(p_resort), 1) $$;

CREATE OR REPLACE FUNCTION hotel.fy_start(d DATE) RETURNS DATE LANGUAGE sql STABLE AS
$$ SELECT hotel.fy_start(d, NULL) $$;

-- FY2026/27 for a fiscal year that crosses January (or FY2027 when the property names years by their end), FY2026
-- for a calendar fiscal year
CREATE OR REPLACE FUNCTION hotel.fy_label_style(p_resort TEXT DEFAULT NULL) RETURNS TEXT LANGUAGE sql STABLE AS
$$ SELECT COALESCE((SELECT fiscal_label FROM hotel.properties
                    WHERE active AND (resort = COALESCE(p_resort, hotel.current_property())
                                      OR (COALESCE(p_resort, hotel.current_property()) IS NULL AND is_default))
                    ORDER BY (resort = COALESCE(p_resort, hotel.current_property())) DESC NULLS LAST LIMIT 1), 'start') $$;

CREATE OR REPLACE FUNCTION hotel.fy_label(d DATE, p_resort TEXT DEFAULT NULL) RETURNS TEXT LANGUAGE sql STABLE AS
$$ SELECT 'FY' || CASE
          WHEN hotel.fy_start_month(p_resort) = 1 THEN EXTRACT(YEAR FROM hotel.fy_start(d, p_resort))::INT::TEXT
          WHEN hotel.fy_label_style(p_resort) = 'end' THEN (EXTRACT(YEAR FROM hotel.fy_start(d, p_resort))::INT + 1)::TEXT
          ELSE EXTRACT(YEAR FROM hotel.fy_start(d, p_resort))::INT || '/' ||
               lpad(((EXTRACT(YEAR FROM hotel.fy_start(d, p_resort))::INT + 1) % 100)::TEXT, 2, '0') END $$;

-- Budget: one row per month. Load from the budget file (see README).
ALTER TABLE hotel.budget_monthly
  ADD COLUMN IF NOT EXISTS budget_paid_room_nights NUMERIC,
  ADD COLUMN IF NOT EXISTS budget_comp_hu_pct      NUMERIC,
  ADD COLUMN IF NOT EXISTS budget_adr              NUMERIC;

-- Guest-country to region (edit freely; unknown codes fall into 'Other')
CREATE TABLE IF NOT EXISTS hotel.region_map (country_code TEXT PRIMARY KEY, region TEXT NOT NULL);
INSERT INTO hotel.region_map VALUES
 ('US','USA'),('USA','USA'),('CA','Canada'),('CAN','Canada'),('JM','Jamaica'),('JAM','Jamaica'),
 ('GB','Europe'),('UK','Europe'),('GBR','Europe'),('DE','Europe'),('DEU','Europe'),('FR','Europe'),('FRA','Europe'),
 ('IT','Europe'),('ITA','Europe'),('ES','Europe'),('ESP','Europe'),('NL','Europe'),('NLD','Europe'),
 ('BE','Europe'),('BEL','Europe'),('CH','Europe'),('CHE','Europe'),('AT','Europe'),('AUT','Europe'),
 ('IE','Europe'),('IRL','Europe'),('SE','Europe'),('SWE','Europe'),('NO','Europe'),('NOR','Europe'),
 ('DK','Europe'),('DNK','Europe'),('FI','Europe'),('FIN','Europe'),('PT','Europe'),('PRT','Europe'),
 ('PL','Europe'),('POL','Europe'),('CZ','Europe'),('CZE','Europe'),('GR','Europe'),('GRC','Europe'),
 ('HU','Europe'),('HUN','Europe'),('RU','Europe'),('RUS','Europe'),('UA','Europe'),('UKR','Europe')
ON CONFLICT (country_code) DO NOTHING;

INSERT INTO hotel.region_map VALUES
 ('BR','South America'),('BRA','South America'),('AR','South America'),('ARG','South America'),
 ('CL','South America'),('CHL','South America'),('CO','South America'),('COL','South America'),
 ('PE','South America'),('PER','South America'),('VE','South America'),('VEN','South America'),
 ('EC','South America'),('ECU','South America'),('UY','South America'),('URY','South America'),
 ('PY','South America'),('PRY','South America'),('BO','South America'),('BOL','South America')
ON CONFLICT (country_code) DO NOTHING;

-- Booking-source code to reporting category (from OPERA Template - Source Codes, Nov 2026).
--   category        : reporting line (Hotel Direct, ReservHotel, Tour Operator ...)
--   split_by_region : TRUE = show as "<category> - <guest region>" (tour operators per region)
--   fixed_region    : region to use instead of the guest's (South America codes)
--   groups_override : TRUE = a booking inside a group block counts as "Groups" whatever its code
-- Unmapped codes show as "Other (<code>)". Edit with SQL; the next refresh picks it up.
CREATE TABLE IF NOT EXISTS hotel.source_category_map (source_code TEXT PRIMARY KEY, category TEXT NOT NULL);
ALTER TABLE hotel.source_category_map
  ADD COLUMN IF NOT EXISTS description TEXT, ADD COLUMN IF NOT EXISTS source_group TEXT,
  ADD COLUMN IF NOT EXISTS split_by_region BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS fixed_region TEXT,
  ADD COLUMN IF NOT EXISTS groups_override BOOLEAN NOT NULL DEFAULT TRUE;
INSERT INTO hotel.source_category_map (source_code, description, source_group, category, split_by_region, fixed_region, groups_override) VALUES
 ('DIRHTL',  'Direct Hotel',             'DIRECT', 'Hotel Direct',  FALSE, NULL, TRUE),
 ('DIRCDYN', 'Cendyn marketing flag - not a booking source', 'DIRECT', 'Hotel Direct', FALSE, NULL, TRUE),
 ('DIRCRS',  'Direct CRS (ReservHotel)', 'DIRECT', 'ReservHotel',   FALSE, NULL, TRUE),
 ('CRS',     'CRS',                      'WHLSL',  'Tour Operator', TRUE,  NULL, TRUE),
 ('WHLCR',   'Wholesale Credit',         'WHLSL',  'Tour Operator', TRUE,  NULL, TRUE),
 ('WHLSR',   'Wholesaler No Credit',     'WHLSL',  'Tour Operator', TRUE,  NULL, TRUE),
 ('ALLOT',   'Allotment',                'WHLSL',  'Tour Operator', TRUE,  NULL, FALSE),
 ('RTLCRS',  'Retail CRS',               'RETAIL', 'Tour Operator', TRUE,  NULL, TRUE),
 ('RTLHTL',  'Retail Hotel',             'RETAIL', 'Tour Operator', TRUE,  NULL, TRUE),
 ('SARTL',   'South America Retail',     'SOAMER', 'Tour Operator', TRUE,  'South America', TRUE),
 ('SAWHL',   'South America Wholesale',  'SOAMER', 'Tour Operator', TRUE,  'South America', TRUE)
ON CONFLICT (source_code) DO NOTHING;
-- DIRCDYN is a Cendyn (guest marketing) flag, not a booking source; any booking still carrying it
-- stays with Hotel Direct (its OPERA source group is DIRECT) so no revenue drops out of the totals.
UPDATE hotel.source_category_map SET description = 'Cendyn marketing flag - not a booking source'
WHERE source_code = 'DIRCDYN';

-- Market-code names (loaded by extract_rooms.py)
CREATE TABLE IF NOT EXISTS staging.opera_market_codes (
  market_code TEXT, parent_market_code TEXT, description TEXT, inactive_date DATE, loaded_at TIMESTAMP DEFAULT now());

-- Travel agent / company names (business accounts only; loaded by extract_accounts.py from the
-- DBA's view OPERA.V_ANALYTICS_ACCOUNTS - no individual guest profiles)
CREATE TABLE IF NOT EXISTS staging.opera_accounts (
  name_id BIGINT PRIMARY KEY, name_type TEXT, account_name TEXT, loaded_at TIMESTAMP DEFAULT now());
ALTER TABLE staging.opera_reservation_stat_daily ADD COLUMN IF NOT EXISTS agent_id NUMERIC,
  ADD COLUMN IF NOT EXISTS company_id NUMERIC;

-- Guarantee code to deposit status (extend as needed)
CREATE TABLE IF NOT EXISTS hotel.guarantee_map (guarantee_code TEXT PRIMARY KEY, category TEXT NOT NULL);
INSERT INTO hotel.guarantee_map VALUES
 ('DEPRCV', 'Deposit received'), ('DEPEXP', 'Deposit expected'), ('CHECKED IN', 'In house')
ON CONFLICT (guarantee_code) DO NOTHING;

-- ---------- daily actuals table (fast for dashboards; rebuilt each refresh) ----------
CREATE TABLE IF NOT EXISTS hotel.daily_actuals (
  resort TEXT, business_date DATE, fy_start DATE, fy_label TEXT, total_rooms INT,
  rooms_occupied NUMERIC, paid_rooms NUMERIC, comp_rooms NUMERIC, hu_rooms NUMERIC, group_rooms NUMERIC,
  guest_nights NUMERIC, arrival_rooms NUMERIC, arrival_persons NUMERIC, departure_rooms NUMERIC,
  no_show_rooms NUMERIC, cancelled_rooms NUMERIC, early_departure_rooms NUMERIC, walkin_rooms NUMERIC,
  room_revenue NUMERIC, fb_revenue NUMERIC, other_revenue NUMERIC, total_revenue NUMERIC,
  PRIMARY KEY (resort, business_date));

CREATE TABLE IF NOT EXISTS hotel.daily_mix (
  resort TEXT, business_date DATE, market_code TEXT, source_code TEXT, channel TEXT, room_category TEXT,
  region TEXT, is_group BOOLEAN, paid_rooms NUMERIC, rooms_occupied NUMERIC, room_revenue NUMERIC);
CREATE INDEX IF NOT EXISTS ix_daily_mix ON hotel.daily_mix (resort, business_date);
ALTER TABLE hotel.daily_mix ADD COLUMN IF NOT EXISTS agent_id BIGINT, ADD COLUMN IF NOT EXISTS company_id BIGINT,
  ADD COLUMN IF NOT EXISTS cfo_source TEXT, ADD COLUMN IF NOT EXISTS total_revenue NUMERIC;

CREATE OR REPLACE FUNCTION hotel.refresh_actuals() RETURNS TEXT LANGUAGE plpgsql AS $fn$
DECLARE v_rows INT;
BEGIN
  DELETE FROM hotel.daily_actuals;   -- DELETE, not TRUNCATE: open dashboards keep reading the old rows until this run commits (no lock-outs or deadlocks)
  INSERT INTO hotel.daily_actuals
  SELECT s.resort, s.business_date::date, hotel.fy_start(s.business_date::date), hotel.fy_label(s.business_date::date),
         MAX(p.total_rooms),
         SUM(COALESCE(s.nights, 0)),
         SUM(CASE WHEN COALESCE(s.complimentary_yn, 'N') <> 'Y' AND COALESCE(s.house_use_yn, 'N') <> 'Y' THEN COALESCE(s.nights, 0) ELSE 0 END),
         SUM(CASE WHEN s.complimentary_yn = 'Y' THEN COALESCE(s.nights, 0) ELSE 0 END),
         SUM(CASE WHEN s.house_use_yn = 'Y' AND COALESCE(s.complimentary_yn, 'N') <> 'Y' THEN COALESCE(s.nights, 0) ELSE 0 END),
         SUM(CASE WHEN s.allotment_header_id IS NOT NULL THEN COALESCE(s.nights, 0) ELSE 0 END),
         SUM(CASE WHEN COALESCE(s.nights, 0) > 0 THEN COALESCE(s.adults, 0) + COALESCE(s.children, 0) ELSE 0 END),
         SUM(COALESCE(s.arr_rooms, 0)), SUM(COALESCE(s.arr_persons, 0)), SUM(COALESCE(s.dep_rooms, 0)),
         SUM(COALESCE(s.no_show_rooms, 0)), SUM(COALESCE(s.cancelled_rooms, 0)),
         SUM(CASE WHEN COALESCE(s.dep_rooms, 0) > 0 AND s.trunc_end_date < s.original_end_date THEN s.dep_rooms ELSE 0 END),
         SUM(CASE WHEN s.walkin_yn = 'Y' THEN COALESCE(s.arr_rooms, 0) ELSE 0 END),
         SUM(COALESCE(s.room_revenue, 0)), SUM(COALESCE(s.food_revenue, 0)), SUM(COALESCE(s.other_revenue, 0)),
         SUM(COALESCE(s.room_revenue, 0) + COALESCE(s.food_revenue, 0) + COALESCE(s.other_revenue, 0))
  FROM staging.opera_reservation_stat_daily s
  JOIN administration.property_settings p ON p.resort = s.resort
  GROUP BY s.resort, s.business_date::date;
  GET DIAGNOSTICS v_rows = ROW_COUNT;

  DELETE FROM hotel.daily_mix;   -- DELETE, not TRUNCATE: open dashboards keep reading the old rows until this run commits (no lock-outs or deadlocks)
  INSERT INTO hotel.daily_mix (resort, business_date, market_code, source_code, channel, room_category, region, is_group,
                               agent_id, company_id, cfo_source, paid_rooms, rooms_occupied, room_revenue, total_revenue)
  WITH b AS (
    SELECT s.*, COALESCE(rm.region, CASE WHEN COALESCE(s.country, s.nationality) IS NULL THEN 'Unknown' ELSE 'Other' END) AS g_region,
           s.allotment_header_id IS NOT NULL AS g_is_group
    FROM staging.opera_reservation_stat_daily s
    LEFT JOIN hotel.region_map rm ON rm.country_code = UPPER(COALESCE(s.country, s.nationality)))
  SELECT b.resort, b.business_date::date, COALESCE(b.market_code, '?'), COALESCE(b.source_code, '?'),
         COALESCE(b.channel, '?'), COALESCE(b.room_category, '?'), b.g_region, b.g_is_group,
         b.agent_id::BIGINT, b.company_id::BIGINT,
         CASE WHEN b.g_is_group AND COALESCE(sc.groups_override, TRUE) THEN 'Groups'
              WHEN sc.category IS NULL THEN 'Other (' || COALESCE(b.source_code, 'no code') || ')'
              WHEN sc.split_by_region THEN sc.category || ' - ' || COALESCE(sc.fixed_region, b.g_region)
              ELSE sc.category END,
         SUM(CASE WHEN COALESCE(b.complimentary_yn, 'N') <> 'Y' AND COALESCE(b.house_use_yn, 'N') <> 'Y' THEN COALESCE(b.nights, 0) ELSE 0 END),
         SUM(COALESCE(b.nights, 0)), SUM(COALESCE(b.room_revenue, 0)),
         SUM(COALESCE(b.room_revenue, 0) + COALESCE(b.food_revenue, 0) + COALESCE(b.other_revenue, 0))
  FROM b LEFT JOIN hotel.source_category_map sc ON sc.source_code = b.source_code
  GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11;
  ANALYZE hotel.daily_actuals; ANALYZE hotel.daily_mix;
  RETURN format('actuals: %s days', v_rows);
END $fn$;

-- =====================================================================
-- Views for dashboards and the Executive Report
-- =====================================================================

-- Daily, with last year (same weekday) and two years back
CREATE OR REPLACE VIEW reporting.v_exec_daily AS
SELECT d.resort, d.business_date, to_char(d.business_date, 'Dy') AS weekday, d.fy_label, d.total_rooms,
       d.paid_rooms, d.rooms_occupied, d.comp_rooms + d.hu_rooms AS comp_hu_rooms, d.guest_nights,
       ROUND(100.0 * d.paid_rooms / d.total_rooms, 2)               AS paid_occ_pct,
       ROUND(100.0 * d.rooms_occupied / d.total_rooms, 2)           AS total_occ_pct,
       ROUND(100.0 * (d.comp_rooms + d.hu_rooms) / d.total_rooms, 2) AS comp_hu_pct,
       d.room_revenue, d.total_revenue,
       ROUND(d.room_revenue / NULLIF(d.paid_rooms, 0), 2)           AS avg_rate_paid,
       ROUND(d.room_revenue / d.total_rooms, 2)                     AS revpar,
       ROUND(d.total_revenue / d.total_rooms, 2)                    AS trevpar,
       ROUND(d.total_revenue / NULLIF(d.guest_nights, 0), 2)        AS revenue_per_guest_night,
       ROUND(100.0 * l.paid_rooms / l.total_rooms, 2)               AS ly_paid_occ_pct,
       ROUND(100.0 * l.rooms_occupied / l.total_rooms, 2)           AS ly_total_occ_pct,
       ROUND(l.room_revenue / NULLIF(l.paid_rooms, 0), 2)           AS ly_avg_rate_paid,
       ROUND(l.room_revenue / l.total_rooms, 2)                     AS ly_revpar,
       ROUND(l.total_revenue / l.total_rooms, 2)                    AS ly_trevpar,
       l.room_revenue AS ly_room_revenue, l.total_revenue AS ly_total_revenue,
       ROUND(100.0 * l2.paid_rooms / l2.total_rooms, 2)             AS ly2_paid_occ_pct
FROM hotel.daily_actuals d
LEFT JOIN hotel.daily_actuals l  ON l.resort = d.resort  AND l.business_date  = d.business_date - 364
LEFT JOIN hotel.daily_actuals l2 ON l2.resort = d.resort AND l2.business_date = d.business_date - 728;

-- Weekly (Monday start) vs same week last year and two years back - filter by week_start
CREATE OR REPLACE VIEW reporting.v_exec_weekly AS
WITH w AS (
  SELECT resort, date_trunc('week', business_date)::date AS week_start, COUNT(*) AS days,
         SUM(total_rooms) AS avail, SUM(paid_rooms) AS paid, SUM(rooms_occupied) AS occ,
         SUM(comp_rooms + hu_rooms) AS comp_hu, SUM(room_revenue) AS room_rev, SUM(total_revenue) AS total_rev,
         SUM(guest_nights) AS guests, SUM(arrival_rooms) AS arrivals
  FROM hotel.daily_actuals GROUP BY resort, date_trunc('week', business_date))
SELECT w.resort, w.week_start, (w.week_start + 6) AS week_end, hotel.fy_label(w.week_start) AS fy_label,
       EXTRACT(WEEK FROM w.week_start)::INT AS week_no, w.days,
       w.paid AS paid_room_nights, ROUND(100.0 * w.paid / w.avail, 2) AS paid_occ_pct,
       ROUND(100.0 * w.occ / w.avail, 2) AS total_occ_pct, ROUND(100.0 * w.comp_hu / w.avail, 2) AS comp_hu_pct,
       ROUND(w.room_rev) AS room_revenue, ROUND(w.total_rev) AS total_revenue,
       ROUND(w.room_rev / NULLIF(w.paid, 0), 2) AS avg_rate_paid, ROUND(w.room_rev / w.avail, 2) AS revpar,
       w.guests AS guest_nights, w.arrivals AS arrival_rooms,
       ROUND(100.0 * l.paid / l.avail, 2) AS ly_paid_occ_pct, ROUND(100.0 * l.occ / l.avail, 2) AS ly_total_occ_pct,
       ROUND(l.room_rev) AS ly_room_revenue, ROUND(l.room_rev / NULLIF(l.paid, 0), 2) AS ly_avg_rate_paid,
       ROUND(100.0 * w.paid / w.avail - 100.0 * l.paid / l.avail, 2) AS paid_occ_pts_vs_ly,
       ROUND(100 * (w.room_rev / NULLIF(l.room_rev, 0) - 1), 1) AS room_revenue_pct_vs_ly,
       ROUND(100.0 * l2.paid / l2.avail, 2) AS ly2_paid_occ_pct
FROM w
LEFT JOIN w l  ON l.resort  = w.resort AND l.week_start  = w.week_start - 364
LEFT JOIN w l2 ON l2.resort = w.resort AND l2.week_start = w.week_start - 728;

-- Monthly (fiscal) with LY, LY-2 and budget; LY uses the same days when the month is in progress
CREATE OR REPLACE VIEW reporting.v_exec_monthly AS
WITH m AS (
  SELECT resort, date_trunc('month', business_date)::date AS month, COUNT(*) AS days,
         MAX(EXTRACT(DAY FROM business_date))::INT AS last_day,
         SUM(total_rooms) AS avail, SUM(paid_rooms) AS paid, SUM(rooms_occupied) AS occ,
         SUM(comp_rooms + hu_rooms) AS comp_hu, SUM(room_revenue) AS room_rev, SUM(total_revenue) AS total_rev,
         SUM(guest_nights) AS guests
  FROM hotel.daily_actuals GROUP BY resort, date_trunc('month', business_date)),
prior AS (
  SELECT m.resort, m.month, k.years,
         SUM(d.total_rooms) AS avail, SUM(d.paid_rooms) AS paid, SUM(d.rooms_occupied) AS occ, SUM(d.room_revenue) AS room_rev,
         SUM(d.total_revenue) AS total_rev
  FROM m CROSS JOIN (VALUES (1), (2)) k(years)
  JOIN hotel.daily_actuals d ON d.resort = m.resort
   AND date_trunc('month', d.business_date) = (m.month - make_interval(years => k.years))
   AND EXTRACT(DAY FROM d.business_date) <= m.last_day
  GROUP BY m.resort, m.month, k.years)
SELECT m.resort, m.month, hotel.fy_label(m.month, m.resort) AS fy_label,
       ((EXTRACT(MONTH FROM m.month)::INT - hotel.fy_start_month(m.resort) + 12) % 12) + 1 AS fiscal_month_no,
       m.days, m.paid AS paid_room_nights, ROUND(100.0 * m.paid / m.avail, 2) AS paid_occ_pct,
       ROUND(100.0 * m.occ / m.avail, 2) AS total_occ_pct, ROUND(100.0 * m.comp_hu / m.avail, 2) AS comp_hu_pct,
       ROUND(m.room_rev) AS room_revenue, ROUND(m.total_rev) AS total_revenue,
       ROUND(m.room_rev / NULLIF(m.paid, 0), 2) AS avg_rate_paid, ROUND(m.room_rev / m.avail, 2) AS revpar,
       ROUND(m.total_rev / m.avail, 2) AS trevpar, m.guests AS guest_nights,
       ROUND(m.total_rev / NULLIF(m.guests, 0), 2) AS revenue_per_guest_night,
       ROUND(100.0 * l.paid / l.avail, 2) AS ly_paid_occ_pct, ROUND(l.room_rev) AS ly_room_revenue,
       ROUND(l.room_rev / NULLIF(l.paid, 0), 2) AS ly_avg_rate_paid, ROUND(l.total_rev) AS ly_total_revenue,
       ROUND(100.0 * l2.paid / l2.avail, 2) AS ly2_paid_occ_pct, ROUND(l2.room_rev) AS ly2_room_revenue,
       b.budget_paid_room_nights,
       ROUND(100.0 * b.budget_paid_room_nights / (m.avail / m.days * EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))), 2) AS budget_paid_occ_pct,
       b.budget_room_revenue, b.budget_adr, b.budget_total_revenue
FROM m
LEFT JOIN prior l  ON l.resort  = m.resort AND l.month  = m.month AND l.years = 1
LEFT JOIN prior l2 ON l2.resort = m.resort AND l2.month = m.month AND l2.years = 2
LEFT JOIN hotel.budget_monthly b ON b.resort = m.resort AND b.month = m.month;

-- Period windows: month-to-date and fiscal-year-to-date for this year, LY, LY-2 (calendar-aligned)
CREATE OR REPLACE VIEW hotel.v_periods AS
WITH latest AS (SELECT resort, MAX(business_date) AS d FROM hotel.daily_actuals GROUP BY resort)
SELECT resort, 'MTD' AS period, k.yrs,
       (date_trunc('month', d) - make_interval(years => k.yrs))::date AS d_from, (d - make_interval(years => k.yrs))::date AS d_to, d
FROM latest CROSS JOIN (VALUES (0), (1), (2)) k(yrs)
UNION ALL
SELECT resort, 'FYTD', k.yrs, (hotel.fy_start(d) - make_interval(years => k.yrs))::date, (d - make_interval(years => k.yrs))::date, d
FROM latest CROSS JOIN (VALUES (0), (1), (2)) k(yrs);

-- Numeric scorecard (the Financial Short Form, OPERA lines) - one row per period/year
CREATE OR REPLACE VIEW reporting.v_scorecard_num AS
SELECT p.resort, p.period, p.yrs, p.d_from, p.d_to,
       SUM(a.paid_rooms) AS paid_room_nights,
       ROUND(100.0 * SUM(a.paid_rooms) / NULLIF(SUM(a.total_rooms), 0), 2) AS paid_occ_pct,
       ROUND(100.0 * SUM(a.comp_rooms + a.hu_rooms) / NULLIF(SUM(a.total_rooms), 0), 2) AS comp_hu_pct,
       ROUND(100.0 * SUM(a.rooms_occupied) / NULLIF(SUM(a.total_rooms), 0), 2) AS total_occ_pct,
       ROUND(SUM(a.room_revenue)) AS room_revenue,
       ROUND(SUM(a.room_revenue) / NULLIF(SUM(a.paid_rooms), 0), 2) AS avg_rate_paid,
       ROUND(SUM(a.room_revenue) / NULLIF(SUM(a.total_rooms), 0), 2) AS revpar,
       ROUND(SUM(a.fb_revenue + a.other_revenue)) AS other_revenue,
       ROUND(SUM(a.total_revenue)) AS total_revenue,
       ROUND(SUM(a.total_revenue) / NULLIF(SUM(a.total_rooms), 0), 2) AS trevpar,
       SUM(a.guest_nights) AS guest_nights,
       ROUND(SUM(a.total_revenue) / NULLIF(SUM(a.guest_nights), 0), 2) AS revenue_per_guest_night,
       SUM(a.arrival_rooms) AS arrival_rooms,
       ROUND(SUM(a.rooms_occupied) / NULLIF(SUM(a.arrival_rooms), 0), 1) AS avg_length_of_stay,
       SUM(a.cancelled_rooms) AS cancelled_rooms, SUM(a.no_show_rooms) AS no_show_rooms
FROM hotel.v_periods p
LEFT JOIN hotel.daily_actuals a ON a.resort = p.resort AND a.business_date BETWEEN p.d_from AND p.d_to
GROUP BY p.resort, p.period, p.yrs, p.d_from, p.d_to;

-- Budget for the same windows (current month pro-rated by days elapsed)
CREATE OR REPLACE VIEW reporting.v_scorecard_budget AS
SELECT p.resort, p.period,
       ROUND(SUM(b.budget_paid_room_nights * f.share)) AS paid_room_nights,
       ROUND(SUM(b.budget_room_revenue * f.share)) AS room_revenue,
       ROUND(SUM(b.budget_total_revenue * f.share)) AS total_revenue,
       ROUND(100.0 * SUM(b.budget_paid_room_nights * f.share) / NULLIF(SUM(f.avail), 0), 2) AS paid_occ_pct,
       ROUND(SUM(b.budget_room_revenue * f.share) / NULLIF(SUM(b.budget_paid_room_nights * f.share), 0), 2) AS avg_rate_paid,
       MAX(b.budget_comp_hu_pct) AS comp_hu_pct
FROM hotel.v_periods p
JOIN hotel.budget_monthly b ON b.resort = p.resort AND b.month BETWEEN date_trunc('month', p.d_from) AND p.d_to
CROSS JOIN LATERAL (
  SELECT LEAST(1.0, (LEAST(p.d_to, (b.month + INTERVAL '1 month' - INTERVAL '1 day')::date) - b.month + 1)::NUMERIC /
               EXTRACT(DAY FROM (b.month + INTERVAL '1 month' - INTERVAL '1 day'))) AS share,
         (SELECT total_rooms FROM administration.property_settings s WHERE s.resort = p.resort) *
         (LEAST(p.d_to, (b.month + INTERVAL '1 month' - INTERVAL '1 day')::date) - b.month + 1) AS avail) f
WHERE p.yrs = 0
GROUP BY p.resort, p.period;

-- Formatted scorecard (text, ready to read) - rows = measures, columns = Budget / This year / LY / LY-2
CREATE OR REPLACE VIEW reporting.v_scorecard AS
WITH n AS (SELECT * FROM reporting.v_scorecard_num),
b AS (SELECT * FROM reporting.v_scorecard_budget),
measures AS (
  SELECT * FROM (VALUES
    (1,  'Paid room nights',                    'int'),
    (2,  'Paid occupancy',                      'pct'),
    (3,  'Comp & house use',                    'pct'),
    (4,  'Total occupancy',                     'pct'),
    (5,  'Room revenue',                        'usd0'),
    (6,  'Average rate per paid room',          'usd2'),
    (7,  'Revenue per available room (RevPAR)', 'usd2'),
    (8,  'F&B and other revenue',               'usd0'),
    (9,  'Total revenue',                       'usd0'),
    (10, 'Total revenue per available room',    'usd2'),
    (11, 'Guest nights',                        'int'),
    (12, 'Total revenue per guest night',       'usd2'),
    (13, 'Arriving rooms',                      'int'),
    (14, 'Average length of stay (nights)',     'num1'),
    (15, 'Cancelled rooms',                     'int'),
    (16, 'No-show rooms',                       'int')) v(ord, measure, fmt)),
vals AS (
  SELECT n.resort, n.period, n.yrs, r.ord, r.measure, r.fmt,
         CASE r.ord WHEN 1 THEN n.paid_room_nights WHEN 2 THEN n.paid_occ_pct WHEN 3 THEN n.comp_hu_pct
                    WHEN 4 THEN n.total_occ_pct WHEN 5 THEN n.room_revenue WHEN 6 THEN n.avg_rate_paid
                    WHEN 7 THEN n.revpar WHEN 8 THEN n.other_revenue WHEN 9 THEN n.total_revenue
                    WHEN 10 THEN n.trevpar WHEN 11 THEN n.guest_nights WHEN 12 THEN n.revenue_per_guest_night
                    WHEN 13 THEN n.arrival_rooms WHEN 14 THEN n.avg_length_of_stay WHEN 15 THEN n.cancelled_rooms
                    WHEN 16 THEN n.no_show_rooms END AS v
  FROM n CROSS JOIN measures r),
bud AS (
  SELECT b.resort, b.period, r.ord,
         CASE r.ord WHEN 1 THEN b.paid_room_nights WHEN 2 THEN b.paid_occ_pct WHEN 3 THEN b.comp_hu_pct
                    WHEN 5 THEN b.room_revenue WHEN 6 THEN b.avg_rate_paid WHEN 9 THEN b.total_revenue END AS v
  FROM b CROSS JOIN measures r),
fmt AS (
  SELECT resort, period, yrs, ord, measure,
         CASE WHEN v IS NULL THEN '-'
              WHEN fmt = 'pct'  THEN to_char(v, 'FM990.00') || '%'
              WHEN fmt = 'usd0' THEN '$' || to_char(v, 'FM999,999,999,990')
              WHEN fmt = 'usd2' THEN '$' || to_char(v, 'FM999,990.00')
              WHEN fmt = 'num1' THEN to_char(v, 'FM990.0')
              ELSE to_char(v, 'FM999,999,990') END AS txt
  FROM vals),
budfmt AS (
  SELECT b.resort, b.period, b.ord,
         CASE WHEN b.v IS NULL THEN '-' WHEN r.fmt = 'pct' THEN to_char(b.v, 'FM990.00') || '%'
              WHEN r.fmt = 'usd0' THEN '$' || to_char(b.v, 'FM999,999,999,990')
              WHEN r.fmt = 'usd2' THEN '$' || to_char(b.v, 'FM999,990.00')
              ELSE to_char(b.v, 'FM999,999,990') END AS txt
  FROM bud b JOIN measures r ON r.ord = b.ord)
SELECT f0.resort, f0.ord, f0.measure,
       COALESCE(bm.txt, '-') AS "Month - Budget", f0.txt AS "Month - This year", f1.txt AS "Month - Last year",
       f2.txt AS "Month - 2 years ago",
       COALESCE(bfy.txt, '-') AS "FYTD - Budget", y0.txt AS "FYTD - This year", y1.txt AS "FYTD - Last year",
       y2.txt AS "FYTD - 2 years ago"
FROM fmt f0
JOIN fmt f1 ON f1.resort = f0.resort AND f1.ord = f0.ord AND f1.period = 'MTD' AND f1.yrs = 1
JOIN fmt f2 ON f2.resort = f0.resort AND f2.ord = f0.ord AND f2.period = 'MTD' AND f2.yrs = 2
JOIN fmt y0 ON y0.resort = f0.resort AND y0.ord = f0.ord AND y0.period = 'FYTD' AND y0.yrs = 0
JOIN fmt y1 ON y1.resort = f0.resort AND y1.ord = f0.ord AND y1.period = 'FYTD' AND y1.yrs = 1
JOIN fmt y2 ON y2.resort = f0.resort AND y2.ord = f0.ord AND y2.period = 'FYTD' AND y2.yrs = 2
LEFT JOIN budfmt bm ON bm.resort = f0.resort AND bm.ord = f0.ord AND bm.period = 'MTD'
LEFT JOIN budfmt bfy ON bfy.resort = f0.resort AND bfy.ord = f0.ord AND bfy.period = 'FYTD'
WHERE f0.period = 'MTD' AND f0.yrs = 0;

-- Fiscal-year summary: every fiscal year, full and to-date (same days) for fair comparison
CREATE OR REPLACE VIEW reporting.v_fiscal_years AS
WITH latest AS (SELECT resort, MAX(business_date) AS d FROM hotel.daily_actuals GROUP BY resort),
fy AS (
  SELECT a.resort, a.fy_start, a.fy_label, COUNT(*) AS days,
         SUM(a.total_rooms) AS avail, SUM(a.paid_rooms) AS paid, SUM(a.rooms_occupied) AS occ,
         SUM(a.room_revenue) AS room_rev, SUM(a.total_revenue) AS total_rev, SUM(a.guest_nights) AS guests,
         SUM(a.arrival_rooms) AS arrivals, SUM(a.cancelled_rooms) AS cancels, SUM(a.no_show_rooms) AS noshows,
         -- same days of the fiscal year as elapsed in the current one
         SUM(a.total_rooms) FILTER (WHERE a.business_date - a.fy_start <= l.d - hotel.fy_start(l.d)) AS avail_td,
         SUM(a.paid_rooms) FILTER (WHERE a.business_date - a.fy_start <= l.d - hotel.fy_start(l.d)) AS paid_td,
         SUM(a.room_revenue) FILTER (WHERE a.business_date - a.fy_start <= l.d - hotel.fy_start(l.d)) AS room_rev_td,
         SUM(a.total_revenue) FILTER (WHERE a.business_date - a.fy_start <= l.d - hotel.fy_start(l.d)) AS total_rev_td
  FROM hotel.daily_actuals a JOIN latest l ON l.resort = a.resort
  GROUP BY a.resort, a.fy_start, a.fy_label)
SELECT resort, fy_start, fy_label, days, days < 365 AS partial_year,
       paid AS paid_room_nights, ROUND(100.0 * paid / avail, 2) AS paid_occ_pct, ROUND(100.0 * occ / avail, 2) AS total_occ_pct,
       ROUND(room_rev) AS room_revenue, ROUND(total_rev) AS total_revenue,
       ROUND(room_rev / NULLIF(paid, 0), 2) AS avg_rate_paid, ROUND(room_rev / avail, 2) AS revpar,
       ROUND(total_rev / avail, 2) AS trevpar, guests AS guest_nights,
       ROUND(total_rev / NULLIF(guests, 0), 2) AS revenue_per_guest_night,
       ROUND(occ::NUMERIC / NULLIF(arrivals, 0), 1) AS avg_length_of_stay,
       cancels AS cancelled_rooms, noshows AS no_show_rooms,
       ROUND(100.0 * paid_td / NULLIF(avail_td, 0), 2) AS paid_occ_pct_to_date,
       ROUND(room_rev_td) AS room_revenue_to_date, ROUND(total_rev_td) AS total_revenue_to_date,
       ROUND(room_rev_td / NULLIF(paid_td, 0), 2) AS avg_rate_paid_to_date
FROM fy;

-- Best weeks and months by paid occupancy, ranked within each fiscal year
CREATE OR REPLACE VIEW reporting.v_best_periods AS
SELECT * FROM (
  SELECT 'Week' AS period_type, w.resort, w.fy_label, w.week_start AS period_start,
         to_char(w.week_start, 'DD Mon') || ' - ' || to_char(w.week_end, 'DD Mon YYYY') AS period,
         w.paid_occ_pct, w.ly_paid_occ_pct, w.paid_occ_pts_vs_ly, w.paid_room_nights, w.room_revenue,
         w.avg_rate_paid, w.room_revenue_pct_vs_ly,
         RANK() OVER (PARTITION BY w.resort, w.fy_label ORDER BY w.paid_occ_pct DESC) AS rank_in_year
  FROM reporting.v_exec_weekly w WHERE w.days = 7
  UNION ALL
  SELECT 'Month', m.resort, m.fy_label, m.month, to_char(m.month, 'Month YYYY'),
         m.paid_occ_pct, m.ly_paid_occ_pct, ROUND(m.paid_occ_pct - m.ly_paid_occ_pct, 2), m.paid_room_nights,
         m.room_revenue, m.avg_rate_paid, ROUND(100 * (m.room_revenue / NULLIF(m.ly_room_revenue, 0) - 1), 1),
         RANK() OVER (PARTITION BY m.resort, m.fy_label ORDER BY m.paid_occ_pct DESC)
  FROM reporting.v_exec_monthly m
  WHERE m.days = EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))
) x WHERE rank_in_year <= 10;

-- ---------- FORECAST, EXECUTIVE VIEW ----------
-- Paid share of occupied rooms (trailing 90 nights) converts total-occupancy forecasts to paid
CREATE OR REPLACE VIEW hotel.v_paid_share AS
SELECT a.resort, SUM(a.paid_rooms)::NUMERIC / NULLIF(SUM(a.rooms_occupied), 0) AS paid_share
FROM hotel.daily_actuals a JOIN (SELECT resort, MAX(business_date) AS d FROM hotel.daily_actuals GROUP BY resort) l
  ON l.resort = a.resort AND a.business_date > l.d - 90
GROUP BY a.resort;

-- Monthly outlook to fiscal-year end: actual so far + forecast for the rest ("Occupancy Forecast @ date")
CREATE OR REPLACE VIEW reporting.v_forecast_monthly AS
WITH t AS (SELECT resort, today FROM hotel.v_today),
months AS (
  SELECT t.resort, gs::date AS month FROM t
  CROSS JOIN generate_series(date_trunc('month', t.today), (hotel.fy_start(t.today) + INTERVAL '23 months'), INTERVAL '1 month') gs
  WHERE gs < hotel.fy_start(t.today) + INTERVAL '12 months' OR gs < date_trunc('month', t.today) + INTERVAL '6 months'),
act AS (
  SELECT a.resort, date_trunc('month', a.business_date)::date AS month, SUM(a.paid_rooms) AS paid, SUM(a.rooms_occupied) AS occ,
         SUM(a.room_revenue) AS rev FROM hotel.daily_actuals a GROUP BY 1, 2),
fc AS (
  SELECT f.resort, date_trunc('month', f.stay_date)::date AS month,
         SUM(COALESCE(f.forecast_rooms, f.otb_rooms)) AS occ, SUM(COALESCE(f.forecast_low, f.otb_rooms)) AS occ_low,
         SUM(COALESCE(f.forecast_high, f.otb_rooms)) AS occ_high, SUM(f.otb_rooms) AS otb,
         SUM(COALESCE(f.forecast_revenue, f.otb_revenue)) AS rev, COUNT(*) FILTER (WHERE f.forecast_rooms IS NULL) AS on_books_only_nights
  FROM hotel.forecast_daily f GROUP BY 1, 2),
ly AS (
  SELECT a.resort, (date_trunc('month', a.business_date) + INTERVAL '1 year')::date AS month,
         SUM(a.paid_rooms) AS paid, SUM(a.total_rooms) AS avail FROM hotel.daily_actuals a GROUP BY 1, 2),
ly2 AS (
  SELECT a.resort, (date_trunc('month', a.business_date) + INTERVAL '2 years')::date AS month,
         SUM(a.paid_rooms) AS paid, SUM(a.total_rooms) AS avail FROM hotel.daily_actuals a GROUP BY 1, 2)
SELECT m.resort, m.month, hotel.fy_label(m.month) AS fy_label,
       p.total_rooms * EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))::INT AS avail,
       ROUND(100.0 * (COALESCE(a.paid, 0) + COALESCE(fc.occ, 0) * ps.paid_share) /
             (p.total_rooms * EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))), 1) AS forecast_paid_occ_pct,
       ROUND(100.0 * (COALESCE(a.paid, 0) + COALESCE(fc.occ_low, 0) * ps.paid_share) /
             (p.total_rooms * EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))), 1) AS forecast_low_pct,
       ROUND(100.0 * (COALESCE(a.paid, 0) + COALESCE(fc.occ_high, 0) * ps.paid_share) /
             (p.total_rooms * EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))), 1) AS forecast_high_pct,
       ROUND(100.0 * (COALESCE(a.occ, 0) + COALESCE(fc.occ, 0)) /
             (p.total_rooms * EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))), 1) AS forecast_total_occ_pct,
       ROUND(100.0 * (COALESCE(a.paid, 0) + COALESCE(fc.otb, 0) * ps.paid_share) /
             (p.total_rooms * EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))), 1) AS on_books_paid_occ_pct,
       ROUND(COALESCE(a.rev, 0) + COALESCE(fc.rev, 0)) AS forecast_room_revenue,
       ROUND(100.0 * ly.paid / ly.avail, 2) AS ly_paid_occ_pct, ROUND(100.0 * ly2.paid / ly2.avail, 2) AS ly2_paid_occ_pct,
       ROUND(100.0 * b.budget_paid_room_nights /
             (p.total_rooms * EXTRACT(DAY FROM (m.month + INTERVAL '1 month' - INTERVAL '1 day'))), 1) AS budget_paid_occ_pct,
       b.budget_room_revenue, COALESCE(fc.on_books_only_nights, 0) AS nights_on_books_only,
       COALESCE(a.paid, 0) > 0 AS month_started
FROM months m
JOIN administration.property_settings p ON p.resort = m.resort
CROSS JOIN LATERAL (SELECT COALESCE((SELECT paid_share FROM hotel.v_paid_share s WHERE s.resort = m.resort), 0.95) AS paid_share) ps
LEFT JOIN act a  ON a.resort = m.resort AND a.month = m.month
LEFT JOIN fc     ON fc.resort = m.resort AND fc.month = m.month
LEFT JOIN ly     ON ly.resort = m.resort AND ly.month = m.month
LEFT JOIN ly2    ON ly2.resort = m.resort AND ly2.month = m.month
LEFT JOIN hotel.budget_monthly b ON b.resort = m.resort AND b.month = m.month;

-- Daily actual vs what was forecast 7 days before and at the start of the month (current + previous month)
CREATE OR REPLACE VIEW reporting.v_actual_vs_forecast AS
SELECT a.resort, a.business_date, to_char(a.business_date, 'Dy') AS weekday,
       ROUND(100.0 * a.rooms_occupied / a.total_rooms, 1) AS actual_total_occ_pct,
       ROUND(100.0 * a.paid_rooms / a.total_rooms, 1) AS actual_paid_occ_pct,
       ROUND(100.0 * s7.forecast_rooms / a.total_rooms, 1) AS forecast_7_days_before_pct,
       ROUND(100.0 * sm.forecast_rooms / a.total_rooms, 1) AS forecast_at_month_start_pct,
       ROUND(100.0 * (a.rooms_occupied - s7.forecast_rooms) / a.total_rooms, 1) AS diff_vs_7_day_forecast_pts
FROM hotel.daily_actuals a
LEFT JOIN hotel.forecast_snapshot s7 ON s7.resort = a.resort AND s7.stay_date = a.business_date
       AND s7.snapshot_date = a.business_date - 7
LEFT JOIN LATERAL (
  SELECT x.forecast_rooms FROM hotel.forecast_snapshot x
  WHERE x.resort = a.resort AND x.stay_date = a.business_date
    AND x.snapshot_date <= date_trunc('month', a.business_date)::date
  ORDER BY x.snapshot_date DESC LIMIT 1) sm ON TRUE
WHERE a.business_date >= date_trunc('month', (SELECT MAX(business_date) FROM hotel.daily_actuals)) - INTERVAL '1 month';

-- Guests: on the books and forecast for the next 30 nights (F&B and staffing planning)
CREATE OR REPLACE VIEW reporting.v_guest_forecast AS
SELECT f.resort, f.stay_date, to_char(f.stay_date, 'Dy') AS weekday, f.lead AS days_ahead,
       f.otb_rooms, ROUND(f.otb_persons) AS guests_on_books,
       ROUND(f.otb_persons / NULLIF(f.otb_rooms, 0), 2) AS guests_per_room,
       ROUND(f.forecast_rooms) AS forecast_rooms,
       ROUND(f.forecast_rooms * COALESCE(f.otb_persons / NULLIF(f.otb_rooms, 0), 1.9)) AS forecast_guests,
       ld.guest_nights AS ly_guests
FROM hotel.forecast_daily f
LEFT JOIN hotel.daily_actuals ld ON ld.resort = f.resort AND ld.business_date = f.stay_date - 364
WHERE f.lead < 30;

-- Revenue secured: bookings on the books by deposit status and group vs individual, next 6 months
CREATE OR REPLACE VIEW reporting.v_otb_security AS
SELECT r.resort, date_trunc('month', r.stay_date)::date AS stay_month,
       COALESCE(g.category, COALESCE(r.guarantee_code, 'No guarantee code')) AS deposit_status,
       CASE WHEN r.block_id IS NOT NULL THEN 'Group / block' ELSE 'Individual' END AS business_type,
       SUM(r.rooms) AS room_nights,
       ROUND(SUM(r.room_revenue) * COALESCE(MAX(i.revenue_calibration), 1)) AS room_revenue
FROM hotel.v_room_nights r
JOIN hotel.v_today t ON t.resort = r.resort
LEFT JOIN hotel.guarantee_map g ON g.guarantee_code = r.guarantee_code
LEFT JOIN hotel.forecast_run_info i ON i.resort = r.resort
WHERE r.stay_date >= t.today AND r.stay_date < t.today + 183 AND r.cancelled_at IS NULL
  AND COALESCE(r.status, '') <> ALL (string_to_array(hotel.setting('excluded_statuses'), ','))
GROUP BY 1, 2, 3, 4;

-- Cancellations and no-shows: room nights and revenue lost, by stay month, with how late they cancelled
CREATE OR REPLACE VIEW reporting.v_cancellation_impact AS
SELECT r.resort, date_trunc('month', r.stay_date)::date AS stay_month,
       SUM(r.rooms) FILTER (WHERE r.cancelled_at IS NOT NULL) AS cancelled_room_nights,
       ROUND(SUM(r.room_revenue) FILTER (WHERE r.cancelled_at IS NOT NULL) * COALESCE(MAX(i.revenue_calibration), 1)) AS cancelled_revenue,
       SUM(r.rooms) FILTER (WHERE r.cancelled_at IS NOT NULL AND r.stay_date - r.cancelled_at::date <= 7) AS cancelled_within_7_days,
       SUM(r.rooms) FILTER (WHERE r.cancelled_at IS NOT NULL AND r.stay_date - r.cancelled_at::date BETWEEN 8 AND 30) AS cancelled_8_to_30_days,
       SUM(r.rooms) FILTER (WHERE r.cancelled_at IS NOT NULL AND r.stay_date - r.cancelled_at::date > 30) AS cancelled_over_30_days,
       SUM(r.rooms) FILTER (WHERE r.status = 'NO SHOW') AS no_show_room_nights,
       ROUND(SUM(r.room_revenue) FILTER (WHERE r.status = 'NO SHOW') * COALESCE(MAX(i.revenue_calibration), 1)) AS no_show_revenue
FROM staging.opera_room_nights r
LEFT JOIN hotel.forecast_run_info i ON i.resort = r.resort
WHERE COALESCE(r.day_use_yn, 'N') <> 'Y'
  AND (r.departure_date IS NULL OR r.stay_date < r.departure_date)
  AND NOT (COALESCE(r.pseudo_yn, 'N') = 'Y' OR r.room_category LIKE '-%')
GROUP BY r.resort, date_trunc('month', r.stay_date);

-- Daily operations, last 30 nights (actuals)
CREATE OR REPLACE VIEW reporting.v_ops_daily AS
SELECT resort, business_date, to_char(business_date, 'Dy') AS weekday, arrival_rooms, arrival_persons,
       departure_rooms, early_departure_rooms, walkin_rooms, no_show_rooms, cancelled_rooms,
       rooms_occupied, guest_nights
FROM hotel.daily_actuals
WHERE business_date > (SELECT MAX(business_date) FROM hotel.daily_actuals) - 30;

-- ---------- BUSINESS MIX (paid room nights, share, change) ----------
CREATE OR REPLACE VIEW reporting.v_mix_paid AS
WITH p AS (SELECT * FROM hotel.v_periods WHERE yrs IN (0, 1)),
src AS (
  SELECT p.resort, p.period, p.yrs, 'Guest region' AS dimension, m.region AS value, SUM(m.paid_rooms) AS paid, SUM(m.room_revenue) AS rev
  FROM p JOIN hotel.daily_mix m ON m.resort = p.resort AND m.business_date BETWEEN p.d_from AND p.d_to GROUP BY 1, 2, 3, 4, 5
  UNION ALL
  SELECT p.resort, p.period, p.yrs, 'Booking source', COALESCE(m.cfo_source, m.source_code), SUM(m.paid_rooms), SUM(m.room_revenue)
  FROM p JOIN hotel.daily_mix m ON m.resort = p.resort AND m.business_date BETWEEN p.d_from AND p.d_to GROUP BY 1, 2, 3, 4, 5
  UNION ALL
  SELECT p.resort, p.period, p.yrs, 'OPERA source code', m.source_code, SUM(m.paid_rooms), SUM(m.room_revenue)
  FROM p JOIN hotel.daily_mix m ON m.resort = p.resort AND m.business_date BETWEEN p.d_from AND p.d_to GROUP BY 1, 2, 3, 4, 5
  UNION ALL
  SELECT p.resort, p.period, p.yrs, 'Market segment',
         COALESCE(MAX(mc.description) || ' (' || m.market_code || ')', m.market_code), SUM(m.paid_rooms), SUM(m.room_revenue)
  FROM p JOIN hotel.daily_mix m ON m.resort = p.resort AND m.business_date BETWEEN p.d_from AND p.d_to
  LEFT JOIN staging.opera_market_codes mc ON mc.market_code = m.market_code
  GROUP BY p.resort, p.period, p.yrs, m.market_code
  UNION ALL
  SELECT p.resort, p.period, p.yrs, 'Channel', m.channel, SUM(m.paid_rooms), SUM(m.room_revenue)
  FROM p JOIN hotel.daily_mix m ON m.resort = p.resort AND m.business_date BETWEEN p.d_from AND p.d_to GROUP BY 1, 2, 3, 4, 5
  UNION ALL
  SELECT p.resort, p.period, p.yrs, 'Group vs individual', CASE WHEN m.is_group THEN 'Group / block' ELSE 'Individual' END,
         SUM(m.paid_rooms), SUM(m.room_revenue)
  FROM p JOIN hotel.daily_mix m ON m.resort = p.resort AND m.business_date BETWEEN p.d_from AND p.d_to GROUP BY 1, 2, 3, 4, 5)
SELECT t.resort, t.period, t.dimension, t.value,
       t.paid AS paid_room_nights,
       ROUND(100.0 * t.paid / NULLIF(SUM(t.paid) OVER (PARTITION BY t.resort, t.period, t.dimension), 0), 1) AS share_pct,
       l.paid AS ly_paid_room_nights,
       ROUND(100.0 * l.paid / NULLIF(SUM(l.paid) OVER (PARTITION BY t.resort, t.period, t.dimension), 0), 1) AS ly_share_pct,
       t.paid - COALESCE(l.paid, 0) AS change_room_nights,
       ROUND(t.rev) AS room_revenue, ROUND(l.rev) AS ly_room_revenue,
       ROUND(t.rev / NULLIF(t.paid, 0), 2) AS avg_rate_paid
FROM src t
LEFT JOIN src l ON l.resort = t.resort AND l.period = t.period AND l.dimension = t.dimension AND l.value = t.value AND l.yrs = 1
WHERE t.yrs = 0;

-- Glossary (also shown on the dashboard and in the PDF)
CREATE OR REPLACE VIEW reporting.v_glossary AS
SELECT * FROM (VALUES
 (1, 'Paid occupancy', 'Share of the hotel''s 280 rooms sold to paying guests (excludes complimentary and house-use rooms).'),
 (2, 'Total occupancy', 'Share of rooms occupied by anyone, including comp and house use. Matches the OPERA Manager Report.'),
 (3, 'Comp & house use', 'Rooms given free (complimentary) or used by the hotel (house use), as a share of all rooms.'),
 (4, 'Average rate per paid room (ADR)', 'Room revenue divided by paid room nights: the average price a paying guest pays per night. Before travel-agent commission.'),
 (5, 'RevPAR', 'Revenue per available room: room revenue divided by all 280 rooms, whether sold or not. Combines occupancy and rate.'),
 (6, 'TRevPAR', 'Total revenue (rooms, F&B, other) per available room.'),
 (7, 'Guest nights', 'Adults and children staying each night, added up. The basis for cost per guest.'),
 (8, 'On the books', 'Confirmed reservations already in OPERA for a future night.'),
 (9, 'Forecast', 'On the books plus the bookings that typically still arrive for that weekday and lead time.'),
 (10, 'Likely range', 'Eight in ten nights finish inside this range.'),
 (11, 'STLY', 'Same time last year: what was on the books at this point last year for the same nights.'),
 (12, 'Pickup', 'New bookings minus cancellations over a period.'),
 (13, 'LY / LY-2', 'Last year / two years ago. Days and weeks compare the same weekday; months and year-to-date compare the same dates.'),
 (14, 'Fiscal year (FY)', 'Set per property in setup step 6: the month it starts, and whether it is named by both years (FY2026/27) or by the year it ends (FY2027).'),
 (15, 'Booking source (category)', 'OPERA source code grouped into reporting categories: Hotel Direct (DIRHTL), ReservHotel (DIRCRS), Groups (any booking inside a group block), Tour Operator - region (wholesale, retail, CRS and allotment codes, split by the guest''s region; SARTL and SAWHL = South America).'),
 (16, 'Travel agent / account', 'The travel agent or tour operator profile attached to the booking in OPERA (or the company profile when no agent is attached). "No travel agent on booking" = guests who booked without one.'),
 (17, 'Agent on the books vs last year', 'Room nights and revenue an agent has booked for the coming months, against what the same agent had booked at this point last year for the same months.'),
 (18, 'True revenue', 'The nightly rate for each paid night, including the $4 GCT per room per night; untaxed rate codes (setting untaxed_rate_codes, e.g. GRP26NET20) use posted room revenue. Agreed with the accountant, Nov 2026. Posted room revenue = OPERA room revenue after tax.')
) g(ord, term, meaning);


-- ---------- EVENTS & HOLIDAYS (maintain in pgAdmin; shown on the dashboard and in alerts) ----------
CREATE TABLE IF NOT EXISTS hotel.events (
  resort TEXT NOT NULL, date_from DATE NOT NULL, date_to DATE NOT NULL, event_name TEXT NOT NULL,
  notes TEXT, PRIMARY KEY (resort, date_from, event_name));
CREATE OR REPLACE VIEW reporting.v_events AS
SELECT e.resort, e.event_name, e.date_from, e.date_to, e.notes,
       ROUND(AVG(100.0 * f.otb_rooms / f.total_rooms), 1) AS on_books_pct,
       ROUND(AVG(100.0 * f.forecast_rooms / f.total_rooms), 1) AS forecast_pct,
       ROUND(AVG(100.0 * f.stly_otb_rooms / f.total_rooms), 1) AS stly_pct
FROM hotel.events e
LEFT JOIN hotel.forecast_daily f ON f.resort = e.resort AND f.stay_date BETWEEN e.date_from AND e.date_to
WHERE e.date_to >= CURRENT_DATE - 30
GROUP BY e.resort, e.event_name, e.date_from, e.date_to, e.notes;

-- ---------- CANCELLATION FORECAST ----------
-- Share of rooms on the books N days out that later cancelled (recent weeks)
CREATE OR REPLACE VIEW hotel.v_cancel_curve AS
SELECT h.resort, h.lead, SUM(h.cancelled_later) / NULLIF(SUM(h.otb_rooms), 0) AS cancel_rate
FROM hotel.otb_history h JOIN hotel.v_today t ON t.resort = h.resort
WHERE h.stay_date >= t.today - 7 * hotel.setting('history_weeks')::INT
GROUP BY h.resort, h.lead;

CREATE OR REPLACE VIEW reporting.v_cancellation_forecast AS
SELECT f.resort, date_trunc('month', f.stay_date)::date AS stay_month,
       SUM(f.otb_rooms) AS on_books_rooms,
       ROUND(SUM(f.otb_rooms * COALESCE(c.cancel_rate, 0))) AS expected_cancel_rooms,
       ROUND(100.0 * SUM(f.otb_rooms * COALESCE(c.cancel_rate, 0)) / NULLIF(SUM(f.otb_rooms), 0), 1) AS expected_cancel_pct,
       ROUND(SUM(f.otb_revenue * COALESCE(c.cancel_rate, 0))) AS expected_cancel_revenue
FROM hotel.forecast_daily f
LEFT JOIN hotel.v_cancel_curve c ON c.resort = f.resort AND c.lead = LEAST(f.lead, hotel.setting('max_lead_days')::INT)
WHERE f.lead <= hotel.setting('max_lead_days')::INT
GROUP BY f.resort, date_trunc('month', f.stay_date);

-- ---------- DEMAND ALERTS (next 90 nights) ----------
CREATE OR REPLACE VIEW reporting.v_demand_alerts AS
SELECT f.resort, f.stay_date, to_char(f.stay_date, 'Dy') AS weekday, f.lead AS days_ahead,
       ROUND(100.0 * f.otb_rooms / f.total_rooms, 1) AS on_books_pct,
       ROUND(100.0 * f.forecast_rooms / f.total_rooms, 1) AS forecast_pct,
       ROUND(100.0 * f.stly_otb_rooms / f.total_rooms, 1) AS stly_pct,
       ROUND(100.0 * f.ly_actual_rooms / f.total_rooms, 1) AS ly_actual_pct,
       CASE
         WHEN f.forecast_rooms >= 0.97 * f.total_rooms THEN 'Sell-out likely - protect rate, limit discounts'
         WHEN f.otb_rooms >= f.stly_otb_rooms + 0.10 * f.total_rooms THEN 'Booking well ahead of last year - consider raising rates'
         WHEN f.forecast_rooms <= f.ly_actual_rooms - 0.10 * f.total_rooms AND f.otb_rooms <= COALESCE(f.stly_otb_rooms, 0)
           THEN 'Demand below last year - consider promotion or group outreach'
         WHEN f.lead <= 14 AND f.forecast_rooms < 0.60 * f.total_rooms THEN 'Low occupancy expected soon - push short-lead offers'
       END AS alert,
       (SELECT string_agg(e.event_name, ', ') FROM hotel.events e
         WHERE e.resort = f.resort AND f.stay_date BETWEEN e.date_from AND e.date_to) AS event
FROM hotel.forecast_daily f
WHERE f.lead < 90;

-- ---------- REPEAT GUESTS (anonymous OPERA profile numbers) ----------
CREATE OR REPLACE VIEW reporting.v_repeat_guests AS
WITH r AS (
  SELECT x.resort, x.resv_id, x.profile_id, x.arrival_date, x.status,
         (SELECT COUNT(*) FROM staging.opera_reservations p
           WHERE p.resort = x.resort AND p.profile_id = x.profile_id AND p.status = 'CHECKED OUT'
             AND p.arrival_date < x.arrival_date) AS prior_stays
  FROM staging.opera_reservations x
  WHERE x.status IN ('CHECKED OUT', 'CHECKED IN', 'RESERVED')
    AND x.arrival_date >= date_trunc('month', CURRENT_DATE) - INTERVAL '24 months'
    AND x.arrival_date <  date_trunc('month', CURRENT_DATE) + INTERVAL '7 months')
SELECT resort, date_trunc('month', arrival_date)::date AS arrival_month, hotel.fy_label(arrival_date) AS fy_label,
       COUNT(*) AS reservations,
       COUNT(*) FILTER (WHERE prior_stays > 0) AS repeat_reservations,
       ROUND(100.0 * COUNT(*) FILTER (WHERE prior_stays > 0) / COUNT(*), 1) AS repeat_pct,
       ROUND(AVG(prior_stays) FILTER (WHERE prior_stays > 0), 1) AS avg_prior_stays_of_repeaters
FROM r GROUP BY resort, date_trunc('month', arrival_date), hotel.fy_label(arrival_date);

CREATE OR REPLACE VIEW reporting.v_guest_loyalty AS
WITH g AS (
  SELECT resort, profile_id, COUNT(*) AS stays
  FROM staging.opera_reservations WHERE status = 'CHECKED OUT' AND profile_id IS NOT NULL
  GROUP BY resort, profile_id)
SELECT resort,
       CASE WHEN stays = 1 THEN '1 stay' WHEN stays = 2 THEN '2 stays' WHEN stays <= 4 THEN '3-4 stays'
            WHEN stays <= 9 THEN '5-9 stays' ELSE '10+ stays' END AS loyalty_band,
       MIN(stays) AS band_order, COUNT(*) AS guests, SUM(stays) AS total_stays
FROM g GROUP BY 1, 2;
