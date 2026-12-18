-- =====================================================================
-- 09  MANAGER FLASH (replaces the property's Excel flash workbook)
-- Source: OPERA's own Manager Report and Financial Department Codes reports, exported as XML
-- loaded by load_flash_xml.py.
-- Every figure is OPERA's; the revenue lines are grouped by TRANSACTION CODE (not by row
-- position), so a new code can never shift the numbers.
-- Run by build_forecast.py (as opera_etl).
-- =====================================================================

-- Raw values, one row per business date / line / period / year (0 = this year, 1 = last year)
CREATE TABLE IF NOT EXISTS hotel.flash_mgr (
  business_date DATE NOT NULL, code TEXT NOT NULL, description TEXT, fmt TEXT, line_order INT,
  period TEXT NOT NULL, yr INT NOT NULL, amount NUMERIC, loaded_at TIMESTAMP DEFAULT now(),
  PRIMARY KEY (business_date, code, period, yr));
CREATE TABLE IF NOT EXISTS hotel.flash_fin (
  business_date DATE NOT NULL, trx_code TEXT NOT NULL, description TEXT, trx_type TEXT,
  period TEXT NOT NULL, yr INT NOT NULL, amount NUMERIC, loaded_at TIMESTAMP DEFAULT now(),
  PRIMARY KEY (business_date, trx_code, period, yr));

