"""Live progress of a report or dashboard build, for the setup wizard's progress bar.

The wizard passes a file name in OPERA_BUILD_PROGRESS; build_reports.py and build_dashboard.py call step() as they
go. Without that variable (a build run by hand or by Apply update) nothing is written. A failure to write never stops
a build.
"""
import json
import os
import time

_FILE = os.getenv("OPERA_BUILD_PROGRESS", "")


def step(done, total, name, what="report"):
    """done: items finished so far; total: items in this build (0 when not known yet); name: the item being built."""
    if not _FILE:
        return
    try:
        tmp = _FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"done": int(done), "total": int(total or 0), "name": str(name)[:120], "what": what,
                       "at": time.time()}, f)
        os.replace(tmp, _FILE)
    except OSError:
        pass
