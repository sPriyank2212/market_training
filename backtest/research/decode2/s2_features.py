"""Decode step 2: one row per (day, index, minute) on every AlphaEdge card day, with index indicators and option-chain data.

Index (Dhan 1-min candles, engine_decode/data/c1m): VWAP distance, RSI (1/5/15-min), EMA spreads, MACD, ATR, Bollinger %b,
day-range position, distance to day high/low, returns over 1-60 min, volume surge, new-high/low flags.
Options (cached Dhan rolling legs, ATM +-10, nearest weekly expiry, CE and PE): ATM IV and its change, straddle price and change,
total CE/PE OI, put-call ratio (OI and volume), OI change over 5/15 min, volume surge, IV skew, distance to the biggest CE/PE OI
strikes, and for the strike priced nearest the card premium (Rs 160 NIFTY / Rs 300 SENSEX) its return, volume surge and
distance to its own VWAP. All features use bars up to and including the minute (a card stamped HH:MM can see that minute's
bar only partly, so `lag1` versions are also kept for the timing test). Labels: cards per minute, and CE/PE counts.
Writes out/minute_features.pkl.
"""
from __future__ import annotations

import glob
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
BT = HERE.parents[1]
C1M = BT.parent / "engine_decode" / "data" / "c1m"
CACHE = BT / "data" / "cache" / "signals"
OUT = HERE / "out"
PREM = {"NIFTY": 160.0, "SENSEX": 300.0}
EXPIRY_WD = {"NIFTY": 1, "SENSEX": 3}


def rsi(x: pd.Series, n: int = 14) -> pd.Series:
    d = x.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def ema(x: pd.Series, n: int) -> pd.Series:
    return x.ewm(span=n, adjust=False).mean()


