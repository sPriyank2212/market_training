"""Two-layer engine model.  L1: expected #signals for (index, day) from regime known by ~09:30 (expiry proximity, opening IV).
L2: per-minute hazard from volatility / IV features + L1 count.  Validation: leave-one-day-out with NESTED L1 (L1 for a held-out
day AND for the training days never saw the held-out day).  Then FROZEN on all historic days -> scored on later live days.
usage: python two_layer.py [--score 2026-12-16 2026-12-17 ...]   (needs option ladder cached by fetch_live.py)"""
import sys, numpy as np, pandas as pd, warnings; warnings.filterwarnings("ignore")
from load import *
from h1_iv import ivfeat
from h1_auc_lite import auc
from sklearn.linear_model import LogisticRegression, PoissonRegressor
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline

HIST_END = "2026-11-13"
VOL = ["rv5", "rv15", "rv30", "rv60", "rv_ratio5_30", "rv_ratio15_60", "rng5", "rng15", "rng5_x", "dayrng", "absret1", "absret_x", "vol_of_vol"]
IV = ["atm_iv", "ivchg3", "ivchg15", "iv_z60", "ivrv15", "ivrv30", "iv_dayrank"]
L2F = ["tod"] + VOL + IV + ["logN"]

def minute_table(sym, day, sig_t, expiry):
    r = ivfeat(sym, day)
    if r is None: return None
    F, L = r; sp = L.groupby("ts").spot.first(); F = F.copy(); ret = np.log(sp).diff()
    for n in (5, 15, 30, 60): F[f"rv{n}"] = ret.rolling(n).std() * np.sqrt(375 * 252)
    F["rv_ratio5_30"] = F.rv5 / F.rv30; F["rv_ratio15_60"] = F.rv15 / F.rv60
    for n in (5, 15): F[f"rng{n}"] = (sp.rolling(n).max() - sp.rolling(n).min()) / sp * 1e4
    F["rng5_x"] = F.rng5 / F.rng15.rolling(60, min_periods=15).mean().shift(1)
    F["dayrng"] = (sp.cummax() - sp.cummin()) / sp * 1e4
    F["absret1"] = ret.abs() * 1e4; F["absret_x"] = F.absret1 / F.absret1.rolling(30, min_periods=10).mean().shift(1)
    F["vol_of_vol"] = F.rv15.rolling(30, min_periods=10).std()
    F = F.shift(1); F["tod"] = F.index.hour * 60 + F.index.minute
    F = F[(F.tod >= 9 * 60 + 16) & (F.tod <= 15 * 60 + 25)].dropna(subset=["atm_iv"])
    F["T"] = F.index; F["y"] = F.index.isin(set(pd.DatetimeIndex(list(sig_t)).floor("min"))).astype(int)
    F["idx"], F["day"] = sym, day; F["dte"] = (pd.Timestamp(expiry) - pd.Timestamp(day)).days
    F["iv_open"] = F.atm_iv[F.tod <= 9 * 60 + 30].mean()
    return F.reset_index(drop=True)

def build(days_filter):
    S = signals(); S = S[S.t.notna() & (S.excl == "") & S.day.map(lambda d: isinstance(d, str) and days_filter(d))]
    parts = []
    for r in day_grid(sorted(S.day.unique())).itertuples():          # includes index-days with zero signals
        g = S[(S.idx == r.idx) & (S.day == r.day)]
        t = minute_table(r.idx, r.day, list(g.t), pd.Timestamp(r.day) + pd.Timedelta(days=int(r.dte)))
        if t is not None: parts.append(t)
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

def daytab(M):
    return day_grid(sorted(M.day.unique()))

def day_grid(days):
    """Complete (index, day) grid for the given signal days, INCLUDING zero-count index-days (the old table only had days with >=1 signal).
    dte comes from the signal's own expiry when present, else the nearest known expiry for that index (weekday rule as fallback)."""
    S = signals(); S = S[S.t.notna() & (S.excl == "") & S.day.map(lambda d: isinstance(d, str))]
    known = {i: set(pd.to_datetime(g.expiry.dropna())) for i, g in S.groupby("idx")}
    out = []
    for day in sorted(days):
        D0 = pd.Timestamp(day)
        for sym in ("NIFTY", "SENSEX"):
            g = S[(S.idx == sym) & (S.day == day)]
            wd = 1 if sym == "NIFTY" else 3
            rule = D0 + pd.Timedelta(days=(wd - D0.weekday()) % 7)
            exp = pd.Timestamp(g.expiry.iloc[0]) if len(g) else min([e for e in known[sym] if e >= D0] + [rule])
            r = ivfeat(sym, day); iv_open = np.nan
            if r is not None:
                F = r[0]; tod = F.index.hour * 60 + F.index.minute; iv_open = F.atm_iv[tod <= 9 * 60 + 30].mean()
            out.append(dict(idx=sym, day=day, n=len(g), dte=(exp - D0).days, iv_open=iv_open))
    D = pd.DataFrame(out); o = D.rename(columns={"idx": "oidx", "dte": "dte_o", "iv_open": "iv_o", "n": "n_o"})
    return D.assign(oidx=np.where(D.idx == "NIFTY", "SENSEX", "NIFTY")).merge(o, on=["oidx", "day"], how="left")

