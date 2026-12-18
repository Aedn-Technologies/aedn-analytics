"""8.x pages in the Print portal: Group reconciliation and Commission (same Metabase login, same session).

Who may do what follows Metabase (Admin > Permissions, collection "Finance controls"):
  Gate - Reconcile groups        open it = may record reviews
  Gate - Verify reconciliations  open it = may verify (never their own entry)
  Gate - Commission accounting   open it = may add / verify commission rules and lines, mark them paid
Metabase admins may do all three. OPERA is only read; everything entered goes to Analytics with the person's
e-mail and the time (hotel.finance_entry_log).
"""
import html
import urllib.parse
from datetime import date, datetime, timedelta
from decimal import Decimal

import recon
import settings as APPSET  # v9
from common import oracle_connect, pg_connect

E = html.escape
GATES = {"recon": "Gate - Reconcile groups", "verify": "Gate - Verify reconciliations",
         "commission": "Gate - Commission accounting"}


def perms(sess, read_access, can_open):
    """{'recon','verify','commission','events'} -> bool, cached for the session (cleared when the menu is rebuilt).
    events: may keep the Events and holidays list = may open the Forecast Changes report (Revenue and performance)."""
    if sess.get("perms") is None:
        acc = read_access()
        gates = acc.get("gates", {})
        if sess["superuser"]:
            sess["perms"] = {k: True for k in GATES}
            sess["perms"]["events"] = True
        else:
            sess["perms"] = {k: bool(gates.get(k)) and can_open(sess["token"], gates[k]) for k in GATES}
            ev = acc.get("reports", {}).get("fcchanges")
            sess["perms"]["events"] = bool(ev) and can_open(sess["token"], ev)
    return sess["perms"]


def money(v):
    if v is None or v == "":
        return ""
    v = Decimal(str(v))
    s = f"{abs(v):,.2f}"
    return f"-{s}" if v < 0 else s


def d(v):
    if not v:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%d %b %Y %H:%M")
    return v.strftime("%d %b %Y")


def hidden(sess, **kw):
    return f'<input type="hidden" name="csrf" value="{sess["csrf"]}">' + "".join(
        f'<input type="hidden" name="{E(k)}" value="{E(str(v))}">' for k, v in kw.items())


NEWTAB = ' target="_blank"'


def nav(p, here):
    links = [("/", "Print reports")]
    if p.get("recon") or p.get("verify"):
        links.append(("/recon", "Group reconciliation"))
    if p.get("commission"):
        links.append(("/commission", "Commission"))
    if p.get("events"):
        links.append(("/events", "Events"))
    links.append(("/sets", "Print sets"))
    links.append(("/docs/manual", "Manual"))
    links.append(("/whatsnew", "What's new"))
    switch = ""
    if APPSET.multi_property():   # v9: which property the reconciliation and commission pages work on
        cur = p.get("_property") or APPSET.default_code()
        switch = ('<span style="margin-left:auto;align-self:center;font-size:14px;color:#555">Property: ' + " ".join(
            (f'<b>{E(c)}</b>' if c == cur else
             f'<a href="/property?code={E(c)}&back={urllib.parse.quote(here)}">{E(c)}</a>') for c in APPSET.codes())
            + "</span>")
    # class "pnav", not "tab": the report menu's script treats every .tab as a report tab
    return ('<div style="display:flex;gap:8px;flex-wrap:wrap;margin:6px 0 12px">' + "".join(
        f'<a class="pnav" href="{h}"{NEWTAB if h.startswith("/docs/") else ""} style="text-decoration:none;padding:7px 16px;border-radius:6px;font-size:15px;'
        f'border:1px solid #1F3A5F;{"background:#1F3A5F;color:#fff" if h == here else "background:#fff;color:#1F3A5F"}">'
        f'{E(t)}</a>' for h, t in links) + switch + "</div>")


