"""Manager Flash (PDF), the daily flash rebuilt from the warehouse.

Page 1: the flash in the standard layout (Day / MTD / YTD, this year and last year) with the
        change vs last year for MTD and YTD.
Page 2: what moved (revenue lines vs last year), and checks: revenue lines vs OPERA's Total
        Revenue, revenue codes not yet assigned to a flash line.
Figures come from OPERA's Manager Report and Financial Department Codes exports, loaded by
load_flash_xml.py. YTD is calendar year to date (as OPERA prints it).

    python flash_report.py                     # latest business date loaded
    python flash_report.py --date 2026-11-25
Output: C:\\OperaAnalytics\\reports\\flash\\Manager_Flash_<date>.pdf
"""
import argparse
from datetime import date, datetime
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from common import BASE_DIR, get_logger, pg_connect
from version import stamp

log = get_logger("flash_report")
import settings as APPSET  # v9: names from config/settings.json
HOTEL = APPSET.org_name().upper()
NAVY, LIGHT, RULE, GREEN, RED = "#1F3A5F", "#EEF2F6", "#C9D2DC", "#2E7D32", "#C0392B"
ST = {
    "title": ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=13, leading=15, alignment=1, textColor=colors.HexColor(NAVY)),
    "sub": ParagraphStyle("s", fontName="Helvetica", fontSize=8.5, leading=10, alignment=1, textColor=colors.HexColor("#444444")),
    "h2": ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=10, leading=13, spaceBefore=6, spaceAfter=3,
                         textColor=colors.HexColor(NAVY)),
    "small": ParagraphStyle("sm", fontName="Helvetica", fontSize=7, leading=8.6, textColor=colors.HexColor("#555555")),
    "cell": ParagraphStyle("c", fontName="Helvetica", fontSize=7.5, leading=9),
}


def fmt_val(v, f):
    if v is None:
        return ""
    v = float(v)
    if f == "P":
        return f"{v:,.2f}"
    if f == "C":
        if abs(v) < 0.005:
            return "-"
        return f"({abs(v):,.2f})" if v < 0 else f"{v:,.2f}"
    return f"({abs(v):,.0f})" if v < 0 else f"{v:,.0f}"


def change(ty, ly, f):
    """% change for counts and money, points for percentages."""
    if ty is None or ly is None:
        return "", None
    ty, ly = float(ty), float(ly)
    if f == "P":
        d = ty - ly
        return (f"{d:+.1f} pts" if abs(d) >= 0.05 else "0.0 pts"), d
    if abs(ly) < 0.005:
        return ("" if abs(ty) < 0.005 else "new"), None
    d = 100 * (ty - ly) / abs(ly)
    return f"{d:+.1f}%", d