def _share_X(d):
    dn = np.where(d.idx == "NIFTY", d.dte, d.dte_o); ds = np.where(d.idx == "SENSEX", d.dte, d.dte_o)
    return np.c_[dn == 0, ds == 0, np.minimum(dn, 7) - np.minimum(ds, 7)].astype(float)
class L1Struct:
    """Layer 1: signals per index-day = (mean total signals/day) x P(index | which index expires today / is nearer to expiry)."""
    def fit(self, d):
        self.total = d.groupby("day").n.sum().mean()
        self.m = LogisticRegression(C=1.0).fit(_share_X(d), (d.idx == "NIFTY").astype(int), sample_weight=d.n.clip(lower=1e-3)); return self
    def predict(self, d):
        pn = self.m.predict_proba(_share_X(d))[:, 1]; return np.where(d.idx == "NIFTY", self.total * pn, self.total * (1 - pn))
def dayX(d): return d
def l1_fit(d): return L1Struct().fit(d)

def l1_oof(d):                                  # leave-one-index-day... one DAY out (both indices of that day)
    p = pd.Series(np.nan, index=d.index)
    for day in d.day.unique():
        m = l1_fit(d[d.day != day]); p[d.day == day] = m.predict(dayX(d[d.day == day]))
    return p

def l2_fit(M, d_n):                             # d_n: Series of N_hat aligned to M rows
    X = M[L2F[:-1]].assign(logN=np.log(d_n)); med = X.median()
    m = make_pipeline(StandardScaler(), LogisticRegression(C=.3, max_iter=1000)).fit(X.fillna(med), M.y); return m, med
def l2_pred(m, med, M, d_n): return m.predict_proba(M[L2F[:-1]].assign(logN=np.log(d_n)).fillna(med))[:, 1]

def nms_topk(p, T, K, gap=3):
    order = np.argsort(-p); chosen = []
    for i in order:
        if all(abs((T[i] - T[j]) / np.timedelta64(1, "m")) >= gap for j in chosen): chosen.append(i)
        if len(chosen) >= K: break
    return chosen

def detector(M, p, K):
    T = M["T"].values; ch = nms_topk(p, T, max(1, int(round(K))))
    sig = T[M.y.values == 1]
    hit = sum(any(abs((T[i] - s) / np.timedelta64(1, "m")) <= 1 for s in sig) for i in ch)
    rec = sum(any(abs((T[i] - s) / np.timedelta64(1, "m")) <= 1 for i in ch) for s in sig)
    return hit, len(ch), rec, len(sig)

def evaluate(M_te, p2, nhat_day, label):
    """metrics for held-out index-days: minute AUC, count error, detector precision/recall (K = N_hat)"""
    out = []
    for (sym, day), g in M_te.groupby(["idx", "day"]):
        pp = p2[g.index]; h, k, r, ns = detector(g.reset_index(drop=True), pp.values if hasattr(pp, "values") else pp, nhat_day[(sym, day)])
        out.append(dict(idx=sym, day=day, n=ns, nhat=nhat_day[(sym, day)], sum_p=float(np.sum(pp)), hit=h, picks=k, rec=r))
    R = pd.DataFrame(out); return R

def summarize(R, name):
    s = lambda g: f"prec {g.hit.sum() / g.picks.sum():.2f} rec {g.rec.sum() / g.n.sum():.2f} | count MAE {np.abs(g.nhat - g.n).mean():.1f} (mean N {g.n.mean():.1f})"
    print(f"  {name:30s} ALL  {s(R)}")
    for sym, g in R.groupby("idx"): print(f"  {'':30s} {sym:6s} {s(g)}")

