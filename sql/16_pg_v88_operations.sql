-- OPERA Analytics Guest Forecast for Operations, Revenue from Extras and Channel Value (gross and net of
-- commission). Pre-computed by reporting.refresh_v88_tables() after each warehouse refresh, so pages and PDFs read
-- small tables. Group Quote Check reads hotel.forecast_daily directly (no table here).
-- Sources: staging.opera_room_nights, hotel.forecast_daily, hotel.daily_actuals, staging.opera_fin_daily,
-- staging.opera_trx_codes, hotel.v_trx_type, hotel.fin_basis(), hotel.commission_rules, hotel.commission_statements.
-- No guest names or personal data: anonymous reservation ids only, and only inside this function.

CREATE TABLE IF NOT EXISTS reporting.rpt_ops_forecast (
  resort TEXT, stay_date DATE, total_rooms INT,
  rooms_otb NUMERIC, guests_otb NUMERIC, arr_rooms NUMERIC, arr_guests NUMERIC, dep_rooms NUMERIC, dep_guests NUMERIC,
  fc_rooms NUMERIC, fc_low NUMERIC, fc_high NUMERIC, guests_per_room NUMERIC,
  fc_guests NUMERIC, fc_guests_low NUMERIC, fc_guests_high NUMERIC, basis TEXT, built_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS reporting.rpt_extras_monthly (
  resort TEXT, month DATE, trx_code TEXT, description TEXT, amount NUMERIC, basis TEXT);
CREATE TABLE IF NOT EXISTS reporting.rpt_channel_value (
  resort TEXT, month DATE, period TEXT, channel TEXT, source_code TEXT, agent_id BIGINT, agent_name TEXT,
  room_nights NUMERIC, gross_revenue NUMERIC, commission_confirmed NUMERIC, commission_estimated NUMERIC,
  net_rate_revenue NUMERIC, revenue_not_recorded NUMERIC);

INSERT INTO hotel.forecast_settings (setting, value, note) VALUES
  ('ops_forecast_days', '90', 'Guest Forecast for Operations: days ahead'),
  ('extras_exclude_codes', '', 'Revenue from Extras: transaction codes to leave out, comma separated (e.g. package food and beverage allocations)'),
  ('net_rate_code_pattern', '%NET%', 'Channel Value: rate codes already net of commission (SQL LIKE pattern, case-insensitive)')
ON CONFLICT (setting) DO NOTHING;

CREATE OR REPLACE FUNCTION reporting.refresh_v88_tables() RETURNS TEXT LANGUAGE plpgsql AS $fn$
DECLARE
  v_days  INT    := COALESCE(NULLIF(hotel.setting('ops_forecast_days'), '')::INT, 90);
  v_excl  TEXT[] := COALESCE(string_to_array(NULLIF(hotel.setting('excluded_statuses'), ''), ','), ARRAY['CANCELLED', 'NO SHOW']);
  v_codes TEXT[] := COALESCE(string_to_array(replace(NULLIF(hotel.setting('extras_exclude_codes'), ''), ' ', ''), ','), ARRAY[]::TEXT[]);
  v_net   TEXT   := COALESCE(NULLIF(hotel.setting('net_rate_code_pattern'), ''), '%NET%');
  v_basis TEXT   := hotel.fin_basis();
  v_src   TEXT;
  v_col   TEXT;
  n1 INT; n2 INT; n3 INT;
BEGIN
  DELETE FROM reporting.rpt_ops_forecast;      -- DELETE, not TRUNCATE: open pages keep the old rows until commit
  DELETE FROM reporting.rpt_extras_monthly;
  DELETE FROM reporting.rpt_channel_value;
  SET LOCAL client_min_messages = warning;

  -- clean nights on the books (same rules as the 8.x tables)
  DROP TABLE IF EXISTS tmp88;
  CREATE TEMP TABLE tmp88 ON COMMIT DROP AS
  SELECT n.resort, n.stay_date, n.resv_name_id, COALESCE(n.rooms, 0) AS rooms, COALESCE(n.persons, 0) AS persons,
         COALESCE(n.room_revenue, 0) AS room_revenue, n.arrival_date, n.departure_date, n.rate_code, n.source_code,
         n.agent_id, n.block_id,
         CASE WHEN n.block_id IS NOT NULL THEN 'Groups' ELSE COALESCE(sc.category, 'Other') END AS channel
  FROM staging.opera_room_nights n
  JOIN hotel.v_today t ON t.resort = n.resort
  LEFT JOIN hotel.source_category_map sc ON sc.source_code = n.source_code
  WHERE n.stay_date >= (t.today - INTERVAL '13 months')::date AND n.stay_date < t.today + 190
    AND COALESCE(n.pseudo_yn, 'N') <> 'Y' AND COALESCE(n.room_category, '') NOT LIKE '-%'
    AND COALESCE(n.day_use_yn, 'N') <> 'Y' AND COALESCE(n.status, '') <> 'WAITLIST'
    AND n.cancelled_at IS NULL AND COALESCE(n.status, '') <> ALL (v_excl)
    AND (n.departure_date IS NULL OR n.stay_date < n.departure_date)
    AND (n.arrival_date IS NULL OR n.stay_date >= n.arrival_date);
  CREATE INDEX ON tmp88 (resort, stay_date);

  -- ---------- 1. Guest Forecast for Operations ----------
  INSERT INTO reporting.rpt_ops_forecast
  WITH days AS (
    SELECT t.resort, (t.today + g)::date AS d FROM hotel.v_today t CROSS JOIN generate_series(0, v_days - 1) g),
  ratio AS (   -- guests per occupied room over the last 90 nights: used where nothing is on the books yet
    SELECT resort, SUM(guest_nights) / NULLIF(SUM(rooms_occupied), 0) AS gpr
    FROM hotel.daily_actuals WHERE business_date >= CURRENT_DATE - 90 GROUP BY resort),
  otb AS (
    SELECT resort, stay_date, SUM(rooms) AS rooms, SUM(persons) AS guests,
           SUM(rooms) FILTER (WHERE stay_date = arrival_date) AS arr_rooms,
           SUM(persons) FILTER (WHERE stay_date = arrival_date) AS arr_guests
    FROM tmp88 GROUP BY resort, stay_date),
  dep AS (
    SELECT resort, departure_date AS d, SUM(rooms) AS dep_rooms, SUM(persons) AS dep_guests
    FROM tmp88 WHERE stay_date = departure_date - 1 GROUP BY resort, departure_date),
  b AS (
    SELECT d.resort, d.d, f.total_rooms, COALESCE(o.rooms, 0) AS rooms, COALESCE(o.guests, 0) AS guests,
           COALESCE(o.arr_rooms, 0) AS arr_rooms, COALESCE(o.arr_guests, 0) AS arr_guests,
           COALESCE(x.dep_rooms, 0) AS dep_rooms, COALESCE(x.dep_guests, 0) AS dep_guests,
           f.forecast_rooms, f.forecast_low, f.forecast_high,
           COALESCE(o.guests / NULLIF(o.rooms, 0), r.gpr, 2) AS gpr
    FROM days d
    LEFT JOIN otb o ON o.resort = d.resort AND o.stay_date = d.d
    LEFT JOIN dep x ON x.resort = d.resort AND x.d = d.d
    LEFT JOIN hotel.forecast_daily f ON f.resort = d.resort AND f.stay_date = d.d
    LEFT JOIN ratio r ON r.resort = d.resort)
  SELECT resort, d, total_rooms, rooms, guests, arr_rooms, arr_guests, dep_rooms, dep_guests,
         ROUND(GREATEST(COALESCE(forecast_rooms, rooms), rooms)), ROUND(GREATEST(COALESCE(forecast_low, rooms), rooms)),
         ROUND(GREATEST(COALESCE(forecast_high, rooms), rooms)), ROUND(gpr, 2),
         ROUND(GREATEST(COALESCE(forecast_rooms, rooms), rooms) * gpr),
         ROUND(GREATEST(COALESCE(forecast_low, rooms), rooms) * gpr),
         ROUND(GREATEST(COALESCE(forecast_high, rooms), rooms) * gpr),
         CASE WHEN forecast_rooms IS NULL THEN 'On the books only' ELSE 'Forecast' END, now()
  FROM b;
  GET DIAGNOSTICS n1 = ROW_COUNT;

  -- ---------- 2. Revenue from Extras (non-room revenue codes, amounts as OPERA's report adds them) ----------
  v_src := split_part(v_basis, ':', 1);
  v_col := split_part(v_basis, ':', 2);
  IF v_col NOT IN ('net_amount', 'gross_amount', 'trx_amount', 'posted_amount', 'debit_less_credit') THEN
    v_col := 'net_amount';
  END IF;
  EXECUTE format($q$
    INSERT INTO reporting.rpt_extras_monthly
    SELECT f.resort, date_trunc('month', f.business_date)::date, f.trx_code, MAX(c.description), SUM(f.%I), %L
    FROM staging.opera_fin_daily f
    JOIN hotel.v_today t ON t.resort = f.resort
    JOIN (SELECT DISTINCT ON (trx_code) trx_code, trx_type FROM hotel.v_trx_type ORDER BY trx_code) y ON y.trx_code = f.trx_code
    LEFT JOIN staging.opera_trx_codes c ON c.resort = f.resort AND c.trx_code = f.trx_code
    WHERE f.src = %L AND y.trx_type = 'REVENUE'
      AND COALESCE(TRIM(c.tc_group), '') <> '10'                 -- room charges are room revenue, not extras
      AND NOT (f.trx_code = ANY ($1))
      AND f.business_date >= (date_trunc('month', t.today) - INTERVAL '24 months')::date AND f.business_date < t.today
    GROUP BY f.resort, date_trunc('month', f.business_date), f.trx_code
    HAVING SUM(f.%I) <> 0$q$, v_col, v_basis, v_src, v_col) USING v_codes;
  GET DIAGNOSTICS n2 = ROW_COUNT;

  -- ---------- 3. Channel Value: gross room revenue and what is left after commission ----------
  -- Per reservation and stay month. Commission: confirmed lines entered by Accounting first (spread over the stay by
  -- revenue), else a verified commission rule (agent first, then rate code), else none for rate codes already net,
  -- else "not recorded" for travel-agent bookings (no agent = no commission). Nothing is guessed.
  DROP TABLE IF EXISTS tmp88r;
  CREATE TEMP TABLE tmp88r ON COMMIT DROP AS
  SELECT resort, resv_name_id, date_trunc('month', stay_date)::date AS month, MAX(channel) AS channel,
         MAX(source_code) AS source_code, MAX(agent_id) AS agent_id, MAX(rate_code) AS rate_code,
         MIN(arrival_date) AS arrival, SUM(rooms) AS nights, SUM(room_revenue) AS gross
  FROM tmp88 WHERE resv_name_id IS NOT NULL
  GROUP BY resort, resv_name_id, date_trunc('month', stay_date);

  INSERT INTO reporting.rpt_channel_value
  WITH tot AS (SELECT resort, resv_name_id, SUM(gross) AS g FROM tmp88r GROUP BY resort, resv_name_id),
  conf AS (SELECT resort, resv_name_id, SUM(commission) AS c FROM hotel.commission_statements
           WHERE status IN ('Confirmed', 'Paid') AND resv_name_id IS NOT NULL GROUP BY resort, resv_name_id),
  k AS (
    SELECT r.*, t.today,
           conf.c * r.gross / NULLIF(tot.g, 0) AS c_conf,
           COALESCE(
             (SELECT cr.percent FROM hotel.commission_rules cr
              WHERE cr.resort = r.resort AND cr.rule_type = 'agent' AND cr.rule_key = r.agent_id::TEXT
                AND cr.verified_by IS NOT NULL AND cr.ended_at IS NULL
                AND COALESCE(r.arrival, r.month) >= cr.valid_from AND (cr.valid_to IS NULL OR COALESCE(r.arrival, r.month) <= cr.valid_to)
              ORDER BY cr.valid_from DESC LIMIT 1),
             (SELECT cr.percent FROM hotel.commission_rules cr
              WHERE cr.resort = r.resort AND cr.rule_type = 'rate_code' AND cr.rule_key = r.rate_code
                AND cr.verified_by IS NOT NULL AND cr.ended_at IS NULL
                AND COALESCE(r.arrival, r.month) >= cr.valid_from AND (cr.valid_to IS NULL OR COALESCE(r.arrival, r.month) <= cr.valid_to)
              ORDER BY cr.valid_from DESC LIMIT 1)) AS pct,
           COALESCE(r.rate_code, '') ILIKE v_net AS is_net
    FROM tmp88r r
    JOIN hotel.v_today t ON t.resort = r.resort
    LEFT JOIN tot ON tot.resort = r.resort AND tot.resv_name_id = r.resv_name_id
    LEFT JOIN conf ON conf.resort = r.resort AND conf.resv_name_id = r.resv_name_id)
  SELECT k.resort, k.month, CASE WHEN k.month < date_trunc('month', k.today) THEN 'Stayed' ELSE 'On the books' END,
         k.channel, k.source_code, k.agent_id, a.account_name,
         SUM(k.nights), SUM(k.gross),
         ROUND(SUM(k.c_conf), 2),
         ROUND(SUM(CASE WHEN k.c_conf IS NULL AND NOT k.is_net AND k.pct IS NOT NULL THEN k.gross * k.pct / 100 END), 2),
         SUM(CASE WHEN k.c_conf IS NULL AND k.is_net THEN k.gross END),
         SUM(CASE WHEN k.c_conf IS NULL AND NOT k.is_net AND k.pct IS NULL AND k.agent_id IS NOT NULL
                  THEN k.gross END)
  FROM k
  LEFT JOIN staging.opera_accounts a ON a.name_id = k.agent_id
  GROUP BY k.resort, k.month, k.today, k.channel, k.source_code, k.agent_id, a.account_name;
  GET DIAGNOSTICS n3 = ROW_COUNT;

  RETURN format('v8.8 tables: guest forecast %s days, extras %s code-months (%s), channel value %s rows',
                n1, n2, v_basis, n3);
END $fn$;