def htf_indicator(c: pd.Series, p: int, fn) -> pd.Series:
    """Indicator on completed p-minute candles, forward-filled to minutes, plus the in-progress value."""
    idx = np.arange(len(c))
    done = c.groupby(idx // p).last()               # p-min closes
    val = fn(done)
    # value known at minute m: indicator of candles completed before m's bucket; update live with current close
    out = np.full(len(c), np.nan)
    for m in range(len(c)):
        b = m // p
        hist = pd.concat([done.iloc[:b], pd.Series([c.iloc[m]])], ignore_index=True)
        out[m] = fn(hist).iloc[-1] if len(hist) > 1 else np.nan
    return pd.Series(out, index=c.index)


def index_features(sym: str, day: str) -> pd.DataFrame | None:
    f = C1M / f"{sym}_{day}.csv"
    if not f.exists():
        return None
    d = pd.read_csv(f)
    d["ts"] = pd.to_datetime(d.ts.str[:19])
    d["m"] = d.ts.dt.hour * 60 + d.ts.dt.minute - 555
    d = d.set_index("m").reindex(range(375)).ffill()
    c, h, l, v = d.close, d.high, d.low, d.volume.fillna(0)
    F = pd.DataFrame(index=d.index)
    tp = (h + l + c) / 3
    vwap = (tp * v).cumsum() / v.cumsum().replace(0, np.nan)
    F["vwap_bps"] = (c / vwap - 1) * 1e4
    F["vwap_cross"] = np.sign(c - vwap).diff().fillna(0) != 0
    F["rsi1"] = rsi(c)
    F["rsi5"] = htf_indicator(c, 5, rsi)
    F["rsi15"] = htf_indicator(c, 15, rsi)
    for a, b in ((3, 9), (5, 20), (9, 21), (20, 50)):
        F[f"ema{a}_{b}_bps"] = (ema(c, a) / ema(c, b) - 1) * 1e4
    macd = ema(c, 12) - ema(c, 26)
    F["macd_hist"] = (macd - ema(macd, 9)) / c * 1e4
    F["macd5_hist"] = htf_indicator(c, 5, lambda s: (ema(s, 12) - ema(s, 26)) - ema(ema(s, 12) - ema(s, 26), 9)) / c * 1e4
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    F["atr14_bps"] = tr.ewm(alpha=1 / 14, adjust=False).mean() / c * 1e4
    F["atr_ratio"] = tr.ewm(alpha=1 / 5, adjust=False).mean() / tr.ewm(alpha=1 / 30, adjust=False).mean()
    mid, sd = c.rolling(20, min_periods=10).mean(), c.rolling(20, min_periods=10).std()
    F["boll_b"] = (c - (mid - 2 * sd)) / (4 * sd)
    F["boll_width_bps"] = 4 * sd / c * 1e4
    dh, dl = h.cummax(), l.cummin()
    F["rng"] = ((c - dl) / (dh - dl).replace(0, np.nan)).fillna(0.5)
    F["to_high_bps"] = (dh / c - 1) * 1e4
    F["to_low_bps"] = (c / dl - 1) * 1e4
    F["new_high"] = (h >= dh) & (h > dh.shift().fillna(np.inf))
    F["new_low"] = (l <= dl) & (l < dl.shift().fillna(-np.inf))
    F["min_since_high"] = F.index.to_series() - F.index.to_series().where(h >= dh).ffill()
    F["min_since_low"] = F.index.to_series() - F.index.to_series().where(l <= dl).ffill()
    for n in (1, 3, 5, 10, 15, 30, 60):
        F[f"ret{n}_bps"] = (c / c.shift(n) - 1) * 1e4
    F["absmove5_bps"] = (c.diff().abs().rolling(5).mean()) / c * 1e4
    F["vol_surge"] = v / v.rolling(20, min_periods=5).mean().shift()
    F["spot"] = c
    return F


def chain_features(sym: str, day: str, spot: pd.Series) -> pd.DataFrame | None:
    legs = {}
    for opt in ("CE", "PE"):
        fs = glob.glob(str(CACHE / f"opt_{sym}_{day}_c1_{opt}_k*.csv"))
        if not fs:
            return None
        frames = []
        for f in fs:
            k = int(f.split("_k")[-1].split(".")[0])
            x = pd.read_csv(f)
            x["k"] = k
            frames.append(x)
        x = pd.concat(frames, ignore_index=True)
        x["ts"] = pd.to_datetime(x.ts)
        x["m"] = x.ts.dt.hour * 60 + x.ts.dt.minute - 555
        legs[opt] = x
    F = pd.DataFrame(index=range(375))
    ce, pe = legs["CE"], legs["PE"]
    for opt, x in legs.items():
        a = x[x.k == 0].set_index("m").reindex(range(375))
        F[f"atm_{opt}"] = a.close
        F[f"iv_{opt}"] = a.iv
        tot_oi = x.groupby("m").oi.sum().reindex(range(375))
        tot_vol = x.groupby("m").volume.sum().reindex(range(375))
        F[f"oi_{opt}"] = tot_oi
        F[f"vol_{opt}"] = tot_vol
        F[f"dOI5_{opt}_pct"] = (tot_oi / tot_oi.shift(5) - 1) * 100
        F[f"dOI15_{opt}_pct"] = (tot_oi / tot_oi.shift(15) - 1) * 100
        F[f"volsurge_{opt}"] = tot_vol / tot_vol.rolling(20, min_periods=5).mean().shift()
        # biggest-OI strike now (support for PE, resistance for CE)
        idx = x.loc[x.groupby("m").oi.idxmax()].set_index("m").reindex(range(375))
        F[f"maxoi_{opt}_dist_bps"] = (idx.strike / spot - 1) * 1e4
        # strike priced nearest the card premium
        x2 = x.assign(gap=(x.close - PREM[sym]).abs())
        pick = x2.loc[x2.groupby("m").gap.idxmin()].set_index("m").reindex(range(375))
        F[f"prem_k_{opt}"] = pick.k
        # that strike's own path (by strike, not by k)
        path = {}
        for strike, g in x.groupby("strike"):
            g = g.set_index("m").sort_index()
            tp = (g.high + g.low + g.close) / 3
            vw = (tp * g.volume).cumsum() / g.volume.cumsum().replace(0, np.nan)
            path[strike] = pd.DataFrame({"c": g.close, "vw": vw, "v": g.volume,
                                         "v20": g.volume.rolling(20, min_periods=5).mean().shift(),
                                         "c3": g.close.shift(3), "c5": g.close.shift(5), "oi": g.oi, "oi5": g.oi.shift(5)})
        r3, r5, vwd, vs, doi = (np.full(375, np.nan) for _ in range(5))
        for m in range(375):
            s = pick.strike.iloc[m] if m < len(pick) else np.nan
            if pd.isna(s) or s not in path or m not in path[s].index:
                continue
            p = path[s].loc[m]
            r3[m] = (p.c / p.c3 - 1) * 100
            r5[m] = (p.c / p.c5 - 1) * 100
            vwd[m] = (p.c / p.vw - 1) * 100
            vs[m] = p.v / p.v20 if p.v20 else np.nan
            doi[m] = (p.oi / p.oi5 - 1) * 100 if p.oi5 else np.nan
        F[f"prem_ret3_{opt}_pct"], F[f"prem_ret5_{opt}_pct"] = r3, r5
        F[f"prem_vwap_{opt}_pct"], F[f"prem_volsurge_{opt}"], F[f"prem_dOI5_{opt}_pct"] = vwd, vs, doi
    F["straddle"] = F.atm_CE + F.atm_PE
    F["straddle_ret5_pct"] = (F.straddle / F.straddle.shift(5) - 1) * 100
    F["iv_atm"] = (F.iv_CE + F.iv_PE) / 2
    F["d_iv5"] = F.iv_atm - F.iv_atm.shift(5)
    F["pcr_oi"] = F.oi_PE / F.oi_CE
    F["d_pcr_oi15"] = F.pcr_oi - F.pcr_oi.shift(15)
    F["pcr_vol"] = F.vol_PE / F.vol_CE.replace(0, np.nan)
    # skew: OTM put IV (k=-3) minus OTM call IV (k=+3)
    put3 = pe[pe.k == -3].set_index("m").iv.reindex(range(375))
    call3 = ce[ce.k == 3].set_index("m").iv.reindex(range(375))
    F["iv_skew"] = put3 - call3
    return F


def card_labels() -> pd.DataFrame:
    import importlib.util
    spec = importlib.util.spec_from_file_location("s1", HERE / "s1_entry.py")
    s1 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(s1)
    c = s1.cards()
    return c


def main() -> None:
    c = card_labels()
    days = sorted(c.day.unique())
    out = []
    for day in days:
        for sym in ("NIFTY", "SENSEX"):
            I = index_features(sym, day)
            if I is None:
                print("no index data", sym, day)
                continue
            C = chain_features(sym, day, I.spot)
            F = I.join(C) if C is not None else I
            F["day"], F["sym"], F["m"] = day, sym, F.index
            dd = pd.Timestamp(day)
            F["dte"] = (EXPIRY_WD[sym] - dd.weekday()) % 7
            cc = c[(c.day == day) & (c.sym == sym)]
            n = cc.groupby("m").size()
            F["n_cards"] = n.reindex(F.index).fillna(0).astype(int).values
            F["n_ce"] = cc[cc.opt == "CE"].groupby("m").size().reindex(F.index).fillna(0).astype(int).values
            F["n_pe"] = cc[cc.opt == "PE"].groupby("m").size().reindex(F.index).fillna(0).astype(int).values
            out.append(F.reset_index(drop=True))
            print(sym, day, "cards", int(F.n_cards.sum()))
    df = pd.concat(out, ignore_index=True)
    df.to_pickle(OUT / "minute_features.pkl")
    print(df.shape)


if __name__ == "__main__":
    main()
