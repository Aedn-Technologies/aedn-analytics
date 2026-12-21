"""Aedn Analytics - Control Panel

One window with buttons for everything you would otherwise type in PowerShell:
refresh the data, print the Manager Flash or the Executive Report, catch up missed night
audits, review and clear discrepancies, see what ran, open the dashboard and the manual.

Start it from the desktop shortcut (create_shortcut.ps1), or:
    C:\\OperaAnalytics\\venv\\Scripts\\pythonw.exe C:\\OperaAnalytics\\scripts\\control_panel.pyw
Reads OPERA only through the read-only account; never writes to OPERA.
"""
import os
import queue
import re
import subprocess
import time
import sys
import threading
import tkinter as tk
import webbrowser
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk


def _ensure_admin():
    """v9: settings and passwords sit in a folder only administrators can open - restart elevated (Windows asks Yes / No).
    Without this the Control Panel closed silently when started from its icon."""
    if os.name != "nt":
        return
    import ctypes
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            return
    except Exception:  # noqa: BLE001
        return
    params = " ".join(f'"{a}"' for a in [str(Path(__file__).resolve()), *sys.argv[1:]])
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, str(Path(__file__).parent), 1)
    if rc <= 32:
        r = tk.Tk(); r.withdraw()
        messagebox.showerror("Aedn Analytics", "The Control Panel needs administrator rights.\n"
                             "Right-click its icon > Run as administrator.")
    sys.exit(0)


_ensure_admin()
try:
    import settings as APPSET  # v9: names from config/settings.json

    HERE = Path(__file__).resolve().parent
    sys.path.insert(0, str(HERE))
    from common import BASE_DIR, pg_connect, refresh_discrepancies  # noqa: E402
    from version import FOOTER, PALE  # noqa: E402
except BaseException as _e:  # noqa: BLE001 - never close silently: say what is wrong
    import traceback as _tb
    _r = tk.Tk(); _r.withdraw()
    messagebox.showerror("Aedn Analytics Control Panel", f"The Control Panel could not start:\n\n{_e}\n\n"
                         "If this mentions a setting or password, open the setup wizard (desktop icon) and run step 4.")
    try:
        (Path(__file__).resolve().parent.parent / "logs").mkdir(exist_ok=True)
        with open(Path(__file__).resolve().parent.parent / "logs" / "control_panel.log", "a", encoding="utf-8") as _f:
            _f.write(f"{datetime.now():%Y-%m-%d %H:%M} start-up failed:\n{_tb.format_exc()}\n")
    except Exception:  # noqa: BLE001
        pass
    sys.exit(1)

PY = Path(sys.executable)
if PY.name.lower() == "pythonw.exe" and PY.with_name("python.exe").exists():
    PY = PY.with_name("python.exe")          # console python, so we can show the output
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
NEW_CONSOLE = 0x00000010 if os.name == "nt" else 0
MB_URL = os.getenv("MB_URL", "http://localhost:3000").rstrip("/")
REPORTS = BASE_DIR / "reports"
MANUAL = BASE_DIR / "docs" / "manual.html"

NAVY, BG, CARD, INK, SOFT = "#1F3A5F", "#F4F6F9", "#FFFFFF", "#1E2630", "#5B6573"
RED, AMBER, GREEN = "#C0392B", "#D68910", "#2E7D32"


def open_path(p):
    p = Path(p)
    if not p.exists():
        messagebox.showinfo("Not found", f"{p}\ndoes not exist yet.")
        return
    if os.name == "nt":
        os.startfile(str(p))  # noqa: S606
    else:
        webbrowser.open(p.as_uri())


def latest(folder, pattern):
    files = sorted(Path(folder).glob(pattern), key=lambda f: f.stat().st_mtime, reverse=True)
    return files[0] if files else None


