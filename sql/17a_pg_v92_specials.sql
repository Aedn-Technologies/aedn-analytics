-- Aedn Analytics 9.2.24: guest special requests (OPERA's Specials Statistics), warehouse side.
-- Sources: staging.opera_resv_specials  (reservation number + special request number, copied nightly by
--                                         extract_specials.py: codes only - no names, no free-text comments)
--          staging.opera_special_codes   (the property's code list: code, description)
--          staging.opera_reservation_stat_daily (night-audit statistics - the figures OPERA's own report adds up)
-- reporting.refresh_specials() rebuilds reporting.rpt_specials_daily after each night-audit refresh (build_forecast.py).
-- A reservation with two special requests counts once under each (as in OPERA's report). Safe to re-run.

CREATE TABLE IF NOT EXISTS staging.opera_resv_specials (
  resort TEXT NOT NULL, resv_name_id BIGINT NOT NULL, special_request_id BIGINT NOT NULL, loaded_at TIMESTAMP DEFAULT now());
CREATE INDEX IF NOT EXISTS ix_resv_specials ON staging.opera_resv_specials (resort, resv_name_id);
CREATE TABLE IF NOT EXISTS staging.opera_special_codes (
  resort TEXT, special_request_id BIGINT, special_request TEXT, description TEXT, order_by NUMERIC, inactive_date DATE,
  loaded_at TIMESTAMP DEFAULT now());

-- columns read below (filled by extract_stat_daily.py; empty until loaded)
ALTER TABLE staging.opera_reservation_stat_daily
  ADD COLUMN IF NOT EXISTS resv_name_id NUMERIC, ADD COLUMN IF NOT EXISTS nights NUMERIC,
  ADD COLUMN IF NOT EXISTS adults NUMERIC, ADD COLUMN IF NOT EXISTS children NUMERIC,
  ADD COLUMN IF NOT EXISTS arr_rooms NUMERIC, ADD COLUMN IF NOT EXISTS arr_persons NUMERIC,
  ADD COLUMN IF NOT EXISTS no_show_rooms NUMERIC, ADD COLUMN IF NOT EXISTS no_show_persons NUMERIC,
  ADD COLUMN IF NOT EXISTS cancelled_rooms NUMERIC, ADD COLUMN IF NOT EXISTS cancelled_persons NUMERIC,
  ADD COLUMN IF NOT EXISTS room_revenue NUMERIC, ADD COLUMN IF NOT EXISTS food_revenue NUMERIC,
  ADD COLUMN IF NOT EXISTS other_revenue NUMERIC;

-- one row per reservation and special request code (unknown code numbers show as #<number>)
CREATE OR REPLACE VIEW reporting.v_resv_specials AS
SELECT DISTINCT x.resort, x.resv_name_id,
       COALESCE(NULLIF(TRIM(c.special_request), ''), '#' || x.special_request_id) AS code,
       COALESCE(c.description, CASE WHEN c.special_request_id IS NULL
                                    THEN 'Code not readable - DBA grant on SPECIAL_REQUESTS (dba_kit 02)' END) AS description
FROM staging.opera_resv_specials x
LEFT JOIN staging.opera_special_codes c ON c.special_request_id = x.special_request_id;

-- night-audit figures per business date and special request
CREATE TABLE IF NOT EXISTS reporting.rpt_specials_daily (
  resort TEXT, business_date DATE, code TEXT, description TEXT,
  rooms NUMERIC, persons NUMERIC, arr_rooms NUMERIC, arr_persons NUMERIC, ns_rooms NUMERIC, ns_persons NUMERIC,
  cx_rooms NUMERIC, cx_persons NUMERIC, room_revenue NUMERIC, food_revenue NUMERIC, other_revenue NUMERIC,
  built_at TIMESTAMP);
CREATE INDEX IF NOT EXISTS ix_rpt_specials_daily ON reporting.rpt_specials_daily (business_date, code);

CREATE OR REPLACE FUNCTION reporting.refresh_specials() RETURNS TEXT LANGUAGE plpgsql AS $fn$
DECLARE n INT;
BEGIN
  DELETE FROM reporting.rpt_specials_daily;   -- DELETE, not TRUNCATE: open reports keep reading until this commits
  INSERT INTO reporting.rpt_specials_daily
  SELECT s.resort, s.business_date::date, sp.code, MAX(sp.description),
         SUM(COALESCE(s.nights, 0)),
         SUM(CASE WHEN COALESCE(s.nights, 0) > 0 THEN COALESCE(s.adults, 0) + COALESCE(s.children, 0) ELSE 0 END),
         SUM(COALESCE(s.arr_rooms, 0)), SUM(COALESCE(s.arr_persons, 0)),
         SUM(COALESCE(s.no_show_rooms, 0)), SUM(COALESCE(s.no_show_persons, 0)),
         SUM(COALESCE(s.cancelled_rooms, 0)), SUM(COALESCE(s.cancelled_persons, 0)),
         SUM(COALESCE(s.room_revenue, 0)), SUM(COALESCE(s.food_revenue, 0)), SUM(COALESCE(s.other_revenue, 0)),
         now()
  FROM staging.opera_reservation_stat_daily s
  JOIN reporting.v_resv_specials sp ON sp.resort = s.resort AND sp.resv_name_id = s.resv_name_id::BIGINT
  GROUP BY s.resort, s.business_date::date, sp.code;
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN format('Specials statistics: %s rows', n);
END $fn$;

-- special requests on the books, per night (bookings not cancelled; shares count the room once, as hotel.v_room_nights)
CREATE OR REPLACE VIEW reporting.v_specials_otb AS
SELECT r.resort, r.stay_date, sp.code, MAX(sp.description) AS description,
       SUM(r.rooms) AS rooms,
       SUM(CASE WHEN r.stay_date = r.arrival_date THEN r.rooms ELSE 0 END) AS arrival_rooms,
       SUM(COALESCE(r.persons, 0)) AS persons
FROM hotel.v_room_nights r
JOIN reporting.v_resv_specials sp ON sp.resort = r.resort AND sp.resv_name_id = r.resv_name_id
WHERE r.cancelled_at IS NULL AND COALESCE(r.status, '') NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST')
GROUP BY r.resort, r.stay_date, sp.code;

DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT SELECT ON reporting.rpt_specials_daily, reporting.v_specials_otb, reporting.v_resv_specials TO metabase_user;
  END IF;
END $$;
