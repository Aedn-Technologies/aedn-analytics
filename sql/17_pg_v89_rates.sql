-- OPERA Analytics Rate Code Performance, Rate Code Details and Rate Restrictions.
-- Sources: staging.opera_room_nights (stays), staging.opera_rate_codes / _sets / _details (copied by extract_rates.py,
-- every readable OPERA column kept as JSON because OPERA versions name some columns differently)). No guest data.
-- reporting.refresh_v89_tables() runs after each night-audit refresh (build_forecast.py).

CREATE TABLE IF NOT EXISTS staging.opera_rate_codes (resort TEXT, rate_code TEXT, attrs JSONB, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_rate_sets (resort TEXT, rate_set_id BIGINT, rate_code TEXT, begin_date DATE,
  end_date DATE, attrs JSONB, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_rate_details (resort TEXT, rate_set_id BIGINT, attrs JSONB, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_rate_categories (resort TEXT, kind TEXT, attrs JSONB, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_rate_restrictions (resort TEXT, restriction_date DATE, attrs JSONB,
  loaded_at TIMESTAMP DEFAULT now());
-- Rate Sheet Check (comparing OPERA with a typed rate sheet) was removed before release: sheet formats change.
DROP TABLE IF EXISTS reporting.rpt_rate_check;
DELETE FROM hotel.forecast_settings WHERE setting LIKE 'rate_check%';

-- ---------- rate codes: the names this OPERA uses, first one found wins ----------
DROP VIEW IF EXISTS reporting.v_rate_codes;
-- status (today): Inactive (inactive date reached) / Ended (sell-to date passed) / Not yet on sale / Active
CREATE VIEW reporting.v_rate_codes AS
SELECT x.*,
       CASE WHEN x.inactive_date <= CURRENT_DATE THEN 'Inactive'
            WHEN x.sell_to < CURRENT_DATE THEN 'Ended'
            WHEN x.sell_from > CURRENT_DATE THEN 'Not yet on sale'
            ELSE 'Active' END AS status
FROM (
SELECT h.resort, h.rate_code,
       h.attrs->>'DESCRIPTION' AS description,
       COALESCE(h.attrs->>'RATE_CLASS', cat.attrs->>'RATE_CLASS') AS rate_class,
       cls.attrs->>'DESCRIPTION' AS class_description,
       COALESCE(h.attrs->>'RATE_CATEGORY', h.attrs->>'CATEGORY') AS rate_category,
       cat.attrs->>'DESCRIPTION' AS category_description,
       COALESCE(h.attrs->>'MARKET_CODE', h.attrs->>'MARKET') AS market_code,
       COALESCE(h.attrs->>'SOURCE_CODE', h.attrs->>'SOURCE') AS source_code,
       LEFT(COALESCE(h.attrs->>'BEGIN_BOOKING_DATE', h.attrs->>'BEGIN_SELL_DATE', h.attrs->>'BEGIN_DATE'), 10)::date AS sell_from,
       LEFT(COALESCE(h.attrs->>'END_BOOKING_DATE', h.attrs->>'END_SELL_DATE', h.attrs->>'END_DATE'), 10)::date AS sell_to,
       LEFT(h.attrs->>'INACTIVE_DATE', 10)::date AS inactive_date,
       COALESCE(h.attrs->>'COMMISSION_YN', h.attrs->>'COMMISSIONABLE_YN') AS commission_yn,
       NULLIF(COALESCE(h.attrs->>'COMMISSION_PCT', h.attrs->>'COMMISSIONABLE_PERC'), '')::numeric AS commission_pct,
       h.attrs->>'COMMISSION_CODE' AS commission_code,
       COALESCE(h.attrs->>'CURRENCY_CODE', h.attrs->>'CURRENCY') AS currency,
       h.attrs->>'FOLIO_TEXT' AS folio_text,
       h.attrs->>'TRX_CODE' AS trx_code,
       h.attrs->>'PKG_TRX_CODE' AS pkg_trx_code,
       COALESCE(h.attrs->>'LOS_UNIT', h.attrs->>'MIN_LOS') AS los_unit,
       h.attrs->>'MAX_LOS' AS max_los,
       COALESCE(h.attrs->>'NEGOTIATED', h.attrs->>'NEGOTIATED_YN') AS negotiated,
       COALESCE(h.attrs->>'DAYUSE_YN', h.attrs->>'DAY_USE_YN') AS day_use,
       COALESCE(h.attrs->>'COMPLIMENTARY_YN', h.attrs->>'COMPLIMENTARY') AS complimentary,
       COALESCE(h.attrs->>'HOUSE_USE_YN', h.attrs->>'HOUSE_USE') AS house_use
FROM staging.opera_rate_codes h
LEFT JOIN LATERAL (SELECT c.attrs FROM staging.opera_rate_categories c WHERE c.kind = 'category'
                   AND c.attrs->>'RATE_CATEGORY' = COALESCE(h.attrs->>'RATE_CATEGORY', h.attrs->>'CATEGORY') LIMIT 1) cat ON TRUE
LEFT JOIN LATERAL (SELECT c.attrs FROM staging.opera_rate_categories c WHERE c.kind = 'class'
                   AND c.attrs->>'RATE_CLASS' = COALESCE(h.attrs->>'RATE_CLASS', cat.attrs->>'RATE_CLASS') LIMIT 1) cls ON TRUE
) x;

-- room type id (OPERA's ROOM_CATEGORY number) or label -> label, e.g. 11311 -> OVR
-- SECURITY DEFINER: Metabase's read-only user cannot read the staging schema; this function only returns a label
CREATE OR REPLACE FUNCTION reporting.room_label(p_resort TEXT, p_value TEXT) RETURNS TEXT LANGUAGE sql STABLE
SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT COALESCE((SELECT MAX(t.label) FROM staging.opera_room_types t
                   WHERE t.resort = p_resort AND hotel.norm_id(t.room_category) = hotel.norm_id(p_value)),
                  UPPER(TRIM(p_value)))
$$;

-- ---------- prices: one row per season and room type ----------
-- Prices are on the season (RATE_SET: AMOUNT_1 = 1 adult, AMOUNT_2 = 2 adults ...); a few OPERA versions keep them on
-- the room-type line instead (RATE_DETAIL), so that is read as a fallback. Room types come from the table that links
-- seasons to room types; a season with none applies to every room type of the rate code ('*').
-- Seasons switched off in OPERA (RATES_ACTIVE_YN = N, or an inactive date) are left out.
DROP VIEW IF EXISTS reporting.v_rate_prices;
CREATE VIEW reporting.v_rate_prices AS
SELECT s.resort, s.rate_code, s.rate_set_id, s.begin_date, s.end_date,
       COALESCE(s.attrs->>'SEASON_CODE', s.attrs->>'RATE_SEASON', s.attrs->>'SEASON') AS season,
       COALESCE(reporting.room_label(s.resort, NULLIF(rt, '')), '*') AS room_type,
       NULLIF(COALESCE(s.attrs->>'AMOUNT_1', d.attrs->>'AMOUNT_1'), '')::numeric AS amount_1,
       NULLIF(COALESCE(s.attrs->>'AMOUNT_2', d.attrs->>'AMOUNT_2'), '')::numeric AS amount_2,
       NULLIF(COALESCE(s.attrs->>'AMOUNT_3', d.attrs->>'AMOUNT_3'), '')::numeric AS amount_3,
       NULLIF(COALESCE(s.attrs->>'ADULT_CHARGE', d.attrs->>'ADULT_CHARGE'), '')::numeric AS extra_adult,
       NULLIF(COALESCE(s.attrs->>'CHILDREN_CHARGE', d.attrs->>'CHILDREN_CHARGE', s.attrs->>'CHILD_CHARGE_1'), '')::numeric
         AS extra_child,
       CASE WHEN s.attrs ? 'DAY1' THEN
         concat_ws(' ', CASE WHEN s.attrs->>'DAY1' = 'Y' THEN 'D1' END, CASE WHEN s.attrs->>'DAY2' = 'Y' THEN 'D2' END,
                   CASE WHEN s.attrs->>'DAY3' = 'Y' THEN 'D3' END, CASE WHEN s.attrs->>'DAY4' = 'Y' THEN 'D4' END,
                   CASE WHEN s.attrs->>'DAY5' = 'Y' THEN 'D5' END, CASE WHEN s.attrs->>'DAY6' = 'Y' THEN 'D6' END,
                   CASE WHEN s.attrs->>'DAY7' = 'Y' THEN 'D7' END) END AS days,
       (SELECT COUNT(*) FROM jsonb_each_text(s.attrs) j WHERE j.key ~ '^DAY[1-7]$' AND j.value = 'Y') AS day_count
FROM staging.opera_rate_sets s
LEFT JOIN staging.opera_rate_details d ON d.resort = s.resort AND d.rate_set_id = s.rate_set_id
LEFT JOIN LATERAL regexp_split_to_table(COALESCE(d.attrs->>'ROOM_TYPES', d.attrs->>'ROOM_TYPE', d.attrs->>'ROOM_CATEGORY',
                                                 d.attrs->>'ROOM_CLASS', ''), '[,;[:space:]]+') rt ON TRUE
WHERE COALESCE(s.attrs->>'RATES_ACTIVE_YN', 'Y') <> 'N' AND s.attrs->>'INACTIVE_DATE' IS NULL;

-- price span of each rate code (active seasons), for the stay-period filter
CREATE OR REPLACE VIEW reporting.v_rate_code_span AS
SELECT resort, rate_code, MIN(begin_date) AS first_night, MAX(end_date) AS last_night, COUNT(*) AS seasons
FROM staging.opera_rate_sets
WHERE COALESCE(attrs->>'RATES_ACTIVE_YN', 'Y') <> 'N' AND attrs->>'INACTIVE_DATE' IS NULL
GROUP BY resort, rate_code;

-- ---------- restrictions: one row per date and restriction ----------
-- one row per date: tables kept by date are used as they are; tables kept as date ranges are spread over the nights
-- OPERA's restriction codes in the words of its Restrictions screen (Rate Management > Restrictions); an unknown code
-- is shown as it is, so nothing is hidden. RESTRICTION_CODES on this OPERA holds only S_OPEN / S_CLOSE.
CREATE OR REPLACE FUNCTION reporting.restriction_name(p_code TEXT, p_desc TEXT) RETURNS TEXT LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE
    WHEN p_code IS NULL THEN NULL
    WHEN UPPER(p_code) ~ 'NOT.?AVAIL|LOS.?NA' THEN 'Length of Stay Not Available'
    WHEN UPPER(p_code) ~ '(MIN).*(ADV)' THEN 'Min. Advance Booking'
    WHEN UPPER(p_code) ~ '(MAX).*(ADV)' THEN 'Max. Advance Booking'
    WHEN UPPER(p_code) ~ '(MIN).*(THRU|THROUGH|STAY_?T)' THEN 'Min. Stay Through'
    WHEN UPPER(p_code) ~ '(MAX).*(THRU|THROUGH|STAY_?T)' THEN 'Max. Stay Through'
    WHEN UPPER(p_code) ~ '(MIN).*(LOS|LENGTH|STAY)' THEN 'Min. Length of Stay'
    WHEN UPPER(p_code) ~ '(MAX).*(LOS|LENGTH|STAY)' THEN 'Max. Length of Stay'
    WHEN UPPER(p_code) ~ '(CLOSE|CLOSED|CL).*(ARR)' OR UPPER(p_code) IN ('CTA', 'A_CLOSE') THEN 'Closed for Arrival'
    WHEN UPPER(p_code) ~ '(CLOSE|CLOSED|CL).*(DEP)' OR UPPER(p_code) IN ('CTD', 'D_CLOSE') THEN 'Closed for Departure'
    WHEN UPPER(p_code) ~ 'OPEN.*ARR' OR UPPER(p_code) = 'A_OPEN' THEN 'Open for Arrival'
    WHEN UPPER(p_code) ~ 'OPEN.*DEP' OR UPPER(p_code) = 'D_OPEN' THEN 'Open for Departure'
    WHEN UPPER(p_code) ~ 'CLOSE' THEN 'Closed'
    WHEN UPPER(p_code) ~ 'OPEN' THEN 'Open'
    ELSE COALESCE(p_desc, p_code) END
$$;

DROP VIEW IF EXISTS reporting.v_rate_restrictions;
CREATE VIEW reporting.v_rate_restrictions AS
SELECT r.resort, dd::date AS restriction_date,
       reporting.room_label(r.resort, COALESCE(r.attrs->>'ROOM_CATEGORY', r.attrs->>'ROOM_TYPE')) AS room_type,
       r.attrs->>'ROOM_CLASS' AS room_class,
       r.attrs->>'RATE_CODE' AS rate_code,
       COALESCE(r.attrs->>'RATE_CATEGORY', r.attrs->>'RATE_CLASS') AS rate_category,
       reporting.restriction_name(COALESCE(r.attrs->>'RESTRICTION_TYPE', r.attrs->>'RESTRICTION_CODE'),
                                  rc.attrs->>'DESCRIPTION') AS restriction,
       COALESCE(r.attrs->>'LOS_UNITS', r.attrs->>'LOS', r.attrs->>'LOS_VALUE') AS value,
       COALESCE(r.attrs->>'CHANNEL', r.attrs->>'GDS_HOST') AS channel
FROM staging.opera_rate_restrictions r
LEFT JOIN LATERAL (SELECT c.attrs FROM staging.opera_rate_categories c WHERE c.kind = 'restriction'
                   AND c.attrs->>'CODE' = r.attrs->>'RESTRICTION_TYPE' LIMIT 1) rc ON TRUE
CROSS JOIN LATERAL generate_series(
    COALESCE(r.restriction_date, GREATEST(LEFT(r.attrs->>'BEGIN_DATE', 10)::date, CURRENT_DATE - 1)),
    COALESCE(r.restriction_date, LEAST(COALESCE(LEFT(r.attrs->>'END_DATE', 10)::date, CURRENT_DATE + 400),
                                      CURRENT_DATE + 400)),
    INTERVAL '1 day') dd
-- days of the week: DAY1 = Sunday ... DAY7 = Saturday (OPERA's Restrictions screen runs Sun..Sat); no flags = every day
WHERE COALESCE(r.attrs->>('DAY' || (EXTRACT(DOW FROM dd)::int + 1)), 'Y') = 'Y';

-- Booking Pace with a room type filter: same as reporting.pace_as_of, for one room type (label or OPERA id)
CREATE OR REPLACE FUNCTION reporting.pace_as_of_rt(p_snapshot DATE, p_from DATE, p_to DATE, p_room_type TEXT)
RETURNS TABLE (resort TEXT, stay_date DATE, market_code TEXT, segment TEXT,
               rooms NUMERIC, revenue NUMERIC, ly_rooms NUMERIC, ly_revenue NUMERIC)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
  WITH cal AS (SELECT resort, COALESCE(revenue_calibration, 1) AS k FROM hotel.forecast_run_info),
  ids AS (SELECT hotel.norm_id(room_category) AS id FROM staging.opera_room_types
          WHERE UPPER(label) = UPPER(TRIM(p_room_type)) OR hotel.norm_id(room_category) = hotel.norm_id(p_room_type)
          UNION SELECT hotel.norm_id(UPPER(TRIM(p_room_type)))),
  nights AS (
    SELECT r.* FROM hotel.v_room_nights r
    WHERE NULLIF(TRIM(p_room_type), '') IS NULL OR hotel.norm_id(UPPER(r.room_category)) IN (SELECT id FROM ids)),
  ty AS (
    SELECT r.resort, r.stay_date, COALESCE(r.market_code, '?') AS market_code,
           CASE WHEN r.block_id IS NOT NULL THEN 'Group' ELSE 'Individual' END AS segment,
           SUM(r.rooms) AS rooms, SUM(r.room_revenue) AS rev
    FROM nights r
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
    FROM nights r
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
REVOKE ALL ON FUNCTION reporting.pace_as_of_rt(DATE, DATE, DATE, TEXT) FROM PUBLIC;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT EXECUTE ON FUNCTION reporting.pace_as_of_rt(DATE, DATE, DATE, TEXT) TO metabase_user;
    GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO metabase_user;
  END IF;
END $$;

-- one row per rate code, room type and period; averages kept as sums and counts so any filter re-averages correctly
DROP TABLE IF EXISTS reporting.rpt_rate_code_perf;
CREATE TABLE reporting.rpt_rate_code_perf (
  resort TEXT, rate_code TEXT, room_type TEXT, period TEXT, nights NUMERIC, revenue NUMERIC, guest_nights NUMERIC,
  reservations NUMERIC, los_sum NUMERIC, los_n NUMERIC, win_sum NUMERIC, win_n NUMERIC, built_at TIMESTAMP);

CREATE OR REPLACE FUNCTION reporting.refresh_v89_tables() RETURNS TEXT LANGUAGE plpgsql AS $fn$
DECLARE
  v_excl  TEXT[] := COALESCE(string_to_array(NULLIF(hotel.setting('excluded_statuses'), ''), ','), ARRAY['CANCELLED', 'NO SHOW']);
  n1 INT;
BEGIN
  DELETE FROM reporting.rpt_rate_code_perf;
  SET LOCAL client_min_messages = warning;

  -- ---------- Rate Code Performance: fiscal year to date, same dates last year, next 6 months on the books ----------
  INSERT INTO reporting.rpt_rate_code_perf
  WITH t AS (
    SELECT resort, today,
           hotel.fy_start(today, resort) AS fy
    FROM hotel.v_today),
  rt AS (SELECT resort, hotel.norm_id(room_category) AS id, MAX(label) AS label FROM staging.opera_room_types GROUP BY 1, 2),
  n AS (
    SELECT n.resort, COALESCE(NULLIF(n.rate_code, ''), '(none)') AS rate_code,
           COALESCE(rt.label, hotel.norm_id(n.room_category), '?') AS room_type, n.resv_name_id, n.stay_date,
           COALESCE(n.rooms, 0) AS rooms, COALESCE(n.persons, 0) AS persons, COALESCE(n.room_revenue, 0) AS rev,
           n.arrival_date, n.departure_date, n.booked_at,
           CASE WHEN n.stay_date >= t.fy AND n.stay_date < t.today THEN 'FYTD'
                WHEN n.stay_date >= (t.fy - INTERVAL '1 year')::date AND n.stay_date < (t.today - INTERVAL '1 year')::date THEN 'LY'
                WHEN n.stay_date >= t.today AND n.stay_date < t.today + 183 THEN 'OTB' END AS period
    FROM staging.opera_room_nights n JOIN t ON t.resort = n.resort
    LEFT JOIN rt ON rt.resort = n.resort AND rt.id = hotel.norm_id(n.room_category)
    WHERE n.stay_date >= (t.fy - INTERVAL '1 year')::date AND n.stay_date < t.today + 183
      AND COALESCE(n.pseudo_yn, 'N') <> 'Y' AND COALESCE(n.room_category, '') NOT LIKE '-%'
      AND COALESCE(n.day_use_yn, 'N') <> 'Y' AND COALESCE(n.status, '') <> 'WAITLIST'
      AND n.cancelled_at IS NULL AND COALESCE(n.status, '') <> ALL (v_excl)
      AND (n.departure_date IS NULL OR n.stay_date < n.departure_date)
      AND (n.arrival_date IS NULL OR n.stay_date >= n.arrival_date)),
  r AS (   -- one line per reservation for stay length and booking window
    SELECT resort, rate_code, room_type, period, resv_name_id, MIN(departure_date - arrival_date) AS los,
           MIN(arrival_date - booked_at::date) AS win
    FROM n WHERE period IS NOT NULL AND resv_name_id IS NOT NULL GROUP BY 1, 2, 3, 4, 5),
  ra AS (
    SELECT resort, rate_code, room_type, period, COUNT(*) AS res,
           SUM(los) FILTER (WHERE los > 0) AS los_sum, COUNT(*) FILTER (WHERE los > 0) AS los_n,
           SUM(win) FILTER (WHERE win >= 0) AS win_sum, COUNT(*) FILTER (WHERE win >= 0) AS win_n
    FROM r GROUP BY 1, 2, 3, 4),
  na AS (
    SELECT resort, rate_code, room_type, period, SUM(rooms) AS nights, SUM(rev) AS rev, SUM(persons) AS persons
    FROM n WHERE period IS NOT NULL GROUP BY 1, 2, 3, 4)
  SELECT na.resort, na.rate_code, na.room_type, na.period, na.nights, na.rev, na.persons, COALESCE(ra.res, 0),
         ra.los_sum, ra.los_n, ra.win_sum, ra.win_n, now()
  FROM na LEFT JOIN ra USING (resort, rate_code, room_type, period);
  GET DIAGNOSTICS n1 = ROW_COUNT;

  RETURN format('v8.9 tables: rate code performance %s rows', n1);
END $fn$;

-- metabase_user reads the reporting views and tables made above (rpt_rate_code_perf is re-created by this script)
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO metabase_user;
    GRANT EXECUTE ON FUNCTION reporting.room_label(TEXT, TEXT), reporting.restriction_name(TEXT, TEXT) TO metabase_user;
  END IF;
END $$;

-- ---------- room types shown by their OPERA label (OVR, GVR ...), not OPERA's internal number (11311 ...) ----------
-- The night-audit records keep the room type as OPERA's number. -1 / negative = no booked type recorded (not an upgrade).
CREATE OR REPLACE VIEW reporting.v_rpt_upgrades AS
SELECT s.resort, s.business_date::date AS night,
       reporting.room_label(s.resort, s.booked_room_category) AS booked_type,
       reporting.room_label(s.resort, s.room_category) AS stayed_type,
       SUM(COALESCE(s.nights, 0)) AS room_nights, SUM(COALESCE(s.room_revenue, 0)) AS room_revenue
FROM staging.opera_reservation_stat_daily s
WHERE s.booked_room_category IS NOT NULL AND s.room_category IS NOT NULL
  AND TRIM(s.booked_room_category) NOT LIKE '-%' AND TRIM(s.room_category) NOT LIKE '-%'
  AND hotel.norm_id(s.booked_room_category) <> hotel.norm_id(s.room_category) AND COALESCE(s.nights, 0) > 0
GROUP BY 1, 2, 3, 4;

CREATE OR REPLACE VIEW reporting.v_rpt_room_type_count AS
SELECT resort, reporting.room_label(resort, room_category) AS room_type, COUNT(*) AS rooms
FROM staging.opera_rooms
WHERE COALESCE(pseudo_yn, 'N') <> 'Y' AND COALESCE(meetingroom_yn, 'N') <> 'Y'
GROUP BY 1, 2;

DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT SELECT ON reporting.v_rpt_upgrades, reporting.v_rpt_room_type_count TO metabase_user;
  END IF;
END $$;

-- ---------- room numbers for upgrades and room moves (night-audit records, no guest names) ----------
-- One row per reservation and night: the room slept in, the room the night before (same reservation), booked and
-- stayed room type by label. The room column is copied from OPERA only if this install has it.
DO $$
DECLARE has_room BOOLEAN := EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'staging'
          AND table_name = 'opera_reservation_stat_daily' AND column_name = 'room');
        has_rid BOOLEAN := EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'staging'
          AND table_name = 'opera_reservation_stat_daily' AND column_name = 'resv_name_id');
        has_rc BOOLEAN := EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'staging'
          AND table_name = 'opera_reservation_stat_daily' AND column_name = 'rate_code');
BEGIN
  IF has_room AND has_rid THEN
    EXECUTE 'CREATE INDEX IF NOT EXISTS ix_stat_daily_resv_night ON staging.opera_reservation_stat_daily (resv_name_id, business_date)';
  END IF;
  EXECUTE 'DROP VIEW IF EXISTS reporting.v_rpt_room_nights_detail';
  EXECUTE format($v$
    CREATE VIEW reporting.v_rpt_room_nights_detail AS
    SELECT s.resort, s.business_date::date AS night,
           %1$s AS room, %2$s AS room_before,
           reporting.room_label(s.resort, s.booked_room_category) AS booked_type,
           reporting.room_label(s.resort, s.room_category) AS stayed_type,
           %3$s AS type_before,
           %4$s AS rate_code,
           COALESCE(s.nights, 0) AS room_nights, COALESCE(s.room_revenue, 0) AS room_revenue,
           (s.booked_room_category IS NOT NULL AND TRIM(s.booked_room_category) NOT LIKE '-%%'
            AND TRIM(COALESCE(s.room_category, '')) NOT LIKE '-%%'
            AND hotel.norm_id(s.booked_room_category) <> hotel.norm_id(s.room_category)) AS upgraded
    FROM staging.opera_reservation_stat_daily s
    %5$s
    WHERE COALESCE(s.nights, 0) > 0 $v$,
    CASE WHEN has_room THEN 'NULLIF(TRIM(s.room::text), '''')' ELSE 'NULL::text' END,
    CASE WHEN has_room AND has_rid THEN 'NULLIF(TRIM(p.room::text), '''')' ELSE 'NULL::text' END,
    CASE WHEN has_room AND has_rid THEN 'reporting.room_label(p.resort, p.room_category)' ELSE 'NULL::text' END,
    CASE WHEN has_rc THEN 's.rate_code::text' ELSE 'NULL::text' END,
    CASE WHEN has_room AND has_rid THEN 'LEFT JOIN staging.opera_reservation_stat_daily p ON p.resv_name_id = s.resv_name_id '
         || 'AND p.business_date = s.business_date - INTERVAL ''1 day'' AND COALESCE(p.nights, 0) > 0' ELSE '' END);
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    EXECUTE 'GRANT SELECT ON reporting.v_rpt_room_nights_detail TO metabase_user';
  END IF;
END $$;

-- ---------- weeks for the Executive dashboard - actual nights, then on the books and forecast ahead ----------
-- Past nights: night-audit actuals. Nights not yet closed: reservations on the books (paid share estimated with the
-- recent paid / total ratio) and the forecast (on the books + expected pickup). Weeks run Sunday-Saturday, as the hotel counts them.
DROP VIEW IF EXISTS reporting.v_exec_weekly_all;
CREATE VIEW reporting.v_exec_weekly_all AS
WITH ps AS (
  SELECT p.resort, p.total_rooms,
         COALESCE((SELECT s.paid_share FROM hotel.v_paid_share s WHERE s.resort = p.resort), 0.95) AS share
  FROM administration.property_settings p),
lastd AS (SELECT resort, MAX(business_date) AS d FROM hotel.daily_actuals GROUP BY resort),
dd AS (
  SELECT a.resort, a.business_date AS d, 1 AS act, a.total_rooms AS avail, a.paid_rooms AS paid,
         a.rooms_occupied AS occ, (COALESCE(a.comp_rooms, 0) + COALESCE(a.hu_rooms, 0)) AS comp_hu,
         a.room_revenue AS rev, a.guest_nights AS guests, a.paid_rooms AS fc_paid, a.rooms_occupied AS fc_occ
  FROM hotel.daily_actuals a
  UNION ALL
  SELECT f.resort, f.stay_date, 0, COALESCE(f.total_rooms, ps.total_rooms), f.otb_rooms * ps.share, f.otb_rooms, NULL,
         f.otb_revenue, f.otb_persons, COALESCE(f.forecast_rooms, f.otb_rooms) * ps.share,
         COALESCE(f.forecast_rooms, f.otb_rooms)
  FROM hotel.forecast_daily f
  JOIN ps ON ps.resort = f.resort
  JOIN lastd l ON l.resort = f.resort
  WHERE f.stay_date > l.d),
w AS (
  SELECT resort, (d - EXTRACT(DOW FROM d)::int) AS week_start, COUNT(*) AS days, SUM(act) AS act_days,
         SUM(avail) AS avail, SUM(paid) AS paid, SUM(occ) AS occ, SUM(comp_hu) AS comp_hu, SUM(rev) AS rev,
         SUM(guests) AS guests, SUM(fc_paid) AS fc_paid, SUM(fc_occ) AS fc_occ
  FROM dd GROUP BY 1, 2),
ly AS (
  SELECT resort, (business_date - EXTRACT(DOW FROM business_date)::int) AS week_start, SUM(total_rooms) AS avail,
         SUM(paid_rooms) AS paid, SUM(room_revenue) AS rev
  FROM hotel.daily_actuals GROUP BY 1, 2)
SELECT w.resort, w.week_start, (w.week_start + 6) AS week_end,
       CASE WHEN w.act_days = w.days THEN 'Actual' WHEN w.act_days = 0 THEN 'On the books'
            ELSE 'Actual + on the books' END AS basis,
       w.days,
       ROUND(w.paid) AS paid_room_nights,
       ROUND(100.0 * w.paid / NULLIF(w.avail, 0), 2) AS paid_occ_pct,
       ROUND(100.0 * w.occ / NULLIF(w.avail, 0), 2) AS total_occ_pct,
       CASE WHEN w.act_days = w.days THEN ROUND(100.0 * w.comp_hu / NULLIF(w.avail, 0), 2) END AS comp_hu_pct,
       CASE WHEN w.act_days < w.days THEN ROUND(100.0 * w.fc_paid / NULLIF(w.avail, 0), 2) END AS forecast_paid_occ_pct,
       CASE WHEN w.act_days < w.days THEN ROUND(100.0 * w.fc_occ / NULLIF(w.avail, 0), 2) END AS forecast_total_occ_pct,
       ROUND(w.rev) AS room_revenue,
       ROUND(w.rev / NULLIF(w.paid, 0), 2) AS avg_rate_paid,
       ROUND(w.guests) AS guest_nights,
       ROUND(100.0 * l.paid / NULLIF(l.avail, 0), 2) AS ly_paid_occ_pct,
       ROUND(100.0 * w.paid / NULLIF(w.avail, 0) - 100.0 * l.paid / NULLIF(l.avail, 0), 2) AS paid_occ_pts_vs_ly,
       ROUND(100 * (w.rev / NULLIF(l.rev, 0) - 1), 1) AS room_revenue_pct_vs_ly
FROM w
LEFT JOIN ly l ON l.resort = w.resort AND l.week_start = w.week_start - 364;

DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT SELECT ON reporting.v_exec_weekly_all TO metabase_user;
  END IF;
END $$;

-- Night by night for the dashboard: actual nights, then on the books and forecast ahead (same weekday last year)
CREATE OR REPLACE VIEW reporting.v_exec_daily_all AS
WITH ps AS (
  SELECT p.resort, p.total_rooms,
         COALESCE((SELECT s.paid_share FROM hotel.v_paid_share s WHERE s.resort = p.resort), 0.95) AS share
  FROM administration.property_settings p),
lastd AS (SELECT resort, MAX(business_date) AS d FROM hotel.daily_actuals GROUP BY resort),
dd AS (
  SELECT a.resort, a.business_date AS night, 'Actual' AS basis, a.total_rooms AS avail, a.paid_rooms AS paid,
         a.rooms_occupied AS occ, NULL::numeric AS fc_paid, NULL::numeric AS fc_occ
  FROM hotel.daily_actuals a
  UNION ALL
  SELECT f.resort, f.stay_date, 'On the books', COALESCE(f.total_rooms, ps.total_rooms), f.otb_rooms * ps.share,
         f.otb_rooms, COALESCE(f.forecast_rooms, f.otb_rooms) * ps.share, COALESCE(f.forecast_rooms, f.otb_rooms)
  FROM hotel.forecast_daily f
  JOIN ps ON ps.resort = f.resort
  JOIN lastd l ON l.resort = f.resort
  WHERE f.stay_date > l.d)
SELECT dd.resort, dd.night AS business_date, to_char(dd.night, 'Dy') AS weekday, dd.basis,
       ROUND(100.0 * dd.paid / NULLIF(dd.avail, 0), 2) AS paid_occ_pct,
       ROUND(100.0 * dd.occ / NULLIF(dd.avail, 0), 2) AS total_occ_pct,
       ROUND(100.0 * dd.fc_paid / NULLIF(dd.avail, 0), 2) AS forecast_paid_occ_pct,
       ROUND(100.0 * dd.fc_occ / NULLIF(dd.avail, 0), 2) AS forecast_total_occ_pct,
       ROUND(100.0 * l.paid_rooms / NULLIF(l.total_rooms, 0), 2) AS ly_paid_occ_pct,
       ROUND(100.0 * l2.paid_rooms / NULLIF(l2.total_rooms, 0), 2) AS ly2_paid_occ_pct,
       -- v9.2.1: the counts behind the percentages, so a period's occupancy is room nights / rooms available
       dd.avail AS rooms_available, dd.paid AS paid_rooms, dd.occ AS occupied_rooms,
       COALESCE(dd.fc_paid, dd.paid) AS forecast_paid_rooms, COALESCE(dd.fc_occ, dd.occ) AS forecast_occupied_rooms,
       l.total_rooms AS ly_rooms_available, l.paid_rooms AS ly_paid_rooms, l.rooms_occupied AS ly_occupied_rooms
FROM dd
LEFT JOIN hotel.daily_actuals l ON l.resort = dd.resort AND l.business_date = dd.night - 364
LEFT JOIN hotel.daily_actuals l2 ON l2.resort = dd.resort AND l2.business_date = dd.night - 728;

DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT SELECT ON reporting.v_exec_daily_all TO metabase_user;
  END IF;
END $$;

-- ---------- forecast by market and room type - on the books now vs the same time last year ----------
CREATE OR REPLACE FUNCTION reporting.pace_mix_as_of(p_snapshot DATE, p_from DATE, p_to DATE)
RETURNS TABLE (market_code TEXT, room_type TEXT, rooms NUMERIC, revenue NUMERIC, ly_rooms NUMERIC, ly_revenue NUMERIC)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
  WITH cal AS (SELECT COALESCE(MAX(revenue_calibration), 1) AS k FROM hotel.forecast_run_info),
  b AS (
    SELECT COALESCE(r.market_code, '?') AS market_code, reporting.room_label(r.resort, r.room_category) AS room_type,
           CASE WHEN r.stay_date >= p_from THEN r.rooms ELSE 0 END AS rooms,
           CASE WHEN r.stay_date >= p_from THEN r.room_revenue ELSE 0 END AS rev,
           CASE WHEN r.stay_date < p_from THEN r.rooms ELSE 0 END AS ly_rooms,
           CASE WHEN r.stay_date < p_from THEN r.room_revenue ELSE 0 END AS ly_rev
    FROM hotel.v_room_nights r
    WHERE ((r.stay_date BETWEEN p_from AND p_to AND r.booked_at::date <= p_snapshot
            AND (r.cancelled_at IS NULL OR r.cancelled_at::date > p_snapshot))
        OR (r.stay_date BETWEEN p_from - 364 AND p_to - 364 AND r.booked_at::date <= p_snapshot - 364
            AND (r.cancelled_at IS NULL OR r.cancelled_at::date > p_snapshot - 364)))
      AND NOT (r.status = 'CANCELLED' AND r.cancelled_at IS NULL)
      AND COALESCE(r.status, '') NOT IN ('NO SHOW', 'WAITLIST')
      AND COALESCE(r.room_category, '') NOT LIKE '-%')
  SELECT b.market_code, b.room_type, ROUND(SUM(b.rooms), 1), ROUND(SUM(b.rev) * MAX(c.k), 2),
         ROUND(SUM(b.ly_rooms), 1), ROUND(SUM(b.ly_rev) * MAX(c.k), 2)
  FROM b CROSS JOIN cal c
  GROUP BY b.market_code, b.room_type
$fn$;
REVOKE ALL ON FUNCTION reporting.pace_mix_as_of(DATE, DATE, DATE) FROM PUBLIC;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT EXECUTE ON FUNCTION reporting.pace_mix_as_of(DATE, DATE, DATE) TO metabase_user;
  END IF;
END $$;

-- ---------- morning two-week outlook PDF (morning_pack.py, after the night-audit load) ----------
INSERT INTO hotel.forecast_settings VALUES
  ('morning_pack_reports', 'occforecast,fcchanges,fcmix',
   'Morning outlook PDF: reports printed each morning after the night-audit load (keys, comma separated; empty = off)'),
  ('morning_pack_folder', '',
   'Morning outlook PDF: folder to save it in (empty = C:\OperaAnalytics\reports\morning; a shared folder path works)'),
  ('morning_pack_keep_days', '60', 'Morning outlook PDF: days to keep old copies')
ON CONFLICT DO NOTHING;

-- ---------- payments by method from the warehouse (daily totals per code, copied each night) ----------
-- Payment codes (OPERA transaction type FC); deposit transfers, internal and 'discount allowed' codes and codes ending
-- in I are left out so nothing counts twice. Received = credits less debits (refunds and reversals net off).
DO $$
BEGIN
  IF to_regclass('staging.opera_fin_daily') IS NOT NULL AND to_regclass('staging.opera_trx_codes') IS NOT NULL THEN
    EXECUTE $v$
    CREATE OR REPLACE VIEW reporting.v_payments_daily AS
    WITH tc AS (
      SELECT resort, trx_code, MAX(description) AS description FROM staging.opera_trx_codes
      WHERE TRIM(tc_transaction_type) = 'FC'
        AND UPPER(COALESCE(description, '')) NOT LIKE '%DEPOSIT TRANSFER%'
        AND UPPER(COALESCE(description, '')) NOT LIKE '%INTERNAL%'
        AND UPPER(COALESCE(description, '')) NOT LIKE '%DISCOUNT ALLOWED%'
        AND trx_code NOT LIKE '%I'
      GROUP BY resort, trx_code)
    SELECT f.resort, f.business_date, f.trx_code, tc.description,
           CASE
             WHEN UPPER(tc.description) ~ '(VOUCHER|FUTURE STAY|RESORT CREDIT|BUCKS?|GO GREEN|POINTS)' THEN 'Vouchers and credits'
             WHEN UPPER(tc.description) LIKE '%WIRE%' THEN 'Wire transfer'
             WHEN UPPER(tc.description) LIKE '%DIRECT BILL%' THEN 'Direct bill'
             WHEN UPPER(tc.description) LIKE '%CASH%' THEN 'Cash'
             WHEN UPPER(tc.description) ~ '(CHECK|MONEY ORDER)' THEN 'Cheque / money order'
             WHEN UPPER(tc.description) ~ '(VISA|MASTER|AMEX|AMERICAN EXPRESS|DISCOVER|CARD|CYBER)' THEN 'Card'
             ELSE 'Other' END AS method,
           -COALESCE(f.debit_less_credit, 0) AS received, COALESCE(f.n, 0) AS postings
    FROM staging.opera_fin_daily f
    JOIN tc ON tc.resort = f.resort AND tc.trx_code = f.trx_code
    WHERE f.src = 'FT_BD'
    $v$;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
      EXECUTE 'GRANT SELECT ON reporting.v_payments_daily TO metabase_user';
    END IF;
  END IF;
END $$;

-- ---------- Occupancy Forecast from the warehouse (bookings refreshed every 15 minutes) ----------
-- The live version read OPERA's nightly records for every stay and ran past a minute; these views answer in seconds.
CREATE TABLE IF NOT EXISTS staging.opera_blocks (
  resort TEXT, allotment_header_id BIGINT, block_code TEXT, block_name TEXT, booking_status TEXT,
  begin_date DATE, end_date DATE, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_block_nights (
  resort TEXT, allotment_header_id BIGINT, night DATE, to_sell NUMERIC, sold NUMERIC, loaded_at TIMESTAMP DEFAULT now());

-- one row per night: rooms and guests in house, arriving, departing, group rooms (stays from 400 nights back)
DROP VIEW IF EXISTS reporting.v_occ_nights;
CREATE VIEW reporting.v_occ_nights AS
WITH ps AS (   -- pseudo room types (posting masters, day passes, catering ...): never occupancy
  SELECT label AS cat FROM staging.opera_room_types
  WHERE COALESCE(pseudo_yn, 'N') = 'Y' OR TRIM(room_category) LIKE '-%' OR COALESCE(meetingroom_yn, 'N') = 'Y'
  UNION SELECT room_category FROM staging.opera_room_types
  WHERE COALESCE(pseudo_yn, 'N') = 'Y' OR TRIM(room_category) LIKE '-%' OR COALESCE(meetingroom_yn, 'N') = 'Y'),
r0 AS (
  SELECT n.resort, n.stay_date, n.el_seq, n.raw_rooms, COALESCE(n.persons, 0) AS persons, n.arrival_date,
         n.departure_date, n.block_id
  FROM hotel.v_room_nights n
  WHERE n.cancelled_at IS NULL AND COALESCE(n.status, '') NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST', 'PROSPECT')
    AND COALESCE(n.room_category, '') NOT LIKE '-%' AND COALESCE(n.room_category, '') NOT IN (SELECT cat FROM ps WHERE cat IS NOT NULL)
    AND n.stay_date >= CURRENT_DATE - 400),
r AS (   -- one room per nightly record: guests sharing a room (same record) count the room once, as OPERA does
  SELECT resort, stay_date, el_seq, MAX(raw_rooms) AS rooms, SUM(persons) AS persons, MIN(arrival_date) AS arrival_date,
         MAX(departure_date) AS departure_date, MAX(block_id) AS block_id
  FROM r0 GROUP BY resort, stay_date, el_seq)
SELECT resort, stay_date AS night, SUM(rooms) AS rooms, SUM(persons) AS guests,
       SUM(rooms) FILTER (WHERE stay_date = arrival_date) AS arr_rooms,
       SUM(persons) FILTER (WHERE stay_date = arrival_date) AS arr_guests,
       SUM(rooms) FILTER (WHERE block_id IS NOT NULL) AS group_rooms,
       0::numeric AS dep_rooms, 0::numeric AS dep_guests
FROM r GROUP BY resort, stay_date
UNION ALL   -- departures belong to the day after the last night
SELECT resort, stay_date + 1, 0, 0, 0, 0, 0, SUM(rooms), SUM(persons)
FROM r WHERE departure_date = stay_date + 1 GROUP BY resort, stay_date + 1;

-- groups (blocks) per night: rooms held / picked up and the block's name and status
CREATE OR REPLACE VIEW reporting.v_block_nights AS
SELECT b.resort, b.allotment_header_id, b.block_code, b.block_name, b.booking_status, b.begin_date, b.end_date,
       n.night, n.to_sell, n.sold,
       COALESCE(b.booking_status, '-') NOT IN ('CAN', 'LOS', 'REF') AS active
FROM staging.opera_blocks b
JOIN staging.opera_block_nights n ON n.resort = b.resort AND n.allotment_header_id = b.allotment_header_id;

-- groups with reservations in house each night (names, from the bookings' block)
CREATE OR REPLACE VIEW reporting.v_groups_by_night AS
SELECT n.resort, n.stay_date AS night, string_agg(DISTINCT COALESCE(b.block_name, b.block_code), ', ') AS groups
FROM hotel.v_room_nights n
JOIN staging.opera_blocks b ON b.resort = n.resort AND b.allotment_header_id = n.block_id
WHERE n.cancelled_at IS NULL AND COALESCE(n.status, '') NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST', 'PROSPECT')
  AND n.stay_date >= CURRENT_DATE - 30
GROUP BY n.resort, n.stay_date;

DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT SELECT ON reporting.v_occ_nights, reporting.v_block_nights, reporting.v_groups_by_night TO metabase_user;
  END IF;
END $$;


-- =====================================================================
-- cancellations by ARRIVAL month, one row per cancelled booking (as OPERA's cancellation report).
-- Source: the reservation records (RESERVATION_NAME: status CANCELLED, cancellation date and reason code);
-- accompanying-guest records left out. Each booking gets one outcome:
--   placeholder (PM / PF / PDP / CATER room types) > duplicate (DUPLT) > block cancelled by OXI (BLK_CNCL)
--   > rebooked (same guest has a live booking within 7 days of the dates) > lost.
-- Lost bookings are split by how they were cancelled: RECAP = by an agent after the guest phoned or e-mailed;
-- any other reason = through the online booking engine (the engine sends its own reason codes).
-- =====================================================================
DROP VIEW IF EXISTS reporting.v_cancellation_impact CASCADE;
DROP VIEW IF EXISTS reporting.v_cancellation_reasons CASCADE;
DROP VIEW IF EXISTS reporting.v_cancellation_bookings CASCADE;
DO $$ BEGIN
  IF to_regclass('staging.opera_reservations') IS NULL THEN
    CREATE TABLE IF NOT EXISTS staging.opera_reservations (resort TEXT, resv_id BIGINT, profile_id BIGINT,
      arrival_date DATE, departure_date DATE, status TEXT, booked_at TIMESTAMP, cancelled_at TIMESTAMP, channel TEXT,
      guarantee_code TEXT, name_usage_type TEXT, parent_resv_id BIGINT);
  END IF;
END $$;
ALTER TABLE staging.opera_reservations ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMP,
  ADD COLUMN IF NOT EXISTS name_usage_type TEXT, ADD COLUMN IF NOT EXISTS departure_date DATE,
  ADD COLUMN IF NOT EXISTS status TEXT, ADD COLUMN IF NOT EXISTS cancel_reason TEXT,
  ADD COLUMN IF NOT EXISTS profile_id BIGINT;

-- OPERA's cancellation codes (Configuration > Cancellation Codes) and how each one is counted.
-- v9: per property; resort '*' = every property unless a property has its own line for the code.
-- Generic lines are added for every install; RECAP = agent (phone / e-mail) is one property's own practice (upgrades from 8.x only).
CREATE TABLE IF NOT EXISTS hotel.cancel_reason_map (
  code TEXT PRIMARY KEY, description TEXT NOT NULL,
  counted_as TEXT NOT NULL DEFAULT 'Online / other',   -- Agent (phone / e-mail) | Online / other | Duplicate | Block cancelled (OXI)
  note TEXT);
ALTER TABLE hotel.cancel_reason_map ADD COLUMN IF NOT EXISTS resort TEXT NOT NULL DEFAULT '*';
DO $$ BEGIN   -- 8.x tables keyed on code alone: re-key on (resort, code); the 8.x RECAP line becomes that property's
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'cancel_reason_map_pkey'
             AND conrelid = 'hotel.cancel_reason_map'::regclass AND array_length(conkey, 1) = 1) THEN
    ALTER TABLE hotel.cancel_reason_map DROP CONSTRAINT cancel_reason_map_pkey;
    UPDATE hotel.cancel_reason_map SET resort = COALESCE((SELECT MIN(resort) FROM hotel.properties), '*') WHERE code = 'RECAP';
    ALTER TABLE hotel.cancel_reason_map ADD PRIMARY KEY (resort, code);
  END IF;
END $$;
INSERT INTO hotel.cancel_reason_map (resort, code, description, counted_as) VALUES
  ('*', 'DEATH', 'Death', 'Online / other'), ('*', 'DUPLT', 'Duplicate Reservation', 'Duplicate'),
  ('*', 'FAM EMG', 'Family Emergency', 'Online / other'), ('*', 'BRATE', 'Found Better Rate', 'Online / other'),
  ('*', 'FLGHT', 'Flight', 'Online / other'), ('*', 'FINCL', 'Financial Reasons', 'Online / other'),
  ('*', 'SICK', 'Health Reasons', 'Online / other'), ('*', 'TRV DOC', 'Inadequate Travel Documents', 'Online / other'),
  ('*', 'LOINT', 'Lack of Interest', 'Online / other'), ('*', 'MED EMG', 'Medical Emergency', 'Online / other'),
  ('*', 'NOPAY', 'No Payment Received', 'Online / other'), ('*', 'RECAP', 'Recap Report', 'Online / other'),
  ('*', 'BLK_CNCL', 'Reservation cancelled - block cancellation received by OXI', 'Block cancelled (OXI)'),
  ('*', 'WTHER', 'Weather', 'Online / other')
ON CONFLICT (resort, code) DO NOTHING;
-- (the property upgraded from 8.x keeps its own RECAP line from the re-key above; nothing is added for new installs)
-- any other code found on cancelled reservations (any property): added as "online / other" with the code as its
-- description, so every cancellation is counted; the meaning can be changed per property later
INSERT INTO hotel.cancel_reason_map (resort, code, description, counted_as)
SELECT DISTINCT '*', TRIM(r.cancel_reason), TRIM(r.cancel_reason), 'Online / other'
FROM staging.opera_reservations r
WHERE r.status = 'CANCELLED' AND NULLIF(TRIM(r.cancel_reason), '') IS NOT NULL
ON CONFLICT (resort, code) DO NOTHING;

CREATE VIEW reporting.v_cancellation_bookings AS
WITH x AS (
  SELECT r.resort, r.resv_id, r.profile_id, r.status, r.arrival_date,
         GREATEST(COALESCE(r.departure_date, r.arrival_date + 1) - r.arrival_date, 0) AS nights,
         r.cancelled_at, NULLIF(TRIM(r.cancel_reason), '') AS reason
  FROM staging.opera_reservations r
  WHERE r.status IN ('CANCELLED', 'NO SHOW') AND COALESCE(r.name_usage_type, '') <> 'AG'
    AND r.arrival_date >= (date_trunc('month', CURRENT_DATE) - INTERVAL '25 months')::date
    AND r.arrival_date < (date_trunc('month', CURRENT_DATE) + INTERVAL '13 months')::date),
ph AS (   -- placeholder room types on any night of the booking
  SELECT DISTINCT n.resort, n.resv_name_id
  FROM staging.opera_room_nights n
  WHERE n.status IN ('CANCELLED', 'NO SHOW')
    AND (COALESCE(n.pseudo_yn, 'N') = 'Y' OR COALESCE(n.room_category, '') LIKE '-%')),
rev AS (  -- booked room revenue, where OPERA kept the nightly rows
  SELECT n.resort, n.resv_name_id, SUM(n.room_revenue) AS room_revenue
  FROM staging.opera_room_nights n
  WHERE n.status IN ('CANCELLED', 'NO SHOW')
  GROUP BY 1, 2)
SELECT x.resort, x.resv_id, x.status, x.arrival_date, date_trunc('month', x.arrival_date)::date AS arrival_month,
       x.nights, x.cancelled_at::date AS cancelled_on,
       CASE WHEN x.cancelled_at IS NOT NULL THEN x.arrival_date - x.cancelled_at::date END AS days_before_arrival,
       COALESCE(x.reason, '(none)') AS reason, COALESCE(m.description, x.reason, 'No reason entered') AS reason_description,
       CASE WHEN x.status = 'NO SHOW' THEN 'No-show'
            WHEN ph.resv_name_id IS NOT NULL THEN 'Placeholder room type'
            WHEN m.counted_as = 'Duplicate' THEN 'Duplicate'
            WHEN m.counted_as = 'Block cancelled (OXI)' THEN 'Block cancelled (OXI)'
            WHEN x.profile_id IS NOT NULL AND EXISTS (
                   SELECT 1 FROM staging.opera_reservations o
                   WHERE o.resort = x.resort AND o.profile_id = x.profile_id AND o.resv_id <> x.resv_id
                     AND o.status NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST', 'PROSPECT')
                     AND o.arrival_date < COALESCE(x.arrival_date + x.nights, x.arrival_date) + 7
                     AND COALESCE(o.departure_date, o.arrival_date + 1) > x.arrival_date - 7) THEN 'Rebooked'
            WHEN m.counted_as = 'Agent (phone / e-mail)' THEN 'Lost - cancelled by agent (phone / e-mail)'
            ELSE 'Lost - cancelled online / other' END AS outcome,
       ROUND(COALESCE(v.room_revenue, 0) * COALESCE(i.revenue_calibration, 1)) AS room_revenue
FROM x
LEFT JOIN LATERAL (SELECT * FROM hotel.cancel_reason_map mm
                   WHERE mm.code = x.reason AND mm.resort IN (x.resort, '*')
                   ORDER BY (mm.resort = x.resort) DESC LIMIT 1) m ON TRUE
LEFT JOIN ph ON ph.resort = x.resort AND ph.resv_name_id = x.resv_id
LEFT JOIN rev v ON v.resort = x.resort AND v.resv_name_id = x.resv_id
LEFT JOIN hotel.forecast_run_info i ON i.resort = x.resort;

-- monthly figures (column names kept for the Executive Report; stay_month = ARRIVAL month)
CREATE VIEW reporting.v_cancellation_impact AS
SELECT resort, arrival_month AS stay_month,
       COUNT(*) FILTER (WHERE outcome LIKE 'Lost%')::numeric AS cancelled_reservations,
       COALESCE(SUM(nights) FILTER (WHERE outcome LIKE 'Lost%'), 0)::numeric AS cancelled_room_nights,
       COALESCE(SUM(room_revenue) FILTER (WHERE outcome LIKE 'Lost%'), 0) AS cancelled_revenue,
       COUNT(*) FILTER (WHERE outcome LIKE 'Lost%' AND days_before_arrival <= 7)::numeric AS cancelled_within_7_days,
       COUNT(*) FILTER (WHERE outcome LIKE 'Lost%' AND days_before_arrival BETWEEN 8 AND 30)::numeric AS cancelled_8_to_30_days,
       COUNT(*) FILTER (WHERE outcome LIKE 'Lost%' AND days_before_arrival > 30)::numeric AS cancelled_over_30_days,
       COALESCE(SUM(nights) FILTER (WHERE outcome = 'No-show'), 0)::numeric AS no_show_room_nights,
       COALESCE(SUM(room_revenue) FILTER (WHERE outcome = 'No-show'), 0) AS no_show_revenue,
       COUNT(*) FILTER (WHERE outcome = 'Lost - cancelled by agent (phone / e-mail)')::numeric AS lost_by_agent,
       COUNT(*) FILTER (WHERE outcome = 'Lost - cancelled online / other')::numeric AS lost_online,
       COUNT(*) FILTER (WHERE outcome = 'No-show')::numeric AS no_show_bookings,
       COUNT(*) FILTER (WHERE outcome = 'Rebooked')::numeric AS rebooked,
       COUNT(*) FILTER (WHERE outcome = 'Duplicate')::numeric AS duplicates,
       COUNT(*) FILTER (WHERE outcome = 'Block cancelled (OXI)')::numeric AS block_cancelled,
       COUNT(*) FILTER (WHERE outcome = 'Placeholder room type')::numeric AS placeholders,
       COUNT(*) FILTER (WHERE outcome <> 'No-show')::numeric AS all_cancelled_in_opera
FROM reporting.v_cancellation_bookings
GROUP BY resort, arrival_month;

-- lost bookings by OPERA cancellation reason and month
CREATE VIEW reporting.v_cancellation_reasons AS
SELECT resort, arrival_month, reason, reason_description, outcome,
       COUNT(*)::numeric AS bookings, SUM(nights)::numeric AS room_nights, SUM(room_revenue) AS room_revenue,
       ROUND(AVG(days_before_arrival)) AS avg_days_before_arrival
FROM reporting.v_cancellation_bookings
WHERE outcome <> 'No-show'
GROUP BY resort, arrival_month, reason, reason_description, outcome;

DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT SELECT ON reporting.v_cancellation_bookings, reporting.v_cancellation_reasons, hotel.cancel_reason_map
      TO metabase_user;
  END IF;
END $$;

-- =====================================================================
-- Events and holidays - Jamaica public holidays, the main US holiday weekends (largest source market)
-- and the festive season are added once (setting events_seeded); add, change or delete events in the Print portal
-- (Events page). The list shows events from 30 days ago to a year ahead.
-- =====================================================================
DO $$ BEGIN
  -- v9: per property, once, from the property's holiday countries (JM, US); the festive season for every property.
  -- An install upgraded from 8.x that was already seeded (setting events_seeded) counts as seeded for that property.
  IF EXISTS (SELECT 1 FROM hotel.forecast_settings WHERE setting = 'events_seeded') THEN
    INSERT INTO hotel.forecast_settings (setting, value, note)
    SELECT 'events_seeded_' || resort, 'v8.9', 'Holidays already added before v9' FROM hotel.properties
    ON CONFLICT DO NOTHING;   -- an upgrade from 8.x has exactly one property
  END IF;
  IF EXISTS (SELECT 1 FROM hotel.properties p WHERE p.active AND NOT EXISTS (
               SELECT 1 FROM hotel.forecast_settings s WHERE s.setting = 'events_seeded_' || p.resort)) THEN
    INSERT INTO hotel.events (resort, date_from, date_to, event_name, notes)
    SELECT r.resort, v.d1::date, v.d2::date, v.name, v.note
    FROM hotel.properties r
    CROSS JOIN (VALUES
  ('2026-07-04', '2026-07-04', 'Independence Day (US)', 'US holiday - main source market'),
  ('2026-08-01', '2026-08-01', 'Emancipation Day', 'Jamaica public holiday'),
  ('2026-08-06', '2026-08-06', 'Independence Day', 'Jamaica public holiday'),
  ('2026-09-05', '2026-09-07', 'Labor Day weekend (US)', 'US holiday - main source market'),
  ('2026-10-19', '2026-10-19', 'National Heroes Day', 'Jamaica public holiday'),
  ('2026-11-25', '2026-11-29', 'Thanksgiving (US)', 'US holiday - main source market'),
  ('2026-12-20', '2027-01-03', 'Festive season (Christmas - New Year)', 'Peak travel period'),
  ('2026-12-25', '2026-12-25', 'Christmas Day', 'Jamaica public holiday'),
  ('2026-12-26', '2026-12-26', 'Boxing Day', 'Jamaica public holiday'),
  ('2027-01-01', '2027-01-01', 'New Year''s Day', 'Jamaica public holiday'),
  ('2027-01-16', '2027-01-18', 'Martin Luther King Jr. weekend (US)', 'US holiday - main source market'),
  ('2027-02-10', '2027-02-10', 'Ash Wednesday', 'Jamaica public holiday'),
  ('2027-02-13', '2027-02-15', 'Presidents'' Day weekend (US)', 'US holiday - main source market'),
  ('2027-03-26', '2027-03-26', 'Good Friday', 'Jamaica public holiday'),
  ('2027-03-29', '2027-03-29', 'Easter Monday', 'Jamaica public holiday'),
  ('2027-05-23', '2027-05-23', 'Labour Day', 'Jamaica public holiday'),
  ('2027-05-29', '2027-05-31', 'Memorial Day weekend (US)', 'US holiday - main source market'),
  ('2027-07-04', '2027-07-04', 'Independence Day (US)', 'US holiday - main source market'),
  ('2027-08-01', '2027-08-01', 'Emancipation Day', 'Jamaica public holiday'),
  ('2027-08-06', '2027-08-06', 'Independence Day', 'Jamaica public holiday'),
  ('2027-09-04', '2027-09-06', 'Labor Day weekend (US)', 'US holiday - main source market'),
  ('2027-10-18', '2027-10-18', 'National Heroes Day', 'Jamaica public holiday'),
  ('2027-11-24', '2027-11-28', 'Thanksgiving (US)', 'US holiday - main source market'),
  ('2027-12-20', '2028-01-03', 'Festive season (Christmas - New Year)', 'Peak travel period'),
  ('2027-12-25', '2027-12-25', 'Christmas Day', 'Jamaica public holiday'),
  ('2027-12-26', '2027-12-26', 'Boxing Day', 'Jamaica public holiday'),
  ('2028-01-01', '2028-01-01', 'New Year''s Day', 'Jamaica public holiday'),
  ('2028-01-15', '2028-01-17', 'Martin Luther King Jr. weekend (US)', 'US holiday - main source market'),
  ('2028-02-19', '2028-02-21', 'Presidents'' Day weekend (US)', 'US holiday - main source market'),
  ('2028-03-01', '2028-03-01', 'Ash Wednesday', 'Jamaica public holiday'),
  ('2028-04-14', '2028-04-14', 'Good Friday', 'Jamaica public holiday'),
  ('2028-04-17', '2028-04-17', 'Easter Monday', 'Jamaica public holiday'),
  ('2028-05-23', '2028-05-23', 'Labour Day', 'Jamaica public holiday'),
  ('2028-05-27', '2028-05-29', 'Memorial Day weekend (US)', 'US holiday - main source market'),
  ('2028-07-04', '2028-07-04', 'Independence Day (US)', 'US holiday - main source market'),
  ('2028-08-01', '2028-08-01', 'Emancipation Day', 'Jamaica public holiday'),
  ('2028-08-06', '2028-08-06', 'Independence Day', 'Jamaica public holiday'),
  ('2028-09-02', '2028-09-04', 'Labor Day weekend (US)', 'US holiday - main source market'),
  ('2028-10-16', '2028-10-16', 'National Heroes Day', 'Jamaica public holiday'),
  ('2028-11-22', '2028-11-26', 'Thanksgiving (US)', 'US holiday - main source market'),
  ('2028-12-20', '2029-01-03', 'Festive season (Christmas - New Year)', 'Peak travel period'),
  ('2028-12-25', '2028-12-25', 'Christmas Day', 'Jamaica public holiday'),
  ('2028-12-26', '2028-12-26', 'Boxing Day', 'Jamaica public holiday')

    ) v(d1, d2, name, note)
    WHERE r.active
      AND NOT EXISTS (SELECT 1 FROM hotel.forecast_settings s WHERE s.setting = 'events_seeded_' || r.resort)
      AND (v.note = 'Peak travel period'
           OR (v.note LIKE 'Jamaica%' AND 'JM' = ANY(COALESCE(r.holiday_countries, '{}')))
           OR (v.note LIKE 'US %' AND 'US' = ANY(COALESCE(r.holiday_countries, '{}'))))
    ON CONFLICT DO NOTHING;
    INSERT INTO hotel.forecast_settings (setting, value, note)
    SELECT 'events_seeded_' || resort, to_char(CURRENT_DATE, 'YYYY-MM-DD'),
           'Holidays added to hotel.events once for this property; delete this setting to add them again'
    FROM hotel.properties WHERE active ON CONFLICT DO NOTHING;
  END IF;
END $$;

CREATE OR REPLACE VIEW reporting.v_events AS
SELECT e.resort, e.event_name, e.date_from, e.date_to, e.notes,
       ROUND(AVG(100.0 * f.otb_rooms / f.total_rooms), 1) AS on_books_pct,
       ROUND(AVG(100.0 * f.forecast_rooms / f.total_rooms), 1) AS forecast_pct,
       ROUND(AVG(100.0 * f.stly_otb_rooms / f.total_rooms), 1) AS stly_pct
FROM hotel.events e
LEFT JOIN hotel.forecast_daily f ON f.resort = e.resort AND f.stay_date BETWEEN e.date_from AND e.date_to
WHERE e.date_to >= CURRENT_DATE - 30 AND e.date_from <= CURRENT_DATE + 365
GROUP BY e.resort, e.event_name, e.date_from, e.date_to, e.notes;

DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT SELECT ON reporting.v_cancellation_impact, reporting.v_events TO metabase_user;
  END IF;
END $$;

-- =====================================================================
-- Guest Loyalty Explorer. Rebuilt after each guest-history load (reporting.refresh_guest_loyalty()).
-- Corrections against the old "how many times guests have stayed" count:
--   * one person, several OPERA profiles: profiles with the same surname, first name and birthday are matched INSIDE
--     OPERA and only the profile numbers come here (staging.opera_person_map) - no names or birth dates are stored
--   * a stay extended or split into back-to-back reservations (or two rooms at once) counts as ONE visit
--   * complimentary / house-use stays, placeholder room types and day use are left out
--   * accompanying partners (usage type AG) are marked, so the figures can be shown for main guests only
-- =====================================================================
CREATE TABLE IF NOT EXISTS staging.opera_person_map (
  resort TEXT, profile_id BIGINT, person_id BIGINT, loaded_at TIMESTAMP DEFAULT now(), PRIMARY KEY (resort, profile_id));
ALTER TABLE staging.opera_reservation_stat_daily ADD COLUMN IF NOT EXISTS resv_name_id BIGINT,
  ADD COLUMN IF NOT EXISTS country TEXT, ADD COLUMN IF NOT EXISTS market_code TEXT, ADD COLUMN IF NOT EXISTS source_code TEXT,
  ADD COLUMN IF NOT EXISTS room_category TEXT, ADD COLUMN IF NOT EXISTS room_revenue NUMERIC,
  ADD COLUMN IF NOT EXISTS house_use_yn TEXT, ADD COLUMN IF NOT EXISTS complimentary_yn TEXT,
  ADD COLUMN IF NOT EXISTS agent_id NUMERIC;
ALTER TABLE staging.opera_reservations ADD COLUMN IF NOT EXISTS booked_at TIMESTAMP;
ALTER TABLE staging.opera_room_nights ADD COLUMN IF NOT EXISTS agent_id BIGINT, ADD COLUMN IF NOT EXISTS pseudo_yn TEXT;

CREATE TABLE IF NOT EXISTS reporting.rpt_guest_visits (
  resort TEXT, person_id BIGINT, visit_no INT, arrival_date DATE, departure_date DATE, nights INT, lead_days INT,
  companion BOOLEAN, country TEXT, market_code TEXT, source_code TEXT, agent_id BIGINT, room_category TEXT,
  room_revenue NUMERIC);
CREATE TABLE IF NOT EXISTS reporting.rpt_guest_profiles (
  resort TEXT, person_id BIGINT, profiles INT, visits INT, nights INT, first_arrival DATE, last_departure DATE,
  preferred_month INT, preferred_dow INT, avg_nights NUMERIC, avg_lead_days NUMERIC, avg_gap_months NUMERIC,
  country TEXT, market_code TEXT, source_code TEXT, agent_id BIGINT, room_category TEXT, revenue NUMERIC,
  avg_rate NUMERIC, companion_only BOOLEAN, status TEXT, band TEXT, band_order INT, next_arrival DATE);
CREATE INDEX IF NOT EXISTS ix_rgv_person ON reporting.rpt_guest_visits (resort, person_id);
CREATE INDEX IF NOT EXISTS ix_rgp_band ON reporting.rpt_guest_profiles (resort, band_order);

CREATE OR REPLACE FUNCTION reporting.refresh_guest_loyalty() RETURNS TEXT LANGUAGE plpgsql AS $fn$
DECLARE n1 INT; n2 INT;
BEGIN
  DELETE FROM reporting.rpt_guest_visits;     -- DELETE, not TRUNCATE: open pages keep the old rows until commit
  DELETE FROM reporting.rpt_guest_profiles;
  INSERT INTO reporting.rpt_guest_visits
  WITH s AS (     -- completed stays, one row per reservation record
    SELECT r.resort, r.resv_id, COALESCE(pm.person_id, r.profile_id) AS person_id, r.arrival_date, r.departure_date,
           r.booked_at, COALESCE(r.name_usage_type, '') = 'AG' AS companion
    FROM staging.opera_reservations r
    LEFT JOIN staging.opera_person_map pm ON pm.resort = r.resort AND pm.profile_id = r.profile_id
    WHERE r.status = 'CHECKED OUT' AND r.profile_id IS NOT NULL AND r.departure_date > r.arrival_date),
  sd AS (         -- night-audit statistics of those reservations: codes from the first night, revenue in total
    SELECT DISTINCT ON (d.resort, d.resv_name_id) d.resort, d.resv_name_id, d.country, d.market_code, d.source_code,
           d.agent_id, d.room_category,
           SUM(COALESCE(d.room_revenue, 0)) OVER w AS room_revenue,
           BOOL_OR(COALESCE(d.complimentary_yn, 'N') = 'Y' OR COALESCE(d.house_use_yn, 'N') = 'Y') OVER w AS comp
    FROM staging.opera_reservation_stat_daily d
    WHERE d.resv_name_id IN (SELECT resv_id FROM s)
    WINDOW w AS (PARTITION BY d.resort, d.resv_name_id)
    ORDER BY d.resort, d.resv_name_id, d.business_date),
  rn AS (         -- recent stays not yet in the statistics: from the nightly booking rows
    SELECT DISTINCT ON (n.resort, n.resv_name_id) n.resort, n.resv_name_id, n.market_code, n.source_code, n.agent_id,
           n.room_category, SUM(COALESCE(n.room_revenue, 0)) OVER (PARTITION BY n.resort, n.resv_name_id) AS room_revenue,
           BOOL_OR(COALESCE(n.pseudo_yn, 'N') = 'Y' OR COALESCE(n.room_category, '') LIKE '-%')
             OVER (PARTITION BY n.resort, n.resv_name_id) AS placeholder
    FROM staging.opera_room_nights n
    WHERE n.resv_name_id IN (SELECT resv_id FROM s)
    ORDER BY n.resort, n.resv_name_id, n.stay_date),
  k AS (
    SELECT s.*, COALESCE(NULLIF(sd.country, ''), 'Not recorded') AS country, COALESCE(sd.market_code, rn.market_code) AS market_code,
           COALESCE(sd.source_code, rn.source_code) AS source_code, COALESCE(sd.agent_id::bigint, rn.agent_id) AS agent_id,
           COALESCE(sd.room_category, rn.room_category) AS room_category,
           COALESCE(sd.room_revenue, rn.room_revenue, 0) AS room_revenue
    FROM s
    LEFT JOIN sd ON sd.resort = s.resort AND sd.resv_name_id = s.resv_id
    LEFT JOIN rn ON rn.resort = s.resort AND rn.resv_name_id = s.resv_id
    WHERE NOT COALESCE(sd.comp, FALSE) AND NOT COALESCE(rn.placeholder, FALSE)
      AND COALESCE(sd.room_category, rn.room_category, '') NOT LIKE '-%'),
  g AS (          -- a new visit starts when the arrival is more than a day after every earlier departure
    SELECT k.*, CASE WHEN k.arrival_date > MAX(k.departure_date) OVER (PARTITION BY k.resort, k.person_id
                       ORDER BY k.arrival_date, k.resv_id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) + 1
                     OR ROW_NUMBER() OVER (PARTITION BY k.resort, k.person_id ORDER BY k.arrival_date, k.resv_id) = 1
                     THEN 1 ELSE 0 END AS new_visit
    FROM k),
  v AS (SELECT g.*, SUM(new_visit) OVER (PARTITION BY resort, person_id ORDER BY arrival_date, resv_id) AS visit_no FROM g)
  SELECT resort, person_id, visit_no::int, MIN(arrival_date), MAX(departure_date), (MAX(departure_date) - MIN(arrival_date))::int,
         (MIN(arrival_date) - MIN(booked_at)::date)::int, BOOL_AND(companion),
         (ARRAY_AGG(country ORDER BY arrival_date, resv_id))[1], (ARRAY_AGG(market_code ORDER BY arrival_date, resv_id))[1],
         (ARRAY_AGG(source_code ORDER BY arrival_date, resv_id))[1], (ARRAY_AGG(agent_id ORDER BY arrival_date, resv_id))[1],
         (ARRAY_AGG(room_category ORDER BY arrival_date, resv_id))[1], SUM(room_revenue)
  FROM v GROUP BY resort, person_id, visit_no;
  GET DIAGNOSTICS n1 = ROW_COUNT;

  INSERT INTO reporting.rpt_guest_profiles
  WITH p AS (
    SELECT v.resort, v.person_id, COUNT(*) AS visits, SUM(v.nights) AS nights, MIN(v.arrival_date) AS first_arrival,
           MAX(v.departure_date) AS last_departure,
           mode() WITHIN GROUP (ORDER BY EXTRACT(MONTH FROM v.arrival_date)::int) AS preferred_month,
           mode() WITHIN GROUP (ORDER BY EXTRACT(DOW FROM v.arrival_date)::int) AS preferred_dow,
           ROUND(AVG(v.nights), 1) AS avg_nights,
           ROUND(AVG(v.lead_days) FILTER (WHERE v.lead_days BETWEEN 0 AND 730)) AS avg_lead_days,
           CASE WHEN COUNT(*) > 1 THEN ROUND((MAX(v.arrival_date) - MIN(v.arrival_date)) / 30.44 / (COUNT(*) - 1), 1) END
             AS avg_gap_months,
           mode() WITHIN GROUP (ORDER BY v.country) AS country, mode() WITHIN GROUP (ORDER BY v.market_code) AS market_code,
           mode() WITHIN GROUP (ORDER BY v.source_code) AS source_code, mode() WITHIN GROUP (ORDER BY v.agent_id) AS agent_id,
           mode() WITHIN GROUP (ORDER BY v.room_category) AS room_category, SUM(v.room_revenue) AS revenue,
           ROUND(SUM(v.room_revenue) / NULLIF(SUM(v.nights), 0), 2) AS avg_rate, BOOL_AND(v.companion) AS companion_only
    FROM reporting.rpt_guest_visits v GROUP BY v.resort, v.person_id),
  nx AS (
    SELECT r.resort, COALESCE(pm.person_id, r.profile_id) AS person_id, MIN(r.arrival_date) AS next_arrival
    FROM staging.opera_reservations r
    LEFT JOIN staging.opera_person_map pm ON pm.resort = r.resort AND pm.profile_id = r.profile_id
    WHERE r.status IN ('RESERVED', 'CHECKED IN', 'DUE IN') AND r.arrival_date >= CURRENT_DATE - 30
      AND r.arrival_date < CURRENT_DATE + 366 AND r.profile_id IS NOT NULL
    GROUP BY 1, 2),
  pc AS (SELECT resort, person_id, COUNT(*) AS profiles FROM staging.opera_person_map GROUP BY 1, 2)
  SELECT p.resort, p.person_id, COALESCE(pc.profiles, 1), p.visits, p.nights, p.first_arrival, p.last_departure,
         p.preferred_month, p.preferred_dow, p.avg_nights, p.avg_lead_days, p.avg_gap_months, p.country, p.market_code,
         p.source_code, p.agent_id, p.room_category, p.revenue, p.avg_rate, p.companion_only,
         CASE WHEN p.last_departure >= CURRENT_DATE - INTERVAL '24 months' THEN 'Active (last 2 years)'
              ELSE 'Lapsed (2+ years)' END,
         CASE WHEN p.visits = 1 THEN '1 visit' WHEN p.visits = 2 THEN '2 visits' WHEN p.visits <= 4 THEN '3-4 visits'
              WHEN p.visits <= 9 THEN '5-9 visits' ELSE '10+ visits' END,
         CASE WHEN p.visits = 1 THEN 1 WHEN p.visits = 2 THEN 2 WHEN p.visits <= 4 THEN 3 WHEN p.visits <= 9 THEN 5 ELSE 10 END,
         nx.next_arrival
  FROM p
  LEFT JOIN nx ON nx.resort = p.resort AND nx.person_id = p.person_id
  LEFT JOIN pc ON pc.resort = p.resort AND pc.person_id = p.person_id;
  GET DIAGNOSTICS n2 = ROW_COUNT;
  RETURN format('%s visits, %s guests', n1, n2);
END $fn$;

-- the dashboard chart (main guests and partners shown apart)
DROP VIEW IF EXISTS reporting.v_guest_loyalty CASCADE;
CREATE VIEW reporting.v_guest_loyalty AS
SELECT resort, band AS loyalty_band, band_order,
       COUNT(*) FILTER (WHERE NOT companion_only) AS main_guests,
       COUNT(*) FILTER (WHERE companion_only) AS companions,
       COUNT(*) AS guests, SUM(visits) AS total_stays
FROM reporting.rpt_guest_profiles GROUP BY resort, band, band_order;

CREATE OR REPLACE VIEW reporting.v_guest_loyalty_profiles AS
SELECT p.*, to_char(make_date(2000, p.preferred_month, 1), 'FMMonth') AS preferred_month_name,
       (ARRAY['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'])[p.preferred_dow + 1] AS preferred_day,
       COALESCE(a.account_name, CASE WHEN p.agent_id IS NOT NULL THEN 'Agent ' || p.agent_id END, 'Direct / no agent') AS agent_name,
       COALESCE(mc.description, p.market_code, 'Not recorded') AS market,
       COALESCE(reporting.room_label(p.resort, p.room_category), 'Not recorded') AS room_type
FROM reporting.rpt_guest_profiles p
LEFT JOIN staging.opera_accounts a ON a.name_id = p.agent_id
LEFT JOIN (SELECT DISTINCT ON (market_code) market_code, description FROM staging.opera_market_codes
           ORDER BY market_code, loaded_at DESC) mc ON mc.market_code = p.market_code;

DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT SELECT ON reporting.rpt_guest_visits, reporting.rpt_guest_profiles, reporting.v_guest_loyalty,
      reporting.v_guest_loyalty_profiles TO metabase_user;
  END IF;
END $$;
