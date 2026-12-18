-- =====================================================================
-- 09b  LIVE MANAGER FLASH - built straight from OPERA data (no exported files needed)
-- Revenue lines: daily totals per transaction code (staging.opera_fin_daily, extract_finance.py).
-- Statistics lines: night-audit statistics, reservations, room repairs, bookings on the books.
-- Where OPERA's own exported report exists for a date, the flash shows that; otherwise the live
-- values. reporting.v_flash_live_check compares the two line by line (reconcile_flash.py).
-- Run by build_forecast.py after 09 and 09a (as opera_etl).
-- =====================================================================

CREATE TABLE IF NOT EXISTS staging.opera_trx_codes (
  resort TEXT, trx_code TEXT, description TEXT, tc_group TEXT, tc_subgroup TEXT, tc_transaction_type TEXT,
  ind_revenue_gp TEXT, ind_cash TEXT, ind_deposit_yn TEXT, adj_trx_code TEXT, trx_code_type TEXT, ind_billing TEXT,
  ind_ar TEXT, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_fin_daily (
  resort TEXT NOT NULL, src TEXT NOT NULL, business_date DATE NOT NULL, trx_code TEXT NOT NULL,
  net_amount NUMERIC, gross_amount NUMERIC, trx_amount NUMERIC, posted_amount NUMERIC, debit_less_credit NUMERIC,
  n BIGINT, loaded_at TIMESTAMP DEFAULT now(), PRIMARY KEY (resort, src, business_date, trx_code));
-- columns the statistics lines use (filled by extract_stat_daily.py; empty until loaded)
ALTER TABLE staging.opera_reservation_stat_daily
  ADD COLUMN IF NOT EXISTS vip_status TEXT, ADD COLUMN IF NOT EXISTS group_id NUMERIC,
  ADD COLUMN IF NOT EXISTS source_prof_id NUMERIC, ADD COLUMN IF NOT EXISTS day_use_rooms NUMERIC,
  ADD COLUMN IF NOT EXISTS dep_persons NUMERIC, ADD COLUMN IF NOT EXISTS no_show_persons NUMERIC,
  ADD COLUMN IF NOT EXISTS cancelled_reservations NUMERIC;

INSERT INTO hotel.forecast_settings (setting, value, note) VALUES
 ('flash_live_enabled', '1', 'Build the Manager Flash from OPERA tables (1) or only from exported report files (0)'),
 ('flash_fin_basis', 'auto', 'Which OPERA amount the revenue lines add up: auto = the one that matches OPERA''s report, or e.g. FT_BD:net_amount')
ON CONFLICT (setting) DO NOTHING;

DROP VIEW IF EXISTS hotel.v_fin_basis_match, hotel.v_trx_type, reporting.v_flash_live_check, reporting.v_flash_live_summary CASCADE;

-- How well each candidate amount matches OPERA's exported report (dates where both exist)
CREATE VIEW hotel.v_fin_basis_match AS
WITH c AS (
  SELECT src, business_date, trx_code, 'net_amount' AS col, net_amount AS amt FROM staging.opera_fin_daily
  UNION ALL SELECT src, business_date, trx_code, 'gross_amount', gross_amount FROM staging.opera_fin_daily
  UNION ALL SELECT src, business_date, trx_code, 'trx_amount', trx_amount FROM staging.opera_fin_daily
  UNION ALL SELECT src, business_date, trx_code, 'posted_amount', posted_amount FROM staging.opera_fin_daily
  UNION ALL SELECT src, business_date, trx_code, 'debit_less_credit', debit_less_credit FROM staging.opera_fin_daily),
x AS (SELECT business_date, trx_code, amount FROM hotel.flash_fin WHERE period = 'DAY' AND yr = 0 AND amount <> 0),
k AS (SELECT DISTINCT src, col FROM c WHERE amt IS NOT NULL)
SELECT k.src || ':' || k.col AS basis, COUNT(x.*) AS codes_compared,
       COUNT(*) FILTER (WHERE ABS(COALESCE(c.amt, 0) - x.amount) <= 0.01) AS exact,
       COUNT(*) FILTER (WHERE ABS(COALESCE(c.amt, 0) + x.amount) <= 0.01 AND x.amount <> 0) AS exact_opposite_sign,
       ROUND(100.0 * COUNT(*) FILTER (WHERE ABS(COALESCE(c.amt, 0) - x.amount) <= 0.01) / NULLIF(COUNT(x.*), 0), 1) AS pct_exact
FROM k CROSS JOIN x
LEFT JOIN c ON c.src = k.src AND c.col = k.col AND c.business_date = x.business_date AND c.trx_code = x.trx_code
GROUP BY k.src, k.col;

CREATE OR REPLACE FUNCTION hotel.fin_basis() RETURNS TEXT LANGUAGE plpgsql STABLE AS $fn$
DECLARE v TEXT := COALESCE(hotel.setting('flash_fin_basis'), 'auto'); b TEXT;
BEGIN
  IF v <> 'auto' THEN RETURN v; END IF;
  SELECT basis INTO b FROM hotel.v_fin_basis_match WHERE codes_compared > 0 ORDER BY exact DESC, basis LIMIT 1;
  RETURN COALESCE(b, 'FT_BD:net_amount');
END $fn$;

-- Revenue / payment / non-revenue type per code: as OPERA's report printed it, else from the code table
CREATE VIEW hotel.v_trx_type AS
SELECT t.trx_code, t.description,
       COALESCE(x.trx_type,
         CASE WHEN upper(COALESCE(t.tc_transaction_type, '')) IN ('P', 'PAYMENT') THEN 'PAYMENT'
              WHEN upper(COALESCE(t.tc_transaction_type, '')) IN ('N', 'NON_REVENUE', 'W') THEN 'NON_REVENUE'
              WHEN t.trx_code ~ '^9' THEN 'PAYMENT'
              ELSE 'REVENUE' END) AS trx_type,
       t.tc_transaction_type
FROM staging.opera_trx_codes t
LEFT JOIN (SELECT DISTINCT ON (trx_code) trx_code, trx_type FROM hotel.flash_fin ORDER BY trx_code, business_date DESC) x
  ON x.trx_code = t.trx_code;

-- OPERA's own nightly Manager Report figures (extract_rep_manager.py, read-only; DBA script 03g)
CREATE TABLE IF NOT EXISTS staging.opera_rep_manager (
  resort TEXT NOT NULL, business_date DATE NOT NULL, col TEXT NOT NULL, value NUMERIC, room_classes INT,
  loaded_at TIMESTAMP DEFAULT now(), PRIMARY KEY (resort, business_date, col));
CREATE TABLE IF NOT EXISTS staging.opera_rep_manager_setup (
  resort TEXT NOT NULL, item_name TEXT NOT NULL, rep_column TEXT, format_type TEXT, active_yn TEXT,
  udf_item_yn TEXT, loaded_at TIMESTAMP DEFAULT now(), PRIMARY KEY (resort, item_name));
-- Flash line -> OPERA REP_MANAGER column. kind: sum = a nightly count (month / year to date are sums);
-- day = a figure for that night only (OPERA prints no MTD / YTD); pct_of_phys = rooms, shown as % of the hotel.
-- Lines not listed here and not built another way are taken from REP_MANAGER_SETUP automatically.
CREATE TABLE IF NOT EXISTS hotel.flash_rep_map (code TEXT PRIMARY KEY, rep_column TEXT NOT NULL, kind TEXT NOT NULL);
INSERT INTO hotel.flash_rep_map (code, rep_column, kind) VALUES
 ('OOO_ROOMS', 'OOO_ROOMS', 'sum'), ('OOS_ROOMS', 'OS_ROOMS', 'sum'),
 ('ADULTS_IN_HOUSE', 'ADULTS_IN_HOUSE', 'sum'), ('CHILDREN_IN_HOUSE', 'CHILDREN_IN_HOUSE', 'sum'),
 ('GUEST_IN_HOUSE', 'GUEST_IN_HOUSE', 'sum'), ('COMP_ADULTS', 'COMP_ADULTS', 'sum'), ('HOUSE_USE_ADULTS', 'HOUSE_USE_ADULTS', 'sum'),
 ('FIT_GUESTS_TODAY', 'FIT_GUESTS_TODAY', 'sum'), ('VIP_GUESTS', 'VIP_GUEST', 'sum'), ('GROUP_ROOMS_TODAY', 'GROUP_ROOMS_TODAY', 'sum'),
 ('EXT_STAY_ROOMS', 'EXT_STAY_ROOM', 'sum'), ('EXT_STAY_PERSONS', 'EXT_STAY_PRS', 'sum'), ('BIRTHDAYS', 'BIRTHDAYS', 'sum'),
 ('LATE_CANCEL_RES', 'LATE_CANCEL_RESERVATION', 'sum'), ('RESERVATIONS', 'RESERVATION', 'sum'),
 ('CANCELLATIONS_MADE_TODAY', 'CANCELLATIONS_MADE_TODAY', 'sum'), ('ROOM_NGTS_RESERVED_TODAY', 'ROOM_NIGHTS_RESERVED_TODAY', 'sum'),
 ('TURNAWAYS', 'TURNAWAY', 'sum'), ('BEDS_OCC', 'OCC_BEDS', 'sum'), ('BEDS_PHYS', 'PHYSICAL_BEDS', 'sum'),
 ('BEDS_AVL', 'BEDS_AVL_TODAY', 'sum'), ('BEDS_OOO', 'OOO_BEDS', 'sum'), ('BEDS_OS', 'OS_BEDS', 'sum'),
 ('CLEAN_ROOMS', 'CLEAN_ROOM', 'day'), ('DIRTY_ROOMS_TODAY', 'DIRTY_ROOMS_TODAY', 'day'),
 ('ARRIVAL_ROOMS_TOMORROW', 'TOMORROW_ARRIVAL_ROOM', 'day'), ('ARRIVAL_PERSONS_TOMORROW', 'TOMORROW_ARRIVAL_PRS', 'day'),
 ('DEPARTURE_ROOMS_TOMORROW', 'TOMORROW_DEPARTURE_ROOM', 'day'), ('DEPARTURE_PERSONS_TOMORROW', 'TOMORROW_DEPARTURE_PRS', 'day'),
 ('OCC_PERC_TOMORROW', 'OCC_TOMMORROW', 'pct_of_phys')
ON CONFLICT (code) DO NOTHING;
DELETE FROM hotel.flash_rep_map WHERE code = 'BEDS_AVAILABLE';     -- now one of the bed formulas below
UPDATE hotel.forecast_settings SET value = 'auto' WHERE setting = 'beds_occ_formula' AND value NOT IN ('A7', 'G7');
INSERT INTO hotel.forecast_settings (setting, value, note)
VALUES ('beds_occ_formula', 'auto', '% beds occupied: auto = the formula that matches OPERA''s imported report (then saved here)')
ON CONFLICT (setting) DO NOTHING;

-- % beds occupied: the ways OPERA could count it (persons / beds); the one matching OPERA's report is kept
DROP FUNCTION IF EXISTS hotel.beds_pct(TEXT, NUMERIC, NUMERIC, NUMERIC, NUMERIC, NUMERIC, NUMERIC, NUMERIC, NUMERIC);
CREATE OR REPLACE FUNCTION hotel.beds_pct(f TEXT, adults NUMERIC, guests NUMERIC, occ_beds NUMERIC, phys NUMERIC,
                                          avl NUMERIC, ooo NUMERIC, os NUMERIC, room_beds NUMERIC, occ_room_beds NUMERIC)
RETURNS NUMERIC LANGUAGE sql IMMUTABLE AS $f$
  SELECT 100.0 * (CASE left(f, 1) WHEN 'A' THEN adults WHEN 'G' THEN guests WHEN 'O' THEN occ_beds END)
         / NULLIF(CASE right(f, 1) WHEN '1' THEN phys WHEN '2' THEN avl WHEN '3' THEN phys - COALESCE(ooo, 0)
                                   WHEN '4' THEN phys - COALESCE(ooo, 0) - COALESCE(os, 0) WHEN '5' THEN room_beds
                                   WHEN '6' THEN occ_beds              -- 6 = OPERA's occupied beds
                                   WHEN '7' THEN occ_room_beds END, 0) -- 7 = beds of the rooms occupied (room setup)
$f$;

-- Build the live flash for a range of business dates (DAY / MTD / YTD, this year and last year)
CREATE OR REPLACE FUNCTION hotel.build_live_flash(p_from DATE, p_to DATE) RETURNS TEXT LANGUAGE plpgsql SET jit = off AS $fn$
DECLARE
  v_basis TEXT := hotel.fin_basis();
  v_src TEXT; v_col TEXT; v_last DATE; v_resort TEXT; v_min DATE; n_m INT; n_f INT; v_beds TEXT; v_beds_sure BOOLEAN;
BEGIN
  IF COALESCE(hotel.setting('flash_live_enabled'), '1') <> '1' THEN RETURN 'live flash switched off'; END IF;
  PERFORM pg_advisory_xact_lock(hashtext('hotel.build_live_flash'));   -- one build at a time (scheduled + by hand)
  SELECT MAX(business_date), MAX(resort) INTO v_last, v_resort FROM hotel.daily_actuals;
  p_to := LEAST(p_to, v_last);
  IF p_to IS NULL OR p_from > p_to THEN RETURN 'live flash: nothing to build'; END IF;
  v_src := split_part(v_basis, ':', 1);
  v_col := split_part(v_basis, ':', 2);
  IF v_col NOT IN ('net_amount', 'gross_amount', 'trx_amount', 'posted_amount', 'debit_less_credit') THEN v_col := 'net_amount'; END IF;

  -- windows: for every date, the DAY / month-to-date / calendar year-to-date ranges, this year and last
  DROP TABLE IF EXISTS tmp_w, tmp_s;
  CREATE TEMP TABLE tmp_w AS
  SELECT d::date AS d, y.yr, p.period,
         CASE p.period WHEN 'DAY' THEN (d - make_interval(years => y.yr))::date
                       WHEN 'MTD' THEN date_trunc('month', d - make_interval(years => y.yr))::date
                       ELSE date_trunc('year', d - make_interval(years => y.yr))::date END AS dfrom,
         (d - make_interval(years => y.yr))::date AS dto
  FROM generate_series(p_from, p_to, INTERVAL '1 day') d
  CROSS JOIN (VALUES (0), (1)) y(yr) CROSS JOIN (VALUES ('DAY'), ('MTD'), ('YTD')) p(period);
  SELECT MIN(dfrom) INTO v_min FROM tmp_w;

  -- daily statistics (summable lines), one row per date and line
  CREATE TEMP TABLE tmp_s AS
  WITH s AS (
    SELECT s.*, COALESCE(s.nights, 0) AS nn, COALESCE(s.adults, 0) AS ad, COALESCE(s.children, 0) AS ch,
           COALESCE(s.complimentary_yn, 'N') = 'Y' AS comp,
           COALESCE(s.house_use_yn, 'N') = 'Y' AND COALESCE(s.complimentary_yn, 'N') <> 'Y' AS hu,
           s.allotment_header_id IS NOT NULL AS blk
    FROM staging.opera_reservation_stat_daily s
    WHERE s.resort = v_resort AND s.business_date >= v_min AND s.business_date < p_to + 1),
  a AS (
    SELECT business_date::date AS bd,
      SUM(nn) AS occ, SUM(nn) FILTER (WHERE comp) AS comp_r, SUM(nn) FILTER (WHERE hu) AS hu_r,
      SUM(COALESCE(day_use_rooms, 0)) AS dayuse,
      SUM(ad) FILTER (WHERE nn > 0) AS adults, SUM(ch) FILTER (WHERE nn > 0) AS children,
      SUM(ad) FILTER (WHERE nn > 0 AND comp) AS comp_ad, SUM(ad) FILTER (WHERE nn > 0 AND hu) AS hu_ad,
      SUM(ad + ch) FILTER (WHERE nn > 0 AND NOT blk) AS fit_p, SUM(ad + ch) FILTER (WHERE nn > 0 AND blk) AS blk_p,
      SUM(ad + ch) FILTER (WHERE nn > 0 AND COALESCE(vip_status, '') <> '') AS vip_p,
      SUM(nn) FILTER (WHERE NOT blk) AS fit_r, SUM(nn) FILTER (WHERE blk) AS blk_r,
      SUM(nn) FILTER (WHERE group_id IS NOT NULL) AS grp_r, SUM(nn) FILTER (WHERE agent_id IS NOT NULL) AS agt_r,
      SUM(nn) FILTER (WHERE company_id IS NOT NULL) AS cmp_r, SUM(nn) FILTER (WHERE source_prof_id IS NOT NULL) AS src_r,
      COUNT(DISTINCT allotment_header_id) FILTER (WHERE nn > 0) AS blocks,
      SUM(COALESCE(arr_rooms, 0)) AS arr_r, SUM(COALESCE(arr_persons, 0)) AS arr_p,
      SUM(COALESCE(arr_rooms, 0)) FILTER (WHERE walkin_yn = 'Y') AS wi_r, SUM(COALESCE(arr_persons, 0)) FILTER (WHERE walkin_yn = 'Y') AS wi_p,
      SUM(COALESCE(dep_rooms, 0)) AS dep_r, SUM(COALESCE(dep_persons, 0)) AS dep_p,
      SUM(COALESCE(dep_rooms, 0)) FILTER (WHERE trunc_end_date < original_end_date) AS early_r,
      SUM(COALESCE(dep_persons, 0)) FILTER (WHERE trunc_end_date < original_end_date) AS early_p,
      SUM(COALESCE(dep_rooms, 0)) FILTER (WHERE trunc_end_date > original_end_date) AS ext_r,
      SUM(COALESCE(dep_persons, 0)) FILTER (WHERE trunc_end_date > original_end_date) AS ext_p,
      SUM(COALESCE(dep_rooms, 0)) FILTER (WHERE NOT blk) AS fdep_r, SUM(COALESCE(dep_persons, 0)) FILTER (WHERE NOT blk) AS fdep_p,
      SUM(COALESCE(no_show_rooms, 0)) AS ns_r, SUM(COALESCE(no_show_persons, 0)) AS ns_p,
      SUM(COALESCE(cancelled_reservations, 0)) AS canc,
      SUM(COALESCE(room_revenue, 0)) AS rr, SUM(COALESCE(food_revenue, 0)) AS fb, SUM(COALESCE(other_revenue, 0)) AS oth,
      SUM(COALESCE(room_revenue, 0)) FILTER (WHERE NOT blk) AS fit_rr, SUM(COALESCE(room_revenue, 0)) FILTER (WHERE blk) AS blk_rr,
      SUM(COALESCE(room_revenue, 0) + COALESCE(food_revenue, 0) + COALESCE(other_revenue, 0)) FILTER (WHERE NOT blk) AS fit_tr,
      SUM(COALESCE(room_revenue, 0) + COALESCE(food_revenue, 0) + COALESCE(other_revenue, 0)) FILTER (WHERE blk) AS blk_tr
    FROM s GROUP BY 1)
  SELECT a.bd, x.code, COALESCE(x.v, 0) AS amount
  FROM a CROSS JOIN LATERAL (VALUES
    ('OCC_ROOMS', a.occ), ('COMP_ROOMS', a.comp_r), ('HOUSE_USE_ROOMS', a.hu_r),
    ('OCC_MINUS_COMP_HU', a.occ - COALESCE(a.comp_r, 0) - COALESCE(a.hu_r, 0)), ('OCC_MINUS_HU', a.occ - COALESCE(a.hu_r, 0)),
    ('OCC_MINUS_COMP', a.occ - COALESCE(a.comp_r, 0)), ('DAYUSE_ROOMS', a.dayuse),
    ('ADULTS_IN_HOUSE', a.adults), ('CHILDREN_IN_HOUSE', a.children), ('GUEST_IN_HOUSE', COALESCE(a.adults, 0) + COALESCE(a.children, 0)),
    ('COMP_ADULTS', a.comp_ad), ('HOUSE_USE_ADULTS', a.hu_ad), ('FIT_GUESTS_TODAY', a.fit_p), ('GROUP_PERSONS', a.blk_p),
    ('VIP_GUESTS', a.vip_p), ('FIT_ROOMS_TODAY', a.fit_r), ('GROUP_ROOMS', a.blk_r), ('GROUP_ROOMS_TODAY', a.grp_r),
    ('AGENT_ROOMS_TODAY', a.agt_r), ('COMPANY_ROOMS_TODAY', a.cmp_r), ('SOURCE_ROOMS_TODAY', a.src_r), ('NO_OF_GROUPS', a.blocks),
    ('ARRIVAL_ROOMS', a.arr_r), ('ARRIVAL_PERSONS', a.arr_p), ('DEF_ARRIVALS_TODAY', a.arr_r), ('TNT_ARRIVALS_TODAY', 0),
    ('WALKIN_ROOMS', a.wi_r), ('WALKIN_PERSONS', a.wi_p), ('EXT_STAY_ROOMS', a.ext_r), ('EXT_STAY_PERSONS', a.ext_p),
    ('DEPARTURE_ROOMS', a.dep_r), ('DEPARTURE_PERSONS', a.dep_p), ('EARLY_DEP_ROOMS', a.early_r), ('EARLY_DEP_PERSONS', a.early_p),
    ('FIT_DEPARTURE_ROOMS', a.fdep_r), ('FIT_DEPARTURE_PERSONS', a.fdep_p), ('NOSHOW_ROOMS', a.ns_r), ('NOSHOW_PERSONS', a.ns_p),
    ('CANCEL_RESERVATION', a.canc), ('ROOM_REVENUE', a.rr), ('FOOD_BEV_REVENUE', a.fb), ('OTHER_REVENUE', a.oth),
    ('FIT_ROOM_REVENUE', a.fit_rr), ('GROUP_ROOM_REVENUE', a.blk_rr), ('FIT_REVENUE_TODAY', a.fit_tr), ('GROUP_REVENUE', a.blk_tr)
  ) x(code, v);

  -- every calendar day counts the full hotel (also days with no statistics)
  INSERT INTO tmp_s
  SELECT d::date, 'PHYSICAL_ROOMS', (SELECT total_rooms FROM administration.property_settings WHERE resort = v_resort)
  FROM generate_series(v_min, p_to, INTERVAL '1 day') d;
  -- beds in the hotel per day (for % beds occupied)
  INSERT INTO tmp_s
  SELECT d::date, 'BEDS_AVAILABLE', b.beds
  FROM generate_series(v_min, p_to, INTERVAL '1 day') d,
       (SELECT SUM(COALESCE(NULLIF(no_of_beds, 0), 2)) AS beds FROM staging.opera_rooms
        WHERE COALESCE(pseudo_yn, 'N') <> 'Y' AND COALESCE(meetingroom_yn, 'N') <> 'Y') b
  WHERE b.beds IS NOT NULL;
  -- beds of the rooms occupied each night (OPERA room setup x the room each reservation stayed in)
  IF EXISTS (SELECT 1 FROM information_schema.columns
             WHERE table_schema = 'staging' AND table_name = 'opera_reservation_stat_daily' AND column_name = 'room') THEN
    EXECUTE $q$
      INSERT INTO tmp_s
      SELECT o.bd, 'BEDS_IN_OCC_ROOMS', SUM(r.no_of_beds)
      FROM (SELECT DISTINCT business_date::date AS bd, room FROM staging.opera_reservation_stat_daily
            WHERE resort = $1 AND business_date >= $2 AND business_date < $3 + 1 AND COALESCE(nights, 0) > 0
              AND room IS NOT NULL) o
      JOIN staging.opera_rooms r ON r.room = o.room
      GROUP BY o.bd HAVING SUM(r.no_of_beds) > 0$q$ USING v_resort, v_min, p_to;
  END IF;
  INSERT INTO tmp_s SELECT night, 'OOO_ROOMS', out_of_order_rooms FROM reporting.v_ooo_daily WHERE night BETWEEN v_min AND p_to;
  INSERT INTO tmp_s SELECT night, 'OOS_ROOMS', out_of_service_rooms FROM reporting.v_ooo_daily WHERE night BETWEEN v_min AND p_to;
  IF to_regclass('staging.opera_reservations') IS NOT NULL THEN
    INSERT INTO tmp_s SELECT booked_at::date, 'RESERVATIONS', COUNT(*) FROM staging.opera_reservations
    WHERE booked_at >= v_min AND booked_at < p_to + 1 GROUP BY 1;
    INSERT INTO tmp_s SELECT cancelled_at::date, 'CANCELLATIONS_MADE_TODAY', COUNT(*) FROM staging.opera_reservations
    WHERE cancelled_at >= v_min AND cancelled_at < p_to + 1 GROUP BY 1;
  END IF;
  INSERT INTO tmp_s SELECT booked_at::date, 'ROOM_NGTS_RESERVED_TODAY', SUM(rooms) FROM staging.opera_room_nights
  WHERE booked_at >= v_min AND booked_at < p_to + 1 AND COALESCE(day_use_yn, 'N') <> 'Y'
    AND (departure_date IS NULL OR stay_date < departure_date) AND NOT (COALESCE(pseudo_yn, 'N') = 'Y' OR room_category LIKE '-%')
  GROUP BY 1;

  -- OPERA's own nightly Manager Report figures replace the rebuilt ones wherever OPERA has them
  DROP TABLE IF EXISTS tmp_map;
  CREATE TEMP TABLE tmp_map (code TEXT, rep_column TEXT, kind TEXT);
  IF to_regclass('staging.opera_rep_manager') IS NOT NULL THEN
    INSERT INTO tmp_map SELECT code, upper(rep_column), kind FROM hotel.flash_rep_map;
    INSERT INTO tmp_map                                  -- other lines: as OPERA's own setup says
    SELECT DISTINCT ON (l.key) l.key, upper(su.rep_column),
           CASE WHEN su.format_type = 'I' THEN 'sum' ELSE 'day' END
    FROM hotel.flash_layout l
    JOIN staging.opera_rep_manager_setup su ON su.resort = v_resort AND upper(su.item_name) = l.key AND su.rep_column IS NOT NULL
    WHERE l.source = 'MGR'
      AND l.key NOT IN (SELECT code FROM tmp_map) AND l.key NOT IN (SELECT DISTINCT code FROM tmp_s)
      AND l.key !~ '^(OCC_PERC|ADR_|AVG_|ROOMREV_|MAX_REVENUE)'
      AND l.key NOT IN ('TOTAL_REVENUE', 'PAYMENT', 'TOTAL_REVENUE_GUEST', 'AVAIL_ROOMS', 'AVAIL_ROOMS_MINUS_OOO', 'TODAY_DEMAND',
                        'PHYSICAL_ROOMS_MINUS_OOO', 'BEDS_OCC_PERC', 'PHYSICAL_ROOMS')
      AND EXISTS (SELECT 1 FROM staging.opera_rep_manager r WHERE r.resort = v_resort AND r.col = upper(su.rep_column));
    DELETE FROM tmp_s s USING tmp_map m
    WHERE m.kind = 'sum' AND s.code = m.code
      AND EXISTS (SELECT 1 FROM staging.opera_rep_manager r
                  WHERE r.resort = v_resort AND r.business_date = s.bd AND r.col = m.rep_column);
    INSERT INTO tmp_s
    SELECT r.business_date, m.code, r.value
    FROM tmp_map m JOIN staging.opera_rep_manager r ON r.resort = v_resort AND r.col = m.rep_column
    WHERE m.kind = 'sum' AND r.business_date BETWEEN v_min AND p_to;
  END IF;

  -- summable lines
  DELETE FROM hotel.flash_mgr_live WHERE business_date BETWEEN p_from AND p_to;
  INSERT INTO hotel.flash_mgr_live (business_date, code, period, yr, amount)
  SELECT w.d, s.code, w.period, w.yr, SUM(s.amount)
  FROM tmp_w w JOIN tmp_s s ON s.bd BETWEEN w.dfrom AND w.dto
  GROUP BY w.d, s.code, w.period, w.yr;

  -- revenue lines: totals per transaction code
  DELETE FROM hotel.flash_fin_live WHERE business_date BETWEEN p_from AND p_to;
  EXECUTE format($q$
    INSERT INTO hotel.flash_fin_live (business_date, trx_code, description, trx_type, period, yr, amount)
    SELECT w.d, f.trx_code, MAX(t.description), COALESCE(MAX(t.trx_type), 'REVENUE'), w.period, w.yr, ROUND(SUM(f.%I), 2)
    FROM tmp_w w
    JOIN staging.opera_fin_daily f ON f.src = %L AND f.resort = %L AND f.business_date BETWEEN w.dfrom AND w.dto
    LEFT JOIN hotel.v_trx_type t ON t.trx_code = f.trx_code
    GROUP BY w.d, f.trx_code, w.period, w.yr
    HAVING SUM(f.%I) IS NOT NULL$q$, v_col, v_src, v_resort, v_col);
  GET DIAGNOSTICS n_f = ROW_COUNT;

  -- % beds occupied: use the saved formula, or find the one that matches OPERA's imported report
  v_beds := COALESCE(hotel.setting('beds_occ_formula'), 'auto');
  IF v_beds = 'auto' THEN
    SELECT f, n_ok = n_all INTO v_beds, v_beds_sure FROM (
      SELECT c.f, COUNT(*) FILTER (WHERE ABS(c.v - m.amount) <= 0.01) AS n_ok, COUNT(*) AS n_all,
             SUM(ABS(c.v - m.amount)) AS miss
      FROM (SELECT business_date, period, yr,
                   MAX(amount) FILTER (WHERE code = 'ADULTS_IN_HOUSE') AS ad, MAX(amount) FILTER (WHERE code = 'GUEST_IN_HOUSE') AS g,
                   MAX(amount) FILTER (WHERE code = 'BEDS_OCC') AS ob, MAX(amount) FILTER (WHERE code = 'BEDS_PHYS') AS ph,
                   MAX(amount) FILTER (WHERE code = 'BEDS_AVL') AS av, MAX(amount) FILTER (WHERE code = 'BEDS_OOO') AS oo,
                   MAX(amount) FILTER (WHERE code = 'BEDS_OS') AS os, MAX(amount) FILTER (WHERE code = 'BEDS_AVAILABLE') AS rb,
                   MAX(amount) FILTER (WHERE code = 'BEDS_IN_OCC_ROOMS') AS orb
            FROM hotel.flash_mgr_live WHERE business_date BETWEEN p_from AND p_to GROUP BY 1, 2, 3) q
      CROSS JOIN unnest(ARRAY['A7','G7','A6','G6','A1','A2','A3','A4','A5','G1','G2','G3','G4','G5','O1','O2','O3','O4','O5']) AS c0(f)
      CROSS JOIN LATERAL (SELECT c0.f, hotel.beds_pct(c0.f, q.ad, q.g, q.ob, q.ph, q.av, q.oo, q.os, q.rb, q.orb) AS v) c
      JOIN hotel.flash_mgr m ON m.business_date = q.business_date AND m.period = q.period AND m.yr = q.yr
                             AND m.code = 'BEDS_OCC_PERC' AND m.amount IS NOT NULL
      WHERE c.v IS NOT NULL
      GROUP BY c.f ORDER BY n_ok DESC, miss LIMIT 1) best;
    IF v_beds_sure THEN
      UPDATE hotel.forecast_settings SET value = v_beds WHERE setting = 'beds_occ_formula';
    ELSE
      v_beds := NULL;          -- no formula matches OPERA's report yet: leave % beds blank (only confirmed figures)
    END IF;
  END IF;

  -- calculated lines (percentages, rates, totals) from the sums above
  INSERT INTO hotel.flash_mgr_live (business_date, code, period, yr, amount)
  SELECT p.business_date, x.code, p.period, p.yr, ROUND(x.v::NUMERIC, 9)
  FROM (SELECT business_date, period, yr,
               MAX(amount) FILTER (WHERE code = 'OCC_ROOMS') AS occ, MAX(amount) FILTER (WHERE code = 'PHYSICAL_ROOMS') AS phys,
               COALESCE(MAX(amount) FILTER (WHERE code = 'OOO_ROOMS'), 0) AS ooo,
               COALESCE(MAX(amount) FILTER (WHERE code = 'COMP_ROOMS'), 0) AS comp,
               COALESCE(MAX(amount) FILTER (WHERE code = 'HOUSE_USE_ROOMS'), 0) AS hu,
               MAX(amount) FILTER (WHERE code = 'ROOM_REVENUE') AS rr, MAX(amount) FILTER (WHERE code = 'GUEST_IN_HOUSE') AS guests,
               MAX(amount) FILTER (WHERE code = 'BEDS_AVAILABLE') AS beds, MAX(amount) FILTER (WHERE code = 'BEDS_OCC') AS beds_occ,
               MAX(amount) FILTER (WHERE code = 'ADULTS_IN_HOUSE') AS adults,
               MAX(amount) FILTER (WHERE code = 'BEDS_PHYS') AS b_phys, MAX(amount) FILTER (WHERE code = 'BEDS_AVL') AS b_avl,
               MAX(amount) FILTER (WHERE code = 'BEDS_OOO') AS b_ooo, MAX(amount) FILTER (WHERE code = 'BEDS_OS') AS b_os,
               MAX(amount) FILTER (WHERE code = 'BEDS_IN_OCC_ROOMS') AS b_occr,
               MAX(amount) FILTER (WHERE code = 'TURNAWAYS') AS turnaways,
               MAX(amount) FILTER (WHERE code = 'GROUP_ROOMS') AS blk_r, MAX(amount) FILTER (WHERE code = 'GROUP_PERSONS') AS blk_p,
               MAX(amount) FILTER (WHERE code = 'GROUP_REVENUE') AS blk_tr, MAX(amount) FILTER (WHERE code = 'GROUP_ROOM_REVENUE') AS blk_rr
        FROM hotel.flash_mgr_live WHERE business_date BETWEEN p_from AND p_to GROUP BY 1, 2, 3) p
  LEFT JOIN (SELECT business_date, period, yr, SUM(amount) FILTER (WHERE trx_type = 'REVENUE') AS rev,
                    -SUM(amount) FILTER (WHERE trx_type = 'PAYMENT') AS pay
             FROM hotel.flash_fin_live WHERE business_date BETWEEN p_from AND p_to GROUP BY 1, 2, 3) f
    ON f.business_date = p.business_date AND f.period = p.period AND f.yr = p.yr
  CROSS JOIN LATERAL (VALUES
    ('PHYSICAL_ROOMS_MINUS_OOO', p.phys - p.ooo), ('AVAIL_ROOMS', p.phys - p.occ), ('AVAIL_ROOMS_MINUS_OOO', p.phys - p.occ - p.ooo),
    ('OCC_PERC', 100.0 * p.occ / NULLIF(p.phys, 0)), ('OCC_PERC_WO_CH', 100.0 * (p.occ - p.comp - p.hu) / NULLIF(p.phys, 0)),
    ('OCC_PERC_WO_C', 100.0 * (p.occ - p.comp) / NULLIF(p.phys, 0)), ('OCC_PERC_WO_H', 100.0 * (p.occ - p.hu) / NULLIF(p.phys, 0)),
    ('OCC_PERC_WO_O', 100.0 * p.occ / NULLIF(p.phys - p.ooo, 0)),
    ('OCC_PERC_WO_CHO', 100.0 * (p.occ - p.comp - p.hu) / NULLIF(p.phys - p.ooo, 0)),
    ('OCC_PERC_WO_CO', 100.0 * (p.occ - p.comp) / NULLIF(p.phys - p.ooo, 0)),
    ('OCC_PERC_WO_HO', 100.0 * (p.occ - p.hu) / NULLIF(p.phys - p.ooo, 0)),
    ('ADR_ROOM', p.rr / NULLIF(p.occ, 0)), ('ADR_ROOM_WO_C', p.rr / NULLIF(p.occ - p.comp, 0)),
    ('ADR_ROOM_WO_H', p.rr / NULLIF(p.occ - p.hu, 0)), ('ADR_ROOM_WO_CH', p.rr / NULLIF(p.occ - p.comp - p.hu, 0)),
    ('AVG_PERSONS_RATE', p.rr / NULLIF(p.guests, 0)), ('AVG_PERSONS_GROUP', p.blk_p / NULLIF(p.blk_r, 0)),
    ('AVG_REV_GROUP', p.blk_tr / NULLIF(p.blk_r, 0)), ('AVG_ROOM_REV_GROUP', p.blk_rr / NULLIF(p.blk_r, 0)),
    ('TOTAL_REVENUE', f.rev), ('PAYMENT', f.pay), ('TOTAL_REVENUE_GUEST', f.rev / NULLIF(p.guests, 0)),
    ('ROOMREV_AVL_ROOMS', p.rr / NULLIF(p.phys, 0)), ('ROOMREV_AVL_ROOMS_MINUS_OOO', p.rr / NULLIF(p.phys - p.ooo, 0)),
    ('BEDS_OCC_PERC', hotel.beds_pct(v_beds, p.adults, p.guests, p.beds_occ, p.b_phys, p.b_avl, p.b_ooo, p.b_os, p.beds, p.b_occr)),
    ('MAX_REVENUE_ALL_ROOMS', 0), ('MAX_REVENUE_OCC_ROOMS', 0),
    ('TODAY_DEMAND', p.occ + p.turnaways)          -- rooms occupied + turnaways (checked 25 / 26 Nov 2026)
  ) x(code, v)
  WHERE x.v IS NOT NULL;

  -- tomorrow lines (only for the latest closed night: they come from bookings as they stand now)
  IF p_to = v_last THEN
    INSERT INTO hotel.flash_mgr_live (business_date, code, period, yr, amount)
    SELECT v_last, x.code, 'DAY', 0, x.v FROM (
      SELECT SUM(rooms) FILTER (WHERE stay_date = v_last + 1 AND arrival_date = v_last + 1) AS arr_r,
             SUM(persons) FILTER (WHERE stay_date = v_last + 1 AND arrival_date = v_last + 1) AS arr_p,
             SUM(rooms) FILTER (WHERE stay_date = v_last AND departure_date = v_last + 1) AS dep_r,
             SUM(persons) FILTER (WHERE stay_date = v_last AND departure_date = v_last + 1) AS dep_p,
             SUM(rooms) FILTER (WHERE stay_date = v_last + 1) AS occ1,
             SUM(rooms) FILTER (WHERE stay_date BETWEEN v_last + 1 AND v_last + 7) AS occ7
      FROM hotel.v_room_nights
      WHERE stay_date BETWEEN v_last AND v_last + 7 AND cancelled_at IS NULL
        AND COALESCE(status, '') NOT IN ('CANCELLED', 'NO SHOW', 'WAITLIST')) t
    CROSS JOIN LATERAL (VALUES ('ARRIVAL_ROOMS_TOMORROW', t.arr_r), ('ARRIVAL_PERSONS_TOMORROW', t.arr_p),
      ('DEPARTURE_ROOMS_TOMORROW', t.dep_r), ('DEPARTURE_PERSONS_TOMORROW', t.dep_p),
      ('OCC_PERC_TOMORROW', 100.0 * t.occ1 / NULLIF((SELECT total_rooms FROM hotel.daily_actuals WHERE business_date = v_last), 0)),
      ('OCC_PERC_WEEK', 100.0 * t.occ7 / NULLIF(7 * (SELECT total_rooms FROM hotel.daily_actuals WHERE business_date = v_last), 0))
    ) x(code, v)
    WHERE x.v IS NOT NULL
    ON CONFLICT (business_date, code, period, yr) DO UPDATE SET amount = EXCLUDED.amount;
  END IF;

  -- clean / dirty rooms: OPERA's room status as loaded right after night audit (latest night only)
  IF p_to = v_last THEN
    INSERT INTO hotel.flash_mgr_live (business_date, code, period, yr, amount)
    SELECT v_last, x.code, 'DAY', 0, x.v
    FROM (SELECT COUNT(*) FILTER (WHERE room_status IN ('CL', 'IP')) AS cl, COUNT(*) FILTER (WHERE room_status = 'DI') AS di
          FROM staging.opera_rooms WHERE COALESCE(pseudo_yn, 'N') <> 'Y' AND COALESCE(meetingroom_yn, 'N') <> 'Y'
          HAVING COUNT(*) > 0) r
    CROSS JOIN LATERAL (VALUES ('CLEAN_ROOMS', r.cl), ('DIRTY_ROOMS_TODAY', r.di)) x(code, v)
    ON CONFLICT (business_date, code, period, yr) DO UPDATE SET amount = EXCLUDED.amount;
  END IF;

  INSERT INTO hotel.flash_mgr_live (business_date, code, period, yr, amount)
  SELECT w.d, m.code, 'DAY', w.yr,
         CASE WHEN m.kind = 'pct_of_phys' AND r.value > 100 THEN ROUND(100.0 * r.value / NULLIF(ph.value, 0), 9) ELSE r.value END
  FROM tmp_w w
  JOIN tmp_map m ON m.kind IN ('day', 'pct_of_phys')
  JOIN staging.opera_rep_manager r ON r.resort = v_resort AND r.col = m.rep_column AND r.business_date = w.dto
  LEFT JOIN staging.opera_rep_manager ph ON ph.resort = v_resort AND ph.col = 'PHYSICAL_ROOM' AND ph.business_date = w.dto
  WHERE w.period = 'DAY'
  ON CONFLICT (business_date, code, period, yr) DO UPDATE SET amount = EXCLUDED.amount;

  SELECT COUNT(*) INTO n_m FROM hotel.flash_mgr_live WHERE business_date BETWEEN p_from AND p_to;
  RETURN format('live flash %s to %s: %s statistics values, %s revenue values (revenue basis %s)', p_from, p_to, n_m, n_f, v_basis);
END $fn$;

-- Live vs OPERA's exported report, line by line, for dates where both exist
CREATE VIEW reporting.v_flash_live_check AS
SELECT x.business_date, l.line_order, COALESCE(l.label, x.description) AS line, x.code, x.period,
       CASE x.yr WHEN 0 THEN 'This year' ELSE 'Last year' END AS year, x.amount AS opera_report, v.amount AS live,
       ROUND(COALESCE(v.amount, 0) - x.amount, 2) AS difference,
       CASE WHEN x.amount IS NULL AND v.amount IS NULL THEN 'Match'      -- OPERA prints nothing there either
            WHEN v.amount IS NULL THEN 'No live source yet'
            WHEN ABS(v.amount - x.amount) <= GREATEST(0.01, ABS(x.amount) * 0.00001) THEN 'Match' ELSE 'Differs' END AS result
FROM hotel.flash_mgr x
LEFT JOIN hotel.flash_mgr_live v ON v.business_date = x.business_date AND v.code = x.code AND v.period = x.period AND v.yr = x.yr
LEFT JOIN hotel.flash_layout l ON l.source = 'MGR' AND l.key = x.code
WHERE EXISTS (SELECT 1 FROM hotel.flash_mgr_live z WHERE z.business_date = x.business_date)
UNION ALL
SELECT x.business_date, 900, 'Code ' || x.trx_code || ' ' || COALESCE(x.description, ''), x.trx_code, x.period,
       CASE x.yr WHEN 0 THEN 'This year' ELSE 'Last year' END, x.amount, v.amount, ROUND(COALESCE(v.amount, 0) - x.amount, 2),
       CASE WHEN ABS(COALESCE(v.amount, 0) - x.amount) <= 0.01 THEN 'Match' ELSE 'Differs' END
FROM hotel.flash_fin x
LEFT JOIN hotel.flash_fin_live v ON v.business_date = x.business_date AND v.trx_code = x.trx_code AND v.period = x.period AND v.yr = x.yr
WHERE EXISTS (SELECT 1 FROM hotel.flash_fin_live z WHERE z.business_date = x.business_date)
  AND (x.amount <> 0 OR COALESCE(v.amount, 0) <> 0);

-- One row per flash line: does live match OPERA's report on every period?
CREATE VIEW reporting.v_flash_live_summary AS
SELECT business_date, line_order, line, code,
       COUNT(*) FILTER (WHERE result = 'Match') AS matching, COUNT(*) AS compared,
       CASE WHEN COUNT(*) FILTER (WHERE result = 'No live source yet') = COUNT(*) THEN 'No live source yet'
            WHEN COUNT(*) FILTER (WHERE result = 'Match') = COUNT(*) THEN 'Match'
            ELSE 'Differs' END AS result,
       MAX(ABS(difference)) AS largest_difference
FROM reporting.v_flash_live_check
GROUP BY business_date, line_order, line, code;

GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO metabase_user;
