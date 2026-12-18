"""Find which OPERA field your "Arrivals by Source" report uses for "True Revenue" (read-only check).

Compares, reservation by reservation (confirmation number), the True Revenue in your exported workbook with
every candidate OPERA nightly-rate / revenue field for the nights inside the month. The field that matches is
the one the reports will use - nothing is guessed.

    python verify_true_revenue.py --file "C:\\Temp\\Arrival_By_Source_October_2026.xlsx" --month 2026-10

Prints match rates and totals only (confirmation numbers for a few differences, never guest names) and saves
C:\\OperaAnalytics\\exports\\true_revenue_check_<date>.txt - send that file back.
"""
import argparse
import contextlib
import io
from collections import defaultdict
from datetime import date, datetime

import openpyxl

from common import BASE_DIR, ORACLE_SCHEMA as S, oracle_connect
from live_reports import RESORT


UNTAXED = ["GRP26NET20"]   # rate codes with no $4 GCT (confirmed by the accountant, 27 Nov 2026)


def read_workbook(path):
    """Confirmation -> (true revenue, adj nights, ttl room revenue) from the first sheet with a 'True Revenue' header."""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    for ws in wb.worksheets:
        hdr = None
        out = defaultdict(lambda: [0.0, 0.0, 0.0, "", ""])
        for r in ws.iter_rows(values_only=True):
            if hdr is None:
                names = [str(h).strip() if h is not None else "" for h in r]
                if "True Revenue" in names and "ConfNumber" in names:
                    hdr = {n: i for i, n in enumerate(names) if n and n not in {}}
                    hdr["True Revenue"] = names.index("True Revenue")
                    hdr["Ttl. Rm. Rev."] = names.index("Ttl. Rm. Rev.") if "Ttl. Rm. Rev." in names else None
                    hdr["Adj Nights"] = names.index("Adj Nights") if "Adj Nights" in names else None
                    hdr["ConfNumber"] = names.index("ConfNumber")
                    hdr["Rate"] = names.index("Rate") if "Rate" in names else None
                continue
            conf = r[hdr["ConfNumber"]]
            if conf in (None, ""):
                continue
            try:
                key = str(int(float(conf)))
            except (TypeError, ValueError):
                continue
            num = lambda i: float(r[i] or 0) if i is not None and isinstance(r[i], (int, float)) else 0.0  # noqa: E731
            out[key][0] += num(hdr["True Revenue"])
            out[key][1] += num(hdr["Adj Nights"])
            out[key][2] += num(hdr["Ttl. Rm. Rev."])
            out[key][3] = str(r[0] or "")[:24]                                   # Type
            out[key][4] = str(r[hdr["Rate"]] or "") if hdr.get("Rate") is not None else ""   # rate code
        if hdr:
            return ws.title, dict(out)
    raise SystemExit("No sheet with 'ConfNumber' and 'True Revenue' columns found in the workbook.")


