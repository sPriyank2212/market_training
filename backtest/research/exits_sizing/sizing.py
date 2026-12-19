import sys, time; sys.path.insert(0, "research/exits_sizing")
from harness import *
import pandas as pd
D = pd.read_csv("exports/decode/exits_grid.csv"); pd.set_option("display.width", 220)
print(D.sort_values("tv_pnl", ascending=False).head(10)[["sl", "t1", "frac", "t2", "flat", "maxtr", "train_pnl", "val_pnl", "tv_pnl", "train_dd", "val_dd"]].round(2).to_string(index=False))
CAND = dict(exits={"sl_pct": 0.15, "t1_pct": 0.10, "t1_fraction": 0.25, "t2_pct": 0.35, "flatten_time": "15:00"}, risk={"max_trades_per_day": 4})
r = evaluate("candidate", **CAND, split=("train", "val")); print("\ncandidate exits (train/val):", {k: round(v, 1) if isinstance(v, float) else v for k, v in r.items()})
print("\n--- sizing on the candidate exits (train / val only) ---")
for R_ in (None, 1000, 1500, 2000, 3000):
    for ml in ((4,) if R_ else (1,)):
        risk = {**CAND["risk"], **({"risk_rupees": R_, "max_lots": ml} if R_ else {})}
        r = evaluate("", exits=CAND["exits"], risk=risk, split=("train", "val"))
        print(f"risk_rupees={R_} max_lots={ml}: train {r['train_pnl']:+.0f} (n{r['train_n']}, dd {r['train_dd']:.0f}) | val {r['val_pnl']:+.0f} (n{r['val_n']}, dd {r['val_dd']:.0f}) | pnl/dd train {r['train_pnl']/max(r['train_dd'],1):.1f} val {r['val_pnl']/max(r['val_dd'],1):.1f}")
print("\n--- index mix on the candidate (train / val) ---")
tr = trades(**CAND, split=("train", "val"))
for sp, t in tr.items(): print(sp, t.groupby("index").pnl.agg(["size", "sum", "mean"]).round(0).to_dict("index"))
