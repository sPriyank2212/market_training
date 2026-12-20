"""Strategy step 8b: walk-forward entry model on every feature. Fixed before any result was seen:

  each month M from the first one with >= 60 earlier days: learn only from days before M, then trade M blind.
  model   ridge regression of a trade's net rupees (clipped at +-4000) on all features, each given as a standardised value plus
          4 quantile-bin flags (cut points from the training days), so a feature can matter in a non-straight-line way
  entry   take a candidate (CE or PE, Rs 160 strike, at the close of minute d) when its predicted net is above both 0 and the
          98th percentile of the training days' predictions; at most 3 open; exits as in s8_build (8x / 6x option range)
Also reported, not picked from: the 95th / 99th percentile cut, a straight-line-only model, and the s7 lead rule (trend side,
5-min move >= 25 bps with the trade, option above its VWAP, up to 3 open). Writes out/s8_walk_*.csv.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("s8b", HERE / "s8_build.py")
s8 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s8)
s6 = s8.s6
OUT = HERE / "out"
META = {"day", "net", "gross", "exit_bar", "why", "strike", "entry"}
LAM = 300.0
CLIP = 4000.0
MIN_TRAIN_DAYS = 60


def design(tr: pd.DataFrame, te: pd.DataFrame, cols: list[str], bins: bool):
    med = tr[cols].median()
    A, B = tr[cols].fillna(med), te[cols].fillna(med)
    mu, sd = A.mean(), A.std().replace(0, 1)
    XA, XB = [((A - mu) / sd).clip(-5, 5).to_numpy()], [((B - mu) / sd).clip(-5, 5).to_numpy()]
    if bins:
        q = A.quantile([0.2, 0.4, 0.6, 0.8])
        for k in range(4):
            XA.append((A.to_numpy() > q.iloc[k].to_numpy()).astype(float))
            XB.append((B.to_numpy() > q.iloc[k].to_numpy()).astype(float))
    XA, XB = np.hstack(XA), np.hstack(XB)
    m2 = XA.mean(0)
    return np.c_[np.ones(len(XA)), XA - m2], np.c_[np.ones(len(XB)), XB - m2]


def ridge(X, y, lam):
    R = np.eye(X.shape[1]) * lam
    R[0, 0] = 0
    return np.linalg.solve(X.T @ X + R, X.T @ y)


def main(sym="NIFTY") -> None:
    c = pd.read_pickle(OUT / f"s8_cands_{sym}.pkl").sort_values(["day", "d", "side"]).reset_index(drop=True)
    cols = [k for k in c.columns if k not in META and pd.api.types.is_numeric_dtype(c[k])]
    c[cols] = c[cols].astype(float).replace([np.inf, -np.inf], np.nan)
    c["month"] = c.day.str[:7]
    days = sorted(c.day.unique())
    months = sorted(c.month.unique())
    print(f"{len(c)} candidates on {len(days)} days, {len(cols)} features; all candidates: win {np.mean(c.net > 0):.0%}, "
          f"avg net {c.net.mean():+.0f}")
    variants = {"binned, 98th pct (main)": (True, 0.98), "binned, 95th pct": (True, 0.95), "binned, 99th pct": (True, 0.99),
                "straight-line, 98th pct": (False, 0.98)}
    scores = {v: pd.Series(np.nan, index=c.index) for v in ("binned", "linear")}
    thr = {v: {} for v in variants}
    traded_months = []
    for M in months:
        te = c.month == M
        tr = c.day < c[te].day.min()
        if c[tr].day.nunique() < MIN_TRAIN_DAYS:
            continue
        traded_months.append(M)
        y = c.net[tr].clip(-CLIP, CLIP).to_numpy()
        for kind, b in (("binned", True), ("linear", False)):
            XA, XB = design(c[tr], c[te], cols, b)
            w = ridge(XA, y, LAM)
            pa = XA @ w
            scores[kind][te] = XB @ w
            for v, (bb, q) in variants.items():
                if bb == b:
                    thr[v][M] = max(0.0, float(np.quantile(pa, q)))
        print(f"  {M}: trained on {c[tr].day.nunique()} days", flush=True)
    live = c.month.isin(traded_months)
    rows, ledgers = [], {}
    tdays = sorted(c[live].day.unique())
    for v, (b, q) in variants.items():
        s = scores["binned" if b else "linear"]
        t_ = c.month.map(thr[v]).astype(float)
        ok = (live & (s > t_)).to_numpy()
        led = s6.simulate(c, ok, c.net.to_numpy(), c.gross.to_numpy(), c.exit_bar.to_numpy(), 3)
        ledgers[v] = led
        rows.append(dict(setting=v, **s6.stats(led, tdays)))
    lead = (live & (np.sign(c.i_ema5_20_bps) == c.side) & (c.w_ret5_bps >= 25) & (c.opt_vwap > 0)).to_numpy()
    led = s6.simulate(c, lead, c.net.to_numpy(), c.gross.to_numpy(), c.exit_bar.to_numpy(), 3)
    ledgers["s7 lead rule (no model)"] = led
    rows.append(dict(setting="s7 lead rule (no model)", **s6.stats(led, tdays)))
    R = pd.DataFrame(rows)
    R.to_csv(OUT / f"s8_walk_summary_{sym}.csv", index=False)
    print(f"\nwalk-forward months {traded_months[0]}..{traded_months[-1]} ({len(tdays)} trading days), net of all costs, 1 lot:")
    print(R.to_string(index=False))
    mon = pd.DataFrame({k: v.assign(month=v.day.str[:7]).groupby("month").net.sum() for k, v in ledgers.items()}).reindex(traded_months)
    print("\nby month (Rs thousands):")
    print((mon.fillna(0) / 1000).round(1).to_string())
    for k, v in ledgers.items():
        v.to_csv(OUT / f"s8_walk_trades_{sym}_{k.split(',')[0].split(' ')[0]}_{k[-14:].replace(' ', '_').replace('(', '').replace(')', '')}.csv", index=False)
    # what the model leans on (straight-line model on every day, standardised coefficients): for reading only
    XA, _ = design(c, c.iloc[:1], cols, False)
    w = ridge(XA, c.net.clip(-CLIP, CLIP).to_numpy(), LAM)
    imp = pd.Series(w[1:], index=cols).sort_values(key=np.abs, ascending=False)
    print("\nstrongest features (rupees per 1 standard deviation, + favours the trade):")
    print(imp.head(15).round(1).to_string())


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "NIFTY")
