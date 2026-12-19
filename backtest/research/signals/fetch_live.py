"""Fetch code-1 option ladders for given days (read-only). usage: python fetch_live.py 2026-12-16 [2026-12-17 ...]
A day still in progress is NOT left cached (its files are removed first / so a re-run refetches)."""
import sys
from datetime import date
from fetch_data import *
c = DhanClient(load_config("v1")); n = 0
try:
    for ds in sys.argv[1:]:
        day = date.fromisoformat(ds)
        if day == date.today():
            for p in CACHE.glob(f"opt_*_{day}_c1_*.csv"): p.unlink()
        for sym in SYMS:
            for side in ("CE", "PE"):
                for k in KS: n += fetch_opt(c, sym, day, 1, side, k)
        print(ds, "ok", n, "calls", flush=True)
except TokenExpiredError:
    print("STOPPED: Dhan token expired - renew DHAN_ACCESS_TOKEN in backtest/.env"); sys.exit(2)
