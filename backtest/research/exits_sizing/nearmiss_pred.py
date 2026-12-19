import warnings; warnings.filterwarnings("ignore")
import numpy as np, pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
pd.set_option("display.width", 200)
T = pd.read_csv("exports/decode/nearmiss_trades.csv")
t1 = 0.10
sgn = np.where(T.side == "CE", 1, -1)
# Population: trades that got within reach (MFE >= 6% = 60% of T1). Outcome: did it complete T1 (1) or reverse to the stop (0)?
P = T[T.mfe >= 0.6 * t1].copy(); sg = sgn[P.index]
P["done"] = (P.exit_reason != "SL").astype(int)
print("reached >=60% of T1:", len(P), "| went on to fill T1/T2:", P.done.mean().round(2), "| reversed to the stop:", (1 - P.done.mean()).round(2))
X = pd.DataFrame(index=P.index)
X["rsi15-50 (signed)"] = sg * (P.f_rsi15 - 50); X["rsi5-50"] = sg * (P.f_rsi5 - 50); X["rsi30-50"] = sg * (P.f_rsi30 - 50)
X["macd5"] = sg * P.f_macd5; X["macd15"] = sg * P.f_macd15; X["macd30"] = sg * P.f_macd30
X["vwap dist"] = sg * (P.f_close - P.f_vwap); X["ema f-s 15"] = sg * (P.f_ema_f15 - P.f_ema_s15); X["supertrend15"] = sg * P.f_st15
X["adx15"] = P.f_adx15; X["di15"] = sg * P.f_di15; X["atr5"] = P.f_atr5; X["atr15"] = P.f_atr15; X["bbw15"] = P.f_bbw15
X["pctb15 side"] = sg * (P.f_pctb15 - 0.5); X["stoch15 side"] = sg * (P.f_stoch15 - 50); X["relvol"] = P.f_relvol
X["burst/atr"] = P.sm5 / P.f_atr5; X["sm5"] = P.sm5; X["sm30"] = P.sm30; X["rng side"] = sg * (P.rng - 0.5)
X["minute"] = P.time.str[:2].astype(int) * 60 + P.time.str[3:].astype(int); X["entry premium"] = P.entry
X["bars to peak ~ held"] = P.bars_held
rows = []
for c in X:
    ok = X[c].notna()
    if ok.sum() < 100: continue
    f = {sp: roc_auc_score(P.done[ok & (P.split == sp)], X[c][ok & (P.split == sp)]) for sp in ("train", "val", "test") if P.done[ok & (P.split == sp)].nunique() == 2}
    rows.append(dict(feat=c, **f, all=roc_auc_score(P.done[ok], X[c][ok])))
R = pd.DataFrame(rows).set_index("feat"); R["stable"] = (np.sign(R.train - .5) == np.sign(R.val - .5)) & (np.sign(R.val - .5) == np.sign(R.test - .5))
print("\nAUC of each entry-time condition for 'completes T1' (vs 'reverses') among trades that got to 60%+ of T1; 0.5 = no information")
print(R.reindex(R["all"].sub(.5).abs().sort_values(ascending=False).index).round(3).head(12))
Xf = X.drop(columns=["bars to peak ~ held"]).fillna(X.median())
tr, te = P.split.isin(["train", "val"]), P.split == "test"
m = make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=2000)).fit(Xf[tr], P.done[tr])
print("\ncombined logit: train+val AUC %.3f (in-sample) -> test AUC %.3f" % (roc_auc_score(P.done[tr], m.predict_proba(Xf[tr])[:, 1]), roc_auc_score(P.done[te], m.predict_proba(Xf[te])[:, 1])))
# the all-trades question: can entry conditions predict reaching 60% at all?
A = T.copy(); sa = sgn[A.index]; A["near"] = (A.mfe >= .6 * t1).astype(int)
print("share of all trades reaching 60% of T1:", A.near.mean().round(2), "| by split", A.groupby("split").near.mean().round(2).to_dict(), "| by index", A.groupby("index").near.mean().round(2).to_dict())
print("\nhow the near-miss reversals are spread:")
rv = P[P.done == 0]
print(" by hour:", rv.groupby(rv.time.str[:2]).size().to_dict(), "of", P.groupby(P.time.str[:2]).size().to_dict())
print(" bars held before stop (median):", rv.bars_held.median(), "| completers:", P[P.done == 1].bars_held.median())
