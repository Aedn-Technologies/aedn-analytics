-- =====================================================================
-- OPERA Analytics - Step 1: verify PostgreSQL and finish account setup
-- Run in pgAdmin 4 > opera_analytics > Query Tool, connected as postgres.
-- Safe to run more than once.
-- =====================================================================

-- 1A. Verify the foundation (expect 5 schemas and 3 settings)
SELECT current_database(), current_user, version();

SELECT schema_name FROM information_schema.schemata
WHERE schema_name IN ('staging','hotel','reporting','audit','administration')
ORDER BY schema_name;

SELECT setting_name, setting_value FROM administration.refresh_settings ORDER BY 1;

-- 1B. Roles (created without passwords here; set passwords in 1C)
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'opera_etl')     THEN CREATE ROLE opera_etl LOGIN;     END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN CREATE ROLE metabase_user LOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_app')  THEN CREATE ROLE metabase_app LOGIN;  END IF;
END $$;

-- opera_etl: loads data, owns the warehouse tables it creates
GRANT CONNECT ON DATABASE opera_analytics TO opera_etl;
GRANT USAGE, CREATE ON SCHEMA staging, hotel, reporting, audit TO opera_etl;
GRANT USAGE ON SCHEMA administration TO opera_etl;
GRANT SELECT ON ALL TABLES IN SCHEMA administration TO opera_etl;

-- metabase_user: read-only, sees only cleaned and reporting data (never staging)
GRANT CONNECT ON DATABASE opera_analytics TO metabase_user;
GRANT USAGE ON SCHEMA hotel, reporting TO metabase_user;
GRANT SELECT ON ALL TABLES IN SCHEMA hotel, reporting TO metabase_user;
ALTER DEFAULT PRIVILEGES FOR ROLE opera_etl IN SCHEMA hotel, reporting GRANT SELECT ON TABLES TO metabase_user;

-- 1C. Property settings used for occupancy (edit the values!)
CREATE TABLE IF NOT EXISTS administration.property_settings (
  resort          VARCHAR(20) PRIMARY KEY,   -- OPERA resort code, e.g. as shown in BUSINESSDATE
  property_name   TEXT,
  total_rooms     INTEGER NOT NULL,          -- physical rooms available to sell
  updated_at      TIMESTAMP DEFAULT now()
);
GRANT SELECT ON administration.property_settings TO opera_etl, metabase_user;
GRANT INSERT, UPDATE ON administration.property_settings TO opera_etl;   -- v9: rooms to sell come from the setup wizard
GRANT USAGE ON SCHEMA administration TO metabase_user;

-- Replace RESORT_CODE and 000 with your values, then run:
-- INSERT INTO administration.property_settings (resort, property_name, total_rooms)
-- VALUES ('RESORT_CODE', 'Property name', 000)
-- ON CONFLICT (resort) DO UPDATE SET total_rooms = EXCLUDED.total_rooms, updated_at = now();

-- =====================================================================
-- 1D. Run these ONE AT A TIME, typing your own passwords (never share them):
--   ALTER ROLE opera_etl     PASSWORD 'your-strong-password-1';
--   ALTER ROLE metabase_user PASSWORD 'your-strong-password-2';
--   ALTER ROLE metabase_app  PASSWORD 'your-strong-password-3';
--
-- 1E. Metabase's own application database. CREATE DATABASE must run ON ITS OWN
--     (highlight just this line and press F5):
--   CREATE DATABASE metabase_app_db OWNER metabase_app ENCODING 'UTF8' TEMPLATE template0;
-- =====================================================================

-- 1F. Confirm
SELECT rolname, rolcanlogin FROM pg_roles
WHERE rolname IN ('opera_etl','metabase_user','metabase_app') ORDER BY 1;