-- Transaction code -> flash revenue line. Each property maps its own codes (admin guide: Manager Flash); an
-- update never changes an existing mapping. Revenue codes not listed: 8xxx -> "Taxes", anything else -> "Other revenue
-- (codes not mapped)", so the revenue lines always add up to OPERA's Total Revenue. Refund / paid-out codes belong on
-- "Refunds & paid-outs (not revenue)" (shown under Payments; the check adds them back to match OPERA's total).
-- A property's own layout and mapping can be kept in config\property\*.sql (run after this file by build_forecast.py).
CREATE TABLE IF NOT EXISTS hotel.flash_revenue_map (trx_code TEXT PRIMARY KEY, flash_line TEXT NOT NULL);

-- Report layout: the flash lines in order. source MGR = Manager Report line code,
-- FIN = sum of mapped transaction codes, CALC = calculated here. day_only = no MTD/YTD.
CREATE TABLE IF NOT EXISTS hotel.flash_layout (
  line_order INT PRIMARY KEY, section TEXT, label TEXT, source TEXT, key TEXT, fmt TEXT, day_only BOOLEAN DEFAULT FALSE,
  bold BOOLEAN DEFAULT FALSE);
-- v9.2.2: an existing layout is kept (it was dropped and rebuilt on every update); a new install gets this generic one.
INSERT INTO hotel.flash_layout
SELECT * FROM (VALUES
 (10,'Rooms','Total Rooms in Hotel','MGR','PHYSICAL_ROOMS','I',FALSE,FALSE),
 (20,'Rooms','Rooms Occupied','MGR','OCC_ROOMS','I',FALSE,TRUE),
 (30,'Rooms','Available Rooms','MGR','AVAIL_ROOMS','I',FALSE,FALSE),
 (40,'Rooms','Available Rooms minus OOO Rooms','MGR','AVAIL_ROOMS_MINUS_OOO','I',FALSE,FALSE),
 (50,'Rooms','Complimentary Rooms','MGR','COMP_ROOMS','I',FALSE,FALSE),
 (60,'Rooms','House Use Rooms','MGR','HOUSE_USE_ROOMS','I',FALSE,FALSE),
 (70,'Rooms','Rooms Occupied minus Comp and House Use','MGR','OCC_MINUS_COMP_HU','I',FALSE,TRUE),
 (80,'Rooms','Day Use Rooms','MGR','DAYUSE_ROOMS','I',FALSE,FALSE),
 (90,'Rooms','Out of Order Rooms','MGR','OOO_ROOMS','I',FALSE,FALSE),
 (100,'Rooms','Out of Service Rooms','MGR','OOS_ROOMS','I',FALSE,FALSE),
 (110,'Guests','In-House Adults','MGR','ADULTS_IN_HOUSE','I',FALSE,FALSE),
 (130,'Guests','Complimentary Adults','MGR','COMP_ADULTS','I',FALSE,FALSE),
 (140,'Guests','House Use Adults','MGR','HOUSE_USE_ADULTS','I',FALSE,FALSE),
 (150,'Guests','Individual Persons In-House','MGR','FIT_GUESTS_TODAY','I',FALSE,FALSE),
 (160,'Guests','VIP Persons In-House','MGR','VIP_GUESTS','I',FALSE,FALSE),
 (170,'Guests','Individual Rooms In-House','MGR','FIT_ROOMS_TODAY','I',FALSE,FALSE),
 (180,'Guests','Group Rooms In-House','MGR','GROUP_ROOMS_TODAY','I',FALSE,FALSE),
 (190,'Guests','Blocks In-House','MGR','NO_OF_GROUPS','I',FALSE,FALSE),
 (200,'Guests','Birthdays In-House','MGR','BIRTHDAYS','I',FALSE,FALSE),
 (210,'Occupancy','% Rooms Occupied','MGR','OCC_PERC','P',FALSE,TRUE),
 (220,'Occupancy','% Rooms Occupied minus Comp and House','MGR','OCC_PERC_WO_CH','P',FALSE,TRUE),
 (230,'Occupancy','% Rooms Occupied minus OOO','MGR','OCC_PERC_WO_O','P',FALSE,FALSE),
 (240,'Arrivals & departures','Arrival Rooms','MGR','ARRIVAL_ROOMS','I',FALSE,FALSE),
 (250,'Arrivals & departures','Walk-in Rooms','MGR','WALKIN_ROOMS','I',FALSE,FALSE),
 (260,'Arrivals & departures','Walk-in Persons','MGR','WALKIN_PERSONS','I',FALSE,FALSE),
 (270,'Arrivals & departures','Extended Departure Rooms','MGR','EXT_STAY_ROOMS','I',FALSE,FALSE),
 (280,'Arrivals & departures','Extended Departure Persons','MGR','EXT_STAY_PERSONS','I',FALSE,FALSE),
 (290,'Arrivals & departures','Departure Rooms','MGR','DEPARTURE_ROOMS','I',FALSE,FALSE),
 (300,'Arrivals & departures','Departure Persons','MGR','DEPARTURE_PERSONS','I',FALSE,FALSE),
 (310,'Arrivals & departures','Early Departure Rooms','MGR','EARLY_DEP_ROOMS','I',FALSE,FALSE),
 (320,'Arrivals & departures','Early Departure Persons','MGR','EARLY_DEP_PERSONS','I',FALSE,FALSE),
 (330,'Arrivals & departures','Individual Departure Rooms','MGR','FIT_DEPARTURE_ROOMS','I',FALSE,FALSE),
 (340,'Arrivals & departures','Individual Departure Persons','MGR','FIT_DEPARTURE_PERSONS','I',FALSE,FALSE),
 (350,'Reservations','No Show Rooms','MGR','NOSHOW_ROOMS','I',FALSE,FALSE),
 (360,'Reservations','No Show Persons','MGR','NOSHOW_PERSONS','I',FALSE,FALSE),
 (370,'Reservations','Cancelled Reservations for Today','MGR','CANCEL_RESERVATION','I',FALSE,FALSE),
 (380,'Reservations','Late Reservation Cancellations for Today','MGR','LATE_CANCEL_RES','I',FALSE,FALSE),
 (390,'Reservations','Reservations Made Today','MGR','RESERVATIONS','I',FALSE,FALSE),
 (400,'Reservations','Reservation Cancellations made Today','MGR','CANCELLATIONS_MADE_TODAY','I',FALSE,FALSE),
 (410,'Reservations','Room Nights Reserved Today','MGR','ROOM_NGTS_RESERVED_TODAY','I',FALSE,FALSE),
 (420,'Reservations','Turnaways','MGR','TURNAWAYS','I',FALSE,FALSE),
 (430,'Reservations','Today''s Demand','MGR','TODAY_DEMAND','I',FALSE,FALSE),
 (440,'Housekeeping & rates','Clean Rooms','MGR','CLEAN_ROOMS','I',TRUE,FALSE),
 (450,'Housekeeping & rates','Dirty Rooms','MGR','DIRTY_ROOMS_TODAY','I',TRUE,FALSE),
 (460,'Housekeeping & rates','% Beds Occupied','MGR','BEDS_OCC_PERC','P',FALSE,FALSE),
 (470,'Housekeeping & rates','ADR','MGR','ADR_ROOM','C',FALSE,TRUE),
 (480,'Housekeeping & rates','ADR minus Comp and House','MGR','ADR_ROOM_WO_CH','C',FALSE,TRUE),
 (490,'Housekeeping & rates','Average Person Rate','MGR','AVG_PERSONS_RATE','C',FALSE,FALSE),
 (500,'Revenue','Room Revenue','FIN','Room Revenue','C',FALSE,TRUE),
 (510,'Revenue','Upselling Room Revenue','FIN','Upselling Room Revenue','C',FALSE,FALSE),
 (520,'Revenue','Food & Beverage','FIN','Food & Beverage','C',FALSE,FALSE),
 (530,'Revenue','Spa','FIN','Spa','C',FALSE,FALSE),
 (540,'Revenue','Gift Shop','FIN','Gift Shop','C',FALSE,FALSE),
 (550,'Revenue','Tours & Activities','FIN','Tours & Activities','C',FALSE,FALSE),
 (560,'Revenue','Telephone & Internet','FIN','Telephone & Internet','C',FALSE,FALSE),
 (570,'Revenue','Laundry','FIN','Laundry','C',FALSE,FALSE),
 (580,'Revenue','Other Income','FIN','Other Income','C',FALSE,FALSE),
 (730,'Revenue','Taxes','FIN','Taxes','C',FALSE,FALSE),
 (740,'Revenue','Other revenue (codes not mapped)','FIN','Other revenue (codes not mapped)','C',FALSE,FALSE),
 (750,'Revenue','Total Revenue','MGR','TOTAL_REVENUE','C',FALSE,TRUE),
 (760,'Payments','Payments','MGR','PAYMENT','C',FALSE,FALSE),
 (770,'Payments','Refunds & paid-outs (not revenue)','FIN','Refunds & paid-outs (not revenue)','C',FALSE,FALSE),
 (780,'Payments','Maximum Revenue','MGR','MAX_REVENUE_ALL_ROOMS','C',FALSE,FALSE),
 (790,'Tomorrow','Arrival Persons for Tomorrow','MGR','ARRIVAL_PERSONS_TOMORROW','I',TRUE,FALSE),
 (800,'Tomorrow','Departure Rooms for Tomorrow','MGR','DEPARTURE_ROOMS_TOMORROW','I',TRUE,FALSE),
 (810,'Tomorrow','Departure Persons for Tomorrow','MGR','DEPARTURE_PERSONS_TOMORROW','I',TRUE,FALSE),
 (820,'Tomorrow','Individual Room Revenue','MGR','FIT_ROOM_REVENUE','C',TRUE,FALSE),
 (830,'Tomorrow','% Rooms Occupied for Tomorrow','MGR','OCC_PERC_TOMORROW','P',TRUE,FALSE)
) v(line_order, section, label, source, key, fmt, day_only, bold)
WHERE NOT EXISTS (SELECT 1 FROM hotel.flash_layout);

-- LIVE values built straight from OPERA tables (hotel.build_live_flash, sql 09b). Same shape as the XML tables.
CREATE TABLE IF NOT EXISTS hotel.flash_mgr_live (
  business_date DATE NOT NULL, code TEXT NOT NULL, period TEXT NOT NULL, yr INT NOT NULL, amount NUMERIC,
  built_at TIMESTAMP DEFAULT now(), PRIMARY KEY (business_date, code, period, yr));
CREATE TABLE IF NOT EXISTS hotel.flash_fin_live (
  business_date DATE NOT NULL, trx_code TEXT NOT NULL, description TEXT, trx_type TEXT,
  period TEXT NOT NULL, yr INT NOT NULL, amount NUMERIC, built_at TIMESTAMP DEFAULT now(),
  PRIMARY KEY (business_date, trx_code, period, yr));

-- What the flash shows: OPERA's own exported report for a date when it was loaded, otherwise the live values
-- The flash shows OPERA's own Manager Report / Financial Department Codes (imported XML).
-- For a date with no imported report the live build fills in while flash_live_fallback = 1 (kept on while the
-- live build is being fixed - 25 Nov 2026 check: 27 lines match, 19 differ). Set to 0 to show only imported reports.
INSERT INTO hotel.forecast_settings (setting, value, note)
VALUES ('flash_live_fallback', '1', 'Manager Flash: 0 = only OPERA''s imported report; 1 = live build when no report was imported')
ON CONFLICT (setting) DO NOTHING;

CREATE OR REPLACE VIEW hotel.v_flash_mgr_all AS
SELECT business_date, code, period, yr, amount, 'OPERA report' AS source FROM hotel.flash_mgr
UNION ALL
SELECT l.business_date, l.code, l.period, l.yr, l.amount, 'Live' FROM hotel.flash_mgr_live l
WHERE NOT EXISTS (SELECT 1 FROM hotel.flash_mgr x WHERE x.business_date = l.business_date)
  AND COALESCE((SELECT value FROM hotel.forecast_settings WHERE setting = 'flash_live_fallback'), '0') = '1';
CREATE OR REPLACE VIEW hotel.v_flash_fin_all AS
SELECT business_date, trx_code, description, trx_type, period, yr, amount, 'OPERA report' AS source FROM hotel.flash_fin
UNION ALL
SELECT l.business_date, l.trx_code, l.description, l.trx_type, l.period, l.yr, l.amount, 'Live' FROM hotel.flash_fin_live l
WHERE NOT EXISTS (SELECT 1 FROM hotel.flash_fin x WHERE x.business_date = l.business_date)
  AND COALESCE((SELECT value FROM hotel.forecast_settings WHERE setting = 'flash_live_fallback'), '0') = '1';

-- Revenue by flash line per date/period/year (payments excluded; refunds kept as a memo line)
CREATE OR REPLACE VIEW hotel.v_flash_fin_lines AS
SELECT f.business_date, f.period, f.yr,
       COALESCE(m.flash_line, CASE WHEN f.trx_code ~ '^8' THEN 'Taxes' ELSE 'Other revenue (codes not mapped)' END) AS flash_line,
       SUM(f.amount) AS amount
FROM hotel.v_flash_fin_all f LEFT JOIN hotel.flash_revenue_map m ON m.trx_code = f.trx_code
WHERE f.trx_type = 'REVENUE' OR m.flash_line = 'Refunds & paid-outs (not revenue)'
GROUP BY 1, 2, 3, 4;

-- The flash, one row per business date and line (DAY / MTD / YTD, this year and last year)
CREATE OR REPLACE VIEW reporting.v_flash AS
WITH v AS (
  SELECT m.business_date, l.line_order, m.period, m.yr, m.amount
  FROM hotel.flash_layout l JOIN hotel.v_flash_mgr_all m ON l.source = 'MGR' AND m.code = l.key
  UNION ALL
  SELECT f.business_date, l.line_order, f.period, f.yr, f.amount
  FROM hotel.flash_layout l JOIN hotel.v_flash_fin_lines f ON l.source = 'FIN' AND f.flash_line = l.key
  UNION ALL   -- In-House Paying Guests = adults less complimentary and house-use adults (as OPERA's flash)
  SELECT m.business_date, 120, m.period, m.yr,
         SUM(CASE m.code WHEN 'ADULTS_IN_HOUSE' THEN m.amount ELSE -m.amount END)
  FROM hotel.v_flash_mgr_all m WHERE m.code IN ('ADULTS_IN_HOUSE', 'COMP_ADULTS', 'HOUSE_USE_ADULTS')
  GROUP BY 1, 3, 4),
d AS (SELECT DISTINCT business_date FROM hotel.v_flash_mgr_all)
SELECT d.business_date, l.line_order, l.section, l.label, l.fmt, l.bold, l.day_only,
       SUM(v.amount) FILTER (WHERE v.period = 'DAY' AND v.yr = 0) AS day_ty,
       SUM(v.amount) FILTER (WHERE v.period = 'MTD' AND v.yr = 0 AND NOT l.day_only) AS mtd_ty,
       SUM(v.amount) FILTER (WHERE v.period = 'YTD' AND v.yr = 0 AND NOT l.day_only) AS ytd_ty,
       SUM(v.amount) FILTER (WHERE v.period = 'DAY' AND v.yr = 1) AS day_ly,
       SUM(v.amount) FILTER (WHERE v.period = 'MTD' AND v.yr = 1 AND NOT l.day_only) AS mtd_ly,
       SUM(v.amount) FILTER (WHERE v.period = 'YTD' AND v.yr = 1 AND NOT l.day_only) AS ytd_ly
FROM d CROSS JOIN hotel.flash_layout l
LEFT JOIN v ON v.business_date = d.business_date AND v.line_order = l.line_order
GROUP BY d.business_date, l.line_order, l.section, l.label, l.fmt, l.bold, l.day_only;

-- Check: revenue lines vs OPERA Total Revenue (should be 0.00 for every date). v9.2.1: OPERA's Total Revenue includes
-- the refund codes (revenue type in OPERA) that the flash shows apart as "Refunds & paid-outs (not revenue)", so that
-- memo line is added back here - before, every refund showed as a difference.
CREATE OR REPLACE VIEW reporting.v_flash_check AS
SELECT t.business_date,
       t.day_ty - s.day_ty AS day_difference, t.mtd_ty - s.mtd_ty AS mtd_difference, t.ytd_ty - s.ytd_ty AS ytd_difference
FROM reporting.v_flash t
JOIN (SELECT business_date, SUM(COALESCE(day_ty, 0)) day_ty, SUM(COALESCE(mtd_ty, 0)) mtd_ty, SUM(COALESCE(ytd_ty, 0)) ytd_ty
      FROM reporting.v_flash
      WHERE (section = 'Revenue' AND label <> 'Total Revenue') OR label = 'Refunds & paid-outs (not revenue)'
      GROUP BY 1) s ON s.business_date = t.business_date
WHERE t.label = 'Total Revenue';

-- Revenue codes landing in "Other revenue (codes not mapped)" - add them to hotel.flash_revenue_map
CREATE OR REPLACE VIEW reporting.v_flash_unmapped AS
SELECT f.business_date, f.trx_code, MAX(f.description) AS description,
       SUM(f.amount) FILTER (WHERE f.period = 'DAY' AND f.yr = 0) AS day_amount,
       SUM(f.amount) FILTER (WHERE f.period = 'MTD' AND f.yr = 0) AS mtd_amount,
       SUM(f.amount) FILTER (WHERE f.period = 'YTD' AND f.yr = 0) AS ytd_amount
FROM hotel.v_flash_fin_all f LEFT JOIN hotel.flash_revenue_map m ON m.trx_code = f.trx_code
WHERE f.trx_type = 'REVENUE' AND m.trx_code IS NULL AND f.trx_code !~ '^8'
GROUP BY 1, 2 HAVING SUM(ABS(f.amount)) <> 0;

GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO metabase_user;
