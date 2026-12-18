"""The hotel's base currency, shown in money column headings: "Room revenue (USD)".

Where it comes from, first found wins:
  1. CURRENCY_CODE in .env (a manual override)
  2. config/currency.txt, written by build_reports.py from OPERA's resort setup
  3. USD
Cells show plain numbers; the currency sits once in the heading (tables) or before the figure (tiles, charts).
"""
import os
import re
from pathlib import Path

BASE = Path(os.getenv("OPERA_BASE", r"C:\OperaAnalytics"))
CACHE = BASE / "config" / "currency.txt"


def code():
    for v in (os.getenv("CURRENCY_CODE", ""), _cached()):
        v = (v or "").strip().upper()
        if re.fullmatch(r"[A-Z]{3}", v):
            return v
    return "USD"


def _cached():
    try:
        return CACHE.read_text(encoding="utf-8")
    except OSError:
        return ""


def from_opera(ora, schema, resort):
    """Read the base currency from OPERA's RESORT table (needs SELECT on RESORT, script 03i) and cache it.
    Returns the code, or None when OPERA does not say (the cached / default value stays)."""
    try:
        with ora.cursor() as c:
            c.execute("SELECT column_name FROM all_tab_columns WHERE owner = :o AND table_name = 'RESORT' "
                      "AND column_name LIKE '%CURRENCY%'", o=schema)
            have = [r[0] for r in c.fetchall()]
            col = next((x for x in ("CURRENCY_CODE", "BASE_CURRENCY", "LOCAL_CURRENCY", "CURRENCY") if x in have), None)
            if not col:
                return None
            c.execute(f'SELECT "{col}" FROM {schema}.RESORT WHERE RESORT = :r', r=resort)
            row = c.fetchone()
    except Exception:  # noqa: BLE001 - no access yet: keep the cached / default value
        return None
    v = (row[0] or "").strip().upper() if row else ""
    if not re.fullmatch(r"[A-Z]{3}", v):
        return None
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(v, encoding="utf-8")
    except OSError:
        pass
    return v


def money(decimals=0):
    """Metabase number format for a money column: currency code in the table heading, plain numbers in cells."""
    return {"number_style": "currency", "currency": code(), "currency_style": "code", "currency_in_header": True,
            "decimals": decimals}
