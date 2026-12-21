"""Product name (Aedn Analytics - dashboards and reports for OPERA PMS, by Aedn Technologies), version and credit - one place, shown subtly on every report, the menu and the Control Panel."""
APP = "Aedn Analytics"
VERSION = "9.2.27"   # one number everywhere: reports, Control Panel, wizard, Setup.exe (build.ps1 reads it; a push of this file builds the release, also a rebuild)
CREDIT = "Developed by Tyrone Whittingham · Aedn Technologies"
FOOTER = f"{APP} v{VERSION} · {CREDIT}"
PALE = "#A9B2BC"   # light grey: visible when looked for, never competing with the figures


def logo_path():
    """The organisation's logo chosen in the setup wizard (config/logo.png or .jpg), or None."""
    try:
        import settings
        p = settings.load().get("logo")
        from pathlib import Path
        return p if p and Path(p).exists() else None
    except Exception:  # noqa: BLE001 - never stop a report for a logo
        return None


def stamp(canv, page_width, y=0.18, logo=True):
    """Draw the credit line centred at the very bottom of a PDF page (reportlab canvas), 6 pt pale grey,
    and the organisation's logo small in the top-right corner (inside the page margin) when one is set."""
    from reportlab.lib import colors
    from reportlab.lib.units import inch
    lg = logo_path() if logo else None
    if lg:
        try:
            page_h = canv._pagesize[1]
            h = 0.3 * inch
            canv.drawImage(lg, page_width - 0.5 * inch - 1.6 * inch, page_h - 0.08 * inch - h, width=1.6 * inch,
                           height=h, preserveAspectRatio=True, anchor="ne", mask="auto")
        except Exception:  # noqa: BLE001
            pass
    canv.saveState()
    canv.setFont("Helvetica", 6)
    canv.setFillColor(colors.HexColor(PALE))
    canv.drawCentredString(page_width / 2, y * inch, FOOTER)
    canv.restoreState()
