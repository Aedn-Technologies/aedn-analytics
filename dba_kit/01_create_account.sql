-- =====================================================================================================
-- Aedn Analytics - DBA kit, step 1: create the read-only account
-- Run in SQL*Plus AS SYSDBA on the OPERA database (PDB):   @01_create_account.sql
-- Creates one account that can only log in (CREATE SESSION). It gets no other system right, no role, no
-- tablespace quota and owns nothing; step 2 adds SELECT on the approved OPERA tables only.
-- If the account already exists it is left as it is (password not changed).
-- =====================================================================================================
@@_guard.sql
ACCEPT ACCOUNT CHAR DEFAULT 'OPERA_ANALYTICS_RO' PROMPT 'Account name [OPERA_ANALYTICS_RO]: '
ACCEPT PW CHAR PROMPT 'Password for the new account (no quote characters; give it to the Aedn Analytics admin by phone or in person): ' HIDE
SPOOL opera_analytics_dba_01.txt
DECLARE
  n NUMBER;
  acc VARCHAR2(128) := UPPER('&&ACCOUNT');
BEGIN
  SELECT COUNT(*) INTO n FROM dba_users WHERE username = acc;
  IF n > 0 THEN
    DBMS_OUTPUT.PUT_LINE('Account ' || acc || ' already exists - left unchanged');
  ELSE
    EXECUTE IMMEDIATE 'CREATE USER ' || DBMS_ASSERT.SIMPLE_SQL_NAME(acc) || ' IDENTIFIED BY "&&PW"';
    DBMS_OUTPUT.PUT_LINE('Account ' || acc || ' created');
  END IF;
  EXECUTE IMMEDIATE 'GRANT CREATE SESSION TO ' || DBMS_ASSERT.SIMPLE_SQL_NAME(acc);
  DBMS_OUTPUT.PUT_LINE('CREATE SESSION granted (log in only)');
END;
/
UNDEFINE PW
SELECT username, account_status, profile, created FROM dba_users WHERE username = UPPER('&&ACCOUNT');
PROMPT Note: if the profile above makes passwords expire, the nightly loads stop on expiry - see README_DBA.txt.
SPOOL OFF
PROMPT Done. Next: @02_grants_and_views.sql
