"""H1 (IV as a trigger): does implied-vol behaviour (ATM IV level / change / z-score / day-rank, call-put IV spread, skew,
IV minus realised vol, the signalled contract's IV vs ATM) separate signal minutes from the SAME matched random minutes as h1_table?
Decision bar = last closed 1-min bar (T-1). Fit days with day-bootstrap CI, then validation days. Nearest weekly (code 1) ladder."""
import numpy as np
from load import *
from h1_auc_lite import auc, auc_day_boot
SEED, NCTRL, WIN, EXCL = 20261116, 20, 45, 2
from scipy.stats import rankdata

def ladder(sym, day):
    parts = []
    for side in ("CE", "PE"):
        for k in range(-10, 11):
            o = option(sym, day, 1, side, k)
            if len(o): parts.append(o[["strike", "iv", "spot"]].assign(side=side))
    if not parts: return None
    L = pd.concat(parts); L["iv"] = L.iv.where(L.iv > 1) / 100        # Dhan iv is in %, 0 = no quote
    return L.reset_index().rename(columns={"index": "ts"}) if "ts" not in L.reset_index().columns else L.reset_index()

def ivfeat(sym, day):
    L = ladder(sym, day)
    if L is None: return None
    spot = L.groupby("ts").spot.first()
    def at(side, mult):                                    # IV at listed strike nearest spot*mult, per minute
        s = L[L.side == side].copy(); s["tgt"] = s.ts.map(spot * mult); s["d"] = (s.strike - s.tgt).abs()
        return s.loc[s.groupby("ts").d.idxmin()].set_index("ts")[["iv", "strike"]]
    ce0, pe0, ce1, pe1 = at("CE", 1), at("PE", 1), at("CE", 1.01), at("PE", .99)
    F = pd.DataFrame(index=spot.index)
    F["ce_iv"], F["pe_iv"] = ce0.iv, pe0.iv
    F["atm_iv"] = F[["ce_iv", "pe_iv"]].mean(axis=1)
    F["cp_spread"] = F.ce_iv - F.pe_iv
    F["skew1"] = pe1.iv - ce1.iv                            # OTM put IV minus OTM call IV (~1% away)
    a = F.atm_iv
    for n in (1, 3, 5, 15, 30): F[f"ivchg{n}"] = (a - a.shift(n)) * 100
    F["iv_z60"] = (a - a.rolling(60, min_periods=20).mean().shift(1)) / a.rolling(60, min_periods=20).std().shift(1)
    F["iv_dayrank"] = a.expanding(min_periods=10).apply(lambda x: (x[:-1] < x[-1]).mean(), raw=True)
    F["iv_vs_open"] = (a - a.iloc[:5].mean()) * 100
    r = np.log(spot).diff()
    for n in (15, 30):
        F[f"rv{n}"] = r.rolling(n).std() * np.sqrt(375 * 252)
        F[f"ivrv{n}"] = (a - F[f"rv{n}"]) * 100
    F["skew_chg5"] = (F.skew1 - F.skew1.shift(5)) * 100
    F["cp_chg5"] = (F.cp_spread - F.cp_spread.shift(5)) * 100
    F["ce_chg3"], F["pe_chg3"] = (F.ce_iv - F.ce_iv.shift(3)) * 100, (F.pe_iv - F.pe_iv.shift(3)) * 100
    F["ce_chg1"], F["pe_chg1"] = (F.ce_iv - F.ce_iv.shift(1)) * 100, (F.pe_iv - F.pe_iv.shift(1)) * 100
    return F, L

