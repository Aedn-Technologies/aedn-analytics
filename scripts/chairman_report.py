"""Old name kept so existing scheduled tasks keep working. Use executive_report.py."""
import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).with_name("executive_report.py")), run_name="__main__")
