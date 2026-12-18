"""Step 2: automated OPERA data dictionary.

Writes CSV files to C:\\OperaAnalytics\\exports\\discovery_<timestamp>\\ and prints a short
summary. Reads Oracle METADATA only (DBA_* views) - no guest or financial records.

Needs either SELECT_CATALOG_ROLE on OPERA_ANALYTICS_RO (dba_kit/02_grants_and_views.sql)
or run it with a DBA account by pointing OPERA_ENV at a separate .env file.

Share only the printed summary (or attach the CSVs) - do not paste raw output into chat.
"""
import csv
from datetime import datetime

from common import EXPORT_DIR, ORACLE_SCHEMA, oracle_connect

# Tables we expect an OPERA V5 install to use for analytics. Unknown names are simply reported missing.
CORE_TABLES = [
    "RESERVATION_STAT_DAILY", "RESERVATION_SUMMARY", "RESERVATION_DAILY_ELEMENTS",
    "RESERVATION_DAILY_ELEMENT_NAME", "RESERVATION_NAME", "FINANCIAL_TRANSACTIONS",
    "TRX$_CODES", "ROOM", "RESORT_ROOM_CATEGORY", "ROOM_CATEGORY_TEMPLATE", "ROOM_REPAIR",
    "BUSINESSDATE", "RESORT", "RESORT_MARKETS", "MARKET_CODES_TEMPLATE", "RESORT_MARKET_GROUPS",
    "RESORT_SOURCE_CODES", "SOURCE_CODES_TEMPLATE", "RESORT_RATE_CLASSES", "RATE_HEADER",
    "ALLOTMENT_HEADER", "NAME",
]
# Name patterns that catch the same data under different names on this install.
PATTERNS = ["%STAT_DAILY%", "%DAILY_ELEMENT%", "FINANCIAL_TRANS%", "%ROOM_CATEG%", "%BUSINESSDATE%",
            "%MARKET%", "%SOURCE_CODE%", "ROOM", "ROOM_%", "%REVENUE%", "%FORECAST%", "%OCCUP%"]
# Never profile columns of these (sensitive).
EXCLUDE = {"NAME$_CREDIT_CARD"}


def to_csv(path, cur):
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)
    return cols, rows


def main():
    out = EXPORT_DIR / f"discovery_{datetime.now():%Y%m%d_%H%M}"
    out.mkdir(parents=True, exist_ok=True)

    with oracle_connect() as ora, ora.cursor() as cur:
        like_sql = " OR ".join(f"t.table_name LIKE :p{i}" for i in range(len(PATTERNS)))
        binds = {f"p{i}": p for i, p in enumerate(PATTERNS)}
        binds["owner"] = ORACLE_SCHEMA
        core_list = ",".join(f"'{t}'" for t in CORE_TABLES)  # constants, not user input
        cur.execute(
            f"""
            SELECT t.table_name, t.num_rows, t.last_analyzed,
                   ROUND(NVL(s.bytes, 0) / 1024 / 1024) AS size_mb,
                   CASE WHEN t.table_name IN ({core_list}) THEN 'Y' ELSE 'N' END AS core_yn
            FROM dba_tables t
            LEFT JOIN (SELECT segment_name, SUM(bytes) bytes FROM dba_segments
                       WHERE owner = :owner GROUP BY segment_name) s
                   ON s.segment_name = t.table_name
            WHERE t.owner = :owner
              AND (t.table_name IN ({core_list}) OR {like_sql})
            ORDER BY core_yn DESC, t.num_rows DESC NULLS LAST
            """,
            binds,
        )
        _, tables = to_csv(out / "01_candidate_tables.csv", cur)

        found = {r[0] for r in tables}
        # Profile columns/keys for core tables plus any pattern match that holds data.
        profile = sorted(
            {r[0] for r in tables if (r[4] == "Y" or (r[1] or 0) > 0) and r[0] not in EXCLUDE}
        )
        if not profile:
            print("No candidate tables found - check the account can read DBA_TABLES.")
            return

        # Oracle IN lists are limited to 1000 items; chunk to be safe.
        def chunks(seq, n=900):
            for i in range(0, len(seq), n):
                yield seq[i:i + n]

        col_rows, con_rows, idx_rows = [], [], []
        col_hdr = con_hdr = idx_hdr = None
        for part in chunks(profile):
            b = {f"t{i}": t for i, t in enumerate(part)}
            inlist = ",".join(f":t{i}" for i in range(len(part)))
            b["owner"] = ORACLE_SCHEMA
            cur.execute(
                f"""SELECT table_name, column_id, column_name, data_type, data_length,
                           data_precision, data_scale, nullable
                    FROM dba_tab_columns WHERE owner = :owner AND table_name IN ({inlist})
                    ORDER BY table_name, column_id""", b)
            col_hdr = [d[0] for d in cur.description]
            col_rows += cur.fetchall()
            cur.execute(
                f"""SELECT c.table_name, c.constraint_name, c.constraint_type, cc.column_name, cc.position,
                           r.table_name AS ref_table, rc.column_name AS ref_column
                    FROM dba_constraints c
                    JOIN dba_cons_columns cc ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name
                    LEFT JOIN dba_constraints r ON r.owner = c.r_owner AND r.constraint_name = c.r_constraint_name
                    LEFT JOIN dba_cons_columns rc ON rc.owner = r.owner AND rc.constraint_name = r.constraint_name
                                                 AND rc.position = cc.position
                    WHERE c.owner = :owner AND c.constraint_type IN ('P','U','R') AND c.table_name IN ({inlist})
                    ORDER BY c.table_name, c.constraint_type, c.constraint_name, cc.position""", b)
            con_hdr = [d[0] for d in cur.description]
            con_rows += cur.fetchall()
            cur.execute(
                f"""SELECT table_name, index_name, column_name, column_position
                    FROM dba_ind_columns WHERE table_owner = :owner AND table_name IN ({inlist})
                    ORDER BY table_name, index_name, column_position""", b)
            idx_hdr = [d[0] for d in cur.description]
            idx_rows += cur.fetchall()

        for name, hdr, rows in [("02_columns.csv", col_hdr, col_rows),
                                ("03_keys.csv", con_hdr, con_rows),
                                ("04_indexes.csv", idx_hdr, idx_rows)]:
            with open(out / name, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(hdr)
                w.writerows(rows)

    # ---- Short summary (this is what to share) ----
    print(f"\nDiscovery files written to: {out}\n")
    print("CORE TABLES (rows from optimizer stats; last analyzed):")
    for t in CORE_TABLES:
        row = next((r for r in tables if r[0] == t), None)
        if row:
            analyzed = row[2].strftime("%Y-%m-%d") if row[2] else "never"
            print(f"  {t:<32} {row[1] if row[1] is not None else '?':>12} rows  {row[3]:>7} MB  {analyzed}")
        else:
            print(f"  {t:<32} {'not found':>12}")
    others = [r for r in tables if r[4] == "N" and (r[1] or 0) > 0][:25]
    print("\nOTHER PATTERN MATCHES WITH DATA (top 25 by rows):")
    for r in others:
        print(f"  {r[0]:<40} {r[1]:>12} rows")
    print(f"\nProfiled {len(profile)} tables: {len(col_rows)} columns, {len(con_rows)} key columns, "
          f"{len(idx_rows)} index columns.")
    print("Missing core tables are normal - OPERA versions differ. Share this summary, not the CSVs' contents.")


if __name__ == "__main__":
    main()
