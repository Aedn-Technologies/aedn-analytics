-- =====================================================================================================
-- Aedn Analytics - DBA kit, step 2: SELECT on the approved OPERA tables, and the narrow views
-- Run in SQL*Plus AS SYSDBA on the OPERA database (PDB):   @02_grants_and_views.sql
-- Safe to run again (after an OPERA upgrade, or to add the optional parts later).
--
-- What it does
--   * GRANT SELECT only, on named OPERA tables. Never INSERT/UPDATE/DELETE, SELECT ANY TABLE or a DBA role.
--   * Creates views named OPERA.V_ANALYTICS_* that expose only the columns Aedn Analytics needs from tables it
--     must not read in full (profiles, users, A/R accounts, blocks, work orders...). Views are built from the
--     columns this OPERA version has, so the script works on every OPERA 5.x database.
--   * A table or column missing in this OPERA version is listed as MISSING and skipped; nothing fails.
--   * Never granted: NAME (guest profiles), NAME$_CREDIT_CARD and any card or payment details.
-- Optional parts (asked below):
--   G  guest names (last, first, VIP) for front-desk lists printed on screen; nothing else from the profile
--   B  birthdays as month+day only (duplicate-profile matching); no year, never copied to the warehouse
--   D  data dictionary (SELECT_CATALOG_ROLE) for support diagnostics; can be revoked afterwards
-- Output: opera_analytics_dba_02.txt (object names and counts only, no hotel or guest data)
-- =====================================================================================================
@@_guard.sql
ACCEPT ACCOUNT CHAR DEFAULT 'OPERA_ANALYTICS_RO' PROMPT 'Read-only account [OPERA_ANALYTICS_RO]: '
ACCEPT OPT_G CHAR DEFAULT 'Y' PROMPT 'G - guest names for on-screen front-desk lists (Y/N) [Y]: '
ACCEPT OPT_B CHAR DEFAULT 'N' PROMPT 'B - birthdays as month+day for duplicate-profile matching (Y/N) [N]: '
ACCEPT OPT_D CHAR DEFAULT 'N' PROMPT 'D - data dictionary role for diagnostics (Y/N) [N]: '
ACCEPT OPT_E CHAR DEFAULT 'N' PROMPT 'E - guest e-mail for the Guest Communication List (Y/N) [N]: '
SPOOL opera_analytics_dba_02.txt
WHENEVER SQLERROR CONTINUE

DECLARE
  acc   VARCHAR2(128) := DBMS_ASSERT.SIMPLE_SQL_NAME(UPPER('&&ACCOUNT'));
  ok    PLS_INTEGER := 0;
  miss  PLS_INTEGER := 0;
  n     NUMBER;

  FUNCTION has(t VARCHAR2) RETURN BOOLEAN IS
  BEGIN
    SELECT COUNT(*) INTO n FROM dba_objects WHERE owner = 'OPERA' AND object_name = t
       AND object_type IN ('TABLE', 'VIEW', 'SYNONYM');
    RETURN n > 0;
  END;

  PROCEDURE g(t VARCHAR2) IS          -- SELECT on one OPERA table, if this OPERA version has it
  BEGIN
    IF has(t) THEN
      EXECUTE IMMEDIATE 'GRANT SELECT ON OPERA."' || t || '" TO ' || acc;
      ok := ok + 1;
    ELSE
      DBMS_OUTPUT.PUT_LINE('MISSING  table OPERA.' || t || ' (not in this OPERA version - skipped)');
      miss := miss + 1;
    END IF;
  END;

  FUNCTION first_of(a VARCHAR2, b VARCHAR2 DEFAULT NULL) RETURN VARCHAR2 IS
  BEGIN
    IF has(a) THEN RETURN a; END IF;
    IF b IS NOT NULL AND has(b) THEN RETURN b; END IF;
    RETURN NULL;
  END;

  -- view OPERA.<v> with the wanted columns that the source table has (in table order), then SELECT on it
  PROCEDURE v(vname VARCHAR2, src VARCHAR2, wanted VARCHAR2, must VARCHAR2, filt VARCHAR2 DEFAULT NULL) IS
    cols VARCHAR2(4000);
  BEGIN
    IF src IS NULL THEN
      DBMS_OUTPUT.PUT_LINE('MISSING  source table for OPERA.' || vname || ' - view not created');
      miss := miss + 1;
      RETURN;
    END IF;
    FOR c IN (SELECT column_name FROM dba_tab_columns WHERE owner = 'OPERA' AND table_name = src
               AND INSTR(',' || wanted || ',', ',' || column_name || ',') > 0 ORDER BY column_id) LOOP
      cols := cols || CASE WHEN cols IS NULL THEN '' ELSE ', ' END || c.column_name;
    END LOOP;
    FOR m IN (SELECT REGEXP_SUBSTR(must, '[^,]+', 1, LEVEL) col FROM dual
               CONNECT BY REGEXP_SUBSTR(must, '[^,]+', 1, LEVEL) IS NOT NULL) LOOP
      IF INSTR(', ' || cols || ',', ' ' || m.col || ',') = 0 THEN
        DBMS_OUTPUT.PUT_LINE('MISSING  key column ' || src || '.' || m.col || ' - OPERA.' || vname || ' not created');
        miss := miss + 1;
        RETURN;
      END IF;
    END LOOP;
    EXECUTE IMMEDIATE 'CREATE OR REPLACE VIEW OPERA.' || vname || ' AS SELECT ' || cols || ' FROM OPERA."' || src || '"'
                      || CASE WHEN filt IS NOT NULL THEN ' WHERE ' || filt END;
    EXECUTE IMMEDIATE 'GRANT SELECT ON OPERA.' || vname || ' TO ' || acc;
    DBMS_OUTPUT.PUT_LINE('VIEW     OPERA.' || vname || ' on ' || src);
    ok := ok + 1;
  END;
