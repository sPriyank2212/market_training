"""Fit the two-layer model on the HISTORIC days (<= 2026-11-13) and export backtest/models/two_layer_v1.json (plain coefficients; the live
venv has no scikit-learn).  Uses the live feature code (backtest/two_layer_model.py) on the cached ATM (k=0, nearest weekly) option files, so
training and serving are identical.  Prints a leave-one-day-out sanity check to compare with research/signals/two_layer.py.
usage (scikit-learn env): python train_two_layer.py [--through 2026-11-13]"""
import json, sys, numpy as np, pandas as pd, warnings; warnings.filterwarnings("ignore")
from load import *
sys.path.insert(0, str(BT))
import two_layer_model as TL
from h1_auc_lite import auc
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline

THROUGH = sys.argv[sys.argv.index("--through") + 1] if "--through" in sys.argv else "2026-11-13"
known = TL.known_expiries(SIGNALS_XLSX)
S = signals(); S = S[S.t.notna() & (S.excl == "") & S.day.map(lambda d: isinstance(d, str) and d <= THROUGH)]
days = sorted(S.day.unique())

def atm_from_cache(sym, day):
    ce, pe = option(sym, day, 1, "CE", 0), option(sym, day, 1, "PE", 0)
    if ce.empty: return None
    f = lambda o: o.iv.where(o.iv > 1) / 100
    return pd.DataFrame({"spot": ce.spot.combine_first(pe.spot), "ce_iv": f(ce), "pe_iv": f(pe)}).sort_index()

rows, grid = [], []
for day in days:
    dte = TL.dte_pair(pd.Timestamp(day).date(), known)
    for sym in TL.SYMS:
        g = S[(S.idx == sym) & (S.day == day)]
        A = atm_from_cache(sym, day)
        if A is None: continue
        F = TL.minute_features(A.spot, A.ce_iv, A.pe_iv)
        F = F.assign(T=F.index, y=F.index.isin(set(pd.DatetimeIndex(list(g.t)).floor("min"))).astype(int), idx=sym, day=day, dte=dte[sym], dte_o=dte["SENSEX" if sym == "NIFTY" else "NIFTY"])
        rows.append(F.reset_index(drop=True)); grid.append(dict(idx=sym, day=day, n=len(g), dte=dte[sym], dte_o=F.dte_o.iloc[0]))
M, D = pd.concat(rows, ignore_index=True), pd.DataFrame(grid)

def share_X(d):
    dn, ds = np.where(d.idx == "NIFTY", d.dte, d.dte_o), np.where(d.idx == "SENSEX", d.dte, d.dte_o)
    return np.c_[dn == 0, ds == 0, np.minimum(dn, 7) - np.minimum(ds, 7)].astype(float)
def l1_fit(d):
    m = LogisticRegression(C=1.0).fit(share_X(d), (d.idx == "NIFTY").astype(int), sample_weight=d.n.clip(lower=1e-3))
    return dict(total=float(d.groupby("day").n.sum().mean()), coef=m.coef_[0].tolist(), intercept=float(m.intercept_[0]))
def l1_pred(spec, d):
    pn = 1 / (1 + np.exp(-(share_X(d) @ np.array(spec["coef"]) + spec["intercept"])))
    return np.where(d.idx == "NIFTY", spec["total"] * pn, spec["total"] * (1 - pn))
def l1_oof(d):
    p = pd.Series(np.nan, index=d.index)
    for day in d.day.unique(): p[d.day == day] = l1_pred(l1_fit(d[d.day != day]), d[d.day == day])
    return p
def l2_fit(Mtr, nh):
    X = Mtr[TL.L2_FEATURES[:-1]].assign(logN=np.log(np.maximum(nh, .5))); med = X.median()
    m = make_pipeline(StandardScaler(), LogisticRegression(C=.3, max_iter=1000)).fit(X.fillna(med), Mtr.y)
    sc, lr = m.steps[0][1], m.steps[1][1]
    return dict(median=med.to_dict(), mean=sc.mean_.tolist(), scale=sc.scale_.tolist(), coef=lr.coef_[0].tolist(), intercept=float(lr.intercept_[0]), features=TL.L2_FEATURES)
def nh_rows(Mx, Dx, p): m = {(r.idx, r.day): p[i] for i, r in Dx.iterrows()}; return np.array([m[(a, b)] for a, b in zip(Mx.idx, Mx.day)])

# ---- sanity: nested leave-one-day-out
oofN = l1_oof(D); print(f"layer 1 LODO count MAE {np.abs(oofN - D.n).mean():.2f}  corr {oofN.corr(D.n):.2f}   (research run: 2.40 / 0.94)")
pm = pd.Series(np.nan, index=M.index)
for day in sorted(M.day.unique()):
    tr_d, te_d = D[D.day != day].reset_index(drop=True), D[D.day == day].reset_index(drop=True)
    spec1 = l1_fit(tr_d); oof_tr = l1_oof(tr_d); Mtr, Mte = M[M.day != day], M[M.day == day]
    spec2 = l2_fit(Mtr, nh_rows(Mtr, tr_d, oof_tr))
    nh_te = nh_rows(Mte, te_d, l1_pred(spec1, te_d))
    model = TL.TwoLayerModel(dict(l1=spec1, l2=spec2))
    for (sym), g in Mte.groupby("idx"):
        pm[g.index] = model.hazard(g.set_index("T"), model.n_expected(sym, {"NIFTY": int(g.dte.iloc[0]) if sym == "NIFTY" else int(g.dte_o.iloc[0]), "SENSEX": int(g.dte.iloc[0]) if sym == "SENSEX" else int(g.dte_o.iloc[0])})).values
for sym in TL.SYMS:
    k = (M.idx == sym).values; print(f"{sym}: minute AUC {auc(pm[k & (M.y == 1).values].values, pm[k & (M.y == 0).values].values):.3f}   (research run: NIFTY 0.668 / SENSEX 0.752)")

# ---- final fit on all historic days, export
spec1 = l1_fit(D); spec2 = l2_fit(M, nh_rows(M, D, l1_oof(D)))
out = dict(version="v1", trained_through=THROUGH, days=len(days), signals=int(M.y.sum()), l1=spec1, l2=spec2)
p = BT / "models"; p.mkdir(exist_ok=True); (p / "two_layer_v1.json").write_text(json.dumps(out, indent=1))
print("wrote", p / "two_layer_v1.json", "| L1 total/day %.1f coef %s | L2 %d features" % (spec1["total"], np.round(spec1["coef"], 2), len(spec2["features"])))
