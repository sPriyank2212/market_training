"""Decode step 4: WHICH SIDE (CE vs PE) does AlphaEdge pick? Only card minutes; features from the bar before the card.

Per feature: accuracy of the best single sign rule ("CE when feature > 0", or "< 0"; thresholds at 0 so nothing is fitted),
and of the best threshold chosen on the other days (leave-one-day-out). Then a small leave-one-day-out logistic model on all
features. Baseline: the share of the more common side. Writes out/direction_features.csv.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
spec = importlib.util.spec_from_file_location("s3", HERE / "s3_timing.py")
s3 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s3)


def main() -> None:
    df, feats = s3.load()
    feats = [f for f in feats if not f.startswith("abs_")]
    d = df[(df.n_ce + df.n_pe) > 0].copy()
    d = d[(d.n_ce == 0) | (d.n_pe == 0)]                 # minutes with one side only
    d["ce"] = (d.n_ce > 0).astype(int)
    rows = []
    for sym, g in d.groupby("sym"):
        base = max(g.ce.mean(), 1 - g.ce.mean())
        for f in feats:
            x = g[f]
            if x.notna().sum() < 0.8 * len(g):
                continue
            med = x.median()
            for thr_name, thr in (("0", 0.0), ("median", med)):
                acc = ((x > thr).astype(int) == g.ce)[x.notna()].mean()
                rows.append(dict(sym=sym, feature=f, threshold=thr_name, acc=max(acc, 1 - acc),
                                 rule=f"CE when {f} {'>' if acc >= 0.5 else '<'} {thr_name}", base=base, n=len(g)))
    r = pd.DataFrame(rows)
    r.to_csv(OUT / "direction_features.csv", index=False)
    for sym, g in r[r.threshold == "0"].groupby("sym"):
        print(f"\n== {sym}: n={int(g.n.iloc[0])} card minutes, always-the-common-side baseline {g.base.iloc[0]:.0%}")
        print(g.sort_values("acc", ascending=False).head(12)[["rule", "acc"]].round(3).to_string(index=False))

    print("\n== leave-one-day-out logistic on all features (accuracy on held-out days)")
    for sym, g in d.groupby("sym"):
        pred = pd.Series(np.nan, index=g.index)
        cols = [f for f in feats if g[f].notna().mean() > 0.8 and f not in ("m", "dte")]
        for day in g.day.unique():
            tr, te = g[g.day != day], g[g.day == day]
            mu, sd = tr[cols].mean(), tr[cols].std().replace(0, 1)
            Xa = np.c_[np.ones(len(tr)), ((tr[cols] - mu) / sd).fillna(0).clip(-5, 5)]
            Xb = np.c_[np.ones(len(te)), ((te[cols] - mu) / sd).fillna(0).clip(-5, 5)]
            w = s3.fit_logit(Xa, tr.ce.to_numpy().astype(float), l2=20.0)
            pred[te.index] = (Xb @ w > 0).astype(int)
        acc = (pred == g.ce).mean()
        live = g.day.isin(["2026-12-16", "2026-12-17", "2026-12-18"])
        ema = ((g.ema5_20_bps > 0).astype(int) == g.ce)
        print(f"{sym}: model {acc:.0%} | EMA5-20 rule {ema.mean():.0%} | Dec live days: model {(pred == g.ce)[live].mean():.0%}, "
              f"EMA rule {ema[live].mean():.0%} (n={int(live.sum())})")


if __name__ == "__main__":
    main()
