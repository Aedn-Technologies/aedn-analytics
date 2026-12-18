"""Print the columns of OPERA lookup tables (metadata only) so the next features can be wired up:
out-of-order rooms, room-type inventory, housekeeping status, market-code names.

    python list_columns.py
"""
from common import ORACLE_SCHEMA, oracle_connect

TABLES = ["ROOM", "ROOM_REPAIRS", "ROOM_CATEGORY_TEMPLATE", "RESORT_ROOM_CATEGORY", "MARKET_CODES_TEMPLATE"]
with oracle_connect() as ora, ora.cursor() as c:
    for t in TABLES:
        c.execute("SELECT column_name, data_type FROM all_tab_columns WHERE owner = :o AND table_name = :t ORDER BY column_id",
                  o=ORACLE_SCHEMA, t=t)
        cols = c.fetchall()
        print(f"\n{t} ({len(cols)} columns)")
        print("  " + ", ".join(f"{n}" for n, _ in cols) if cols else "  (not visible)")
