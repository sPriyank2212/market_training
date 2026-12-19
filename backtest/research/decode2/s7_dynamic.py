"""Decode step 7: stop / target set from the market at entry (trend, volatility, delta / gamma, OI) instead of fixed rupees.

Same entries as s5/s6 (trend side, Rs 160 strike, market fill at the decision bar's close + slippage, full costs, NIFTY 1 lot).
Level families, all known at the entry minute:
  OPT_ATR  stop / target = k x the option's own average 1-min range (last 14 bars)
  DELTA    index distance = k x the index's average 1-min move, turned into option rupees with Black-Scholes delta and gamma
           (Dhan's IV for that strike, time to the weekly expiry): favourable |delta|X + gamma X^2/2, adverse |delta|X - gamma X^2/2
  OI_WALL  target = the option's value at the biggest-OI strike in the trade's direction (CE: biggest CE OI above spot,
           PE: biggest PE OI below spot), times f; stop as DELTA
  TREND    hold while the trend lasts: exit at the close of the first bar where EMA5-EMA20 flips (or, variant, the option closes
           below its own VWAP), with a stop of k x option range and an optional target
  STRENGTH DELTA levels with the target widened in strong trends: x (1 + g x rank of |EMA5-EMA20|), rank from the design window
Picked on DESIGN (8 Oct 2025 - 18 Jun 2026), run once on TEST (19 Jun - 18 Dec 2026). Writes out/dynamic_*.csv.
"""
from __future__ import annotations

import glob
import importlib.util
import math
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("s6", HERE / "s6_levels.py")
s6 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s6)
s5, AF = s6.s5, s6.AF
OUT = HERE / "out"
CACHE = s5.CACHE
FLAT = AF.FLAT
EXP_WD = {"NIFTY": 1, "SENSEX": 3}


def rules() -> list[dict]:
    R = [dict(fam="FIXED", sl=30, t=10)]
    R += [dict(fam="OPT_ATR", ks=ks, kt=kt) for ks in (2, 3, 4, 6, 8) for kt in (1, 2, 3, 4, 6, 8)]
    R += [dict(fam="DELTA", ks=ks, kt=kt) for ks in (3, 5, 8, 12) for kt in (3, 5, 8, 12, 20)]
    R += [dict(fam="OI_WALL", ks=ks, f=f) for ks in (5, 8, 12) for f in (0.5, 0.8, 1.0)]
    R += [dict(fam="TREND", exit=ex, ks=ks, kt=kt) for ex in ("ema", "vwap") for ks in (3, 4, 6, 8, 0) for kt in (0, 4, 8)]
    R += [dict(fam="STRENGTH", ks=8, kt=kt, g=g) for kt in (3, 5, 8) for g in (0.5, 1, 2)]
    return R


def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def greeks(S, K, iv, T, call):
    if not (iv > 0 and T > 0 and S > 0):
        return np.nan, np.nan
    s = iv / 100
    d1 = (math.log(S / K) + 0.5 * s * s * T) / (s * math.sqrt(T))
    delta = ncdf(d1) if call else ncdf(d1) - 1
    gamma = math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi) / (S * s * math.sqrt(T))
    return abs(delta), gamma


def load(sym, day):
    legs, spot = {}, None
    for opt in ("CE", "PE"):
        fs = glob.glob(str(CACHE / f"opt_{sym}_{day}_c1_{opt}_k*.csv"))
        x = pd.concat([pd.read_csv(f) for f in fs], ignore_index=True)
        t = pd.to_datetime(x.ts)
        x["m"] = t.dt.hour * 60 + t.dt.minute - 555
        x = x[(x.m >= 0) & (x.m < 375)].drop_duplicates(["m", "strike"])
        if spot is None:
            spot = x.groupby("m").spot.first().reindex(range(375)).ffill().bfill().to_numpy()
        ser, oi = {}, x.pivot_table(index="m", columns="strike", values="oi", aggfunc="first").reindex(range(375)).ffill()
        for strike, g in x.groupby("strike"):
            g = g.set_index("m").reindex(range(375))
            c = g.close.ffill().to_numpy()
            o, h, l_ = (g[k].fillna(g.close).ffill().to_numpy() for k in ("open", "high", "low"))
            tp, v = ((g.high + g.low + g.close) / 3).fillna(0).to_numpy(), g.volume.fillna(0).to_numpy()
            cv = np.cumsum(v)
            vw = np.where(cv > 0, np.cumsum(tp * v) / np.where(cv > 0, cv, 1), np.nan)
            rng = pd.Series(h - l_).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
            ser[strike] = (o, h, l_, c, vw, rng, g.iv.ffill().to_numpy())
        legs[opt] = (ser, oi)
    return spot, legs


