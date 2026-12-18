"""Aedn Analytics - start Metabase with its settings, the password read from the encrypted store.

start-metabase.bat (written by the setup wizard) calls this; the scheduled task "OPERA Analytics Metabase"
(metabase_service.ps1) runs the bat as SYSTEM. No password is written in the bat file.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common   # noqa: E402

MB_DIR = Path(os.getenv("METABASE_DIR", r"C:\Metabase" if os.name == "nt" else "/opt/metabase"))


def java_candidates():
    """64-bit Java first: the Temurin 21 installed by Setup, then JAVA_HOME, then PATH (may be an old 32-bit Java)."""
    out = []
    if os.name == "nt":
        for base in (r"C:\Program Files\Eclipse Adoptium", r"C:\Program Files\Java", r"C:\Program Files\Microsoft"):
            out += sorted(Path(base).glob("*/bin/java.exe"), reverse=True) if Path(base).exists() else []
    if os.getenv("JAVA_HOME"):
        out.append(Path(os.environ["JAVA_HOME"]) / "bin" / ("java.exe" if os.name == "nt" else "java"))
    w = shutil.which("java")
    if w:
        out.append(Path(w))
    return [p for p in dict.fromkeys(out) if p.exists()]


def java_info(java):
    """(major version, is 64-bit) from java -version."""
    try:
        r = subprocess.run([str(java), "-version"], capture_output=True, text=True, timeout=30)
        text = r.stderr + r.stdout
    except Exception:  # noqa: BLE001
        return 0, False
    import re
    m = re.search(r'version "(\d+)(?:\.(\d+))?', text)
    major = int(m.group(1)) if m else 0
    if major == 1 and m and m.group(2):
        major = int(m.group(2))          # "1.8" = Java 8
    return major, "64-Bit" in text


def pick_java():
    for j in java_candidates():
        major, x64 = java_info(j)
        if major >= 21 and x64:          # current Metabase needs Java 21, 64-bit for a 3 GB memory limit
            return j
    raise SystemExit("No 64-bit Java 21 found - run Setup again (component Java 21) or install Eclipse Temurin 21 "
                     "JRE x64 from https://adoptium.net/temurin/releases/?version=21")


def heap():
    """Metabase memory: METABASE_MEMORY if set, else a quarter of the server's memory, between 1 and 3 GB."""
    if os.getenv("METABASE_MEMORY"):
        return os.environ["METABASE_MEMORY"]
    try:
        if os.name == "nt":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("l", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong),
                            ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ae", ctypes.c_ulonglong)]
            m = MS()
            m.l = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            gb = m.total / 2 ** 30
        else:
            gb = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30
    except Exception:  # noqa: BLE001
        gb = 8
    return f"{max(1, min(3, int(gb / 4)))}g"


# Java takes its language and country from Windows. With the server set to Jamaica (en-JM) Oracle's JDBC driver
# sends a territory Oracle does not know and OPERA refuses the login: "ORA-12705: Cannot access NLS data files or
# invalid environment specified". Fixed English / US settings for Metabase only (dates and numbers in Metabase are
# formatted by Metabase itself, not by this). timezoneAsRegion=false avoids the related ORA-01882.
JAVA_OPTS = ["-Duser.language=en", "-Duser.country=US", "-Doracle.jdbc.timezoneAsRegion=false"]


def mb_env():
    """Metabase's settings: its own PostgreSQL database (password from the encrypted store), port, plugins."""
    return dict(os.environ,
                MB_DB_TYPE="postgres", MB_DB_DBNAME="metabase_app_db", MB_DB_USER="metabase_app",
                MB_DB_HOST=os.getenv("PG_HOST", "localhost"), MB_DB_PORT=os.getenv("PG_PORT", "5432"),
                MB_DB_PASS=common.setting("METABASE_APP_DB_PASSWORD") or "",
                MB_JETTY_HOST=os.getenv("MB_JETTY_HOST", "0.0.0.0"),   # the HTTPS stage sets 127.0.0.1
                MB_JETTY_PORT=os.getenv("MB_JETTY_PORT", "3000"),
                MB_PLUGINS_DIR=str(MB_DIR / "plugins"),
                MB_ANON_TRACKING_ENABLED="false", MB_CHECK_FOR_UPDATES="false")


def reset_token(email):
    """Metabase's own password-reset command against the same database: returns the reset token (or raises)."""
    r = subprocess.run([str(pick_java()), *JAVA_OPTS, "-jar", str(MB_DIR / "metabase.jar"), "reset-password", email],
                       cwd=MB_DIR, env=mb_env(), capture_output=True, text=True, timeout=240)
    import re
    m = re.search(r"OK \[\[\[(.+?)\]\]\]", r.stdout + r.stderr)
    if not m:
        raise RuntimeError(((r.stdout + r.stderr).strip().splitlines() or ["no output"])[-1][:300])
    return m.group(1)


def main():
    env = mb_env()
    java = pick_java()
    mem = heap()
    with open(MB_DIR / "metabase.log", "a", encoding="utf-8") as log:
        log.write(f"\n--- starting Metabase with {java} (memory {mem}, {' '.join(JAVA_OPTS)}) ---\n")
        log.flush()
        sys.exit(subprocess.call([java, f"-Xmx{mem}", *JAVA_OPTS, "-jar", str(MB_DIR / "metabase.jar")], cwd=MB_DIR, env=env,
                                 stdout=log, stderr=subprocess.STDOUT))


if __name__ == "__main__":
    try:
        main()
    except BaseException as e:  # noqa: BLE001 - always leave the reason in the log (the task has no window)
        import traceback
        stamp = f"{__import__('datetime').datetime.now():%Y-%m-%d %H:%M:%S}"
        if isinstance(e, SystemExit) and e.code in (0, 143, None, -15):
            text = f"{stamp} Metabase stopped (exit {e.code})\n"           # a normal stop or restart, not an error
        else:
            text = f"{stamp} Metabase not started: {e if isinstance(e, SystemExit) else traceback.format_exc()}\n"
        for target in (MB_DIR / "launcher.log", Path(__file__).resolve().parent.parent / "logs" / "metabase_launcher.log"):
            try:                                   # launcher.log may be held open by the service wrapper
                target.parent.mkdir(parents=True, exist_ok=True)
                with open(target, "a", encoding="utf-8") as f:
                    f.write(text)
                break
            except OSError:
                continue
        raise
