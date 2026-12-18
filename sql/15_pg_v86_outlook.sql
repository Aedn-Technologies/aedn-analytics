-- OPERA Analytics Business Outlook (fiscal-year projection, momentum, leakage, trends, marketing signals) and
-- Daily Pickup. Everything is pre-computed by reporting.refresh_v86_tables() after each warehouse refresh, so the
-- report pages and PDFs only read small tables (seconds). Sources: hotel.daily_actuals (night-audit actuals),
-- hotel.forecast_daily (on the books, forecast and range, same time last year), hotel.budget_monthly,
-- reporting.rpt_monthly_mix, staging.opera_room_nights (booking and cancellation times), staging.opera_reservations.

CREATE TABLE IF NOT EXISTS reporting.rpt_pickup_daily (
  resort TEXT, booking_day DATE, stay_month DATE, rooms_booked NUMERIC, rooms_cancelled NUMERIC,
  revenue_booked NUMERIC, revenue_cancelled NUMERIC);
CREATE TABLE IF NOT EXISTS reporting.rpt_outlook_fy (
  resort TEXT, fy_label TEXT, fy_start DATE, fy_end DATE, today DATE,
  actual_room_revenue NUMERIC, actual_total_revenue NUMERIC, stly_room_revenue NUMERIC,
  rest_on_books NUMERIC, rest_mid NUMERIC, rest_low NUMERIC, rest_high NUMERIC,
  projected_room_revenue NUMERIC, projected_low NUMERIC, projected_high NUMERIC,
  total_to_room_ratio NUMERIC, projected_total_revenue NUMERIC,
  ly_room_revenue NUMERIC, ly_total_revenue NUMERIC, budget_room_revenue NUMERIC, budget_total_revenue NUMERIC,
  forecast_horizon_days INT, built_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS reporting.rpt_outlook_trend (
  resort TEXT, month DATE, kind TEXT, room_revenue NUMERIC, total_revenue NUMERIC, ly_room_revenue NUMERIC,
  budget_room_revenue NUMERIC, occupancy_pct NUMERIC, adr NUMERIC);
CREATE TABLE IF NOT EXISTS reporting.rpt_outlook_metrics (
  resort TEXT, sort INT, area TEXT, metric TEXT, this_period NUMERIC, compare_period NUMERIC, change_pct NUMERIC,
  unit TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS reporting.rpt_outlook_signals (
  resort TEXT, rank INT, area TEXT, item TEXT, direction TEXT, signal TEXT, change_pct NUMERIC, size NUMERIC,
  size_unit TEXT, see_report TEXT);

INSERT INTO hotel.forecast_settings (setting, value, note) VALUES
  ('signal_min_nights', '300', 'Business Outlook: a market needs at least this many paid room nights last year to be flagged'),
  ('signal_min_change_pct', '10', 'Business Outlook: smallest change (%) that raises a market signal'),
  ('card_fee_percent', '', 'Payments by Method: card fee % for the estimate (empty = not shown)')
ON CONFLICT (setting) DO NOTHING;

CREATE OR REPLACE FUNCTION reporting.refresh_v86_tables() RETURNS TEXT LANGUAGE plpgsql AS $fn$
DECLARE
  r RECORD; n_sig INT := 0;
  v_min NUMERIC := COALESCE(NULLIF(hotel.setting('signal_min_nights'), '')::NUMERIC, 300);
  v_chg NUMERIC := COALESCE(NULLIF(hotel.setting('signal_min_change_pct'), '')::NUMERIC, 10);
BEGIN
  -- DELETE, not TRUNCATE: open pages keep reading the previous rows until this run commits
  DELETE FROM reporting.rpt_pickup_daily;
  DELETE FROM reporting.rpt_outlook_fy;
  DELETE FROM reporting.rpt_outlook_trend;
  DELETE FROM reporting.rpt_outlook_metrics;
  DELETE FROM reporting.rpt_outlook_signals;

  -- ---------- clean booked nights (same rules as hotel.v_room_nights, without its window function) ----------
  SET LOCAL client_min_messages = warning;
  DROP TABLE IF EXISTS tmp_nights;
  CREATE TEMP TABLE tmp_nights ON COMMIT DROP AS
  SELECT n.resort, n.stay_date, n.rooms, n.room_revenue, n.booked_at, n.cancelled_at, n.arrival_date, n.departure_date,
         n.status, n.block_id,
         CASE WHEN n.block_id IS NOT NULL THEN 'Groups' ELSE COALESCE(sc.category, 'Other') END AS category
  FROM staging.opera_room_nights n
  LEFT JOIN hotel.source_category_map sc ON sc.source_code = n.source_code
  WHERE COALESCE(n.pseudo_yn, 'N') <> 'Y' AND COALESCE(n.room_category, '') NOT LIKE '-%'
    AND COALESCE(n.day_use_yn, 'N') <> 'Y' AND COALESCE(n.status, '') <> 'WAITLIST'
    AND (n.departure_date IS NULL OR n.stay_date < n.departure_date)
    AND (n.arrival_date IS NULL OR n.stay_date >= n.arrival_date);

  -- ---------- daily pickup: rooms and revenue booked / cancelled per booking day and stay month ----------
  INSERT INTO reporting.rpt_pickup_daily
  SELECT x.resort, x.d, x.m, SUM(x.b_rooms), SUM(x.c_rooms), SUM(x.b_rev), SUM(x.c_rev)
  FROM (
    SELECT resort, booked_at::date AS d, date_trunc('month', stay_date)::date AS m,
           COALESCE(rooms, 1) AS b_rooms, 0 AS c_rooms, COALESCE(room_revenue, 0) AS b_rev, 0 AS c_rev
    FROM tmp_nights WHERE booked_at >= now() - INTERVAL '120 days' AND booked_at < now()
    UNION ALL
    SELECT resort, cancelled_at::date, date_trunc('month', stay_date)::date,
           0, COALESCE(rooms, 1), 0, COALESCE(room_revenue, 0)
    FROM tmp_nights WHERE cancelled_at >= now() - INTERVAL '120 days' AND cancelled_at < now()) x
  GROUP BY 1, 2, 3;

  FOR r IN SELECT t.resort, t.today, hotel.fy_start(t.today) AS fs FROM hotel.v_today t LOOP
    -- ---------- fiscal-year projection ----------
    WITH a AS (
      SELECT SUM(room_revenue) FILTER (WHERE business_date >= r.fs AND business_date < r.today) AS act_rr,
             SUM(total_revenue) FILTER (WHERE business_date >= r.fs AND business_date < r.today) AS act_tr,
             SUM(room_revenue) FILTER (WHERE business_date >= (r.fs - INTERVAL '1 year')::date
                                         AND business_date < (r.today - INTERVAL '1 year')::date) AS stly_rr,
             SUM(room_revenue) FILTER (WHERE business_date >= (r.fs - INTERVAL '1 year')::date AND business_date < r.fs) AS ly_rr,
             SUM(total_revenue) FILTER (WHERE business_date >= (r.fs - INTERVAL '1 year')::date AND business_date < r.fs) AS ly_tr,
             SUM(total_revenue) FILTER (WHERE business_date >= r.today - 365) /
               NULLIF(SUM(room_revenue) FILTER (WHERE business_date >= r.today - 365), 0) AS ratio
      FROM hotel.daily_actuals WHERE resort = r.resort),
    pace AS (   -- beyond the forecast horizon: last year's actual x current pace (on the books vs same time last year)
      SELECT LEAST(1.3, GREATEST(0.7, COALESCE(SUM(otb_revenue) / NULLIF(SUM(stly_otb_revenue), 0), 1))) AS k
      FROM hotel.forecast_daily
      WHERE resort = r.resort AND forecast_rooms IS NULL AND stay_date < (r.fs + INTERVAL '1 year')::date),
    f AS (
      SELECT SUM(otb_revenue) AS otb,
             SUM(COALESCE(forecast_revenue, GREATEST(COALESCE(otb_revenue, 0), COALESCE(ly_actual_revenue, 0) * p.k))) AS mid,
             SUM(COALESCE(forecast_low * forecast_adr, otb_revenue, 0)) AS low,
             SUM(COALESCE(forecast_high * forecast_adr,
                          GREATEST(COALESCE(otb_revenue, 0), COALESCE(ly_actual_revenue, 0) * p.k * 1.1))) AS high,
             MAX(CASE WHEN forecast_rooms IS NOT NULL THEN lead END) AS horizon
      FROM hotel.forecast_daily CROSS JOIN pace p
      WHERE resort = r.resort AND stay_date >= r.today AND stay_date < (r.fs + INTERVAL '1 year')::date),
    b AS (
      SELECT SUM(budget_room_revenue) AS brr, SUM(budget_total_revenue) AS btr FROM hotel.budget_monthly
      WHERE resort = r.resort AND month >= r.fs AND month < (r.fs + INTERVAL '1 year')::date)
    INSERT INTO reporting.rpt_outlook_fy
    SELECT r.resort, hotel.fy_label(r.today), r.fs, (r.fs + INTERVAL '1 year')::date - 1, r.today,
           a.act_rr, a.act_tr, a.stly_rr, f.otb, f.mid, f.low, f.high,
           COALESCE(a.act_rr, 0) + COALESCE(f.mid, 0), COALESCE(a.act_rr, 0) + COALESCE(f.low, 0),
           COALESCE(a.act_rr, 0) + COALESCE(f.high, 0),
           ROUND(a.ratio, 4), COALESCE(a.act_tr, 0) + COALESCE(f.mid, 0) * COALESCE(a.ratio, 1),
           a.ly_rr, a.ly_tr, b.brr, b.btr, f.horizon, now()
    FROM a, f, b;

    -- ---------- monthly trend: 24 months back to the end of the fiscal year ----------
    INSERT INTO reporting.rpt_outlook_trend
    SELECT r.resort, m.month,
           CASE WHEN m.month < date_trunc('month', r.today) THEN 'Actual'
                WHEN m.month = date_trunc('month', r.today) THEN 'Actual + forecast' ELSE 'Forecast' END,
           COALESCE(act.rr, 0) + COALESCE(fc.rr, 0),
           CASE WHEN m.month < date_trunc('month', r.today) THEN act.tr END,
           ly.rr, bm.budget_room_revenue,
           ROUND(100.0 * (COALESCE(act.rooms, 0) + COALESCE(fc.rooms, 0)) / NULLIF(COALESCE(act.cap, 0) + COALESCE(fc.cap, 0), 0), 1),
           ROUND((COALESCE(act.rr, 0) + COALESCE(fc.rr, 0)) / NULLIF(COALESCE(act.paid, 0) + COALESCE(fc.rooms, 0), 0), 2)
    FROM (SELECT generate_series(date_trunc('month', r.today) - INTERVAL '24 months',
                                 (r.fs + INTERVAL '11 months')::timestamp, INTERVAL '1 month')::date AS month) m
    LEFT JOIN LATERAL (SELECT SUM(room_revenue) rr, SUM(total_revenue) tr, SUM(rooms_occupied) rooms, SUM(paid_rooms) paid,
                              SUM(total_rooms) cap
                       FROM hotel.daily_actuals WHERE resort = r.resort AND business_date >= m.month
                         AND business_date < (m.month + INTERVAL '1 month')::date AND business_date < r.today) act ON TRUE
    LEFT JOIN LATERAL (SELECT SUM(COALESCE(forecast_revenue, otb_revenue)) rr, SUM(COALESCE(forecast_rooms, otb_rooms)) rooms,
                              SUM(total_rooms) cap
                       FROM hotel.forecast_daily WHERE resort = r.resort AND stay_date >= GREATEST(m.month, r.today)
                         AND stay_date < (m.month + INTERVAL '1 month')::date) fc ON TRUE
    LEFT JOIN LATERAL (SELECT SUM(room_revenue) rr FROM hotel.daily_actuals WHERE resort = r.resort
                         AND business_date >= (m.month - INTERVAL '1 year')::date
                         AND business_date < (m.month - INTERVAL '11 months')::date) ly ON TRUE
    LEFT JOIN hotel.budget_monthly bm ON bm.resort = r.resort AND bm.month = m.month;

    -- ---------- headline metrics ----------
    INSERT INTO reporting.rpt_outlook_metrics
    SELECT r.resort, s, area, metric, ROUND(tp, 2), ROUND(cp, 2),
           ROUND(100 * (tp / NULLIF(cp, 0) - 1), 1), unit, note
    FROM (
      SELECT 1 s, 'Momentum' area, 'Room revenue - last 12 months vs the 12 before' metric,
             SUM(room_revenue) FILTER (WHERE business_date >= r.today - 365) tp,
             SUM(room_revenue) FILTER (WHERE business_date >= r.today - 730 AND business_date < r.today - 365) cp,
             'money' unit, NULL note FROM hotel.daily_actuals WHERE resort = r.resort
      UNION ALL
      SELECT 2, 'Momentum', 'Total revenue - last 12 months vs the 12 before',
             SUM(total_revenue) FILTER (WHERE business_date >= r.today - 365),
             SUM(total_revenue) FILTER (WHERE business_date >= r.today - 730 AND business_date < r.today - 365),
             'money', 'Room, F&B and other revenue from the night audit' FROM hotel.daily_actuals WHERE resort = r.resort
      UNION ALL
      SELECT 3, 'Momentum', 'Paid room nights - last 12 months vs the 12 before',
             SUM(paid_rooms) FILTER (WHERE business_date >= r.today - 365),
             SUM(paid_rooms) FILTER (WHERE business_date >= r.today - 730 AND business_date < r.today - 365),
             'nights', NULL FROM hotel.daily_actuals WHERE resort = r.resort
      UNION ALL
      SELECT 4, 'Momentum', 'Average rate (ADR, paid nights) - last 12 months vs the 12 before',
             SUM(room_revenue) FILTER (WHERE business_date >= r.today - 365) /
               NULLIF(SUM(paid_rooms) FILTER (WHERE business_date >= r.today - 365), 0),
             SUM(room_revenue) FILTER (WHERE business_date >= r.today - 730 AND business_date < r.today - 365) /
               NULLIF(SUM(paid_rooms) FILTER (WHERE business_date >= r.today - 730 AND business_date < r.today - 365), 0),
             'money', NULL FROM hotel.daily_actuals WHERE resort = r.resort
      UNION ALL
      SELECT 5, 'Momentum', 'Occupancy - last 12 months vs the 12 before',
             100.0 * SUM(rooms_occupied) FILTER (WHERE business_date >= r.today - 365) /
               NULLIF(SUM(total_rooms) FILTER (WHERE business_date >= r.today - 365), 0),
             100.0 * SUM(rooms_occupied) FILTER (WHERE business_date >= r.today - 730 AND business_date < r.today - 365) /
               NULLIF(SUM(total_rooms) FILTER (WHERE business_date >= r.today - 730 AND business_date < r.today - 365), 0),
             'pct', NULL FROM hotel.daily_actuals WHERE resort = r.resort
      UNION ALL
      SELECT 10, 'Pace', 'Room revenue on the books - next 90 nights vs same time last year',
             SUM(otb_revenue) FILTER (WHERE lead < 90), SUM(stly_otb_revenue) FILTER (WHERE lead < 90),
             'money', NULL FROM hotel.forecast_daily WHERE resort = r.resort
      UNION ALL
      SELECT 11, 'Pace', 'Room revenue on the books - next 180 nights vs same time last year',
             SUM(otb_revenue) FILTER (WHERE lead < 180), SUM(stly_otb_revenue) FILTER (WHERE lead < 180),
             'money', NULL FROM hotel.forecast_daily WHERE resort = r.resort
      UNION ALL
      SELECT 12, 'Pace', 'Rooms on the books - next 90 nights vs same time last year',
             SUM(otb_rooms) FILTER (WHERE lead < 90), SUM(stly_otb_rooms) FILTER (WHERE lead < 90),
             'nights', NULL FROM hotel.forecast_daily WHERE resort = r.resort
      UNION ALL
      SELECT 20, 'Leakage', 'Comp and house-use nights - last 12 months (vs the 12 before)',
             SUM(comp_rooms + hu_rooms) FILTER (WHERE business_date >= r.today - 365),
             SUM(comp_rooms + hu_rooms) FILTER (WHERE business_date >= r.today - 730 AND business_date < r.today - 365),
             'nights', NULL FROM hotel.daily_actuals WHERE resort = r.resort
      UNION ALL
      SELECT 21, 'Leakage', 'Value of comp and house-use nights at average rate - last 12 months',
             SUM(comp_rooms + hu_rooms) FILTER (WHERE business_date >= r.today - 365) *
               SUM(room_revenue) FILTER (WHERE business_date >= r.today - 365) /
               NULLIF(SUM(paid_rooms) FILTER (WHERE business_date >= r.today - 365), 0),
             SUM(comp_rooms + hu_rooms) FILTER (WHERE business_date >= r.today - 730 AND business_date < r.today - 365) *
               SUM(room_revenue) FILTER (WHERE business_date >= r.today - 730 AND business_date < r.today - 365) /
               NULLIF(SUM(paid_rooms) FILTER (WHERE business_date >= r.today - 730 AND business_date < r.today - 365), 0),
             'money', 'Nights given free x paid average rate - an estimate of value, not lost cash'
      FROM hotel.daily_actuals WHERE resort = r.resort
      UNION ALL
      SELECT 22, 'Leakage', 'Room revenue lost to out-of-order rooms on full nights - last 12 months',
             SUM(revenue_lost) FILTER (WHERE night >= r.today - 365),
             SUM(revenue_lost) FILTER (WHERE night >= r.today - 730 AND night < r.today - 365),
             'money', 'Only nights the hotel was full' FROM reporting.v_rpt_ooo_lost WHERE resort = r.resort
      UNION ALL
      SELECT 30, 'Forecast track record', 'Average forecast error 14 nights ahead (occupancy points)',
             MAX(avg_error_occ_pts) FILTER (WHERE days_ahead = 14), NULL, 'pts',
             'Back-test over the last 26 weeks' FROM reporting.v_forecast_backtest WHERE resort = r.resort
      UNION ALL
      SELECT 31, 'Forecast track record', 'Average forecast error 90 nights ahead (occupancy points)',
             MAX(avg_error_occ_pts) FILTER (WHERE days_ahead = 90), NULL, 'pts',
             'Further ahead = wider range' FROM reporting.v_forecast_backtest WHERE resort = r.resort
    ) m;

    -- ---------- marketing signals ----------
    -- (a) first-time guests' share of stays
    INSERT INTO reporting.rpt_outlook_signals (resort, area, item, direction, signal, change_pct, size, size_unit, see_report)
    WITH s AS (
      SELECT profile_id, arrival_date, MIN(arrival_date) OVER (PARTITION BY profile_id) AS first_arrival
      FROM staging.opera_reservations
      WHERE resort = r.resort AND status = 'CHECKED OUT' AND COALESCE(name_usage_type, '') <> 'AG'
        AND profile_id IS NOT NULL),
    x AS (
      SELECT 100.0 * COUNT(*) FILTER (WHERE arrival_date = first_arrival AND arrival_date >= r.today - 365) /
               NULLIF(COUNT(*) FILTER (WHERE arrival_date >= r.today - 365), 0) AS now_pct,
             100.0 * COUNT(*) FILTER (WHERE arrival_date = first_arrival AND arrival_date >= r.today - 730
                                        AND arrival_date < r.today - 365) /
               NULLIF(COUNT(*) FILTER (WHERE arrival_date >= r.today - 730 AND arrival_date < r.today - 365), 0) AS then_pct,
             COUNT(*) FILTER (WHERE arrival_date = first_arrival AND arrival_date >= r.today - 365) AS now_n,
             COUNT(*) FILTER (WHERE arrival_date = first_arrival AND arrival_date >= r.today - 730
                                AND arrival_date < r.today - 365) AS then_n
      FROM s)
    SELECT r.resort, 'New guests', 'First-time guests',
           CASE WHEN now_pct < then_pct THEN 'down' ELSE 'up' END,
           format('First-time guests were %s%% of stays in the last 12 months (%s%% the 12 before): %s first-time stays vs %s',
                  ROUND(now_pct, 1), ROUND(then_pct, 1), to_char(now_n, 'FM999,999'), to_char(then_n, 'FM999,999')),
           ROUND(now_pct - then_pct, 1), ABS(now_n - then_n), 'stays', 'Repeat Guests'
    FROM x WHERE now_pct IS NOT NULL AND then_pct IS NOT NULL;

    -- (b) weak or strong months ahead (next 6 months), revenue on the books vs same time last year
    INSERT INTO reporting.rpt_outlook_signals (resort, area, item, direction, signal, change_pct, size, size_unit, see_report)
    SELECT r.resort, 'Months ahead', to_char(month, 'Mon YYYY'),
           CASE WHEN revenue_vs_stly < 0 THEN 'down' ELSE 'up' END,
           format('%s: room revenue on the books %s%s%% vs same time last year (%s), rooms %s%s',
                  to_char(month, 'Mon YYYY'), CASE WHEN revenue_pct_vs_stly > 0 THEN '+' ELSE '' END,
                  revenue_pct_vs_stly, to_char(revenue_vs_stly, 'FMS999,999,999'),
                  CASE WHEN rooms_vs_stly > 0 THEN '+' ELSE '' END, to_char(rooms_vs_stly, 'FM999,999')),
           revenue_pct_vs_stly, ABS(revenue_vs_stly), 'money', 'Booking Pace'
    FROM reporting.v_pace_monthly
    WHERE resort = r.resort AND month >= date_trunc('month', r.today) AND month < date_trunc('month', r.today) + INTERVAL '6 months'
      AND ABS(COALESCE(revenue_pct_vs_stly, 0)) >= v_chg / 2;

    -- (c) markets: paid room nights, last 12 months vs the 12 before, by region / country / US state / segment / source
    INSERT INTO reporting.rpt_outlook_signals (resort, area, item, direction, signal, change_pct, size, size_unit, see_report)
    WITH m AS (
      SELECT dim, item, SUM(n) FILTER (WHERE p = 'now') AS now_n, SUM(n) FILTER (WHERE p = 'then') AS then_n
      FROM (
        SELECT CASE WHEN month >= date_trunc('month', r.today) - INTERVAL '12 months' THEN 'now' ELSE 'then' END AS p,
               x.dim, x.item, x.n
        FROM reporting.rpt_monthly_mix mm
        LEFT JOIN hotel.country_names cn ON cn.country_code = mm.country
        LEFT JOIN hotel.us_states us ON us.state_code = mm.state
        CROSS JOIN LATERAL (VALUES ('Region', mm.region, mm.paid_room_nights),
                                   ('Country', COALESCE(cn.country_name, mm.country), mm.paid_room_nights),
                                   ('US state', CASE WHEN mm.region = 'USA' THEN COALESCE(us.state_name, mm.state) END, mm.paid_room_nights),
                                   ('Segment', mm.category, mm.paid_room_nights),
                                   ('Source', mm.source_name, mm.paid_room_nights)) x(dim, item, n)
        WHERE mm.resort = r.resort AND mm.month >= date_trunc('month', r.today) - INTERVAL '24 months'
          AND mm.month < date_trunc('month', r.today) AND x.item IS NOT NULL AND x.item NOT IN ('-', 'Unknown')) q
      GROUP BY dim, item)
    SELECT r.resort, 'Markets - ' || dim, item, CASE WHEN now_n < then_n THEN 'down' ELSE 'up' END,
           format('%s %s: paid room nights %s%s%% vs the 12 months before (%s to %s)', dim, item,
                  CASE WHEN now_n > then_n THEN '+' ELSE '' END, ROUND(100 * (now_n / then_n - 1), 1),
                  to_char(then_n, 'FM999,999'), to_char(COALESCE(now_n, 0), 'FM999,999')),
           ROUND(100 * (COALESCE(now_n, 0) / then_n - 1), 1), ABS(COALESCE(now_n, 0) - then_n), 'nights',
           CASE dim WHEN 'Region' THEN 'Paid Room Nights by Region' WHEN 'Country' THEN 'Room Nights by Country'
                    WHEN 'US state' THEN 'USA Guest Origin by State' WHEN 'Segment' THEN 'Stays by Source (month)'
                    ELSE 'Paid Occupancy by Source' END
    FROM m WHERE then_n >= v_min AND ABS(100 * (COALESCE(now_n, 0) / then_n - 1)) >= v_chg;

    -- (d) segments: rooms on the books for the next 90 nights vs what was on the books for the same nights a year ago
    INSERT INTO reporting.rpt_outlook_signals (resort, area, item, direction, signal, change_pct, size, size_unit, see_report)
    WITH p AS (
      SELECT category,
             SUM(COALESCE(rooms, 1)) FILTER (WHERE stay_date >= r.today AND stay_date < r.today + 90
                                              AND booked_at <= now() AND cancelled_at IS NULL
                                              AND COALESCE(status, '') NOT IN ('CANCELLED', 'NO SHOW')) AS now_n,
             SUM(COALESCE(rooms, 1)) FILTER (WHERE stay_date >= r.today - 364 AND stay_date < r.today - 274
                                              AND booked_at <= now() - INTERVAL '364 days'
                                              AND (cancelled_at IS NULL OR cancelled_at > now() - INTERVAL '364 days')) AS then_n
      FROM tmp_nights WHERE resort = r.resort GROUP BY category)
    SELECT r.resort, 'Pace by segment', category, CASE WHEN now_n < then_n THEN 'down' ELSE 'up' END,
           format('%s: rooms on the books for the next 90 nights %s%s%% vs same time last year (%s vs %s)', category,
                  CASE WHEN COALESCE(now_n, 0) > then_n THEN '+' ELSE '' END, ROUND(100 * (COALESCE(now_n, 0) / then_n - 1), 1),
                  to_char(COALESCE(now_n, 0), 'FM999,999'), to_char(then_n, 'FM999,999')),
           ROUND(100 * (COALESCE(now_n, 0) / then_n - 1), 1), ABS(COALESCE(now_n, 0) - then_n), 'nights', 'Booking Pace'
    FROM p WHERE then_n >= 100 AND ABS(100 * (COALESCE(now_n, 0) / then_n - 1)) >= v_chg;

    -- (e) booking window: days booked ahead, arrivals in the last 90 days vs the same 90 days a year earlier
    INSERT INTO reporting.rpt_outlook_signals (resort, area, item, direction, signal, change_pct, size, size_unit, see_report)
    WITH w AS (
      SELECT category,
             AVG(arrival_date - booked_at::date) FILTER (WHERE arrival_date >= r.today - 90 AND arrival_date < r.today) AS now_d,
             AVG(arrival_date - booked_at::date) FILTER (WHERE arrival_date >= r.today - 455 AND arrival_date < r.today - 365) AS then_d,
             COUNT(*) FILTER (WHERE arrival_date >= r.today - 455 AND arrival_date < r.today - 365) AS then_n
      FROM tmp_nights WHERE resort = r.resort AND stay_date = arrival_date AND booked_at IS NOT NULL AND cancelled_at IS NULL
      GROUP BY category)
    SELECT r.resort, 'Booking window', category, CASE WHEN now_d < then_d THEN 'later' ELSE 'earlier' END,
           format('%s: guests booked %s days ahead on average (%s a year earlier) - %s', category, ROUND(now_d),
                  ROUND(then_d), CASE WHEN now_d < then_d THEN 'booking later: reach them closer to arrival'
                                      ELSE 'booking earlier: campaigns can start sooner' END),
           ROUND(100 * (now_d / NULLIF(then_d, 0) - 1), 1), ABS(now_d - then_d), 'days', 'Booking Window'
    FROM w WHERE then_n >= 100 AND now_d IS NOT NULL AND ABS(now_d - then_d) >= 7;

    -- (f) cancellations rising: rooms cancelled in the last 90 days vs the same 90 days a year earlier
    INSERT INTO reporting.rpt_outlook_signals (resort, area, item, direction, signal, change_pct, size, size_unit, see_report)
    WITH c AS (
      SELECT category,
             SUM(COALESCE(rooms, 1)) FILTER (WHERE cancelled_at >= now() - INTERVAL '90 days') AS now_n,
             SUM(COALESCE(rooms, 1)) FILTER (WHERE cancelled_at >= now() - INTERVAL '455 days'
                                              AND cancelled_at < now() - INTERVAL '365 days') AS then_n
      FROM tmp_nights WHERE resort = r.resort GROUP BY category)
    SELECT r.resort, 'Cancellations', category, CASE WHEN now_n > then_n THEN 'up' ELSE 'down' END,
           format('%s: %s room nights cancelled in the last 90 days vs %s in the same period last year (%s%s%%)', category,
                  to_char(COALESCE(now_n, 0), 'FM999,999'), to_char(then_n, 'FM999,999'),
                  CASE WHEN COALESCE(now_n, 0) > then_n THEN '+' ELSE '' END, ROUND(100 * (COALESCE(now_n, 0) / then_n - 1), 1)),
           ROUND(100 * (COALESCE(now_n, 0) / then_n - 1), 1), ABS(COALESCE(now_n, 0) - then_n), 'nights',
           'Cancellations by Agent'
    FROM c WHERE then_n >= 50 AND 100 * (COALESCE(now_n, 0) / then_n - 1) >= 20;
  END LOOP;

  -- rank: biggest gaps first within money / nights (money signals scaled by ADR to compare)
  UPDATE reporting.rpt_outlook_signals s SET rank = x.rk
  FROM (SELECT ctid, ROW_NUMBER() OVER (PARTITION BY resort ORDER BY
                 CASE WHEN direction IN ('down', 'later') OR (area = 'Cancellations' AND direction = 'up') THEN 0 ELSE 1 END,
                 CASE size_unit WHEN 'money' THEN size / 600 ELSE size END DESC) AS rk
        FROM reporting.rpt_outlook_signals) x
  WHERE s.ctid = x.ctid;
  SELECT COUNT(*) INTO n_sig FROM reporting.rpt_outlook_signals;
  ANALYZE reporting.rpt_pickup_daily;
  RETURN format('outlook: %s signals, pickup %s rows', n_sig, (SELECT COUNT(*) FROM reporting.rpt_pickup_daily));
END $fn$;

GRANT SELECT ON reporting.rpt_pickup_daily, reporting.rpt_outlook_fy, reporting.rpt_outlook_trend,
  reporting.rpt_outlook_metrics, reporting.rpt_outlook_signals TO metabase_user;
