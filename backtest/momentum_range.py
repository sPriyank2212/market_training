"""Momentum + range levels: our own NIFTY option strategy, from research/decode2 (s7-s9), on REAL Dhan 1-minute option bars.

Entry, judged at the close of each 1-minute bar d from 09:17 (the 'gated' ledger = the rule):
  side      CE when EMA5 > EMA20 of the NIFTY index (1-min), PE when below
  momentum  the index moved >= 25 bps (0.25%) in the trade's direction over the last 5 minutes
  option    the side's strike whose premium is nearest Rs 160 (a real traded bar at d; within 35% of Rs 160), and that option's
            close is above its own VWAP since 09:15
  window    no new entries after 14:00; at most 3 positions open; one new entry a minute
Exits: stop = entry - 8 x the option's average 1-minute range (EMA of high-low, 14 bars, at entry), target = entry + 6 x that range;
stop first inside a bar, a gap through the stop fills at the open, anything open at 15:15 sold at market. Market entries at the
bar's close + 0.3% slippage; P&L NET of slippage and costs (same simulator and cost model as alphaedge_fixed.py).
The 'ungated' ledger is the bare core (trend side + 5-min move, no VWAP check, entries until 15:00), for comparison.

Research (walk-forward, Feb-Dec 2026, 217 days): +1.90 lakh on 231 trades, 56% winners, t 1.55; every one of 24 simple variants of the
rule was positive over those months. The stop/target multiples were picked after the Jun-Dec 2026 results had been seen, so live days
are the only clean test. Live, a decision at bar d's close is acted on a minute or so later (the engines cycle every 60 s), so the
engine fills at the close of the NEXT bar (DELAY = 1); the research figures above are for a fill at bar d's own close (delay 0).
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd

import alphaedge_fixed as AF

ENGINES = {"Momentum + range levels": "card"}
SYM = "NIFTY"
PREM = 160.0
PREM_BAND = 0.35
MOM_BPS = 25.0
MOM_N = 5
FIRST_BAR = 2                     # 09:17
LAST_ENTRY = {"gated": 285, "ungated": 345}       # 14:00 / 15:00
MAX_OPEN = 3
KS, KT = 8.0, 6.0
MIN_RANGE = 0.5
UNITS = 65
DELAY = 1                         # live: filled at the close of the bar AFTER the signal bar (the engine sees bar d only once it is done)


def ema(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()


def _strike_arrays(bars: pd.DataFrame, last_bar: int) -> dict:
    """strike -> (o, h, l, c, live, vwap, range) over bars 0..last_bar (no look-ahead: every value at m uses bars <= m)."""
    out = {}
    for strike in bars["strike"].dropna().unique():
        s = bars[bars["strike"] == strike].drop_duplicates("ts")
        ts = pd.DatetimeIndex(s["ts"])
        s = s.assign(m=(ts.hour * 60 + ts.minute - AF.OPEN_MIN).to_numpy())
        s = s[(s.m >= 0) & (s.m <= last_bar)].set_index("m").sort_index().reindex(range(last_bar + 1))
        if s["close"].notna().sum() == 0:
            continue
        live = s["close"].notna().to_numpy()
        c = s["close"].ffill()
        o, h, l_ = (s[x].fillna(c).to_numpy(dtype=float) for x in ("open", "high", "low"))
        c = c.to_numpy(dtype=float)
        tp = ((s["high"] + s["low"] + s["close"]) / 3).fillna(0).to_numpy()
        v = pd.to_numeric(s.get("volume", pd.Series(0, index=s.index)), errors="coerce").fillna(0).to_numpy()
        cv = np.cumsum(v)
        vwap = np.where(cv > 0, np.cumsum(tp * v) / np.where(cv > 0, cv, 1), np.nan)
        rng = pd.Series(h - l_).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
        out[float(strike)] = (o, h, l_, c, live, vwap, rng)
    return out


def _spot(bars_ce: pd.DataFrame | None, bars_pe: pd.DataFrame | None, last_bar: int) -> np.ndarray | None:
    parts = [b for b in (bars_ce, bars_pe) if b is not None and "spot" in b]
    if not parts:
        return None
    b = pd.concat(parts)
    ts = pd.DatetimeIndex(b["ts"])
    m = ts.hour * 60 + ts.minute - AF.OPEN_MIN
    sp = pd.Series(pd.to_numeric(b["spot"], errors="coerce").to_numpy(), index=m).groupby(level=0).first()
    sp = sp[(sp.index >= 0) & (sp.index <= last_bar)].reindex(range(last_bar + 1)).ffill().bfill()
    return None if sp.isna().all() else sp.to_numpy(dtype=float)


def signals(spot: np.ndarray, legs: dict, last_bar: int, kind: str) -> list[dict]:
    """Would-be entries (before position limits) for bars FIRST_BAR..min(LAST_ENTRY, last_bar)."""
    trend = np.sign(ema(spot, 5) - ema(spot, 20))
    out = []
    for d in range(FIRST_BAR, min(LAST_ENTRY[kind], last_bar, AF.FLAT - 2) + 1):
        side = int(trend[d])
        if side == 0 or d < MOM_N:
            continue
        mom = side * (spot[d] / spot[d - MOM_N] - 1) * 1e4
        if mom < MOM_BPS:
            continue
        opt = "CE" if side > 0 else "PE"
        best, gap = None, np.inf
        for strike, a in legs.get(opt, {}).items():
            if a[4][d] and abs(a[3][d] - PREM) < gap:
                best, gap = strike, abs(a[3][d] - PREM)
        if best is None or gap > PREM_BAND * PREM:
            continue
        o, h, l_, c, live, vwap, rng = legs[opt][best]
        if kind == "gated" and not (vwap[d] == vwap[d] and c[d] > vwap[d]):
            continue
        out.append(dict(d=d, side=side, opt=opt, strike=best, mom_bps=round(mom, 1), range=max(rng[d], MIN_RANGE)))
    return out


def day_trades(cfg: dict, day: date, last_bar: int, kind: str, delay: int = DELAY) -> list[dict]:
    bars = {opt: AF.day_bars(cfg, SYM, day, 1 if opt == "CE" else -1) for opt in ("CE", "PE")}
    spot = _spot(bars["CE"], bars["PE"], last_bar)
    if spot is None:
        return []
    legs = {opt: _strike_arrays(b, last_bar) for opt, b in bars.items() if b is not None}
    rows, open_until = [], []
    for s in signals(spot, legs, last_bar, kind):
        d = s["d"]
        open_until = [x for x in open_until if x >= d]
        if len(open_until) >= MAX_OPEN:
            continue
        o, h, l_, c, live, _, _ = legs[s["opt"]][s["strike"]]
        f = d + delay                                             # fill bar
        if f > last_bar:
            continue                                              # not filled yet (live): judged again next cycle
        if not live[f]:
            continue                                              # no real trade in the fill minute: no entry
        e = c[f] * (1 + AF.SLIP[SYM])
        card = SimpleNamespace(m=f, units=UNITS, entry=e, sl=e - KS * s["range"], t1=e + KT * s["range"], t2=e + KT * s["range"])
        r = AF.trade_card(card, (o, h, l_, c, live), "card", False, last_bar, AF.SLIP[SYM])
        if r.get("verdict") != "TAKE":
            continue
        hh, mm = map(int, r["exit_time"].split(":"))
        open_until.append(AF.N_BARS if r["exit_reason"] == "OPEN" else hh * 60 + mm - AF.OPEN_MIN)
        rows.append(dict(date=f"{day:%Y-%m-%d}", time=AF.hhmm(f), signal=AF.hhmm(d), index=SYM, contract=f"{SYM} {s['strike']:.0f} {s['opt']}",
                         side=s["opt"], sl=round(card.sl, 2), t1=round(card.t1, 2), units=UNITS, mom_bps=s["mom_bps"], **r))
    return rows


def ledgers(cfg: dict, lo: date, hi: date, until: pd.Timestamp | None = None, delay: int = DELAY) -> tuple[list[dict], list[dict]]:
    now = None
    if until is not None:
        now = until.tz_convert(AF.TZ) if until.tzinfo else until.tz_localize(AF.TZ)
    days = []
    for d in pd.bdate_range(lo, hi):
        d = d.date()
        if now is not None and d > now.date():
            break
        days.append(d)
    gated, ungated = [], []
    for day in days:
        last_bar = AF.N_BARS - 1
        if now is not None and day == now.date():
            last_bar = min(AF.N_BARS - 1, now.hour * 60 + now.minute - AF.OPEN_MIN - 1)     # last COMPLETED bar
            if last_bar < FIRST_BAR:
                continue
        gated += day_trades(cfg, day, last_bar, "gated", delay)   # a day with no option data (holiday) simply has no trades
        ungated += day_trades(cfg, day, last_bar, "ungated", delay)
    return gated, ungated


def run(cfg: dict, lo: date, hi: date, mode: str = "card", until: pd.Timestamp | None = None):
    """The two ledgers for engines.run_engine."""
    return ledgers(cfg, lo, hi, until)
