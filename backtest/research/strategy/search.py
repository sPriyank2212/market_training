"""Grid search over the three families on TRAIN (Oct 2025 - Mar 2026) and VALIDATION (Apr - Aug 2026) only. The test months
(Sep - Dec 2026) are NOT read here; final_test.py runs them once for the picks.

Selection rules, fixed before any result was seen (a config = family x index x params x DTE subset):
  C1  net P&L > 0 in train AND in validation (after slippage and all costs)
  C2  >= 60% of the train+val months with trades are positive
  C3  >= 40 trades in train+val
  C4  >= 50% of its one-step neighbours (same family / index / DTE subset, one parameter moved one step) also have train+val net > 0
  C5  train+val net > 0 with slippage doubled
Survivors are ranked by train+val net / max drawdown (daily P&L); the best of each family goes to the test.
"""
from __future__ import annotations

import itertools
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lab import *  # noqa: E402,F403
from families import FAMILIES  # noqa: E402

SL_T1 = {"NIFTY": [(20, 10), (30, 15), (35, 25)], "SENSEX": [(40, 20), (45, 30), (60, 40)]}


def grid(sym: str) -> list[tuple[str, dict]]:
    g = []
    for every, rule, (s, t) in itertools.product([15, 30], ["ema", "range"], SL_T1[sym]):
        g.append(("replica", dict(every=every, rule=rule, sl_rs=s, t1_rs=t)))
    for n, buf, sl, tgt in itertools.product([15, 30], [0.0, 0.0005], [0.25, 0.4], [0.5, 1.0, None]):
        g.append(("orb", dict(n=n, buf=buf, sl=sl, tgt=tgt, flat="15:00")))
    for t0, sl, wings in itertools.product(["09:20", "10:00", "11:30", "13:00"], [0.25, 0.5, None], [0, 4]):
        g.append(("straddle", dict(t0=t0, sl=sl, wings=wings)))
    return g


DTE_SETS = {"all": lambda x: True, "dte0": lambda x: x == 0, "dte1": lambda x: x == 1, "dte2+": lambda x: x >= 2}
PARAM_ORDER = {"every": [15, 30], "rule": ["ema", "range"], "sl_rs": None, "t1_rs": None, "n": [15, 30], "buf": [0.0, 0.0005],
               "sl": None, "tgt": [0.5, 1.0, None], "t0": ["09:20", "10:00", "11:30", "13:00"], "wings": [0, 4], "flat": None}


def run(splits=("train", "val"), configs=None, slip_mult=1.0) -> pd.DataFrame:
    """All trades of every config on the given splits. configs: {sym: [(family, params), ...]} (default: the full grid)."""
    rows = []
    for sym in SYMS:
        cfgs = configs.get(sym, []) if configs is not None else grid(sym)
        if not cfgs:
            continue
        for d in days(sym):
            if split_of(d) not in splits:
                continue
            D = Day(sym, d)
            if not D.ok:
                continue
            for ci, (fam, p) in enumerate(cfgs):
                for t in FAMILIES[fam](D, **p, slip_mult=slip_mult):
                    t.update(cfg=f"{sym}|{fam}|{p}", fam=fam, params=str(p), split=split_of(d))
                    rows.append(t)
    return pd.DataFrame(rows)


def score(T: pd.DataFrame) -> pd.DataFrame:
    out = []
    for (cfg, dset), _ in [((c, s), None) for c in T.cfg.unique() for s in DTE_SETS]:
        g = T[(T.cfg == cfg) & T.dte.map(DTE_SETS[dset])]
        sym, fam, params = cfg.split("|", 2)
        r = dict(sym=sym, fam=fam, params=params, dte_set=dset, n=len(g))
        for sp in ("train", "val"):
            x = g[g.split == sp]
            r[f"{sp}_n"], r[f"{sp}_net"] = len(x), round(x.net.sum(), 0)
        daily = g.groupby("day").net.sum().sort_index()
        r["tv_net"] = round(g.net.sum(), 0)
        r["avg"] = round(g.net.mean(), 1) if len(g) else 0.0
        r["win"] = round((g.net > 0).mean(), 3) if len(g) else np.nan
        mon = g.assign(mon=g.day.map(lambda d: f"{d:%Y-%m}")).groupby("mon").net.sum()
        r["months_pos"] = round((mon > 0).mean(), 2) if len(mon) else 0.0
        r["max_dd"] = round(max_drawdown(daily), 0)
        r["ret_dd"] = round(r["tv_net"] / r["max_dd"], 2) if r["max_dd"] > 0 else np.nan
        out.append(r)
    return pd.DataFrame(out)


