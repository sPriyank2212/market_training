"""Stage 1: for every 5-min bar of every card day (NIFTY/SENSEX), build real-data conditions at the bar close: price indicators
(5/15/30-min RSI, MACD, ATR, ADX/DI, Supertrend, Bollinger, Stoch, EMA, VWAP, rel-volume, opening range, prev-day levels), burst moves, day position,
and option-side (real ATM IV / straddle / volume / OI changes, VIX). Label each bar: is_signal (a card fired in the following 5 min), plus CE/PE side.
A card at time T is attached to the last bar whose close <= T (information the engine could have had). Output exports/decode/bars.csv"""
import os, sys
from datetime import date
from pathlib import Path
HERE = Path(__file__).resolve().parents[2]; sys.path.insert(0, str(HERE)); os.chdir(HERE)
import numpy as np, pandas as pd
import indicators as IND
from candles import CandleStore
from dhan_client import load_config
cfg = load_config("v4"); store = CandleStore(cfg, offline=True)
cards = pd.read_excel(HERE.parent/"signals"/"signals.xlsx")
cards = cards[cards.Date.notna() & cards.Time.notna()].copy()
cards["t"] = pd.to_datetime(cards.Date+" "+cards.Time); cards["opt"] = cards.Trade.str.split().str[1]
OS = HERE/"data"/"cache"/"option_side"
vix = pd.read_csv(OS/"VIX_5m.csv"); vix["ts"] = pd.to_datetime(vix.ts.str[:19]); vix = vix.set_index("ts")
vcol = [c for c in vix.columns if "close" in c.lower()][0]
out = []
for (day, sym), grp in cards.groupby(["Date", "Index"]):
    pass
for day in sorted(cards.Date.unique()):
    d = date.fromisoformat(day)
    for sym in ("NIFTY", "SENSEX"):
        f = IND.day_features(store, sym, d)
        if f.empty: continue
        f["ts_close"] = f.ts_close.dt.tz_localize(None); f["ts"] = f.ts.dt.tz_localize(None)
        raw = store.get_day(sym, d).sort_values("ts").reset_index(drop=True)
        f = f.copy(); f["open"] = raw.open.values[:len(f)]; f["high"] = raw.high.values[:len(f)]; f["low"] = raw.low.values[:len(f)]; f["volume"] = raw.volume.values[:len(f)]
        c = f.close
        f["m5"] = c.diff(1); f["m15"] = c.diff(3); f["m30"] = c.diff(6); f["m60"] = c.diff(12)
        f["day_open"] = f.open.iloc[0]; f["gap_pct"] = (f.day_open/f.pdc-1)*100
        f["dayhi"] = f.high.cummax(); f["daylo"] = f.low.cummin()
        f["rng"] = (c-f.daylo)/(f.dayhi-f.daylo).replace(0, np.nan)
        f["from_open_pct"] = (c/f.day_open-1)*100
        f["vwap_dist_bp"] = (c/f.vwap-1)*1e4
        f["minute"] = f.ts_close.dt.hour*60+f.ts_close.dt.minute
        f["body"] = (f.close-f.open); f["range5"] = f.high-f.low
        f["above_orh"] = (c-f.or_hi); f["below_orl"] = (f.or_lo-c)
        f["to_pdh"] = c-f.pdh; f["to_pdl"] = c-f.pdl
        f["sym"] = sym; f["day"] = day
        # option side (real ATM): close/iv/volume/oi of ATM CE & PE, at last 1-min row <= bar close
        p = OS/f"{sym}_{day}.csv"
        if p.exists() and p.stat().st_size > 10:
            o = pd.read_csv(p, index_col=0, parse_dates=True)
            o["straddle"] = o.ce_close+o.pe_close; o["iv"] = (o.ce_iv+o.pe_iv)/2
            o["skew"] = o.pe_iv-o.ce_iv; o["vol"] = o.ce_volume+o.pe_volume; o["oi"] = o.ce_oi+o.pe_oi
            o["pcr_oi"] = o.pe_oi/o.ce_oi.replace(0, np.nan)
            idx = o.index.searchsorted(f.ts_close, side="right")-1
            ok = idx >= 0
            base = o.iloc[np.where(ok, idx, 0)].reset_index(drop=True)
            for k in ("straddle", "iv", "skew", "vol", "oi", "pcr_oi", "ce_close", "pe_close"): f["o_"+k] = np.where(ok, base[k].values, np.nan)
            idx6 = o.index.searchsorted(f.ts_close-pd.Timedelta(minutes=5), side="right")-1
            b6 = o.iloc[np.clip(idx6, 0, None)].reset_index(drop=True)
            f["o_iv_chg5"] = f.o_iv-b6.iv.values; f["o_straddle_chg5"] = (f.o_straddle/b6.straddle.values-1)*100
            f["o_vol_chg5"] = f.o_vol-b6.vol.values; f["o_oi_chg5"] = f.o_oi-b6.oi.values
            f["o_straddle_pct"] = f.o_straddle/f.close*100
            ivd = o.iv.groupby(o.index.floor("D")).transform("first")
            f["o_iv_vs_open"] = f.o_iv-np.where(ok, ivd.iloc[np.where(ok, idx, 0)].values, np.nan)
        f["vix"] = np.nan
        if len(vix):
            vi = vix.index.searchsorted(f.ts, side="right")-1
            f["vix"] = np.where(vi >= 0, vix[vcol].iloc[np.clip(vi, 0, None)].values, np.nan)
        # label
        cc = cards[(cards.Date == day) & (cards.Index == sym)]
        f["sig"] = 0; f["sig_side"] = 0; f["n_sig"] = 0
        for _, r in cc.iterrows():
            i = np.searchsorted(f.ts_close.values, np.datetime64(r.t), side="right")-1
            if i < 0: continue
            f.loc[i, "sig"] = 1; f.loc[i, "n_sig"] += 1
            f.loc[i, "sig_side"] = 1 if r.opt == "CE" else -1
        out.append(f)
T = pd.concat(out, ignore_index=True)
T.to_csv(HERE/"exports"/"decode"/"bars.csv", index=False)
print(T.shape, "signal bars", int(T.sig.sum()), "of", len(T), "cards", len(cards), "| bars with >1 card", int((T.n_sig>1).sum()))
print("NaN share in option cols:", T.filter(like="o_").isna().mean().round(2).to_dict())
