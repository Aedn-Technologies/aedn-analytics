"""Run one Aedn Analytics script with the fake OPERA in place of Oracle (fresh-install test only).
    python tests/run_with_fake.py extract_stat_daily.py --from 2024-01-01
"""
import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "..", "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)
import fakeora  # noqa: E402
import common  # noqa: E402

common.oracle_connect = fakeora.connect
script, *args = sys.argv[1:]
sys.argv = [script, *args]
os.chdir(SCRIPTS)
runpy.run_path(os.path.join(SCRIPTS, script), run_name="__main__")
