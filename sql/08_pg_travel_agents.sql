-- =====================================================================
-- 08  Travel agents, tour operators and booking sources (categories)
-- Run by build_forecast.py after 06 and 07 (as opera_etl).
--
-- "Account" = the travel agent on the booking, or the company profile when no agent is attached.
-- Names come from staging.opera_accounts (extract_accounts.py). Until the DBA view exists,
-- accounts show as "Profile #<number>".
-- Revenue = room revenue from night audit (before travel-agent commission).
-- =====================================================================

DROP VIEW IF EXISTS reporting.v_agent_production, reporting.v_agent_monthly, reporting.v_agent_otb,
                    reporting.v_agent_otb_summary, reporting.v_source_codes, hotel.v_account CASCADE;

-- Display name for an account number
CREATE VIEW hotel.v_account AS
SELECT a.name_id AS account_id, a.account_name,
       CASE a.name_type WHEN 'TRAVEL_AGENT' THEN 'Travel agent' WHEN 'COMPANY' THEN 'Company'
                        WHEN 'SOURCE' THEN 'Source' WHEN 'GROUP' THEN 'Group' ELSE INITCAP(a.name_type) END AS account_type
FROM staging.opera_accounts a;

-- Source-code reference with its reporting category (shown on the dashboard so anyone can check the mapping)
CREATE VIEW reporting.v_source_codes AS
SELECT m.source_code AS "OPERA source code", m.description AS "Description", m.source_group AS "OPERA source group",
       CASE WHEN m.split_by_region THEN m.category || ' - ' || COALESCE(m.fixed_region, '<guest region>') ELSE m.category END
         AS "Reported as",
       CASE WHEN m.groups_override THEN 'Yes' ELSE 'No' END AS "Group blocks reported as Groups"
FROM hotel.source_category_map m
ORDER BY m.category, m.source_code;

-- Production by account: month to date and fiscal year to date, vs the same days last year
CREATE VIEW reporting.v_agent_production AS
WITH p AS (SELECT * FROM hotel.v_periods WHERE yrs IN (0, 1)),
x AS (
  SELECT p.resort, p.period, p.yrs, COALESCE(m.agent_id, m.company_id) AS account_id,
         SUM(m.paid_rooms) AS paid, SUM(m.room_revenue) AS rev, SUM(m.total_revenue) AS trev
  FROM p JOIN hotel.daily_mix m ON m.resort = p.resort AND m.business_date BETWEEN p.d_from AND p.d_to
  GROUP BY 1, 2, 3, 4),
src AS (   -- the account's main source category over the last two years (by room revenue)
  SELECT DISTINCT ON (resort, account_id) resort, account_id, cfo_source
  FROM (SELECT resort, COALESCE(agent_id, company_id) AS account_id, cfo_source, SUM(room_revenue) AS rev
        FROM hotel.daily_mix WHERE business_date > (SELECT MAX(business_date) FROM hotel.daily_mix) - 730
        GROUP BY 1, 2, 3) s
  ORDER BY resort, account_id, rev DESC),
j AS (
  SELECT COALESCE(t.resort, l.resort) AS resort, COALESCE(t.period, l.period) AS period,
         COALESCE(t.account_id, l.account_id) AS account_id,
         t.paid, t.rev, t.trev, l.paid AS ly_paid, l.rev AS ly_rev
  FROM (SELECT * FROM x WHERE yrs = 0) t
  FULL JOIN (SELECT * FROM x WHERE yrs = 1) l
    ON l.resort = t.resort AND l.period = t.period AND l.account_id IS NOT DISTINCT FROM t.account_id)
SELECT j.resort, j.period,
       CASE WHEN j.account_id IS NULL THEN 'No travel agent on booking'
            ELSE COALESCE(a.account_name, 'Profile #' || j.account_id) END AS account,
       CASE WHEN j.account_id IS NULL THEN 'Direct / none' ELSE COALESCE(a.account_type, 'Travel agent / company') END AS account_type,
       j.account_id,
       COALESCE(s.cfo_source, '-') AS main_source,
       ROUND(COALESCE(j.paid, 0)) AS paid_room_nights,
       ROUND(COALESCE(j.rev, 0)) AS room_revenue,
       ROUND(j.rev / NULLIF(j.paid, 0), 2) AS avg_rate_paid,
       ROUND(100.0 * j.rev / NULLIF(SUM(j.rev) OVER (PARTITION BY j.resort, j.period), 0), 1) AS share_of_room_revenue_pct,
       ROUND(COALESCE(j.ly_paid, 0)) AS ly_paid_room_nights,
       ROUND(COALESCE(j.ly_rev, 0)) AS ly_room_revenue,
       ROUND(COALESCE(j.rev, 0) - COALESCE(j.ly_rev, 0)) AS change_room_revenue,
       ROUND(100.0 * (COALESCE(j.rev, 0) - j.ly_rev) / NULLIF(j.ly_rev, 0), 1) AS change_pct,
       ROUND(COALESCE(j.trev, 0)) AS total_revenue,
       RANK() OVER (PARTITION BY j.resort, j.period ORDER BY COALESCE(j.rev, 0) DESC) AS rank_this_year
FROM j
LEFT JOIN hotel.v_account a ON a.account_id = j.account_id
LEFT JOIN src s ON s.resort = j.resort AND s.account_id IS NOT DISTINCT FROM j.account_id
WHERE COALESCE(j.paid, 0) + COALESCE(j.ly_paid, 0) + COALESCE(j.rev, 0) + COALESCE(j.ly_rev, 0) <> 0;