def build(pg, bdate, out):
    with pg.cursor() as c:
        c.execute("SELECT * FROM reporting.v_flash WHERE business_date = %s ORDER BY line_order", (bdate,))
        names = [d.name for d in c.description]
        lines = [dict(zip(names, r)) for r in c.fetchall()]
        c.execute("SELECT MIN(source) FROM hotel.v_flash_mgr_all WHERE business_date = %s", (bdate,))
        source = c.fetchone()[0] or "OPERA report"
        c.execute("SELECT * FROM reporting.v_flash_check WHERE business_date = %s", (bdate,))
        chk = c.fetchone()
        c.execute("SELECT trx_code, description, day_amount, mtd_amount, ytd_amount FROM reporting.v_flash_unmapped "
                  "WHERE business_date = %s ORDER BY ABS(ytd_amount) DESC NULLS LAST", (bdate,))
        unmapped = c.fetchall()
    if not lines:
        raise SystemExit(f"No flash loaded for {bdate} - run load_flash_xml.py first")
    ly_year = bdate.year - 1

    # ---------------- page 1: the flash
    hdr1 = ["", str(bdate.year), "", "", str(ly_year), "", "", "Change vs last year", ""]
    hdr2 = ["Description", "DAY", "MTD", "YTD", "DAY", "MTD", "YTD", "MTD", "YTD"]
    data, style, sec_prev = [hdr1, hdr2], [], None
    for i, r in enumerate(lines, start=2):
        f = r["fmt"]
        cm, dm = change(r["mtd_ty"], r["mtd_ly"], f) if not r["day_only"] else ("", None)
        cy, dy = change(r["ytd_ty"], r["ytd_ly"], f) if not r["day_only"] else ("", None)
        data.append([r["label"], fmt_val(r["day_ty"], f), fmt_val(r["mtd_ty"], f), fmt_val(r["ytd_ty"], f),
                     fmt_val(r["day_ly"], f), fmt_val(r["mtd_ly"], f), fmt_val(r["ytd_ly"], f), cm, cy])
        if r["section"] != sec_prev and sec_prev is not None:
            style.append(("LINEABOVE", (0, i), (-1, i), 0.8, colors.HexColor(NAVY)))
        sec_prev = r["section"]
        if r["bold"]:
            style += [("FONT", (0, i), (6, i), "Helvetica-Bold", 6.8), ("BACKGROUND", (0, i), (-1, i), colors.HexColor(LIGHT))]
        # colour the change: green good, red bad (for cancellations / no-shows / OOO a rise is bad)
        bad_up = any(k in r["label"] for k in ("Cancel", "No Show", "Out of Order", "Out of Service", "Turnaway",
                                                "Early Departure", "Refunds", "Available Rooms", "Dirty"))
        for col, d in ((7, dm), (8, dy)):
            if d is not None and abs(d) >= 0.05:
                good = (d > 0) != bad_up
                style.append(("TEXTCOLOR", (col, i), (col, i), colors.HexColor(GREEN if good else RED)))
    widths = [2.3 * inch] + [0.72 * inch] * 6 + [0.56 * inch] * 2
    t = Table(data, colWidths=widths, repeatRows=2, rowHeights=[10, 10] + [7.95] * len(lines))
    t.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, -1), "Helvetica", 6.8),
        ("FONT", (0, 0), (-1, 1), "Helvetica-Bold", 7),
        ("TEXTCOLOR", (0, 0), (-1, 1), colors.white),
        ("BACKGROUND", (0, 0), (-1, 1), colors.HexColor(NAVY)),
        ("SPAN", (1, 0), (3, 0)), ("SPAN", (4, 0), (6, 0)), ("SPAN", (7, 0), (8, 0)),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"), ("ALIGN", (1, 0), (-1, 1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 0.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 0.6),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor(NAVY)),
        ("LINEAFTER", (3, 0), (3, -1), 0.8, colors.HexColor(NAVY)),
        ("LINEAFTER", (6, 0), (6, -1), 0.8, colors.HexColor(NAVY)),
        ("LINEBELOW", (0, 2), (-1, -1), 0.2, colors.HexColor(RULE)),
        ("FONT", (7, 2), (8, -1), "Helvetica", 6.4),
    ] + style))
    story = [Paragraph(HOTEL, ST["title"]),
             Paragraph(f"MANAGER FLASH &nbsp;|&nbsp; {bdate:%A %d %B %Y}", ST["sub"]), Spacer(1, 4), t,
             Spacer(1, 3),
             Paragraph(("Source: built directly from OPERA (night-audit statistics and posted transactions). " if source == "Live" else
                        "Source: OPERA Manager Report and Financial Department Codes (net). ") + "MTD / YTD = calendar month and year "
                       f"to date; {ly_year} = same dates last year. Change in green = better than last year, red = worse. "
                       "Revenue lines are grouped by OPERA transaction code and add up to OPERA's Total Revenue.", ST["small"])]

    # ---------------- page 2: what moved and checks
    story += [PageBreak(), Paragraph(f"Manager Flash - what moved, and checks ({bdate:%d %b %Y})", ST["h2"])]
    rev = [r for r in lines if r["section"] == "Revenue" and r["label"] != "Total Revenue"]
    movers = sorted(rev, key=lambda r: -abs(float(r["mtd_ty"] or 0) - float(r["mtd_ly"] or 0)))[:10]
    d2 = [["Revenue line", "MTD this year", "MTD last year", "Change", "%", "YTD this year", "YTD last year", "%"]]
    for r in movers:
        a, b = float(r["mtd_ty"] or 0), float(r["mtd_ly"] or 0)
        d2.append([r["label"], fmt_val(a, "C"), fmt_val(b, "C"), fmt_val(a - b, "C"), change(a, b, "C")[0],
                   fmt_val(r["ytd_ty"], "C"), fmt_val(r["ytd_ly"], "C"), change(r["ytd_ty"], r["ytd_ly"], "C")[0]])
    story += [Paragraph("Biggest revenue movements this month vs the same days last year", ST["cell"]), Spacer(1, 2),
              simple_table(d2, [2.0 * inch] + [0.82 * inch] * 7)]

    story += [Spacer(1, 8), Paragraph("Checks", ST["h2"])]
    if chk:
        ok = all(abs(float(x or 0)) <= 0.01 for x in chk[1:])
        story.append(Paragraph(
            ("Revenue lines add up to OPERA's Total Revenue for the day, month and year. "
             if ok else f"Revenue lines differ from OPERA's Total Revenue by {chk[1]} / {chk[2]} / {chk[3]} (day / MTD / YTD). ")
            + "Payments and refunds are excluded from revenue; refunds and paid-outs are shown as a memo line.", ST["cell"]))
    if unmapped:
        d3 = [["Code", "Description", "Day", "MTD", "YTD"]] + [
            [u[0], u[1], fmt_val(u[2], "C"), fmt_val(u[3], "C"), fmt_val(u[4], "C")] for u in unmapped[:20]]
        story += [Spacer(1, 4), Paragraph("Revenue codes not yet assigned to a flash line (shown in 'Other revenue (codes "
                                          "not mapped)'). Assign them in hotel.flash_revenue_map:", ST["cell"]),
                  Spacer(1, 2), simple_table(d3, [0.7 * inch, 2.8 * inch, 1.1 * inch, 1.1 * inch, 1.1 * inch], left=(0, 1))]
    else:
        story.append(Paragraph("Every revenue code with a balance is assigned to a flash line.", ST["cell"]))
    note = BASE_DIR / "config" / "flash_note.txt"      # v9.2.2: the property's own note, if any (private)
    if note.exists():
        story += [Spacer(1, 8), Paragraph(__import__("xml.sax.saxutils", fromlist=["escape"]).escape(note.read_text(encoding="utf-8").strip()), ST["small"])]

    def frame(canv, doc):
        canv.saveState()
        canv.setFont("Helvetica", 6.5)
        canv.setFillColor(colors.HexColor("#777777"))
        canv.drawString(0.4 * inch, 0.25 * inch, f"Aedn Analytics - prepared {datetime.now():%d %b %Y %H:%M}. Confidential.")
        canv.drawRightString(letter[0] - 0.4 * inch, 0.25 * inch, f"Page {doc.page}")
        canv.restoreState()
        stamp(canv, letter[0], 0.12, logo=False)   # one dense page: no room for the logo

    doc = SimpleDocTemplate(str(out), pagesize=letter, leftMargin=0.4 * inch, rightMargin=0.4 * inch,
                            topMargin=0.28 * inch, bottomMargin=0.38 * inch, title=f"{HOTEL} Manager Flash {bdate}",
                            author="Aedn Analytics")
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return out


