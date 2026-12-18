"""Executive Report (PDF, landscape Letter).

Built from OPERA data in the analytics warehouse, in the layout of the Financial Short
Form and Financial Highlights packs:
  1. Highlights (auto-written) and key figures
  2. Short Form scorecard: Budget / This year / Last year / 2 years ago - month and fiscal YTD
  3. Paid room nights by guest region and booking source (month and fiscal YTD vs last year)
  4. Travel agents and tour operators: production vs last year, and bookings on the books
  5. Occupancy forecast by month to fiscal year end, and daily actual vs forecast
  6. Trends: weekly paid occupancy, monthly room revenue, 12-month pace
  7. Cancellations & no-shows, demand alerts
  8. Glossary
Costs and profit lines (F&B, payroll, opex) will be added when NetSuite data is connected.

    python executive_report.py                   # as of the latest closed night
    python executive_report.py --month 2026-10   # month-end report for October 2026
Output: C:\\OperaAnalytics\\reports\\<Organisation>_Executive_Report_<YYYY-MM>.pdf
Needs:  pip install reportlab matplotlib
"""
import argparse
import calendar
import io
import os
from datetime import date, datetime, timedelta

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.enums import TA_LEFT  # noqa: E402
from reportlab.lib.pagesizes import landscape, letter  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import inch  # noqa: E402
from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer,  # noqa: E402
                                Table, TableStyle)

from common import BASE_DIR, pg_connect  # noqa: E402
from version import stamp  # noqa: E402

import settings as APPSET  # v9
RESORT = os.getenv("OPERA_RESORT_RUN") or APPSET.default_code()   # run_etl sets it for each property
import settings as APPSET  # v9: names come from config/settings.json
HOTEL = APPSET.org_name()
# Wording on every page - change in config\.env without touching this file
REPORT_TITLE = os.getenv("REPORT_TITLE", "Executive Report")
CONFIDENTIAL = os.getenv("REPORT_FOOTER", "Confidential - management information.")
CUR = os.getenv("CURRENCY_SYMBOL", "$")
from currency import code as currency_code  # noqa: E402
NAVY, BLUE, GREY, LIGHT, GREEN, RED, ORANGE = "#1F3A5F", "#2F6FB3", "#A7B4C2", "#EEF2F6", "#3E8E41", "#C0392B", "#E8913A"

ST = {
    "title": ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=18, textColor=colors.white, leading=22),
    "sub": ParagraphStyle("s", fontName="Helvetica", fontSize=10, textColor=colors.white, leading=13),
    "h1": ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=13, textColor=colors.HexColor(NAVY), leading=16, spaceAfter=6),
    "h2": ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=10.5, textColor=colors.HexColor(NAVY), leading=13, spaceAfter=4, spaceBefore=6),
    "body": ParagraphStyle("b", fontName="Helvetica", fontSize=10, leading=14, alignment=TA_LEFT),
    "bullet": ParagraphStyle("bl", fontName="Helvetica", fontSize=10.5, leading=15, leftIndent=12, bulletIndent=0),
    "small": ParagraphStyle("sm", fontName="Helvetica", fontSize=8, leading=10, textColor=colors.HexColor("#555555")),
    "cell": ParagraphStyle("c", fontName="Helvetica", fontSize=8.5, leading=10.5),
    "kpi_v": ParagraphStyle("kv", fontName="Helvetica-Bold", fontSize=17, leading=20, textColor=colors.HexColor(NAVY)),
    "hdr": ParagraphStyle("hd", fontName="Helvetica-Bold", fontSize=8, leading=9.5, textColor=colors.white, alignment=1),
    "kpi_l": ParagraphStyle("kl", fontName="Helvetica", fontSize=8.5, leading=10.5, textColor=colors.HexColor("#444444")),
}


# ----------------------------------------------------------------- formatting
def num(v, d=0):
    return "-" if v is None else f"{v:,.{d}f}"


def pct(v, d=2):
    return "-" if v is None else f"{v:,.{d}f}%"


def usd(v, d=0):
    return "-" if v is None else f"{CUR}{v:,.{d}f}"


def chg(a, b, d=1):
    if a is None or b in (None, 0):
        return "-"
    return f"{(a / b - 1) * 100:+.{d}f}%"


def pts(a, b):
    return "-" if a is None or b is None else f"{a - b:+.1f} pts"


def shift_years(d, yrs):
    try:
        return d.replace(year=d.year - yrs)
    except ValueError:      # 29 Feb
        return d.replace(year=d.year - yrs, day=28)


def fy_start(d):
    return APPSET.fy_start(d)


def fy_label(d):
    return APPSET.fy_label(d)


