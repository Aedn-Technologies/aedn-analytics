Aedn Analytics - DBA kit (one page)
====================================

For the Oracle DBA of the OPERA database. About 10 minutes. Full guide: Aedn_Analytics_DBA_Guide.pdf (5 pages). Works on Oracle 11.2, 12.1, 12.2, 19c, 21c, 23ai and
every OPERA 5.x version (tables an OPERA version does not have are skipped and listed). Verified on OPERA PMS 5.6.19.x on-premises with Oracle Database 12.2.
OPERA Cloud has no database access and is not supported.

What Aedn Analytics gets
  * One account (default name OPERA_ANALYTICS_RO) that can log in and SELECT - nothing else: no other system
    right, no role, no quota, owns nothing. It cannot change OPERA.
  * SELECT on named OPERA tables (statistics, reservations, finance postings, rates, housekeeping), and
    OPERA.V_ANALYTICS_* views that show only the columns needed from tables it must not read in full.
  * Never: guest profiles (NAME), card or payment data (NAME$_CREDIT_CARD), SELECT ANY TABLE, DBA.
  * Optional, asked in step 2: G guest last/first name and VIP code for on-screen front-desk lists;
    B birthday as month+day (no year) for duplicate-profile matching; D data dictionary role for diagnostics;
    E guest e-mail address only, for the Guest Communication List (concierge letters; read live, never stored).

Before you start
  [ ] Written OK from the hotel that read-only access is allowed under its OPERA licence and support terms.
  [ ] Run on the OPERA database server or any PC with SQL*Plus, from this folder (cd to it first).
  [ ] Multitenant (12c+): connect to the OPERA PDB, not CDB$ROOT. The scripts stop if you are in the root.

Steps (SQL*Plus)
  sqlplus / as sysdba                              (or: sqlplus sys@<OPERA PDB> as sysdba)
  SHOW USER                                        must say: USER is "SYS"  - every script checks this too
  @01_create_account.sql                           account name + password (typed hidden)
  @02_grants_and_views.sql                         answers G / B / D / E; safe to run again at any time
  (after an update: replace the whole C:\dba_kit folder with the new one first, so the new script runs)
  @03_verify.sql                                   must end with RESULT: PASS

Send to the Aedn Analytics admin
  * opera_analytics_dba_03.txt (written in this folder; names and counts only, no hotel or guest data)
  * The database host, port and service name.
  * The password - by phone or in person, never by e-mail or chat.

Good to know
  * Password expiry: if the account's profile expires passwords, the 15-minute loads stop on that day. Either
    give the account a profile without expiry, or tell the admin the date so the password is changed in time
    (Control Panel > passwords).
  * After an OPERA upgrade or patch: run @02_grants_and_views.sql and @03_verify.sql again.
  * Firewall: the Aedn Analytics server needs TCP access to the listener port (usually 1521).
  * Load: the account reads in small batches every 15 minutes and one larger read early each morning. The
    first load (history) runs once and can take a few hours; schedule it outside night audit.
  * Removing it: @04_remove_account.sql drops the account and, if you choose, the V_ANALYTICS_* views.

v9.1: 02_grants_and_views.sql also creates V_ANALYTICS_LOGINS (who is logged in on which workstation, from APP_LOGIN_LOG;
no session ids). Optional - skipped on an OPERA version without that table. Re-run 02 to add it; nothing else changes.
