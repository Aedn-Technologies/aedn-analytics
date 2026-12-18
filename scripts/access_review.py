"""Quarterly access review: who can open which part of Aedn Analytics, as one CSV for department heads to confirm.

Reads Metabase (users, groups, collection and database permissions) and the Print portal audit log.
Read-only: nothing is changed. No passwords are read or written.

    cd C:\\OperaAnalytics\\scripts ; ..\\venv\\Scripts\\Activate.ps1
    python access_review.py

Writes C:\\OperaAnalytics\\exports\\access_review_<date>.csv  (one row per person).
Columns: name, e-mail, active, administrator, groups, last Metabase login, access to the dashboard,
the reports, the live guest lists (guest names) and the live OPERA connection, last print in the portal,
and two empty columns for the department head: "Keep access? (Y/N)" and "Reviewed by".
"""
import csv
import os
from datetime import datetime

import build_dashboard as bd
import build_reports as B
from common import BASE_DIR

LEVEL = {"write": "Edit", "read": "View", "none": "No access"}
RANK = {"none": 0, "read": 1, "write": 2}


def group_names():
    return {g["id"]: g["name"] for g in bd.items(bd.api("GET", "/api/permissions/group"))}


def memberships():
    """{user_id: [group_id, ...]}"""
    out = {}
    for uid, ms in (bd.api("GET", "/api/permissions/membership") or {}).items():
        out[int(uid)] = [m["group_id"] for m in ms]
    return out


def collection_ids():
    want = {bd.COLLECTION: "Dashboard", B.COLL: "Reports"}
    found, live = {}, None
    for c in bd.items(bd.api("GET", "/api/collection")):
        if c.get("archived"):
            continue
        if c.get("name") in want and c.get("location", "/") == "/":
            found[want[c["name"]]] = c["id"]
        if c.get("name") == B.COLL_LIVE:
            live = c["id"]
    if live:
        found["Live guest lists (guest names)"] = live
    return found


def collection_levels(cids):
    """{group_id: {area: 'read'|'write'|'none'}}"""
    graph = (bd.api("GET", "/api/collection/graph") or {}).get("groups", {})
    return {int(g): {area: perms.get(str(cid), perms.get(cid, "none")) for area, cid in cids.items()}
            for g, perms in graph.items()}


def live_db_groups():
    """Groups whose reports can read the live OPERA connection (data access not blocked)."""
    db_id = next((d["id"] for d in bd.items(bd.api("GET", "/api/database"))
                  if d["name"].strip().lower() == B.LIVE_DB.lower()), None)
    if db_id is None:
        return set(), False
    graph = (bd.api("GET", "/api/permissions/graph") or {}).get("groups", {})
    out = set()
    for g, dbs in graph.items():
        p = dbs.get(str(db_id)) or dbs.get(db_id) or {}
        if not isinstance(p, dict):
            continue
        if "view-data" in p:                     # Metabase 0.50 and later
            ok = p["view-data"] != "blocked"       # anything else lets saved reports run on it
        else:                                    # older format
            data = p.get("data", {})
            ok = data.get("schemas") not in (None, "none", "block") or data.get("native") not in (None, "none")
        if ok:
            out.add(int(g))
    return out, True


def last_prints():
    f = BASE_DIR / "logs" / "portal_audit.csv"
    out = {}
    try:
        with f.open(encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if row.get("result") == "ok":
                    out[row["user"].lower()] = max(out.get(row["user"].lower(), ""), row["time"])
    except OSError:
        pass
    return out


def main():
    print(f"Reading access from Metabase at {bd.MB_URL} (read-only)")
    bd.login()
    names = group_names()
    member = memberships()
    cids = collection_ids()
    levels = collection_levels(cids)
    live_groups, has_live = live_db_groups()
    prints = last_prints()
    areas = list(cids)

    rows = []
    for u in bd.items(bd.api("GET", "/api/user?status=all")):
        gids = member.get(u["id"], [])
        admin = bool(u.get("is_superuser"))
        row = {"Name": u.get("common_name") or f"{u.get('first_name', '')} {u.get('last_name', '')}".strip(),
               "E-mail": u.get("email", ""), "Active": "Yes" if u.get("is_active") else "No (deactivated)",
               "Administrator": "Yes" if admin else "No",
               "Groups": ", ".join(sorted(names.get(g, str(g)) for g in gids if names.get(g) != "All Users")) or "-",
               "Last Metabase login": (u.get("last_login") or "")[:16].replace("T", " ") or "never"}
        for area in areas:
            best = "write" if admin else max((levels.get(g, {}).get(area, "none") for g in gids), key=RANK.get,
                                             default="none")
            row[area] = LEVEL.get(best, best)
        if has_live:
            row["Live OPERA connection"] = "Yes" if admin or any(g in live_groups for g in gids) else "No"
        row["Last print (portal)"] = prints.get(row["E-mail"].lower(), "never")
        row["Keep access? (Y/N)"] = ""
        row["Reviewed by"] = ""
        rows.append(row)
    rows.sort(key=lambda r: (r["Active"] != "Yes", r["Name"].lower()))

    out_dir = BASE_DIR / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"access_review_{datetime.now():%Y%m%d}.csv"
    with out.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["Name"])
        w.writeheader()
        w.writerows(rows)
    active = sum(1 for r in rows if r["Active"] == "Yes")
    names_access = sum(1 for r in rows if r["Active"] == "Yes" and r.get("Live guest lists (guest names)") in ("View", "Edit"))
    print(f"{len(rows)} accounts ({active} active); {names_access} active accounts can see guest names.")
    print(f"Saved {out}\nSend it to each department head to fill in 'Keep access?', then remove leavers in "
          f"Metabase (Admin > People > Deactivate).")


if __name__ == "__main__":
    if not __import__("common").setting("MB_API_KEY"):
        print("(MB_API_KEY not set in .env - you will be asked for a Metabase admin login.)")
    main()