if __name__ == "__main__":
    S = signals(); S = S[S.t.notna() & (S.excl == "")].copy()
    rng = np.random.default_rng(SEED); rows = []; Fc = {}
    for (sym, day), g in S.groupby(["idx", "day"]):
        r = ivfeat(sym, day)
        if r is None: continue
        Fc[(sym, day)] = r; ix = r[0].index; blocked = {t + pd.Timedelta(minutes=k) for t in g.t for k in range(-EXCL, EXCL + 1)}
        for _, x in g.iterrows():
            base = dict(idx=sym, day=day, split=x.split, dirn=1 if x.opt == "CE" else -1, row=x.row, excl="", strike=x.strike, opt=x.opt)
            rows.append({**base, "kind": "signal", "T": x.t})
            lo, hi = x.t - pd.Timedelta(minutes=WIN), x.t + pd.Timedelta(minutes=WIN)
            cand = [t for t in ix if lo <= t <= hi and t not in blocked and 9 * 60 + 20 <= t.hour * 60 + t.minute <= 15 * 60 + 15]
            for j in rng.choice(len(cand), size=min(NCTRL, len(cand)), replace=False): rows.append({**base, "kind": "control", "T": cand[j]})
    t = pd.DataFrame(rows); t["tod"] = t["T"].dt.hour * 60 + t["T"].dt.minute
    cache, out = {}, []
    for (sym, day), g in t.groupby(["idx", "day"]):
        F, L = Fc[(sym, day)]; ts = g["T"] - pd.Timedelta(minutes=1)
        X = F.reindex(ts.values); X.index = g.index
        # signalled contract's IV minus ATM IV, and its 3-min IV change
        civ = {}
        for (st, sd), gg in L.groupby(["strike", "side"]): civ[(st, sd)] = gg.set_index("ts").iv
        v = []
        for i, (T, st, sd) in zip(g.index, zip(ts, g.strike, g.opt)):
            s = civ.get((st, sd)); 
            v.append((s.get(T, np.nan) if s is not None else np.nan, (s.get(T, np.nan) - s.get(T - pd.Timedelta(minutes=3), np.nan)) * 100 if s is not None else np.nan))
        X["con_iv"], X["con_chg3"] = zip(*v)
        X["con_rel"] = (X.con_iv - X.atm_iv) * 100
        d = g.dirn
        X["s_ivchg3"] = d * X.ivchg3; X["s_ivchg5"] = d * X.ivchg5
        X["s_cp"] = d * X.cp_spread; X["s_cp_chg5"] = d * X.cp_chg5; X["s_skew"] = d * X.skew1; X["s_skew_chg5"] = d * X.skew_chg5
        X["side_chg3"] = np.where(d > 0, X.ce_chg3, X.pe_chg3); X["side_chg1"] = np.where(d > 0, X.ce_chg1, X.pe_chg1)
        X["opp_chg3"] = np.where(d > 0, X.pe_chg3, X.ce_chg3)
        out.append(pd.concat([g, X.drop(columns=[c for c in X if c in g])], axis=1))
    t = pd.concat(out)
    feats_ = ["atm_iv", "ivchg1", "ivchg3", "ivchg5", "ivchg15", "ivchg30", "iv_z60", "iv_dayrank", "iv_vs_open", "ivrv15", "ivrv30",
              "cp_spread", "skew1", "skew_chg5", "cp_chg5", "s_ivchg3", "s_ivchg5", "s_cp", "s_cp_chg5", "s_skew", "s_skew_chg5",
              "side_chg1", "side_chg3", "opp_chg3", "con_rel", "con_chg3", "tod"]
    feats_ = [f for f in feats_ if f in t]
    res = []
    for sym in ("NIFTY", "SENSEX"):
        for f in feats_:
            for sp in ("fit", "val"):
                sub = t[(t.idx == sym) & (t.split == sp)]
                if sub[f].notna().sum() < 30 or (sub.kind == "signal")[sub[f].notna()].sum() < 10: continue
                a, lo, hi, n = auc_day_boot(sub, f, B=200)
                res.append(dict(idx=sym, feat=f, split=sp, auc=a, lo=lo, hi=hi, n_sig=n))
    R = pd.DataFrame(res); R.to_csv(OUT / "h1_iv_auc.csv", index=False)
    W = R.pivot_table(index=["idx", "feat"], columns="split", values=["auc", "lo", "hi", "n_sig"])
    W.columns = [f"{a}_{b}" for a, b in W.columns]; W["dev_fit"] = (W.auc_fit - .5).abs()
    pd.set_option("display.width", 220)
    for sym in ("NIFTY", "SENSEX"):
        print(f"--- {sym}  top by |AUC_fit-0.5|  (n_sig fit/val: ", end="")
        w = W.loc[sym]; print(int(w.n_sig_fit.max()), "/", int(w.n_sig_val.max()), ")")
        print(w.sort_values("dev_fit", ascending=False).head(10)[["auc_fit", "lo_fit", "hi_fit", "auc_val"]].round(3).to_string())
    t.to_csv(OUT / "h1_iv_table.csv", index=False)
