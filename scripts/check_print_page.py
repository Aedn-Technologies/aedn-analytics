"""Support check for the Print reports page in Metabase: what the page holds and the Metabase settings it needs.
python check_print_page.py          read-only check
python check_print_page.py --fix    allow the portal inside Metabase pages, and point the dashboard 'Print reports'
                                     links straight at the portal (http://<server>:8095/)"""
import sys
import urllib.parse
import json

import build_dashboard as bd
import build_reports as B
from common import BASE_DIR

bd.login()
print("Site URL:", B.mb_setting("site-url"))
try:
    cfg = json.loads((BASE_DIR / "config" / "print_page.json").read_text())
except (OSError, ValueError):
    raise SystemExit("config\\print_page.json not found - run build_reports.py first")
print("Portal address:", cfg.get("portal_url"), "| page:", cfg.get("page"), "| portal allows framing from:", cfg.get("frame_origins"))
host = urllib.parse.urlparse(cfg.get("portal_url") or "").hostname or ""
item = next((x for x in (bd.api("GET", "/api/setting", fail_ok=True) or [])
             if isinstance(x, dict) and x.get("key") == "allowed-iframe-hosts"), None)
if item is None:
    print("Allowed iframe hosts: setting not offered by this Metabase version")
else:
    v = item.get("value")
    print("Allowed iframe hosts:", "(default) " if v is None else "",
          str(v if v is not None else item.get("default") or "").replace("\n", " "))
if "--fix" in sys.argv and host:
    print("Fix:", B.allow_iframe_host(host))
    url = (cfg.get("portal_url") or "").rstrip("/") + "/"
    print("Links now open the portal on:", ", ".join(B.relink_print(cfg["page"], url)) or "(no old links found)")
d = bd.api("GET", f"/api/dashboard/{cfg['page']}", fail_ok=True)
if not d:
    raise SystemExit("The Print reports page could not be read from Metabase.")
print(f"Page '{d.get('name')}' archived={d.get('archived')} tabs={len(d.get('tabs') or [])} cards={len(d.get('dashcards') or [])}")
for c in d.get("dashcards") or []:
    vs = c.get("visualization_settings") or {}
    print(f"  card at row {c.get('row')}: type={(vs.get('virtual_card') or {}).get('display')} "
          f"size={c.get('size_x')}x{c.get('size_y')} iframe={vs.get('iframe')!r} text={str(vs.get('text'))[:60]!r}")