if __name__ == "__main__":
    M = build(lambda d: d <= HIST_END).reset_index(drop=True); D = daytab(M)
    D["nhat_oof"] = l1_oof(D)
    base = pd.Series({(r.idx, r.day): D[(D.idx == r.idx) & (D.day != r.day)].n.mean() for r in D.itertuples()})
    print(f"Layer 1 (day counts, {len(D)} index-days, leave-one-day-out): MAE model {np.abs(D.nhat_oof - D.n).mean():.2f} "
          f"vs per-index-mean baseline {np.abs(D.set_index(['idx','day']).n - base).mean():.2f}; corr(pred, actual) {D.nhat_oof.corr(D.n):.2f}")
    print(D.round(1).to_string(index=False))
    # ---- nested LODO for layer 2
    res_full, res_time, res_rand = [], [], []; pm = pd.Series(np.nan, index=M.index); pt = pm.copy(); nh_map = {}
    for day in sorted(M.day.unique()):
        tr_d = D[D.day != day]; te_d = D[D.day == day]
        Ltr = l1_fit(tr_d); tr_oof = l1_oof(tr_d.reset_index(drop=True)); tr_oof.index = tr_d.index
        nh_tr = {(r.idx, r.day): tr_oof[i] for i, r in tr_d.iterrows()}
        nh_te = dict(zip(zip(te_d.idx, te_d.day), Ltr.predict(dayX(te_d))))
        Mtr, Mte = M[M.day != day], M[M.day == day]
        m, med = l2_fit(Mtr, pd.Series([nh_tr[(a, b)] for a, b in zip(Mtr.idx, Mtr.day)], index=Mtr.index))
        pm[Mte.index] = l2_pred(m, med, Mte, pd.Series([nh_te[(a, b)] for a, b in zip(Mte.idx, Mte.day)], index=Mte.index))
        t = make_pipeline(StandardScaler(), LogisticRegression(C=.3)).fit(Mtr[["tod"]], Mtr.y); pt[Mte.index] = t.predict_proba(Mte[["tod"]])[:, 1]
        nh_map.update(nh_te)
    for sym in ("NIFTY", "SENSEX"):
        k = M.idx == sym; print(f"{sym}: minute AUC two-layer {auc(pm[k & (M.y == 1)].values, pm[k & (M.y == 0)].values):.3f}   time-only {auc(pt[k & (M.y == 1)].values, pt[k & (M.y == 0)].values):.3f}")
    print("\nDetector (pick K=N_hat top minutes/day, >=3 min apart; hit = within +-1 min of a real signal), LODO:")
    summarize(evaluate(M, pm, nh_map, ""), "two-layer")
    summarize(evaluate(M, pt, nh_map, ""), "time-only hazard")
    rng = np.random.default_rng(1); rr = []
    for _ in range(50): rr.append(evaluate(M, pd.Series(rng.random(len(M)), index=M.index), nh_map, ""))
    R0 = pd.concat(rr); print(f"  {'random minutes (50 draws)':30s} ALL  prec {R0.hit.sum() / R0.picks.sum():.2f} rec {R0.rec.sum() / R0.n.sum():.2f}")
    # ---- freeze on all historic days; score later live days
    if "--score" in sys.argv:
        days = sys.argv[sys.argv.index("--score") + 1:]
        L = l1_fit(D); oof = l1_oof(D); nh_tr = {(r.idx, r.day): oof[i] for i, r in D.iterrows()}
        m, med = l2_fit(M, pd.Series([nh_tr[(a, b)] for a, b in zip(M.idx, M.day)], index=M.index))
        t = make_pipeline(StandardScaler(), LogisticRegression(C=.3)).fit(M[["tod"]], M.y)
        for day in days:
            Mt = build(lambda d: d == day).reset_index(drop=True)
            if Mt.empty: print(f"\n=== {day}: no signals captured yet (or no option data) - nothing to score"); continue
            Dt = daytab(Mt); nh = dict(zip(zip(Dt.idx, Dt.day), L.predict(dayX(Dt))))
            p = pd.Series(l2_pred(m, med, Mt, pd.Series([nh[(a, b)] for a, b in zip(Mt.idx, Mt.day)], index=Mt.index)), index=Mt.index)
            ptm = pd.Series(t.predict_proba(Mt[["tod"]])[:, 1], index=Mt.index)
            last = Mt["T"].max().strftime("%H:%M"); print(f"\n=== FROZEN model on {day} (bars to {last}; {int(Mt.y.sum())} signal-minutes)")
            for sym in ("NIFTY", "SENSEX"):
                k = (Mt.idx == sym).values
                if Mt.y[k].sum() < 1: continue
                a2 = auc(p[k & (Mt.y == 1).values].values, p[k & (Mt.y == 0).values].values); at = auc(ptm[k & (Mt.y == 1).values].values, ptm[k & (Mt.y == 0).values].values)
                print(f"{sym}: signals {int(Mt.y[k].sum())} | L1 expected full-day N {nh[(sym, day)]:.1f} | sum of L2 hazard over bars so far {p[k].sum():.1f} | AUC two-layer {a2:.3f}  time-only {at:.3f}")
            R = evaluate(Mt, p, nh, ""); Rt = evaluate(Mt, ptm, nh, "")
            if day == pd.Timestamp.today().strftime("%Y-%m-%d"):
                frac = len(Mt[Mt.idx == "NIFTY"]) / 370; R["nhat"] *= frac; Rt["nhat"] *= frac; print(f"(partial day: K scaled by {frac:.2f})")
            summarize(R, "two-layer"); summarize(Rt, "time-only hazard")