STYLE = """<style>
main.wide{max-width:1560px}
table.t td.nw,table.t th.nw{white-space:nowrap}
.flag,.ok,.wait{white-space:nowrap}
.pgr{display:flex;justify-content:flex-end;align-items:center;gap:6px;margin:14px 0 4px}
.hd{display:flex;justify-content:space-between;align-items:flex-start;gap:20px;background:#fff;border:1px solid #e3e8ee;
 border-radius:10px;padding:18px 22px;margin:8px 0 14px}
.hd .code{font-size:13px;letter-spacing:.06em;color:#5b6b7c;font-weight:600}
.hd .title{font-size:24px;font-weight:600;color:#1F3A5F;margin:2px 0 6px}
.hd .sub{color:#3d4b5a;font-size:14px}
.hdr{text-align:right}.hdr .note{margin-top:6px;font-size:12px}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:14px}
.kpi{background:#fff;border:1px solid #e3e8ee;border-radius:10px;padding:14px 16px}
.kpi .kl{font-size:12px;color:#5b6b7c;text-transform:uppercase;letter-spacing:.05em}
.kpi .kv{font-size:24px;font-weight:600;color:#1F3A5F;margin:4px 0;font-variant-numeric:tabular-nums}
.kpi .ks{font-size:12px;color:#7a8794}
.kpi.bad{border-color:#e9b4b4;background:#fdf6f6}.kpi.bad .kv{color:#8a1f1f}
.grid2{display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px;margin-bottom:14px}
.panel{background:#fff;border:1px solid #e3e8ee;border-radius:10px;padding:14px 16px}
.panel h3{margin:0 0 8px;font-size:15px;color:#1F3A5F}
.panel table.t td{border-bottom:1px solid #eef1f4}
ul.chk{list-style:none;padding:0;margin:0;display:flex;flex-direction:column;gap:6px}
.box h3{color:#1F3A5F}
@media(max-width:1000px){.kpis{grid-template-columns:1fr 1fr}.grid2{grid-template-columns:1fr}}
table.t{border-collapse:collapse;width:100%;font-size:13px;background:#fff}
table.t th,table.t td{border-bottom:1px solid #e3e8ee;padding:6px 8px;text-align:left;vertical-align:top}
table.t th{background:#f3f6f9;font-weight:600}
table.t td.n,table.t th.n{text-align:right;white-space:nowrap}
.flag{display:inline-block;background:#fbebeb;color:#8a1f1f;border-radius:4px;padding:1px 6px;margin:1px 2px;font-size:12px}
.ok{display:inline-block;background:#e5f4e4;color:#1f5f2a;border-radius:4px;padding:1px 6px;font-size:12px}
.wait{display:inline-block;background:#f9eeda;color:#7a4b00;border-radius:4px;padding:1px 6px;font-size:12px}
.box{background:#fff;border:1px solid #e3e8ee;border-radius:8px;padding:14px;margin:12px 0}
.box h3{margin:0 0 8px}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:end}
.row label{display:flex;flex-direction:column;font-size:12px;gap:3px}
textarea{width:100%;min-height:110px;font-family:Consolas,monospace;font-size:12px}
</style>"""


PER_CHOICES = (10, 20, 50, 100)


def page_args(q):
    """(per, page) from the address: per one of 10/20/50/100 (default 20), page from 1."""
    try:
        per = int(q.get("per") or 20)
    except ValueError:
        per = 20
    per = per if per in PER_CHOICES else 20
    try:
        pg_no = max(1, int(q.get("page") or 1))
    except ValueError:
        pg_no = 1
    return per, pg_no


def per_select(per):
    return ('<label>Per page<select name="per">' + "".join(
        f'<option{" selected" if n == per else ""}>{n}</option>' for n in PER_CHOICES) + "</select></label>")


