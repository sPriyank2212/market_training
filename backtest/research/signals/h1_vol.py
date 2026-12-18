"""Does VOLATILITY (not clock time) explain when the engine fires? Every minute of every signal-day/index is a row; label = a signal fired in
that minute. Leave-one-day-out (LODO) AUC for: time only, volatility only (realised vol, range, ATR ratio, IV level/change, IV-RV, vol expansion),
volatility + dte, everything. Plus day-level: signals/day vs that day's realised vol and IV."""
import numpy as np, warnings; warnings.filterwarnings("ignore")
from load import *
from h1_iv import ivfeat
from h1_auc_lite import auc
from sklearn.ensemble import HistGradientBoostingClassifier as GB
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline

S = signals(); S = S[S.t.notna() & (S.excl == "")]
rows = []
for (sym, day), g in S.groupby(["idx", "day"]):
    r = ivfeat(sym, day)
    if r is None: continue
    F, L = r; sp = L.groupby("ts").spot.first(); F = F.copy()
    ret = np.log(sp).diff()
    for n in (5, 15, 30, 60): F[f"rv{n}"] = ret.rolling(n).std() * np.sqrt(375 * 252)
    F["rv_ratio5_30"] = F.rv5 / F.rv30; F["rv_ratio15_60"] = F.rv15 / F.rv60
    h = sp.rolling(5).max(); l = sp.rolling(5).min(); F["rng5"] = (h - l) / sp * 1e4
    h = sp.rolling(15).max(); l = sp.rolling(15).min(); F["rng15"] = (h - l) / sp * 1e4
    F["rng5_x"] = F.rng5 / (F.rng15.rolling(60, min_periods=15).mean().shift(1))
    F["dayrng"] = (sp.cummax() - sp.cummin()) / sp * 1e4
    F["absret1"] = ret.abs() * 1e4; F["absret_x"] = F.absret1 / (F.absret1.rolling(30, min_periods=10).mean().shift(1))
    F["vol_of_vol"] = F.rv15.rolling(30, min_periods=10).std()
    F = F.shift(1)                                         # last CLOSED bar when minute t is shown
    tt = F.index; F["tod"] = tt.hour * 60 + tt.minute
    F = F[(F.tod >= 9 * 60 + 16) & (F.tod <= 15 * 60 + 25)]
    n_by_min = g.t.dt.floor("min").value_counts()
    F["y"] = F.index.map(lambda t: 1 if t in n_by_min.index else 0)
    exp = pd.Timestamp(g.expiry.iloc[0]); F["dte"] = (exp - pd.Timestamp(day)).days
    F["idx"], F["day"], F["split"] = sym, day, ("val" if day in VALID_DAYS else "fit")
    rows.append(F.reset_index(drop=True))
D = pd.concat(rows, ignore_index=True)
VOL = ["rv5", "rv15", "rv30", "rv60", "rv_ratio5_30", "rv_ratio15_60", "rng5", "rng15", "rng5_x", "dayrng", "absret1", "absret_x", "vol_of_vol"]
IV = ["atm_iv", "ivchg3", "ivchg15", "iv_z60", "ivrv15", "ivrv30", "iv_dayrank"]
sets = {"time only": ["tod"], "volatility (spot)": VOL, "IV features": IV, "vol + IV": VOL + IV, "vol + IV + dte": VOL + IV + ["dte"],
        "time + vol + IV + dte": ["tod"] + VOL + IV + ["dte"]}
def lodo(df, cols, model):
    p = pd.Series(np.nan, index=df.index)
    for d in df.day.unique():
        tr, te = df[df.day != d], df[df.day == d]
        m = model(); m.fit(tr[cols].fillna(tr[cols].median()), tr.y)
        p[te.index] = m.predict_proba(te[cols].fillna(tr[cols].median()))[:, 1]
    return auc(p[df.y == 1].values, p[df.y == 0].values)
print("rows", len(D), "signal minutes", int(D.y.sum()))
for sym in ("NIFTY", "SENSEX"):
    d = D[D.idx == sym].reset_index(drop=True); print(f"\n== {sym}: {int(d.y.sum())} signal-minutes over {d.day.nunique()} days (LODO AUC)")
    for k, c in sets.items():
        print(f"  {k:24s} logistic {lodo(d, c, lambda: make_pipeline(StandardScaler(), LogisticRegression(C=.3, max_iter=500))):.3f}   GB {lodo(d, c, lambda: GB(max_depth=3, max_iter=80, learning_rate=.05)):.3f}")
# day-level: does signals per day follow that day's volatility?
dd = D.groupby(["idx", "day"]).agg(n=("y", "sum"), rv=("rv30", "mean"), iv=("atm_iv", "mean"), dayrng=("dayrng", "max"), dte=("dte", "first")).reset_index()
print("\nDay-level (index-days):"); print(dd.round(3).to_string(index=False))
for sym in ("NIFTY", "SENSEX"):
    x = dd[dd.idx == sym]; print(sym, "corr(n signals, rv) %.2f  iv %.2f  dayrange %.2f  dte %.2f" % tuple(x.n.corr(x[c]) for c in ("rv", "iv", "dayrng", "dte")), "(n=%d)" % len(x))
# within-day: signal rate by quintile of RV, controlling nothing
D["rvq"] = D.groupby("idx").rv15.transform(lambda s: pd.qcut(s, 5, labels=False, duplicates="drop"))
print("\nSignals per 100 minutes by 15-min realised-vol quintile (0=low):"); print((D.groupby(["idx", "rvq"]).y.mean() * 100).round(2).unstack().to_string())
D["todb"] = pd.cut(D.tod, [0, 600, 660, 720, 780, 840, 900]); print("\nby time bucket:"); print((D.groupby(["idx", "todb"]).y.mean() * 100).round(2).unstack().to_string())
# vol effect AFTER removing time: rate by rv quintile within time bucket
D["rvq_in_t"] = D.groupby(["idx", "todb"]).rv15.transform(lambda s: pd.qcut(s, 3, labels=False, duplicates="drop"))
print("\nRate per 100 min by rv tercile WITHIN time bucket (time held fixed):"); print((D.groupby(["idx", "rvq_in_t"]).y.mean() * 100).round(2).unstack().to_string())
D.to_csv(OUT / "h1_vol_table.csv", index=False)
