-- =====================================================================================================
-- Aedn Analytics - DBA kit, step 3: verify the account is read-only and has what it needs
-- Run in SQL*Plus AS SYSDBA on the OPERA database (PDB):   @03_verify.sql
-- Prints PASS / FAIL lines and writes opera_analytics_dba_03.txt (names and counts only - no hotel or
-- guest data). Send that file to the Aedn Analytics admin. Changes nothing.
-- =====================================================================================================
@@_guard.sql
ACCEPT ACCOUNT CHAR DEFAULT 'OPERA_ANALYTICS_RO' PROMPT 'Read-only account [OPERA_ANALYTICS_RO]: '
SPOOL opera_analytics_dba_03.txt
DECLARE
  acc   VARCHAR2(128) := UPPER('&&ACCOUNT');
  fails PLS_INTEGER := 0;
  n     NUMBER;
  v     VARCHAR2(200);
  PROCEDURE r(ok BOOLEAN, msg VARCHAR2) IS
  BEGIN
    DBMS_OUTPUT.PUT_LINE(CASE WHEN ok THEN 'PASS  ' ELSE 'FAIL  ' END || msg);
    IF NOT ok THEN fails := fails + 1; END IF;
  END;
BEGIN
  SELECT MAX(version) INTO v FROM product_component_version WHERE product LIKE 'Oracle Database%';
  DBMS_OUTPUT.PUT_LINE('INFO  Oracle Database ' || v || ' - checked ' || TO_CHAR(SYSDATE, 'YYYY-MM-DD HH24:MI'));
  SELECT COUNT(*) INTO n FROM dba_users WHERE username = acc;
  r(n = 1, 'Account ' || acc || ' exists');
  IF n = 0 THEN RETURN; END IF;
  SELECT account_status || ' / profile ' || profile INTO v FROM dba_users WHERE username = acc;
  r(v LIKE 'OPEN%', 'Account status ' || v);
  FOR p IN (SELECT privilege FROM dba_sys_privs WHERE grantee = acc AND privilege <> 'CREATE SESSION') LOOP
    r(FALSE, 'System right ' || p.privilege || ' must be revoked (only CREATE SESSION is allowed)');
  END LOOP;
  SELECT COUNT(*) INTO n FROM dba_sys_privs WHERE grantee = acc AND privilege = 'CREATE SESSION';
  r(n = 1, 'Can log in (CREATE SESSION)');
  FOR p IN (SELECT granted_role FROM dba_role_privs WHERE grantee = acc AND granted_role <> 'SELECT_CATALOG_ROLE') LOOP
    r(FALSE, 'Role ' || p.granted_role || ' must be revoked (no roles are needed)');
  END LOOP;
  FOR p IN (SELECT granted_role FROM dba_role_privs WHERE grantee = acc AND granted_role = 'SELECT_CATALOG_ROLE') LOOP
    DBMS_OUTPUT.PUT_LINE('INFO  SELECT_CATALOG_ROLE granted (optional D, data dictionary only) - revoke when not needed');
  END LOOP;
  FOR p IN (SELECT owner, table_name, privilege FROM dba_tab_privs WHERE grantee = acc
             AND privilege NOT IN ('SELECT', 'READ', 'INHERIT PRIVILEGES', 'INHERIT REMOTE PRIVILEGES')) LOOP
    r(FALSE, p.privilege || ' on ' || p.owner || '.' || p.table_name || ' must be revoked (SELECT only)');
  END LOOP;
  SELECT COUNT(*) INTO n FROM dba_objects WHERE owner = acc;
  r(n = 0, 'Owns no objects (' || n || ')');
  SELECT COUNT(*) INTO n FROM dba_ts_quotas WHERE username = acc;
  r(n = 0, 'No tablespace quota');
  FOR t IN (SELECT column_value t FROM TABLE(sys.odcivarchar2list('NAME', 'NAME$_CREDIT_CARD'))) LOOP
    SELECT COUNT(*) INTO n FROM dba_tab_privs WHERE grantee = acc AND owner = 'OPERA' AND table_name = t.t;
    r(n = 0, 'No access to OPERA.' || t.t || ' (guest profiles / card data)');
  END LOOP;
  -- required for the dashboards and loads
  FOR t IN (SELECT column_value t FROM TABLE(sys.odcivarchar2list(
      'RESERVATION_STAT_DAILY', 'BUSINESSDATE', 'RESORT', 'ROOM', 'RESERVATION_NAME', 'RESERVATION_DAILY_ELEMENTS',
      'RESERVATION_DAILY_ELEMENT_NAME', 'TRX$_CODES', 'FINANCIAL_TRANSACTIONS', 'V_ANALYTICS_ACCOUNTS'))) LOOP
    SELECT COUNT(*) INTO n FROM dba_tab_privs WHERE grantee = acc AND owner = 'OPERA' AND table_name = t.t
       AND privilege IN ('SELECT', 'READ');
    r(n > 0, 'SELECT on OPERA.' || t.t);
  END LOOP;
  SELECT COUNT(*) INTO n FROM dba_tab_privs WHERE grantee = acc AND privilege IN ('SELECT', 'READ');
  DBMS_OUTPUT.PUT_LINE('INFO  ' || n || ' objects readable in total');
  FOR t IN (SELECT column_value t FROM TABLE(sys.odcivarchar2list('V_ANALYTICS_GUEST', 'V_ANALYTICS_BIRTHDAYS', 'V_ANALYTICS_GUEST_EMAIL'))) LOOP
    SELECT COUNT(*) INTO n FROM dba_tab_privs WHERE grantee = acc AND table_name = t.t;
    DBMS_OUTPUT.PUT_LINE('INFO  optional ' || t.t || ': ' || CASE WHEN n > 0 THEN 'granted' ELSE 'not granted' END);
  END LOOP;
  FOR p IN (SELECT resort, TO_CHAR(MAX(business_date), 'YYYY-MM-DD') d FROM opera.businessdate GROUP BY resort ORDER BY 1) LOOP
    DBMS_OUTPUT.PUT_LINE('INFO  property ' || p.resort || ' business date ' || p.d);
  END LOOP;
  DBMS_OUTPUT.PUT_LINE('-----');
  DBMS_OUTPUT.PUT_LINE(CASE WHEN fails = 0 THEN 'RESULT: PASS - the account is read-only and ready'
                            ELSE 'RESULT: FAIL - ' || fails || ' item(s) above need fixing' END);
END;
/
SPOOL OFF
PROMPT Send opera_analytics_dba_03.txt to the Aedn Analytics admin.