def neighbours(S: pd.DataFrame) -> pd.Series:
    """Share of one-step neighbours with tv_net > 0, per row."""
    import ast
    P = S.params.map(ast.literal_eval)
    share = []
    for i, r in S.iterrows():
        p, nb = P[i], []
        same = S[(S.sym == r.sym) & (S.fam == r.fam) & (S.dte_set == r.dte_set)]
        for j, q in P[same.index].items():
            if j == i or q.keys() != p.keys():
                continue
            diff = [k for k in p if p[k] != q[k]]
            if len(diff) != 1:
                continue
            k = diff[0]
            if k in ("sl_rs", "t1_rs"):          # the (SL, T1) templates move together: neighbours are adjacent templates
                vals = [x for x in SL_T1[r.sym]]
                a = vals.index((p["sl_rs"], p["t1_rs"])); b = vals.index((q["sl_rs"], q["t1_rs"])) if (q["sl_rs"], q["t1_rs"]) in vals else -9
                if abs(a - b) != 1:
                    continue
            else:
                order = PARAM_ORDER.get(k) or sorted({x[k] for x in P[same.index]}, key=lambda v: (v is None, v))
                if abs(order.index(p[k]) - order.index(q[k])) != 1:
                    continue
            nb.append(S.loc[j, "tv_net"] > 0)
        share.append(np.mean(nb) if nb else np.nan)
    return pd.Series(share, index=S.index)


if __name__ == "__main__":
    t0 = time.time()
    T = run()
    (OUT / "search").mkdir(parents=True, exist_ok=True)
    T.to_pickle(OUT / "search" / "trades_trainval.pkl")
    S = score(T)
    S["nb_share"] = neighbours(S)
    S["C1"] = (S.train_net > 0) & (S.val_net > 0)
    S["C2"] = S.months_pos >= 0.60
    S["C3"] = S.n >= 40
    S["C4"] = S.nb_share >= 0.5
    pre = S[S.C1 & S.C2 & S.C3 & S.C4]
    # C5: re-run the pre-survivors with slippage doubled
    S["C5"] = False
    if len(pre):
        import ast
        cfgs = {sym: sorted({(r.fam, r.params) for r in pre[pre.sym == sym].itertuples()}) for sym in SYMS}
        cfgs = {s: [(f, ast.literal_eval(p)) for f, p in v] for s, v in cfgs.items()}
        T2 = run(configs=cfgs, slip_mult=2.0)
        for i, r in pre.iterrows():
            g = T2[(T2.cfg == f"{r.sym}|{r.fam}|{r.params}") & T2.dte.map(DTE_SETS[r.dte_set])] if len(T2) else T2
            S.loc[i, "tv_net_slip2"] = round(g.net.sum(), 0) if len(g) else np.nan
            S.loc[i, "C5"] = len(g) > 0 and g.net.sum() > 0
    S["pass"] = S.C1 & S.C2 & S.C3 & S.C4 & S.C5
    S.to_csv(OUT / "search" / "scores.csv", index=False)
    pd.set_option("display.width", 250); pd.set_option("display.max_colwidth", 70)
    cols = ["sym", "fam", "params", "dte_set", "n", "train_net", "val_net", "tv_net", "avg", "win", "months_pos", "max_dd", "ret_dd", "nb_share"]
    print(f"{len(T)} trades, {len(S)} configs scored in {time.time() - t0:.0f}s")
    print("\nconfigs passing each rule:", {c: int(S[c].sum()) for c in ("C1", "C2", "C3", "C4", "C5", "pass")})
    for fam in FAMILIES:
        x = S[S.fam == fam]
        print(f"\n=== {fam}: {int(x['pass'].sum())} pass of {len(x)} | share of configs with tv_net > 0: {(x.tv_net > 0).mean():.0%} ===")
        print("best 6 by train+val net (pass or not):")
        print(x.sort_values("tv_net", ascending=False).head(6)[cols + ["pass"]].to_string(index=False))
        for sym in SYMS:
            y = x[(x.sym == sym) & (x.dte_set == "all")]
            if len(y):
                print(f"  {sym} all-DTE configs: median tv_net {y.tv_net.median():.0f}, best {y.tv_net.max():.0f}, worst {y.tv_net.min():.0f}")
    P = S[S["pass"]].sort_values("ret_dd", ascending=False)
    print(f"\n=== PASS ({len(P)}) ranked by return / drawdown ===")
    print(P[cols + ["tv_net_slip2"]].head(20).to_string(index=False) if len(P) else "none")
