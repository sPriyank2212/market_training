"""Stage 2 (run with sklearn venv, python -I): what do AlphaEdge signal bars look like vs the other bars of the same days?"""
import sys, warnings; warnings.filterwarnings("ignore")
import numpy as np, pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.tree import DecisionTreeClassifier, export_text
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
pd.set_option("display.width", 200); pd.set_option("display.max_rows", 200)
T = pd.read_csv("exports/decode/bars.csv"); T = T[(T.minute >= 9*60+20) & (T.minute <= 15*60+10)].reset_index(drop=True)
days = sorted(T.day.unique()); fit_days = days[:9]; val_days = days[9:]
print("days fit", fit_days[0], "..", fit_days[-1], "| val", val_days)
T["split"] = np.where(T.day.isin(fit_days), "fit", "val")
# direction-agnostic ("is something happening?") features
A = pd.DataFrame(index=T.index)
for c in ("m5", "m15", "m30", "m60", "body", "macd5", "macd15", "macd30", "vwap_dist_bp", "from_open_pct", "o_straddle_chg5", "o_iv_chg5", "o_iv_vs_open", "above_orh", "below_orl", "to_pdh", "to_pdl", "gap_pct"):
    A["abs_"+c] = T[c].abs()
for c in ("range5", "atr5", "atr15", "atr30", "relvol", "adx15", "bbw15", "rng", "minute", "vix", "o_iv", "o_skew", "o_straddle_pct", "o_vol_chg5", "o_oi_chg5", "o_pcr_oi", "stoch15", "pctb15"):
    A[c] = T[c]
A["dist_mid"] = (T.rng-0.5).abs(); A["abs_rsi5"] = (T.rsi5-50).abs(); A["abs_rsi15"] = (T.rsi15-50).abs(); A["abs_rsi30"] = (T.rsi30-50).abs()
A["burst_atr"] = T.m5.abs()/T.atr5; A["burst_atr15"] = T.m15.abs()/T.atr15
A["abs_ema_f15"] = T.ema_f15.abs(); A["abs_ema_s15"] = T.ema_s15.abs()
A["abs_di"] = T.di15.abs() if "di15" in T else np.nan
def auc(y, x):
    m = x.notna()
    if m.sum() < 30 or y[m].nunique() < 2: return np.nan
    return roc_auc_score(y[m], x[m])
rows = []
for sym in ("NIFTY", "SENSEX"):
    for name in A.columns:
        r = {"sym": sym, "feat": name}
        for sp in ("fit", "val", "all"):
            m = (T.sym == sym) & ((T.split == sp) if sp != "all" else True)
            r[sp] = auc(T.sig[m], A.loc[m, name])
        rows.append(r)
R = pd.DataFrame(rows); R["strength"] = (R["all"]-0.5).abs()
R["stable"] = np.sign(R.fit-0.5) == np.sign(R.val-0.5)
print("\n=== WHEN: single-feature AUC (signal bar vs other bars). 0.5 = no information ===")
for sym in ("NIFTY", "SENSEX"):
    x = R[R.sym == sym].sort_values("strength", ascending=False).head(14)
    print(sym, "\n", x[["feat", "fit", "val", "all", "stable"]].round(3).to_string(index=False))
R.to_csv("exports/decode/timing_auc.csv", index=False)
# minute-in-5 of card times & hour profile
print("\nsignals per hour (share) vs bars per hour (share)")
h = (T.minute//60); print(pd.DataFrame({"sig": T[T.sig == 1].groupby(h).size()/T.sig.sum(), "bars": T.groupby(h).size()/len(T)}).round(3).T)
print("\nP(signal on a bar) by sym:", T.groupby("sym").sig.mean().round(3).to_dict())
# multi-feature models, leave-day-out-like: train fit-days, test val-days
feats = [c for c in A.columns if A[c].notna().mean() > 0.9]
X = A[feats].fillna(A[feats].median())
print("\n=== WHEN: combined models, trained on fit days, scored on val days ===")
for sym in ("NIFTY", "SENSEX", "BOTH"):
    msk = (T.sym == sym) if sym != "BOTH" else pd.Series(True, index=T.index)
    tr, te = msk & (T.split == "fit"), msk & (T.split == "val")
    for nm, mdl in (("logit", make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=2000))), ("tree d3", DecisionTreeClassifier(max_depth=3, min_samples_leaf=15, random_state=0)),
                    ("gboost", GradientBoostingClassifier(n_estimators=150, max_depth=3, learning_rate=0.05, subsample=0.8, random_state=0))):
        mdl.fit(X[tr], T.sig[tr]); p = mdl.predict_proba(X[te])[:, 1]
        print(f"{sym:7s} {nm:8s} val AUC {roc_auc_score(T.sig[te], p):.3f}  (train {roc_auc_score(T.sig[tr], mdl.predict_proba(X[tr])[:,1]):.3f})")
