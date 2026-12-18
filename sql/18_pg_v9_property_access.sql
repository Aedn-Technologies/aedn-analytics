-- OPERA Analytics v9: property filter for the reports (applied by build_forecast.py after the other SQL files).
--
-- Every warehouse table carries a resort column. With ONE property nothing changes (same as 8.x).
-- With SEVERAL properties, the reports must never mix them unless "All properties" is chosen:
--   * each Metabase database connection sets app.property (JDBC option  options=-c app.property=<code>);
--     the "All properties" connection leaves it empty;
--   * row-level security on every table with a resort column keeps only that property's rows when app.property
--     is set (Metabase connections, Print portal and morning-pack PDFs); loads never set it and see everything;
--   * views run with the reader's rights (security_invoker, PostgreSQL 15+), so the same filter applies through
--     every view, and the report SQL itself needs no change.
-- Re-run safe: the block below switches the filter on or off from hotel.properties.

SET client_min_messages = warning;

DO $$
DECLARE
  r record;
  multi BOOLEAN := (SELECT COUNT(*) FROM hotel.properties WHERE active) > 1;
  pg15 BOOLEAN := current_setting('server_version_num')::int >= 150000;
BEGIN
  IF multi AND NOT pg15 THEN
    RAISE EXCEPTION 'Several properties need PostgreSQL 15 or later (this server: %)', current_setting('server_version');
  END IF;

  FOR r IN
    SELECT c.table_schema AS s, c.table_name AS t
    FROM information_schema.columns c
    JOIN information_schema.tables tb USING (table_schema, table_name)
    WHERE c.column_name = 'resort' AND tb.table_type = 'BASE TABLE'
      AND c.table_schema IN ('hotel', 'reporting', 'staging')
      AND (c.table_schema, c.table_name) <> ('hotel', 'properties')   -- shared settings, never filtered
  LOOP
    EXECUTE format('DROP POLICY IF EXISTS v9_property ON %I.%I', r.s, r.t);
    IF multi THEN
      EXECUTE format('CREATE POLICY v9_property ON %I.%I USING (hotel.current_property() IS NULL '
                     'OR resort = hotel.current_property())', r.s, r.t);
      EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY', r.s, r.t);
      -- FORCE: the loader account owns the tables; its PDFs (Print portal, morning pack) set app.property too.
      -- Loads never set it, so they still see and write every property.
      EXECUTE format('ALTER TABLE %I.%I FORCE ROW LEVEL SECURITY', r.s, r.t);
    ELSE
      EXECUTE format('ALTER TABLE %I.%I NO FORCE ROW LEVEL SECURITY', r.s, r.t);
      EXECUTE format('ALTER TABLE %I.%I DISABLE ROW LEVEL SECURITY', r.s, r.t);
    END IF;
  END LOOP;

  IF pg15 THEN
    FOR r IN SELECT schemaname AS s, viewname AS v FROM pg_views WHERE schemaname IN ('hotel', 'reporting') LOOP
      EXECUTE format('ALTER VIEW %I.%I SET (security_invoker = %s)', r.s, r.v, CASE WHEN multi THEN 'true' ELSE 'false' END);
    END LOOP;
  END IF;

  -- views now read with the reader's rights: the reports account needs read access to what they read
  -- (no guest data anywhere in the warehouse; the filter above still applies)
  IF multi AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metabase_user') THEN
    GRANT USAGE ON SCHEMA staging TO metabase_user;
    GRANT SELECT ON ALL TABLES IN SCHEMA staging TO metabase_user;
    IF to_regnamespace('audit') IS NOT NULL THEN
      GRANT USAGE ON SCHEMA audit TO metabase_user;
      GRANT SELECT ON ALL TABLES IN SCHEMA audit TO metabase_user;
    END IF;
  END IF;
END $$;
