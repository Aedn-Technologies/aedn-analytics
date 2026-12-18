"""Step 1 check: can Python log in to PostgreSQL as opera_etl and write to the warehouse schemas?"""
from common import pg_connect

EXPECTED = ["administration", "audit", "hotel", "reporting", "staging"]

with pg_connect() as pg, pg.cursor() as cur:
    cur.execute("SELECT current_database(), current_user, version()")
    db, user, ver = cur.fetchone()
    print(f"Connected: database={db} user={user}\n{ver.split(',')[0]}")

    cur.execute("SELECT schema_name FROM information_schema.schemata WHERE schema_name = ANY(%s) ORDER BY 1",
                (EXPECTED,))
    found = [r[0] for r in cur.fetchall()]
    print("Schemas found:", ", ".join(found))
    missing = sorted(set(EXPECTED) - set(found))
    if missing:
        print("MISSING SCHEMAS:", ", ".join(missing))

    cur.execute("SELECT setting_name, setting_value FROM administration.refresh_settings ORDER BY 1")
    print("Refresh settings:", dict(cur.fetchall()))

    for schema in ["staging", "hotel", "reporting", "audit"]:
        cur.execute(f"CREATE TABLE {schema}._write_test (x int)")
        cur.execute(f"DROP TABLE {schema}._write_test")
        print(f"Write test {schema}: OK")
    pg.rollback()

print("\nPOSTGRES CHECK PASSED" if not missing else "\nPOSTGRES CHECK INCOMPLETE")
