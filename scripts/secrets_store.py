"""Aedn Analytics - passwords and keys, never in plain text files.

Windows: config\\secrets.dat, encrypted with Windows DPAPI in machine scope, in a config folder that only
Administrators and SYSTEM can open (Setup sets the folder permissions). Machine scope is used - not Windows
Credential Manager - because Credential Manager is per user: the scheduled loads, backup and Metabase run as
SYSTEM and would not see passwords saved by the administrator who ran the setup wizard.
Linux: config/secrets.json readable only by the service account (mode 600).
Names stored: PG_PASSWORD, REPORTS_DB_PASSWORD, ORACLE_PASSWORD, MB_API_KEY, MB_ADMIN_PASSWORD, SMTP_PASSWORD,
PG_SUPERUSER_PASSWORD (only during setup).

common.py asks this module first and falls back to config/.env, so an install upgraded from 8.x keeps working
until the upgrade moves the values (move_from_env) and blanks them in .env.
"""
import base64
import json
import os
import stat
import sys
from pathlib import Path

BASE_DIR = Path(os.getenv("OPERA_BASE", r"C:\OperaAnalytics"))
WIN = sys.platform.startswith("win")
FILE = BASE_DIR / "config" / ("secrets.dat" if WIN else "secrets.json")
NAMES = ("PG_PASSWORD", "REPORTS_DB_PASSWORD", "ORACLE_PASSWORD", "MB_API_KEY", "MB_ADMIN_PASSWORD",
         "SMTP_PASSWORD", "PG_SUPERUSER_PASSWORD", "METABASE_APP_DB_PASSWORD")
_ENTROPY = b"OPERA Analytics v9"   # NEVER change: existing secrets.dat files are encrypted with it


def _dpapi(data, protect):
    """Windows DPAPI, machine scope (CRYPTPROTECT_LOCAL_MACHINE), through ctypes - no extra package."""
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(b):
        buf = ctypes.create_string_buffer(b, len(b))
        return BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf
    src, _k1 = blob(data)
    ent, _k2 = blob(_ENTROPY)
    out = BLOB()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    flags = 0x4 | 0x1   # LOCAL_MACHINE | UI_FORBIDDEN
    ok = fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, flags, ctypes.byref(out)) if protect else \
        fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out))
    if not ok:
        raise OSError(f"DPAPI {'encrypt' if protect else 'decrypt'} failed ({ctypes.GetLastError()})")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _file_read():
    try:
        raw = FILE.read_bytes()
    except OSError:
        return {}
    try:
        text = _dpapi(base64.b64decode(raw), False).decode() if WIN else raw.decode("utf-8")
        return json.loads(text)
    except (OSError, ValueError) as e:
        raise SystemExit(f"Cannot read the password store {FILE}: {e} - run the setup wizard as administrator")


def _file_write(d):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    text = json.dumps(d).encode()
    tmp.write_bytes(base64.b64encode(_dpapi(text, True)) if WIN else text)
    if not WIN:
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    tmp.replace(FILE)


def get(name):
    return _file_read().get(name)


def set(name, value):  # noqa: A001
    if name not in NAMES:
        raise KeyError(f"{name} is not a known secret")
    d = _file_read()
    d[name] = value
    _file_write(d)
    return where()


def delete(name):
    d = _file_read()
    if d.pop(name, None) is not None:
        _file_write(d)


def where():
    return (f"{FILE} (encrypted by Windows, Administrators and SYSTEM only)" if WIN
            else f"{FILE} (readable by the service account only)")


def move_from_env(env_file):
    """Upgrade from copy passwords from .env into the store, then blank them in .env. Returns names moved."""
    p = Path(env_file)
    if not p.exists():
        return []
    moved, out = [], []
    for line in p.read_text(encoding="utf-8").splitlines():
        key, sep, val = line.partition("=")
        k = key.strip()
        if sep and k in NAMES and val.strip():
            set(k, val.strip().strip('"').strip("'"))
            moved.append(k)
            out.append(f"{k}=   # moved to {where()}")
        else:
            out.append(line)
    if moved:
        p.write_text("\n".join(out) + "\n", encoding="utf-8")
    return moved


if __name__ == "__main__":   # Setup.exe on an upgrade: python secrets_store.py --move-from-env
    import sys
    if "--move-from-env" in sys.argv:
        env = Path(os.getenv("OPERA_ENV", Path(os.getenv("OPERA_BASE", r"C:\OperaAnalytics")) / "config" / ".env"))
        names = move_from_env(env)
        print(f"Moved to {where()}: {', '.join(names) or 'nothing (already moved)'}")
    else:
        print(f"Password store: {where()}. Names: {', '.join(n for n in NAMES if get(n))}")
