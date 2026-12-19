"""Rebuild the Own scanner's side/range rules from the decode findings (CE only above VWAP and in the upper half of the day's range, PE the mirror)
and test on REAL Dhan option prices. Variants on top of v5. Choose on train+validation only; Sep-Dec 2026 is the untouched test. -> exports/decode/side_rules.csv"""
import os, sys
from datetime import date
from pathlib import Path
HERE = Path(__file__).resolve().parents[2]; sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE/"research"/"option_side")); os.chdir(HERE)
os.environ.setdefault("BACKTEST_VERSION", "v4")
import numpy as np, pandas as pd
import engines as E
import real_run as R
WIDE = {"rng_min": -1.0, "rng_max": 2.0}
base = {"gap_min": 0.20}
VAR = {
  "v5 (baseline)":            {},
  "A: VWAP side":             {"v6": {"vwap": True}},
  "B: range side (C4 kept)":  {"v6": {"rng_side": 0.0}},
  "C: VWAP + range side":     {"v6": {"vwap": True, "rng_side": 0.0}},
  "D: VWAP + range side, C4 widened": {**WIDE, "v6": {"vwap": True, "rng_side": 0.0}},
  "E: range side, C4 widened": {**WIDE, "v6": {"rng_side": 0.0}},
  "F: VWAP + range side>0.15": {"v6": {"vwap": True, "rng_side": 0.15}},
}
rows, trades = [], []
for nm, gate in VAR.items():
    key = "X " + nm
    E.VARIANTS[key] = {"gate": {**base, **gate}, "exits": {"t2_pct": 0.35}}
    for split, (lo, hi) in R.SPLIT.items():
        g, u = R.run(key, "real", lo, hi)
        for kind, t in (("gated", g), ("ungated", u)):
            p = t.pnl.values if len(t) else np.array([])
            se = p.std(ddof=1)/np.sqrt(len(p)) if len(p) > 1 else np.nan
            rows.append(dict(variant=nm, split=split, kind=kind, n=len(p), pnl=p.sum(), avg=p.mean() if len(p) else np.nan, ci=1.96*se, win=(p > 0).mean() if len(p) else np.nan))
            if kind == "gated" and len(t): trades.append(t.assign(variant=nm, split=split))
        print(nm, split, rows[-2]["n"], round(rows[-2]["pnl"]), flush=True)
D = pd.DataFrame(rows); D.to_csv("exports/decode/side_rules.csv", index=False)
pd.concat(trades).to_csv("exports/decode/side_rules_trades.csv", index=False)
pd.set_option("display.width", 200)
for k in ("gated", "ungated"):
    print("\n", k); print(D[D.kind == k].pivot(index="variant", columns="split", values=["n", "pnl", "avg"]).round(0).reindex(columns=["n", "pnl", "avg"], level=0).to_string())
