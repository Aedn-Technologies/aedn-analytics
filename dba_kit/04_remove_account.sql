-- =====================================================================================================
-- Aedn Analytics - DBA kit: remove the read-only account (when Aedn Analytics is retired)
-- Run in SQL*Plus AS SYSDBA on the OPERA database (PDB):   @04_remove_account.sql
-- Drops the account (it owns nothing, so no OPERA data is affected) and, if you answer Y, the OPERA.V_ANALYTICS_*
-- views this kit created. OPERA tables are never touched.
-- =====================================================================================================
@@_guard.sql
ACCEPT ACCOUNT CHAR DEFAULT 'OPERA_ANALYTICS_RO' PROMPT 'Account to remove [OPERA_ANALYTICS_RO]: '
ACCEPT VIEWS CHAR DEFAULT 'Y' PROMPT 'Also drop the OPERA.V_ANALYTICS_* views (Y/N) [Y]: '
ACCEPT SURE CHAR PROMPT 'Type REMOVE to continue: '
SPOOL opera_analytics_dba_04.txt
DECLARE
  acc VARCHAR2(128) := UPPER('&&ACCOUNT');
  n   NUMBER;
BEGIN
  IF '&&SURE' <> 'REMOVE' THEN
    RAISE_APPLICATION_ERROR(-20010, 'Not confirmed - nothing removed');
  END IF;
  SELECT COUNT(*) INTO n FROM dba_objects WHERE owner = acc;
  IF n > 0 THEN
    RAISE_APPLICATION_ERROR(-20011, acc || ' owns ' || n || ' objects - not the Aedn Analytics account? Nothing removed');
  END IF;
  SELECT COUNT(*) INTO n FROM dba_users WHERE username = acc;
  IF n > 0 THEN
    EXECUTE IMMEDIATE 'DROP USER ' || DBMS_ASSERT.SIMPLE_SQL_NAME(acc);
    DBMS_OUTPUT.PUT_LINE('Account ' || acc || ' dropped');
  ELSE
    DBMS_OUTPUT.PUT_LINE('Account ' || acc || ' does not exist');
  END IF;
  IF UPPER('&&VIEWS') = 'Y' THEN
    FOR v IN (SELECT view_name FROM dba_views WHERE owner = 'OPERA' AND view_name LIKE 'V\_ANALYTICS\_%' ESCAPE '\') LOOP
      EXECUTE IMMEDIATE 'DROP VIEW OPERA.' || v.view_name;
      DBMS_OUTPUT.PUT_LINE('View OPERA.' || v.view_name || ' dropped');
    END LOOP;
  END IF;
END;
/
SPOOL OFF
