"""Fill the real-premium cache (data/cache/signals/opt_*_c1_*_k*.csv, ATM-10..+10, both sides) for every index-day in the backtest window,
using premium._fetch_opt_leg unchanged (read-only /charts/rollingoption). Resumable: cached legs are skipped.
Usage: python research/option_side/prefetch_real_legs.py [from] [to]"""
import os, sys, time
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE)); os.chdir(HERE)
os.environ.setdefault("BACKTEST_VERSION", "v4")
import premium as P
from candles import CandleStore
from dhan_client import load_config

cfg = load_config("v4"); st = CandleStore(cfg)
lo = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date(2025, 10, 20)
hi = date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else date(2026, 12, 18)
cache = P._opt_cache_dir(cfg)
days = st.trading_days("NIFTY", lo, hi)
todo = [(s, d, side, k) for d in days for s in ("NIFTY", "SENSEX") for side in (1, -1) for k in P._OPT_KS
        if not (cache / f"opt_{s}_{d}_c1_{'CE' if side > 0 else 'PE'}_k{k:+d}.csv").exists()]
print(f"{len(days)} days; {len(todo)} legs to fetch", flush=True)
t0, bad = time.time(), 0
for i, (s, d, side, k) in enumerate(todo, 1):
    try:
        P._fetch_opt_leg(cfg, s, d, side, k)
    except Exception as e:
        bad += 1; print(f"  {s} {d} {'CE' if side > 0 else 'PE'} k{k:+d}: {e}", flush=True)
        if "TokenExpired" in type(e).__name__ or bad > 40:
            print("stopping"); sys.exit(1)
    if i % 200 == 0:
        print(f"  {i}/{len(todo)} ({time.time()-t0:.0f}s)", flush=True)
print("done", flush=True)
