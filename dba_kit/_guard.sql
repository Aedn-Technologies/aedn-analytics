-- Shared start of every DBA kit script: stop unless connected AS SYSDBA to the database (or PDB) that holds OPERA.
WHENEVER SQLERROR EXIT SQL.SQLCODE
SET SERVEROUTPUT ON SIZE UNLIMITED
SET VERIFY OFF FEEDBACK OFF LINESIZE 200 PAGESIZE 500 TRIMSPOOL ON
SHOW USER
DECLARE
  c VARCHAR2(128);
  n NUMBER;
BEGIN
  IF SYS_CONTEXT('USERENV', 'SESSION_USER') <> 'SYS' THEN
    RAISE_APPLICATION_ERROR(-20001, 'Connect AS SYSDBA first: SHOW USER must say USER is "SYS"');
  END IF;
  BEGIN   -- Oracle 12c and later: must be inside the PDB, not the container root (11.2 has no containers)
    EXECUTE IMMEDIATE q'[SELECT SYS_CONTEXT('USERENV', 'CON_NAME') FROM DUAL]' INTO c;
    IF c = 'CDB$ROOT' THEN
      RAISE_APPLICATION_ERROR(-20002, 'Connected to CDB$ROOT: ALTER SESSION SET CONTAINER = <OPERA PDB>; then run again');
    END IF;
  EXCEPTION WHEN OTHERS THEN
    IF SQLCODE = -20002 THEN RAISE; END IF;
  END;
  SELECT COUNT(*) INTO n FROM dba_users WHERE username = 'OPERA';
  IF n = 0 THEN
    RAISE_APPLICATION_ERROR(-20003, 'No OPERA schema in this database - connect to the OPERA database');
  END IF;
  DBMS_OUTPUT.PUT_LINE('Connected as SYS to ' || NVL(c, SYS_CONTEXT('USERENV', 'DB_NAME')) || ' - OPERA schema found');
END;
/
