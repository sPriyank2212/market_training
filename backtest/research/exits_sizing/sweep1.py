import sys, time; sys.path.insert(0, "research/exits_sizing")
from harness import *
t0 = time.time(); rows = []
base = evaluate("v5 base", split=("train", "val")); rows.append(base); print("warm+base %.0fs" % (time.time()-t0), flush=True)
def sweep(name, key, vals, where="exits"):
    for v in vals:
        r = evaluate(f"{key}={v}", **{where: {key: v}}, split=("train", "val")); r["factor"] = name; rows.append(r)
        print(f"{key}={v}: train {r['train_pnl']:+.0f} ({r['train_n']}) val {r['val_pnl']:+.0f} ({r['val_n']}) | %.0fs" % (time.time()-t0), flush=True)
sweep("sl", "sl_pct", [0.08, 0.10, 0.12, 0.15, 0.20, 0.25, 0.30])
sweep("t1", "t1_pct", [0.04, 0.06, 0.08, 0.10, 0.12, 0.15])
sweep("t1frac", "t1_fraction", [0.25, 0.5, 0.75, 1.0])
sweep("t2", "t2_pct", [0.20, 0.25, 0.35, 0.50, 0.75, 1.0])
sweep("flat", "flatten_time", ["14:30", "15:00", "15:15"])
sweep("trades", "max_trades_per_day", [2, 3, 4, 6, 12], "risk")
sweep("brake", "day_brake", [-2000, -3000, -4000, -7000, -20000], "gate")
sweep("consec", "max_consec_sl", [1, 2, 3, 99], "gate")
sweep("timeout", "timeout_minutes", [30, 60, 120], "gate")
pd.DataFrame(rows).to_csv("exports/decode/exits_sweep1.csv", index=False)