tr = T.split == "fit"
t = DecisionTreeClassifier(max_depth=3, min_samples_leaf=20, class_weight="balanced", random_state=0).fit(X[tr], T.sig[tr])
print("\ntree (balanced) rules, both indices, fit days:\n", export_text(t, feature_names=feats, show_weights=True))
# precision at the engine's own frequency (top-k per day) using gboost
g = GradientBoostingClassifier(n_estimators=150, max_depth=3, learning_rate=0.05, subsample=0.8, random_state=0).fit(X[tr], T.sig[tr])
te = T.split == "val"; sc = pd.Series(g.predict_proba(X[te])[:, 1], index=T.index[te])
hit = tot = base = 0
for (d, s), ix in T[te].groupby(["day", "sym"]).groups.items():
    k = int(T.loc[ix, "sig"].sum()); 
    if k == 0: continue
    top = sc[ix].nlargest(k).index; hit += T.sig[top].sum(); tot += k; base += k/len(ix)
print(f"top-k-per-day precision on val (k = engine's own count per day/index): {hit/tot:.2f} vs random {base/ len([1 for _ in T[te].groupby(['day','sym']) ]):.2f}")
imp = pd.Series(g.feature_importances_, feats).sort_values(ascending=False).head(12); print("gboost importances\n", imp.round(3).to_string())
# ---------- WHICH SIDE
S = T[T.sig == 1].copy(); S = S[S.sig_side != 0]
side = S.sig_side
D = {"m5": S.m5, "m15": S.m15, "m30": S.m30, "m60": S.m60, "from_open": S.from_open_pct, "vwap": S.vwap_dist_bp, "macd5": S.macd5, "macd15": S.macd15, "macd30": S.macd30,
     "rsi5-50": S.rsi5-50, "rsi15-50": S.rsi15-50, "rsi30-50": S.rsi30-50, "ema_f15": S.ema_f15, "ema_s15": S.ema_s15, "di15": S.di15 if "di15" in S else np.nan, "supertrend15": S.st15,
     "stoch15-50": S.stoch15-50, "pctb15-.5": S.pctb15-0.5, "gap": S.gap_pct, "vs_prev_close": S.close-S.pdc, "rng-.5": S.rng-0.5, "above_OR_mid": S.close-(S.or_hi+S.or_lo)/2,
     "prev bar body": S.body, "opt skew(PE-CE iv)": S.o_skew, "pcr_oi-1": S.o_pcr_oi-1}
print("\n=== WHICH SIDE: agreement of sign(indicator) with CE(+)/PE(-) on the", len(S), "signal bars; CE share =", round((side == 1).mean(), 3), "===")
res = []
for k, v in D.items():
    for sym in ("NIFTY", "SENSEX"):
        m = (S.sym == sym) & v.notna() & (v != 0)
        if m.sum() < 20: continue
        ag = (np.sign(v[m]) == side[m]); res.append((k, sym, int(m.sum()), ag.mean(), ag[S.split[m] == "fit"].mean(), ag[S.split[m] == "val"].mean()))
print(pd.DataFrame(res, columns=["indicator", "sym", "n", "agree_all", "fit", "val"]).pivot(index="indicator", columns="sym", values=["agree_all", "val"]).round(2).sort_values(("agree_all", "NIFTY"), ascending=False).to_string())
# side model
Xs = pd.DataFrame(D).fillna(0); trs, tes = S.split == "fit", S.split == "val"
for nm, mdl in (("logit", make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=2000))), ("tree d2", DecisionTreeClassifier(max_depth=2, min_samples_leaf=10, random_state=0))):
    mdl.fit(Xs[trs], side[trs]); print(nm, "side accuracy val", round(mdl.score(Xs[tes], side[tes]), 3), "| always-majority", round(max((side[tes] == 1).mean(), (side[tes] == -1).mean()), 3))
