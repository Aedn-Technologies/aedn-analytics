"""Fake read-only OPERA (Oracle) for the fresh-install test: every table and column the scripts name exists, with no
rows. It also fails the way real Oracle / python-oracledb would on the mistakes that reached a server before:
  - Python left in the SQL text (x.cur(), {placeholders}, None)   -> ORA-00904 / ORA-00936
  - a :bind in the SQL with no value, or a value with no :bind      -> ORA-01008 / DPY-4008
  - any statement that is not a SELECT / WITH (OPERA is read-only)  -> ORA-01031
  - an Oracle reserved word used as a name (AS uid, ) level ...)    -> ORA-00923 / ORA-00903
"""
import datetime
import glob
import os
import re

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
NAMES = set()
for f in glob.glob(os.path.join(SCRIPTS, "*.py")):
    with open(f, encoding="utf-8") as fh:
        NAMES |= set(re.findall(r"\b[A-Z][A-Z0-9_$]{2,}\b", fh.read()))
NUM = ("_ID", "REVENUE", "ROOMS", "PERSONS", "NTS", "NIGHTS", "QUANTITY", "ADULTS", "CHILDREN", "AMOUNT", "TAX",
       "CRIBS", "BEDS", "STAYS", "RESERVATIONS", "OCCUPANCY", "_NO", "NUMBER", "SEQ", "PRICE", "RATE_AMOUNT", "TO_SELL",
       "SOLD", "RELEASED", "ROOM_COUNT", "FLOOR", "NET", "AMT", "CREDIT", "DEBIT", "BALANCE", "_COUNT")
LOG = []                         # every statement seen (the test reports how many)


class DatabaseError(Exception):
    pass


def typ(c):
    if "DATE" in c or c.endswith("_AT") or c.endswith("_TIME"):
        return ("DATE", None, None)
    if any(k in c for k in NUM):
        return ("NUMBER", 12, 2)
    return ("VARCHAR2", None, None)


def _strip_literals(sql):
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


# Oracle reserved words (V$RESERVED_WORDS where RESERVED = 'Y', plus pseudo-columns) that cannot be an unquoted alias.
# Found on a live server: "SELECT INSERT_USER AS uid" -> ORA-00923 (sqlglot accepts it, so the parse test missed it).
RESERVED = {"ACCESS", "ADD", "ALL", "ALTER", "AND", "ANY", "AS", "ASC", "AUDIT", "BETWEEN", "BY", "CHAR", "CHECK",
            "CLUSTER", "COLUMN", "COMMENT", "COMPRESS", "CONNECT", "CREATE", "CURRENT", "DATE", "DECIMAL", "DEFAULT",
            "DELETE", "DESC", "DISTINCT", "DROP", "ELSE", "EXCLUSIVE", "EXISTS", "FILE", "FLOAT", "FOR", "FROM", "GRANT",
            "GROUP", "HAVING", "IDENTIFIED", "IMMEDIATE", "IN", "INCREMENT", "INDEX", "INITIAL", "INSERT", "INTEGER",
            "INTERSECT", "INTO", "IS", "LEVEL", "LIKE", "LOCK", "LONG", "MAXEXTENTS", "MINUS", "MLSLABEL", "MODE",
            "MODIFY", "NOAUDIT", "NOCOMPRESS", "NOT", "NOWAIT", "NULL", "NUMBER", "OF", "OFFLINE", "ON", "ONLINE",
            "OPTION", "OR", "ORDER", "PCTFREE", "PRIOR", "PUBLIC", "RAW", "RENAME", "RESOURCE", "REVOKE", "ROW",
            "ROWID", "ROWNUM", "ROWS", "SELECT", "SESSION", "SET", "SHARE", "SIZE", "SMALLINT", "START", "SUCCESSFUL",
            "SYNONYM", "SYSDATE", "TABLE", "THEN", "TO", "TRIGGER", "UID", "UNION", "UNIQUE", "UPDATE", "USER",
            "VALIDATE", "VALUES", "VARCHAR", "VARCHAR2", "VIEW", "WHENEVER", "WHERE", "WITH"}


def check_reserved(body):
    """An unquoted reserved word right after AS, or as a subquery/table alias (') name', 'TABLE name ON')."""
    plain = re.sub(r'"[^"]*"', '""', body)
    for m in re.finditer(r"\bAS\s+([A-Za-z_][\w$#]*)", plain, re.I):
        w = m.group(1).upper()
        if w in RESERVED and not re.match(r"\s*\(", plain[m.end():]):     # CAST(x AS NUMBER(..)) / AS DATE is a type
            prev = plain[max(0, m.start() - 200):m.start()]
            if prev.count("(") - prev.count(")") > 0 and re.search(r"CAST\s*\([^()]*$", prev, re.I):
                continue
            if w in ("DATE", "NUMBER", "VARCHAR2", "VARCHAR", "CHAR", "INTEGER", "FLOAT", "DECIMAL", "RAW", "LONG",
                     "SMALLINT") and re.search(r"CAST\s*\(", prev, re.I):
                continue
            raise DatabaseError(f"ORA-00923: FROM keyword not found where expected (reserved word '{m.group(1)}' "
                                f"used as a name)")
    for m in re.finditer(r"\)\s+([A-Za-z_][\w$#]*)\s+(ON|JOIN|WHERE|GROUP|ORDER|LEFT|CROSS|,)\b", plain, re.I):
        if m.group(1).upper() in RESERVED:
            raise DatabaseError(f"ORA-00903: invalid table name (reserved word '{m.group(1)}' used as an alias)")


