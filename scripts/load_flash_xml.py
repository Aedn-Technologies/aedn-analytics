"""Load OPERA's Manager Report and Financial Department Codes XML exports (the two files the
ManagerFlash.xlsm workbook imported) into the warehouse, then build the Manager Flash PDF.

Drop the files into C:\\OperaAnalytics\\imports\\flash (any file names ending .xml). The script
recognises each file by its content, works out the business date from the Manager Report, loads
both, moves them to imports\\flash\\done\\<date>\\ and writes the PDF to
C:\\OperaAnalytics\\reports\\flash\\Manager_Flash_<date>.pdf.
run_etl.py calls this every 15 minutes, so the flash appears soon after the files arrive.

    python load_flash_xml.py                                  # process the import folder
    python load_flash_xml.py --mgr manager_report.xml --fin findeptcodes.xml
    python load_flash_xml.py --no-pdf
Reads report files only - nothing is written to OPERA.
"""
import argparse
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

from common import BASE_DIR, ensure_audit_table, finish_run, get_logger, pg_connect, refresh_discrepancies, start_run

log = get_logger("load_flash_xml")
IMPORT_DIR = BASE_DIR / "imports" / "flash"
PERIOD = {"DAY": "DAY", "MONTH": "MTD", "YEAR": "YTD"}


def kind(path):
    for _, el in ET.iterparse(path, events=("start",)):
        return {"MANAGER_REPORT": "mgr", "FINDEPTCODES": "fin"}.get(el.tag)


def num(s):
    try:
        return float(s) if s not in (None, "") else None
    except ValueError:
        return None


def parse_mgr(path):
    """Rows (code, description, fmt, order, period, year_label, amount) and the business date."""
    root = ET.parse(path).getroot()
    rows = []
    for g in root.iter("G_MASTER_VALUE"):
        code, desc = g.findtext("SUB_GRP_1"), g.findtext("DESCRIPTION")
        fmt, order = g.findtext("AMOUNT_FORMAT_TYPE"), int(g.findtext("SUB_GRP_1_ORDER") or 0)
        for h in g.iter("G_HEADING_1_ORDER"):
            p = PERIOD.get((h.findtext("HEADING_2") or "").upper())
            if p:
                rows.append((code, desc, fmt, order, p, int(h.findtext("HEADING_1")), num(h.findtext(".//SUM_AMOUNT"))))
    # Business date from the room inventory line: month-to-date and year-to-date room counts
    phys = {(p, y): a for c, _, _, _, p, y, a in rows if c == "PHYSICAL_ROOMS"}
    year = max(y for _, _, _, _, _, y, _ in rows)
    day_rooms = phys.get(("DAY", year))
    if not day_rooms:
        raise SystemExit(f"{path}: cannot find 'Total Rooms in Hotel' to work out the business date")
    day_of_month = round(phys[("MTD", year)] / day_rooms)
    day_of_year = round(phys[("YTD", year)] / day_rooms)
    bdate = date(year, 1, 1) + timedelta(days=day_of_year - 1)
    if bdate.day != day_of_month:
        raise SystemExit(f"{path}: business date unclear (day {day_of_month} vs {bdate}); load with --date")
    return rows, bdate, year


def parse_fin(path):
    root = ET.parse(path).getroot()
    rows = []
    for g in root.iter("G_TRX_CODE"):
        code, desc = (g.findtext("TRX_CODE") or "").strip(), g.findtext("DESCRIPTION")
        for h in g.iter("G_HEADING1"):
            p = PERIOD.get((h.findtext("HEADING1") or "").upper())
            if p and (h.findtext("HEADING2") or "Actual") == "Actual":
                for a in h.iter("G_AMOUNT"):
                    rows.append((code, desc, a.findtext("TRX_TYPE"), p, int(h.findtext("HEADER_YEAR")),
                                 num(a.findtext("AMOUNT"))))
    return rows


