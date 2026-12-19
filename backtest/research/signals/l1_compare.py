"""Layer-1 spec comparison on the 11 HISTORIC days only (leave-one-day-out). Dec 16/17 are not used for selection."""
import numpy as np, pandas as pd, warnings; warnings.filterwarnings("ignore")
from two_layer import *
p = OUT / "l1_days.csv"
p = OUT / "l1_grid_hist.csv"
if not p.exists():
    S0 = signals(); days = sorted(d for d in S0.day.dropna().unique() if isinstance(d, str) and d <= HIST_END); day_grid(days).to_csv(p, index=False)
D = pd.read_csv(p)
def add_other(D):
    o = D.rename(columns={"idx": "oidx", "dte": "dte_o", "iv_open": "iv_o", "n": "n_o"})[["oidx", "day", "dte_o", "iv_o", "n_o"]]
    D = D.assign(oidx=np.where(D.idx == "NIFTY", "SENSEX", "NIFTY")).merge(o, on=["oidx", "day"], how="left")
    return D
print(D[["idx", "day", "n", "dte", "dte_o", "n_o"]].query("idx=='NIFTY'").assign(tot=lambda x: x.n + x.n_o).to_string(index=False))
sd = lambda d: (d.idx == "SENSEX").astype(float)
SPECS = {
 "A current (dte0, dte<=1, iv, sensex)": lambda d: np.c_[d.dte == 0, d.dte <= 1, np.log(d.iv_open), sd(d)],
 "B own_exp0, other_exp0, iv, sensex":   lambda d: np.c_[d.dte == 0, d.dte_o == 0, np.log(d.iv_open), sd(d)],
 "C B + own<=1 + other<=1":              lambda d: np.c_[d.dte == 0, d.dte_o == 0, d.dte <= 1, d.dte_o <= 1, np.log(d.iv_open), sd(d)],
 "D own_exp0, other_exp0, sensex (no iv)": lambda d: np.c_[d.dte == 0, d.dte_o == 0, sd(d)],
 "E own-minus-other dte (capped 7), sensex": lambda d: np.c_[np.minimum(d.dte, 7) - np.minimum(d.dte_o, 7), sd(d)],
 "F B + dte-gap (capped)":               lambda d: np.c_[d.dte == 0, d.dte_o == 0, np.minimum(d.dte, 7) - np.minimum(d.dte_o, 7), sd(d)],
}
def poisson_loo(D, X, alpha=.5):
    p = pd.Series(np.nan, index=D.index)
    for day in D.day.unique():
        tr, te = D.day != day, D.day == day
        m = make_pipeline(StandardScaler(), PoissonRegressor(alpha=alpha, max_iter=1000)).fit(X[tr], D.n[tr]); p[te] = m.predict(X[te])
    return p
def structural_loo(D, feat):
    p = pd.Series(np.nan, index=D.index)
    for day in D.day.unique():
        tr, te = D[D.day != day], D[D.day == day]
        tot = tr.groupby("day").n.sum().mean()
        Xs = feat(tr); y = (tr.idx == "NIFTY").astype(int); m = LogisticRegression(C=1.0).fit(Xs, y, sample_weight=tr.n)
        pn = m.predict_proba(feat(te))[:, 1]; p[te.index] = np.where(te.idx == "NIFTY", tot * pn, tot * (1 - pn))
    return p
base = pd.Series(np.nan, index=D.index)
for day in D.day.unique():
    tr, te = D[D.day != day], D[D.day == day]; base[te.index] = te.idx.map(tr.groupby("idx").n.mean())
rows = [("baseline per-index mean", base)]
for k, f in SPECS.items(): rows.append((f"Poisson {k}", poisson_loo(D, f(D).astype(float))))
# structural: total * NIFTY share; share features use NIFTY-vs-SENSEX expiry state of the DAY (row-wise, whichever index the row is)
sh = lambda d: np.c_[np.where(d.idx == "NIFTY", d.dte, d.dte_o) == 0, np.where(d.idx == "SENSEX", d.dte, d.dte_o) == 0,
                     np.minimum(np.where(d.idx == "NIFTY", d.dte, d.dte_o), 7) - np.minimum(np.where(d.idx == "SENSEX", d.dte, d.dte_o), 7)].astype(float)
rows.append(("Structural total x share(exp flags + gap)", structural_loo(D, sh)))
sh2 = lambda d: sh(d)[:, :2]
rows.append(("Structural total x share(exp flags)", structural_loo(D, sh2)))
print("\nLeave-one-day-out, 21 index-days:")
for name, p_ in rows:
    e = (p_ - D.n).abs(); ex = D.n.sub(p_).abs()[(D.dte == 0)].mean(); nx = D.n.sub(p_).abs()[D.dte != 0].mean()
    print(f"  {name:46s} MAE {e.mean():5.2f}  | own-expiry days {ex:5.2f}  other days {nx:5.2f}  corr {p_.corr(D.n):.2f}")