def simple_table(data, widths, left=(0,)):
    t = Table(data, colWidths=widths, repeatRows=1)
    st = [("FONT", (0, 0), (-1, -1), "Helvetica", 7.5), ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
          ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(NAVY)),
          ("ALIGN", (0, 0), (-1, -1), "RIGHT"), ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor(NAVY)),
          ("LINEBELOW", (0, 1), (-1, -1), 0.2, colors.HexColor(RULE)),
          ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]
    st += [("ALIGN", (c, 0), (c, -1), "LEFT") for c in left]
    t.setStyle(TableStyle(st))
    return t


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", type=date.fromisoformat)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    with pg_connect() as pg:
        with pg.cursor() as c:
            c.execute("SELECT to_regclass('hotel.v_flash_mgr_all') IS NOT NULL")
            if not c.fetchone()[0]:
                raise SystemExit("The Manager Flash SQL is not applied yet. Run:  python build_forecast.py   then try again.")
            c.execute("SELECT MAX(business_date) FROM hotel.v_flash_mgr_all" + (" WHERE business_date <= %s" if a.date else ""),
                      (a.date,) if a.date else ())
            bdate = c.fetchone()[0]
        if bdate is None:
            raise SystemExit("No flash loaded yet - put the two OPERA XML files in imports\\flash and run load_flash_xml.py")
        out = a.out or (BASE_DIR / "reports" / "flash" / f"Manager_Flash_{bdate:%Y-%m-%d}.pdf")
        out.parent.mkdir(parents=True, exist_ok=True)
        build(pg, bdate, out)
    log.info("Manager Flash written: %s", out)
    print(f"Manager Flash written: {out}")


if __name__ == "__main__":
    main()
