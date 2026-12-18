-- =====================================================================
-- 10  DISCREPANCIES - items to review, with a resolve log
-- Run by build_forecast.py after 06-09 (as opera_etl).
--
-- Checks are recalculated every refresh from OPERA data already in the warehouse.
-- Marking an item resolved (dashboard form or Control Panel) writes ONE row to
-- reporting.discrepancy_review - the only table the dashboard can write to. Nothing is ever
-- written to OPERA.
-- Thresholds: reporting.discrepancy_settings (change with UPDATE; next refresh applies them).
-- =====================================================================

CREATE TABLE IF NOT EXISTS reporting.discrepancy_settings (setting TEXT PRIMARY KEY, value NUMERIC NOT NULL, meaning TEXT);
INSERT INTO reporting.discrepancy_settings VALUES
 ('lookback_days',        60,   'How many days back the checks look'),
 ('adjustment_threshold', 1000, 'Flag a single adjustment code (Adj ...) above this amount in a day ($)'),
 ('refund_threshold',     5000, 'Flag refunds / paid-outs above this amount in a day ($)'),
 ('comp_hu_min_rooms',    15,   'Flag comp + house-use rooms at or above this many rooms AND double the 4-week average'),
 ('rate_swing_pct',       30,   'Flag average rate per paid room more than this % away from the 4-week median'),
 ('zero_rate_min_rooms',  1,    'Flag paid (not comp / house use) room nights posted with $0 room revenue, at or above this many'),
 ('revenue_tolerance',    1,    'Allowed $ difference between OPERA and the warehouse before flagging'),
 ('etl_stale_hours',      30,   'Flag when the nightly load has not succeeded for this many hours')
ON CONFLICT (setting) DO NOTHING;

CREATE OR REPLACE FUNCTION reporting.dsetting(p TEXT) RETURNS NUMERIC LANGUAGE sql STABLE AS
$$ SELECT value FROM reporting.discrepancy_settings WHERE setting = p $$;

-- Resolve log: one row per item reviewed (latest decision wins)
CREATE TABLE IF NOT EXISTS reporting.discrepancy_review (
  issue_key   TEXT PRIMARY KEY,
  status      TEXT NOT NULL DEFAULT 'Resolved',     -- Resolved | Explained - no action | Open
  note        TEXT,
  resolved_by TEXT,
  resolved_at TIMESTAMP NOT NULL DEFAULT now());
-- The dashboard's Resolve form writes here (and only here)
GRANT SELECT, INSERT, UPDATE ON reporting.discrepancy_review TO metabase_user;

DROP VIEW IF EXISTS reporting.v_discrepancies, reporting.v_discrepancy_summary, hotel.v_discrepancy_checks CASCADE;

CREATE VIEW hotel.v_discrepancy_checks AS
WITH lim AS (SELECT MAX(business_date) AS last_d, MAX(business_date) - reporting.dsetting('lookback_days')::INT AS first_d
             FROM hotel.daily_actuals),
fl AS (SELECT MIN(business_date) AS first_flash FROM hotel.flash_mgr)

-- 1. Night audit missing: a business date with no statistics at all
SELECT 'NA_MISSING|' || d::date AS issue_key, 'Night auditor' AS check_name, d::date AS business_date, 'High' AS severity,
       'No night-audit statistics for ' || to_char(d, 'Dy DD Mon YYYY') AS title,
       'OPERA has no reservation statistics for this date: night audit may have failed or not been closed. '
       || 'Check OPERA, then reload the date from the Control Panel (Catch up dates).' AS detail,
       NULL::NUMERIC AS amount, 'Night auditor / IT' AS owner
FROM lim, generate_series(lim.first_d, lim.last_d, INTERVAL '1 day') d
WHERE NOT EXISTS (SELECT 1 FROM hotel.daily_actuals a WHERE a.business_date = d::date)

UNION ALL -- 2a. Warehouse vs OPERA Manager Report: rooms occupied
SELECT 'MGR_ROOMS|' || a.business_date, 'OPERA vs warehouse', a.business_date, 'High',
       'Rooms occupied differ from the OPERA Manager Report',
       'Manager Report ' || m.amount::INT || ' rooms, statistics ' || a.rooms_occupied::INT
       || '. Usually a late correction after night audit: reload the date (Catch up dates).',
       a.rooms_occupied - m.amount, 'IT / Night auditor'
FROM hotel.daily_actuals a JOIN hotel.flash_mgr m ON m.business_date = a.business_date
 AND m.code = 'OCC_ROOMS' AND m.period = 'DAY' AND m.yr = 0, lim
