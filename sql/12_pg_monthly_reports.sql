-- =====================================================================
-- OPERA Analytics - Monthly report set
-- Paid Room Nights by Region (with budget input), Room Nights by Country (LATAM, Europe ...),
-- Paid Occupancy by Source (fiscal-year grid), Room Category Performance, Upgrades by Source,
-- USA Guest Origin by State.
-- All figures come from OPERA's night-audit statistics (RESERVATION_STAT_DAILY): paid room nights
-- exclude complimentary and house-use rooms, revenue is OPERA's posted room revenue.
-- Applied by build_forecast.py (safe to re-run).
-- =====================================================================

-- Guest state is recorded by OPERA's night audit; extract_stat_daily.py fills it (reload history once).
ALTER TABLE staging.opera_reservation_stat_daily ADD COLUMN IF NOT EXISTS state TEXT,
  ADD COLUMN IF NOT EXISTS rate_amount NUMERIC;

-- ---------------------------------------------------------------------
-- TRUE REVENUE (agreed with the accountant, 27 Nov 2026; checked against the October 2026 workbook):
--   for each paid night = the nightly rate (it includes the $4 GCT per room per night),
--   except untaxed rate codes, where it is OPERA's posted room revenue.
-- Untaxed rate codes are a setting - add new ones there (comma-separated), no new version needed:
--   UPDATE hotel.forecast_settings SET value = 'GRP26NET20,NEWCODE' WHERE setting = 'untaxed_rate_codes';
-- ---------------------------------------------------------------------
INSERT INTO hotel.forecast_settings VALUES
  ('untaxed_rate_codes', 'GRP26NET20', 'Rate codes with no $4 GCT: True Revenue = posted room revenue (comma-separated)')
ON CONFLICT DO NOTHING;

-- ---------------------------------------------------------------------
-- Country names and report groups (edit freely; codes as OPERA stores them, 2 or 3 letters)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS hotel.country_names (country_code TEXT PRIMARY KEY, country_name TEXT NOT NULL);
INSERT INTO hotel.country_names VALUES
 ('US','United States'),('USA','United States'),('CA','Canada'),('CAN','Canada'),('JM','Jamaica'),('JAM','Jamaica'),
 ('GB','United Kingdom'),('UK','United Kingdom'),('GBR','United Kingdom'),('DE','Germany'),('DEU','Germany'),
 ('FR','France'),('FRA','France'),('IT','Italy'),('ITA','Italy'),('ES','Spain'),('ESP','Spain'),
 ('NL','Netherlands'),('NLD','Netherlands'),('BE','Belgium'),('BEL','Belgium'),('CH','Switzerland'),('CHE','Switzerland'),
 ('AT','Austria'),('AUT','Austria'),('IE','Ireland'),('IRL','Ireland'),('SE','Sweden'),('SWE','Sweden'),
 ('NO','Norway'),('NOR','Norway'),('DK','Denmark'),('DNK','Denmark'),('FI','Finland'),('FIN','Finland'),
 ('PT','Portugal'),('PRT','Portugal'),('PL','Poland'),('POL','Poland'),('CZ','Czech Republic'),('CZE','Czech Republic'),
 ('GR','Greece'),('GRC','Greece'),('HU','Hungary'),('HUN','Hungary'),('RU','Russia'),('RUS','Russia'),
 ('UA','Ukraine'),('UKR','Ukraine'),('LU','Luxembourg'),('LUX','Luxembourg'),('IS','Iceland'),('ISL','Iceland'),
 ('RO','Romania'),('ROU','Romania'),('HR','Croatia'),('HRV','Croatia'),('SK','Slovakia'),('SVK','Slovakia'),
 ('SI','Slovenia'),('SVN','Slovenia'),('BG','Bulgaria'),('BGR','Bulgaria'),('RS','Serbia'),('SRB','Serbia'),
 ('MT','Malta'),('MLT','Malta'),('CY','Cyprus'),('CYP','Cyprus'),('EE','Estonia'),('EST','Estonia'),
 ('LV','Latvia'),('LVA','Latvia'),('LT','Lithuania'),('LTU','Lithuania'),
 ('MX','Mexico'),('MEX','Mexico'),('AR','Argentina'),('ARG','Argentina'),('BR','Brazil'),('BRA','Brazil'),
 ('CL','Chile'),('CHL','Chile'),('CO','Colombia'),('COL','Colombia'),('PE','Peru'),('PER','Peru'),
 ('VE','Venezuela'),('VEN','Venezuela'),('EC','Ecuador'),('ECU','Ecuador'),('UY','Uruguay'),('URY','Uruguay'),
 ('PY','Paraguay'),('PRY','Paraguay'),('BO','Bolivia'),('BOL','Bolivia'),('CR','Costa Rica'),('CRI','Costa Rica'),
 ('PA','Panama'),('PAN','Panama'),('GT','Guatemala'),('GTM','Guatemala'),('HN','Honduras'),('HND','Honduras'),
 ('SV','El Salvador'),('SLV','El Salvador'),('NI','Nicaragua'),('NIC','Nicaragua'),('DO','Dominican Republic'),
 ('DOM','Dominican Republic'),('CU','Cuba'),('CUB','Cuba'),
 ('AU','Australia'),('AUS','Australia'),('NZ','New Zealand'),('NZL','New Zealand'),('JP','Japan'),('JPN','Japan'),
 ('CN','China'),('CHN','China'),('IN','India'),('IND','India'),('ZA','South Africa'),('ZAF','South Africa'),
 ('TT','Trinidad and Tobago'),('TTO','Trinidad and Tobago'),('BS','Bahamas'),('BHS','Bahamas'),
 ('BB','Barbados'),('BRB','Barbados'),('KY','Cayman Islands'),('CYM','Cayman Islands'),('PR','Puerto Rico'),('PRI','Puerto Rico')