BEGIN
  SELECT COUNT(*) INTO n FROM dba_users WHERE username = acc;      -- a typo here would grant nothing: stop clearly
  IF n = 0 THEN
    RAISE_APPLICATION_ERROR(-20004, 'Account ' || acc || ' does not exist - nothing was changed. Run again and press '
      || 'Enter for OPERA_ANALYTICS_RO, or type the account name created in step 1');
  END IF;
  -- 1. Statistics, business date, property, rooms (dashboards, occupancy, revenue)
  FOR t IN (SELECT column_value t FROM TABLE(sys.odcivarchar2list(
      'RESERVATION_STAT_DAILY', 'BUSINESSDATE', 'RESORT', 'ROOM', 'ROOM_REPAIRS', 'ROOM_CATEGORY_TEMPLATE',
      'RESORT_ROOM_CATEGORY', 'MARKET_CODES_TEMPLATE', 'ROOM_CATEGORY_STATISTICS', 'GROUP_STAT_DAILY',
      -- 2. Reservations and bookings on the books (no profile data)
      'RESERVATION_NAME', 'RESERVATION_DAILY_ELEMENTS', 'RESERVATION_DAILY_ELEMENT_NAME', 'RESERVATION_ACTION',
      'RESERVATION_COMMENT', 'RESERVATION_SPECIAL_REQUESTS', 'RESERVATION_DEPOSIT_SCHEDULE', 'GUEST_RSV_TRACES',
      'GUEST_TRACES', 'NAME$PREFERENCES', 'RESORT_ALERTS', 'SPECIAL_REQUESTS',   -- 9.2.24: special request codes
      -- 3. Finance (transaction codes and postings; no card or payment details)
      'TRX$_CODES', 'FINANCIAL_TRANSACTIONS', 'FINANCIAL_TRANSACTIONS_JRNL', 'FIN$_TRAN_ACTION', 'TRIAL_BALANCE',
      'CASHIER$_CLOSURES', 'CASHIERS$', 'NIGHT_AUDIT_JURNAL', 'NIGHT_AUDIT_CHECK', 'TRX_ROUTING_INSTRUCTIONS',
      'AR$_ACCOUNT_TYPES', 'AR_INVOICE_HEADER', 'REP_MANAGER', 'REP_MANAGER_SETUP',
      -- 4. Rates and restrictions
      'RATE_HEADER', 'RATE_SET', 'RESERVATION_RESTRICTIONS', 'RESTRICTION_CODES',
      -- 5. Housekeeping, maintenance, interfaces
      'RESORT_HK_SECTIONS', 'RESORT_HK_TASKS', 'ROOM_MAINTENANCE', 'MAINTANENCE_CODES', 'IFC_ACT_TABLE', 'IFC_ERRORS'
    ))) LOOP
    g(t.t);
  END LOOP;

  -- rate room types, rate classes/categories and restriction tables differ between OPERA versions: found by column
  FOR t IN (SELECT DISTINCT c.table_name t FROM dba_tab_columns c
             WHERE c.owner = 'OPERA' AND c.table_name NOT LIKE 'RESERVATION%' AND c.table_name NOT LIKE 'NAME%'
               AND c.table_name NOT LIKE '%$%' AND c.table_name NOT LIKE 'BIN%'
               AND EXISTS (SELECT 1 FROM dba_objects o WHERE o.owner = 'OPERA' AND o.object_name = c.table_name
                             AND o.object_type IN ('TABLE', 'VIEW'))
               AND (   (c.column_name = 'RATE_SET_ID' AND c.table_name <> 'RATE_SET'
                        AND EXISTS (SELECT 1 FROM dba_tab_columns r WHERE r.owner = 'OPERA' AND r.table_name = c.table_name
                                      AND (r.column_name LIKE 'ROOM_TYPE%' OR r.column_name LIKE 'ROOM_CATEGOR%'
                                           OR r.column_name LIKE 'ROOM_CLASS%')))
                    OR c.table_name IN ('RATE_CATEGORY', 'RESORT_RATE_CATEGORY', 'RATE_CATEGORIES', 'RATE_CLASS',
                                        'RATE_CLASSES', 'RESORT_RATE_CLASSES')
                    OR (c.table_name LIKE '%RESTRICT%' AND c.column_name = 'RESORT'))) LOOP
    g(t.t);
  END LOOP;

  -- 6. Narrow views (only the listed columns; never the full table)
  IF has('NAME') THEN   -- travel agents, companies and sources: number, type and name only
    EXECUTE IMMEDIATE q'[CREATE OR REPLACE VIEW OPERA.V_ANALYTICS_ACCOUNTS AS
      SELECT NAME_ID, NAME_TYPE, NVL(COMPANY, LAST) AS ACCOUNT_NAME FROM OPERA.NAME
      WHERE NAME_TYPE IN ('TRAVEL_AGENT', 'COMPANY', 'S')]';
    EXECUTE IMMEDIATE 'GRANT SELECT ON OPERA.V_ANALYTICS_ACCOUNTS TO ' || acc;
    DBMS_OUTPUT.PUT_LINE('VIEW     OPERA.V_ANALYTICS_ACCOUNTS on NAME (agents, companies, sources)');
    ok := ok + 1;
  END IF;
  v('V_ANALYTICS_BLOCKS', first_of('ALLOTMENT_HEADER', 'ALLOTMENT$HEADER'),
    'RESORT,ALLOTMENT_HEADER_ID,ALLOTMENT_TYPE,ALLOTMENT_CODE,DESCRIPTION,BEGIN_DATE,END_DATE,BOOKING_STATUS,STATUS,'
    || 'MARKET_CODE,SOURCE,CHANNEL,RATE_CODE,AVERAGE_RATE,ROOMS_PER_DAY,COMPANY_NAME_ID,AGENT_NAME_ID,SOURCE_NAME_ID,'
    || 'INV_CUTOFF_DATE,INV_CUTOFF_DAYS,CANCELLATION_DATE,INACTIVE_DATE,INSERT_DATE,INSERT_USER,DEFAULT_PM_RESV_NAME_ID,'
    || 'MASTER_NAME_ID,DUE_DATE,METHOD_DUE,ALLOTMENT_CLASSIFICATION,SUB_ALLOTMENT_YN,COMMISSION',
    'RESORT,ALLOTMENT_HEADER_ID,BEGIN_DATE,END_DATE');
  v('V_ANALYTICS_BLOCK_DETAIL', first_of('ALLOTMENT_DETAIL', 'ALLOTMENT$DETAIL'),
    'RESORT,ALLOTMENT_HEADER_ID,ALLOTMENT_DATE,ROOM_CATEGORY,TO_SELL,SOLD,RELEASED,CUTOFF_DATE,RATE_AMOUNT_2',
    'RESORT,ALLOTMENT_HEADER_ID,ALLOTMENT_DATE');
  v('V_ANALYTICS_AR_ACCOUNTS', first_of('AR$_ACCOUNT'),
    'RESORT,ACCOUNT_CODE,ACCOUNT_NO,ACCOUNT_TYPE_ID,ACCOUNT_NAME,STATUS,ACCOUNT_STATUS,CREDIT_LIMIT,BALANCE,'
    || 'PAYMENT_DUE_DAYS,NAME_ID,INACTIVE_DATE,LAST_ACTIVITY_DATE', 'RESORT,ACCOUNT_NO');
  v('V_ANALYTICS_RESV_ALERTS', first_of('RESERVATION_ALERTS'),
    'RESORT,RESV_NAME_ID,AREA,ALERT_CODE,DESCRIPTION,ALERT_TEXT,COMMENTS,DEPARTMENT,INSERT_DATE', 'RESORT,RESV_NAME_ID');
  v('V_ANALYTICS_WORK_ORDERS', first_of('WORK_ORDERS'),
    'RESORT,WO_NUMBER,ACT_TYPE,CREATED_DATE,PROBLEM_DESC,NOTES,ROOM,LOCATION_CODE,CATEGORY_CODE,REASON_CODE,'
    || 'PRIORITY_CODE,STATUS_CODE,TYPE_CODE,DEPT_OF_ACTION,DUE_DATE,COMPLETED_DATE,COMPLETED_YN,GUEST_ORIGINATED_YN,'
    || 'GUEST_ROOM_YN,FO_ROOM_STATUS,INACTIVE_DATE,EST_TIME_TO_COMPLETE,EST_UOT_CODE', 'RESORT,WO_NUMBER');
  v('V_ANALYTICS_USERS', first_of('APPLICATION$_USER'),
    'APP_USER_ID,APP_USER,INACTIVE_DATE,INACTIVE_FROM,INACTIVE_TO,INACTIVE_REASON_CODE,ACCOUNT_LOCKED_OUT_YN,'
    || 'LOCKOUT_DATE,DISABLED_UNTIL,EXPIRES_ON,DEFAULT_RESORT,LAST_LOGGED_RESORT', 'APP_USER_ID,APP_USER');
  v('V_ANALYTICS_HK_STAFF', first_of('RESORT_HK_EMPLOYEES'),
    'RESORT,EMP_ID,EMP_NAME,HK_SECTION_CODE,FLOOR,BUILDING,AVAILABLE,INACTIVE_DATE,JOB_CODE', 'RESORT,EMP_ID');
  v('V_ANALYTICS_STATIONS', first_of('PMS_TERMINALS'), 'STATION_ID,STATION_NAME,DESCRIPTION', 'STATION_ID');
  -- v9.1: who is logged in where (OPERA's current-login table; no passwords, no session ids). Optional: older OPERA may lack it
  IF has('APP_LOGIN_LOG') THEN
    v('V_ANALYTICS_LOGINS', 'APP_LOGIN_LOG',
      'APP_USER_ID,STATION_ID,LAST_LOGGED_TIME,LAST_LOGGED_RESORT,LOGGED_TERMINALS', 'APP_USER_ID,STATION_ID');
  END IF;

  -- optional G: guest names only (screen and print; the warehouse keeps profile numbers only)
  IF UPPER('&&OPT_G') = 'Y' THEN
    EXECUTE IMMEDIATE q'[CREATE OR REPLACE VIEW OPERA.V_ANALYTICS_GUEST AS
      SELECT NAME_ID, LAST, FIRST, VIP_STATUS FROM OPERA.NAME WHERE NAME_TYPE = 'D']';
    EXECUTE IMMEDIATE 'GRANT SELECT ON OPERA.V_ANALYTICS_GUEST TO ' || acc;
    DBMS_OUTPUT.PUT_LINE('VIEW     OPERA.V_ANALYTICS_GUEST (optional G: last, first, VIP)');
  END IF;
  -- optional B: birthday as month and day, no year
  IF UPPER('&&OPT_B') = 'Y' THEN
    EXECUTE IMMEDIATE q'[CREATE OR REPLACE VIEW OPERA.V_ANALYTICS_BIRTHDAYS AS
      SELECT NAME_ID, TO_CHAR(BIRTH_DATE, 'MMDD') AS BIRTH_MMDD FROM OPERA.NAME WHERE BIRTH_DATE IS NOT NULL]';
    EXECUTE IMMEDIATE 'GRANT SELECT ON OPERA.V_ANALYTICS_BIRTHDAYS TO ' || acc;
    DBMS_OUTPUT.PUT_LINE('VIEW     OPERA.V_ANALYTICS_BIRTHDAYS (optional B: month and day only)');
  END IF;
  -- optional E (9.2.28): guest e-mail address only (one per profile, primary first), for the live Guest Communication
  -- List (concierge pre-arrival letters). Never copied to the warehouse. EMAIL_OK = the profile's e-mail consent flag,
  -- when this OPERA version has one.
  IF UPPER('&&OPT_E') = 'Y' THEN
    SELECT COUNT(*) INTO n FROM dba_tab_columns WHERE owner = 'OPERA' AND table_name = 'NAME_PHONE'
       AND column_name IN ('NAME_ID', 'PHONE_ROLE', 'PHONE_NUMBER');
    IF n < 3 THEN
      DBMS_OUTPUT.PUT_LINE('MISSING  OPERA.NAME_PHONE (NAME_ID, PHONE_ROLE, PHONE_NUMBER) - V_ANALYTICS_GUEST_EMAIL not created');
      miss := miss + 1;
    ELSE
      DECLARE
        prim VARCHAR2(100) := '';
        inact VARCHAR2(100) := '';
        okc VARCHAR2(30);
        c2 NUMBER;
      BEGIN
        SELECT COUNT(*) INTO c2 FROM dba_tab_columns WHERE owner = 'OPERA' AND table_name = 'NAME_PHONE' AND column_name = 'PRIMARY_YN';
        IF c2 > 0 THEN prim := 'CASE WHEN p.PRIMARY_YN = ''Y'' THEN 0 ELSE 1 END, '; END IF;
        SELECT COUNT(*) INTO c2 FROM dba_tab_columns WHERE owner = 'OPERA' AND table_name = 'NAME_PHONE' AND column_name = 'INACTIVE_DATE';
        IF c2 > 0 THEN inact := 'AND p.INACTIVE_DATE IS NULL '; END IF;
        SELECT COUNT(*) INTO c2 FROM dba_tab_columns WHERE owner = 'OPERA' AND table_name = 'NAME_PHONE' AND column_name = 'END_DATE';
        IF c2 > 0 THEN inact := inact || 'AND (p.END_DATE IS NULL OR p.END_DATE >= TRUNC(SYSDATE)) '; END IF;
        SELECT MAX(column_name) INTO okc FROM dba_tab_columns WHERE owner = 'OPERA' AND table_name = 'NAME'
           AND column_name IN ('EMAIL_YN', 'EMAIL_ALLOWED_YN');
        EXECUTE IMMEDIATE 'CREATE OR REPLACE VIEW OPERA.V_ANALYTICS_GUEST_EMAIL AS SELECT p.NAME_ID, '
          || 'MAX(p.PHONE_NUMBER) KEEP (DENSE_RANK FIRST ORDER BY ' || prim || 'p.PHONE_NUMBER) AS EMAIL'
          || CASE WHEN okc IS NOT NULL THEN ', MAX(g.' || okc || ') AS EMAIL_OK' END
          || ' FROM OPERA.NAME_PHONE p'
          || CASE WHEN okc IS NOT NULL THEN ' JOIN OPERA.NAME g ON g.NAME_ID = p.NAME_ID' END
          || ' WHERE p.PHONE_ROLE = ''EMAIL'' AND p.PHONE_NUMBER LIKE ''%@%'' ' || inact || 'GROUP BY p.NAME_ID';
        EXECUTE IMMEDIATE 'GRANT SELECT ON OPERA.V_ANALYTICS_GUEST_EMAIL TO ' || acc;
        DBMS_OUTPUT.PUT_LINE('VIEW     OPERA.V_ANALYTICS_GUEST_EMAIL (optional E: e-mail only'
          || CASE WHEN okc IS NOT NULL THEN ', consent ' || okc END || ')');
        ok := ok + 1;
      EXCEPTION WHEN OTHERS THEN   -- never stops the rest of the script
        DBMS_OUTPUT.PUT_LINE('MISSING  V_ANALYTICS_GUEST_EMAIL not created: ' || SQLERRM);
        miss := miss + 1;
      END;
    END IF;
  END IF;
  IF UPPER('&&OPT_D') = 'Y' THEN
    EXECUTE IMMEDIATE 'GRANT SELECT_CATALOG_ROLE TO ' || acc;
    DBMS_OUTPUT.PUT_LINE('ROLE     SELECT_CATALOG_ROLE (optional D; revoke after diagnostics)');
  END IF;

  DBMS_OUTPUT.PUT_LINE('-----');
  DBMS_OUTPUT.PUT_LINE(ok || ' grants/views in place, ' || miss || ' missing (see MISSING lines; usually fine)');
END;
/
SPOOL OFF
WHENEVER SQLERROR EXIT SQL.SQLCODE
PROMPT Done. Next: @03_verify.sql  (then send opera_analytics_dba_03.txt to the Aedn Analytics admin)
