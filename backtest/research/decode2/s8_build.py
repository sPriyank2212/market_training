"""Strategy step 8a: every minute x both sides on all cached NIFTY days, with every feature and the real outcome.

A candidate = at the close of minute d (09:17-15:00), buy the CE (side +1) or the PE (side -1) whose premium is nearest Rs 160,
at that close + 0.3% slippage; exits fixed in advance from s7: stop = entry - 8 x the option's own average 1-min range,
target = entry + 6 x that range, stop first inside a bar, gap through the stop fills at the open, 15:15 time exit, full costs.
Features (all known at the close of d):
  index   - from Dhan's index price on the option bars: RSI 1/5/15-min, EMA spreads, MACD 1/5-min, 1-min move size and its
            ratio, Bollinger %b and width, day-range position, distance to day high/low, minutes since them, returns 1-60 min,
            new-high/low flags; directional ones are also given times side ("with the trade")
  chain   - ATM IV and its 5-min change, IV skew, straddle 5-min change, CE/PE total OI and 5/15-min OI change, PCR (OI, volume),
            its 15-min change, volume surges, distance to the biggest CE/PE OI strikes
  option  - the traded option's 3/5-min return, distance to its own VWAP, volume surge, 5-min OI change, IV, Black-Scholes delta
            and gamma, its 1-min range as % of premium, premium, moneyness
  time    - minute of day, days to expiry
Writes out/s8_cands_NIFTY.pkl.
"""
from __future__ import annotations

import glob
import importlib.util
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent


