-- =====================================================================
-- OPERA Analytics v9 - Step 0: warehouse foundation (schemas and refresh settings)
-- Run by the setup wizard (stage 3) as postgres in database opera_analytics. Safe to run more than once.
-- (8.x installs created these by hand; nothing here changes an existing install.)
-- =====================================================================
CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS hotel;
CREATE SCHEMA IF NOT EXISTS reporting;
CREATE SCHEMA IF NOT EXISTS audit;
CREATE SCHEMA IF NOT EXISTS administration;

CREATE TABLE IF NOT EXISTS administration.refresh_settings (
  setting_name  TEXT PRIMARY KEY,
  setting_value TEXT NOT NULL,
  note          TEXT,
  updated_at    TIMESTAMP DEFAULT now()
);
INSERT INTO administration.refresh_settings (setting_name, setting_value, note) VALUES
  ('automatic_refresh_enabled', 'true', 'true / false: the scheduled task loads OPERA data'),
  ('refresh_interval_minutes',  '15',   '15, 30, 60 or 1440 (once a day)'),
  ('daily_load_hour',           '6',    'hour of the full daily load (0-23)')
ON CONFLICT (setting_name) DO NOTHING;
