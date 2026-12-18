"""Brings tables made by an older version up to date before a warehouse SQL file runs.

The SQL files create their tables with CREATE TABLE IF NOT EXISTS, which leaves an existing table as it is. A table
made by an older version (8.x made some by hand) can then lack a column the new SQL uses ("column note of relation
refresh_settings does not exist"). catch_up() reads every CREATE TABLE IF NOT EXISTS in the file and, for each table
that already exists, adds the columns it lacks: same type, same default, always nullable (a NOT NULL column cannot be
added to a table that has rows without a value). Nothing is dropped, renamed or changed; data is kept.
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
    added = []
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