def expiry(sym, day: str) -> date:
    d = date.fromisoformat(day)
    return d + timedelta(days=(EXP_WD[sym] - d.weekday()) % 7)


def first_hit(path_low_or_high, levels, up):
    """First bar index at which each level is reached (len = never)."""
    if up:
        return np.searchsorted(np.maximum.accumulate(path_low_or_high), levels, "left")
    return np.searchsorted(-np.minimum.accumulate(path_low_or_high), -levels, "left")


def build(sym="NIFTY"):
    path = OUT / f"dynamic_cands_{sym}.pkl"
    if path.exists():
        return pd.read_pickle(path)
    base = s5.build(sym)[["day", "d", "side", "strike", "above_vwap", "mom5", "mom15", "mom30"]]
    R = rules()
    u, slp = s5.UNITS[sym], AF.SLIP[sym]
    NET, GR, XB, info = [], [], [], []
    for n_day, (day, g) in enumerate(base.groupby("day", sort=True)):
        spot, legs = load(sym, day)
        ema_sign = np.sign(s5.ema(spot, 5) - s5.ema(spot, 20))
        idx_move = pd.Series(np.abs(np.diff(spot, prepend=spot[0]))).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
        trend_str = np.abs(s5.ema(spot, 5) / s5.ema(spot, 20) - 1) * 1e4
        exp = expiry(sym, day)
        for r in g.itertuples(index=False):
            call = r.side > 0
            ser, oi = legs["CE" if call else "PE"]
            o, h, l_, c, vw, rng, iv = ser[r.strike]
            d, e = r.d, c[r.d] * (1 + slp)
            S = spot[d]
            T = ((exp - date.fromisoformat(day)).days + (375 - d) / 375) / 365
            delta, gamma = greeks(S, r.strike, iv[d], T, call)
            if np.isnan(delta):
                delta, gamma = 0.5, 0.0
            row = oi.iloc[d]
            if call:
                walls = row[row.index > S]
                wall = (walls.idxmax() - S) if len(walls) and walls.notna().any() else np.nan
            else:
                walls = row[row.index < S]
                wall = (S - walls.idxmax()) if len(walls) and walls.notna().any() else np.nan
            L, H, O, C = l_[d + 1:FLAT + 1], h[d + 1:FLAT + 1], o[d + 1:FLAT + 1], c[d + 1:FLAT + 1]
            n = len(L)
            flip = np.flatnonzero(ema_sign[d + 1:FLAT + 1] != r.side)
            i_flip = flip[0] if len(flip) else n
            below = np.flatnonzero(C < vw[d + 1:FLAT + 1])
            i_vwap = below[0] if len(below) else n
            stops, tgts, tex = [], [], []
            fav = lambda X: delta * X + 0.5 * gamma * X * X
            adv = lambda X: max(delta * X - 0.5 * gamma * X * X, 0.25 * delta * X)
            for q in R:
                f = q["fam"]
                if f == "FIXED":
                    s_, t_, x_ = q["sl"], q["t"], n
                elif f == "OPT_ATR":
                    s_, t_, x_ = q["ks"] * rng[d], q["kt"] * rng[d], n
                elif f == "DELTA":
                    s_, t_, x_ = adv(q["ks"] * idx_move[d]), fav(q["kt"] * idx_move[d]), n
                elif f == "OI_WALL":
                    s_ = adv(q["ks"] * idx_move[d])
                    t_ = fav(q["f"] * wall) if wall == wall and wall > 0 else fav(8 * idx_move[d])
                    x_ = n
                elif f == "TREND":
                    s_ = q["ks"] * rng[d] if q["ks"] else 0.5 * e
                    t_ = q["kt"] * rng[d] if q["kt"] else np.inf
                    x_ = i_flip if q["exit"] == "ema" else i_vwap
                else:  # STRENGTH
                    s_ = adv(q["ks"] * idx_move[d])
                    t_ = fav(q["kt"] * idx_move[d]) * (1 + q["g"] * min(trend_str[d] / 10, 3))
                    x_ = n
                stops.append(e - max(s_, 0.5)); tgts.append(e + max(t_, 0.5)); tex.append(x_)
            stops, tgts, tex = np.array(stops), np.array(tgts), np.array(tex)
            i_s, i_t = first_hit(L, stops, False), first_hit(H, tgts, True)
            sl_first = (i_s <= i_t) & (i_s <= tex) & (i_s < n)
            tg = ~sl_first & (i_t <= tex) & (i_t < n)
            tx = ~sl_first & ~tg & (tex < n)
            px = np.where(sl_first, np.minimum(stops, O[np.minimum(i_s, n - 1)]) * (1 - slp),
                          np.where(tg, tgts, np.where(tx, C[np.minimum(tex, n - 1)] * (1 - slp), c[FLAT] * (1 - slp))))
            xb = np.where(sl_first, i_s, np.where(tg, i_t, np.where(tx, tex, n))) + d + 1
            gross = (px - e) * u
            NET.append(gross - s6.fees_v(e, px, u, 2)); GR.append(gross); XB.append(xb)
            info.append((day, d, delta, gamma, wall, trend_str[d]))
        if n_day % 25 == 0:
            print(f"  {day} ({n_day + 1} days)", flush=True)
    c = base.reset_index(drop=True).copy()
    c[["_day", "_d", "delta", "gamma", "wall_pts", "trend_bps"]] = pd.DataFrame(info)
    out = (c, np.array(NET), np.array(GR), np.array(XB), R)
    pd.to_pickle(out, path)
    return out


