"""Shared tools for the strategy research: REAL Dhan 1-minute option bars only (the rolling-option cache in data/cache/signals:
ATM-10..ATM+10, CE and PE, nearest weekly expiry), fixed-strike series, 1-minute spot, fills and Indian F&O costs.
Read-only on the cache; never calls Dhan. Outputs go to backtest/exports/strategy/ (git-ignored)."""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

BT = Path(__file__).resolve().parents[2]                     # .../backtest
CACHE = BT / "data" / "cache" / "signals"
OUT = BT / "exports" / "strategy"
PANEL = OUT / "panel"
PANEL.mkdir(parents=True, exist_ok=True)
SYMS = ("NIFTY", "SENSEX")
STEP = {"NIFTY": 50, "SENSEX": 100}
LOT = {"NIFTY": 65, "SENSEX": 20}                             # current lot sizes, used for every month so results compare
EXPIRY_WEEKDAY = {"NIFTY": 1, "SENSEX": 3}                    # Tue / Thu (since Sep 2025); a holiday moves it to the previous trading day
OPEN_MIN, N_BARS = 555, 375                                   # 09:15 .. 15:29 bar starts (bar m covers minute 555+m)

# Costs per side. Slippage applies to MARKET fills only (limit fills at their level). Fees follow research/option_study.py:
# brokerage Rs 20/order (+18% GST), STT 0.1% of premium on the sell side, exchange 0.035%, stamp 0.003% on buy, SEBI Rs 10/crore.
COST = dict(slip={"NIFTY": 0.003, "SENSEX": 0.006}, brokerage=20.0, gst=0.18, stt_sell=0.001, exch=0.00035,
            stamp_buy=0.00003, sebi=1e-6)
# Same split as research/exits_sizing: choose on train, confirm on val, run the test months ONCE for the final pick.
SPLITS = {"train": (date(2025, 10, 1), date(2026, 3, 31)), "val": (date(2026, 4, 1), date(2026, 8, 31)),
          "test": (date(2026, 9, 1), date(2026, 12, 31))}


def split_of(d: date) -> str:
    for k, (a, b) in SPLITS.items():
        if a <= d <= b:
            return k
    return "-"


def hhmm(m: int) -> str:
    t = OPEN_MIN + int(m)
    return f"{t // 60:02d}:{t % 60:02d}"


def bar_of(hm: str) -> int:
    h, mi = int(hm[:2]), int(hm[3:5])
    return h * 60 + mi - OPEN_MIN


@lru_cache(maxsize=None)
def days(sym: str) -> tuple[date, ...]:
    """Trading days with real option data (the full 42-leg book)."""
    out = []
    for f in CACHE.glob(f"opt_{sym}_*_c1_CE_k+0.csv"):
        d = date.fromisoformat(f.name.split("_")[2])
        if f.stat().st_size > 200:
            out.append(d)
    return tuple(sorted(out))


def nearest_expiry(sym: str, d: date) -> date:
    """Nearest weekly expiry on or after d (rule + holiday shift; days after the cache are assumed to be trading days)."""
    trading, last = set(days(sym)), days(sym)[-1]
    for i in range(0, 15):
        c = d + timedelta(days=i)
        if c.weekday() != EXPIRY_WEEKDAY[sym]:
            continue
        e = c
        while e > d and not (e in trading if e <= last else e.weekday() < 5):
            e -= timedelta(days=1)
        if e >= d:
            return e
    raise ValueError(f"no expiry found for {sym} {d}")


def dte(sym: str, d: date) -> int:
    """Trading days to expiry (0 = expiry day)."""
    e = nearest_expiry(sym, d)
    trading, last = set(days(sym)), days(sym)[-1]
    n, x = 0, d
    while x < e:
        x += timedelta(days=1)
        if (x in trading) if x <= last else x.weekday() < 5:
            n += 1
    return n


def book(sym: str, d: date) -> pd.DataFrame:
    """All legs of one day: m (bar 0..374), side, k, strike, open, high, low, close, iv, volume, oi, spot. Pickled after the first read."""
    p = PANEL / f"{sym}_{d}.pkl"
    if p.exists():
        return pd.read_pickle(p)
    parts = []
    for side in ("CE", "PE"):
        for k in range(-10, 11):
            f = CACHE / f"opt_{sym}_{d}_c1_{side}_k{k:+d}.csv"
            if not f.exists():
                continue
            x = pd.read_csv(f)
            if x.empty:
                continue
            x["side"], x["k"] = side, k
            parts.append(x)
    if not parts:
        return pd.DataFrame()
    b = pd.concat(parts, ignore_index=True)
    t = pd.to_datetime(b["ts"])
    mins = t.dt.hour * 60 + t.dt.minute
    b = b[(mins >= OPEN_MIN) & (mins < OPEN_MIN + N_BARS)].copy()
    b["m"] = (mins.loc[b.index] - OPEN_MIN).astype(int)
    b = b.drop(columns=["ts"])
    for c in ("open", "high", "low", "close", "iv", "volume", "oi", "strike", "spot"):
        b[c] = pd.to_numeric(b[c], errors="coerce")
    b.to_pickle(p)
    return b