WHERE a.business_date >= lim.first_d AND a.rooms_occupied <> m.amount

UNION ALL -- 2b. Warehouse vs OPERA Manager Report: room revenue
SELECT 'MGR_REV|' || a.business_date, 'OPERA vs warehouse', a.business_date, 'High',
       'Room revenue differs from the OPERA Manager Report',
       'Manager Report ' || to_char(m.amount, 'FM999,999,990.00') || ', statistics ' || to_char(a.room_revenue, 'FM999,999,990.00')
       || '. Check postings or adjustments made after night audit, then reload the date.',
       a.room_revenue - m.amount, 'Accountant'
FROM hotel.daily_actuals a JOIN hotel.flash_mgr m ON m.business_date = a.business_date
 AND m.code = 'ROOM_REVENUE' AND m.period = 'DAY' AND m.yr = 0, lim
WHERE a.business_date >= lim.first_d AND ABS(a.room_revenue - m.amount) > reporting.dsetting('revenue_tolerance')

UNION ALL -- 3. Flash revenue lines do not add up to OPERA Total Revenue
SELECT 'FLASH_RECON|' || c.business_date, 'Manager Flash', c.business_date, 'High',
       'Flash revenue lines do not add up to OPERA Total Revenue',
       'Difference day ' || to_char(COALESCE(c.day_difference, 0), 'FM999,999,990.00') || ', MTD ' || to_char(COALESCE(c.mtd_difference, 0), 'FM999,999,990.00')
       || ', YTD ' || to_char(COALESCE(c.ytd_difference, 0), 'FM999,999,990.00') || '. Open the report Flash Revenue Check by Code (Finance) for this date: it lists the codes that cause it.',
       c.day_difference, 'Accountant'
FROM reporting.v_flash_check c, lim
WHERE c.business_date >= lim.first_d
  AND (ABS(COALESCE(c.day_difference, 0)) > 0.01 OR ABS(COALESCE(c.mtd_difference, 0)) > 0.01 OR ABS(COALESCE(c.ytd_difference, 0)) > 0.01)

