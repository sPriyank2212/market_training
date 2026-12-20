"""Strategy families, priced on REAL Dhan 1-min option bars (lab.Day). Each returns a list of trade dicts (lab.long_trade / short_leg).

F1 replica  - AlphaEdge's copyable parts without its timing: on a fixed clock (every `every` minutes, 09:20..`last`), buy in the trend
              direction (EMA9 vs EMA21 of 1-min spot, or the side of the day's range), the strike whose premium is closest to Rs 160 (NIFTY) /
              Rs 300 (SENSEX), with AlphaEdge-style rupee SL / T1, flat 15:15. Overlapping trades allowed, as AlphaEdge does.
F2 orb      - opening-range breakout: the range of 1-min spot over the first `n` minutes; the first close beyond it (by `buf`) before `last`
              buys the ATM CE (up) / PE (down) of that minute; SL / target as % of premium, flat at `flat`. One trade per index-day.
F3 straddle - SELL the ATM CE and PE at `t0` (each with its own stop at +`sl` of its premium), buy back what is left at `flat`.
              wings > 0 also BUYS the CE `wings` strikes above and the PE below (an iron fly: defined risk, far less margin);
              each wing is sold when its short leg is bought back.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from lab import LOT, STEP, Day, bar_of, long_trade, short_leg

PREMIUM = {"NIFTY": 160.0, "SENSEX": 300.0}


def ema(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()


def direction(D: Day, rule: str) -> np.ndarray:
    sp = D.spot
    if rule == "ema":
        return np.sign(ema(sp, 9) - ema(sp, 21))
    if rule == "range":
        hi, lo = np.maximum.accumulate(sp), np.minimum.accumulate(sp)
        w = hi - lo
        pos = np.divide(sp - lo, w, out=np.full_like(sp, 0.5), where=w > 0)
        return np.where(pos > 0.5, 1.0, np.where(pos < 0.5, -1.0, 0.0))
    raise ValueError(rule)


def replica(D: Day, every: int = 15, last: str = "14:30", rule: str = "ema", sl_rs: float = 30, t1_rs: float = 15,
            flat: str = "15:15", slip_mult: float = 1.0, delay: int = 0, premium: float | None = None,
            first: str = "09:20") -> list[dict]:
    """delay: bars between the decision (bar m: direction and strike) and the fill (close of bar m + delay)."""
    d, out, fb = direction(D, rule), [], bar_of(flat)
    for m in range(bar_of(first), bar_of(last) + 1, every):
        if d[m] == 0:
            continue
        side = "CE" if d[m] > 0 else "PE"
        K = D.strike_by_premium(side, m, premium or PREMIUM[D.sym])
        if K is None:
            continue
        t = long_trade(D, side, K, m + delay, fb, sl_rs=sl_rs, tgt_rs=t1_rs, slip_mult=slip_mult)
        if t:
            out.append(t)
    return out


def orb(D: Day, n: int = 15, last: str = "12:00", buf: float = 0.0, sl: float = 0.3, tgt: float | None = None,
        flat: str = "15:15", slip_mult: float = 1.0) -> list[dict]:
    sp = D.spot
    hi, lo = sp[:n].max(), sp[:n].min()
    for m in range(n, bar_of(last) + 1):
        if sp[m] > hi * (1 + buf):
            side = "CE"; break
        if sp[m] < lo * (1 - buf):
            side = "PE"; break
    else:
        return []
    t = long_trade(D, side, D.atm[m], m, bar_of(flat), sl_pct=sl, tgt_pct=tgt, slip_mult=slip_mult)
    return [t] if t else []


def straddle(D: Day, t0: str = "09:20", sl: float | None = 0.4, flat: str = "15:15", wings: int = 0,
             slip_mult: float = 1.0, stop_slip_rs: float = 0.0) -> list[dict]:
    m, fb = bar_of(t0), bar_of(flat)
    K = D.atm[m]
    legs = [short_leg(D, "CE", K, m, fb, sl, slip_mult, stop_slip_rs=stop_slip_rs),
            short_leg(D, "PE", K, m, fb, sl, slip_mult, stop_slip_rs=stop_slip_rs)]
    if any(x is None for x in legs):
        return []
    if wings:                                   # each wing is sold in the same bar its short leg is bought back
        w = wings * STEP[D.sym]
        legs += [long_trade(D, "CE", K + w, m, legs[0]["m_out"], slip_mult=slip_mult),
                 long_trade(D, "PE", K - w, m, legs[1]["m_out"], slip_mult=slip_mult)]
        if any(x is None for x in legs):
            return []
    prem = legs[0]["entry"] + legs[1]["entry"]
    return [dict(day=D.d, sym=D.sym, side="STRADDLE" if not wings else f"IRONFLY{wings}", strike=K, m_in=m,
                 m_out=max(x["m_out"] for x in legs), entry=round(prem, 2), exit=np.nan, units=LOT[D.sym],
                 gross=sum(x["gross"] for x in legs), net=sum(x["net"] for x in legs),
                 why="/".join(x["why"] for x in legs[:2]), dte=D.dte)]


FAMILIES = {"replica": replica, "orb": orb, "straddle": straddle}
