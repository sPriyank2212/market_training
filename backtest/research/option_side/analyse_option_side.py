"""Do option-side features (IV, skew, straddle, ATM open interest / volume, India VIX, expiry day) relate to the Own scanner's trade P&L?

Universe: every burst the Own scanner takes, ungated (the plain scanner, T2 target 0.35), Oct 2025 - Dec 2026, split train (to Mar 2026) /
validation (Apr-Aug) / test (Sep-Dec). Features are read at the burst bar's close from the last 1-min option row BEFORE that close
(data/cache/option_side/, from fetch_option_side.py), so nothing after the bar leaks in. Side-aware features are signed so that positive
= "agrees with the trade direction" (CE: +1, PE: -1).  Output: exports/indicator_analysis/option_side_vs_pnl.{csv,png} + dte table.

Run:  python research/option_side/analyse_option_side.py
"""
import copy, os, sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE)); os.chdir(HERE)
os.environ.setdefault("BACKTEST_VERSION", "v4")
import numpy as np
import pandas as pd
import backtest as B
from candles import CandleStore
from dhan_client import load_config
from two_layer_model import dte_pair

OS = HERE / "data" / "cache" / "option_side"
OUT = HERE / "exports" / "indicator_analysis"
OUT.mkdir(parents=True, exist_ok=True)
SPLIT = {"train": (date(2025, 10, 20), date(2026, 3, 31)), "val": (date(2026, 4, 1), date(2026, 8, 31)), "test": (date(2026, 9, 1), date(2026, 12, 18))}
EMPTY_KNOWN = {"NIFTY": set(), "SENSEX": set()}


MODE = os.environ.get("OS_MODE", "synth")                 # "real" = P&L on real fixed-strike option prices (premium.py real mode)
SUFFIX = "_real" if MODE == "real" else ""


def candidates() -> pd.DataFrame:
    cfg = load_config("v4"); cfg["run"]["scanner"] = "own"; cfg["exits"]["t2_pct"] = 0.35; cfg["mode"] = MODE
    store, parts = CandleStore(cfg), []
    for k, (lo, hi) in SPLIT.items():
        d = lo
        while d <= hi:                                    # month by month so the real-mode option caches can be released
            e = min((pd.Timestamp(d) + pd.offsets.MonthEnd(0)).date(), hi)
            df = pd.DataFrame(B.run_range(cfg, store, d, e, False))
            if len(df):
                parts.append(df[df.verdict == "TAKE"].assign(split=k, pnl=lambda x: x.pnl.astype(float)))
            for key in ("_opt_day", "_opt_ser"):
                cfg.pop(key, None)
            d = e + timedelta(days=1)
    if cfg.get("_real_fallbacks"):
        print("!!! real-mode fallbacks to synth:", cfg["_real_fallbacks"])
    return pd.concat(parts, ignore_index=True)


_day_cache: dict = {}


def option_day(sym: str, day: str) -> pd.DataFrame:
    k = (sym, day)
    if k not in _day_cache:
        p = OS / f"{sym}_{day}.csv"
        _day_cache[k] = pd.read_csv(p, index_col=0, parse_dates=True) if p.exists() and p.stat().st_size > 10 else pd.DataFrame()
    return _day_cache[k]


def prior_iv_at(sym: str, day: str, minute_of_day: int, n: int = 10) -> float:
    """Mean ATM IV at the same minute over the previous n sessions that have data (never includes today)."""
    vals, d = [], date.fromisoformat(day)
    for back in range(1, 30):
        o = option_day(sym, str(d - timedelta(days=back)))
        if o.empty:
            continue
        m = o.index.hour * 60 + o.index.minute
        r = o[m == minute_of_day]
        if len(r):
            vals.append((r.ce_iv.iloc[0] + r.pe_iv.iloc[0]) / 2)
        if len(vals) >= n:
            break
    return float(np.mean(vals)) if len(vals) >= 5 else np.nan


