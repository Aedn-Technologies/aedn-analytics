"""Shared helpers for the Aedn Analytics scripts.

Reads connection settings from C:\\OperaAnalytics\\config\\.env (override with the
OPERA_ENV environment variable). Never prints passwords.
"""
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

import oracledb
import psycopg
from dotenv import load_dotenv

BASE_DIR = Path(os.getenv("OPERA_BASE", r"C:\OperaAnalytics"))
ENV_FILE = Path(os.getenv("OPERA_ENV", BASE_DIR / "config" / ".env"))
LOG_DIR = BASE_DIR / "logs"
EXPORT_DIR = BASE_DIR / "exports"

ORACLE_SCHEMA = "OPERA"

load_dotenv(ENV_FILE)


def setting(name):
    """v9: passwords and keys from the secure store first (secrets_store), everything else from .env."""
    try:
        import secrets_store
        if name in secrets_store.NAMES:
            v = secrets_store.get(name)
            if v:
                return v
    except Exception:  # noqa: BLE001 - store unavailable: fall back to .env
        pass
    return os.getenv(name)


def _require(*names):
    vals = [setting(n) for n in names]
    missing = [n for n, v in zip(names, vals) if not v]
    if missing:
        sys.exit(f"Missing settings in {ENV_FILE} or the password store: {', '.join(missing)}")
    return vals


def get_logger(name: str) -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = logging.FileHandler(LOG_DIR / f"{name}_{datetime.now():%Y%m%d}.log", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger


def oracle_connect():
    """Read-only connection to OPERA (python-oracledb Thin mode, no Oracle Client needed)."""
    host, port, service, user, pwd = _require(
        "ORACLE_HOST", "ORACLE_PORT", "ORACLE_SERVICE", "ORACLE_USER", "ORACLE_PASSWORD"
    )
    # Read-only is enforced by the account's grants (SELECT only); these scripts never write to Oracle.
    _thick_if_needed()
    return oracledb.connect(user=user, password=pwd, dsn=f"{host}:{int(port)}/{service}")


_THICK = None


def _thick_if_needed():
    """v9: Oracle 11.2 sites need Thick mode with Oracle Instant Client (ORACLE_CLIENT_DIR in .env, set by the
    setup wizard; default: the Prerequisites copy). 12.1 and later stay in Thin mode (no Oracle software)."""
    global _THICK
    if _THICK is not None:
        return
    d = os.getenv("ORACLE_CLIENT_DIR")
    if d and Path(d).exists():
        oracledb.init_oracle_client(lib_dir=d)
        _THICK = True
    else:
        _THICK = False


def pg_connect(autocommit: bool = False):
    host, port, db, user, pwd = _require("PG_HOST", "PG_PORT", "PG_DATABASE", "PG_USER", "PG_PASSWORD")
    return psycopg.connect(
        host=host, port=int(port), dbname=db, user=user, password=pwd, autocommit=autocommit
    )


def ensure_audit_table(pg):
    """Extraction history table, owned by opera_etl."""
    with pg.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS audit.etl_runs (
                run_id        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                job_name      TEXT NOT NULL,
                started_at    TIMESTAMP NOT NULL DEFAULT now(),
                finished_at   TIMESTAMP,
                status        TEXT NOT NULL DEFAULT 'running',
                window_from   DATE,
                window_to     DATE,
                rows_loaded   BIGINT,
                message       TEXT
            )
            """
        )
    pg.commit()


def start_run(pg, job, d_from=None, d_to=None) -> int:
    with pg.cursor() as cur:
        cur.execute(
            "INSERT INTO audit.etl_runs (job_name, window_from, window_to) VALUES (%s, %s, %s) RETURNING run_id",
            (job, d_from, d_to),
        )
        run_id = cur.fetchone()[0]
    pg.commit()
    return run_id


def finish_run(pg, run_id, status, rows=None, message=None):
    with pg.cursor() as cur:
        cur.execute(
            "UPDATE audit.etl_runs SET finished_at = now(), status = %s, rows_loaded = %s, message = %s "
            "WHERE run_id = %s",
            (status, rows, (message or "")[:4000], run_id),
        )
    pg.commit()


def refresh_discrepancies(pg):
    """Recalculate the Discrepancies list (cheap). Never fails the caller."""
    try:
        with pg.cursor() as c:
            c.execute("SELECT to_regproc('reporting.refresh_discrepancies') IS NOT NULL")
            if c.fetchone()[0]:
                c.execute("SELECT reporting.refresh_discrepancies()")
        pg.commit()
    except Exception as e:  # noqa: BLE001
        pg.rollback()
        get_logger("discrepancies").warning("Discrepancy check skipped: %s", e)