UNION ALL -- 4. Revenue code with a balance that is not on a flash line (once per code per month)
SELECT * FROM (SELECT DISTINCT ON (to_char(u.business_date, 'YYYY-MM'), u.trx_code)
       'FLASH_CODE|' || to_char(u.business_date, 'YYYY-MM') || '|' || u.trx_code, 'Manager Flash', u.business_date, 'Low',
       'Revenue code ' || u.trx_code || ' (' || COALESCE(u.description, '?') || ') is not on a flash line',
       'Shown under "Other revenue (codes not mapped)". Assign it: INSERT INTO hotel.flash_revenue_map VALUES ('''
       || u.trx_code || ''', ''<flash line>'');',
       u.mtd_amount, 'Accountant'
FROM reporting.v_flash_unmapped u, lim
WHERE u.business_date >= lim.first_d AND COALESCE(u.mtd_amount, 0) <> 0
ORDER BY to_char(u.business_date, 'YYYY-MM'), u.trx_code, u.business_date DESC) q4

UNION ALL -- 5. Manager Flash not received for a date (only after the first flash was loaded)
SELECT 'FLASH_MISSING|' || a.business_date, 'Manager Flash', a.business_date, 'Medium',
       'No Manager Flash received for ' || to_char(a.business_date, 'Dy DD Mon YYYY'),
       'The scheduled OPERA export did not arrive. Run the Manager Report and Financial Department Codes for this date in '
       || 'OPERA and save both XML files to C:\OperaAnalytics\imports\flash.',
       NULL, 'Night auditor'
FROM hotel.daily_actuals a, lim, fl
WHERE fl.first_flash IS NOT NULL AND a.business_date > fl.first_flash AND a.business_date >= lim.first_d
  AND NOT EXISTS (SELECT 1 FROM hotel.flash_mgr m WHERE m.business_date = a.business_date)
  AND NOT EXISTS (SELECT 1 FROM hotel.flash_mgr_live m WHERE m.business_date = a.business_date)

UNION ALL -- 6. Large adjustment on a revenue code in one day
SELECT 'ADJ|' || f.business_date || '|' || f.trx_code, 'Adjustments', f.business_date,
       CASE WHEN ABS(f.amount) >= 5 * reporting.dsetting('adjustment_threshold') THEN 'High' ELSE 'Medium' END,
       'Large adjustment: ' || f.trx_code || ' ' || COALESCE(f.description, ''),
       'Adjustment of ' || to_char(f.amount, 'FM999,999,990.00') || ' posted in one day. Confirm it is approved and documented.',
       f.amount, 'Accountant'
FROM hotel.flash_fin f, lim
WHERE f.period = 'DAY' AND f.yr = 0 AND f.trx_type = 'REVENUE' AND f.business_date >= lim.first_d
  AND (f.description ILIKE 'adj%' OR f.description ILIKE '% adj%')
  AND ABS(f.amount) >= reporting.dsetting('adjustment_threshold')

UNION ALL -- 7. Refunds and paid-outs above threshold in a day
SELECT 'REFUND|' || r.business_date, 'Refunds & paid-outs', r.business_date, 'Medium',
       'Refunds / paid-outs of ' || to_char(r.amount, 'FM999,999,990.00') || ' in one day',
       'Codes 7000-7050 (deposit refunds, guest refunds, paid outs, cash advances). Confirm each against approvals.',
       r.amount, 'Accountant'
FROM hotel.v_flash_fin_lines r, lim
WHERE r.flash_line = 'Refunds & paid-outs (not revenue)' AND r.period = 'DAY' AND r.yr = 0
  AND r.business_date >= lim.first_d AND ABS(r.amount) >= reporting.dsetting('refund_threshold')

UNION ALL -- 8. Complimentary + house-use rooms spike
SELECT 'COMP_HU|' || x.business_date, 'Comp & house use', x.business_date, 'Medium',
       'Comp and house-use rooms unusually high: ' || x.chu::INT || ' rooms',
       'About ' || ROUND(x.avg28)::INT || ' a night over the previous 4 weeks. Confirm approvals for complimentary and house-use rooms.',
       x.chu, 'Rooms Division / CFO'
FROM (SELECT a.business_date, a.comp_rooms + a.hu_rooms AS chu,
             AVG(a.comp_rooms + a.hu_rooms) OVER (ORDER BY a.business_date ROWS BETWEEN 28 PRECEDING AND 1 PRECEDING) AS avg28
      FROM hotel.daily_actuals a) x, lim
WHERE x.business_date >= lim.first_d AND x.chu >= reporting.dsetting('comp_hu_min_rooms') AND x.chu > 2 * COALESCE(x.avg28, 0)

UNION ALL -- 9. Paid room nights with no room revenue (rate / routing / package check)
SELECT 'ZERO_RATE|' || z.business_date, 'Rates', z.business_date,
       CASE WHEN z.n >= 10 THEN 'Medium' ELSE 'Low' END,
       z.n::INT || ' paid room night(s) with $0 room revenue',
       'Rooms not marked complimentary or house use, but no room revenue posted. Check rate codes, packages and routing '
       || '(reservations: ' || z.ids || ').',
       z.n, 'Front office / Accountant'
FROM (SELECT s.business_date::date AS business_date, SUM(s.nights) AS n,
             string_agg(DISTINCT s.resv_name_id::TEXT, ', ') AS ids
      FROM staging.opera_reservation_stat_daily s, lim
      WHERE s.business_date >= lim.first_d AND COALESCE(s.nights, 0) > 0
        AND COALESCE(s.complimentary_yn, 'N') <> 'Y' AND COALESCE(s.house_use_yn, 'N') <> 'Y'
        AND COALESCE(s.room_revenue, 0) = 0
      GROUP BY 1) z
WHERE z.n >= reporting.dsetting('zero_rate_min_rooms')

UNION ALL -- 10. Average rate swing vs the last 4 weeks
SELECT 'RATE_SWING|' || x.business_date, 'Rates', x.business_date, 'Low',
       'Average rate per paid room ' || to_char(x.adr, 'FM999,990.00') || ' vs usual ' || to_char(x.med, 'FM999,990.00'),
       'More than ' || reporting.dsetting('rate_swing_pct')::INT || '% away from the 4-week median. Check for missing or duplicate room charges.',
       (x.adr - x.med)::NUMERIC, 'Accountant'
FROM (SELECT a.business_date, a.room_revenue / NULLIF(a.paid_rooms, 0) AS adr, a.paid_rooms,
             (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY b.room_revenue / NULLIF(b.paid_rooms, 0))
              FROM hotel.daily_actuals b
              WHERE b.business_date BETWEEN a.business_date - 28 AND a.business_date - 1 AND b.paid_rooms > 0) AS med
      FROM hotel.daily_actuals a, lim WHERE a.business_date >= lim.first_d) x
WHERE x.paid_rooms >= 20 AND x.med > 0 AND ABS(x.adr - x.med) / x.med * 100 > reporting.dsetting('rate_swing_pct')

UNION ALL -- 11. Negative room or total revenue for a day
SELECT 'NEG_REV|' || a.business_date, 'Rates', a.business_date, 'High',
       'Negative revenue for the day', 'Room revenue ' || to_char(a.room_revenue, 'FM999,999,990.00') || ', total '
       || to_char(a.total_revenue, 'FM999,999,990.00') || '. Check large reversals or adjustments.',
       a.total_revenue, 'Accountant'
FROM hotel.daily_actuals a, lim
WHERE a.business_date >= lim.first_d AND (a.room_revenue < 0 OR a.total_revenue < 0)

UNION ALL -- 12. Nightly load has not succeeded recently
SELECT 'ETL_STALE|' || to_char(now(), 'YYYY-MM-DD'), 'Data refresh', CURRENT_DATE, 'High',
       'Nightly data load has not succeeded since ' || COALESCE(to_char(MAX(r.finished_at), 'DD Mon HH24:MI'), 'never'),
       'Open the Control Panel and press "Full daily load"; check the log for the error.', NULL, 'IT'
FROM audit.etl_runs r
WHERE r.job_name LIKE 'extract_reservation_stat_daily%' AND r.status = 'success'
HAVING COALESCE(MAX(r.finished_at), 'epoch') < now() - make_interval(hours => reporting.dsetting('etl_stale_hours')::INT)

UNION ALL -- 13. A load failed (last 3 days) and has not succeeded since (fixed failures clear themselves)
SELECT 'ETL_FAIL|' || r.run_id, 'Data refresh', r.started_at::date, 'Medium',
       'Data load failed: ' || r.job_name, LEFT(COALESCE(r.message, 'no message'), 300), NULL, 'IT'
FROM audit.etl_runs r
WHERE r.status = 'failed' AND r.started_at > now() - INTERVAL '3 days'
  AND NOT EXISTS (SELECT 1 FROM audit.etl_runs s
                  WHERE s.job_name = r.job_name AND s.status = 'success' AND s.started_at > r.started_at)

UNION ALL -- 15. Out-of-order count differs from the Manager Report (also confirms the date rule)
SELECT 'MGR_OOO|' || m.business_date, 'OPERA vs warehouse', m.business_date, 'Medium',
       'Out-of-order rooms differ from the OPERA Manager Report',
       'Manager Report ' || m.amount::INT || ', room repairs ' || COALESCE(o.out_of_order_rooms, 0)
       || '. If this happens every day by about the same number, change hotel.forecast_settings ooo_end_inclusive.',
       COALESCE(o.out_of_order_rooms, 0) - m.amount, 'IT'
FROM hotel.flash_mgr m
LEFT JOIN reporting.v_ooo_daily o ON o.night = m.business_date, lim
WHERE m.code = 'OOO_ROOMS' AND m.period = 'DAY' AND m.yr = 0 AND m.business_date >= lim.first_d
  AND EXISTS (SELECT 1 FROM staging.opera_room_repairs)
  AND COALESCE(o.out_of_order_rooms, 0) <> m.amount

UNION ALL -- 16. Room out of order for a long time
SELECT 'LONG_OOO|' || o.room || '|' || o.since, 'Rooms', CURRENT_DATE, 'Low',
       'Room ' || o.room || ' (' || COALESCE(o.room_type, '?') || ') ' || lower(o.status) || ' for ' || o.days_so_far || ' days',
       'Since ' || to_char(o.since, 'DD Mon YYYY') || COALESCE(', reason ' || o.reason_code, '')
       || '. Confirm the repair plan; each night out of order is a room that cannot be sold.',
       o.days_so_far, 'Rooms Division / Engineering'
FROM reporting.v_ooo_now o
WHERE o.days_so_far > 30

UNION ALL -- 17. Room type sold beyond its available rooms
SELECT 'OVERSOLD|' || n.stay_date || '|' || n.room_type, 'Rooms', n.stay_date, 'Medium',
       n.room_type || ' oversold on ' || to_char(n.stay_date, 'Dy DD Mon') || ' by ' || ABS(n.rooms_left) || ' room(s)',
       n.sold || ' booked for ' || n.available || ' available rooms (' || n.out_of_order
       || ' out of order). Plan upgrades or move bookings.', n.rooms_left, 'Reservations / Front office'
FROM reporting.v_room_type_nights n
WHERE n.rooms_left < 0 AND n.stay_date < (SELECT MIN(today) FROM hotel.v_today) + 14

UNION ALL -- 18. Live Manager Flash differs from OPERA's exported report (dates where both exist)
SELECT 'FLASH_LIVE|' || s.business_date, 'Manager Flash', s.business_date, 'Medium',
       COUNT(*) || ' flash line(s) built live differ from OPERA''s report',
       'Lines: ' || string_agg(s.line, ', ' ORDER BY s.line_order) || '. Run "Check live flash" in the Control Panel '
       || '(reconcile_flash.py) and send the file to support.', COUNT(*), 'IT'
FROM reporting.v_flash_live_summary s, lim
WHERE s.result = 'Differs' AND s.business_date >= lim.first_d
GROUP BY s.business_date

UNION ALL -- 14. Booking source code not in the category mapping
SELECT 'SRC_CODE|' || m.source_code, 'Booking sources', MAX(m.business_date), 'Low',
       'Booking source code ' || m.source_code || ' is not in the category mapping',
       SUM(m.paid_rooms)::INT || ' paid room nights in the period show as "' || MAX(m.cfo_source)
       || '". Add the code to hotel.source_category_map.', SUM(m.room_revenue), 'Revenue / Reservations'
FROM hotel.daily_mix m, lim
WHERE m.business_date >= lim.first_d AND m.cfo_source LIKE 'Other (%' AND m.source_code NOT IN ('?')
GROUP BY m.source_code HAVING SUM(m.paid_rooms) > 0;

-- Checks are calculated once per refresh into this table (fast for the dashboard)
CREATE TABLE IF NOT EXISTS reporting.discrepancy_items (
  issue_key TEXT PRIMARY KEY, check_name TEXT, business_date DATE, severity TEXT, title TEXT, detail TEXT,
  amount NUMERIC, owner TEXT, first_seen TIMESTAMP DEFAULT now(), checked_at TIMESTAMP DEFAULT now());

CREATE OR REPLACE FUNCTION reporting.refresh_discrepancies() RETURNS INT LANGUAGE plpgsql SET jit = off AS $fn$
DECLARE n INT;
BEGIN
  CREATE TEMP TABLE IF NOT EXISTS tmp_disc ON COMMIT DROP AS SELECT * FROM hotel.v_discrepancy_checks WITH NO DATA;
  TRUNCATE tmp_disc;
  INSERT INTO tmp_disc SELECT DISTINCT ON (issue_key) * FROM hotel.v_discrepancy_checks ORDER BY issue_key;
  DELETE FROM reporting.discrepancy_items i WHERE NOT EXISTS (SELECT 1 FROM tmp_disc t WHERE t.issue_key = i.issue_key);
  INSERT INTO reporting.discrepancy_items (issue_key, check_name, business_date, severity, title, detail, amount, owner)
  SELECT issue_key, check_name, business_date, severity, title, detail, ROUND(amount::NUMERIC, 2), owner FROM tmp_disc
  ON CONFLICT (issue_key) DO UPDATE SET check_name = EXCLUDED.check_name, business_date = EXCLUDED.business_date,
    severity = EXCLUDED.severity, title = EXCLUDED.title, detail = EXCLUDED.detail, amount = EXCLUDED.amount,
    owner = EXCLUDED.owner, checked_at = now();
  SELECT COUNT(*) INTO n FROM reporting.discrepancy_items;
  RETURN n;
END $fn$;

-- Items with their review status (dashboard, Control Panel, PDF)
CREATE VIEW reporting.v_discrepancies AS
SELECT c.issue_key, c.check_name, c.business_date, c.severity, c.title, c.detail, c.amount, c.owner, c.first_seen, c.checked_at,
       COALESCE(r.status, 'Open') AS status, r.note, r.resolved_by, r.resolved_at,
       CASE c.severity WHEN 'High' THEN 1 WHEN 'Medium' THEN 2 ELSE 3 END AS severity_order,
       CURRENT_DATE - c.business_date AS days_old
FROM reporting.discrepancy_items c
LEFT JOIN reporting.discrepancy_review r ON r.issue_key = c.issue_key;

CREATE VIEW reporting.v_discrepancy_summary AS
SELECT check_name, severity, severity_order,
       COUNT(*) FILTER (WHERE status = 'Open') AS open_items,
       COUNT(*) FILTER (WHERE status <> 'Open') AS reviewed_items
FROM reporting.v_discrepancies GROUP BY 1, 2, 3;

SELECT reporting.refresh_discrepancies();
GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO metabase_user;
GRANT SELECT, INSERT, UPDATE ON reporting.discrepancy_review TO metabase_user;