def opera_candidates(ora, month):
    """Confirmation -> {candidate: amount} for the nights inside the month."""
    def columns(table):   # read directly - does not depend on the version of live_reports.py
        with ora.cursor() as c:
            c.execute("SELECT column_name FROM all_tab_columns WHERE owner = :o AND table_name = :t", o=S, t=table)
            return {r[0] for r in c.fetchall()}
    rsd = columns("RESERVATION_STAT_DAILY")
    rden = columns("RESERVATION_DAILY_ELEMENT_NAME")
    rde = columns("RESERVATION_DAILY_ELEMENTS")
    if not rsd:
        raise SystemExit("This account cannot see OPERA.RESERVATION_STAT_DAILY - check the Oracle connection settings.")
    nxt = date(month.year + month.month // 12, month.month % 12 + 1, 1)
    res = defaultdict(dict)
    with ora.cursor() as c:
        rsd_cols = [x for x in ("RATE_AMOUNT", "ROOM_REVENUE", "PACKAGE_ROOM_REVENUE", "TOTAL_REVENUE",
                                "CASH_ROOM_REVENUE", "UPSOLD_REVENUE", "TOTAL_PACKAGE_REVENUE") if x in rsd]
        rate_x = ("SUM(NVL(r.RATE_AMOUNT, 0) * NVL(r.NIGHTS, 0))" if "RATE_AMOUNT" in rsd else "0") + \
                 (", MAX(NVL(r.ADULTS, 0))" if "ADULTS" in rsd else ", 0") + \
                 (", SUM(CASE WHEN r.RATE_CODE IN (" + ", ".join("'" + x.replace("'", "''") + "'" for x in UNTAXED) +
                  ") THEN NVL(r.ROOM_REVENUE, 0) ELSE NVL(r.RATE_AMOUNT, 0) END)"
                  if {"RATE_CODE", "RATE_AMOUNT", "ROOM_REVENUE"} <= rsd else ", 0")
        c.execute(f"""SELECT n.CONFIRMATION_NO, SUM(NVL(r.NIGHTS, 0)),
                             {''.join(f'SUM(NVL(r.{x}, 0)), ' for x in rsd_cols)}
                             {rate_x}
                      FROM {S}.RESERVATION_STAT_DAILY r
                      JOIN {S}.RESERVATION_NAME n ON n.RESORT = r.RESORT AND n.RESV_NAME_ID = r.RESV_NAME_ID
                      WHERE r.RESORT = :res AND r.BUSINESS_DATE >= :a AND r.BUSINESS_DATE < :b AND NVL(r.NIGHTS, 0) > 0
                      GROUP BY n.CONFIRMATION_NO""", res=RESORT, a=month, b=nxt)
        for row in c.fetchall():
            d = res[str(row[0])]
            d["nights (statistics)"] = row[1]
            for x, v in zip(rsd_cols, row[2:2 + len(rsd_cols)]):
                d[f"statistics {x}"] = v
            d["statistics RATE_AMOUNT x NIGHTS"] = row[-3]
            d["_adults"] = row[-2]
            d["RULE: rate, untaxed codes = room revenue"] = row[-1]
        c.execute(f"""SELECT n.CONFIRMATION_NO, MIN(TRUNC(n.BEGIN_DATE)), MAX(TRUNC(n.END_DATE))
                      FROM {S}.RESERVATION_STAT_DAILY r
                      JOIN {S}.RESERVATION_NAME n ON n.RESORT = r.RESORT AND n.RESV_NAME_ID = r.RESV_NAME_ID
                      WHERE r.RESORT = :res AND r.BUSINESS_DATE >= :a AND r.BUSINESS_DATE < :b AND NVL(r.NIGHTS, 0) > 0
                      GROUP BY n.CONFIRMATION_NO""", res=RESORT, a=month, b=nxt)
        for conf, arr, dep in c.fetchall():
            res[str(conf)]["_arrival"], res[str(conf)]["_departure"] = arr, dep
        dn_cols = [x for x in ("GROSS_RATE_AMT", "NET_ROOM_AMT", "SHARE_AMOUNT", "BASE_RATE_AMOUNT") if x in rden]
        e_cols = [x for x in ("RATE_AMOUNT", "BASE_RATE_AMOUNT") if x in rde]
        c.execute(f"""SELECT n.CONFIRMATION_NO, COUNT(*)
                             {''.join(f', SUM(NVL(dn.{x}, 0))' for x in dn_cols)}
                             {''.join(f', SUM(NVL(e.{x}, 0))' for x in e_cols)}
                      FROM {S}.RESERVATION_DAILY_ELEMENT_NAME dn
                      JOIN {S}.RESERVATION_DAILY_ELEMENTS e
                        ON e.RESORT = dn.RESORT AND e.RESV_DAILY_EL_SEQ = dn.RESV_DAILY_EL_SEQ
                       AND e.RESERVATION_DATE = dn.RESERVATION_DATE
                      JOIN {S}.RESERVATION_NAME n ON n.RESORT = dn.RESORT AND n.RESV_NAME_ID = dn.RESV_NAME_ID
                      WHERE dn.RESORT = :res AND dn.RESERVATION_DATE >= :a AND dn.RESERVATION_DATE < :b
                        AND TRUNC(dn.RESERVATION_DATE) < GREATEST(TRUNC(n.END_DATE), TRUNC(n.BEGIN_DATE) + 1)
                        AND n.RESV_STATUS NOT IN ('CANCELLED', 'NO SHOW')
                      GROUP BY n.CONFIRMATION_NO""", res=RESORT, a=month, b=nxt)
        for row in c.fetchall():
            d = res[str(row[0])]
            d["nights (daily records)"] = row[1]
            for x, v in zip(dn_cols, row[2:2 + len(dn_cols)]):
                d[f"daily name {x}"] = v
            for x, v in zip(e_cols, row[2 + len(dn_cols):]):
                d[f"daily element {x}"] = v
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", required=True, help="the exported Arrivals by Source workbook (.xlsx)")
    ap.add_argument("--month", required=True, help="the month of the workbook, e.g. 2026-10")
    a = ap.parse_args()
    y, m = (int(x) for x in a.month.split("-")[:2])
    month = date(y, m, 1)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        sheet, book = read_workbook(a.file)
        print(f"True Revenue check {datetime.now():%Y-%m-%d %H:%M} - workbook sheet '{sheet}', month {month:%B %Y}")
        print(f"Workbook: {len(book)} confirmations, True Revenue {sum(v[0] for v in book.values()):,.2f}, "
              f"adj nights {sum(v[1] for v in book.values()):,.0f}\n")
        with oracle_connect() as ora:
            ours = opera_candidates(ora, month)
        found = [k for k in book if k in ours]
        print(f"Found in OPERA: {len(found)} of {len(book)} confirmations\n")
        cands = sorted({c for k in found for c in ours[k] if not c.startswith("_")})
        print(f"{'OPERA field (nights inside the month)':<42}{'exact matches':>16}{'total':>18}{'vs workbook':>16}")
        best = None
        for cand in cands:
            target_idx = 1 if cand.startswith("nights") else 0
            exact = sum(1 for k in found if abs(float(ours[k].get(cand) or 0) - book[k][target_idx]) < 0.05)
            tot = sum(float(ours[k].get(cand) or 0) for k in found)
            ref = sum(book[k][target_idx] for k in found)
            label = cand + ("   [vs Adj Nights]" if target_idx else "")
            print(f"{label:<42}{exact:>8} ({100 * exact / max(len(found), 1):5.1f}%){tot:>18,.2f}{tot - ref:>+16,.2f}")
            if not target_idx and (best is None or exact > best[1]):
                best = (cand, exact)
        if best:
            print(f"\nBest match for True Revenue: {best[0]} ({best[1]} of {len(found)} confirmations exact)")
            diffs = [(k, book[k][0], float(ours[k].get(best[0]) or 0)) for k in found
                     if abs(float(ours[k].get(best[0]) or 0) - book[k][0]) >= 0.05]
            if diffs:
                print("First differences (confirmation, workbook, OPERA):")
                for k, b, o in diffs[:15]:
                    print(f"  {k:>10}  {b:>12,.2f}  {o:>12,.2f}")
        # ---- how the closest fields differ: per night, per adult, by type and rate code ----
        from collections import Counter
        for cand in ("RULE: rate, untaxed codes = room revenue",):
            if not any(cand in ours[k] for k in found):
                continue
            per_n, per_a, by_type, by_rate = Counter(), Counter(), defaultdict(Counter), defaultdict(Counter)
            for k in found:
                nts = book[k][1] or float(ours[k].get("nights (statistics)") or 0)
                diff = float(ours[k].get(cand) or 0) - book[k][0]
                pn = round(diff / nts, 2) if nts else None
                ad = float(ours[k].get("_adults") or 0)
                per_n[pn] += 1
                per_a[round(diff / (nts * ad), 2) if nts and ad else None] += 1
                by_type[book[k][3]][pn] += 1
                by_rate[book[k][4]][pn] += 1
            print(f"\n--- {cand}: OPERA minus workbook ---")
            print("  per night (value: reservations): " + ", ".join(f"{v}: {n}" for v, n in per_n.most_common(12)))
            print("  per night per adult           : " + ", ".join(f"{v}: {n}" for v, n in per_a.most_common(8)))
            print("  by type:")
            for t, cnt in sorted(by_type.items()):
                print(f"    {t:<26} " + ", ".join(f"{v}: {n}" for v, n in cnt.most_common(5)))
            print("  by rate code (20 largest):")
            for rc, cnt in sorted(by_rate.items(), key=lambda kv: -sum(kv[1].values()))[:20]:
                print(f"    {rc:<16} " + ", ".join(f"{v}: {n}" for v, n in cnt.most_common(4)))
        rule = "RULE: rate, untaxed codes = room revenue"
        rest = [(book[k][3], book[k][4], k, book[k][1], book[k][0], float(ours[k].get(rule) or 0)) for k in found
                if abs(float(ours[k].get(rule) or 0) - book[k][0]) >= 0.05]
        if rest:
            print(f"\n--- Reservations the rule does not match yet: {len(rest)} "
                  f"(workbook {sum(r[4] for r in rest):,.2f} vs OPERA {sum(r[5] for r in rest):,.2f}) ---")
            print(f"  {'Type':<26}{'Rate code':<14}{'Confirmation':>13}{'Nights':>7}{'Workbook':>12}{'OPERA':>12}{'Diff':>11}")
            for t, rc, k, n, b, o in sorted(rest, key=lambda r: (r[0], r[1], -(abs(r[5] - r[4])))):
                print(f"  {t:<26}{rc:<14}{k:>13}{n:>7.0f}{b:>12,.2f}{o:>12,.2f}{o - b:>+11,.2f}")
        # ---- stays over the month edges: the workbook moves check-in / check-out dates by hand ----
        nxt = date(month.year + month.month // 12, month.month % 12 + 1, 1)

        def as_date(v):
            return v.date() if isinstance(v, datetime) else v

        groups = defaultdict(lambda: [0, 0.0, 0.0, 0.0, 0, 0])   # resv, wb nights, opera nights, rev diff, 1 short, 1 over
        for k in found:
            arr, dep = as_date(ours[k].get("_arrival")), as_date(ours[k].get("_departure"))
            if arr is None or dep is None:
                continue
            before, after = arr < month, dep > nxt
            g = ("Arrived and left inside the month", "Arrived BEFORE the month (check-in moved)",
                 "Left AFTER the month (check-out moved)", "Arrived before AND left after")[before + 2 * after]
            wb_n, op_n = book[k][1], float(ours[k].get("nights (statistics)") or 0)
            x = groups[g]
            x[0] += 1
            x[1] += wb_n
            x[2] += op_n
            x[3] += float(ours[k].get(rule) or 0) - book[k][0]
            x[4] += abs(op_n - wb_n - 1) < 0.01
            x[5] += abs(wb_n - op_n - 1) < 0.01
        if groups:
            print("\n--- Stays over the month edges (the workbook adjusts check-in / check-out by hand) ---")
            print(f"  {'Group':<44}{'Resv':>6}{'WB nights':>11}{'OPERA nights':>14}{'Revenue OPERA-WB':>18}"
                  f"{'WB 1 night short':>18}{'WB 1 night over':>17}")
            for g in sorted(groups):
                n_, wb_n, op_n, rd, short, over = groups[g]
                print(f"  {g:<44}{n_:>6}{wb_n:>11,.0f}{op_n:>14,.0f}{rd:>+18,.2f}{short:>18}{over:>17}")
            print("  OPERA nights = nights the night audit counted inside the month (no manual date changes).")
            print("  'WB 1 night short' on stays leaving after the month usually means the check-out was set to the")
            print("  last day of the month instead of the 1st of the next month, which drops the last night.")
        missing = [k for k in book if k not in ours]
        if missing:
            print(f"\nNot found in OPERA for this month: {len(missing)} (first: {', '.join(missing[:10])})")
    text = buf.getvalue()
    out = BASE_DIR / "exports" / f"true_revenue_check_{datetime.now():%Y%m%d_%H%M}.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"Saved to {out} - send this file back.")


if __name__ == "__main__":
    main()