def check(sql, args, kwargs):
    body = _strip_literals(sql)
    check_reserved(body)
    head = body.strip().split(None, 1)[0].upper() if body.strip() else ""
    if head not in ("SELECT", "WITH", "BEGIN", "ALTER"):          # ALTER SESSION only
        raise DatabaseError(f"ORA-01031: insufficient privileges (read-only account ran {head})")
    if head == "ALTER" and "SESSION" not in body.upper().split()[:2]:
        raise DatabaseError("ORA-01031: insufficient privileges")
    m = re.search(r"\b[a-z_]\w*\.[a-z_]\w*\(\)|\{\w*\}|\bNone\b", body)
    if m:
        raise DatabaseError(f"ORA-00904: invalid identifier near '{m.group(0)}' (Python left in the SQL)")
    names = {n.upper() for n in re.findall(r"(?<![:\w]):([A-Za-z_]\w*)", body)}
    given = None
    if kwargs:
        given = {k.upper() for k in kwargs}
    elif args and isinstance(args[0], dict):
        given = {k.upper() for k in args[0]}
    elif args and isinstance(args[0], (list, tuple)):
        if len(args[0]) != len(names) and names:
            raise DatabaseError(f"ORA-01008: not all variables bound ({len(args[0])} values for {len(names)} binds)")
        return
    given = given or set()
    if names - given:
        raise DatabaseError(f"ORA-01008: not all variables bound: {', '.join(sorted(names - given))}")
    if given - names:
        raise DatabaseError(f"DPY-4008: no bind placeholder named: {', '.join(sorted(given - names))}")


class Cur:
    arraysize = 100
    rowcount = 0

    def __init__(s):
        s.rows, s.description = [], []

    def __enter__(s):
        return s

    def __exit__(s, *a):
        pass

    def execute(s, sql, *a, **k):
        check(sql, a, k)
        LOG.append(sql)
        q = " ".join(sql.split()).upper()
        s.rows, s.description = [], []
        if re.search(r"SELECT\s+COUNT\(", q):
            s.rows = [(1,)]
        elif ("ALL_TAB_COLUMNS" in q and re.match(r"SELECT\s+TABLE_NAME\s*,\s*COLUMN_NAME", q)):
            # Probe: (table, column, type) for each table asked for - every table has every column, so no report is
            # skipped as "missing" and every live report's SQL is checked (two reports were skipped before)
            binds = k or (a[0] if a and isinstance(a[0], dict) else {})
            tables = [v for kk, v in binds.items() if kk.lower() != "o" and isinstance(v, str)]
            s.rows = [(t, c, typ(c)[0]) for t in tables for c in sorted(NAMES)]
        elif "ALL_TAB_COLUMNS" in q or "ALL_TAB_COLS" in q or "USER_TAB_COLUMNS" in q:
            sel = q.split(" FROM ", 1)[0].replace("SELECT", "", 1)
            n = len([x for x in sel.split(",") if x.strip()])
            s.rows = [(c, *typ(c))[:n] for c in sorted(NAMES)]
        elif any(t in q for t in ("ALL_TABLES", "ALL_VIEWS", "ALL_OBJECTS", "USER_TAB_PRIVS", "ALL_SYNONYMS")):
            s.rows = [(c,) for c in sorted(NAMES)]
        elif "MAX(BUSINESS_DATE)" in q or "MAX(B.BUSINESS_DATE)" in q:
            s.rows = [(datetime.datetime.combine(datetime.date.today() - datetime.timedelta(days=1),
                                                 datetime.time()),)]

    def executemany(s, sql, *a, **k):
        LOG.append(sql)

    def fetchall(s):
        r, s.rows = s.rows, []
        return r

    def fetchone(s):
        return s.rows.pop(0) if s.rows else None

    def fetchmany(s, n=None):
        return s.fetchall()

    def __iter__(s):
        return iter(s.fetchall())

    def var(s, *a, **k):
        return None

    def setinputsizes(s, *a, **k):
        pass


class Conn:
    version = "19.0.0.0"

    def cursor(s):
        return Cur()

    def __enter__(s):
        return s

    def __exit__(s, *a):
        pass

    def close(s):
        pass

    def commit(s):
        pass

    def rollback(s):
        pass


def connect(*a, **k):
    return Conn()