ON CONFLICT (country_code) DO NOTHING;

-- Groups shown by "Room Nights by Country". LATAM = Mexico, Central and South America, Spanish-speaking Caribbean.
CREATE TABLE IF NOT EXISTS hotel.country_group (country_code TEXT, group_name TEXT, PRIMARY KEY (country_code, group_name));
INSERT INTO hotel.country_group
SELECT c, 'LATAM' FROM unnest(ARRAY['MX','MEX','AR','ARG','BR','BRA','CL','CHL','CO','COL','PE','PER','VE','VEN','EC','ECU',
  'UY','URY','PY','PRY','BO','BOL','CR','CRI','PA','PAN','GT','GTM','HN','HND','SV','SLV','NI','NIC','DO','DOM','CU','CUB']) c
ON CONFLICT DO NOTHING;
INSERT INTO hotel.country_group SELECT country_code, 'EUROPE' FROM hotel.region_map WHERE region = 'Europe'
ON CONFLICT DO NOTHING;
INSERT INTO hotel.country_group SELECT c, 'EUROPE' FROM unnest(ARRAY['LU','LUX','IS','ISL','RO','ROU','HR','HRV','SK','SVK',
  'SI','SVN','BG','BGR','RS','SRB','MT','MLT','CY','CYP','EE','EST','LV','LVA','LT','LTU']) c
