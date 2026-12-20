import sys, time, itertools; sys.path.insert(0, "research/exits_sizing")
from harness import *
t0 = time.time(); rows = []
for sl, t1, fr, t2, fl, mt in itertools.product([0.10, 0.15, 0.20], [0.08, 0.10, 0.15], [0.25, 0.5], [0.25, 0.35, 0.5], ["15:00", "15:15"], [4, 12]):
    r = evaluate("", exits={"sl_pct": sl, "t1_pct": t1, "t1_fraction": fr, "t2_pct": t2, "flatten_time": fl}, risk={"max_trades_per_day": mt}, split=("train", "val"))
    r.update(sl=sl, t1=t1, frac=fr, t2=t2, flat=fl, maxtr=mt); rows.append(r)
    if len(rows) % 24 == 0: print(len(rows), "%.0fs" % (time.time()-t0), flush=True)
D = pd.DataFrame(rows); D["tv_pnl"] = D.train_pnl + D.val_pnl; D["min_avg"] = D[["train_avg", "val_avg"]].min(axis=1)
D.to_csv("exports/decode/exits_grid.csv", index=False)
pd.set_option("display.width", 220)
print(D.sort_values("tv_pnl", ascending=False).head(12)[["sl", "t1", "frac", "t2", "flat", "maxtr", "train_n", "train_pnl", "val_n", "val_pnl", "tv_pnl", "train_dd", "val_dd"]].round(0).to_string(index=False))
print("\ngrid median train+val:", D.tv_pnl.median().round(0), "| baseline (0.15/0.08/0.5/0.35/15:15/12):", D[(D.sl == .15) & (D.t1 == .08) & (D.frac == .5) & (D.t2 == .35) & (D.flat == "15:15") & (D.maxtr == 12)].tv_pnl.round(0).values)
for k in ("sl", "t1", "frac", "t2", "flat", "maxtr"): print(k, D.groupby(k).tv_pnl.mean().round(0).to_dict())