class Day:
    """One index-day of real option data with fast fixed-strike lookups."""

    def __init__(self, sym: str, d: date):
        self.sym, self.d = sym, d
        self.b = book(sym, d)
        self.ok = len(self.b) > 0
        if not self.ok:
            return
        atm = self.b[(self.b.side == "CE") & (self.b.k == 0)].drop_duplicates("m").set_index("m").sort_index()
        idx = pd.RangeIndex(N_BARS)
        self.spot = atm["spot"].reindex(idx).ffill().bfill().to_numpy()
        self.atm = atm["strike"].reindex(idx).ffill().bfill().to_numpy()
        self._ser: dict = {}
        self._arr: dict = {}
        self.expiry = nearest_expiry(sym, d)
        self.dte = dte(sym, d)
        self.grid = {}                                        # side -> (close[m, k], strike[m, k]) for k = -10..10
        for side in ("CE", "PE"):
            x = self.b[self.b.side == side].drop_duplicates(["m", "k"])
            cl = x.pivot(index="m", columns="k", values="close").reindex(index=idx, columns=range(-10, 11))
            st = x.pivot(index="m", columns="k", values="strike").reindex(index=idx, columns=range(-10, 11))
            self.grid[side] = (cl.to_numpy(), st.to_numpy())

    def series(self, side: str, strike: float) -> pd.DataFrame | None:
        """Fixed-strike 1-min bars (open/high/low/close/iv/volume), reindexed to 0..374. Missing minutes (strike outside ATM+-10 or no
        trade) are NaN in `close` before filling; `live` marks real bars. Returns None if the strike never appears."""
        key = (side, float(strike))
        if key not in self._ser:
            s = self.b[(self.b.side == side) & (self.b.strike == strike)].drop_duplicates("m").set_index("m").sort_index()
            if s.empty:
                self._ser[key] = None
            else:
                s = s.reindex(pd.RangeIndex(N_BARS))
                s["live"] = s["close"].notna()
                s[["close"]] = s[["close"]].ffill()
                for c in ("open", "high", "low"):
                    s[c] = s[c].fillna(s["close"])
                self._ser[key] = s
        return self._ser[key]

    def arrays(self, side: str, strike: float):
        """(open, high, low, close, live) numpy arrays of the fixed-strike series, or None."""
        key = (side, float(strike))
        if key not in self._arr:
            s = self.series(side, strike)
            self._arr[key] = None if s is None else tuple(s[c].to_numpy() for c in ("open", "high", "low", "close", "live"))
        return self._arr[key]

    def strike_near(self, m: int, offset_steps: int = 0) -> float:
        return float(self.atm[m] + offset_steps * STEP[self.sym])

    def strike_by_premium(self, side: str, m: int, target: float) -> float | None:
        """Strike whose close at bar m is closest to `target` rupees (AlphaEdge-style strike choice)."""
        cl, st = self.grid[side]
        row = np.abs(cl[m] - target)
        if np.all(np.isnan(row)):
            return None
        return float(st[m, int(np.nanargmin(row))])


def _first(mask: np.ndarray) -> int:
    i = np.flatnonzero(mask)
    return int(i[0]) if i.size else -1


def long_trade(D: "Day", side: str, strike: float, m: int, flat: int, sl_pct: float | None = None, tgt_pct: float | None = None,
               sl_rs: float | None = None, tgt_rs: float | None = None, slip_mult: float = 1.0, units: int | None = None) -> dict | None:
    """BUY `side` `strike` at the close of bar m (market, + slippage); exit from bar m+1: SL stop-market (min(SL, open) - slippage),
    target limit (at the target), SL first if one bar spans both, else flat at the close of `flat` (- slippage). Needs a real bar at m."""
    a = D.arrays(side, strike)
    if a is None or not a[4][m] or m + 1 > flat:
        return None
    o, h, l, c, _ = a
    sp = slip(D.sym, slip_mult)
    entry = c[m] * (1 + sp)
    SL = entry * (1 - sl_pct) if sl_pct is not None else (entry - sl_rs if sl_rs is not None else None)
    T = entry * (1 + tgt_pct) if tgt_pct is not None else (entry + tgt_rs if tgt_rs is not None else None)
    lo, hi = m + 1, flat + 1
    i_sl = _first(l[lo:hi] <= SL) if SL is not None else -1
    i_t = _first(h[lo:hi] >= T) if T is not None else -1
    if i_sl >= 0 and (i_t < 0 or i_sl <= i_t):
        x = lo + i_sl; px = min(SL, o[x]) * (1 - sp); why = "SL"
    elif i_t >= 0:
        x = lo + i_t; px = T; why = "TGT"
    else:
        x = flat; px = c[flat] * (1 - sp); why = "TIME"
    u = units or LOT[D.sym]
    g = (px - entry) * u
    return dict(day=D.d, sym=D.sym, side=side, strike=strike, m_in=m, m_out=x, entry=round(entry, 2), exit=round(px, 2), units=u,
                gross=g, net=g - fees(entry, px, u), why=why, dte=D.dte)


