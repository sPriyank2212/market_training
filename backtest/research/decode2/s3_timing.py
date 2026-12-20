"""Decode step 3: WHEN does AlphaEdge fire? Card minutes vs all other minutes, per index.

Features are taken from the bar BEFORE the card minute (lag 1: fully known when the card went out), so nothing here can
peek at the card's own minute. Per feature: AUC raw, and AUC within 30-minute time buckets (removes "more cards early").
Then leave-one-day-out gradient boosting: time-of-day only vs time + all features. Writes out/timing_features.csv.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd


def roc_auc_score(y, s) -> float:
    """Rank AUC (ties averaged): chance a random positive scores above a random negative."""
    y, s = np.asarray(y), pd.Series(np.asarray(s, dtype=float)).rank().to_numpy()
    n1 = y.sum(); n0 = len(y) - n1
    return float((s[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def fit_logit(X: np.ndarray, y: np.ndarray, l2: float = 1.0, iters: int = 300) -> np.ndarray:
    """L2 logistic regression by Newton steps; X already standardised, column 0 = intercept."""
    w = np.zeros(X.shape[1])
    R = np.eye(X.shape[1]) * l2
    R[0, 0] = 0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-X @ w))
        g = X.T @ (p - y) + R @ w
        H = (X * (p * (1 - p))[:, None]).T @ X + R
        step = np.linalg.solve(H, g)
        w -= step
        if np.abs(step).max() < 1e-6:
            break
    return w


def design(tr: pd.DataFrame, te: pd.DataFrame, cols: list[str]) -> tuple[np.ndarray, np.ndarray]:
    """Standardise on the training days; time of day enters as a spline-ish basis (hour buckets)."""
    def basis(d):
        B = pd.DataFrame({f"t{i}": (d.m // 30 == i).astype(float) for i in range(12)}, index=d.index)
        B["dte0"] = (d.dte == 0).astype(float); B["dte1"] = (d.dte == 1).astype(float)
        return B
    A, Bt = basis(tr), basis(te)
    if cols:
        mu, sd = tr[cols].mean(), tr[cols].std().replace(0, 1)
        A = A.join(((tr[cols] - mu) / sd).fillna(0).clip(-5, 5))
        Bt = Bt.join(((te[cols] - mu) / sd).fillna(0).clip(-5, 5))
    return np.c_[np.ones(len(A)), A.to_numpy()], np.c_[np.ones(len(Bt)), Bt.to_numpy()]

OUT = Path(__file__).resolve().parent / "out"
META = {"day", "sym", "m", "n_cards", "n_ce", "n_pe", "spot", "atm_CE", "atm_PE", "oi_CE", "oi_PE", "vol_CE", "vol_PE", "straddle"}


def load() -> tuple[pd.DataFrame, list[str]]:
    df = pd.read_pickle(OUT / "minute_features.pkl")
    feats = [c for c in df.columns if c not in META]
    df[feats] = df[feats].astype(float)
    lag = df.groupby(["day", "sym"])[feats].shift(1)
    df[feats] = lag
    signed = [c for c in feats if any(t in c for t in ("ret", "ema", "macd", "vwap", "bps")) and "dist" not in c and "to_" not in c]
    for c in signed:
        df[f"abs_{c}"] = df[c].abs()
    feats += [f"abs_{c}" for c in signed]
    df["y"] = (df.n_cards > 0).astype(int)
    df = df[(df.m >= 2) & (df.m <= 358)]   # cards are only published 09:17-15:13
    return df, feats


def bucket_auc(d: pd.DataFrame, f: str) -> float:
    """AUC of the feature's rank within its day x 30-min bucket (time-of-day and day level removed)."""
    g = d.groupby(["day", d.m // 30])[f].rank(pct=True)
    ok = g.notna()
    if d.y[ok].nunique() < 2:
        return np.nan
    return roc_auc_score(d.y[ok], g[ok])


def main() -> None:
    df, feats = load()
    rows = []
    for sym, d in df.groupby("sym"):
        for f in feats:
            ok = d[f].notna()
            if ok.sum() < 500 or d.y[ok].nunique() < 2:
                continue
            rows.append(dict(sym=sym, feature=f, auc=roc_auc_score(d.y[ok], d[f][ok]), auc_in_time=bucket_auc(d, f)))
    r = pd.DataFrame(rows)
    r["edge"] = (r.auc_in_time - 0.5).abs()
    r.to_csv(OUT / "timing_features.csv", index=False)
    for sym, g in r.groupby("sym"):
        print(f"\n== {sym}: top features once time of day is removed (0.5 = no information)")
        print(g.sort_values("edge", ascending=False).head(12)[["feature", "auc", "auc_in_time"]].round(3).to_string(index=False))

    print("\n== leave-one-day-out model (AUC on the held-out day, card minute vs others)")
    for sym, d in df.groupby("sym"):
        res = {}
        for name, cols in (("time only", []), ("time + all features", feats)):
            preds = pd.Series(np.nan, index=d.index)
            for day in d.day.unique():
                tr, te = d[d.day != day], d[d.day == day]
                Xa, Xb = design(tr, te, cols)
                w = fit_logit(Xa, tr.y.to_numpy().astype(float), l2=30.0)
                preds[te.index] = Xb @ w
            res[name] = roc_auc_score(d.y, preds)
            # per-day AUC on the three complete live days
            live = d.day.isin(["2026-12-16", "2026-12-17", "2026-12-18"])
            res[name + " (Dec live days)"] = roc_auc_score(d.y[live], preds[live])
        print(sym, {k: round(v, 3) for k, v in res.items()}, "| card minutes:", int(d.y.sum()), "of", len(d))


if __name__ == "__main__":
    main()
