"""Guest birthdays from OPERA's own Birthday report (PR_BIRTHDAY), for the Birthdays report.

Why: OPERA can encrypt birth dates (NAME.BIRTH_DATE_STR) and decodes them only for its own logged-in users, so the
read-only account sees no birth dates. OPERA's Birthday report, run by a user allowed to "View Unmasked Birth Date",
does show them. Save that report as a file (File button or a scheduled report, XML), then either:
  * put it in C:\\OperaAnalytics\\imports\\birthdays  (run_etl.py picks it up every 15 minutes), or
  * upload it in the Print portal: Birthdays - "Upload birthday file", or the Control Panel button.

Only the OPERA profile number and the day and month of birth are kept (hotel.guest_birthdays). Names, birth year,
age, room and rate are dropped while the file is read, and the file is deleted afterwards. Nothing is written to OPERA.

Placeholder dates: some booking channels fill in a made-up birth date (many guests sharing one date, or exactly 30-31
years before around now). Those are kept but marked, and the report shows "Check: possible placeholder".

    python load_birthdays.py                    # process the import folder
    python load_birthdays.py --file report.xml  # one file (the file is deleted afterwards unless --keep)
"""
import argparse
import re
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from common import BASE_DIR, ensure_audit_table, finish_run, get_logger, pg_connect, start_run

log = get_logger("load_birthdays")
IMPORT_DIR = BASE_DIR / "imports" / "birthdays"
CARD_TAG = "Birthdays during the stay [birthdays/table]"
SHARED_LIMIT = 4          # this many profiles or more on the same full birth date = placeholder
MONTHS = {m: i for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV",
                                      "DEC"), 1)}

DDL = """
CREATE TABLE IF NOT EXISTS hotel.guest_birthdays (
    name_id      BIGINT PRIMARY KEY,
    birth_mmdd   CHAR(4) NOT NULL,
    suspect      BOOLEAN NOT NULL DEFAULT false,
    first_seen   DATE NOT NULL DEFAULT CURRENT_DATE,
    last_seen    DATE NOT NULL DEFAULT CURRENT_DATE
);
COMMENT ON TABLE hotel.guest_birthdays IS
  'OPERA profile number and day/month of birth only, from OPERA''s Birthday report file (load_birthdays.py). No names, no year.';
"""


def _year(yy, today):
    y = 2000 + yy
    return y if y <= today.year else 1900 + yy


def parse_date(text, today):
    """OPERA writes 04-JAN-73 (BIRTH_DATE) or 01-04-73 (C_BIRTH_DATE, month first); also accepts ISO dates."""
    t = (text or "").strip().upper()
    if not t:
        return None
    m = re.fullmatch(r"(\d{1,2})-([A-Z]{3})-(\d{2}|\d{4})", t)
    try:
        if m:
            y = int(m[3])
            return date(y if y > 99 else _year(y, today), MONTHS[m[2]], int(m[1]))
        m = re.fullmatch(r"(\d{1,2})[-/](\d{1,2})[-/](\d{2}|\d{4})", t)
        if m:
            y = int(m[3])
            return date(y if y > 99 else _year(y, today), int(m[1]), int(m[2]))
        m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2}).*", t)
        if m:
            return date(int(m[1]), int(m[2]), int(m[3]))
    except (KeyError, ValueError):
        return None
    return None


def parse(data, today=None):
    """(profile number -> full birth date) from an OPERA Birthday report XML (bytes or str). Raises ValueError when the
    file is not a birthday report."""
    today = today or date.today()
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"not a readable XML file ({e})") from None
    found = {}
    for el in root.iter():
        kids = {c.tag.upper(): (c.text or "") for c in el if len(c) == 0}
        if "NAME_ID" not in kids:
            continue
        d = parse_date(kids.get("BIRTH_DATE"), today) or parse_date(kids.get("C_BIRTH_DATE"), today)
        nid = kids["NAME_ID"].strip()
        if d and nid.isdigit():
            found[int(nid)] = d
    if not found and root.tag.upper() != "PR_BIRTHDAY":
        raise ValueError("this is not OPERA's Birthday report (no profile numbers with birth dates found)")
    return found


def placeholders(found, today=None):
    """Profile numbers whose birth date looks made up: shared by many profiles in the file, or exactly 30 or 31 years before a
    date within 60 days of today (the pattern one booking channel writes)."""
    today = today or date.today()
    by_date = defaultdict(set)
    for nid, d in found.items():
        by_date[d].add(nid)
    out = set()
    for d, ids in by_date.items():
        near = False
        for yrs in (30, 31):
            try:
                shifted = d.replace(year=d.year + yrs)
            except ValueError:      # 29 Feb
                shifted = date(d.year + yrs, 3, 1)
            near = near or abs((shifted - today).days) <= 60
        if len(ids) >= SHARED_LIMIT or near:
            out |= ids
    return out


