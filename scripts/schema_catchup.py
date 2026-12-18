"""Brings tables made by an older version up to date before a warehouse SQL file runs.

The SQL files create their tables with CREATE TABLE IF NOT EXISTS, which leaves an existing table as it is. A table
made by an older version (8.x made some by hand) can then lack a column the new SQL uses ("column note of relation
refresh_settings does not exist"). catch_up() reads every CREATE TABLE IF NOT EXISTS in the file and, for each table
that already exists, adds the columns it lacks: same type, same default, always nullable (a NOT NULL column cannot be
added to a table that has rows without a value). Nothing is dropped, renamed or changed; data is kept.

set_aside_old_overloads() handles functions: when a new version gives a function an extra optional parameter
(hotel.fy_label(d DATE, p_resort TEXT DEFAULT NULL)), an older version's fy_label(date) would stay beside it and every
call fy_label(some_date) fails with "function ... is not unique". The older one is renamed to <name>_old_v8 (never
dropped: views of the older version that use it keep working).
"""
import re

_CREATE = re.compile(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([\w.\"]+)\s*\(", re.I)
_SKIP = re.compile(r"^(PRIMARY\s+KEY|UNIQUE|CONSTRAINT|FOREIGN\s+KEY|CHECK|EXCLUDE|LIKE)\b", re.I)
_STOP = re.compile(r"\s+(NOT\s+NULL|NULL|DEFAULT|PRIMARY\s+KEY|REFERENCES|UNIQUE|CHECK|GENERATED|CONSTRAINT|COLLATE)\b", re.I)


def _strip_comments(sql):
    return re.sub(r"--[^\n]*", "", sql)


def _body(sql, start):
    """Text between the opening parenthesis at start-1 and its matching close."""
    depth, i = 1, start
    while i < len(sql) and depth:
        if sql[i] == "(":
            depth += 1
        elif sql[i] == ")":
            depth -= 1
        elif sql[i] == "'":                      # skip string literals
            i = sql.index("'", i + 1)
        i += 1
    return sql[start:i - 1]


def _split(body):
    parts, depth, cur, q = [], 0, "", False
    for ch in body:
        if ch == "'":
            q = not q
        if not q:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == "," and depth == 0:
                parts.append(cur.strip())
                cur = ""
                continue
        cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return parts


def _default(defn):
    m = re.search(r"\bDEFAULT\s+(.+)$", defn, re.I | re.S)
    if not m:
        return None
    expr = _STOP.split(" " + m.group(1))[0].strip()
    return expr or None


def columns(sql):
    """{table: [(column, type, default)]} for every CREATE TABLE IF NOT EXISTS in the SQL text."""
    sql = _strip_comments(sql)
    out = {}
    for m in _CREATE.finditer(sql):
        table = m.group(1).replace('"', "")
        cols = []
        for part in _split(_body(sql, m.end())):
            if not part or _SKIP.match(part):
                continue
            name, _, rest = part.partition(" ")
            rest = rest.strip()
            if not rest:
                continue
            typ = _STOP.split(" " + rest)[0].strip()
            if re.search(r"\bGENERATED\b", rest, re.I) or not typ:
                continue                              # identity/generated columns are not added afterwards
            cols.append((name.replace('"', ""), typ, _default(rest)))
        out[table] = cols
    return out


def catch_up(cur, sql):
    """Add the missing columns to tables that already exist. Returns ["schema.table.column", ...] added."""
    added = [f"function {r}" for r in set_aside_old_overloads(cur, sql)]
    for table, cols in columns(sql).items():
        schema, _, name = table.rpartition(".")
        # cur: a psycopg 3 cursor or connection - execute() returns a cursor either way
        if cur.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is None:
            continue
        have = {r[0] for r in cur.execute("SELECT column_name FROM information_schema.columns "
                                          "WHERE table_schema = %s AND table_name = %s", (schema or "public", name))}
        for col, typ, default in cols:
            if col in have:
                continue
            ddl = f'ALTER TABLE {table} ADD COLUMN IF NOT EXISTS "{col}" {typ}' + (f" DEFAULT {default}" if default else "")
            cur.execute(ddl)
            added.append(f"{table}.{col}")
    return added


_FUNC = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+([\w.\"]+)\s*\(", re.I)
_ARGMODE = re.compile(r"^(IN|OUT|INOUT|VARIADIC)\s+", re.I)


def functions(sql):
    """[(name, [(type_text, has_default)])] for every CREATE FUNCTION in the SQL text."""
    sql = _strip_comments(sql)
    out = []
    for m in _FUNC.finditer(sql):
        params = []
        for part in _split(_body(sql, m.end())):
            part = _ARGMODE.sub("", part.strip())
            if not part:
                continue
            has_default = bool(re.search(r"\bDEFAULT\b|\s=\s", part, re.I))
            decl = re.split(r"\bDEFAULT\b|\s=\s", part, maxsplit=1, flags=re.I)[0].strip()
            words = decl.split(None, 1)
            # "name type" or just "type"; a single word is a type
            typ = words[1] if len(words) == 2 and not words[0].upper() in ("DOUBLE", "CHARACTER", "TIMESTAMP",
                                                                             "TIME", "BIT") else decl
            params.append((typ.strip(), has_default))
        out.append((m.group(1).replace('"', ""), params))
    return out


def set_aside_old_overloads(cur, sql):
    """Rename an older overload that a call to the new function could also match. Returns the renamed ones."""
    renamed = []
    for name, params in functions(sql):
        if not any(d for _t, d in params):
            continue                                  # no optional parameter: no ambiguity possible
        schema, _, fname = name.rpartition(".")
        schema = schema or "public"
        try:
            new_oids = [cur.execute("SELECT %s::regtype::oid", (t,)).fetchone()[0] for t, _d in params]
        except Exception:  # noqa: BLE001 - a type this check cannot read: leave the function alone
            continue
        required = sum(1 for _t, d in params if not d)
        rows = cur.execute(
            "SELECT p.oid, p.proargtypes::oid[], p.oid::regprocedure::text FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = %s AND p.proname = %s",
            (schema, fname)).fetchall()
        for oid, argtypes, sig in rows:
            argtypes = list(argtypes or [])
            if argtypes == new_oids:
                continue                              # this is the function the file replaces
            k = len(argtypes)
            if required <= k < len(new_oids) and argtypes == new_oids[:k]:
                new_name = f"{fname}_old_v8"
                n = 2
                while cur.execute("SELECT 1 FROM pg_proc p JOIN pg_namespace s ON s.oid = p.pronamespace "
                                  "WHERE s.nspname = %s AND p.proname = %s AND p.proargtypes::oid[] = %s::oid[]",
                                  (schema, new_name, argtypes)).fetchone():
                    new_name, n = f"{fname}_old_v8_{n}", n + 1
                cur.execute(f'ALTER FUNCTION {sig} RENAME TO "{new_name}"')
                renamed.append(f"{sig} -> {schema}.{new_name}")
    return renamed


# Hands every object in the current database to one account (written for metabase_app; replace that name for another
# account). Used by setup step 4 for Metabase's database and the warehouse, and by Apply update for the warehouse.
OWNER_FIX = """
DO $$
DECLARE r record; n int := 0;
BEGIN
  IF (SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()) <> 'metabase_app' THEN
    EXECUTE 'ALTER DATABASE ' || quote_ident(current_database()) || ' OWNER TO metabase_app'; n := n + 1;
  END IF;
  FOR r IN SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema'
                                              AND pg_get_userbyid(nspowner) <> 'metabase_app' LOOP
    EXECUTE format('ALTER SCHEMA %I OWNER TO metabase_app', r.nspname); n := n + 1;
  END LOOP;
  FOR r IN SELECT c.relkind, n2.nspname, c.relname FROM pg_class c JOIN pg_namespace n2 ON n2.oid = c.relnamespace
           WHERE n2.nspname NOT LIKE 'pg\\_%' AND n2.nspname <> 'information_schema' AND c.relkind IN ('r','v','m','S','p')
             AND pg_get_userbyid(c.relowner) <> 'metabase_app'
             AND NOT (c.relkind = 'S' AND EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype IN ('a','i')))
             AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e') LOOP
    EXECUTE format(CASE r.relkind WHEN 'S' THEN 'ALTER SEQUENCE %I.%I OWNER TO metabase_app'
                                  WHEN 'v' THEN 'ALTER VIEW %I.%I OWNER TO metabase_app'
                                  WHEN 'm' THEN 'ALTER MATERIALIZED VIEW %I.%I OWNER TO metabase_app'
                                  ELSE 'ALTER TABLE %I.%I OWNER TO metabase_app' END, r.nspname, r.relname);
    n := n + 1;
  END LOOP;
  FOR r IN SELECT p.oid::regprocedure AS sig, p.prokind FROM pg_proc p JOIN pg_namespace n2 ON n2.oid = p.pronamespace
           WHERE n2.nspname NOT LIKE 'pg\\_%' AND n2.nspname <> 'information_schema' AND p.prokind IN ('f','p')
             AND pg_get_userbyid(p.proowner) <> 'metabase_app'
             AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e') LOOP
    EXECUTE format(CASE r.prokind WHEN 'p' THEN 'ALTER PROCEDURE %s OWNER TO metabase_app'
                                  ELSE 'ALTER FUNCTION %s OWNER TO metabase_app' END, r.sig);
    n := n + 1;
  END LOOP;
  PERFORM set_config('aedn.mb_owner_fixed', n::text, false);
END $$;
"""


def owner_fix(cur, role):
    """Objects made by an older version under another account now belong to role; returns how many were changed."""
    cur.execute("SET lock_timeout = '60s'")
    cur.execute(OWNER_FIX.replace("metabase_app", role))
    return int(cur.execute("SELECT current_setting('aedn.mb_owner_fixed')").fetchone()[0])
