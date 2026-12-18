-- =====================================================================
-- 09a  ROOMS: housekeeping status, out of order / out of service, room types, market-code names
-- Data loaded by extract_rooms.py (OPERA ROOM, ROOM_REPAIRS, RESORT_ROOM_CATEGORY, MARKET_CODES_TEMPLATE).
-- Run by build_forecast.py after 09 and before 10 (as opera_etl).
-- =====================================================================

CREATE TABLE IF NOT EXISTS staging.opera_rooms (
  resort TEXT, room TEXT, room_category TEXT, room_class TEXT, room_status TEXT, hk_status TEXT, fo_status TEXT,
  service_status TEXT, pseudo_yn TEXT, meetingroom_yn TEXT, floor TEXT, building TEXT, max_occupancy NUMERIC,
  no_of_beds NUMERIC, rm_status_reason TEXT, rm_status_from_date DATE, rm_status_to_date DATE, hk_section_code TEXT,
  last_check_out_date DATE, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_room_repairs (
  resort TEXT, room TEXT, seq NUMERIC, repair_type TEXT, reason_code TEXT, begin_date DATE, end_date DATE,
  room_status TEXT, completed_date DATE, return_status TEXT, loaded_at TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS staging.opera_room_types (
  resort TEXT, room_category TEXT, label TEXT, short_description TEXT, room_class TEXT, number_rooms NUMERIC,
  pseudo_yn TEXT, psuedo_room_type TEXT, meetingroom_yn TEXT, order_by NUMERIC, inactive_date DATE,
  max_occupancy NUMERIC, loaded_at TIMESTAMP DEFAULT now());

-- Room-type ids can arrive as '5' or '5.0'; compare them the same way everywhere
CREATE OR REPLACE FUNCTION hotel.norm_id(t TEXT) RETURNS TEXT LANGUAGE sql IMMUTABLE AS
$$ SELECT NULLIF(regexp_replace(btrim(t), '\.0+$', ''), '') $$;

-- How the out-of-order dates are counted (checked nightly against the Manager Report - see Discrepancies):
--   ooo_end_inclusive = 1 : the END_DATE night is still out of order;  0 : the room is back on END_DATE
INSERT INTO hotel.forecast_settings (setting, value, note)
VALUES ('ooo_end_inclusive', '1', 'Out-of-order END_DATE night counts as out of order (1) or not (0); checked against the Manager Report')
ON CONFLICT (setting) DO NOTHING;

DROP VIEW IF EXISTS hotel.v_room_types, hotel.v_ooo_nights, reporting.v_room_status_now, reporting.v_ooo_daily,
  reporting.v_ooo_now, reporting.v_room_type_nights, reporting.v_room_type_outlook, reporting.v_market_codes CASCADE;

-- Physical rooms per room type (excludes pseudo and meeting rooms)
CREATE VIEW hotel.v_room_types AS
SELECT r.resort, hotel.norm_id(r.room_category) AS room_category,
       COALESCE(MAX(t.label), MAX(t.short_description), hotel.norm_id(r.room_category)) AS room_type,
       MAX(t.short_description) AS description, MAX(t.order_by) AS order_by, COUNT(*) AS physical_rooms
FROM staging.opera_rooms r
LEFT JOIN staging.opera_room_types t ON t.resort = r.resort AND hotel.norm_id(t.room_category) = hotel.norm_id(r.room_category)
WHERE COALESCE(r.pseudo_yn, 'N') <> 'Y' AND COALESCE(r.meetingroom_yn, 'N') <> 'Y'
GROUP BY r.resort, hotel.norm_id(r.room_category);

-- One row per room per night it is out of order (OO) or out of service (OS)
CREATE VIEW hotel.v_ooo_nights AS
SELECT DISTINCT ON (x.resort, x.room, x.night) x.resort, x.room, x.night, x.status, x.reason_code, x.begin_date, x.end_date,
       hotel.norm_id(r.room_category) AS room_category
FROM (SELECT rp.resort, rp.room, d::date AS night, COALESCE(rp.room_status, 'OO') AS status, rp.reason_code,
             rp.begin_date, rp.end_date
      FROM staging.opera_room_repairs rp
      CROSS JOIN LATERAL generate_series(rp.begin_date,
           COALESCE(rp.end_date, rp.begin_date) - CASE WHEN hotel.setting('ooo_end_inclusive') = '1' THEN 0 ELSE 1 END,
           INTERVAL '1 day') d
      WHERE rp.begin_date IS NOT NULL
        AND rp.begin_date > CURRENT_DATE - 800
        AND (rp.completed_date IS NULL OR d::date < rp.completed_date OR rp.completed_date < rp.begin_date)) x
LEFT JOIN staging.opera_rooms r ON r.resort = x.resort AND r.room = x.room
ORDER BY x.resort, x.room, x.night, (x.status = 'OO') DESC;

-- Out of order / out of service rooms per night, last 800 nights (year-to-date last year) and next 90
CREATE VIEW reporting.v_ooo_daily AS
SELECT o.resort, o.night,
       COUNT(*) FILTER (WHERE o.status = 'OO') AS out_of_order_rooms,
       COUNT(*) FILTER (WHERE o.status <> 'OO') AS out_of_service_rooms
FROM hotel.v_ooo_nights o
WHERE o.night BETWEEN CURRENT_DATE - 800 AND CURRENT_DATE + 90
GROUP BY o.resort, o.night;

-- Housekeeping status right now (physical rooms)
CREATE VIEW reporting.v_room_status_now AS
SELECT r.resort,
       CASE r.room_status WHEN 'CL' THEN 'Clean' WHEN 'DI' THEN 'Dirty' WHEN 'IP' THEN 'Inspected' WHEN 'PU' THEN 'Pickup'
            WHEN 'OO' THEN 'Out of order' WHEN 'OS' THEN 'Out of service' ELSE COALESCE(r.room_status, 'Unknown') END AS room_status,
       CASE r.fo_status WHEN 'VAC' THEN 'Vacant' WHEN 'OCC' THEN 'Occupied' ELSE COALESCE(r.fo_status, '-') END AS front_desk_status,
       COUNT(*) AS rooms, MAX(r.loaded_at) AS as_of
FROM staging.opera_rooms r
WHERE COALESCE(r.pseudo_yn, 'N') <> 'Y' AND COALESCE(r.meetingroom_yn, 'N') <> 'Y'
GROUP BY 1, 2, 3;

-- Rooms out of order / out of service now, with reason and how long
CREATE VIEW reporting.v_ooo_now AS
SELECT o.resort, o.room, COALESCE(t.room_type, o.room_category) AS room_type,
       CASE WHEN o.status = 'OO' THEN 'Out of order' ELSE 'Out of service' END AS status,
       o.reason_code, o.begin_date AS since, o.end_date AS until, CURRENT_DATE - o.begin_date AS days_so_far
FROM hotel.v_ooo_nights o
LEFT JOIN hotel.v_room_types t ON t.resort = o.resort AND t.room_category = o.room_category
WHERE o.night = CURRENT_DATE;

-- Room types: sold vs available, next 60 nights (sold = confirmed bookings; available = physical - out of order)
CREATE VIEW reporting.v_room_type_nights AS
WITH t AS (SELECT resort, today FROM hotel.v_today),
sold AS (SELECT r.resort, r.stay_date, hotel.norm_id(r.room_category) AS room_category, SUM(r.rooms) AS sold
         FROM hotel.v_room_nights r JOIN t ON t.resort = r.resort
         WHERE r.stay_date >= t.today AND r.stay_date < t.today + 60 AND r.cancelled_at IS NULL
           AND COALESCE(r.status, '') <> ALL (string_to_array(hotel.setting('excluded_statuses'), ','))
         GROUP BY 1, 2, 3),
ooo AS (SELECT resort, night, room_category, COUNT(*) AS ooo FROM hotel.v_ooo_nights GROUP BY 1, 2, 3)
SELECT ty.resort, d::date AS stay_date, ty.room_type, ty.room_category, ty.physical_rooms,
       COALESCE(o.ooo, 0) AS out_of_order, ty.physical_rooms - COALESCE(o.ooo, 0) AS available,
       ROUND(COALESCE(s.sold, 0), 1) AS sold,
       ROUND(ty.physical_rooms - COALESCE(o.ooo, 0) - COALESCE(s.sold, 0), 1) AS rooms_left,
       ROUND(100.0 * COALESCE(s.sold, 0) / NULLIF(ty.physical_rooms - COALESCE(o.ooo, 0), 0), 1) AS pct_sold,
       ty.order_by
FROM hotel.v_room_types ty
JOIN t ON t.resort = ty.resort
CROSS JOIN generate_series(t.today, t.today + 59, INTERVAL '1 day') d
LEFT JOIN sold s ON s.resort = ty.resort AND s.stay_date = d::date AND s.room_category = ty.room_category
LEFT JOIN ooo o ON o.resort = ty.resort AND o.night = d::date AND o.room_category = ty.room_category;

-- Room-type outlook: how close each type is to selling out
CREATE VIEW reporting.v_room_type_outlook AS
SELECT resort, room_type, MAX(physical_rooms) AS rooms,
       ROUND(AVG(pct_sold) FILTER (WHERE stay_date < (SELECT MIN(today) FROM hotel.v_today) + 7), 1) AS pct_sold_next_7,
       ROUND(AVG(pct_sold) FILTER (WHERE stay_date < (SELECT MIN(today) FROM hotel.v_today) + 30), 1) AS pct_sold_next_30,
       COUNT(*) FILTER (WHERE pct_sold >= 95 AND stay_date < (SELECT MIN(today) FROM hotel.v_today) + 30) AS nights_95pct_next_30,
       COUNT(*) FILTER (WHERE rooms_left < 0) AS nights_oversold_next_60,
       MIN(stay_date) FILTER (WHERE pct_sold >= 100) AS first_sold_out_night,
       MIN(rooms_left) FILTER (WHERE stay_date < (SELECT MIN(today) FROM hotel.v_today) + 7) AS fewest_rooms_left_next_7,
       MAX(order_by) AS order_by
FROM reporting.v_room_type_nights
GROUP BY resort, room_type;

CREATE VIEW reporting.v_market_codes AS
SELECT market_code, description, parent_market_code FROM staging.opera_market_codes;

GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO metabase_user;