def ask_date(title, prompt, default):
    s = simpledialog.askstring(title, f"{prompt}\nFormat YYYY-MM-DD", initialvalue=default.isoformat())
    if s is None:
        return None
    try:
        return date.fromisoformat(s.strip())
    except ValueError:
        messagebox.showerror("Date", f"'{s}' is not a date like 2026-11-25")
        return None


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APPSET.product_name()} - {APPSET.org_name()}")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(1280, sw - 40)}x{min(940, sh - 80)}+10+5")   # fit the screen
        self.minsize(900, 560)
        if os.name == "nt" and sh < 1000:
            self.state("zoomed")          # small screens: open maximised so every button shows
        self.configure(bg=BG)
        self.q = queue.Queue()
        self.busy = False
        self.job_buttons = []
        self._style()
        self._header()
        tk.Label(self, text=FOOTER, bg=BG, fg=PALE, font=("Segoe UI", 8)).pack(side="bottom", anchor="e", padx=16, pady=(0, 4))
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=14, pady=(0, 10))
        self.home = ttk.Frame(nb, style="Bg.TFrame")
        self.disc = ttk.Frame(nb, style="Bg.TFrame")
        self.stat = ttk.Frame(nb, style="Bg.TFrame")
        nb.add(self.home, text="  Home  ")
        nb.add(self.disc, text="  Discrepancies  ")
        nb.add(self.stat, text="  What ran  ")
        self._home()
        self._discrepancies()
        self._status_tab()
        nb.bind("<<NotebookTabChanged>>", lambda e: self.refresh_all())
        self.after(150, self._drain)
        self.after(300, self.refresh_all)

    # ---------------------------------------------------------------- look
    def _style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure("Bg.TFrame", background=BG)
        s.configure("Card.TFrame", background=CARD, relief="flat")
        s.configure("TNotebook", background=BG, borderwidth=0)
        s.configure("TNotebook.Tab", font=("Segoe UI", 10, "bold"), padding=(10, 6))
        s.configure("H.TLabel", background=CARD, foreground=NAVY, font=("Segoe UI", 11, "bold"))
        s.configure("Soft.TLabel", background=CARD, foreground=SOFT, font=("Segoe UI", 9))
        s.configure("Bg.TLabel", background=BG, foreground=SOFT, font=("Segoe UI", 9))
        s.configure("Big.TButton", font=("Segoe UI", 9, "bold"), padding=(6, 3))
        s.configure("Treeview", font=("Segoe UI", 9), rowheight=24)
        s.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))

    def _header(self):
        h = tk.Frame(self, bg=NAVY)
        h.pack(fill="x")
        tk.Label(h, text=f"{APPSET.product_name()}  ·  {APPSET.org_name()}", bg=NAVY, fg="white",
                 font=("Segoe UI", 15, "bold")).pack(side="left", padx=16, pady=10)
        self.hdr_status = tk.Label(h, text="", bg=NAVY, fg="#D6E2F0", font=("Segoe UI", 9), justify="right")
        self.hdr_status.pack(side="right", padx=16)

    def _card(self, parent, title, subtitle):
        f = ttk.Frame(parent, style="Card.TFrame", padding=10)
        ttk.Label(f, text=title, style="H.TLabel").pack(anchor="w")
        ttk.Label(f, text=subtitle, style="Soft.TLabel", wraplength=330, justify="left").pack(anchor="w", pady=(0, 4))
        return f

    def _btn(self, parent, text, cmd, job=True):
        b = ttk.Button(parent, text=text, command=cmd, style="Big.TButton")
        b.pack(fill="x", pady=2)
        if job:
            self.job_buttons.append(b)
        return b

    # ---------------------------------------------------------------- home
    def _home(self):
        out = ttk.Frame(self.home, style="Bg.TFrame")
        out.pack(side="bottom", fill="both", pady=(6, 0))
        bar = ttk.Frame(out, style="Bg.TFrame")
        bar.pack(fill="x")
        self.job_label = ttk.Label(bar, text="Ready.", style="Bg.TLabel")
        self.job_label.pack(side="left")
        self.prog = ttk.Progressbar(bar, mode="indeterminate", length=160)
        self.prog.pack(side="right")
        self.out = tk.Text(out, height=7, bg="#0F1722", fg="#D7E0EA", insertbackground="white",
                           font=("Consolas", 9), relief="flat", padx=10, pady=8, wrap="word")
        self.out.pack(fill="both", expand=True, pady=(4, 0))
        self.out.tag_configure("err", foreground="#FF8A80")
        self.out.tag_configure("ok", foreground="#A5D6A7")
        self.out.insert("end", "Messages from each task appear here.\n")

        top = ttk.Frame(self.home, style="Bg.TFrame")
        top.pack(fill="both", expand=True, pady=(10, 6))
        for i in range(3):
            top.columnconfigure(i, weight=1, uniform="c")

        c1 = self._card(top, "Every day", "The data refreshes by itself every 15 minutes. Use these when you want "
                                          "something now.")
        c1.grid(row=0, column=0, rowspan=3, sticky="nsew", padx=(0, 8))
        self._btn(c1, "Open the dashboard", self.open_dashboard, job=False)
        self._btn(c1, "Open the Reports menu", self.open_reports, job=False)
        self._btn(c1, "Open the Print portal (staff printing)", lambda: webbrowser.open(
            f"http://localhost:{os.getenv('PORTAL_PORT', '8095')}"), job=False)
        self._btn(c1, "Print a report (any report, with charts)", self.print_report)
        self._btn(c1, "Print front desk lists (names, live)", self.print_lists)
        self._btn(c1, "Refresh now (bookings + forecast)", self.quick_refresh)
        self._btn(c1, "Manager Flash - load new files and print", self.flash_load)
        self._btn(c1, "Upload birthday file (OPERA Birthday report)", self.birthday_load)
        self._btn(c1, "Executive Report (PDF)", self.executive)
        self._btn(c1, "Open the reports folder", lambda: open_path(REPORTS), job=False)

        c2 = self._card(top, "When night audit went wrong", "Re-load figures after a late or re-run night audit, or "
                                                            "print a flash for an earlier date.")
        c2.grid(row=0, column=1, sticky="nsew", padx=4)
        self._btn(c2, "Catch up dates (reload from OPERA)", self.catch_up)
        self._btn(c2, "Print the Manager Flash for a date", self.flash_date)
        self._btn(c2, "Open the Manager Flash folder", lambda: open_path(REPORTS / "flash"), job=False)
        self._btn(c2, "Full daily load (everything)", self.full_load)

        c2b = self._card(top, "Room keys and clean-up", "Visionline keys copied from OPERA every refresh (no names).")
        c2b.grid(row=1, column=1, sticky="nsew", padx=4, pady=(8, 0))
        self._btn(c2b, "Copy room keys now", lambda: self.run("Copy room keys", ["extract_key_events.py"]))
        self._btn(c2b, "Check room key wording (no names)", lambda: self.run("Check room keys",
                                                                            ["extract_key_events.py", "--check"]))
        self._btn(c2b, "Clear old history and logs...", self.housekeeping)

        c2c = self._card(top, "Print portal", "Staff printing, group reconciliation and commission pages (port 8095).")
        c2c.grid(row=2, column=1, sticky="nsew", padx=4, pady=(8, 0))
        self._btn(c2c, "Start the Print portal", lambda: self.portal_task("Start"))
        self._btn(c2c, "Stop the Print portal", lambda: self.portal_task("Stop"))
        self._btn(c2c, "Restart the Print portal", lambda: self.portal_task("Restart"))
        self._btn(c2c, "Restart HTTPS (the https:// links)", lambda: self.run("Restart HTTPS", ["https_service.ps1", "Restart"]))

        c3 = self._card(top, "Setup and support", "Rebuild the dashboard after an update (asks for the Metabase login), collect information for "
                                                  "support, read the manual.")
        c3.grid(row=0, column=2, rowspan=3, sticky="nsew", padx=(8, 0))
        self._btn(c3, "Read the manual", self.open_manual, job=False)
        self._btn(c3, "Metabase: status, start, stop, restart", self.metabase_service, job=False)
        self._btn(c3, "Rebuild the dashboard", self.rebuild_dashboard)
        self._btn(c3, "Print the morning outlook now", lambda: self.run(
            "Morning outlook PDF", ["morning_pack.py"], on_done=lambda t: self._open_from(t, r"Saved (.+\.pdf)")))
        self._btn(c3, "Build the Reports menu", self.rebuild_reports)
        self._btn(c3, "Budget by region (enter and load)", self.budget_region)
        self._btn(c3, "Check monthly reports vs workbooks", lambda: self.run("Check monthly reports", ["check_monthly.py"]))
        self._btn(c3, "Apply update (pause refresh, rebuild all, resume)", self.apply_full_update)
        self._btn(c3, "Apply update - only what changed (faster)", self.apply_changed_update)
        self._btn(c3, "Rebuild figures only (warehouse SQL)", self.apply_updates)
        self._btn(c3, "Collect OPERA info for support", self.collect_info)
        self._btn(c3, "Collect OPERA info for new reports", self.collect_reports_info)
        self._btn(c3, "Check data for the newest reports", lambda: self.run(
            "Check data for the newest reports", ["collect_reports_info.py", "--only", "v8.9"],
            on_done=lambda t: self._open_from(t, r"Saved to (.+\.txt)")))
        self._btn(c3, "Check live flash vs OPERA report", self.check_flash)
        self._btn(c3, "Open the log folder", lambda: open_path(BASE_DIR / "logs"), job=False)


    def housekeeping(self):
        """Remove old room-key history and log files now (the same clean-up runs every day after the 06:00 load)."""
        keys = simpledialog.askinteger("Clear old history and logs", "Keep room key history for how many days?\n"
                                       "(Daily default: 395 = 13 months)", initialvalue=395, minvalue=1, maxvalue=3650)
        if not keys:
            return
        logs = simpledialog.askinteger("Clear old history and logs", "Keep log files for how many days?\n"
                                       "(Daily default: 90; minimum 7)", initialvalue=90, minvalue=7, maxvalue=3650)
        if not logs:
            return
        try:
            res = subprocess.run([str(PY), str(HERE / "housekeeping.py"), "--dry-run", "--key-days", str(keys),
                                  "--log-days", str(logs)], cwd=HERE, capture_output=True, text=True, timeout=120,
                                 creationflags=NO_WINDOW)
            preview = (res.stdout or res.stderr).strip().splitlines()[-1] if (res.stdout or res.stderr) else ""
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Clear old history and logs", str(e))
            return
        if messagebox.askyesno("Clear old history and logs", f"{preview}\n\nGo ahead? (The portal audit log is "
                                                              "never deleted, only archived by year.)"):
            self.run("Clear old history and logs", ["housekeeping.py", "--key-days", str(keys), "--log-days", str(logs)])

    def metabase_service(self):
        """Small window: Metabase status / start / stop / restart (needs the Control Panel run as Administrator)."""
        win = tk.Toplevel(self)
        win.title("Metabase")
        win.configure(bg=BG)
        win.resizable(False, False)
        frm = ttk.Frame(win, padding=16, style="Card.TFrame")
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="Metabase runs in the background (no window). Starting takes 1-3 minutes; while it is\n"
                            "stopped the dashboard, reports and Print portal log-in are unavailable.",
                  style="Soft.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 10))

        def go(action, ask=None):
            if ask and not messagebox.askyesno("Metabase", ask, parent=win):
                return
            win.destroy()
            self.run(f"Metabase - {action}", ["metabase_service.ps1", action])
            if action in ("start", "restart") and self.busy:
                self.metabase_progress(restart=action == "restart")

        for i, (label, action, ask) in enumerate([
                ("Status", "status", None), ("Start", "start", None),
                ("Restart", "restart", "Restart Metabase now? Everyone using it is cut off for 1-3 minutes."),
                ("Stop", "stop", "Stop Metabase? It stays stopped (also after a reboot) until you press Start.")]):
            ttk.Button(frm, text=label, command=lambda a=action, q=ask: go(a, q)).grid(row=1, column=i, padx=4)

    def metabase_progress(self, restart=False):
        """Live progress while Metabase starts: reads Metabase's own health check, which reports how far its start-up
        is (0-100%) while it loads. Shows the stage, the percentage and the time so far; closes itself when it is up."""
        import json
        import urllib.request
        win = tk.Toplevel(self)
        win.title("Metabase is starting")
        win.configure(bg=BG)
        win.resizable(False, False)
        frm = ttk.Frame(win, padding=16, style="Card.TFrame")
        frm.pack(fill="both", expand=True)
        stage = ttk.Label(frm, text="Stopping Metabase..." if restart else "Starting Java...", style="H.TLabel")
        stage.pack(anchor="w")
        bar = ttk.Progressbar(frm, mode="determinate", length=420, maximum=100)
        bar.pack(fill="x", pady=8)
        info = ttk.Label(frm, text="", style="Soft.TLabel")
        info.pack(anchor="w")
        ttk.Label(frm, text="You can close this window - Metabase keeps starting in the background.",
                  style="Soft.TLabel").pack(anchor="w", pady=(6, 0))
        t0, st = time.time(), {"down": not restart, "done": False}

        def health():
            try:
                with urllib.request.urlopen(MB_URL + "/api/health", timeout=1.5) as r:
                    return r.status, json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:       # 503 while loading, with {"status": "initializing", "progress": 0.4}
                try:
                    return e.code, json.loads(e.read() or b"{}")
                except ValueError:
                    return e.code, {}
            except Exception:  # noqa: BLE001 - not listening (stopped, or Java still starting)
                return None, {}

        def tick():
            if not win.winfo_exists() or st["done"]:
                return
            code, body = health()
            secs = int(time.time() - t0)
            if code is None:
                st["down"] = True
                pct, text = min(10, secs // 6), "Starting Java..." if secs > 5 or not restart else "Stopping Metabase..."
            elif code == 200 and body.get("status") == "ok" and st["down"]:
                pct, text, st["done"] = 100, "Metabase is up", True
            elif code == 200 and not st["down"]:
                pct, text = 2, "Stopping Metabase..."
            else:
                p = float(body.get("progress") or 0)
                pct, text = 10 + int(p * 88), f"Loading Metabase: {int(p * 100)}%"
            bar["value"] = pct
            stage.config(text=text)
            info.config(text=f"{secs // 60}:{secs % 60:02d} so far (usually 1-3 minutes)"
                             + ("  -  taking longer than usual: Control Panel > Metabase > Status shows the log"
                                if secs > 300 and not st["done"] else ""))
            if st["done"]:
                win.after(2500, win.destroy)
            elif secs < 900:
                win.after(2000, tick)

        win.after(500, tick)


    # ---------------------------------------------------------------- run jobs
    def run(self, title, *steps, on_done=None):
        """steps: lists like ["extract_otb.py", "--future-only"]; run one after another."""
        if self.busy:
            messagebox.showinfo("Busy", "Another task is still running - please wait for it to finish.")
            return
        self.busy = True
        for b in self.job_buttons:
            b.state(["disabled"])
        self.prog.start(12)
        self.job_title, self.job_stage, self.job_start = title, "", time.time()
        self.job_label.configure(text=f"Running: {title} ...")
        self.out.insert("end", f"\n=== {title}  ({datetime.now():%H:%M:%S}) ===\n")
        self.out.see("end")

        def worker():
            text, ok = [], True
            for step in steps:
                cmd = ([str(PY), str(HERE / step[0]), *step[1:]] if not step[0].endswith(".ps1") else
                       ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(HERE / step[0]), *step[1:]])
                self.q.put(("line", f"> {' '.join(step)}\n"))
                try:
                    p = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                         encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
                                         env=dict(os.environ, PYTHONUNBUFFERED="1"))   # show lines as they come
                    for line in p.stdout:
                        text.append(line)
                        self.q.put(("line", line))
                    p.wait()
                    if p.returncode != 0:
                        ok = False
                        self.q.put(("err", f"{step[0]} stopped with an error (code {p.returncode}).\n"))
                        break
                except Exception as e:  # noqa: BLE001
                    ok = False
                    self.q.put(("err", f"Could not start {step[0]}: {e}\n"))
                    break
            saved = self._save_output(title, ok, steps, "".join(text))
            if saved:
                self.q.put(("line", f"(Saved to {saved} - also listed on the What ran tab)\n"))
            self.q.put(("done", (title, ok, "".join(text), on_done)))

        threading.Thread(target=worker, daemon=True).start()

    def _save_output(self, title, ok, steps, text):
        """Every Control Panel task: its full output goes to logs\\control_panel_<when>_<task>.log (removed after
        log_keep_days by the clean-up) and a row on the What ran tab (audit.etl_runs, job 'Control Panel: ...')."""
        started = datetime.fromtimestamp(self.job_start) if getattr(self, "job_start", None) else datetime.now()
        slug = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")[:40]
        f = BASE_DIR / "logs" / f"control_panel_{started:%Y%m%d_%H%M%S}_{slug}.log"
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f"{title}\nStarted {started:%Y-%m-%d %H:%M:%S}, finished {datetime.now():%H:%M:%S}, "
                         f"{'OK' if ok else 'STOPPED WITH AN ERROR'}\nSteps: "
                         + " ; ".join(" ".join(st) for st in steps) + "\n\n" + text, encoding="utf-8")
        except OSError:
            f = None
        last = next((ln.strip() for ln in reversed(text.splitlines()) if ln.strip()), "")
        try:
            with pg_connect() as pg, pg.cursor() as c:
                c.execute("INSERT INTO audit.etl_runs (job_name, started_at, finished_at, status, message) "
                          "VALUES (%s, %s, now(), %s, %s)",
                          (f"Control Panel: {title}", started, "success" if ok else "failed",
                           (last[:300] + (f" | saved: {f}" if f else ""))))
                pg.commit()
        except Exception:  # noqa: BLE001 - the log file is enough if the warehouse is unreachable
            pass
        return f

    def _open_run(self, _e=None):
        sel = self.runs.selection()
        if sel:
            m = re.search(r"saved: (.+\.log)", str(self.runs.item(sel[0], "values")[-1]))
            if m and Path(m.group(1)).exists():
                open_path(Path(m.group(1)))

    def _drain(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "line":
                    m = re.match(r"\[(step[^\]]*)\]\s*(.*)", val.strip())
                    if m:      # "[step 2/5] Rebuilding ..." lines set the stage shown next to the timer
                        self.job_stage = f"{m.group(1)}: {m.group(2)}"
                    tag = "err" if re.search(r"ERROR|Traceback|failed", val) else None
                    self.out.insert("end", val, tag)
                    self.out.see("end")
                elif kind == "err":
                    self.out.insert("end", val, "err")
                elif kind == "done":
                    title, ok, text, cb = val
                    self.busy = False
                    for b in self.job_buttons:
                        b.state(["!disabled"])
                    self.prog.stop()
                    self.job_label.configure(text=f"{'Finished' if ok else 'Stopped with an error'}: {title}"
                                                  f"  ({datetime.now():%H:%M})")
                    self.out.insert("end", ("Done.\n" if ok else "See the message above.\n"), "ok" if ok else "err")
                    self.out.see("end")
                    if ok and cb:
                        cb(text)
                    self.refresh_all()
        except queue.Empty:
            pass
        if self.busy and getattr(self, "job_start", None):
            el = int(time.time() - self.job_start)
            self.job_label.configure(text=f"Running: {self.job_title}  {el // 60:02d}:{el % 60:02d}"
                                          + (f"  -  {self.job_stage}" if self.job_stage else ""))
        self.after(150, self._drain)

    # ---------------------------------------------------------------- actions
    def open_dashboard(self):
        url_file = BASE_DIR / "config" / "dashboard_url.txt"
        url = url_file.read_text().strip() if url_file.exists() else MB_URL
        webbrowser.open(url)

    def open_reports(self):
        url_file = BASE_DIR / "config" / "reports_url.txt"
        if url_file.exists():
            webbrowser.open(url_file.read_text().strip())
        else:
            messagebox.showinfo("Reports menu", "The Reports menu has not been built yet.\n"
                                                "Use 'Build the Reports menu' under Setup and support.")

    def print_report(self):
        """Pick any report from the Reports menu, set its filters, get a print-ready PDF."""
        try:
            res = subprocess.run([str(PY), str(HERE / "print_report.py"), "--list-reports"], cwd=HERE, capture_output=True,
                                 text=True, timeout=60, creationflags=0x08000000 if os.name == "nt" else 0)
            import json
            catalogue = [r for r in json.loads(res.stdout) if r["available"]]
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Print a report", f"Could not list the reports:\n{e}")
            return
        win = tk.Toplevel(self)
        win.title("Print a report")
        win.configure(bg=BG)
        win.transient(self)
        win.grab_set()
        frm = ttk.Frame(win, padding=14, style="Bg.TFrame")
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="Report", style="Bg.TLabel").grid(row=0, column=0, sticky="w")
        titles = [f"{r['title']}  ({r['group']})" for r in catalogue]
        pick = ttk.Combobox(frm, values=titles, state="readonly", width=58)
        pick.grid(row=1, column=0, columnspan=2, sticky="w")
        box = ttk.Frame(frm, style="Bg.TFrame")
        box.grid(row=2, column=0, columnspan=2, sticky="w", pady=(10, 0))
        entries = {}

        def show(_e=None):
            for w in box.winfo_children():
                w.destroy()
            entries.clear()
            r = catalogue[pick.current()]
            if not r["params"]:
                ttk.Label(box, text="No filters - prints what is current.", style="Bg.TLabel").grid(row=0, column=0, sticky="w")
            for i, prm in enumerate(r["params"]):
                hint = ("YYYY-MM-DD, empty = default" if prm["kind"] == "date" else
                        "LATAM, EUROPE or CARIBBEAN" if prm["slug"] == "country_group" else "optional, e.g. DIRC")
                ttk.Label(box, text=f"{prm['label']} ({hint})", style="Bg.TLabel").grid(row=i, column=0, sticky="w", pady=2)
                e = ttk.Entry(box, width=16)
                e.grid(row=i, column=1, sticky="w", padx=(8, 0))
                entries[prm["slug"]] = (e, prm["kind"])

        pick.bind("<<ComboboxSelected>>", show)
        pick.current(0)
        show()

        def go():
            r = catalogue[pick.current()]
            args = ["print_report.py", "--report", r["key"]]
            for slug, (e, kind) in entries.items():
                v = e.get().strip()
                if not v:
                    continue
                if kind == "date":
                    try:
                        date.fromisoformat(v)
                    except ValueError:
                        messagebox.showerror("Date", f"'{v}' is not a date like 2026-11-25", parent=win)
                        return
                args += [f"--{slug}", v]
            win.destroy()
            self.run(f"Print {r['title']}", args, on_done=lambda t: self._open_from(t, r"Saved (.+\.pdf)"))

        ttk.Button(frm, text="Print", style="Big.TButton", command=go).grid(row=3, column=0, sticky="w", pady=(12, 0))

    def print_lists(self):
        """Arrivals / in-house / departures with guest names, read live from OPERA and opened for printing."""
        win = tk.Toplevel(self)
        win.title("Print front desk lists")
        win.configure(bg=BG)
        win.transient(self)
        win.grab_set()
        choice = tk.StringVar(value="arrivals")
        frm = ttk.Frame(win, padding=14, style="Bg.TFrame")
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="Which list?", style="Bg.TLabel").grid(row=0, column=0, sticky="w")
        for i, (val, lab) in enumerate([("arrivals", "Arrivals"), ("inhouse", "Guests in house"),
                                        ("departures", "Departures"), ("all", "All three")], start=1):
            ttk.Radiobutton(frm, text=lab, value=val, variable=choice).grid(row=i, column=0, sticky="w")
        ttk.Label(frm, text="Date (YYYY-MM-DD, empty = today in OPERA)", style="Bg.TLabel").grid(
            row=5, column=0, sticky="w", pady=(10, 0))
        when = ttk.Entry(frm, width=14)
        when.grid(row=6, column=0, sticky="w")

        def go():
            d = when.get().strip()
            if d:
                try:
                    date.fromisoformat(d)
                except ValueError:
                    messagebox.showerror("Date", f"'{d}' is not a date like 2026-11-25", parent=win)
                    return
            args = ["print_lists.py", "--list", choice.get()] + (["--date", d] if d else [])
            win.destroy()
            self.run("Print front desk lists", args, on_done=lambda t: self._open_from(t, r"Saved (.+\.pdf)"))

        ttk.Button(frm, text="Print", style="Big.TButton", command=go).grid(row=7, column=0, sticky="w", pady=(12, 0))

    def open_manual(self):
        if MANUAL.exists():
            open_path(MANUAL)
        else:
            messagebox.showinfo("Manual", f"Copy docs\\manual.html from the pack to {MANUAL}")

    def quick_refresh(self):
        self.run("Refresh bookings and forecast", ["extract_otb.py", "--future-only"], ["extract_rooms.py"],
                 ["build_forecast.py", "--no-ddl", "--quiet", "--fast"])

    def full_load(self):
        if not messagebox.askyesno("Full daily load", "Reload the last 7 nights, all bookings, guest history and agent "
                                                      "names, then rebuild the forecast?\nTakes a few minutes."):
            return
        self.run("Full daily load", ["extract_stat_daily.py", "--days", "7"], ["extract_otb.py"],
                 ["extract_guest_history.py"], ["extract_accounts.py"], ["extract_rooms.py"],
                 ["build_forecast.py", "--no-ddl", "--quiet"])

    def catch_up(self):
        d1 = ask_date("Catch up dates", "First business date to reload from OPERA", date.today() - timedelta(days=7))
        if not d1:
            return
        d2 = ask_date("Catch up dates", "Last business date to reload", date.today() - timedelta(days=1))
        if not d2:
            return
        if d2 < d1:
            messagebox.showerror("Dates", "The last date is before the first date.")
            return
        self.run(f"Catch up {d1} to {d2}", ["extract_stat_daily.py", "--from", d1.isoformat(), "--to", d2.isoformat()],
                 ["build_forecast.py", "--no-ddl", "--quiet"])

    def birthday_load(self):
        """v9.1: OPERA's Birthday report (XML) -> profile number and day/month only (load_birthdays.py)."""
        from tkinter import filedialog
        inbox = BASE_DIR / "imports" / "birthdays"
        waiting = list(inbox.glob("*.xml")) if inbox.exists() else []
        if waiting and messagebox.askyesno("Birthdays", f"{len(waiting)} file(s) waiting in {inbox}.\n\nLoad them now?"):
            return self.run("Load birthday files", ["load_birthdays.py"])
        f = filedialog.askopenfilename(title="OPERA Birthday report (XML)", filetypes=[("XML", "*.xml"), ("All", "*.*")])
        if not f:
            return
        if not messagebox.askyesno("Birthdays", "Only the profile number and the day and month of birth are kept.\n\n"
                                               "The file holds guest names, so it is deleted after loading. Continue?"):
            return
        self.run("Load birthday file", ["load_birthdays.py", "--file", f])

    def flash_load(self):
        inbox = BASE_DIR / "imports" / "flash"
        waiting = list(inbox.glob("*.xml")) if inbox.exists() else []
        if not waiting:
            pdf = latest(REPORTS / "flash", "Manager_Flash_*.pdf")
            if pdf and messagebox.askyesno("Manager Flash", f"No new files in {inbox}.\n\nOpen the latest flash "
                                                            f"({pdf.name}) instead?"):
                open_path(pdf)
            elif not pdf:
                messagebox.showinfo("Manager Flash", f"No files waiting in\n{inbox}\n\nOPERA saves them there after "
                                                     "night audit. For a missed date, run the two reports in OPERA and "
                                                     "save the XML files into that folder.")
            return
        self.run("Manager Flash", ["load_flash_xml.py"], on_done=lambda t: self._open_from(t, r"Manager Flash written: (.+\.pdf)"))

    def flash_date(self):
        d = ask_date("Manager Flash", "Business date to print", date.today() - timedelta(days=1))
        if d:
            self.run(f"Manager Flash for {d}", ["flash_report.py", "--date", d.isoformat()],
                     on_done=lambda t: self._open_from(t, r"Manager Flash written: (.+\.pdf)"))

    def executive(self):
        m = simpledialog.askstring("Executive Report", "Month (YYYY-MM) for a month-end report,\n"
                                                        "or leave blank for the latest closed night:", initialvalue="")
        if m is None:
            return
        args = ["executive_report.py"] + (["--month", m.strip()] if m.strip() else [])
        self.run("Executive Report", args, on_done=lambda t: self._open_from(t, r"Report written: (.+\.pdf)"))

    def _open_from(self, text, pattern):
        found = re.findall(pattern, text)
        if found:
            open_path(found[-1].strip())

    def rebuild_dashboard(self):
        # needs the Metabase login typed in, so it opens its own window
        if os.name == "nt":
            subprocess.Popen([str(PY), str(HERE / "build_dashboard.py")], cwd=HERE, creationflags=NEW_CONSOLE)
        else:
            subprocess.Popen([str(PY), str(HERE / "build_dashboard.py")], cwd=HERE)
        self.out.insert("end", "\nA separate window opened for the dashboard build - type the Metabase login there.\n")

    def rebuild_reports(self):
        cmd = [str(PY), str(HERE / "build_reports.py")]
        if os.name == "nt":
            subprocess.Popen(cmd, cwd=HERE, creationflags=NEW_CONSOLE)
        else:
            subprocess.Popen(cmd, cwd=HERE)
        self.out.insert("end", "\nA separate window opened for the Reports menu build - type the Metabase login there.\n")

    def budget_region(self):
        """Finance enters budgeted paid room nights per region per month in Excel; then it is checked and loaded."""
        res = subprocess.run([str(PY), str(HERE / "budget_region.py"), "--template"], cwd=HERE, capture_output=True,
                             text=True, timeout=60, creationflags=0x08000000 if os.name == "nt" else 0)
        f = BASE_DIR / "config" / "budget_region.csv"
        if res.returncode != 0 or not f.exists():
            messagebox.showerror("Budget by region", (res.stderr or res.stdout or "Could not create the file")[-800:])
            return
        if hasattr(os, "startfile"):
            os.startfile(f)  # noqa: S606 - opens in Excel
        if messagebox.askokcancel(
                "Budget by region",
                "The budget file is open in Excel (one row per month: USA, Canada, Europe, Jamaica, Other).\n\n"
                "Type budgeted PAID room nights, leave a cell empty when there is no budget, then SAVE (keep CSV "
                "format) and CLOSE Excel.\n\nPress OK to check and load it, or Cancel to stop."):
            self.run("Load budget by region", ["budget_region.py", "--load"])

    def collect_reports_info(self):
        self.run("Collect OPERA info for new reports", ["collect_reports_info.py"],
                 on_done=lambda t: self._open_from(t, r"Saved to (.+\.txt)"))

    def portal_task(self, action):
        """Start / stop / restart the Print portal's scheduled task (Control Panel run as administrator)."""
        self.run(f"{action} the Print portal", ["portal_service.ps1", action])

    def apply_full_update(self):
        if messagebox.askokcancel("Apply update", "This pauses the 15-minute refresh, rebuilds the warehouse, copies "
                                                  "room keys, rebuilds the Reports menu, then turns the refresh back on.\n\n"
                                                  "The Control Panel must be running as administrator. Continue?"):
            self.run("Apply update", ["apply_update.py"])

    def apply_changed_update(self):
        if messagebox.askokcancel("Apply update - only what changed",
                                  "Compares the program files with the last update and runs only the steps they need "
                                  "(for example just the Reports menu). If it cannot be sure, it runs the full update.\n\n"
                                  "The Control Panel must be running as administrator. Continue?"):
            self.run("Apply update - only what changed", ["apply_update.py", "--changed"])

    def apply_updates(self):
        self.run("Apply SQL updates and rebuild figures", ["build_forecast.py", "--quiet"])

    def check_flash(self):
        self.run("Check live Manager Flash", ["reconcile_flash.py"],
                 on_done=lambda t: self._open_from(t, r"Saved to (.+\.txt)"))

    def collect_info(self):
        self.run("Collect OPERA info", ["collect_opera_info.py"],
                 on_done=lambda t: self._open_from(t, r"Saved to (.+\.txt)"))

    # ---------------------------------------------------------------- discrepancies
    def _discrepancies(self):
        top = ttk.Frame(self.disc, style="Bg.TFrame")
        top.pack(fill="x", pady=(10, 4))
        self.disc_summary = ttk.Label(top, text="", style="Bg.TLabel", font=("Segoe UI", 10, "bold"))
        self.disc_summary.pack(side="left")
        self.show_all = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="Show reviewed items too", variable=self.show_all,
                        command=self.load_discrepancies).pack(side="right", padx=6)
        b = ttk.Button(top, text="Re-check now", command=self.recheck)
        b.pack(side="right", padx=6)
        ttk.Button(top, text="Clear old items...", command=self.clear_old).pack(side="right", padx=6)
        ttk.Label(top, text="Ctrl+click: select several", style="Bg.TLabel").pack(side="right", padx=12)

        cols = ("priority", "date", "check", "issue", "who", "status")
        self.tree = ttk.Treeview(self.disc, columns=cols, show="headings", height=12, selectmode="extended")
        for c, w, lab in [("priority", 70, "Priority"), ("date", 90, "Date"), ("check", 150, "Check"),
                          ("issue", 520, "Issue"), ("who", 150, "Who"), ("status", 140, "Status")]:
            self.tree.heading(c, text=lab)
            self.tree.column(c, width=w, anchor="w", stretch=(c == "issue"))
        self.tree.tag_configure("High", foreground=RED)
        self.tree.tag_configure("Medium", foreground=AMBER)
        self.tree.tag_configure("done", foreground="#8A94A3")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._select)

        form = ttk.Frame(self.disc, style="Card.TFrame", padding=12)
        form.pack(fill="x", pady=(8, 0))
        self.detail = tk.Text(form, height=4, wrap="word", font=("Segoe UI", 9), relief="flat", bg="#F7F9FB")
        self.detail.grid(row=0, column=0, columnspan=6, sticky="ew", pady=(0, 8))
        form.columnconfigure(3, weight=1)
        ttk.Label(form, text="Decision", style="Soft.TLabel").grid(row=1, column=0, sticky="w")
        self.decision = ttk.Combobox(form, values=["Resolved", "Explained - no action", "Open"], state="readonly", width=22)
        self.decision.set("Resolved")
        self.decision.grid(row=1, column=1, sticky="w", padx=(4, 14))
        ttk.Label(form, text="Note", style="Soft.TLabel").grid(row=1, column=2, sticky="w")
        self.note = ttk.Entry(form)
        self.note.grid(row=1, column=3, sticky="ew", padx=(4, 14))
        ttk.Label(form, text="Your name", style="Soft.TLabel").grid(row=1, column=4, sticky="w")
        self.who = ttk.Entry(form, width=18)
        self.who.insert(0, os.getenv("USERNAME", ""))
        self.who.grid(row=1, column=5, sticky="w", padx=(4, 0))
        ttk.Button(form, text="Save review", style="Big.TButton", command=self.save_review).grid(
            row=2, column=5, sticky="e", pady=(10, 0))
        self.items = {}

    def load_discrepancies(self):
        try:
            with pg_connect() as pg, pg.cursor() as c:
                c.execute("""SELECT issue_key, severity, business_date, check_name, title, detail, owner, status,
                                    note, resolved_by, resolved_at, amount
                             FROM reporting.v_discrepancies
                             WHERE %s OR status = 'Open' ORDER BY (status <> 'Open'), severity_order, business_date DESC""",
                          (self.show_all.get(),))
                rows = c.fetchall()
                c.execute("SELECT MAX(checked_at) FROM reporting.discrepancy_items")
                checked = c.fetchone()[0]
        except Exception as e:  # noqa: BLE001
            self.disc_summary.configure(text=f"Could not read the discrepancy list: {e}")
            return
        self.tree.delete(*self.tree.get_children())
        self.items = {}
        counts = {"High": 0, "Medium": 0, "Low": 0}
        for r in rows:
            key, sev, d, chk, title, detail, owner, status, note, by, at, amt = r
            self.items[key] = r
            if status == "Open":
                counts[sev] = counts.get(sev, 0) + 1
            st = status if status == "Open" else f"{status} ({by or '?'})"
            self.tree.insert("", "end", iid=key, values=(sev, d, chk, title, owner, st),
                             tags=(sev if status == "Open" else "done",))
        self.disc_summary.configure(
            text=f"Open: {counts['High']} high  ·  {counts['Medium']} medium  ·  {counts['Low']} low"
                 + (f"      (checked {checked:%d %b %H:%M})" if checked else ""))

    def _select(self, _e=None):
        sel = self.tree.selection()
        if not sel:
            return
        r = self.items[sel[0]]
        key, sev, d, chk, title, detail, owner, status, note, by, at, amt = r
        self.detail.delete("1.0", "end")
        txt = f"{title}\n{detail}"
        if amt is not None:
            txt += f"\nAmount: {amt:,.2f}"
        if status != "Open":
            txt += f"\nReviewed: {status} by {by} on {at:%d %b %Y %H:%M}" + (f" - {note}" if note else "")
        txt += f"\nIssue key: {key}"
        self.detail.insert("1.0", txt)
        self.note.delete(0, "end")
        if note:
            self.note.insert(0, note)

    def save_review(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Discrepancies", "Select an item in the list first.")
            return
        who = self.who.get().strip()
        if not who:
            messagebox.showinfo("Discrepancies", "Please enter your name.")
            return
        decision, note = self.decision.get(), self.note.get().strip() or None
        if len(sel) > 1 and not messagebox.askyesno("Discrepancies", f"Save '{decision}' for {len(sel)} selected items?"):
            return
        self._save(list(sel), decision, note, who)

    def _save(self, keys, decision, note, who):
        try:
            with pg_connect() as pg, pg.cursor() as c:
                for key in keys:
                    c.execute("""INSERT INTO reporting.discrepancy_review (issue_key, status, note, resolved_by, resolved_at)
                                 VALUES (%s, %s, %s, %s, now())
                                 ON CONFLICT (issue_key) DO UPDATE SET status = EXCLUDED.status, note = EXCLUDED.note,
                                   resolved_by = EXCLUDED.resolved_by, resolved_at = now()""", (key, decision, note, who))
                pg.commit()
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Discrepancies", f"Could not save: {e}")
            return
        self.load_discrepancies()

    def clear_old(self):
        who = self.who.get().strip()
        if not who:
            messagebox.showinfo("Discrepancies", "Please enter your name first (bottom right).")
            return
        days = simpledialog.askinteger("Clear old items", "Clear open items older than how many days?\n"
                                       "They are marked 'Explained - no action' and stay in the review log.",
                                       initialvalue=30, minvalue=1, maxvalue=3650)
        if not days:
            return
        old = [k for k, r in self.items.items() if r[7] == "Open" and r[2] is not None
               and (date.today() - r[2]).days > days]
        if not old:
            messagebox.showinfo("Discrepancies", f"No open items older than {days} days.")
            return
        if messagebox.askyesno("Clear old items", f"Mark {len(old)} open item(s) older than {days} days as "
                                                  f"'Explained - no action'?"):
            self._save(old, "Explained - no action", self.note.get().strip() or f"Cleared in bulk: older than {days} days", who)

    def recheck(self):
        try:
            with pg_connect() as pg:
                refresh_discrepancies(pg)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Discrepancies", str(e))
        self.load_discrepancies()

    # ---------------------------------------------------------------- status
    def _status_tab(self):
        ttk.Label(self.stat, text="Recent data loads (newest first). 'failed' rows show the reason.",
                  style="Bg.TLabel").pack(anchor="w", pady=(10, 4))
        cols = ("job", "started", "finished", "status", "rows", "message")
        self.runs = ttk.Treeview(self.stat, columns=cols, show="headings")
        for c, w in [("job", 230), ("started", 130), ("finished", 130), ("status", 80), ("rows", 90), ("message", 460)]:
            self.runs.heading(c, text=c.capitalize())
            self.runs.column(c, width=w, anchor="w", stretch=(c == "message"))
        self.runs.tag_configure("failed", foreground=RED)
        self.runs.pack(fill="both", expand=True)
        self.runs.bind("<Double-1>", self._open_run)
        ttk.Label(self.stat, text="Control Panel tasks are listed as 'Control Panel: ...' - double-click one to open its "
                                  "full output.", style="Bg.TLabel").pack(anchor="w", pady=(4, 0))

    def load_status(self):
        try:
            with pg_connect() as pg, pg.cursor() as c:
                c.execute("""SELECT job_name, started_at, finished_at, status, rows_loaded, LEFT(COALESCE(message, ''), 400)
                             FROM audit.etl_runs ORDER BY run_id DESC LIMIT 80""")
                runs = c.fetchall()
                c.execute("""SELECT
                     (SELECT MAX(business_date) FROM hotel.daily_actuals),
                     (SELECT MAX(finished_at) FROM audit.etl_runs WHERE status = 'success'
                        AND job_name LIKE 'extract_reservation_stat_daily%%'),
                     (SELECT MAX(finished_at) FROM audit.etl_runs WHERE status = 'success' AND job_name = 'build_forecast'),
                     (SELECT MAX(business_date) FROM hotel.v_flash_mgr_all),
                     (SELECT COUNT(*) FROM reporting.v_discrepancies WHERE status = 'Open' AND severity = 'High')""")
                last_night, last_daily, last_fc, last_flash, high = c.fetchone()
        except Exception as e:  # noqa: BLE001
            if "does not exist" in str(e):     # reachable, but the views and tables are not built yet
                self.hdr_status.configure(text="The warehouse is not built yet - open Aedn Analytics Setup, step 8: "
                                               "'Load the missing parts'")
            else:
                self.hdr_status.configure(text=f"Cannot reach the warehouse: {str(e).splitlines()[0][:120]}")
            return
        self.runs.delete(*self.runs.get_children())
        for j, s_, f_, st, n, m in runs:
            self.runs.insert("", "end", values=(j, f"{s_:%d %b %H:%M}" if s_ else "", f"{f_:%d %b %H:%M}" if f_ else "",
                                                st, n if n is not None else "", m), tags=(st,))
        fmt = lambda v, f: v.strftime(f) if v else "never"  # noqa: E731
        self.hdr_status.configure(text=(
            f"Last night audit loaded: {fmt(last_night, '%a %d %b %Y')}   ·   Nightly load: {fmt(last_daily, '%d %b %H:%M')}"
            f"   ·   Last refresh: {fmt(last_fc, '%d %b %H:%M')}\nManager Flash: {fmt(last_flash, '%a %d %b')}"
            f"   ·   Open high-priority discrepancies: {high}"))

    def refresh_all(self):
        self.load_status()
        self.load_discrepancies()


if __name__ == "__main__":
    App().mainloop()
