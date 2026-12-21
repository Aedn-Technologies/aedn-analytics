# Building OperaAnalytics_Setup_<version>.exe (version from scripts\version.py, now 9.2.29)

Done once per release on a Windows 10/11 PC with internet access (not the OPERA server, not the live analytics
server). About 20-30 minutes, mostly downloads. The finished Setup.exe then installs without internet.

## Quick way (one command)
1. Unzip the v9 package to a folder on the PC, e.g. `C:\Build\OperaAnalytics_v9`.
2. Find the Metabase version you want to ship (for an upgrade: the one already in use): Metabase > gear icon > *About Metabase* (e.g. `v0.56.9`).
3. Open PowerShell **as administrator** and run:
   ```
   cd C:\Build\OperaAnalytics_v9
   powershell -ExecutionPolicy Bypass -File installer\build.ps1 -MetabaseVersion v0.56.9
   ```
4. Result: `installer\Output\Aedn_Analytics_Setup_9.2.29.exe` (about 0.7-1 GB).

`build.ps1` installs Inno Setup and Python 3.12 with winget if missing, downloads every runtime, the Oracle JDBC
driver and the Python libraries, runs the **fresh-install test**, then compiles. Run it again after a failure:
finished downloads are kept.

## Fresh-install test (runs inside build.ps1; a failure stops the build)
`tests\fresh_install_test.py` starts a throw-away PostgreSQL (portable tools downloaded to `installer\testkit`,
nothing installed), sets it up as wizard step 4 does, runs wizard step 8's whole first load against a fake OPERA
(every table and column, no rows; it fails like Oracle on Python left in SQL, missing or extra binds and any write),
builds the warehouse a second time, runs all warehouse report and dashboard queries as the read-only reports account,
parses every live report's Oracle SQL, and runs the outcome checks that need no Metabase. About 1 minute.
Result in `tests\last_result.txt` (and `tests\last_failure.log` when a step failed). `-SkipTest` builds without it -
for emergencies only, never for a hotel. Run it alone: `python tests\fresh_install_test.py --pg-bin <folder>\bin`.

## Unattended install
`Aedn_Analytics_Setup_<version>.exe /VERYSILENT /CONFIRMLICENCES=1 /LOG=setup.log` - the parameter states the four licence
confirmations; without it an unattended install stops at that page. Setup's log lists what it found on the server.

## Code signing
Without a certificate Windows shows *Unknown publisher* / SmartScreen when Setup.exe is run - fine for testing.
For hotels sign it: buy an OV or EV code-signing certificate (on a token or in the Windows certificate store), install
the Windows SDK *Signing Tools*, then add `-SignThumbprint <certificate thumbprint>` (or `-SignPfx file.pfx
-SignPassword ...`) to the build command. build.ps1 signs with SHA-256 and a timestamp, then verifies the signature.

## Version number
One number, in `scripts\version.py` (`VERSION`): reports, Control Panel, the wizard footer and the Setup.exe name all
use it. Change it there for each release and add the changes to `docs\RELEASE_NOTES.txt`.

## Offline build (no internet on the build PC)
Setup.exe itself never needs the internet: everything is inside it. Only *building* it downloads files, and
build.ps1 always looks for each file first and **checks its version** before downloading anything:

| File (exact name and folder) | Version checked |
|---|---|
| `installer\runtimes\postgresql-16-windows-x64.exe` | 16.x (file version) |
| `installer\runtimes\python-3.12-amd64.exe` | 3.12.x |
| `installer\runtimes\temurin-21-jre-x64.msi` | 21.x (MSI product version) |
| `installer\runtimes\metabase.jar` | exactly the `-MetabaseVersion` given (read from the jar) |
| `installer\runtimes\caddy.exe` | v2.x |
| `Prerequisites\ojdbc8.jar` | 19.x or later (read from the jar) |
| `installer\wheels\*.whl` | every library in requirements.txt, for Python 3.12 64-bit |
| `installer\testkit\postgresql-binaries.zip` | PostgreSQL binaries zip (for the fresh-install test) |

The right version is used as it is; a wrong one is replaced by a download, and the old file kept as `.old` until the
download succeeds. A file whose version cannot be read is used with a note to check it.

For a PC with no internet: download the files on another PC (the table below has the addresses; for the wheels run
`python -m pip download -r installer\requirements.txt -d wheels --only-binary=:all: --platform win_amd64 --python-version 3.12`),
copy them into the folders above, install Inno Setup 6 and Python 3.12 on the build PC from their installers, then:
```
powershell -ExecutionPolicy Bypass -File installer\build.ps1 -MetabaseVersion v0.56.9 -Offline
```
`-Offline` never downloads: it lists every missing or wrong-version file at once and stops. Simplest way to prepare:
run build.ps1 once on a PC with internet and copy its `installer\runtimes`, `installer\wheels`, `installer\testkit`
and `Prerequisites` folders across.

## If a download fails
Download that file by hand and save it under the name shown, then run `build.ps1` again.

| Save as | Where to get it |
|---|---|
| `installer\runtimes\postgresql-16-windows-x64.exe` | https://www.enterprisedb.com/downloads/postgres-postgresql-downloads (16.x, Windows x86-64) |
| `installer\runtimes\python-3.12-amd64.exe` | https://www.python.org/downloads/release/python-31210/ (Windows installer 64-bit) |
| `installer\runtimes\temurin-21-jre-x64.msi` | https://adoptium.net/temurin/releases/?version=21 (JRE, Windows x64, .msi) |
| `installer\runtimes\metabase.jar` | https://www.metabase.com/start/oss/jar (the version passed to build.ps1) |
| `installer\runtimes\caddy.exe` | https://caddyserver.com/download (Windows amd64) |
| `Prerequisites\ojdbc8.jar` | https://repo1.maven.org/maven2/com/oracle/database/jdbc/ojdbc8/ (19.x) or Oracle's JDBC download page |

Optional, only for an OPERA database on Oracle 11.2: Instant Client Basic Light 19 (Windows x64) unzipped into
`Prerequisites\instantclient_19_xx` - https://www.oracle.com/database/technologies/instant-client/winx64-64-downloads.html

## Licence texts (before giving Setup.exe to another business)
Copy each component's licence next to `Licences\LICENCE.txt`: PostgreSQL, Python, Temurin, Metabase (AGPL-3.0,
with the link to its source), Caddy, Oracle Free Use Terms. `LICENCE.txt` is a draft until legal review (spec 10.9).
Not needed for the internal test server.

## Test on a test server (never the live one first)
1. New install, one property, through all 14 wizard stages; acceptance PDF says ACCEPTED (all outcome checks green).
2. Two OPERA properties with different fiscal years (read-only test OPERA); property switch and per-property
   Metabase collections.
3. Upgrade over a **copy** of an existing server (a VM snapshot or a restored backup - never the live one):
   settings kept, passwords moved into `config\secrets.dat` (`.env` shows "moved to"), step 4 shows "Existing
   databases backed up and test-restored before any change" (files in `backups\pre-upgrade`), reports unchanged,
   acceptance ACCEPTED. Then restore the pre-upgrade backup into a scratch database once to prove the way back works.
4. Uninstall: services and scheduled tasks removed; database, backups and config kept.
Send the wizard's support bundle (bottom of every wizard page) and the acceptance PDF after each test.

## What is never in the package
`config\` (settings, `.env`, passwords) and any guest data or OPERA extract.