# ----------------------------------------------------------------- data
class Data:
    def __init__(self, pg, as_of):
        self.pg, self.as_of = pg, as_of
        self.rooms = self.one("SELECT total_rooms FROM administration.property_settings WHERE resort = %s", RESORT)

    def q(self, sql, *args):
        with self.pg.cursor() as c:
            c.execute(sql, args)
            names = [d.name for d in c.description]
            return [dict(zip(names, r)) for r in c.fetchall()]

    def one(self, sql, *args):
        r = self.q(sql, *args)
        return list(r[0].values())[0] if r else None

    def stats(self, d_from, d_to):
        r = self.q("""
            SELECT COUNT(*) days, SUM(total_rooms) avail, SUM(paid_rooms) paid, SUM(rooms_occupied) occ,
                   SUM(comp_rooms + hu_rooms) comp_hu, SUM(room_revenue) room_rev, SUM(fb_revenue + other_revenue) other_rev,
                   SUM(total_revenue) total_rev, SUM(guest_nights) guests, SUM(arrival_rooms) arrivals,
                   SUM(cancelled_rooms) cancels, SUM(no_show_rooms) noshows
            FROM hotel.daily_actuals WHERE resort = %s AND business_date BETWEEN %s AND %s""", RESORT, d_from, d_to)[0]
        a = {k: (float(v) if v is not None else None) for k, v in r.items()}
        av = a["avail"] or None
        a.update(
            paid_occ=100 * a["paid"] / av if av and a["paid"] is not None else None,
            total_occ=100 * a["occ"] / av if av and a["occ"] is not None else None,
            comp_hu_pct=100 * a["comp_hu"] / av if av and a["comp_hu"] is not None else None,
            adr=a["room_rev"] / a["paid"] if a["paid"] else None,
            revpar=a["room_rev"] / av if av and a["room_rev"] is not None else None,
            trevpar=a["total_rev"] / av if av and a["total_rev"] is not None else None,
            rev_guest=a["total_rev"] / a["guests"] if a["guests"] else None,
            alos=a["occ"] / a["arrivals"] if a["arrivals"] else None)
        return a

    def budget(self, d_from, d_to):
        rows = self.q("""SELECT month, budget_paid_room_nights, budget_room_revenue, budget_total_revenue, budget_comp_hu_pct
                         FROM hotel.budget_monthly WHERE resort = %s AND month BETWEEN %s AND %s ORDER BY month""",
                      RESORT, d_from.replace(day=1), d_to)
        if not rows:
            return None
        out = {"paid": 0.0, "room_rev": 0.0, "total_rev": 0.0, "avail": 0.0, "comp_hu_pct": None}
        for r in rows:
            m = r["month"]
            dim = calendar.monthrange(m.year, m.month)[1]
            last = min(d_to, date(m.year, m.month, dim))
            first = max(d_from, m)
            share = ((last - first).days + 1) / dim
            out["paid"] += float(r["budget_paid_room_nights"] or 0) * share
            out["room_rev"] += float(r["budget_room_revenue"] or 0) * share
            out["total_rev"] += float(r["budget_total_revenue"] or 0) * share
            out["avail"] += self.rooms * ((last - first).days + 1)
            out["comp_hu_pct"] = float(r["budget_comp_hu_pct"]) if r["budget_comp_hu_pct"] is not None else out["comp_hu_pct"]
        for k in ("paid", "room_rev", "total_rev"):
            out[k] = out[k] or None
        out["paid_occ"] = 100 * out["paid"] / out["avail"] if out["avail"] and out["paid"] else None
        out["adr"] = out["room_rev"] / out["paid"] if out["paid"] else None
        return out

    def mix(self, dimension, d_from, d_to):
        col = {"region": "m.region", "source": "COALESCE(m.cfo_source, m.source_code)"}[dimension]
        return self.q(f"""
            SELECT {col} AS value, SUM(m.paid_rooms) AS paid, SUM(m.room_revenue) AS rev
            FROM hotel.daily_mix m
            WHERE m.resort = %s AND m.business_date BETWEEN %s AND %s GROUP BY 1 ORDER BY 2 DESC""", RESORT, d_from, d_to)

    def agents(self, d_from, d_to):
        """Paid room nights and room revenue by travel agent / account for a date range."""
        return {r["account_id"]: r for r in self.q("""
            SELECT COALESCE(m.agent_id, m.company_id) AS account_id,
                   CASE WHEN COALESCE(m.agent_id, m.company_id) IS NULL THEN 'No travel agent on booking'
                        ELSE COALESCE(MAX(a.account_name), 'Profile #' || COALESCE(m.agent_id, m.company_id)) END AS account,
                   SUM(m.paid_rooms) AS paid, SUM(m.room_revenue) AS rev
            FROM hotel.daily_mix m LEFT JOIN hotel.v_account a ON a.account_id = COALESCE(m.agent_id, m.company_id)
            WHERE m.resort = %s AND m.business_date BETWEEN %s AND %s GROUP BY 1""", RESORT, d_from, d_to)}


# ----------------------------------------------------------------- building blocks
def table(data, col_widths, bold_rows=(), header_rows=1, zebra=False, align_left_cols=(0,), total_row=None):
    data = [[Paragraph(c, ST["hdr"]) if (i < header_rows and isinstance(c, str) and c) else c for c in r]
            for i, r in enumerate(data)]
    t = Table(data, colWidths=col_widths, repeatRows=header_rows)
    style = [
        ("FONT", (0, 0), (-1, -1), "Helvetica", 8.5),
        ("FONT", (0, 0), (-1, header_rows - 1), "Helvetica-Bold", 8.5),
        ("TEXTCOLOR", (0, 0), (-1, header_rows - 1), colors.white),
        ("BACKGROUND", (0, 0), (-1, header_rows - 1), colors.HexColor(NAVY)),
        ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor(NAVY)),
        ("LINEBELOW", (0, header_rows), (-1, -1), 0.25, colors.HexColor("#C9D2DC")),
        ("TOPPADDING", (0, 0), (-1, -1), 3.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
    ]
    for c in align_left_cols:
        style.append(("ALIGN", (c, 0), (c, -1), "LEFT"))
    for r in bold_rows:
        style += [("FONT", (0, r), (-1, r), "Helvetica-Bold", 8.5), ("BACKGROUND", (0, r), (-1, r), colors.HexColor(LIGHT))]
    if zebra:
        for r in range(header_rows, len(data)):
            if (r - header_rows) % 2:
                style.append(("BACKGROUND", (0, r), (-1, r), colors.HexColor("#F7F9FB")))
    if total_row is not None:
        style += [("FONT", (0, total_row), (-1, total_row), "Helvetica-Bold", 8.5),
                  ("LINEABOVE", (0, total_row), (-1, total_row), 0.8, colors.HexColor(NAVY))]
    t.setStyle(TableStyle(style))
    return t