def pager(path, params, total, per, pg_no):
    """'Showing 21-40 of 135' and clickable page numbers (first, last, two either side of the current page)."""
    pages = max(1, -(-total // per))
    pg_no = min(pg_no, pages)
    if total == 0:
        return ""
    lo, hi = (pg_no - 1) * per + 1, min(pg_no * per, total)

    def link(n, text=None, on=False):
        href = path + "?" + urllib.parse.urlencode({**{k: v for k, v in params.items() if v not in (None, "")},
                                                    "per": per, "page": n})
        style = ("background:#1F3A5F;color:#fff" if on else "background:#fff;color:#1F3A5F")
        return (f'<a href="{E(href)}" style="text-decoration:none;padding:4px 10px;border:1px solid #1F3A5F;'
                f'border-radius:6px;{style}">{E(text or str(n))}</a>')

    nums, last = [], 0
    for n in sorted({1, pages, *range(max(1, pg_no - 2), min(pages, pg_no + 2) + 1)}):
        if n - last > 1:
            nums.append("<span>...</span>")
        nums.append(link(n, on=(n == pg_no)))
        last = n
    prev = link(pg_no - 1, "< Previous") if pg_no > 1 else ""
    nxt = link(pg_no + 1, "Next >") if pg_no < pages else ""
    return (f'<div class="pgr"><span class="note" style="margin-right:8px">Showing {lo}-{hi} of {total}</span>'
            f'{prev}{"".join(nums)}{nxt}</div>')


def stay(a, b):
    """'25 Nov - 24 Dec 2026' on one line."""
    if not a or not b:
        return d(a or b)
    return f"{a:%d %b} - {b:%d %b %Y}" if a.year == b.year else f"{a:%d %b %Y} - {b:%d %b %Y}"


OK_WORDS = ("refreshed", "saved", "added", "verified", "ended", "imported", "deleted")


def banner(msg):
    """Green for a change that went through, red for anything else (errors, refusals)."""
    if not msg:
        return ""
    good = any(w in msg.lower() for w in OK_WORDS) and not msg.lower().startswith(("not saved", "your ", "a ", "already", "that "))
    style = "background:#e5f4e4;color:#1f5f2a;border-color:#b9dfb6" if good else ""
    return f'<div class="msg" style="{style}">{E(msg)}</div>'


def state_badge(state):
    cls = "ok" if state.startswith("Verified") else ("wait" if "waiting" in state or state == "Not reviewed" else "flag")
    return f'<span class="{cls}">{E(state)}</span>'


# ---------------------------------------------------------------- group reconciliation
def recon_list(sess, p, q, msg=""):
    try:
        d_from = recon._date(q.get("from"), "From") or recon.default_period()[0]
        d_to = recon._date(q.get("to"), "To") or recon.default_period()[1]
        code = (q.get("code") or "").strip() or None
        only = q.get("show", "attention")
        chk = q.get("check", "") if q.get("check", "") in recon.CHECKS else ""
        per, pg_no = page_args(q)
        with pg_connect() as pg:      # the copy refreshed hourly - opens at once
            rows = recon.load_copy(pg, d_from, d_to, code)
            choices = recon.block_choices(pg)
            revs = recon.current_reviews(pg, [r["bid"] for r in rows])
    except ValueError as e:
        return f'<main class="wide">{nav(p, "/recon")}<div class="msg">{E(str(e))}</div></main>'
    for r in rows:
        r["state"] = recon.review_state(revs.get(r["bid"]), r)
    shown = rows if only == "all" else [r for r in rows if r["flags"] or not r["state"].startswith("Verified")]
    if chk:      # one check only (e.g. every block with a balance left after departure)
        shown = [r for r in shown if any(x.startswith(chk) for x in r["flags"])]
    total = len(shown)
    pg_no = min(pg_no, max(1, -(-total // per)))
    page_rows = shown[(pg_no - 1) * per: pg_no * per]
    params = {"from": d_from, "to": d_to, "code": code, "show": only, "check": chk}
    nav_pages = pager("/recon", params, total, per, pg_no)
    ret = urllib.parse.urlencode({**{k: v for k, v in params.items() if v}, "per": per, "page": pg_no})
    body = [STYLE, nav(p, "/recon"), banner(msg),
            f"""<form method="get" action="/recon" class="box row">
<label>Blocks staying from<input type="date" name="from" value="{d_from}"></label>
<label>to<input type="date" name="to" value="{d_to}"></label>
<label>Block code or name<input name="code" value="{E(code or '')}" size="22" list="blocks" autocomplete="off"
 placeholder="type to search - all"></label>
<datalist id="blocks">{"".join(f'<option value="{E(c or "")}">{E((n or "").title())} - {stay(a, b)}</option>' for c, n, a, b in choices)}</datalist>
<label>Show<select name="show"><option value="attention"{' selected' if only != 'all' else ''}>Needing attention</option>
<option value="all"{' selected' if only == 'all' else ''}>All blocks</option></select></label>
<label>Check<select name="check"><option value="">Any check</option>{"".join(f'<option{" selected" if c == chk else ""}>{E(c)}</option>' for c in recon.CHECKS)}</select></label>
{per_select(per)}<button class="go">Show</button></form>
<p class="note">Figures are OPERA's, copied every hour. Charges = all postings except payments; balance = charges - payments - moved
to city ledger. Group statistics = OPERA's room and package revenue for the block. {total} of {len(rows)} blocks match{" (searching all dates)" if code else ""}.
Figures read from OPERA {d(min((r['refreshed_at'] for r in rows), default=None)) or 'not yet'} (refreshed every hour; open a block
and press Refresh from OPERA for the latest).</p>
<form method="post" action="/recon/refresh-all">{hidden(sess, frm=d_from, to=d_to)}<button class="out"
 style="color:#1F3A5F;border-color:#1F3A5F" title="Reads every block staying in the dates above live from OPERA (up to a year back) - takes a few minutes">Refresh all from OPERA now</button></form>""",
            '<table class="t"><tr><th>Block</th><th>Stay</th><th class="n">Rooms</th><th class="n">Group stats revenue</th>'
            '<th class="n">Charges</th><th class="n">Payments</th><th class="n">City ledger</th><th class="n">Balance</th>'
            '<th>Checks</th><th>Review</th><th></th></tr>']
    for r in page_rows:
        fl = "".join(f'<span class="flag">{E(x)}</span>' for x in r["flags"]) or '<span class="ok">OK</span>'
        body.append(f"""<tr><td><b>{E(r['code'] or '')}</b><br><small>{E(r['name'] or '')} · {E(r['status'] or '')}</small></td>
<td class="nw">{stay(r['arrival'], r['departure'])}</td><td class="n">{r['members']}</td>
<td class="n">{money(r['gs_room_rev'] + r['gs_pkg_rev'])}</td><td class="n">{money(r['charges'])}</td>
<td class="n">{money(r['payments'])}</td><td class="n">{money(r['city_ledger'])}</td><td class="n"><b>{money(r['balance'])}</b></td>
<td>{fl}</td><td>{state_badge(r['state'])}</td>
<td><a href="/recon/block?bid={r['bid']}&from={d_from}&to={d_to}&ret={urllib.parse.quote(ret)}">Open</a></td></tr>""")
    if not page_rows:
        body.append('<tr><td colspan="11">No blocks match. If the figures were never read, press Refresh all from OPERA '
                    'now, or wait for the hourly refresh.</td></tr>')
    body.append("</table>" + nav_pages)
    return '<main class="wide">' + "".join(body) + "</main>"


def recon_block(sess, p, q, msg=""):
    bid = int(q.get("bid") or 0)
    d_from = recon._date(q.get("from"), "From") or recon.default_period()[0]
    d_to = recon._date(q.get("to"), "To") or recon.default_period()[1]
    with pg_connect() as pg:
        found = recon.load_copy(pg, None, None, bid=bid)
        row = found[0] if found else None
        if row is None:     # not in the copy yet: read this one block live (seconds)
            with oracle_connect() as ora:
                row = recon.refresh_block(ora, pg, bid)
        if row is None:
            return f'<main class="wide">{nav(p, "/recon")}<div class="msg">Block not found.</div></main>'
        state = recon.review_state(recon.current_reviews(pg, [bid]).get(bid), row)
        with pg.cursor() as c:
            c.execute("""SELECT review_id, status, agreed_amount, reference, note, opera_balance, entered_by, entered_at,
                                verify_result, verify_note, verified_by, verified_at, superseded
                         FROM hotel.group_recon_reviews WHERE resort = %s AND allotment_header_id = %s
                         ORDER BY review_id DESC""", (recon.RESORT, bid))
            hist = c.fetchall()
    cur = next((h for h in hist if not h[12]), None)
    fl = "".join(f'<span class="flag">{E(x)}</span>' for x in row["flags"]) or '<span class="ok">No checks raised</span>'
    ret = q.get("ret") or urllib.parse.urlencode({"from": d_from, "to": d_to})
    back = f'<p><a href="/recon?{E(ret)}">&larr; Back to the list</a></p>'
    gs_rev = row["gs_room_rev"] + row["gs_pkg_rev"]
    bal = row["balance"]
    kpi = lambda label, val, sub="", tone="": (  # noqa: E731
        f'<div class="kpi {tone}"><div class="kl">{E(label)}</div><div class="kv">{E(val)}</div>'
        f'<div class="ks">{E(sub)}</div></div>')
    tiles = "".join([
        kpi("Charges", money(row["charges"]), "all postings except payments"),
        kpi("Payments", money(row["payments"]), "received on the folios"),
        kpi("Moved to city ledger", money(row["city_ledger"]),
            f"{row['ar_closed']} of {row['ar_invoices']} invoice(s) closed"),
        kpi("Balance on folios", money(bal), "charges - payments - city ledger",
            "bad" if abs(bal) > recon.TOL and row["departure"] and row["departure"] < date.today() else "")])
    panel = lambda title, rows: (  # noqa: E731
        f'<div class="panel"><h3>{E(title)}</h3><table class="t">' + "".join(
            f'<tr><td>{E(k)}</td><td class="n">{E(str(v))}</td></tr>' for k, v in rows) + "</table></div>")
    checks = ("".join(f'<li><span class="flag">{E(x)}</span></li>' for x in row["flags"])
              or '<li><span class="ok">No checks raised</span></li>')
    body = [STYLE, nav(p, "/recon"), back, banner(msg),
            f"""<div class="hd"><div><div class="code">{E(row['code'] or '')}</div>
<div class="title">{E((row['name'] or '').title())}</div>
<div class="sub">{stay(row['arrival'], row['departure'])} &nbsp;·&nbsp; OPERA status {E(row['status'] or '')}
&nbsp;·&nbsp; {state_badge(state)}</div></div>
<form method="post" action="/recon/refresh" class="hdr">{hidden(sess, bid=bid, frm=d_from, to=d_to, ret=ret)}
<button class="out" style="color:#1F3A5F;border-color:#1F3A5F">Refresh from OPERA</button>
<div class="note">Read from OPERA {d(row.get('refreshed_at'))}</div></form></div>""",
            f'<div class="kpis">{tiles}</div>',
            '<div class="grid2">'
            + panel("OPERA group statistics", [("Room nights", f"{row['gs_nights']:,}"),
                                               ("Room revenue", money(row["gs_room_rev"])),
                                               ("Package revenue", money(row["gs_pkg_rev"])),
                                               ("Total", money(gs_rev))])
            + panel("Folios", [("Member reservations", row["members"]),
                               ("Master reservation", "Yes" if row["has_master"] == "Y" else "No"),
                               ("Balance on the master", money(row["master_balance"])),
                               ("Balance on members", money(row["member_balance"]))])
            + f'<div class="panel"><h3>Checks</h3><ul class="chk">{checks}</ul></div></div>']
    if p.get("recon"):
        opts = "".join(f"<option>{s}</option>" for s in recon.STATUSES)
        body.append(f"""<form method="post" action="/recon/review" class="box"><h3>Record a review</h3>
{hidden(sess, bid=bid, frm=d_from, to=d_to, ret=ret)}<div class="row">
<label>Result<select name="status">{opts}</select></label>
<label>Agreed amount<input name="amount" size="12" placeholder="optional"></label>
<label>Reference (receipt, invoice, bank)<input name="reference" size="24"></label>
<label style="flex:1">Note<input name="note" style="width:100%"></label>
<button class="go">Save review</button></div>
<p class="note">OPERA's figures above are saved with the review. If they change later, the review reopens.</p></form>""")
    if p.get("verify") and cur and not cur[10]:
        if cur[6] == sess["email"]:
            body.append('<div class="box"><p class="note">You recorded this review, so someone else must verify it.</p></div>')
        else:
            body.append(f"""<form method="post" action="/recon/verify" class="box"><h3>Verify the review by {E(cur[6])}</h3>
{hidden(sess, review_id=cur[0], bid=bid, frm=d_from, to=d_to, ret=ret)}<div class="row">
<label>Result<select name="result"><option>Verified</option><option>Rejected</option></select></label>
<label style="flex:1">Note<input name="note" style="width:100%"></label><button class="go">Save</button></div></form>""")
    body.append('<div class="box"><h3>History</h3><table class="t"><tr><th>When</th><th>By</th><th>Result</th>'
                '<th class="n">Agreed</th><th>Reference</th><th>Note</th><th class="n">OPERA balance then</th>'
                '<th>Verification</th></tr>')
    for h in hist:
        ver = f"{E(h[8] or '')} by {E(h[10])} {d(h[11])} {E(h[9] or '')}" if h[10] else "-"
        body.append(f"<tr><td>{d(h[7])}</td><td>{E(h[6])}</td><td>{E(h[1])}{' (replaced)' if h[12] else ''}</td>"
                    f"<td class='n'>{money(h[2])}</td><td>{E(h[3] or '')}</td><td>{E(h[4] or '')}</td>"
                    f"<td class='n'>{money(h[5])}</td><td>{ver}</td></tr>")
    if not hist:
        body.append('<tr><td colspan="8">No reviews yet.</td></tr>')
    body.append("</table></div>")
    return '<main class="wide">' + "".join(body) + "</main>"


def recon_post(sess, p, path, f):
    """Returns (redirect url)."""
    bid = int(f.get("bid") or 0)
    back = (f"/recon/block?bid={bid}&from={f.get('frm', '')}&to={f.get('to', '')}"
            f"&ret={urllib.parse.quote(f.get('ret', ''))}")
    try:
        if not (p.get("recon") or p.get("verify")):
            raise ValueError("Your Metabase group does not include group reconciliation.")
        with oracle_connect() as ora, pg_connect() as pg:
            if path == "/recon/refresh":
                recon.refresh_block(ora, pg, bid)
                return back + "&msg=" + urllib.parse.quote_plus("Figures refreshed from OPERA")
            if path == "/recon/refresh-all":
                with pg.cursor() as c:
                    c.execute("SELECT pg_try_advisory_lock(85085)")
                    if not c.fetchone()[0]:
                        raise ValueError("A refresh of all blocks is already running - try again in a few minutes.")
                t = date.today()
                # the dates shown on the page (not only the last 45 days), at most recon_lookback_days back
                back = max(45, int(recon._setting(pg, "recon_lookback_days", "365") or 365))
                def _d(v, default):
                    try:
                        return date.fromisoformat((v or "").strip()[:10])
                    except ValueError:
                        return default
                d_from = max(_d(f.get("frm"), t - timedelta(days=45)), t - timedelta(days=back))
                d_to = max(_d(f.get("to"), t + timedelta(days=14)), d_from)
                rows = recon.block_figures(ora, pg, d_from, d_to)
                recon.save_copy(pg, rows)
                return f"/recon?from={f.get('frm', '')}&to={f.get('to', '')}&msg=" + urllib.parse.quote_plus(
                    f"{len(rows)} blocks staying {d_from:%d %b %Y} - {d_to:%d %b %Y} refreshed from OPERA")
            if path == "/recon/review":
                if not p.get("recon"):
                    raise ValueError("Your Metabase group may not record reviews.")
                row = recon.refresh_block(ora, pg, bid)    # the review keeps OPERA's figures as they are right now
                if row is None:
                    raise ValueError("Block not found.")
                recon.add_review(pg, sess["email"], row, f.get("status"), recon._num(f.get("amount"), "Agreed amount"),
                                 (f.get("reference") or "").strip()[:200], (f.get("note") or "").strip()[:1000])
                return back + "&msg=" + urllib.parse.quote_plus("Review saved")
            if path == "/recon/verify":
                if not p.get("verify"):
                    raise ValueError("Your Metabase group may not verify reviews.")
                recon.verify_review(pg, sess["email"], int(f.get("review_id") or 0), f.get("result"),
                                    (f.get("note") or "").strip()[:1000])
                return back + "&msg=" + urllib.parse.quote_plus("Verification saved")
    except ValueError as e:
        return back + "&msg=" + urllib.parse.quote_plus(str(e))
    return back


# ---------------------------------------------------------------- commission
def commission_page(sess, p, q, msg=""):
    with pg_connect() as pg:
        rl = recon.rules(pg)
        per, pg_no = page_args(q)
        st, st_total = recon.statements(pg, q.get("status") or None, per, (pg_no - 1) * per)
        if not st and st_total and pg_no > 1:      # page past the end (e.g. after a filter change): show the last one
            pg_no = max(1, -(-st_total // per))
            st, st_total = recon.statements(pg, q.get("status") or None, per, (pg_no - 1) * per)
        with pg.cursor() as c:
            c.execute("SELECT status, COUNT(*), COALESCE(SUM(commission), 0) FROM hotel.commission_statements "
                      "WHERE resort = %s GROUP BY status", (recon.RESORT,))
            tot = {r[0]: (r[1], r[2]) for r in c.fetchall()}
    today = date.today()
    body = [STYLE, nav(p, "/commission"), banner(msg),
            '<p class="note">Commission is calculated in the online booking engine and confirmed and paid by Accounting. '
            'OPERA holds no commission. Rules give the expected percentage per rate code or travel agent (used in the '
            'Net Rate report); lines record what the booking engine calculated, then payment.</p>',
            '<div class="box"><h3>Summary</h3><table class="t" style="max-width:520px"><tr><th>Status</th>'
            '<th class="n">Lines</th><th class="n">Commission</th></tr>' + "".join(
                f'<tr><td>{s}</td><td class="n">{tot.get(s, (0, 0))[0]}</td><td class="n">{money(tot.get(s, (0, 0))[1])}</td></tr>'
                for s in ("Confirmed", "Disputed", "Paid", "Cancelled")) + "</table></div>"]
    # rules
    body.append('<div class="box"><h3>Commission rules</h3><table class="t"><tr><th>For</th><th class="n">%</th><th>Applies to</th>'
                '<th>Valid</th><th>Entered</th><th>Verified</th><th></th></tr>')
    for r in rl:
        who = "Rate code " + r["rule_key"] if r["rule_type"] == "rate_code" else f"Agent {r['rule_label'] or ''} ({r['rule_key']})"
        state = "Ended" if r["ended_at"] else ("" if r["verified_by"] else "waiting")
        acts = ""
        if not r["ended_at"]:
            if not r["verified_by"] and r["entered_by"] != sess["email"]:
                acts += (f'<form method="post" action="/commission/rule-verify" style="display:inline">{hidden(sess, rule_id=r["rule_id"])}'
                         '<button class="out" style="color:#1F3A5F;border-color:#1F3A5F">Verify</button></form> ')
            acts += (f'<form method="post" action="/commission/rule-end" style="display:inline">{hidden(sess, rule_id=r["rule_id"])}'
                     '<button class="out" style="color:#8a1f1f;border-color:#8a1f1f">End</button></form>')
        body.append(f"<tr><td>{E(who)}{' <small>(ended)</small>' if state == 'Ended' else ''}</td><td class='n'>{r['percent']}</td>"
                    f"<td>{E(r['basis'])}</td><td>{d(r['valid_from'])} - {d(r['valid_to']) or 'open'}</td>"
                    f"<td>{E(r['entered_by'])}<br><small>{d(r['entered_at'])}</small></td>"
                    f"<td>{E(r['verified_by'] or ('waiting' if not r['ended_at'] else ''))}</td><td>{acts}</td></tr>")
    if not rl:
        body.append('<tr><td colspan="7">No rules yet - Net Rate shows commission 0 until a rule is added and verified.</td></tr>')
    body.append(f"""</table><form method="post" action="/commission/rule" class="row" style="margin-top:10px">{hidden(sess)}
<label>For<select name="rule_type"><option value="rate_code">Rate code</option><option value="agent">Travel agent (OPERA profile id)</option></select></label>
<label>Rate code / agent id<input name="rule_key" size="14" required></label>
<label>Agent name<input name="rule_label" size="18" placeholder="agents only"></label>
<label>Percent<input name="percent" size="6" required></label>
<label>Applies to<select name="basis"><option value="net">Net rate (room + package, excl. tax)</option>
<option value="room">Room only</option><option value="gross">Gross (incl. tax)</option></select></label>
<label>From<input type="date" name="valid_from" value="{today}" required></label><label>To<input type="date" name="valid_to"></label>
<label style="flex:1">Note<input name="note" style="width:100%"></label><button class="go">Add rule</button></form>
<p class="note">A rule counts in Net Rate once a second person has verified it.</p></div>""")
    # lines
    body.append(f"""<div class="box"><h3>Commission lines</h3>
<form method="get" action="/commission" class="row"><label>Show<select name="status"><option value="">Open first, all</option>
{''.join(f'<option{" selected" if q.get("status") == s else ""}>{s}</option>' for s in ("Confirmed", "Disputed", "Paid", "Cancelled"))}
</select></label>{per_select(per)}<button class="go">Show</button></form>
<table class="t" style="margin-top:8px"><tr><th>Booking</th><th>Agent</th><th>Arrival</th><th class="n">Nights</th>
<th class="n">Revenue</th><th class="n">%</th><th class="n">Commission</th><th>Status</th><th>Entered</th><th>Paid</th><th></th></tr>""")
    for s in st:
        acts = ""
        if s["status"] in ("Confirmed", "Disputed"):
            acts = (f'<form method="post" action="/commission/line-action" class="row">{hidden(sess, line_id=s["line_id"])}'
                    f'<input name="paid_reference" size="10" placeholder="payment ref"><input type="date" name="paid_date">'
                    '<button class="out" name="action" value="paid" style="color:#1F3A5F;border-color:#1F3A5F">Paid</button>'
                    '<button class="out" name="action" value="Disputed" style="color:#7a4b00;border-color:#7a4b00">Dispute</button>'
                    '<button class="out" name="action" value="Cancelled" style="color:#8a1f1f;border-color:#8a1f1f">Cancel</button></form>')
        matched = "" if s["resv_name_id"] else ' <small title="No OPERA reservation with this confirmation number">(not in OPERA)</small>'
        body.append(f"<tr><td>{E(s['booking_ref'])}{matched}</td><td>{E(s['agent_name'] or '')}</td><td>{d(s['arrival'])}</td>"
                    f"<td class='n'>{s['nights'] or ''}</td><td class='n'>{money(s['revenue'])}</td><td class='n'>{s['percent'] or ''}</td>"
                    f"<td class='n'>{money(s['commission'])}</td><td>{E(s['status'])}</td>"
                    f"<td>{E(s['entered_by'])}<br><small>{d(s['entered_at'])}</small></td>"
                    f"<td>{d(s['paid_date'])} {E(s['paid_reference'] or '')}</td><td>{acts}</td></tr>")
    if not st:
        body.append('<tr><td colspan="11">No lines.</td></tr>')
    body.append(pager("/commission", {"status": q.get("status")}, st_total, per, pg_no).join(["</table>", ""]))
    body.append(f"""
<form method="post" action="/commission/line" class="row" style="margin-top:10px">{hidden(sess)}
<label>Booking ref<input name="booking_ref" size="12" required></label><label>Agent<input name="agent_name" size="16"></label>
<label>Arrival<input type="date" name="arrival"></label><label>Nights<input name="nights" size="4"></label>
<label>Revenue<input name="revenue" size="9"></label><label>%<input name="percent" size="5"></label>
<label>Commission<input name="commission" size="9" required></label><label style="flex:1">Note<input name="note" style="width:100%"></label>
<button class="go">Add line</button></form>
<form method="post" action="/commission/import" style="margin-top:12px">{hidden(sess)}
<p class="note">{E(recon.CSV_HELP)}</p><textarea name="csv" placeholder="booking ref,agent,arrival,nights,revenue,percent,commission"></textarea>
<button class="go">Import lines</button></form></div>""")
    return '<main class="wide">' + "".join(body) + "</main>"


def commission_post(sess, p, path, f):
    if not p.get("commission"):
        return "/commission?msg=" + urllib.parse.quote_plus("Your Metabase group may not change commission.")
    try:
        with pg_connect() as pg:
            u = sess["email"]
            if path == "/commission/rule":
                recon.add_rule(pg, u, f.get("rule_type"), (f.get("rule_key") or "").strip(), (f.get("rule_label") or "").strip(),
                               recon._num(f.get("percent"), "Percent", True), f.get("basis"),
                               recon._date(f.get("valid_from"), "From", True), recon._date(f.get("valid_to"), "To"),
                               (f.get("note") or "").strip()[:500])
                msg = "Rule added - a second person must verify it"
            elif path == "/commission/rule-verify":
                recon.verify_rule(pg, u, int(f.get("rule_id") or 0))
                msg = "Rule verified"
            elif path == "/commission/rule-end":
                recon.end_rule(pg, u, int(f.get("rule_id") or 0))
                msg = "Rule ended"
            elif path == "/commission/line":
                with oracle_connect() as ora:
                    recon.add_statement(pg, ora, u, f)
                pg.commit()
                msg = "Line added"
            elif path == "/commission/import":
                with oracle_connect() as ora:
                    n = recon.import_csv(pg, ora, u, f.get("csv") or "")
                msg = f"{n} lines imported"
            elif path == "/commission/line-action":
                recon.set_statement(pg, u, int(f.get("line_id") or 0), f.get("action"), f.get("paid_date"),
                                    (f.get("paid_reference") or "").strip()[:100], (f.get("note") or "").strip()[:500])
                msg = "Saved"
            else:
                msg = "Unknown action"
    except ValueError as e:
        msg = str(e)
    except Exception as e:  # noqa: BLE001 - e.g. a duplicate booking reference
        msg = "Not saved: " + str(e).splitlines()[0][:200]
    return "/commission?msg=" + urllib.parse.quote_plus(msg)


# ----------------------------------------------------------------- events and holidays
def events_page(sess, p, q, msg=""):
    """The list behind 'Events and holidays' on the dashboard and the demand alerts (hotel.events)."""
    with pg_connect() as pg, pg.cursor() as c:
        c.execute("SELECT resort, date_from, date_to, event_name, COALESCE(notes, '') FROM hotel.events "
                  "WHERE date_to >= CURRENT_DATE - 30 ORDER BY date_from, event_name")
        rows = c.fetchall()
    body = [STYLE, nav(p, "/events"), banner(msg),
            '<div class="hd"><div><div class="title">Events and holidays</div><div class="sub">Dates that change demand: '
            'holidays, festivals, theme weeks, airline changes, large groups. They are listed on the dashboard (Forecast &amp; '
            'Pace tab) with the occupancy on the books and forecast for those nights, and appear in the demand alerts. '
            'Jamaica public holidays, the main US holiday weekends and the festive season were added automatically - '
            'change or delete any of them here.</div></div></div>',
            f"""<form method="post" action="/events/add" class="box row">{hidden(sess)}
<label>Event<br><input name="name" required maxlength="80" style="width:260px"></label>
<label>From<br><input type="date" name="d1" required></label>
<label>To<br><input type="date" name="d2" required></label>
<label>Note<br><input name="note" maxlength="200" style="width:320px"></label>
<button class="go" style="align-self:flex-end;margin-top:0">Add event</button></form>""",
            '<table class="t"><tr><th>Event</th><th class="nw">From</th><th class="nw">To</th><th>Note</th><th></th></tr>']
    for resort, d1, d2, name, note in rows:
        body.append(f'<tr><td>{E(name)}</td><td class="nw">{d(d1)}</td><td class="nw">{d(d2)}</td><td>{E(note)}</td>'
                    f'<td><form method="post" action="/events/delete">{hidden(sess, resort=resort, d1=d1, name=name)}'
                    f'<button class="out">Delete</button></form></td></tr>')
    if not rows:
        body.append('<tr><td colspan="5">No events yet - add the first one above.</td></tr>')
    body.append("</table>")
    return '<main class="wide">' + "".join(body) + "</main>"


def events_post(sess, p, path, f):
    """Returns the redirect url."""
    def back(m):
        return "/events?msg=" + urllib.parse.quote_plus(m)
    if not p.get("events"):
        return back("Your Metabase group may not change the events list.")
    try:
        with pg_connect() as pg:
            with pg.cursor() as c:
                if path == "/events/add":
                    name = (f.get("name") or "").strip()[:80]
                    d1, d2 = date.fromisoformat(f.get("d1", "")), date.fromisoformat(f.get("d2", ""))
                    if not name:
                        return back("Not saved: type the event's name.")
                    if d2 < d1:
                        return back("Not saved: To is before From.")
                    if (d2 - d1).days > 120:
                        return back("Not saved: an event can last up to 120 days.")
                    resorts = [p.get("_property") or APPSET.default_code()]   # v9: the property picked in the portal
                    for r in resorts:
                        c.execute("INSERT INTO hotel.events (resort, date_from, date_to, event_name, notes) "
                                  "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (resort, date_from, event_name) "
                                  "DO UPDATE SET date_to = EXCLUDED.date_to, notes = EXCLUDED.notes",
                                  (r, d1, d2, name, (f.get("note") or "").strip()[:200] or None))
                    recon.log_entry(pg, sess["email"], "events", "add", f"{d1} {name}", f"to {d2}")
                    msg = f"Event added: {name}"
                elif path == "/events/delete":
                    c.execute("DELETE FROM hotel.events WHERE resort = %s AND date_from = %s AND event_name = %s",
                              (f.get("resort"), date.fromisoformat(f.get("d1", "")), f.get("name")))
                    recon.log_entry(pg, sess["email"], "events", "delete", f"{f.get('d1')} {f.get('name')}")
                    msg = f"Event deleted: {f.get('name')}"
                else:
                    return back("Unknown action.")
            pg.commit()
        return back(msg)
    except ValueError:
        return back("Not saved: pick both dates.")