def store(found, sus):
    """Upsert profile -> day and month. Returns (profiles in file, new, changed)."""
    rows = [(nid, d.strftime("%m%d"), nid in sus) for nid, d in found.items()]
    with pg_connect() as pg:
        ensure_audit_table(pg)
        with pg.cursor() as cur:
            cur.execute(DDL)
        run_id = start_run(pg, "load_birthdays")
        with pg.cursor() as cur:
            cur.execute("SELECT name_id, birth_mmdd, suspect FROM hotel.guest_birthdays WHERE name_id = ANY(%s)",
                        ([r[0] for r in rows],))
            old = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
            cur.executemany("""
                INSERT INTO hotel.guest_birthdays (name_id, birth_mmdd, suspect) VALUES (%s, %s, %s)
                ON CONFLICT (name_id) DO UPDATE SET birth_mmdd = EXCLUDED.birth_mmdd, suspect = EXCLUDED.suspect,
                                                    last_seen = CURRENT_DATE""", rows)
        new = sum(1 for r in rows if r[0] not in old)
        changed = sum(1 for r in rows if r[0] in old and old[r[0]] != (r[1], r[2]))
        finish_run(pg, run_id, "success", len(rows), f"{len(rows)} profiles, {new} new, {changed} changed, "
                                                     f"{len(sus)} possible placeholders")
    return len(rows), new, changed


def status():
    """(profiles, possible placeholders, last upload date) - for the portal and Control Panel."""
    try:
        with pg_connect() as pg, pg.cursor() as cur:
            cur.execute("SELECT count(*), count(*) FILTER (WHERE suspect), max(last_seen) FROM hotel.guest_birthdays")
            return cur.fetchone()
    except Exception:  # noqa: BLE001 - table not made yet
        return 0, 0, None


def source_rows(days=400):
    """(profile number, MMDD, suspect) seen in a file in the last `days` days - used by live_reports.py."""
    try:
        with pg_connect() as pg, pg.cursor() as cur:
            cur.execute("SELECT name_id, birth_mmdd, suspect FROM hotel.guest_birthdays "
                        "WHERE last_seen >= CURRENT_DATE - %s ORDER BY name_id", (days,))
            return cur.fetchall()
    except Exception:  # noqa: BLE001
        return []


def refresh_cards():
    """Put the new list into the Birthdays report in Metabase (the card reads OPERA live; the list travels inside its
    SQL between the BDAY_SRC markers). Returns a short note."""
    try:
        import build_dashboard as bd
        import live_reports as L
        from common import setting
        if not setting("MB_API_KEY"):     # never ask for a password here (runs unattended and from the portal)
            return "Saved. Metabase's Birthdays report will pick it up at the next 'Build the Reports menu'."
        bd.login()
        n = 0
        for c in bd.items(bd.api("GET", "/api/card?f=all")):
            if c.get("archived") or not str(c.get("name", "")).endswith(CARD_TAG):
                continue
            q = c["dataset_query"]
            sql = q["native"]["query"]
            if L.BDAY_START not in sql:
                continue
            old = sql[sql.index(L.BDAY_START):sql.index(L.BDAY_END)]
            new_src = L.birthday_source("V_ANALYTICS_BIRTHDAYS v" in old)   # keep the view only if it was used
            q["native"]["query"] = re.sub(re.escape(L.BDAY_START) + ".*?" + re.escape(L.BDAY_END),
                                          lambda _m: new_src, sql, flags=re.S)
            bd.api("PUT", f"/api/card/{c['id']}", {"dataset_query": q})
            n += 1
        return (f"Birthdays report updated in Metabase ({n} card{'s' if n != 1 else ''})." if n else
                "Metabase's Birthdays report is from an older build: run 'Build the Reports menu' once.")
    except BaseException as e:  # noqa: BLE001 - SystemExit from bd.api included; the data is stored anyway
        log.warning("Birthdays card not refreshed: %s", e)
        return "Saved. Metabase's Birthdays report will pick it up at the next 'Build the Reports menu'."


def import_bytes(data, label="upload", today=None):
    """Read, keep profile + day/month, refresh Metabase. Returns a one-line result for the person."""
    found = parse(data, today)
    if not found:
        return "The file has no guests with a birth date. In OPERA, tick 'View Unmasked Birth Date' and widen the dates."
    sus = placeholders(found, today)
    total, new, changed = store(found, sus)
    log.info("Birthdays %s: %d profiles, %d new, %d changed, %d possible placeholders", label, total, new, changed, len(sus))
    note = refresh_cards()
    return (f"{total} guests with a birth date read ({new} new, {changed} changed, {len(sus)} marked as possible "
            f"placeholder dates). {note}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", help="one OPERA Birthday report XML")
    ap.add_argument("--keep", action="store_true", help="do not delete the file afterwards")
    a = ap.parse_args()
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    rej = IMPORT_DIR / "rejected"
    for old in (rej.glob("*") if rej.exists() else []):      # files set aside may hold names: gone after 7 days
        if (datetime.now().timestamp() - old.stat().st_mtime) > 7 * 86400:
            old.unlink(missing_ok=True)
    files = [Path(a.file)] if a.file else sorted(IMPORT_DIR.glob("*.xml"), key=lambda p: p.stat().st_mtime) \
        if IMPORT_DIR.exists() else []
    if not files:
        return
    bad = 0
    for f in files:
        try:
            print(import_bytes(f.read_bytes(), f.name))
        except ValueError as e:
            bad += 1
            log.error("%s: %s", f.name, e)
            print(f"{f.name}: {e}")
            if not a.file:            # keep it aside so it is not read every 15 minutes
                (IMPORT_DIR / "rejected").mkdir(exist_ok=True)
                f.replace(IMPORT_DIR / "rejected" / f"{datetime.now():%Y%m%d_%H%M%S}_{f.name}")
            continue
        if not a.keep:
            f.unlink(missing_ok=True)   # it holds guest names: never left behind
    if bad and a.file:
        sys.exit(1)


if __name__ == "__main__":
    main()
