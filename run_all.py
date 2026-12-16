"""Start the whole live pipeline with one command and keep it running.

    backtest/.venv/bin/python run_all.py            # Ctrl-C stops everything this script started

  [signals]  live_signals.py            AlphaEdge page in Safari  ->  signals/signals.xlsx
  [engines]  backtest/live_engines.py   Dhan live candles + signals.xlsx -> Own scanner / Broker signals / Decoded replica
                                        -> backtest/live/live_results.xlsx   (new entries are printed as they appear)
  [dashboard] backtest/dashboard.py     live performance page of all engines -> http://localhost:8765 (this computer only);
                                        opened in your browser when you start this by hand

Anything already running (e.g. started by the login agent, install_autostart.sh) is left alone and not started twice - two
writers on signals.xlsx / live_results.xlsx would overwrite each other. So running this while the agent is up simply opens the
dashboard. A process that dies is restarted after a short pause.
Prerequisites: Safari > Settings > Developer > "Allow JavaScript from Apple Events" and the AlphaEdge tab open;
backtest/.env with DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN (a renewed token is picked up without restarting).
"""
from __future__ import annotations

import argparse
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
VENV_PY = HERE / "backtest" / ".venv" / "bin" / "python"
PY = str(VENV_PY if VENV_PY.exists() else sys.executable)


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] [run_all] {msg}", flush=True)


def env_status() -> list[str]:
    """Problems with backtest/.env (never prints the values)."""
    env = HERE / "backtest" / ".env"
    if not env.exists():
        return ["backtest/.env is missing"]
    from_file = {}
    for line in env.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            from_file[k.strip()] = v.strip().strip("'\"")
    return [f"{k} is empty in backtest/.env" for k in ("DHAN_CLIENT_ID", "DHAN_ACCESS_TOKEN") if not from_file.get(k)]


PORT = 8765
URL = f"http://localhost:{PORT}"


def port_in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def already_running(script: str) -> bool:
    return subprocess.run(["pgrep", "-f", script], capture_output=True).returncode == 0


class KeepAwake:
    """Stops the Mac from idle-sleeping during market hours (09:00-15:45 IST, Mon-Fri): a sleeping Mac freezes every process here
    and the live data stops. Uses macOS `caffeinate -i`, tied to this process so it can never outlive it. The display may still
    sleep, and closing a laptop lid still sleeps the Mac."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None

    @staticmethod
    def wanted() -> bool:
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        return now.weekday() < 5 and (9, 0) <= (now.hour, now.minute) < (15, 45)

    def update(self) -> None:
        want = self.wanted()
        if want and self.proc is None:
            self.proc = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
            log("market hours: keeping the Mac awake")
        elif not want and self.proc is not None:
            self.stop()
            log("market closed: Mac may sleep again")

    def stop(self) -> None:
        if self.proc is not None:
            self.proc.terminate()
            self.proc = None


class Service:
    """A child process: output is prefixed with its name, and it is restarted if it exits."""

    def __init__(self, name: str, cmd: list[str], cwd: Path):
        self.name, self.cmd, self.cwd = name, cmd, cwd
        self.proc: subprocess.Popen | None = None
        self.started = 0.0
        self.failures = 0

    def start(self) -> None:
        self.proc = subprocess.Popen(self.cmd, cwd=self.cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, bufsize=1)
        self.started = time.time()
        threading.Thread(target=self._pump, args=(self.proc,), daemon=True).start()
        log(f"started {self.name} (pid {self.proc.pid})")

    def _pump(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            print(f"[{self.name}] {line.rstrip()}", flush=True)

    def check(self, stop: threading.Event) -> None:
        if self.proc is None or self.proc.poll() is None:
            return
        # ran for a while -> a fresh problem; died straight away -> back off harder each time
        self.failures = 0 if time.time() - self.started > 120 else self.failures + 1
        wait = min(10 * 2 ** (self.failures - 1), 120) if self.failures else 10
        log(f"{self.name} exited with code {self.proc.returncode}; restarting in {wait}s")
        if stop.wait(wait):                       # Ctrl-C during the pause: don't restart
            return
        self.start()

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            log(f"stopped {self.name}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-signals", action="store_true", help="don't start the AlphaEdge reader")
    ap.add_argument("--no-engines", action="store_true", help="don't start Dhan + engines")
    ap.add_argument("--no-dashboard", action="store_true", help="don't start the performance page")
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser")
    ap.add_argument("--no-keep-awake", action="store_true", help="let the Mac sleep during market hours")
    ap.add_argument("--seeds", type=int, default=10, help="Decoded-replica seeds (default 10)")
    ap.add_argument("--interval", type=int, default=60, help="seconds between Dhan polls in market hours (default 60)")
    ap.add_argument("--since", help="first day the engines include (default: today only)")
    args = ap.parse_args()

    services: list[Service] = []
    if not args.no_signals:
        if already_running("live_signals.py"):
            log("signals reader already running (login agent?) - not starting a second copy")
        else:
            services.append(Service("signals", [PY, "-u", "live_signals.py"], HERE))
    engines = None
    if not args.no_engines and already_running("live_engines.py"):
        log("engines already running (login agent?) - not starting a second copy")
    elif not args.no_engines:
        cmd = [PY, "-u", "live_engines.py", "--seeds", str(args.seeds), "--interval", str(args.interval)]
        cmd += ["--since", args.since] if args.since else []
        engines = Service("engines", cmd, HERE / "backtest")
    if not args.no_dashboard:
        if port_in_use(PORT):
            log(f"dashboard already running at {URL}")
        else:
            services.append(Service("dashboard", [PY, "-m", "streamlit", "run", "dashboard.py", "--server.port", str(PORT),
                                                  "--server.address", "127.0.0.1", "--server.headless", "true",
                                                  "--browser.gatherUsageStats", "false"], HERE / "backtest"))
    if sys.stdout.isatty() and not args.no_browser and not args.no_dashboard:       # started by hand, not by the login agent
        threading.Timer(4 if services else 0, webbrowser.open, [URL]).start()
    if not services and engines is None:
        log(f"everything is already running - live performance: {URL}")
        time.sleep(1)                                                              # let the browser launch before exiting
        return 0

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    for s in services:
        s.start()
    log("running - Ctrl-C to stop")
    last_env_check, warned = 0.0, None
    keep = KeepAwake()
    try:
        while not stop.is_set():
            if not args.no_keep_awake:
                keep.update()
            if engines is not None and engines.proc is None and time.time() - last_env_check > 30:
                last_env_check = time.time()
                problems = env_status()
                if problems:                      # keep the signals reader going; retry until the keys are fixed
                    if problems != warned:
                        log("engines not started yet: " + "; ".join(problems) + " (checking again every 30s)")
                    warned = problems
                else:
                    engines.start()
                    services.append(engines)
            for s in services:
                if stop.is_set():
                    break
                s.check(stop)
            stop.wait(2)
    finally:
        log("shutting down")
        keep.stop()
        for s in services:
            s.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
