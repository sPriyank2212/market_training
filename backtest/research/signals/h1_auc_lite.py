"""H1 step 1: single-feature separation of signal minutes from matched random minutes (AUC), fit days only,
with day-level bootstrap CI. AUC>0.5 => signals have HIGHER values than controls."""
from __future__ import annotations
import sys, numpy as np
from scipy.stats import rankdata
import pandas as pd

def auc(x_s, x_c):
    x = np.concatenate([x_s, x_c]); r = rankdata(x)
    n1, n0 = len(x_s), len(x_c)
    return (r[:n1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)

def auc_day_boot(df, col, B=300, seed=1):
    d = df[[col, "kind", "day"]].dropna(); days = d.day.unique()
    a = auc(d[d.kind == "signal"][col].values, d[d.kind == "control"][col].values)
    rng = np.random.default_rng(seed); bs = []
    grp = {k: v for k, v in d.groupby("day")}
    for _ in range(B):
        pick = rng.choice(days, size=len(days), replace=True)
        b = pd.concat([grp[k] for k in pick])
        s, c = b[b.kind == "signal"][col].values, b[b.kind == "control"][col].values
        if len(s) > 5 and len(c) > 5: bs.append(auc(s, c))
    return a, np.percentile(bs, 2.5), np.percentile(bs, 97.5), len(d[d.kind == "signal"])