def short_leg(D: "Day", side: str, strike: float, m: int, flat: int, sl_pct: float | None, slip_mult: float = 1.0,
              units: int | None = None, stop_slip_rs: float = 0.0) -> dict | None:
    """SELL `side` `strike` at the close of bar m (market, - slippage); buy back on a stop at entry*(1+sl_pct) (max(SL, open) + slippage
    + stop_slip_rs rupees: fast-market stop fills) or at the close of `flat` (+ slippage)."""
    a = D.arrays(side, strike)
    if a is None or not a[4][m] or m + 1 > flat:
        return None
    o, h, l, c, _ = a
    sp = slip(D.sym, slip_mult)
    entry = c[m] * (1 - sp)
    x, why = flat, "TIME"
    px = c[flat] * (1 + sp)
    if sl_pct is not None:
        SL = entry * (1 + sl_pct)
        i = _first(h[m + 1:flat + 1] >= SL)
        if i >= 0:
            x = m + 1 + i; px = max(SL, o[x]) * (1 + sp) + stop_slip_rs; why = "SL"
    u = units or LOT[D.sym]
    g = (entry - px) * u
    return dict(day=D.d, sym=D.sym, side=side, strike=strike, m_in=m, m_out=x, entry=round(entry, 2), exit=round(px, 2), units=u,
                gross=g, net=g - fees(px, entry, u), why=why, dte=D.dte)


def fees(buy_px: float, sell_px: float, units: int, orders: int = 2) -> float:
    """Brokerage + GST + STT (sell side) + exchange + stamp (buy side) + SEBI for one round trip of `units`."""
    tb, ts = buy_px * units, sell_px * units
    brok = orders * COST["brokerage"]
    exch = COST["exch"] * (tb + ts)
    sebi = COST["sebi"] * (tb + ts)
    return brok + exch + sebi + COST["gst"] * (brok + exch + sebi) + COST["stt_sell"] * ts + COST["stamp_buy"] * tb


def slip(sym: str, mult: float = 1.0) -> float:
    return COST["slip"][sym] * mult


def long_exit(s: pd.DataFrame, entry: float, start: int, end: int, sl: float | None, tgt: float | None,
              sym: str, slip_mult: float = 1.0, trail: tuple[float, float] | None = None) -> tuple[int, float, str]:
    """Exit a LONG option position entered before bar `start`: scan bars start..end. SL is a stop-market (fills at min(SL, open), minus
    slippage), target a resting limit (fills at the target), SL first if one bar spans both. trail=(trigger, lock): once the high reaches
    entry*(1+trigger) the stop moves to entry*(1+lock). Flat at the close of `end` (minus slippage). Returns (bar, fill, reason)."""
    o, h, l, c = (s[x].to_numpy() for x in ("open", "high", "low", "close"))
    stop = sl
    for m in range(start, end + 1):
        if stop is not None and l[m] <= stop:
            return m, min(stop, o[m]) * (1 - slip(sym, slip_mult)), "SL" if stop == sl else "TRAIL"
        if tgt is not None and h[m] >= tgt:
            return m, tgt, "TGT"
        if trail is not None and h[m] >= entry * (1 + trail[0]):
            stop = max(stop or 0.0, entry * (1 + trail[1]))
    return end, c[end] * (1 - slip(sym, slip_mult)), "TIME"


def stats(p: pd.Series) -> dict:
    p = pd.Series(p, dtype=float)
    n = len(p)
    if n == 0:
        return dict(n=0, total=0.0, avg=0.0, win=np.nan, pf=np.nan, ci95=np.nan)
    gw, gl = p[p > 0].sum(), -p[p < 0].sum()
    return dict(n=n, total=round(p.sum(), 0), avg=round(p.mean(), 1), win=round((p > 0).mean(), 3),
                pf=round(gw / gl, 2) if gl > 0 else np.inf, ci95=round(1.96 * p.std(ddof=1) / np.sqrt(n), 1) if n > 1 else np.nan)


def max_drawdown(daily: pd.Series) -> float:
    eq = daily.cumsum()
    return float((eq.cummax() - eq).max()) if len(eq) else 0.0
