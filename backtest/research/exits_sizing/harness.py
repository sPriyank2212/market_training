"""Fast exit/sizing re-simulation on REAL Dhan option prices. One cfg + one path cache (real premium paths are fetched once, then every
parameter set just re-simulates the exits), Own scanner v5 entries (gap filter 0.20%). Splits: train Oct25-Mar26, val Apr-Aug26, test Sep-Dec26."""
import os, sys, copy
from datetime import date
from pathlib import Path
HERE = Path(__file__).resolve().parents[2]; sys.path.insert(0, str(HERE)); os.chdir(HERE)
os.environ.setdefault("BACKTEST_VERSION", "v4")
import numpy as np, pandas as pd
import backtest as B
import engines as E
from candles import CandleStore
from dhan_client import load_config
SPLIT = {"train": (date(2025,10,20), date(2026,3,31)), "val": (date(2026,4,1), date(2026,8,31)), "test": (date(2026,9,1), date(2026,12,18))}

def make_cfg():
    cfg = load_config("v4"); cfg["mode"] = "real"; cfg["run"]["scanner"] = "own"
    cfg = {**cfg, **{k: {**cfg[k], **v} for k, v in E.V5.items()}}
    cfg["exits"] = dict(cfg["exits"]); cfg["gate"] = dict(cfg["gate"]); cfg["risk"] = dict(cfg["risk"])
    return cfg
CFG, STORE = make_cfg(), None

def months(lo, hi):
    d = lo
    while d <= hi:
        e = min((pd.Timestamp(d) + pd.offsets.MonthEnd(0)).date(), hi); yield d, e; d = e + pd.Timedelta(days=1)

def trades(exits=None, gate=None, risk=None, split=None, gated=True):
    global STORE
    if STORE is None: STORE = CandleStore(CFG)
    cfg = {**CFG, "exits": {**CFG["exits"], **(exits or {})}, "gate": {**CFG["gate"], **(gate or {})}, "risk": {**CFG["risk"], **(risk or {})}}
    cfg["_path_cache"] = CFG.setdefault("_path_cache", {})
    out = {}
    for sp, (lo, hi) in SPLIT.items():
        if split and sp not in split: continue
        parts = []
        for a, b in months(lo, hi):
            rows = pd.DataFrame(B.run_range(cfg, STORE, a, b, gated))
            for k in ("_opt_day", "_opt_ser"): cfg.pop(k, None); CFG.pop(k, None)
            if len(rows) and "pnl" in rows: 
                t = rows[rows.verdict == "TAKE"]
                if len(t): parts.append(t.assign(pnl=lambda x: x.pnl.astype(float)))
        out[sp] = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=["date", "pnl"])
    return out

def stats(t, cost=0.0):
    if not len(t): return dict(n=0, pnl=0.0, avg=np.nan, win=np.nan, dd=0.0)
    p = t.sort_values(["date", "time"]).pnl.values - cost
    c = np.cumsum(p); dd = (np.maximum.accumulate(np.r_[0, c])[1:] - c).max()
    return dict(n=len(p), pnl=p.sum(), avg=p.mean(), win=(p > 0).mean(), dd=dd)

def evaluate(label, **kw):
    cost = kw.pop("cost", 0.0)
    tr = trades(**kw); r = {"label": label}
    for sp, t in tr.items():
        for k, v in stats(t, cost).items(): r[f"{sp}_{k}"] = v
    return r