-- Monthly production by account, last 25 months (for trends)
CREATE VIEW reporting.v_agent_monthly AS
SELECT m.resort, date_trunc('month', m.business_date)::date AS month, hotel.fy_label(m.business_date) AS fiscal_year,
       CASE WHEN COALESCE(m.agent_id, m.company_id) IS NULL THEN 'No travel agent on booking'
            ELSE COALESCE(a.account_name, 'Profile #' || COALESCE(m.agent_id, m.company_id)) END AS account,
       SUM(m.paid_rooms) AS paid_room_nights, ROUND(SUM(m.room_revenue)) AS room_revenue,
       ROUND(SUM(m.room_revenue) / NULLIF(SUM(m.paid_rooms), 0), 2) AS avg_rate_paid
FROM hotel.daily_mix m
LEFT JOIN hotel.v_account a ON a.account_id = COALESCE(m.agent_id, m.company_id)
WHERE m.business_date >= date_trunc('month', (SELECT MAX(business_date) FROM hotel.daily_mix)) - INTERVAL '24 months'
GROUP BY 1, 2, 3, 4;

-- On the books by account and stay month, next 12 months, with same time last year
CREATE VIEW reporting.v_agent_otb AS
WITH t AS (SELECT resort, today FROM hotel.v_today),
ty AS (
  SELECT r.resort, date_trunc('month', r.stay_date)::date AS stay_month, COALESCE(r.agent_id, r.company_id) AS account_id,
         SUM(r.rooms) AS rn, SUM(r.room_revenue) AS rev
  FROM hotel.v_room_nights r JOIN t ON t.resort = r.resort
  WHERE r.stay_date >= t.today AND r.stay_date < t.today + 365 AND r.cancelled_at IS NULL
    AND COALESCE(r.status, '') <> ALL (string_to_array(hotel.setting('excluded_statuses'), ','))
  GROUP BY 1, 2, 3),
ly AS (    -- what this account had on the books at this point last year, for the same stay month
  SELECT r.resort, (date_trunc('month', r.stay_date) + INTERVAL '1 year')::date AS stay_month,
         COALESCE(r.agent_id, r.company_id) AS account_id, SUM(r.rooms) AS rn, SUM(r.room_revenue) AS rev
  FROM hotel.v_room_nights r JOIN t ON t.resort = r.resort
  WHERE r.stay_date >= (t.today - INTERVAL '1 year')::date AND r.stay_date < (t.today - INTERVAL '1 year')::date + 365
    AND r.booked_at::date <= (t.today - INTERVAL '1 year')::date
    AND (r.cancelled_at IS NULL OR r.cancelled_at::date > (t.today - INTERVAL '1 year')::date)
    AND NOT (r.status = 'CANCELLED' AND r.cancelled_at IS NULL)
  GROUP BY 1, 2, 3),
j AS (
  SELECT COALESCE(ty.resort, ly.resort) AS resort, COALESCE(ty.stay_month, ly.stay_month) AS stay_month,
         COALESCE(ty.account_id, ly.account_id) AS account_id, ty.rn, ty.rev, ly.rn AS ly_rn, ly.rev AS ly_rev
  FROM ty FULL JOIN ly ON ly.resort = ty.resort AND ly.stay_month = ty.stay_month
                       AND ly.account_id IS NOT DISTINCT FROM ty.account_id)
SELECT j.resort, j.stay_month, to_char(j.stay_month, 'Mon YYYY') AS stay_month_label,
       CASE WHEN j.account_id IS NULL THEN 'No travel agent on booking'
            ELSE COALESCE(a.account_name, 'Profile #' || j.account_id) END AS account,
       j.account_id,
       ROUND(COALESCE(j.rn, 0), 1) AS on_books_room_nights,
       ROUND(COALESCE(j.rev, 0) * COALESCE(i.revenue_calibration, 1)) AS on_books_revenue,
       ROUND(COALESCE(j.ly_rn, 0), 1) AS stly_room_nights,
       ROUND(COALESCE(j.ly_rev, 0) * COALESCE(i.revenue_calibration, 1)) AS stly_revenue
FROM j
LEFT JOIN hotel.v_account a ON a.account_id = j.account_id
LEFT JOIN hotel.forecast_run_info i ON i.resort = j.resort
WHERE j.stay_month >= date_trunc('month', (SELECT MIN(today) FROM t));

-- Summary: next 3, 6 and 12 months on the books by account, vs same time last year
CREATE VIEW reporting.v_agent_otb_summary AS
SELECT o.resort, o.account,
       SUM(o.on_books_room_nights) FILTER (WHERE o.stay_month < date_trunc('month', t.today) + INTERVAL '3 months')  AS next_3m_room_nights,
       SUM(o.on_books_revenue)     FILTER (WHERE o.stay_month < date_trunc('month', t.today) + INTERVAL '3 months')  AS next_3m_revenue,
       SUM(o.on_books_room_nights) FILTER (WHERE o.stay_month < date_trunc('month', t.today) + INTERVAL '6 months')  AS next_6m_room_nights,
       SUM(o.on_books_revenue)     FILTER (WHERE o.stay_month < date_trunc('month', t.today) + INTERVAL '6 months')  AS next_6m_revenue,
       SUM(o.on_books_room_nights) AS next_12m_room_nights,
       SUM(o.on_books_revenue)     AS next_12m_revenue,
       SUM(o.stly_revenue)         AS stly_12m_revenue,
       SUM(o.on_books_revenue) - SUM(o.stly_revenue) AS change_vs_stly
FROM reporting.v_agent_otb o JOIN hotel.v_today t ON t.resort = o.resort
GROUP BY o.resort, o.account
HAVING SUM(o.on_books_room_nights) + SUM(o.stly_room_nights) > 0;

GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO metabase_user;
