import sys, time; sys.path.insert(0, "research/exits_sizing")
from harness import *
EX = {"sl_pct": 0.15, "t1_pct": 0.10, "t1_fraction": 0.25, "t2_pct": 0.35, "flatten_time": "15:00"}; RK = {"max_trades_per_day": 4}
rows = []
for trig in (None, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08):
    for lock in ((0.0,) if trig is None else (0.0, 0.02)):
        if trig and lock >= trig: continue
        r = evaluate("", exits={**EX, "be_trigger": trig, "be_lock": lock}, risk=RK, split=("train", "val")); r.update(trig=trig, lock=lock); rows.append(r)
        print(f"BE trigger {trig} lock {lock}: train {r['train_pnl']:+7.0f} (n{r['train_n']}, win {r['train_win']:.0%}, dd {r['train_dd']:.0f}) | val {r['val_pnl']:+7.0f} (n{r['val_n']}, win {r['val_win']:.0%}, dd {r['val_dd']:.0f})", flush=True)
pd.DataFrame(rows).to_csv("exports/decode/be_sweep.csv", index=False)