def _mod(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


s2 = _mod("s2", "s2_features.py")
s7 = _mod("s7", "s7_dynamic.py")
s5, AF, s6 = s7.s5, s7.AF, s7.s6
OUT = HERE / "out"
FLAT = AF.FLAT
KS, KT = 8, 6
LAST_ENTRY = 345          # 15:00
SIGNED = ["ema3_9_bps", "ema5_20_bps", "ema9_21_bps", "ema20_50_bps", "macd_hist", "macd5_hist", "ret1_bps", "ret3_bps",
          "ret5_bps", "ret10_bps", "ret15_bps", "ret30_bps", "ret60_bps", "rsi1_c", "rsi5_c", "rsi15_c", "boll_c", "rng_c"]


def index_feats(spot: np.ndarray) -> pd.DataFrame:
    c = pd.Series(spot)
    F = pd.DataFrame(index=c.index)
    F["rsi1"], F["rsi5"], F["rsi15"] = s2.rsi(c), s2.htf_indicator(c, 5, s2.rsi), s2.htf_indicator(c, 15, s2.rsi)
    for a, b in ((3, 9), (5, 20), (9, 21), (20, 50)):
        F[f"ema{a}_{b}_bps"] = (s2.ema(c, a) / s2.ema(c, b) - 1) * 1e4
    macd = s2.ema(c, 12) - s2.ema(c, 26)
    F["macd_hist"] = (macd - s2.ema(macd, 9)) / c * 1e4
    F["macd5_hist"] = s2.htf_indicator(c, 5, lambda s: (s2.ema(s, 12) - s2.ema(s, 26)) - s2.ema(s2.ema(s, 12) - s2.ema(s, 26), 9)) / c * 1e4
    mv = c.diff().abs()
    F["move14_bps"] = mv.ewm(alpha=1 / 14, adjust=False).mean() / c * 1e4
    F["move_ratio"] = mv.ewm(alpha=1 / 5, adjust=False).mean() / mv.ewm(alpha=1 / 30, adjust=False).mean()
    mid, sd = c.rolling(20, min_periods=10).mean(), c.rolling(20, min_periods=10).std()
    F["boll_b"], F["boll_width_bps"] = (c - (mid - 2 * sd)) / (4 * sd), 4 * sd / c * 1e4
    dh, dl = c.cummax(), c.cummin()
    F["rng"] = ((c - dl) / (dh - dl).replace(0, np.nan)).fillna(0.5)
    F["to_high_bps"], F["to_low_bps"] = (dh / c - 1) * 1e4, (c / dl - 1) * 1e4
    i = F.index.to_series()
    F["min_since_high"] = i - i.where(c >= dh).ffill()
    F["min_since_low"] = i - i.where(c <= dl).ffill()
    for n in (1, 3, 5, 10, 15, 30, 60):
        F[f"ret{n}_bps"] = (c / c.shift(n) - 1) * 1e4
    F["day_ret_bps"] = (c / c.iloc[0] - 1) * 1e4
    F["rsi1_c"], F["rsi5_c"], F["rsi15_c"] = F.rsi1 - 50, F.rsi5 - 50, F.rsi15 - 50
    F["boll_c"], F["rng_c"] = F.boll_b - 0.5, F.rng - 0.5
    return F


def day_cands(sym: str, day: str) -> pd.DataFrame | None:
    spot, legs = s7.load(sym, day)
    I = index_feats(spot)
    C = s2.chain_features(sym, day, pd.Series(spot))
    if C is None:
        return None
    exp = s7.expiry(sym, day)
    dte = (exp - date.fromisoformat(day)).days
    u, slp = s5.UNITS[sym], AF.SLIP[sym]
    rows = []
    for d in range(2, LAST_ENTRY + 1):
        for side in (1, -1):
            opt = "CE" if side > 0 else "PE"
            ser, oi = legs[opt]
            best, gap = None, 1e9
            for strike, (o, h, l_, c, vw, rng, iv) in ser.items():
                if not np.isnan(c[d]) and abs(c[d] - s5.PREM[sym]) < gap:
                    best, gap = strike, abs(c[d] - s5.PREM[sym])
            if best is None or gap > 0.35 * s5.PREM[sym]:
                continue
            o, h, l_, c, vw, rng, iv = ser[best]
            e = c[d] * (1 + slp)
            r_ = max(rng[d], 0.5)
            stop, tgt = e - KS * r_, e + KT * r_
            L, H, O = l_[d + 1:FLAT + 1], h[d + 1:FLAT + 1], o[d + 1:FLAT + 1]
            n = len(L)
            i_s = s7.first_hit(L, np.array([stop]), False)[0]
            i_t = s7.first_hit(H, np.array([tgt]), True)[0]
            if i_s <= i_t and i_s < n:
                px, xb, why = min(stop, O[i_s]) * (1 - slp), i_s, "SL"
            elif i_t < n:
                px, xb, why = tgt, i_t, "T"
            else:
                px, xb, why = c[FLAT] * (1 - slp), n, "TIME"
            gross = (px - e) * u
            T = (dte + (375 - d) / 375) / 365
            delta, gamma = s7.greeks(spot[d], best, iv[d], T, side > 0)
            rows.append(dict(day=day, d=d, side=side, strike=best, entry=e, net=gross - s6.fees_v(e, px, u, 2), gross=gross,
                             exit_bar=xb + d + 1, why=why, opt_ret3=(c[d] / c[d - 3] - 1) * 100 if d >= 3 else np.nan,
                             opt_ret5=(c[d] / c[d - 5] - 1) * 100 if d >= 5 else np.nan,
                             opt_vwap=(c[d] / vw[d] - 1) * 100 if vw[d] == vw[d] else np.nan, opt_iv=iv[d], delta=delta,
                             gamma=gamma, range_pct=r_ / c[d] * 100, premium=c[d],
                             moneyness=side * (spot[d] - best) / spot[d] * 1e4))
    if not rows:
        return None
    X = pd.DataFrame(rows)
    I2 = I.add_prefix("i_")
    chain_cols = ["iv_atm", "d_iv5", "iv_skew", "straddle_ret5_pct", "pcr_oi", "d_pcr_oi15", "pcr_vol",
                  "dOI5_CE_pct", "dOI5_PE_pct", "dOI15_CE_pct", "dOI15_PE_pct", "volsurge_CE", "volsurge_PE",
                  "maxoi_CE_dist_bps", "maxoi_PE_dist_bps", "prem_volsurge_CE", "prem_volsurge_PE", "prem_dOI5_CE_pct", "prem_dOI5_PE_pct"]
    X = X.join(I2, on="d").join(C[chain_cols].add_prefix("c_"), on="d")
    sg = X.side.to_numpy()
    for f in SIGNED:
        X[f"w_{f}"] = X[f"i_{f}"] * sg                    # "with the trade" versions
    own = np.where(sg > 0, "CE", "PE")
    for base in ("dOI5_{}_pct", "dOI15_{}_pct", "volsurge_{}", "prem_volsurge_{}", "prem_dOI5_{}_pct"):
        a, b = X[f"c_{base.format('CE')}"].to_numpy(), X[f"c_{base.format('PE')}"].to_numpy()
        X[f"own_{base.format('x')}"] = np.where(own == "CE", a, b)
        X[f"oth_{base.format('x')}"] = np.where(own == "CE", b, a)
    X["w_pcr_chg"] = X.c_d_pcr_oi15 * -sg                    # PCR falling = calls being added (CE friendly)
    X["dte"] = dte
    return X


def main(sym="NIFTY") -> None:
    days = sorted({Path(f).name.split("_")[2] for f in glob.glob(str(s5.CACHE / f"opt_{sym}_*_c1_CE_k+0.csv"))})
    parts = []
    for i, day in enumerate(days):
        try:
            x = day_cands(sym, day)
        except Exception as e:                               # a broken day is reported, never silently dropped
            print("skip", day, type(e).__name__, e)
            continue
        if x is not None:
            parts.append(x)
        if i % 25 == 0:
            print(f"  {day} ({i + 1}/{len(days)})", flush=True)
    df = pd.concat(parts, ignore_index=True)
    df.to_pickle(OUT / f"s8_cands_{sym}.pkl")
    print(df.shape, "| win rate", round((df.net > 0).mean(), 3), "| avg net", round(df.net.mean(), 1))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "NIFTY")