def vix_series() -> pd.DataFrame:
    p = OS / "VIX_5m.csv"
    if not p.exists():
        return pd.DataFrame()
    v = pd.read_csv(p, parse_dates=["ts"])
    v["ts_close"] = v["ts"].dt.tz_localize(None) + pd.Timedelta(minutes=5)
    v["day"] = v["ts"].dt.strftime("%Y-%m-%d")
    v["prev_close"] = v["day"].map(v.groupby("day")["close"].last().shift(1))
    return v.set_index("ts_close")


def features(row, vix: pd.DataFrame) -> dict:
    o = option_day(row.index, row.date)
    t = pd.Timestamp(f"{row.date} {row.time}") + pd.Timedelta(minutes=5)         # the burst bar's close (naive IST)
    w = o[o.index < t] if len(o) else o
    if len(w) < 20:
        return {}
    last = w.iloc[-1]
    iv = (w.ce_iv + w.pe_iv) / 2
    f = {"atm_iv": iv.iloc[-1], "iv_chg5": iv.iloc[-1] - iv.iloc[-6], "iv_chg15": iv.iloc[-1] - iv.iloc[-16],
         "iv_vs_10d": iv.iloc[-1] / prior_iv_at(row.index, row.date, w.index[-1].hour * 60 + w.index[-1].minute) - 1,
         "iv_day_pos": (iv.iloc[-1] - iv.min()) / (iv.max() - iv.min()) if iv.max() > iv.min() else 0.5,
         "put_minus_call_iv": last.pe_iv - last.ce_iv}
    straddle = last.ce_close + last.pe_close
    f["straddle_pct"] = 100 * straddle / last.spot
    s15 = (w.ce_close + w.pe_close).iloc[-16]
    f["straddle_chg15"] = straddle / s15 - 1 if s15 > 0 else np.nan
    f["burst_vs_straddle"] = abs(float(row.sm5)) / straddle if straddle > 0 else np.nan
    rets = np.log(w.spot).diff().dropna().iloc[-60:]                              # realised vol of the last hour of 1-min returns
    rv = rets.std() * np.sqrt(375 * 252) * 100 if len(rets) > 20 else np.nan
    f["iv_minus_rv"] = iv.iloc[-1] - rv                                          # both in % points
    f["pcr_atm"] = np.log(last.pe_oi / last.ce_oi) if last.ce_oi > 0 and last.pe_oi > 0 else np.nan
    f["opt_vol_ratio"] = np.log((last.pe_volume + 1) / (last.ce_volume + 1))
    f["opt_vol_5m"] = (w.ce_volume + w.pe_volume).iloc[-5:].sum()
    prev = w.iloc[-16]                                                            # OI change only when the ATM strike did not roll
    same = last.ce_strike == prev.ce_strike
    f["pe_minus_ce_oi_chg15"] = (last.pe_oi / prev.pe_oi - last.ce_oi / prev.ce_oi) if same and prev.pe_oi > 0 and prev.ce_oi > 0 else np.nan
    f["ce_premium_chg5"] = last.ce_close / w.ce_close.iloc[-6] - 1 if same and w.ce_close.iloc[-6] > 0 else np.nan
    f["pe_premium_chg5"] = last.pe_close / w.pe_close.iloc[-6] - 1 if same and w.pe_close.iloc[-6] > 0 else np.nan
    if len(vix):
        vv = vix[vix.index <= t]
        if len(vv) > 3 and vv.day.iloc[-1] == row.date:
            f["vix"], f["vix_chg15"] = vv.close.iloc[-1], vv.close.iloc[-1] - vv.close.iloc[-4]
            f["vix_vs_prev_close_pct"] = 100 * (vv.close.iloc[-1] / vv.prev_close.iloc[-1] - 1) if vv.prev_close.iloc[-1] > 0 else np.nan
    dn = dte_pair(date.fromisoformat(row.date), EMPTY_KNOWN)[row.index]
    f["dte"] = min(dn, 7)
    f["is_expiry_day"] = float(dn == 0)
    return f