ON CONFLICT DO NOTHING;
INSERT INTO hotel.country_group SELECT c, 'CARIBBEAN' FROM unnest(ARRAY['JM','JAM','TT','TTO','BS','BHS','BB','BRB','KY','CYM',
  'DO','DOM','CU','CUB','PR','PRI']) c
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS hotel.us_states (state_code TEXT PRIMARY KEY, state_name TEXT NOT NULL);
INSERT INTO hotel.us_states VALUES
 ('AK','Alaska'),('AL','Alabama'),('AR','Arkansas'),('AZ','Arizona'),('CA','California'),('CO','Colorado'),('CT','Connecticut'),
 ('DC','District of Columbia'),('DE','Delaware'),('FL','Florida'),('GA','Georgia'),('HI','Hawaii'),('IA','Iowa'),('ID','Idaho'),
 ('IL','Illinois'),('IN','Indiana'),('KS','Kansas'),('KY','Kentucky'),('LA','Louisiana'),('MA','Massachusetts'),('MD','Maryland'),
 ('ME','Maine'),('MI','Michigan'),('MN','Minnesota'),('MO','Missouri'),('MS','Mississippi'),('MT','Montana'),
 ('NC','North Carolina'),('ND','North Dakota'),('NE','Nebraska'),('NH','New Hampshire'),('NJ','New Jersey'),('NM','New Mexico'),
 ('NV','Nevada'),('NY','New York'),('OH','Ohio'),('OK','Oklahoma'),('OR','Oregon'),('PA','Pennsylvania'),('PR','Puerto Rico'),
 ('RI','Rhode Island'),('SC','South Carolina'),('SD','South Dakota'),('TN','Tennessee'),('TX','Texas'),('UT','Utah'),
 ('VA','Virginia'),('VT','Vermont'),('WA','Washington'),('WI','Wisconsin'),('WV','West Virginia'),('WY','Wyoming'),
 ('VI','US Virgin Islands'),('GU','Guam')
ON CONFLICT (state_code) DO NOTHING;

-- ---------------------------------------------------------------------
-- Budget by region - entered by finance (not in OPERA). Loaded from config\budget_region.csv by
-- budget_region.py; reports show budget columns blank until entered.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS hotel.budget_region_monthly (
  resort TEXT NOT NULL, month DATE NOT NULL, region TEXT NOT NULL,
  budget_paid_room_nights NUMERIC, loaded_at TIMESTAMP DEFAULT now(),
  PRIMARY KEY (resort, month, region));

-- ---------------------------------------------------------------------
-- Monthly mix: paid room nights and room revenue by month, region, country, state, booking source,
-- room type booked and stayed. Rebuilt by reporting.refresh_monthly_tables() after each daily load.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS reporting.rpt_monthly_mix (
  resort TEXT, month DATE, fy_start DATE, region TEXT, country TEXT, state TEXT, category TEXT, source_name TEXT,
  room_type TEXT, booked_type TEXT, paid_room_nights NUMERIC, room_nights NUMERIC, room_revenue NUMERIC);
ALTER TABLE reporting.rpt_monthly_mix ADD COLUMN IF NOT EXISTS true_revenue NUMERIC;
CREATE INDEX IF NOT EXISTS ix_rpt_monthly_mix ON reporting.rpt_monthly_mix (month);

CREATE OR REPLACE FUNCTION reporting.refresh_monthly_tables() RETURNS TEXT LANGUAGE plpgsql AS $fn$
DECLARE n INT;
        v_untaxed TEXT[] := string_to_array(regexp_replace(COALESCE(hotel.setting('untaxed_rate_codes'), ''), '\s', '', 'g'), ',');
