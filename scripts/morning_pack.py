"""Morning outlook PDF: after the night-audit load, print the forward-looking reports (default: Occupancy
Forecast - next 14 nights, Forecast Changes and Forecast by Market and Room Type) and join them into one PDF,
"Two-week outlook YYYY-MM-DD.pdf", in the morning folder - ready to print or share before the morning meeting.

Settings (hotel.forecast_settings, Control Panel > Settings):
  morning_pack_reports    report keys, comma separated (empty = off)
  morning_pack_folder     folder (empty = C:\\OperaAnalytics\\reports\\morning; a shared folder path works)
  morning_pack_keep_days  days to keep old copies (default 60)

No guest names: the default reports hold figures and group (block) names only.
    python morning_pack.py            (run_etl.py runs it once a day after the night-audit load)
"""
import re
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path

from common import BASE_DIR, get_logger, pg_connect

HERE = Path(__file__).resolve().parent
log = get_logger("morning_pack")


def setting(cur, name, default):
    try:
        cur.execute("SELECT value FROM hotel.forecast_settings WHERE setting = %s", (name,))
        row = cur.fetchone()
        return row[0] if row and row[0] is not None else default
    except Exception:  # noqa: BLE001
        cur.connection.rollback()
        return default


def main():
    with pg_connect() as pg, pg.cursor() as c:
        keys = [k.strip() for k in setting(c, "morning_pack_reports", "occforecast,fcchanges,fcmix").split(",")
                if k.strip()]
        folder = setting(c, "morning_pack_folder", "").strip()
        keep = int(setting(c, "morning_pack_keep_days", "60") or 60)
    if not keys:
        print("Morning outlook PDF is off (morning_pack_reports is empty).")
        return
    from print_report import GUEST_LISTS, NAMES_INSIDE        # never put guest-name lists in a shared folder
    keys = [k for k in keys if k not in NAMES_INSIDE and k not in GUEST_LISTS]
    out_dir = Path(folder) if folder else BASE_DIR / "reports" / "morning"
    out_dir.mkdir(parents=True, exist_ok=True)

    import settings as APPSET
    results = []
    for code in (APPSET.codes() if APPSET.multi_property() else [None]):   # v9: one outlook per property
        out, problems = pack(keys, out_dir, code)
        results.append((code, out, problems))
    cut = time.time() - keep * 86400            # old copies
    for f in out_dir.glob("Two-week outlook *.pdf"):
        if f.stat().st_mtime < cut:
            f.unlink(missing_ok=True)
    for code, out, problems in results:
        for p in problems:
            log.warning("morning pack%s: %s", f" {code}" if code else "", p)
        if out:
            print(f"Saved {out}" + (f"  ({len(problems)} report(s) not included: {'; '.join(problems)})" if problems else ""))
            log.info("morning pack saved %s at %s", out, datetime.now())
    if not any(out for _, out, _ in results):
        sys.exit("Morning outlook PDF: nothing printed")


def pack(keys, out_dir, code=None):
    """Print the reports for one property (v9; code None = the only property) and merge them."""
    pdfs, problems = [], []
    for k in keys:
        t0 = time.time()
        try:
            cmd = [sys.executable, str(HERE / "print_report.py"), "--report", k] + (["--property", code] if code else [])
            res = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=300)
            m = re.search(r"Saved (.+\.pdf)", res.stdout)
            if res.returncode == 0 and m:
                pdfs.append(Path(m.group(1).strip()))
                log.info("morning pack: %s printed in %.0fs", k, time.time() - t0)
            else:
                problems.append(f"{k}: {(res.stderr or res.stdout).strip().splitlines()[-1:] or ['failed']}")
        except subprocess.TimeoutExpired:
            problems.append(f"{k}: took longer than 5 minutes")
    if not pdfs:
        problems.append("nothing printed")
        return None, problems

    out = out_dir / (f"Two-week outlook {date.today():%Y-%m-%d}.pdf" if not code
                     else f"Two-week outlook {code} {date.today():%Y-%m-%d}.pdf")
    try:
        from pypdf import PdfWriter
        w = PdfWriter()
        for p in pdfs:
            w.append(str(p))
        with open(out, "wb") as fh:
            w.write(fh)
    except ImportError:            # without pypdf: copy the PDFs side by side
        import shutil
        for n, p in enumerate(pdfs, 1):
            shutil.copy2(p, out_dir / f"Two-week outlook {date.today():%Y-%m-%d} - {n} {p.stem}.pdf")
        out = out_dir

    return out, problems


if __name__ == "__main__":
    main()