def main():
    T = candidates()
    print("candidates:", len(T), T.groupby("split").size().to_dict(), flush=True)
    vix = vix_series()
    F = pd.DataFrame([features(r, vix) for r in T.itertuples()])
    D = pd.concat([T.reset_index(drop=True), F], axis=1)
    for c in ("vix", "vix_chg15", "vix_vs_prev_close_pct"):
        if c not in D:
            D[c] = np.nan
    s = np.where(D.side == "CE", 1.0, -1.0)
    sig = {   # side-aware transforms: positive = agrees with the trade
        "ATM IV level": D.atm_iv, "IV change 5 min": D.iv_chg5, "IV change 15 min": D.iv_chg15, "IV vs same time, last 10 days": D.iv_vs_10d,
        "IV position in today's range": D.iv_day_pos, "Put IV minus call IV (side-aware)": s * D.put_minus_call_iv,
        "Straddle price (% of spot)": D.straddle_pct, "Straddle change 15 min": D.straddle_chg15, "Burst size / straddle": D.burst_vs_straddle,
        "IV minus realised vol (1h)": D.iv_minus_rv, "ATM put/call OI ratio, log (side-aware)": s * D.pcr_atm,
        "ATM put/call volume ratio, log (side-aware)": s * D.opt_vol_ratio, "ATM option volume, last 5 min": D.opt_vol_5m,
        "Put-minus-call OI change 15 min (side-aware)": s * D.pe_minus_ce_oi_chg15,
        "Traded-side option premium change 5 min": np.where(s > 0, D.ce_premium_chg5, D.pe_premium_chg5),
        "India VIX level": D.vix, "India VIX change 15 min (side-aware)": s * D.vix_chg15,
        "India VIX vs previous close %": D.vix_vs_prev_close_pct, "Days to expiry (capped 7)": D.dte, "Expiry day (0/1)": D.is_expiry_day,
    }
    rows = []
    for name, v in sig.items():
        v = pd.Series(np.asarray(v, dtype=float)); r = {"feature": name}
        for sp in SPLIT:
            m = (D.split == sp) & np.isfinite(v)
            r[f"rho_{sp}"] = float(v[m].corr(D.pnl[m], method="spearman")) if m.sum() > 30 else np.nan
            r[f"n_{sp}"] = int(m.sum())
        ok = np.isfinite(v) & (D.split != "test")
        if ok.sum() > 100 and v[ok].nunique() > 4:
            q = pd.qcut(v[ok], 5, duplicates="drop"); g = D.pnl[ok].groupby(q, observed=True).mean()
            r["Q1_avg"], r["Q5_avg"] = float(g.iloc[0]), float(g.iloc[-1])
        rows.append(r)
    A = pd.DataFrame(rows)
    r3 = A[["rho_train", "rho_val", "rho_test"]]
    A["consistent"] = (np.sign(r3.rho_train) == np.sign(r3.rho_val)) & (np.sign(r3.rho_val) == np.sign(r3.rho_test)) & (r3.abs().min(axis=1) >= 0.03)
    A["score"] = r3.abs().min(axis=1)
    A = A.sort_values("score", ascending=False)
    A.round(3).to_csv(OUT / f"option_side_vs_pnl{SUFFIX}.csv", index=False)
    pd.set_option("display.width", 230)
    print(A[["feature", "rho_train", "rho_val", "rho_test", "n_train", "Q1_avg", "Q5_avg", "consistent"]].round(3).to_string(index=False))
    # expiry-day structure: average P&L by days-to-expiry in each split
    g = D.groupby(["dte", "split"]).pnl.agg(["count", "mean"]).unstack("split").round(0)
    g.to_csv(OUT / f"pnl_by_days_to_expiry{SUFFIX}.csv")
    print("\nAverage P&L per trade by days-to-expiry (count / mean):\n", g.to_string())
    D.drop(columns=[c for c in D.columns if c.startswith("C") and c[1:].isdigit()]).to_csv(OUT / f"option_side_candidates{SUFFIX}.csv", index=False)


if __name__ == "__main__":
    main()
