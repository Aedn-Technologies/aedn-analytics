-- OPERA Analytics reporting views for the new warehouse reports (Repeat Guests, Accompanying Guests,
-- Room Keys Log, dashboard tiles). Metabase reads only the hotel and reporting schemas, never staging, so the
-- reports read these views. No guest names anywhere: anonymous OPERA profile / reservation numbers only.
-- Applied by build_forecast.py as opera_etl (owner); metabase_user gets SELECT.

ALTER TABLE staging.opera_reservations ADD COLUMN IF NOT EXISTS parent_resv_id BIGINT;
ALTER TABLE staging.opera_reservations ADD COLUMN IF NOT EXISTS name_usage_type TEXT;

-- Room keys: OPERA's activity log (RESERVATION_ACTION: KEY CREATE / DUPLICATE / MODIFY / MOVED, Visionline VCT).
-- The 2013 interface-table layout (event_id column) is replaced.
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'staging'
             AND table_name = 'opera_key_events' AND column_name = 'event_id') THEN
    DROP TABLE staging.opera_key_events CASCADE;
  END IF;
END $$;
CREATE TABLE IF NOT EXISTS staging.opera_key_events (
  resort TEXT NOT NULL, action_key TEXT NOT NULL, command TEXT NOT NULL, business_date DATE, event_at TIMESTAMP,
  resv_name_id BIGINT, room TEXT, n_keys INT, encoder TEXT, valid_until TIMESTAMP, station TEXT, login_name TEXT,
  first_seen TIMESTAMP NOT NULL DEFAULT now(), PRIMARY KEY (resort, action_key));
CREATE INDEX IF NOT EXISTS ix_key_events_at ON staging.opera_key_events (event_at);

-- Start dates. Change with e.g.  python settings.py guest_history_start 2014-01-01  (then extract_guest_history.py)
INSERT INTO hotel.forecast_settings (setting, value, note) VALUES
  ('guest_history_start', '2013-01-01', 'Earliest arrival date loaded for guest history (repeat guests, loyalty)'),
  ('key_data_start', '2018-01-01', 'Room key events older than this are not kept')
ON CONFLICT (setting) DO NOTHING;
DELETE FROM hotel.forecast_settings WHERE setting = 'data_start_date';

CREATE TABLE IF NOT EXISTS hotel.key_commands (command TEXT PRIMARY KEY, label TEXT NOT NULL);
DELETE FROM hotel.key_commands WHERE command IN ('0201', '0202', '0301', '0302');
INSERT INTO hotel.key_commands VALUES ('KEY CREATE', 'New key'), ('KEY DUPLICATE', 'Duplicate key'),
  ('KEY MODIFY', 'Key changed'), ('KEY MOVED', 'Key moved (room move)') ON CONFLICT (command) DO NOTHING;

CREATE OR REPLACE VIEW reporting.v_resv_profiles AS
SELECT resort, resv_id, profile_id, arrival_date, departure_date, status, name_usage_type, parent_resv_id
FROM staging.opera_reservations;

-- nightly statistics; columns this OPERA install does not have come through as empty (NULL)
DO $v$
DECLARE
  want TEXT[] := ARRAY['resort','resv_name_id','business_date','nights','adults','children','room_revenue',
                       'complimentary_yn','house_use_yn','room','trunc_begin_date','trunc_end_date',
                       'total_room_tax','package_food_revenue','package_other_revenue','food_revenue','other_revenue',
                       'agent_id','company_id','source_code','market_code','rate_code'];
  txt TEXT[] := ARRAY['resort','complimentary_yn','house_use_yn','room','source_code','market_code','rate_code'];
  col TEXT; sel TEXT := '';
BEGIN
  FOREACH col IN ARRAY want LOOP
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'staging'
               AND table_name = 'opera_reservation_stat_daily' AND column_name = col) THEN
      sel := sel || col || ', ';
    ELSIF col = ANY (txt) THEN
      sel := sel || 'NULL::text AS ' || col || ', ';
    ELSE
      sel := sel || 'NULL::numeric AS ' || col || ', ';
    END IF;
  END LOOP;
  EXECUTE 'CREATE OR REPLACE VIEW reporting.v_stat_nightly AS SELECT ' || rtrim(sel, ', ')
       || ' FROM staging.opera_reservation_stat_daily';
END $v$;

DROP VIEW IF EXISTS reporting.v_key_events;
CREATE VIEW reporting.v_key_events AS
SELECT resort, command, business_date, event_at, room, n_keys, encoder, valid_until, station, login_name, first_seen
FROM staging.opera_key_events;

GRANT SELECT ON reporting.v_resv_profiles, reporting.v_stat_nightly, reporting.v_key_events, hotel.key_commands
  TO metabase_user;
