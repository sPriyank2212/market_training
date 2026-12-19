import sys; sys.path.insert(0, "research/exits_sizing")
from harness import *
CAND = dict(exits={"sl_pct": 0.15, "t1_pct": 0.10, "t1_fraction": 0.25, "t2_pct": 0.35, "flatten_time": "15:00"}, risk={"max_trades_per_day": 4})
rows = []
for nm, kw in (("v5 baseline", {}), ("candidate exits", CAND)):
    for cost in (0, 50, 100):
        r = evaluate(nm, **kw, cost=cost); r["cost"] = cost; rows.append(r)
D = pd.DataFrame(rows)
for _, r in D.iterrows():
    print(f"{r.label:16s} cost {r.cost:3.0f}/trade | train {r.train_pnl:+7.0f} (n{r.train_n}) | val {r.val_pnl:+7.0f} (n{r.val_n}) | TEST {r.test_pnl:+7.0f} (n{r.test_n}, avg {r.test_avg:+.0f}, win {r.test_win:.0%}, dd {r.test_dd:.0f})")
# neighbourhood robustness: all grid configs with the candidate's family (sl .15, flat 15:00), scored on test -- NOT used to choose anything
G = pd.read_csv("exports/decode/exits_grid.csv"); G = G[(G.sl == 0.15) & (G.flat == "15:00") & (G.maxtr == 4)]
out = []
for _, g in G.iterrows():
    r = evaluate("", exits={"sl_pct": g.sl, "t1_pct": g.t1, "t1_fraction": g.frac, "t2_pct": g.t2, "flatten_time": g.flat}, risk={"max_trades_per_day": 4}, split=("test",))
    out.append((g.t1, g.frac, g.t2, r["test_n"], r["test_pnl"]))
O = pd.DataFrame(out, columns=["t1", "frac", "t2", "test_n", "test_pnl"]); print("\nneighbour configs (sl .15, flat 15:00, max 4/day) on TEST:\n", O.round(0).to_string(index=False))
print("test pnl median %.0f, share positive %.0f%%" % (O.test_pnl.median(), 100*(O.test_pnl > 0).mean()))
t = trades(**CAND, split=("test",))["test"]; p = t.pnl.values
print("candidate test: mean %.0f ± %.0f (95%% CI)" % (p.mean(), 1.96*p.std(ddof=1)/len(p)**.5)); print(t.groupby("index").pnl.agg(["size", "sum", "mean"]).round(0))
t.to_csv("exports/decode/candidate_test_trades.csv", index=False)
