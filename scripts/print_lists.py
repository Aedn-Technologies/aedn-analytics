"""Front desk lists with guest names, printed straight from OPERA (read-only).

Arrivals, Guests in house and Departures, in a print-ready landscape layout with totals.
Names are read from OPERA at the moment of printing; nothing is stored in the analytics database.
The PDF goes to C:\\OperaAnalytics\\reports\\frontdesk and is deleted automatically after
FRONTDESK_KEEP_DAYS days (default 7), so guest lists do not pile up on the server.

    python print_lists.py                          # all three lists for today (OPERA business date)
    python print_lists.py --list arrivals --date 2026-12-24
    python print_lists.py --list inhouse --open    # open the PDF to print
"""
import argparse
import os
import sys
import time
from datetime import date, datetime

from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from common import BASE_DIR, get_logger, oracle_connect
from currency import code as currency_code
import live_reports as L
from version import stamp

log = get_logger("print_lists")
import settings as APPSET  # v9: names come from config/settings.json
HOTEL = APPSET.org_name()
OUT_DIR = BASE_DIR / "reports" / "frontdesk"
KEEP_DAYS = int(os.getenv("FRONTDESK_KEEP_DAYS", "7"))
NAVY, LIGHT, RULE = "#1F3A5F", "#EEF2F6", "#C9D2DC"
TITLES = {"arrivals": "Arrivals", "inhouse": "Guests in House", "departures": "Departures"}
# columns printed (from the live query) and widths in inches - landscape letter has 10" usable
COLUMNS = [("Room", 0.5), ("Last name", 1.1), ("First name", 0.9), ("VIP", 0.35), ("Visit", 0.35), ("Confirmation", 0.7),
           ("Status", 0.6), ("Arrival", 0.55), ("Departure", 0.55), ("Nights", 0.4), ("ETA", 0.45),
           ("Room type", 0.6), ("Rate code", 0.65), ("Rate", 0.6), ("Adults", 0.4), ("Children", 0.4),
           ("Agent / company", 0.9)]   # 10.0" = landscape letter inside 0.5" margins
HEADER = {"Confirmation": "Conf. no", "Departure": "Depart", "Children": "Child", "Room type": "Type",
          "Agent / company": "Agent / company"}
WRAP = {"Last name", "First name", "Agent / company"}
CELL = ParagraphStyle("c", fontName="Helvetica", fontSize=7, leading=8.4)
TITLE = ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=13, leading=15, textColor=colors.HexColor(NAVY))
SUB = ParagraphStyle("s", fontName="Helvetica", fontSize=8, leading=10, textColor=colors.HexColor("#444444"))


def business_date(ora):
    with ora.cursor() as c:
        c.execute(f"SELECT TRUNC({L.BUSINESS_DATE}) FROM dual")
        v = c.fetchone()[0]
        return v.date() if v else date.today()


def fetch(ora, probe, kind, d):
    sql = L.guest_list_sql(probe, kind, ":d", "'EXPECTED AND CHECKED IN'" if kind == "arrivals" else None)
    with ora.cursor() as c:
        c.execute(sql, {"d": d} if "\n:d" in sql else {})
        names = [x[0] for x in c.description]
        return [dict(zip(names, r)) for r in c.fetchall()]


def cell(v, name):
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%d-%b")
    if name == "Rate":
        return f"{float(v):,.2f}"
    if isinstance(v, (int, float)):
        return f"{v:g}"
    if name in WRAP:
        return Paragraph(str(v).replace("&", "&amp;").replace("<", "&lt;"), CELL)
    return str(v)


def section(kind, d, rows):
    title = TITLES[kind] + ("" if kind == "inhouse" else f" - {d:%A %d %B %Y}")
    adults = sum(float(r.get("Adults") or 0) for r in rows)
    children = sum(float(r.get("Children") or 0) for r in rows)
    rooms = len({r.get("Room") or r.get("Confirmation") for r in rows})
    story = [Paragraph(f"{HOTEL} · {title}", TITLE),
             Paragraph(f"{len(rows)} guests · {rooms} rooms · {adults:g} adults · {children:g} children · "
                       f"printed {datetime.now():%d %b %Y %H:%M} live from OPERA", SUB), Spacer(1, 6)]
    # drop optional columns nobody fills in (e.g. ETA), give the space to names and agent
    cols = [(c, w) for c, w in COLUMNS if c not in ("ETA", "VIP", "Visit") or any(r.get(c) for r in rows)]
    spare = sum(w for _, w in COLUMNS) - sum(w for _, w in cols)
    cols = [(c, w + (spare / 3 if c in WRAP else 0)) for c, w in cols]
    rate_ix = [c for c, _ in cols].index("Rate")
    data = [[f"Rate ({currency_code()})" if c == "Rate" else HEADER.get(c, c) for c, _ in cols]] + [[cell(r.get(c), c) for c, _ in cols] for r in rows]
    if not rows:
        data.append(["No guests."] + [""] * (len(cols) - 1))
    t = Table(data, colWidths=[w * inch for _, w in cols], repeatRows=1)
    t.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7), ("FONT", (0, 1), (-1, -1), "Helvetica", 7),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(NAVY)),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor(LIGHT)]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor(RULE)), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (rate_ix, 0), (rate_ix, -1), "RIGHT"), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    story.append(t)
    return story


def purge_old():
    if not OUT_DIR.exists():
        return
    cutoff = time.time() - KEEP_DAYS * 86400
    for f in OUT_DIR.glob("*.pdf"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", choices=["arrivals", "inhouse", "departures", "all"], default="all")
    ap.add_argument("--date", type=date.fromisoformat, help="default: OPERA business date")
    ap.add_argument("--open", action="store_true", help="open the PDF when done (to print)")
    a = ap.parse_args()
    kinds = ["arrivals", "inhouse", "departures"] if a.list == "all" else [a.list]

    with oracle_connect() as ora:
        probe = L.Probe(ora)
        miss = sorted({t for k in kinds for t in probe.missing(*L.NEEDS[k])})
        if miss:
            sys.exit(f"Cannot print: no read access to {', '.join(miss)} (DBA grant needed).")
        d = a.date or business_date(ora)
        story = []
        for i, k in enumerate(kinds):
            rows = fetch(ora, probe, k, d)
            log.info("%s %s: %d guests", TITLES[k], d, len(rows))
            if i:
                story.append(PageBreak())
            story += section(k, d, rows)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    purge_old()
    out = OUT_DIR / f"{'Front_desk' if a.list == 'all' else TITLES[a.list].replace(' ', '_')}_{d:%Y-%m-%d}_{datetime.now():%H%M}.pdf"

    def footer(canv, doc):
        canv.saveState()
        canv.setFont("Helvetica", 7)
        canv.setFillColor(colors.HexColor("#666666"))
        canv.drawString(0.5 * inch, 0.35 * inch, "Contains guest details - for front office use. Destroy after use.")
        canv.drawRightString(10.5 * inch, 0.35 * inch, f"Page {doc.page}")
        canv.restoreState()
        stamp(canv, 11 * inch)

    SimpleDocTemplate(str(out), pagesize=landscape(letter), leftMargin=0.5 * inch, rightMargin=0.5 * inch,
                      topMargin=0.5 * inch, bottomMargin=0.55 * inch, title=f"{HOTEL} front desk lists {d}",
                      author="Aedn Analytics").build(story, onFirstPage=footer, onLaterPages=footer)
    print(f"Saved {out}")
    if a.open and hasattr(os, "startfile"):
        os.startfile(out)  # noqa: S606 - Windows: opens in the PDF viewer for printing


if __name__ == "__main__":
    main()
