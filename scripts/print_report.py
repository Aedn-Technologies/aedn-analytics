"""Print any report from the Reports menu as a full, print-ready PDF (every row, headings, totals).

Uses exactly the same queries as the Metabase reports (defined once in build_reports.py), with the
same filters: leave a filter out for today / the latest night, as on screen.
Live-from-OPERA reports are read from OPERA at the moment of printing; guest names are never stored
in the analytics database. PDFs go to C:\\OperaAnalytics\\reports\\printed (guest lists: reports\\frontdesk)
and are deleted after PRINT_KEEP_DAYS days (default 30; guest lists 7).

    python print_report.py --list-reports
    python print_report.py --report pace --snapshot 2026-11-20 --date_from 2026-12-01 --date_to 2026-12-31
    python print_report.py --report statmatrix --date_from 2026-10-01 --date_to 2026-10-31 --market DIRC --open
    python print_report.py --report arrivals --report_date 2026-12-24
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime
from decimal import Decimal

from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, legal, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import CondPageBreak, Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from common import BASE_DIR, get_logger, oracle_connect, pg_connect
import build_reports as B
from version import stamp
from currency import code as currency_code
import live_reports as L

log = get_logger("print_report")
import settings as APPSET  # v9: names come from config/settings.json
HOTEL = APPSET.org_name()
OUT_DIR = BASE_DIR / "reports" / "printed"
KEEP_DAYS = int(os.getenv("PRINT_KEEP_DAYS", "30"))
GUEST_LISTS = {"arrivals", "inhouse", "departures"}
NAMES_INSIDE = GUEST_LISTS | {"deposits", "notes", "stays", "changes", "rooming", "cancellations", "noshows", "birthdays",
                              "toprepeat", "directrepeat", "comps", "accompanylive", "dupprofiles", "specials", "guestcomms", "inhouseacct"}   # printed to reports\frontdesk, kept 7 days
NAVY, LIGHT, RULE = "#1F3A5F", "#EEF2F6", "#C9D2DC"
TITLE = ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=13, leading=15, textColor=colors.HexColor(NAVY))
H2 = ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=10, leading=13, spaceBefore=8, spaceAfter=3,
                    textColor=colors.HexColor(NAVY))
SUB = ParagraphStyle("s", fontName="Helvetica", fontSize=8, leading=10, textColor=colors.HexColor("#444444"))
NO_TOTAL = re.compile(r"rate|adr|avg|%|occ|per room|revpar|code|confirmation|transaction no|work order|credit limit", re.I)   # never summed (dates are never numbers)


# ----------------------------------------------------------------- reports and their SQL
def empty_probe():
    p = L.Probe.__new__(L.Probe)
    p.cols = {}
    p.special_codes = L.load_special_codes()   # 9.2.26: the Special request drop-down without an OPERA call
    return p


def catalogue(probe=None):
    cat = {r.key: r for r in B.reports(probe or empty_probe())}
    if APPSET.multi_property():   # v9: every printed report is for one property (or all, where offered)
        opts = "list:" + "|".join([APPSET.default_code()] + [c for c in APPSET.codes() if c != APPSET.default_code()])
        for r in cat.values():
            if not any(p[0] == "property" for p in r.params):
                r.params.insert(0, ("property", "Property", opts + ("" if r.live else "|ALL")))
    return cat


def to_executable(sql, values, style):
    """Turn a Metabase query into a normal one: filled [[...]] blocks keep their text with a bind
    variable, empty ones disappear (so the query falls back to its default, as on screen).
    style 'oracle' -> :name   'pg' -> %(name)s"""
    if style == "pg":
        sql = sql.replace("%", "%%")

    def block(m):
        inner = m.group(1)
        tags = re.findall(r"\{\{(\w+)\}\}", inner)
        if not tags or any(values.get(t) in (None, "") for t in tags):
            return ""
        return inner

    sql = re.sub(r"\[\[(.*?)\]\]", block, sql, flags=re.S)
    return re.sub(r"\{\{(\w+)\}\}", lambda m: f":{m.group(1)}" if style == "oracle" else f"%({m.group(1)})s", sql)


def run_card(conn, c, values, style):
    sql = to_executable(c["sql"], values, style)
    used = set(re.findall(r":(\w+)" if style == "oracle" else r"%\((\w+)\)s", sql))
    binds = {k: v for k, v in values.items() if k in used}
    with conn.cursor() as cur:
        if style == "pg" and APPSET.multi_property():
            # v9: the warehouse keeps only this property's rows (row-level security); ALL = every property
            prop = (values.get("property") or APPSET.default_code()).upper()
            cur.execute("SELECT set_config('app.property', %s, false)", ("" if prop == "ALL" else prop,))
        cur.execute(sql, binds)
        names = [d[0] for d in cur.description]
        return names, cur.fetchall()


# ----------------------------------------------------------------- charts
def chart_image(spec, names, rows, width_in, height_in):
    """Static chart for print (matplotlib): one axis, thin marks, recessive grid, legend when 2+ series."""
    import io
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    ix = {n: i for i, n in enumerate(names)}
    xs_all = [r[ix[spec["x"]]] for r in rows]
    series = {}   # label -> (xs, ys)
    if spec.get("series"):
        m = spec["y"][0]
        for r in rows:
            lab = str(r[ix[spec["series"]]])
            series.setdefault(lab, ([], []))
            series[lab][0].append(r[ix[spec["x"]]])
            series[lab][1].append(float(r[ix[m]] or 0))
    else:
        for m in spec["y"]:
            series[m] = (xs_all, [float(r[ix[m]] or 0) for r in rows])
    f = next(iter(spec.get("fmt", {}).values()), {})
    pre, suf, dec = f.get("prefix", ""), f.get("suffix", ""), f.get("decimals", 0)
    is_money = f.get("number_style") == "currency"

    def money(v, _p=None):
        a = abs(v)
        s = f"{a / 1e6:,.1f}M" if a >= 1e6 else (f"{a / 1e3:,.0f}k" if a >= 1e4 else f"{a:,.{dec}f}")
        return ("-" if v < 0 else "") + pre + s + suf

    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 7.5, "axes.edgecolor": "#B8C2CC",
                         "axes.labelcolor": "#444444", "xtick.color": "#555555", "ytick.color": "#555555"})
    fig, ax = plt.subplots(figsize=(width_in, height_in), dpi=200)
    grey = "#A7B4C2"
    colors_ = spec.get("colors", {})
    palette = ["#257de0", "#f47230", "#00b894", "#f2a600"]
    labels = list(series)
    col = {lab: colors_.get(lab, palette[i % 4] if lab not in ("LY rooms", "Same time LY", "Last year") else grey)
           for i, lab in enumerate(labels)}
    is_date = bool(xs_all) and isinstance(xs_all[0], (date, datetime))
    if spec["kind"] == "line":
        for lab in labels:
            xs, ys = series[lab]
            ax.plot(xs, ys, color=col[lab], lw=1.6, label=lab, solid_capstyle="round")
    elif spec["kind"] == "bar":
        k = len(labels)
        cats = list(dict.fromkeys(xs_all))
        pos = list(range(len(cats)))
        stacked = bool(spec.get("stack"))
        w = 0.8 if stacked else 0.8 / k
        base = [0.0] * len(cats)
        for i, lab in enumerate(labels):
            xs, ys = series[lab]
            yv = dict(zip(xs, ys))
            vals = [yv.get(c, 0) for c in cats]
            xpos = pos if stacked else [p - 0.4 + w * (i + 0.5) for p in pos]
            ax.bar(xpos, vals, width=w * 0.9, bottom=base if stacked else None,
                   color=col[lab], label=lab, edgecolor="white", linewidth=0.6 if len(cats) < 60 else 0.2)
            if stacked:
                base = [b_ + v for b_, v in zip(base, vals)]
        if is_date:
            span = (cats[-1] - cats[0]).days if len(cats) > 1 else 0
            lab_fmt = "%b %y" if span > 120 else "%d %b"
            ticks = [c.strftime(lab_fmt) for c in cats]
        else:
            ticks = [str(c) for c in cats]
        # many bars: label about 14 of them (one a week for nightly data), never every bar
        step = 1 if len(cats) <= 16 else (7 if is_date and 30 <= len(cats) <= 120 else -(-len(cats) // 14))
        if is_date and step == 7:   # start the labels on a Monday
            first = next((i for i, c in enumerate(cats) if c.weekday() == 0), 0)
            keep = list(range(first, len(cats), 7))
        else:
            keep = list(range(0, len(cats), step))
        ticks_k = [ticks[i] for i in keep]
        tilt = len(keep) > 7 and max((len(t) for t in ticks_k), default=0) * len(keep) > 110
        ax.set_xticks([pos[i] for i in keep], ticks_k, rotation=45 if tilt else 0, ha="right" if tilt else "center",
                      rotation_mode="anchor" if tilt else "default")
    else:   # hbar, largest at the top
        lab = labels[0]
        pairs = sorted(zip(series[lab][0], series[lab][1]), key=lambda t: t[1])
        ax.barh([str(p[0]) for p in pairs], [p[1] for p in pairs], color=col[lab], height=0.65, edgecolor="white")
        ax.xaxis.set_major_formatter(FuncFormatter(money))
        for y_, v in enumerate(p[1] for p in pairs):
            ax.text(v, y_, " " + money(v), va="center", fontsize=6.5, color="#333333")
    if is_money:
        (ax.set_xlabel if spec["kind"] == "hbar" else ax.set_ylabel)(currency_code(), fontsize=7, color="#555555")
    if spec["kind"] != "hbar":
        ax.yaxis.set_major_formatter(FuncFormatter(money))
        ax.grid(axis="y", color="#E3E8EE", lw=0.6)
        if spec["kind"] == "line" and is_date:
            ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(mdates.AutoDateLocator()))
    else:
        ax.grid(axis="x", color="#E3E8EE", lw=0.6)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    if len(labels) > 1:
        ax.legend(frameon=False, loc="upper left", ncol=len(labels), fontsize=7, bbox_to_anchor=(0, 1.12))
    fig.tight_layout(pad=0.4)
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    buf.seek(0)
    return Image(buf, width=width_in * inch, height=height_in * inch)


# ----------------------------------------------------------------- PDF
def is_month_col(name):
    return bool(re.search(r"\bmonth\b", name, re.I)) and not re.search(r"day|night|date", name, re.I)


def heading(name, colfmt):
    """Column heading as printed: money columns carry the currency, e.g. 'Room revenue (USD)'."""
    return f"{name} ({currency_code()})" if colfmt.get(name, {}).get("number_style") == "currency" else name


def fmt(v, name, colfmt):
    if v is None:
        return ""
    f = colfmt.get(name, {})
    if isinstance(v, (date, datetime)) and is_month_col(name) and v.day == 1:
        return v.strftime("%b %Y")
    if isinstance(v, datetime):
        return v.strftime("%d-%b-%Y") if (v.hour, v.minute) == (0, 0) else v.strftime("%d-%b-%Y %H:%M")
    if isinstance(v, date):
        return v.strftime("%d-%b-%Y")
    if isinstance(v, (int, float, Decimal)):
        x = float(v)
        dec = f.get("decimals", 0 if float(x).is_integer() else 2)
        s = f"{abs(x):,.{dec}f}"
        s = f"({s})" if x < 0 else s
        return f"{f.get('prefix', '')}{s}{f.get('suffix', '')}"
    return str(v)


def table_flow(names, rows, colfmt, totals, width_in):
    numeric = [any(isinstance(r[i], (int, float, Decimal)) for r in rows) for i in range(len(names))]
    cell = ParagraphStyle("c", fontName="Helvetica", fontSize=6.6 if len(names) > 14 else 7.2, leading=8.4)
    body = [[fmt(v, names[i], colfmt) for i, v in enumerate(r)] for r in rows]
    if totals and rows:
        tot = []
        for i, n in enumerate(names):
            if numeric[i] and not NO_TOTAL.search(n):
                tot.append(fmt(sum(float(r[i] or 0) for r in rows), n, colfmt))
            else:
                tot.append("")
        if any(tot):
            tot[0] = tot[0] or "Total"
            body.append(tot)
    # column widths measured in the real fonts. A heading wraps only between words (never "Confirmatio / n"), every
    # number and date stays on one line, and only long text columns (names, comments) give up width and wrap.
    from reportlab.pdfbase.pdfmetrics import stringWidth
    fs = cell.fontSize
    pad = 7
    heads = [heading(n, colfmt) for n in names]
    sample = body[:400]
    word_w = [max(stringWidth(w, "Helvetica-Bold", fs) for w in h.split()) + pad for h in heads]
    head_w = [stringWidth(h, "Helvetica-Bold", fs) + pad for h in heads]
    data_w = [max([stringWidth(str(b[i]), "Helvetica", fs) + pad for b in sample] or [0]) for i in range(len(names))]
    text = [not numeric[i] and data_w[i] > 1.1 * inch for i in range(len(names))]    # may wrap
    floor = [max(word_w[i], min(data_w[i], 0.9 * inch) if text[i] else data_w[i]) for i in range(len(names))]
    want = [max(floor[i], min(data_w[i], 2.4 * inch), min(head_w[i], max(data_w[i], word_w[i]) * 1.6))
            for i in range(len(names))]
    page = width_in * inch
    if sum(want) <= page:                       # room to spare: share it out, text columns first
        extra = page - sum(want)
        grow = [want[i] if text[i] else want[i] * 0.35 for i in range(len(names))]
        widths = [want[i] + extra * grow[i] / sum(grow) for i in range(len(names))]
    else:                                       # too wide: shrink the wrapping text columns toward their floor first
        over = sum(want) - page
        give = [want[i] - floor[i] if text[i] else 0 for i in range(len(names))]
        if sum(give) >= over:
            widths = [want[i] - over * give[i] / sum(give) if give[i] else want[i] for i in range(len(names))]
        else:                                   # still too wide: everything to its floor, then scale (very wide tables)
            widths = [floor[i] for i in range(len(names))]
            if sum(widths) > page:
                widths = [w * page / sum(widths) for w in widths]
    wrap = [text[i] or data_w[i] > widths[i] for i in range(len(names))]
    hdr = ParagraphStyle("h", parent=cell, fontName="Helvetica-Bold", textColor=colors.white)
    hdr_r = ParagraphStyle("hr", parent=hdr, alignment=2)   # right-aligned over number columns
    data = [[Paragraph(h.replace("&", "&amp;").replace("<", "&lt;"), hdr_r if numeric[i] else hdr)
             for i, h in enumerate(heads)]] + [[Paragraph(str(v).replace("&", "&amp;").replace("<", "&lt;"), cell)
                                                 if wrap[i] and v else v for i, v in enumerate(b)] for b in body]
    if not rows:
        data.append(["No rows for these filters."] + [""] * (len(names) - 1))
    t = Table(data, colWidths=widths, repeatRows=1)
    style = [("FONT", (0, 0), (-1, 0), "Helvetica-Bold", fs), ("FONT", (0, 1), (-1, -1), "Helvetica", fs),
             ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(NAVY)),
             ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor(LIGHT)]),
             ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor(RULE)), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
             ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
             ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3)]
    for i, isnum in enumerate(numeric):
        if isnum:
            style.append(("ALIGN", (i, 0), (i, -1), "RIGHT"))
    if totals and rows and len(body) > len(rows):
        style += [("FONT", (0, -1), (-1, -1), "Helvetica-Bold", fs), ("LINEABOVE", (0, -1), (-1, -1), 0.8, colors.HexColor(NAVY)),
                  ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#DDE5EE"))]
    t.setStyle(TableStyle(style))
    return t


def render(x, width_in):
    """Turn placeholders from build_story into flowables once the page width is known."""
    if not isinstance(x, tuple):
        return x
    if x[0] == "TABLE":
        return table_flow(x[1], x[2], x[3], x[4], width_in)
    if x[0] == "CHART":
        return chart_image(x[1], x[2], x[3], width_in, 2.9)
    if x[0] == "GRID":   # two charts per row, title above each
        half = (width_in - 0.3) / 2
        cells = [[Paragraph(spec["title"], H2), chart_image(spec, n, rws, half, 2.7)] for _, spec, n, rws in x[1]]
        rows = [[cells[i], cells[i + 1] if i + 1 < len(cells) else ""] for i in range(0, len(cells), 2)]
        t = Table(rows, colWidths=[half * inch + 10, half * inch + 10])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
        return t
    raise ValueError(x[0])


def resolved_defaults(r, conn, style):
    """Dates a report uses when a filter is left empty: each card's default SQL ('[[{{tag}} --]] <default>'),
    evaluated once, so the PDF says '1 Nov 2026' instead of 'default'."""
    out = {}
    for slug, _label, kind in r.params:
        if kind != "date":
            continue
        pat = re.compile(r"\[\[\{\{" + slug + r"\}\} --\]\] (.+)$", re.M)
        m = next((pat.search(c["sql"]) for c in r.cards if pat.search(c["sql"])), None)
        if not m:
            continue
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT {m.group(1)} FROM dual" if style == "oracle" else f"SELECT {m.group(1)}")
                v = cur.fetchone()[0]
            if isinstance(v, (date, datetime)):
                out[slug] = v
        except Exception as e:  # noqa: BLE001 - the line just says 'default'
            log.info("default for %s not resolved: %s", slug, e)
            if style == "pg":
                conn.rollback()
    return out


def show_value(v, label):
    if isinstance(v, (date, datetime)):
        if re.search(r"fiscal year", label, re.I):        # the property's own fiscal year and naming (step 6)
            return APPSET.fy_label(v)
        return v.strftime("%b %Y") if re.search(r"month", label, re.I) else v.strftime("%d %b %Y")
    return str(v)


def filters_text(r, values, defaults=None):
    parts = []
    for slug, label, kind in r.params:
        v = values.get(slug)
        if v in (None, ""):
            v = (defaults or {}).get(slug) or (kind[5:].split("|")[0] if kind.startswith("list:") else None)
            parts.append(f"{label}: {show_value(v, label) + ' (default)' if v is not None else 'default'}")
        else:
            parts.append(f"{label}: {show_value(v, label)}")
    return " · ".join(parts)


def purge(folder, days):
    if not folder.exists():
        return
    cutoff = time.time() - days * 86400
    for f in folder.glob("*.pdf"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def print_guest_list(r, values):
    """Arrivals / in-house / departures keep the front-desk layout of print_lists.py."""
    import print_lists as PL
    with oracle_connect() as ora:
        probe = L.Probe(ora)
        miss = probe.missing(*L.NEEDS[r.key])
        if miss:
            sys.exit(f"Cannot print {r.title}: no read access to {', '.join(miss)}.")
        d = values.get("report_date") or PL.business_date(ora)
        rows = PL.fetch(ora, probe, r.key, d)
    return PL.section(r.key, d, rows), PL.OUT_DIR, PL.KEEP_DAYS, d, True


def build_story(r, values):
    story = []
    conn = None
    try:
        conn = oracle_connect() if r.live else pg_connect()
        style = "oracle" if r.live else "pg"
        # a query may run at most 4.5 minutes (the Print portal gives up at 5). Before, a query the portal had
        # given up on kept running on the server for hours and blocked updates.
        try:
            if r.live:
                conn.call_timeout = 270000
            else:
                with conn.cursor() as c0:
                    c0.execute("SET statement_timeout = '270s'")
                conn.commit()
        except Exception:  # noqa: BLE001
            pass
        if r.live:
            probe = L.Probe(conn)
            r = catalogue(probe)[r.key]
            if r.missing or not r.cards:
                sys.exit(f"Cannot print {r.title}: {r.missing or 'no access'}.")
        defaults = resolved_defaults(r, conn, style) if r.params else {}
        has_money = any(f.get("number_style") == "currency" for c in r.cards for f in c["colfmt"].values())
        story += [Paragraph(f"{HOTEL} · {r.title}", TITLE),
                  Paragraph(f"{filters_text(r, values, defaults) + ' · ' if r.params else ''}printed "
                            f"{datetime.now():%d %b %Y %H:%M}{' live from OPERA' if r.live else ''}"
                            f"{f' · Figures in {currency_code()}' if has_money else ''}", SUB),
                  Spacer(1, 3), Paragraph(r.desc, SUB), Spacer(1, 8)]
        widest = 0
        grid = all(not c.get("table", True) for c in r.cards)   # charts-only report: two charts per row
        charts = []
        for c in r.cards:
            spec = c.get("chart")
            names = rows = None
            if c.get("table", True) or (spec and not spec.get("agg")):
                names, rows = run_card(conn, c, values, style)
                log.info("%s / %s: %d rows", r.title, c["title"], len(rows))
            if spec:
                cn, cr = (names, rows) if not spec.get("agg") else run_card(conn, {"sql": B.chart_sql(c)}, values, style)
                if spec.get("top") and spec["kind"] in ("bar", "hbar") and not spec.get("agg"):
                    m = cn.index(spec["y"][0])
                    cr = sorted(cr, key=lambda t: float(t[m] or 0), reverse=True)[:spec["top"]]
                if cr:
                    charts.append(("CHART", spec, cn, cr))
                    if not grid:
                        story += [CondPageBreak(3.2 * inch), Paragraph(spec["title"], H2)]
                        if c.get("desc"):
                            story += [Paragraph(c["desc"], SUB), Spacer(1, 3)]
                        story += [charts.pop(), Spacer(1, 6)]
            if c.get("table", True):
                widest = max(widest, len(names))
                story += [CondPageBreak(1.6 * inch), Paragraph(f"{c['title']} ({len(rows):,} rows)", H2)]
                if c.get("desc") and not (spec and not grid):     # a chart above already carries the explanation
                    story += [Paragraph(c["desc"], SUB), Spacer(1, 3)]
                story += [("TABLE", names, rows, c["colfmt"], c.get("totals", True)), Spacer(1, 8)]
        if grid:
            story.append(("GRID", charts))
    finally:
        if conn is not None:
            conn.close()
    return story, widest, r


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list-reports", action="store_true", help="JSON list of reports and their filters")
    ap.add_argument("--report")
    ap.add_argument("--open", action="store_true", help="open the PDF when done (to print)")
    for slug in ("report_date", "date_from", "date_to", "snapshot"):
        ap.add_argument(f"--{slug}", type=date.fromisoformat)
    ap.add_argument("--market")
    ap.add_argument("--block", help="group block code (Rooming List)")
    ap.add_argument("--section", help="housekeeping section code (Attendant Sheets)")
    ap.add_argument("--country_group", help="LATAM, EUROPE or CARIBBEAN (Room Nights by Country)")
    cat = catalogue()
    known = {"report_date", "date_from", "date_to", "snapshot", "market", "block", "section", "country_group"}
    for rep in cat.values():          # every other report filter (rate codes, room type ...): plain text
        for slug, _lab, kind in rep.params:
            if slug not in known:
                known.add(slug)
                ap.add_argument(f"--{slug}", type=date.fromisoformat if kind == "date" else str)
    a = ap.parse_args()

    if a.list_reports:
        print(json.dumps([{"key": r.key, "title": r.title, "group": r.group, "live": r.live,
                           "available": not (r.missing and r.missing.startswith("waiting")),
                           "params": [{"slug": s, "label": lab, "kind": k} for s, lab, k in r.params]}
                          for r in cat.values()], indent=1))
        return
    if not a.report or a.report not in cat:
        sys.exit(f"Choose --report from: {', '.join(cat)}")
    r = cat[a.report]
    if r.missing and r.missing.startswith("waiting"):
        sys.exit(f"{r.title} is not built yet ({r.missing}).")
    values = {s: getattr(a, s, None) for s, _l, _k in r.params}
    for k in values:
        if isinstance(values.get(k), str) and values[k].strip():
            values[k] = values[k].strip().upper()

    if r.key in GUEST_LISTS:
        story, out_dir, keep, d, wide = print_guest_list(r, values)
        pagesize, width_in = landscape(letter), 10.0
        stem = f"{r.title.replace(' ', '_')}_{d:%Y-%m-%d}"
    else:
        raw, widest, r = build_story(r, values)
        pagesize, width_in = (landscape(legal), 13.0) if widest > 14 else (landscape(letter), 10.0)
        story = [render(x, width_in) for x in raw]
        out_dir, keep = (BASE_DIR / "reports" / "frontdesk", 7) if r.key in NAMES_INSIDE else (OUT_DIR, KEEP_DAYS)
        stem = re.sub(r"[^A-Za-z0-9]+", "_", r.title).strip("_")
        firstdate = next((v for v in values.values() if isinstance(v, date)), None)
        stem += f"_{firstdate:%Y-%m-%d}" if firstdate else ""

    out_dir.mkdir(parents=True, exist_ok=True)
    purge(out_dir, keep)
    out = out_dir / f"{stem}_{datetime.now():%Y%m%d_%H%M}.pdf"
    names_inside = r.key in NAMES_INSIDE

    def footer(canv, doc):
        canv.saveState()
        canv.setFont("Helvetica", 7)
        canv.setFillColor(colors.HexColor("#666666"))
        canv.drawString(0.5 * inch, 0.35 * inch, "Contains guest details - destroy after use." if names_inside
                        else "Aedn Analytics - internal management information.")
        canv.drawRightString(pagesize[0] - 0.5 * inch, 0.35 * inch, f"{r.title} · page {doc.page}")
        canv.restoreState()
        stamp(canv, pagesize[0])

    SimpleDocTemplate(str(out), pagesize=pagesize, leftMargin=0.5 * inch, rightMargin=0.5 * inch, topMargin=0.5 * inch,
                      bottomMargin=0.55 * inch, title=f"{HOTEL} {r.title}", author="Aedn Analytics").build(
        story, onFirstPage=footer, onLaterPages=footer)
    print(f"Saved {out}")
    if a.open and hasattr(os, "startfile"):
        os.startfile(out)  # noqa: S606 - opens in the PDF viewer for printing


if __name__ == "__main__":
    main()