BEGIN
  DELETE FROM reporting.rpt_monthly_mix;   -- DELETE, not TRUNCATE: open dashboards keep reading the old rows until this run commits (no lock-outs or deadlocks)
  INSERT INTO reporting.rpt_monthly_mix (resort, month, fy_start, region, country, state, category, source_name, room_type,
                                         booked_type, paid_room_nights, room_nights, room_revenue, true_revenue)
  WITH b AS (
    SELECT s.*, UPPER(TRIM(COALESCE(s.country, s.nationality))) AS cc, rm.region AS g_region,
           s.allotment_header_id IS NOT NULL AS g_is_group
    FROM staging.opera_reservation_stat_daily s
    LEFT JOIN hotel.region_map rm ON rm.country_code = UPPER(TRIM(COALESCE(s.country, s.nationality))))
  SELECT b.resort, date_trunc('month', b.business_date)::date, hotel.fy_start(b.business_date::date),
         CASE WHEN b.g_region IN ('USA', 'Canada', 'Europe', 'Jamaica') THEN b.g_region ELSE 'Other' END,
         COALESCE(b.cc, '-'), NULLIF(UPPER(TRIM(b.state)), ''),
         CASE WHEN b.g_is_group AND COALESCE(sc.groups_override, TRUE) THEN 'Groups'
              WHEN sc.category IS NULL THEN 'Other (' || COALESCE(b.source_code, 'no code') || ')'
              ELSE sc.category END,
         COALESCE(ag.account_name, co.account_name, sp.account_name, sc.description, b.source_code, 'Unknown'),
         COALESCE(b.room_category, '?'), b.booked_room_category,
         SUM(CASE WHEN COALESCE(b.complimentary_yn, 'N') <> 'Y' AND COALESCE(b.house_use_yn, 'N') <> 'Y'
                  THEN COALESCE(b.nights, 0) ELSE 0 END),
         SUM(COALESCE(b.nights, 0)), SUM(COALESCE(b.room_revenue, 0)),
         SUM(CASE WHEN COALESCE(b.complimentary_yn, 'N') <> 'Y' AND COALESCE(b.house_use_yn, 'N') <> 'Y'
                   AND COALESCE(b.nights, 0) > 0
                  THEN CASE WHEN b.rate_code = ANY(v_untaxed) OR b.rate_amount IS NULL
                            THEN COALESCE(b.room_revenue, 0) ELSE b.rate_amount END
                  ELSE 0 END)
  FROM b
  LEFT JOIN hotel.source_category_map sc ON sc.source_code = b.source_code
  LEFT JOIN hotel.v_account ag ON ag.account_id = b.agent_id
  LEFT JOIN hotel.v_account co ON co.account_id = b.company_id
  LEFT JOIN hotel.v_account sp ON sp.account_id = b.source_prof_id
  GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10;
  GET DIAGNOSTICS n = ROW_COUNT;
  ANALYZE reporting.rpt_monthly_mix;
  RETURN format('monthly report table: %s rows', n);
END $fn$;

-- Available room nights per month (rooms in service x nights, from the night audit)
CREATE OR REPLACE VIEW reporting.v_rpt_month_capacity AS
SELECT resort, date_trunc('month', business_date)::date AS month, hotel.fy_start(business_date) AS fy_start,
       SUM(total_rooms) AS available_room_nights, SUM(paid_rooms) AS paid_room_nights
FROM hotel.daily_actuals GROUP BY 1, 2, 3;

CREATE OR REPLACE VIEW reporting.v_rpt_budget_region AS
SELECT resort, month, hotel.fy_start(month) AS fy_start, region, budget_paid_room_nights
FROM hotel.budget_region_monthly;

-- Rooms per room type (current room list; pseudo rooms and meeting rooms excluded)
CREATE OR REPLACE VIEW reporting.v_rpt_room_type_count AS
SELECT resort, room_category AS room_type, COUNT(*) AS rooms
FROM staging.opera_rooms
WHERE COALESCE(pseudo_yn, 'N') <> 'Y' AND COALESCE(meetingroom_yn, 'N') <> 'Y'
GROUP BY 1, 2;

CREATE OR REPLACE VIEW reporting.v_rpt_untaxed_codes AS
SELECT trim(c) AS rate_code FROM unnest(string_to_array(COALESCE(hotel.setting('untaxed_rate_codes'), ''), ',')) c
WHERE trim(c) <> '';
CREATE OR REPLACE VIEW reporting.v_rpt_country_names AS SELECT * FROM hotel.country_names;
CREATE OR REPLACE VIEW reporting.v_rpt_country_group AS SELECT * FROM hotel.country_group;
CREATE OR REPLACE VIEW reporting.v_rpt_us_states AS SELECT * FROM hotel.us_states;

GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO metabase_user;
