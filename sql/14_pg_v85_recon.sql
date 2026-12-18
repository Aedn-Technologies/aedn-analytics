-- OPERA Analytics group reconciliation reviews and commission (entered by Finance / Accounting in the
-- Print portal, with the user's Metabase login). OPERA is never written to: these tables live in Analytics only.
-- Every entry keeps who and when; a second person verifies. Rows are never deleted, only superseded.

CREATE TABLE IF NOT EXISTS hotel.group_recon_reviews (
  review_id         BIGSERIAL PRIMARY KEY,
  resort            TEXT NOT NULL,
  allotment_header_id BIGINT NOT NULL,
  block_code        TEXT,
  status            TEXT NOT NULL CHECK (status IN ('Reconciled', 'Query', 'Adjustment needed')),
  agreed_amount     NUMERIC(14,2),
  reference         TEXT,
  note              TEXT,
  opera_charges     NUMERIC(14,2),          -- OPERA's figures at the moment of the review
  opera_payments    NUMERIC(14,2),
  opera_city_ledger NUMERIC(14,2),
  opera_balance     NUMERIC(14,2),
  entered_by        TEXT NOT NULL,
  entered_at        TIMESTAMP NOT NULL DEFAULT now(),
  verify_result     TEXT CHECK (verify_result IN ('Verified', 'Rejected')),
  verify_note       TEXT,
  verified_by       TEXT,
  verified_at       TIMESTAMP,
  superseded        BOOLEAN NOT NULL DEFAULT false,
  CHECK (verified_by IS NULL OR verified_by <> entered_by));
CREATE INDEX IF NOT EXISTS ix_recon_block ON hotel.group_recon_reviews (resort, allotment_header_id, superseded);

-- OPERA's figures per block, refreshed hourly by extract_group_recon.py (and per block on demand in the portal),
-- so the portal and the report open at once instead of reading every folio live.
CREATE TABLE IF NOT EXISTS hotel.group_recon_figures (
  resort TEXT NOT NULL, allotment_header_id BIGINT NOT NULL, block_code TEXT, block_name TEXT, opera_status TEXT,
  arrival DATE, departure DATE, has_master TEXT, members INT, gs_nights NUMERIC, gs_room_rev NUMERIC(14,2),
  gs_pkg_rev NUMERIC(14,2), charges NUMERIC(14,2), payments NUMERIC(14,2), city_ledger NUMERIC(14,2),
  master_balance NUMERIC(14,2), member_balance NUMERIC(14,2), ar_invoices INT, ar_closed INT, balance NUMERIC(14,2),
  flags TEXT, refreshed_at TIMESTAMP NOT NULL DEFAULT now(), PRIMARY KEY (resort, allotment_header_id));
CREATE INDEX IF NOT EXISTS ix_recon_fig_dates ON hotel.group_recon_figures (departure, arrival);

-- Commission percentage agreed per rate code or per travel agent (the booking engine calculates the real amount;
-- these rules give the expected figure in Net Rate). basis: 'net' = room + package excl. tax, 'room' = room only,
-- 'gross' = incl. room tax.
CREATE TABLE IF NOT EXISTS hotel.commission_rules (
  rule_id     BIGSERIAL PRIMARY KEY,
  resort      TEXT NOT NULL,
  rule_type   TEXT NOT NULL CHECK (rule_type IN ('rate_code', 'agent')),
  rule_key    TEXT NOT NULL,                  -- rate code, or OPERA travel-agent profile id
  rule_label  TEXT,                           -- agent name for agent rules (a business, not a guest)
  percent     NUMERIC(6,3) NOT NULL CHECK (percent >= 0 AND percent <= 100),
  basis       TEXT NOT NULL DEFAULT 'net' CHECK (basis IN ('net', 'room', 'gross')),
  valid_from  DATE NOT NULL,
  valid_to    DATE,
  note        TEXT,
  entered_by  TEXT NOT NULL,
  entered_at  TIMESTAMP NOT NULL DEFAULT now(),
  verified_by TEXT,
  verified_at TIMESTAMP,
  ended_by    TEXT,
  ended_at    TIMESTAMP,
  CHECK (verified_by IS NULL OR verified_by <> entered_by));

-- Commission lines confirmed by Accounting (from the online booking engine), and their payment.
CREATE TABLE IF NOT EXISTS hotel.commission_statements (
  line_id        BIGSERIAL PRIMARY KEY,
  resort         TEXT NOT NULL,
  booking_ref    TEXT NOT NULL,               -- booking engine or OPERA confirmation number
  resv_name_id   BIGINT,                      -- matched OPERA reservation (anonymous id), if found
  agent_name     TEXT,                        -- travel agency (a business)
  agent_id       BIGINT,
  arrival        DATE,
  nights         INT,
  revenue        NUMERIC(14,2),               -- revenue the commission is calculated on, as the booking engine shows
  percent        NUMERIC(6,3),
  commission     NUMERIC(14,2) NOT NULL,
  source         TEXT NOT NULL DEFAULT 'booking engine',
  status         TEXT NOT NULL DEFAULT 'Confirmed' CHECK (status IN ('Confirmed', 'Disputed', 'Paid', 'Cancelled')),
  note           TEXT,
  entered_by     TEXT NOT NULL,
  entered_at     TIMESTAMP NOT NULL DEFAULT now(),
  paid_date      DATE,
  paid_reference TEXT,
  paid_by        TEXT,
  paid_at        TIMESTAMP,
  changed_by     TEXT,
  changed_at     TIMESTAMP);
CREATE UNIQUE INDEX IF NOT EXISTS ux_commission_line ON hotel.commission_statements (resort, booking_ref, source)
  WHERE status <> 'Cancelled';

-- Who did what, for the audit trail (every insert / change made from the portal).
CREATE TABLE IF NOT EXISTS hotel.finance_entry_log (
  log_id     BIGSERIAL PRIMARY KEY,
  at         TIMESTAMP NOT NULL DEFAULT now(),
  user_email TEXT NOT NULL,
  area       TEXT NOT NULL,
  action     TEXT NOT NULL,
  ref        TEXT,
  detail     TEXT);

CREATE OR REPLACE VIEW reporting.v_group_recon_status AS
SELECT r.resort, r.allotment_header_id, r.block_code, r.status, r.agreed_amount, r.reference, r.note,
       r.opera_charges, r.opera_payments, r.opera_city_ledger, r.opera_balance,
       r.entered_by, r.entered_at, r.verify_result, r.verify_note, r.verified_by, r.verified_at,
       CASE WHEN r.verify_result = 'Verified' THEN 'Verified ' || r.status
            WHEN r.verify_result = 'Rejected' THEN 'Rejected - review again'
            ELSE r.status || ' - waiting for verification' END AS review_state
FROM hotel.group_recon_reviews r
WHERE NOT r.superseded;

CREATE OR REPLACE VIEW reporting.v_commission_rules AS
SELECT rule_id, resort, rule_type, rule_key, rule_label, percent, basis, valid_from, valid_to, note,
       entered_by, entered_at, verified_by, verified_at,
       CASE WHEN ended_at IS NOT NULL THEN 'Ended' WHEN verified_by IS NULL THEN 'Waiting for verification'
            ELSE 'Active' END AS state
FROM hotel.commission_rules;

CREATE OR REPLACE VIEW reporting.v_commission_statements AS
SELECT line_id, resort, booking_ref, resv_name_id, agent_name, agent_id, arrival, nights, revenue, percent, commission,
       source, status, note, entered_by, entered_at, paid_date, paid_reference, paid_by
FROM hotel.commission_statements;

INSERT INTO hotel.forecast_settings (setting, value, note) VALUES
  ('recon_payment_types', 'FC', 'Group reconciliation: OPERA transaction types counted as payments'),
  ('recon_refresh_minutes', '1440', 'Group reconciliation: minutes between full refreshes of the block figures'),
  ('recon_ar_codes', '', 'Group reconciliation: payment codes that move a balance to the city ledger (besides codes OPERA marks A/R)'),
  ('recon_lookback_days', '365', 'Group reconciliation: how far back blocks are read from OPERA (the last 45 days every refresh, older ones weekly)'),
  ('recon_year_refresh_days', '7', 'Group reconciliation: days between reads of the older blocks (back to recon_lookback_days)')
ON CONFLICT (setting) DO NOTHING;

GRANT SELECT ON hotel.group_recon_figures, reporting.v_group_recon_status, reporting.v_commission_rules, reporting.v_commission_statements,
  hotel.group_recon_reviews, hotel.commission_rules, hotel.commission_statements TO metabase_user;