def main(sym="NIFTY"):
    c, NET, GR, XB, R = build(sym)
    print("delta at entry: median", round(c.delta.median(), 2), "| gamma median", round(c.gamma.median(), 5),
          "| OI wall distance (index pts) median", round(c.wall_pts.median(), 0))
    dz = sorted(d for d in c.day.unique() if s5.DESIGN[0] <= d <= s5.DESIGN[1])
    tz = sorted(d for d in c.day.unique() if s5.TEST[0] <= d <= s5.TEST[1])
    inD, inT = c.day.isin(dz).to_numpy(), c.day.isin(tz).to_numpy()
    rows = []
    for fname, f in s6.FILTERS.items():
        ok = s6.select(c, f)
        for j, q in enumerate(R):
            rec = dict(filter=fname[:24], rule=" ".join(f"{k}={v}" for k, v in q.items()))
            for win, m, dd in (("D", inD, dz), ("T", inT, tz)):
                s = s6.stats(s6.simulate(c, ok & m, NET[:, j], GR[:, j], XB[:, j], f["max_open"]), dd)
                rec.update({f"{win}_{k}": v for k, v in s.items()})
            rows.append(rec)
    T = pd.DataFrame(rows)
    T.to_csv(OUT / f"dynamic_grid_{sym}.csv", index=False)
    T["fam"] = T.rule.str.extract(r"fam=(\w+)")
    print(f"\n{len(T)} settings. Net positive on DESIGN {(T.D_net > 0).mean():.0%}, on TEST {(T.T_net > 0).mean():.0%}, "
          f"gross positive on TEST {(T.T_gross > 0).mean():.0%}")
    print("\nby level family: best on DESIGN and what it did on TEST, plus the family's TEST range")
    out = []
    for fam, g in T[T.D_trades >= 100].groupby("fam"):
        b = g.sort_values("D_t", ascending=False).iloc[0]
        out.append(dict(family=fam, settings=len(g), best_on_design=b.rule.replace(f"fam={fam} ", ""), filter=b["filter"],
                        D_net=b.D_net, D_t=b.D_t, T_net=b.T_net, T_gross=b.T_gross, T_trades=b.T_trades, T_win=b.T_win, T_t=b.T_t,
                        T_best=g.T_net.max(), T_median=g.T_net.median(), T_pos=f"{(g.T_net > 0).mean():.0%}"))
    print(pd.DataFrame(out).to_string(index=False))
    print("\noverall best 6 on DESIGN:")
    print(T[T.D_trades >= 100].sort_values("D_t", ascending=False).head(6)[
        ["filter", "rule", "D_net", "D_t", "T_net", "T_gross", "T_trades", "T_win", "T_t"]].to_string(index=False))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "NIFTY")