def load(pg, mgr_path, fin_path, bdate=None):
    mrows, mdate, year = parse_mgr(mgr_path)
    bdate = bdate or mdate
    frows = parse_fin(fin_path) if fin_path else []
    if frows and max(r[4] for r in frows) != year:
        raise SystemExit(f"{fin_path} is for {max(r[4] for r in frows)}, the Manager Report for {year} - not a pair")
    with pg.cursor() as c:
        c.execute("DELETE FROM hotel.flash_mgr WHERE business_date = %s", (bdate,))
        with c.copy("COPY hotel.flash_mgr (business_date, code, description, fmt, line_order, period, yr, amount) FROM STDIN") as cp:
            for code, desc, fmt, order, p, y, a in mrows:
                cp.write_row((bdate, code, desc, fmt, order, p, year - y, a))
        if frows:
            c.execute("DELETE FROM hotel.flash_fin WHERE business_date = %s", (bdate,))
            agg = {}
            for code, desc, typ, p, y, a in frows:
                k = (code, p, year - y)
                d, t, s = agg.get(k, (desc, typ, 0.0))
                agg[k] = (d, t, s + (a or 0))
            with c.copy("COPY hotel.flash_fin (business_date, trx_code, description, trx_type, period, yr, amount) FROM STDIN") as cp:
                for (code, p, yr), (d, t, s) in agg.items():
                    cp.write_row((bdate, code, d, t, p, yr, round(s, 2)))
        c.execute("SELECT day_difference, mtd_difference, ytd_difference FROM reporting.v_flash_check WHERE business_date = %s",
                  (bdate,))
        chk = c.fetchone()
    pg.commit()
    log.info("Flash %s loaded: %d manager-report values, %d transaction-code values", bdate, len(mrows), len(frows))
    if chk and any(abs(float(x or 0)) > 0.01 for x in chk):
        log.warning("Revenue lines differ from OPERA Total Revenue by %s (day/MTD/YTD) - check hotel.flash_revenue_map", chk)
    return bdate


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mgr", type=Path)
    ap.add_argument("--fin", type=Path)
    ap.add_argument("--date", type=date.fromisoformat, help="override the business date")
    ap.add_argument("--no-pdf", action="store_true")
    a = ap.parse_args()

    if a.mgr:
        pairs = [(a.mgr, a.fin)]
    else:
        IMPORT_DIR.mkdir(parents=True, exist_ok=True)
        files = sorted(IMPORT_DIR.glob("*.xml"), key=lambda p: p.stat().st_mtime)
        mgrs = [f for f in files if kind(f) == "mgr"]
        fins = [f for f in files if kind(f) == "fin"]
        if not mgrs:
            if fins:
                log.info("Financial file waiting for its Manager Report in %s", IMPORT_DIR)
            return
        # pair each Manager Report with the financial file closest in time
        pairs = []
        for m in mgrs:
            f = min(fins, key=lambda x: abs(x.stat().st_mtime - m.stat().st_mtime), default=None)
            if f is not None and abs(f.stat().st_mtime - m.stat().st_mtime) > 6 * 3600:
                f = None
            if f is not None:
                fins.remove(f)
            pairs.append((m, f))

    done = []
    with pg_connect() as pg:
        ensure_audit_table(pg)
        for m, f in pairs:
            run_id = start_run(pg, "load_flash_xml")
            try:
                bdate = load(pg, m, f, a.date)
                finish_run(pg, run_id, "success", 1)
            except BaseException as e:
                pg.rollback()
                finish_run(pg, run_id, "failed", 0, repr(e))
                log.error("Could not load %s: %r", m, e)
                continue
            if f is None:
                log.warning("%s: no Financial Department Codes file - revenue lines left as before", bdate)
            if not a.mgr:
                arch = IMPORT_DIR / "done" / bdate.isoformat()
                arch.mkdir(parents=True, exist_ok=True)
                for p in (m, f):
                    if p is not None:
                        shutil.move(str(p), str(arch / p.name))
            done.append(bdate)
        if done:
            refresh_discrepancies(pg)

    if done and not a.no_pdf:
        for d in sorted(set(done)):
            subprocess.run([sys.executable, str(Path(__file__).with_name("flash_report.py")), "--date", d.isoformat()],
                           check=False)


if __name__ == "__main__":
    main()
