# Aedn Analytics — dashboards and reports for OPERA PMS

Live dashboards, 82 ready-made reports and one-click PDFs for hotels running **OPERA PMS on-premises**, read straight
from the OPERA database through a read-only account. OPERA is never changed.

Developed by **Tyrone Whittingham** · **Aedn Technologies**

## What you get

- **Dashboards** (Metabase): occupancy, ADR, RevPAR and revenue for last night, month and year to date against last
  year; pace, pick-up, forecast, market and channel mix.
- **82 reports** for leadership, front office, reservations and revenue, sales and groups, finance, housekeeping and
  security: 43 from the history warehouse and 39 live from OPERA. Full list: [REPORTS.md](REPORTS.md).
- **Print portal**: staff pick a report and dates and print or save a PDF, grouped by role.
- **Control Panel**: refresh, catch-up, print packs, start and stop services, apply updates, support bundle.
- **Several properties** on one OPERA database, each with its own fiscal year, currency and rooms to sell.

## How it is built

OPERA (Oracle, read-only account) → analytics warehouse (PostgreSQL, refreshed every 15 minutes plus a full load
after night audit) → Metabase dashboards and reports, the Print portal and PDFs. Everything runs on one Windows
server inside the hotel; no cloud service and no outside data feed.

## Install

1. Your Oracle DBA runs the **DBA kit** (`dba_kit/`, about 10 minutes) to create the read-only account.
2. Build `Aedn_Analytics_Setup_<version>.exe` once with `installer/build.ps1` (see `installer/README_BUILD.md`), or use a
   released build.
3. Run it on the server and follow the **14-step guided setup**. Step 14 proves the results and writes an
   acceptance report.

Requirements:

- **OPERA PMS on-premises** (OPERA 5) with access to its Oracle database. **For OPERA PMS 5.6.x.x on-premises; verified on OPERA PMS 5.6.19.x with Oracle Database 12.2.** Designed for Oracle 11.2 and
  later (11.2 needs Oracle Instant Client).
- **OPERA Cloud (OHIP) is not supported**: it gives no access to the database.
- Windows Server 2019 or later (or Windows 10/11) 64-bit, 4 cores, 16 GB memory, 100 GB free disk.

Software (all inside Setup.exe; nothing to install beforehand, no internet needed on the server):

| Component | Used for |
|---|---|
| PostgreSQL 16 (with pgAdmin 4); a PostgreSQL already on the server, of any version, is used instead | History warehouse and Metabase's own database |
| Python 3.12 64-bit + libraries (oracledb, psycopg, python-dotenv, openpyxl, reportlab, matplotlib, pywin32) | Loads, reports, PDFs, Control Panel, setup wizard |
| Eclipse Temurin Java 21 runtime | Runs Metabase |
| Metabase, open source (v0.65.7.2 in the published installer) | Dashboards and the Reports menu |
| Caddy 2 | HTTPS for the dashboards (443) and the Print portal (8443) |
| Oracle JDBC driver (ojdbc8, 19.x) | Metabase's connection to OPERA |
| Oracle Instant Client 19 | Only for an OPERA database on Oracle 11.2 |

Network: the server reaches OPERA's Oracle listener (usually 1521); staff PCs reach the server on 443 and 8443.
To build Setup.exe yourself: a Windows 10/11 PC with internet, Inno Setup 6 and Python 3.12 (`installer\build.ps1`
installs both if missing); see `installer/README_BUILD.md`.

## Documentation

`docs/Aedn_Analytics_Product_Overview.pdf` (11-slide overview), `docs/admin_guide.html` (installation and operation), `docs/manual.html` (users), `dba_kit/Aedn_Analytics_DBA_Guide.pdf`
(DBA), `docs/RELEASE_NOTES.txt`.

## Licence

**Free to use. Provided as is, without warranty of any kind: you use it at your own risk (GNU AGPL-3.0, sections 15 and 16).** Paid installation and support are available separately from Aedn Technologies.

GNU Affero General Public License v3.0 only (AGPL-3.0-only): see [LICENSE](LICENSE) and `Licences/LICENCE.txt`.
Anyone who distributes Aedn Analytics, or offers it as a hosted service, must share their source code under the same licence.
The names "Aedn" and "Aedn Analytics" and the logo are not licensed by the AGPL. Commercial terms, installation and support: Aedn
Technologies.

OPERA is a trademark of Oracle. Aedn Analytics is independent and is not made, endorsed or supported by Oracle. Confirm that
read-only database access is allowed under your OPERA licence and support terms before installing.
