"""Step 14: an AlphaEdge-style engine with a daily profit target and loss limit, on a Rs1 lakh account, real Dhan bars.

Entries (from the Momentum + range levels signals): trend side (EMA5/EMA20 of NIFTY), the index moved >= X bps in 5 minutes, the
strike nearest Rs160; 'gated' also needs the option above its VWAP (entries to 14:00), 'ungated' not (to 15:00). One position at a
time; after an exit the next signal may enter again (like AlphaEdge's several cards a day), at most MAX_TRADES a day. Fill at the
close of the bar after the signal + 0.3% slippage; full costs.
Per-trade exits: AlphaEdge rupee template (stop -30, target +10), wide (-30/+30), % (-20%/+40%), or hold to 15:15.
Daily guard: when the day's P&L (closed trades + the open one marked at the bar's close) reaches +G% or -L% of the morning's
capital, the position is sold at the next bar's close and the day is over. Size: `mult` lots per Rs1 lakh of the morning's capital
(at least 1 lot); an account at or below zero stops.
8 Oct 2025 - 18 Dec 2026. Chosen after these months were known: not a clean test.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

import s11_fixes  # noqa: F401  (paths)
from s11_fixes import AF, MR, load_config

OUT = Path(__file__).parent / "out"
START = 100000.0
MAX_TRADES = 5
ENTRY = {"gated 25bps": ("gated", 25.0), "gated 15bps": ("gated", 15.0), "ungated 15bps": ("ungated", 15.0)}
EXIT = {"AE -30/+10": ("rs", 30, 10), "wide -30/+30": ("rs", 30, 30), "-20%/+40%": ("pct", 0.20, 0.40), "hold to 15:15": ("hold", 0, 0)}
GUARD = {"+15%/-5%": (0.15, 0.05), "+20%/-5%": (0.20, 0.05), "no daily limit": (None, None)}
SIZE = {"1 lot/lakh": 1, "3 lots/lakh": 3}
OUT_NAME = "s14_daily_target.csv"


def day_signals(cfg, dd):
    bars = {o: AF.day_bars(cfg, MR.SYM, dd, 1 if o == "CE" else -1) for o in ("CE", "PE")}
    last = AF.N_BARS - 1
    spot = MR._spot(bars["CE"], bars["PE"], last)
    if spot is None:
        return None
    legs = {o: MR._strike_arrays(b, last) for o, b in bars.items() if b is not None}
    sig = {}
    for name, (kind, bps) in ENTRY.items():
        MR.MOM_BPS = bps
        sig[name] = MR.signals(spot, legs, last, kind)
    MR.MOM_BPS = 25.0
    return legs, sig


def run_day(legs, sigs, ex, guard, cap, units):
    slip = AF.SLIP[MR.SYM]
    g_up, g_dn = guard
    up = g_up * cap if g_up else np.inf
    dn = -g_dn * cap if g_dn else -np.inf
    real, trades, free_at, done = 0.0, [], -1, False
    for s in sigs:
        if done or len(trades) >= MAX_TRADES:
            break
        d = s["d"]
        if d <= free_at:
            continue
        o, h, l_, c, live, _, _ = legs[s["opt"]][s["strike"]]
        f = d + MR.DELAY
        if f >= AF.FLAT or not live[f]:
            continue
        e = c[f] * (1 + slip)
        kind, a, b = ex
        sl, tg = (e - a, e + b) if kind == "rs" else (e * (1 - a), e * (1 + b)) if kind == "pct" else (-np.inf, np.inf)
        x, px, why = f + 1, None, None
        while x <= AF.FLAT:
            if x == AF.FLAT:
                px, why = c[x] * (1 - slip), "TIME"; break
            if l_[x] <= sl:
                px, why = min(sl, o[x]) * (1 - slip), "SL"; break
            if h[x] >= tg:
                px, why = tg, "T"; break
            mark = real + (c[x] * (1 - slip) - e) * units - AF.fees(e, c[x], units)
            if mark >= up or mark <= dn:
                x += 1
                px, why, done = c[x] * (1 - slip), "DAY+" if mark >= up else "DAY-", True; break
            x += 1
        pnl = (px - e) * units - AF.fees(e, px, units)
        real += pnl
        trades.append(dict(pnl=pnl, why=why, t=AF.hhmm(f)))
        free_at = x
        if real >= up or real <= dn:
            done = True
    return real, trades


def main():
    cfg = load_config("v4")
    days = [d.date() for d in pd.bdate_range(date(2025, 10, 8), date(2026, 12, 18))]
    combos = [(en, xn, gn, sn) for en in ENTRY for xn in EXIT for gn in GUARD for sn in SIZE]
    st = {k: dict(cap=START, path=[], tr=[]) for k in combos}
    for i, dd in enumerate(days):
        got = day_signals(cfg, dd)
        if got is None:
            continue
        legs, sig = got
        for k in combos:
            en, xn, gn, sn = k
            S = st[k]
            cap0 = S["cap"]
            if cap0 <= 0:
                S["path"].append((f"{dd}", cap0, 0.0)); continue
            units = MR.UNITS * max(1, int(cap0 // 100000 * SIZE[sn]))
            pnl, tr = run_day(legs, sig[en], EXIT[xn], GUARD[gn], cap0, units)
            S["cap"] = cap0 + pnl
            S["path"].append((f"{dd}", cap0, pnl))
            S["tr"] += [dict(date=f"{dd}", **t) for t in tr]
        if i % 50 == 0:
            print(f"  {dd}", flush=True)
    out = []
    for k, S in st.items():
        p = pd.DataFrame(S["path"], columns=["date", "cap0", "pnl"])
        t = pd.DataFrame(S["tr"]) if S["tr"] else pd.DataFrame(columns=["date", "pnl", "why", "t"])
        r = p.pnl / p.cap0.where(p.cap0 > 0) * 100
        capc = p.cap0 + p.pnl
        peak = np.maximum.accumulate(np.r_[START, capc.to_numpy()])[1:]
        m = p.assign(m=p.date.str[:7]).groupby("m").pnl.sum()
        out.append(dict(entry=k[0], exit=k[1], daily=k[2], size=k[3], end=round(capc.iloc[-1]), lowest=round(min(START, capc.min())),
                        max_fall_pct=round(((peak - capc) / peak).max() * 100, 1), avg_day_pct=round(r.mean(), 2),
                        days_15up=int((r >= 15).sum()), days_5down=int((r <= -5).sum()), worst_day_pct=round(r.min(), 1),
                        trades=len(t), per_day=round(len(t) / len(p), 2), win=round((t.pnl > 0).mean() * 100) if len(t) else 0,
                        six_months=round(p[p.date >= "2026-06-19"].pnl.sum()), months_up=int((m > 0).sum()), months=len(m),
                        ruined=bool(capc.min() <= 0)))
    R = pd.DataFrame(out).sort_values("end", ascending=False)
    R.to_csv(OUT / OUT_NAME, index=False)
    pd.set_option("display.width", 300)
    print(R.to_string(index=False))


if __name__ == "__main__":
    main()