def chart_image(fig, w, h):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=200, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return Image(buf, width=w, height=h)


def style_axes(ax, title):
    ax.set_title(title, loc="left", fontsize=10, fontweight="bold", color=NAVY)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.spines["left"].set_color("#999999")
    ax.spines["bottom"].set_color("#999999")
    ax.tick_params(labelsize=7.5, colors="#444444")
    ax.grid(axis="y", color="#E5E9EE", linewidth=0.6)
    ax.set_axisbelow(True)


def legend_below(ax, ncol=3):
    ax.legend(fontsize=6.5, frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.16), ncol=ncol)


def kpi_boxes(items):
    cells = [[Paragraph(v, ST["kpi_v"]) for _, v, _ in items],
             [Paragraph(f"<b>{l}</b><br/>{s}", ST["kpi_l"]) for l, _, s in items]]
    t = Table(cells, colWidths=[(10 * inch) / len(items)] * len(items))
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#C9D2DC")),
                           ("INNERGRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#C9D2DC")),
                           ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F7F9FB")),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                           ("LEFTPADDING", (0, 0), (-1, -1), 8)]))
    return t


# ----------------------------------------------------------------- report
def build(pg, as_of, out_path):
    D = Data(pg, as_of)
    m_from = as_of.replace(day=1)
    fy_from = fy_start(as_of)
    month_name = as_of.strftime("%B %Y")
    full_month = as_of.day == calendar.monthrange(as_of.year, as_of.month)[1]
    period_note = month_name if full_month else f"{month_name} (to {as_of:%d %b})"

    S = {}
    for key, (a, b) in {"m": (m_from, as_of), "y": (fy_from, as_of)}.items():
        for yrs in (0, 1, 2):
            S[(key, yrs)] = D.stats(shift_years(a, yrs), shift_years(b, yrs))
        S[(key, "bud")] = D.budget(a, b)
    m0, m1, m2, mb = S[("m", 0)], S[("m", 1)], S[("m", 2)], S[("m", "bud")]
    y0, y1, y2, yb = S[("y", 0)], S[("y", 1)], S[("y", 2)], S[("y", "bud")]

    fc_month = D.q("SELECT * FROM reporting.v_forecast_monthly WHERE resort = %s ORDER BY month", RESORT)
    pace = D.q("SELECT * FROM reporting.v_pace_monthly WHERE resort = %s ORDER BY month LIMIT 12", RESORT)
    canc = D.q("""SELECT * FROM reporting.v_cancellation_impact WHERE resort = %s AND stay_month BETWEEN %s AND %s
                  ORDER BY stay_month DESC""", RESORT, shift_years(m_from, 1), m_from + timedelta(days=95))
    alerts = D.q("""SELECT * FROM reporting.v_demand_alerts WHERE resort = %s AND alert IS NOT NULL AND days_ahead < 45
                    ORDER BY stay_date LIMIT 14""", RESORT)
    gloss = D.q("SELECT term, meaning FROM reporting.v_glossary ORDER BY ord")
    built = datetime.now()

    story = []
    W = 10 * inch

    # -------- page 1: highlights
    story.append(Paragraph("Executive Highlights", ST["h1"]))
    story.append(kpi_boxes([
        ("Paid occupancy - month", pct(m0["paid_occ"], 1), f"LY {pct(m1['paid_occ'], 1)} ({pts(m0['paid_occ'], m1['paid_occ'])})"),
        ("Avg rate per paid room", usd(m0["adr"], 2), f"LY {usd(m1['adr'], 2)} ({chg(m0['adr'], m1['adr'])})"),
        ("Room revenue - month", usd(m0["room_rev"]), f"LY {usd(m1['room_rev'])} ({chg(m0['room_rev'], m1['room_rev'])})"),
        ("Paid occupancy - FYTD", pct(y0["paid_occ"], 1), f"LY {pct(y1['paid_occ'], 1)} ({pts(y0['paid_occ'], y1['paid_occ'])})"),
        ("Room revenue - FYTD", usd(y0["room_rev"]), f"LY {usd(y1['room_rev'])} ({chg(y0['room_rev'], y1['room_rev'])})"),
    ]))
    story.append(Spacer(1, 10))
    bullets = []
    bud_txt = f" and budget of <b>{pct(mb['paid_occ'], 1)}</b>" if mb and mb.get("paid_occ") else ""
    bullets.append(f"<b>{period_note}</b> paid occupancy was <b>{pct(m0['paid_occ'])}</b> vs <b>{pct(m1['paid_occ'])}</b> "
                   f"for the same period last year{bud_txt} (two years ago: {pct(m2['paid_occ'])}).")
    if m0["paid_occ"] is not None and m1["paid_occ"] is not None and abs(m0["paid_occ"] - m1["paid_occ"]) > 20:
        bullets.append("<i>The change against last year is unusually large - last year may have been affected by an "
                       "exceptional event; the two-years-ago comparison is shown for context.</i>")
    bullets.append(f"Average rate per paid room was <b>{usd(m0['adr'], 2)}</b> vs {usd(m1['adr'], 2)} last year "
                   f"(<b>{chg(m0['adr'], m1['adr'])}</b>); room revenue <b>{usd(m0['room_rev'])}</b> vs {usd(m1['room_rev'])} "
                   f"({chg(m0['room_rev'], m1['room_rev'])})" + (f", budget {usd(mb['room_rev'])}." if mb else "."))
    bullets.append(f"<b>Fiscal year to date</b> ({fy_label(as_of)}, from {APPSET.fy_since()}): paid occupancy <b>{pct(y0['paid_occ'])}</b> vs "
                   f"{pct(y1['paid_occ'])} last year; room revenue <b>{usd(y0['room_rev'])}</b> vs {usd(y1['room_rev'])} "
                   f"({chg(y0['room_rev'], y1['room_rev'])}); total revenue {usd(y0['total_rev'])}.")
    cur = next((r for r in fc_month if r["month"] == m_from), None)
    if cur and not full_month:
        bullets.append(f"<b>Month-end projection</b> ({month_name}): paid occupancy <b>{pct(float(cur['forecast_paid_occ_pct']), 1)}</b> "
                       f"(likely {pct(float(cur['forecast_low_pct']), 1)} - {pct(float(cur['forecast_high_pct']), 1)}), "
                       f"room revenue about <b>{usd(float(cur['forecast_room_revenue']))}</b>.")
    nxt = [r for r in pace if r["month"] > m_from][:3]
    if nxt:
        parts = [f"{r['month']:%b} {pct(float(r['on_books_pct']), 1)} on the books vs {pct(float(r['stly_pct'] or 0), 1)} "
                 f"same time last year" for r in nxt]
        bullets.append("<b>Booking pace:</b> " + "; ".join(parts) + ".")
    this_canc = next((r for r in canc if r["stay_month"] == m_from), None)
    if this_canc and this_canc["cancelled_reservations"]:
        bullets.append(f"<b>Cancellations</b> for {month_name} arrivals: {num(this_canc['cancelled_reservations'])} bookings lost "
                       f"({num(this_canc['lost_by_agent'] or 0)} cancelled by phone / e-mail, {num(this_canc['lost_online'] or 0)} online), "
                       f"{num(this_canc['cancelled_room_nights'])} room nights, about {usd(float(this_canc['cancelled_revenue'] or 0))}; "
                       f"no-shows {num(this_canc['no_show_bookings'] or 0)} bookings.")
    for btxt in bullets:
        story.append(Paragraph(btxt, ST["bullet"], bulletText="•"))
    story.append(Spacer(1, 6))
    fm = D.q("""SELECT month, paid_occ_pct, ly_paid_occ_pct, ly2_paid_occ_pct, budget_paid_occ_pct FROM reporting.v_exec_monthly
                WHERE resort = %s AND month BETWEEN %s AND %s ORDER BY month""", RESORT, fy_from, m_from)
    if fm:
        import numpy as np
        fig, ax = plt.subplots(figsize=(10, 2.3))
        x = np.arange(len(fm))
        f = lambda r, k: float(r[k]) if r[k] is not None else float("nan")  # noqa: E731
        ax.bar(x - 0.27, [f(r, "paid_occ_pct") for r in fm], width=0.27, color=BLUE, label="This year")
        ax.bar(x, [f(r, "ly_paid_occ_pct") for r in fm], width=0.27, color=GREY, label="Last year")
        ax.bar(x + 0.27, [f(r, "ly2_paid_occ_pct") for r in fm], width=0.27, color="#D6DCE3", label="2 years ago")
        if any(r["budget_paid_occ_pct"] for r in fm):
            ax.plot(x, [f(r, "budget_paid_occ_pct") for r in fm], color=ORANGE, marker="o", markersize=4, linewidth=0,
                    label="Budget")
        ax.set_xticks(x, [r["month"].strftime("%b") + ("*" if r["month"] == m_from and not full_month else "") for r in fm])
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.0f}%"))
        ax.set_ylim(0, 100)
        style_axes(ax, f"Paid occupancy by month - {fy_label(as_of)} (* month in progress, same days compared)")
        ax.legend(fontsize=6.5, frameon=False, loc="upper left", bbox_to_anchor=(1.0, 1.0))
        story.append(chart_image(fig, 10 * inch, 2.3 * inch))
    story.append(Spacer(1, 4))
    story.append(Paragraph("Occupancy and revenue are from OPERA night-audit statistics. Paid occupancy excludes complimentary "
                           "and house-use rooms. Last year compares the same calendar dates. Costs and profit will be added from "
                           "NetSuite in a later phase.", ST["small"]))
    story.append(PageBreak())

    # -------- page 2: Short Form scorecard
    story.append(Paragraph(f"Financial Short Form - {month_name} (OPERA lines)", ST["h1"]))
    hdr1 = ["", "MONTH", "", "", "", "FISCAL YEAR TO DATE", "", "", ""]
    ly_lbl, ly2_lbl = str(as_of.year - 1), str(as_of.year - 2)
    hdr2 = ["", "Budget", as_of.strftime("%b %Y"), f"{as_of:%b} {ly_lbl}", f"{as_of:%b} {ly2_lbl}",
            "Budget", fy_label(as_of), fy_label(shift_years(as_of, 1)), fy_label(shift_years(as_of, 2))]

    def row(label, key, f, bud_key=None):
        b = lambda s: f(s.get(bud_key)) if (s and bud_key and s.get(bud_key) is not None) else "-"  # noqa: E731
        return [label, b(mb), f(m0[key]), f(m1[key]), f(m2[key]), b(yb), f(y0[key]), f(y1[key]), f(y2[key])]

    p2 = lambda v: pct(v, 2)  # noqa: E731
    u0 = lambda v: usd(v, 0)  # noqa: E731
    u2 = lambda v: usd(v, 2)  # noqa: E731
    n0 = lambda v: num(v, 0)  # noqa: E731
    rows = [hdr1, hdr2,
            row("Paid Room Nights", "paid", n0, "paid"),
            row("Paid Occupancy", "paid_occ", p2, "paid_occ"),
            row("Comp & House Use", "comp_hu_pct", p2, "comp_hu_pct"),
            row("Total Occupancy", "total_occ", p2),
            row("Room Revenue", "room_rev", u0, "room_rev"),
            row("Avg. Rate per Paid Room (US$)", "adr", u2, "adr"),
            row("RevPAR - Room Revenue per Available Room", "revpar", u2),
            row("F&B and Other Revenue", "other_rev", u0),
            row("Total Revenue", "total_rev", u0, "total_rev"),
            row("TRevPAR - Total Revenue per Available Room", "trevpar", u2),
            row("Guest Nights", "guests", n0),
            row("Total Revenue per Guest Night", "rev_guest", u2),
            row("Arriving Rooms", "arrivals", n0),
            row("Average Length of Stay (nights)", "alos", lambda v: num(v, 1)),
            row("Cancelled Rooms", "cancels", n0),
            row("No-Show Rooms", "noshows", n0)]
    t = table(rows, [2.6 * inch] + [0.92 * inch] * 8, bold_rows=(2, 3, 6, 7, 10), header_rows=2)
    t.setStyle(TableStyle([("SPAN", (1, 0), (4, 0)), ("SPAN", (5, 0), (8, 0)), ("ALIGN", (1, 0), (-1, 1), "CENTER"),
                           ("LINEAFTER", (4, 0), (4, -1), 1.2, colors.HexColor(NAVY))]))
    story.append(t)
    story.append(Spacer(1, 6))
    story.append(Paragraph("Budget shows '-' until the budget file is loaded (hotel.budget_monthly). For a month in progress "
                           "the budget is pro-rated by days. Room revenue is as posted in OPERA, before travel-agent commission.",
                           ST["small"]))
    story.append(PageBreak())

    # -------- page 3: mix
    story.append(Paragraph(f"Paid Room Nights by Guest Region and Booking Source - {period_note}", ST["h1"]))

    def mix_table(dimension, label):
        cur_m = {r["value"]: r for r in D.mix(dimension, m_from, as_of)}
        ly_m = {r["value"]: r for r in D.mix(dimension, shift_years(m_from, 1), shift_years(as_of, 1))}
        cur_y = {r["value"]: r for r in D.mix(dimension, fy_from, as_of)}
        ly_y = {r["value"]: r for r in D.mix(dimension, shift_years(fy_from, 1), shift_years(as_of, 1))}
        keys = sorted(set(cur_y) | set(ly_y), key=lambda k: -float((cur_y.get(k) or {}).get("paid") or 0))[:10]
        tm = sum(float(r["paid"] or 0) for r in cur_m.values()) or 1
        tlm = sum(float(r["paid"] or 0) for r in ly_m.values()) or 1
        ty = sum(float(r["paid"] or 0) for r in cur_y.values()) or 1
        tly = sum(float(r["paid"] or 0) for r in ly_y.values()) or 1
        g = lambda d, k: float((d.get(k) or {}).get("paid") or 0)  # noqa: E731
        data = [[label, "Month", "%", "LY", "%", "+/-", "FYTD", "%", "LY", "%", "+/-"]]
        for k in keys:
            data.append([k, num(g(cur_m, k)), pct(100 * g(cur_m, k) / tm, 1), num(g(ly_m, k)), pct(100 * g(ly_m, k) / tlm, 1),
                         num(g(cur_m, k) - g(ly_m, k)), num(g(cur_y, k)), pct(100 * g(cur_y, k) / ty, 1),
                         num(g(ly_y, k)), pct(100 * g(ly_y, k) / tly, 1), num(g(cur_y, k) - g(ly_y, k))])
        data.append(["Total paid room nights", num(tm), "100%", num(tlm), "100%", num(tm - tlm),
                     num(ty), "100%", num(tly), "100%", num(ty - tly)])
        return table(data, [2.2 * inch] + [0.78 * inch] * 10, total_row=len(data) - 1, zebra=True)

    story.append(Paragraph("Guest region (from the guest's country in OPERA)", ST["h2"]))
    story.append(mix_table("region", "Region"))
    story.append(Spacer(1, 8))
    story.append(Paragraph("Booking source - Hotel Direct (DIRHTL), ReservHotel (DIRCRS), Groups (group blocks), "
                           "Tour Operator by guest region", ST["h2"]))
    story.append(mix_table("source", "Source"))
    story.append(PageBreak())

    # -------- page 4: travel agents
    story.append(Paragraph(f"Travel Agent and Tour Operator Production - {period_note}", ST["h1"]))
    am, alm = D.agents(m_from, as_of), D.agents(shift_years(m_from, 1), shift_years(as_of, 1))
    ay, aly = D.agents(fy_from, as_of), D.agents(shift_years(fy_from, 1), shift_years(as_of, 1))
    main_src = {r["account_id"]: r["main_source"] for r in D.q(
        "SELECT account_id, main_source FROM reporting.v_agent_production WHERE resort = %s AND period = 'FYTD'", RESORT)}
    f0 = lambda d, k, c: float((d.get(k) or {}).get(c) or 0)  # noqa: E731
    tot_y = sum(float(r["rev"] or 0) for r in ay.values()) or 1
    ranked = sorted([k for k in set(ay) | set(aly) if k is not None], key=lambda k: -f0(ay, k, "rev"))[:15]
    data = [["", "", "Month", "", "", "Fiscal year to date", "", "", "", "", ""],
            ["Travel agent / tour operator", "Main source", "Room nights", "Room revenue", "LY revenue",
             "Room nights", "Room revenue", "Avg rate", "% of room rev.", "LY revenue", "+/- vs LY"]]
    for k in ranked:
        name = (ay.get(k) or aly.get(k))["account"]
        data.append([Paragraph(name, ST["cell"]), Paragraph(main_src.get(k) or "-", ST["cell"]),
                     num(f0(am, k, "paid")), usd(f0(am, k, "rev")), usd(f0(alm, k, "rev")),
                     num(f0(ay, k, "paid")), usd(f0(ay, k, "rev")),
                     usd(f0(ay, k, "rev") / f0(ay, k, "paid"), 2) if f0(ay, k, "paid") else "-",
                     pct(100 * f0(ay, k, "rev") / tot_y, 1), usd(f0(aly, k, "rev")),
                     chg(f0(ay, k, "rev"), f0(aly, k, "rev"))])
    agent_rows = [k for k in ay if k is not None]
    sub = lambda d, c, keys: sum(f0(d, k, c) for k in keys)  # noqa: E731
    all_agents = set(k for k in set(am) | set(alm) | set(ay) | set(aly) if k is not None)
    data.append(["All travel agents / tour operators", "", num(sub(am, "paid", all_agents)), usd(sub(am, "rev", all_agents)),
                 usd(sub(alm, "rev", all_agents)), num(sub(ay, "paid", all_agents)), usd(sub(ay, "rev", all_agents)),
                 usd(sub(ay, "rev", all_agents) / sub(ay, "paid", all_agents), 2) if sub(ay, "paid", all_agents) else "-",
                 pct(100 * sub(ay, "rev", all_agents) / tot_y, 1), usd(sub(aly, "rev", all_agents)),
                 chg(sub(ay, "rev", all_agents), sub(aly, "rev", all_agents))])
    data.append(["No travel agent on booking", "", num(f0(am, None, "paid")), usd(f0(am, None, "rev")),
                 usd(f0(alm, None, "rev")), num(f0(ay, None, "paid")), usd(f0(ay, None, "rev")),
                 usd(f0(ay, None, "rev") / f0(ay, None, "paid"), 2) if f0(ay, None, "paid") else "-",
                 pct(100 * f0(ay, None, "rev") / tot_y, 1), usd(f0(aly, None, "rev")),
                 chg(f0(ay, None, "rev"), f0(aly, None, "rev"))])
    t = table(data, [2.15 * inch, 1.55 * inch] + [0.7 * inch, 0.85 * inch, 0.85 * inch, 0.7 * inch, 0.85 * inch,
                                                  0.65 * inch, 0.6 * inch, 0.85 * inch, 0.6 * inch],
              header_rows=2, zebra=True, align_left_cols=(0, 1), bold_rows=(len(data) - 2,))
    t.setStyle(TableStyle([("SPAN", (2, 0), (4, 0)), ("SPAN", (5, 0), (10, 0)), ("ALIGN", (2, 0), (-1, 0), "CENTER"),
                           ("LINEAFTER", (4, 0), (4, -1), 1.2, colors.HexColor(NAVY))]))
    story.append(t)
    story.append(Spacer(1, 6))
    otb = D.q("""SELECT account, next_6m_revenue, stly_12m_revenue, next_12m_revenue, change_vs_stly
                 FROM reporting.v_agent_otb_summary WHERE resort = %s AND account <> 'No travel agent on booking'
                 ORDER BY next_12m_revenue DESC NULLS LAST LIMIT 10""", RESORT)
    if otb:
        fig, ax = plt.subplots(figsize=(10, 2.35))
        names = [r["account"][:28] for r in otb][::-1]
        ty_v = [float(r["next_12m_revenue"] or 0) / 1000 for r in otb][::-1]
        ly_v = [float(r["stly_12m_revenue"] or 0) / 1000 for r in otb][::-1]
        yy = range(len(names))
        ax.barh([y + 0.2 for y in yy], ty_v, height=0.4, color=BLUE, label="On the books now - next 12 months")
        ax.barh([y - 0.2 for y in yy], ly_v, height=0.4, color=GREY, label="Same time last year")
        ax.set_yticks(list(yy)); ax.set_yticklabels(names, fontsize=7)
        ax.xaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: f"${v:,.0f}k"))
        style_axes(ax, "Top 10 agents - room revenue already booked for the next 12 months vs same time last year")
        ax.grid(axis="x", color="#E5E9EE", linewidth=0.6); ax.grid(axis="y", visible=False)
        ax.legend(fontsize=6.5, frameon=False, loc="lower right")
        story.append(chart_image(fig, W, 2.35 * inch))
    story.append(Paragraph("Account = the travel agent / tour operator profile on the OPERA booking. Room revenue as posted at "
                           "night audit, before agent commission. LY = same days last year. On-the-books figures are as of "
                           "today, whatever month the report covers.", ST["small"]))
    story.append(PageBreak())

    # -------- page 5: forecast
    story.append(Paragraph(f"Occupancy Forecast @ {as_of + timedelta(days=1):%d %B %Y}", ST["h1"]))
    data = [["Month", "Forecast paid occ.", "Likely range", "On the books", "Last year actual", "2 years ago", "Budget",
             "Forecast room revenue"]]
    for r in fc_month:
        f = lambda k: float(r[k]) if r[k] is not None else None  # noqa: E731
        data.append([r["month"].strftime("%b %Y") + ("*" if r["month_started"] else ""), pct(f("forecast_paid_occ_pct"), 1),
                     f"{pct(f('forecast_low_pct'), 1)} - {pct(f('forecast_high_pct'), 1)}", pct(f("on_books_paid_occ_pct"), 1),
                     pct(f("ly_paid_occ_pct"), 1), pct(f("ly2_paid_occ_pct"), 1), pct(f("budget_paid_occ_pct"), 1),
                     usd(f("forecast_room_revenue"))])
    left = table(data, [1.1 * inch, 1.25 * inch, 1.6 * inch, 1.15 * inch, 1.25 * inch, 1.1 * inch, 1.0 * inch, 1.55 * inch],
                 zebra=True)
    fig, ax = plt.subplots(figsize=(7.5, 3.0))
    xs = [r["month"].strftime("%b %y") for r in fc_month]
    fc = [float(r["forecast_paid_occ_pct"] or 0) for r in fc_month]
    lo = [float(r["forecast_low_pct"] or 0) for r in fc_month]
    hi = [float(r["forecast_high_pct"] or 0) for r in fc_month]
    ly = [float(r["ly_paid_occ_pct"]) if r["ly_paid_occ_pct"] is not None else None for r in fc_month]
    ax.bar(xs, fc, color=BLUE, width=0.6, label="Forecast paid occupancy")
    ax.errorbar(xs, fc, yerr=[[f - l for f, l in zip(fc, lo)], [h - f for f, h in zip(fc, hi)]], fmt="none",
                ecolor=NAVY, capsize=3, linewidth=0.8, label="Likely range")
    ax.plot(xs, [v if v is not None else float("nan") for v in ly], color=ORANGE, marker="o", markersize=3.5,
            linewidth=1.4, label="Last year actual")
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.0f}%"))
    ax.set_ylim(0, 100)
    style_axes(ax, "Paid occupancy by month")
    legend_below(ax)
    story.append(left)
    story.append(Spacer(1, 6))
    story.append(chart_image(fig, 6.2 * inch, 3.1 * inch))
    story.append(Paragraph("* Month in progress: actual nights so far plus forecast for the rest. Forecast = reservations on "
                           "the books plus typical pickup; 8 in 10 outcomes fall inside the likely range.", ST["small"]))
    avf = D.q("""SELECT * FROM reporting.v_actual_vs_forecast WHERE resort = %s AND business_date BETWEEN %s AND %s
                 ORDER BY business_date""", RESORT, m_from, as_of)
    if any(r["forecast_7_days_before_pct"] is not None for r in avf):
        story.append(Paragraph("Daily occupancy - actual vs forecast", ST["h2"]))
        data = [["Night", "Actual occ.", "Actual paid occ.", "Forecast 7 days before", "Forecast at month start", "Difference"]]
        for r in avf[-16:]:
            data.append([r["business_date"].strftime("%a %d %b"), pct(r["actual_total_occ_pct"], 1),
                         pct(r["actual_paid_occ_pct"], 1), pct(r["forecast_7_days_before_pct"], 1),
                         pct(r["forecast_at_month_start_pct"], 1),
                         "-" if r["diff_vs_7_day_forecast_pts"] is None else f"{r['diff_vs_7_day_forecast_pts']:+.1f} pts"])
        story.append(table(data, [1.3 * inch] + [1.25 * inch] * 5, zebra=True))
    story.append(PageBreak())

    # -------- page 5: trends
    story.append(Paragraph("Trends", ST["h1"]))
    wk = D.q("""SELECT week_start, paid_occ_pct, ly_paid_occ_pct FROM reporting.v_exec_weekly
                WHERE resort = %s AND week_start BETWEEN %s AND %s ORDER BY week_start""",
             RESORT, as_of - timedelta(days=7 * 13), as_of)
    fig, ax = plt.subplots(figsize=(5, 2.8))
    xs = [r["week_start"].strftime("%d %b") for r in wk]
    ax.bar(xs, [float(r["paid_occ_pct"] or 0) for r in wk], color=BLUE, width=0.65, label="This year")
    ax.plot(xs, [float(r["ly_paid_occ_pct"]) if r["ly_paid_occ_pct"] is not None else float("nan") for r in wk],
            color=ORANGE, marker="o", markersize=3, linewidth=1.3, label="Same week last year")
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.0f}%"))
    ax.set_ylim(0, 100)
    ax.tick_params(axis="x", rotation=60)
    style_axes(ax, "Weekly paid occupancy - last 13 weeks")
    ax.legend(fontsize=6.5, frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.3), ncol=2)
    img1 = chart_image(fig, 4.9 * inch, 2.75 * inch)

    mo = D.q("""SELECT month, room_revenue, ly_room_revenue, budget_room_revenue FROM reporting.v_exec_monthly
                WHERE resort = %s AND month BETWEEN %s AND %s ORDER BY month""", RESORT, fy_from, m_from)
    fig, ax = plt.subplots(figsize=(5, 2.8))
    xs = [r["month"].strftime("%b") for r in mo]
    import numpy as np
    x = np.arange(len(xs))
    ax.bar(x - 0.2, [float(r["room_revenue"] or 0) / 1e6 for r in mo], width=0.4, color=BLUE, label="This year")
    ax.bar(x + 0.2, [float(r["ly_room_revenue"] or 0) / 1e6 for r in mo], width=0.4, color=GREY, label="Last year (same days)")
    if any(r["budget_room_revenue"] for r in mo):
        ax.plot(x, [float(r["budget_room_revenue"]) / 1e6 if r["budget_room_revenue"] else float("nan") for r in mo],
                color=ORANGE, marker="o", markersize=4, linewidth=1.3, label="Budget")
    ax.set_xticks(x, xs)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{CUR}{v:.1f}M"))
    style_axes(ax, f"Room revenue by month - {fy_label(as_of)}")
    legend_below(ax)
    img2 = chart_image(fig, 4.9 * inch, 2.75 * inch)
    story.append(Table([[img1, img2]], colWidths=[5.05 * inch, 5.05 * inch]))
    story.append(Spacer(1, 6))

    fig, ax = plt.subplots(figsize=(10, 2.6))
    xs = [r["month"].strftime("%b %y") for r in pace]
    x = np.arange(len(xs))
    ax.bar(x - 0.2, [float(r["on_books_pct"] or 0) for r in pace], width=0.4, color=BLUE, label="On the books now")
    ax.bar(x + 0.2, [float(r["stly_pct"] or 0) for r in pace], width=0.4, color=GREY, label="Same time last year")
    ax.plot(x, [float(r["ly_actual_pct"]) if r["ly_actual_pct"] is not None else float("nan") for r in pace],
            color=ORANGE, marker="o", markersize=3, linewidth=1.3, label="Last year final")
    ax.set_xticks(x, xs)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.0f}%"))
    ax.set_ylim(0, 100)
    style_axes(ax, "12-month booking pace - occupancy on the books vs same time last year")
    legend_below(ax)
    story.append(chart_image(fig, 10 * inch, 2.6 * inch))
    story.append(PageBreak())

    # -------- page 6: cancellations & alerts
    story.append(Paragraph("Cancellations, No-Shows and Demand Alerts", ST["h1"]))
    data = [["Arrival month", "Lost bookings", "Room nights lost", "Revenue lost", "Within 7 days", "8-30 days out",
             "30+ days out", "No-shows", "No-show revenue"]]
    for r in canc[:8]:
        data.append([r["stay_month"].strftime("%b %Y"), num(r["cancelled_reservations"] or 0),
                     num(r["cancelled_room_nights"] or 0), usd(float(r["cancelled_revenue"] or 0)),
                     num(r["cancelled_within_7_days"] or 0), num(r["cancelled_8_to_30_days"] or 0),
                     num(r["cancelled_over_30_days"] or 0), num(r["no_show_bookings"] or 0),
                     usd(float(r["no_show_revenue"] or 0))])
    story.append(KeepTogether([Paragraph("Bookings lost, by arrival month (duplicates, block cancellations and rebooked "
                                         "stays left out; 7 / 8-30 / 30+ days = bookings, by how long before arrival)", ST["h2"]),
                               table(data, [1.1 * inch] + [1.11 * inch] * 8, zebra=True)]))
    story.append(Spacer(1, 8))
    if alerts:
        data = [["Night", "Forecast", "On the books", "Same time LY", "LY actual", "Suggested action"]]
        for r in alerts:
            data.append([r["stay_date"].strftime("%a %d %b"), pct(r["forecast_pct"], 1), pct(r["on_books_pct"], 1),
                         pct(r["stly_pct"], 1), pct(r["ly_actual_pct"], 1),
                         Paragraph(r["alert"] + (f" ({r['event']})" if r["event"] else ""), ST["cell"])])
        story.append(KeepTogether([Paragraph("Demand alerts - next 45 nights", ST["h2"]),
                                   table(data, [1.0 * inch, 0.8 * inch, 0.9 * inch, 0.95 * inch, 0.8 * inch, 5.55 * inch],
                                         zebra=True)]))
    story.append(PageBreak())

    # -------- page 7: glossary
    story.append(Paragraph("Glossary", ST["h1"]))
    data = [["Term", "Meaning"]] + [[r["term"], Paragraph(r["meaning"], ST["cell"])] for r in gloss]
    story.append(table(data, [2.4 * inch, 7.6 * inch], zebra=True))

    def page_frame(canv, doc):
        canv.saveState()
        pw, ph = landscape(letter)
        canv.setFillColor(colors.HexColor(NAVY))
        canv.rect(0, ph - 0.62 * inch, pw, 0.62 * inch, stroke=0, fill=1)
        canv.setFillColor(colors.white)
        canv.setFont("Helvetica-Bold", 14)
        canv.drawString(0.5 * inch, ph - 0.40 * inch, f"{HOTEL} - {REPORT_TITLE}")
        canv.setFont("Helvetica", 9.5)
        canv.drawRightString(pw - 0.5 * inch, ph - 0.40 * inch,
                             f"{period_note}  |  {fy_label(as_of)}  |  Data to {as_of:%d %b %Y}")
        canv.setFillColor(colors.HexColor("#666666"))
        canv.setFont("Helvetica", 7.5)
        canv.drawString(0.5 * inch, 0.32 * inch, f"Source: OPERA PMS via the Aedn Analytics warehouse. Figures in {currency_code()}. Prepared {built:%d %b %Y %H:%M}. "
                                                 + CONFIDENTIAL)
        canv.drawRightString(pw - 0.5 * inch, 0.32 * inch, f"Page {doc.page}")
        canv.restoreState()
        stamp(canv, pw, 0.16)

    doc = SimpleDocTemplate(str(out_path), pagesize=landscape(letter), leftMargin=0.5 * inch, rightMargin=0.5 * inch,
                            topMargin=0.85 * inch, bottomMargin=0.55 * inch,
                            title=f"{HOTEL} {REPORT_TITLE} - {period_note}", author="Aedn Analytics")
    doc.build(story, onFirstPage=page_frame, onLaterPages=page_frame)
    return out_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--month", help="YYYY-MM for a month-end report (default: latest closed night)")
    ap.add_argument("--previous-month", action="store_true", help="report for last month (for a scheduled run on the 1st)")
    ap.add_argument("--out", help="output folder (default C:\\OperaAnalytics\\reports)")
    a = ap.parse_args()
    with pg_connect() as pg:
        with pg.cursor() as c:
            c.execute("SELECT MAX(business_date) FROM hotel.daily_actuals WHERE resort = %s", (RESORT,))
            latest = c.fetchone()[0]
        if latest is None:
            raise SystemExit("No actuals found - run build_forecast.py first.")
        as_of = latest
        if a.previous_month:
            prev = date.today().replace(day=1) - timedelta(days=1)
            a.month = f"{prev:%Y-%m}"
        if a.month:
            y, m = map(int, a.month.split("-"))
            as_of = min(latest, date(y, m, calendar.monthrange(y, m)[1]))
        out_dir = (os.path.abspath(a.out) if a.out else str(BASE_DIR / "reports"))
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"{APPSET.file_safe(HOTEL)}_Executive_Report_{as_of:%Y-%m}.pdf")
        build(pg, as_of, path)
    print(f"Report written: {path}")


if __name__ == "__main__":
    main()
