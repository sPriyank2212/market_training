"""Multi-timeframe indicators for the Own scanner v6, built from Dhan's 5-min index candles (OHLC + volume).

15- and 30-min bars are exact aggregates of the 5-min bars (never mixed across days), and a higher-timeframe value is only used from the
moment its bar has COMPLETED (backward as-of join on the bar's close time) - so nothing after a 5-min bar's close leaks into it.
Indicators run over a few warm-up days before the day being scanned (RSI/ATR Wilder smoothing, MACD 12/26/9, day-anchored VWAP).
All functions are pure; NaN means "not enough history yet" and a rule that needs a NaN fails (same policy as the gate).
"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

STEP = 5                       # minutes of the base bars
WARM_DAYS = 8                  # prior trading days loaded as indicator warm-up (a 30-min MACD(26) needs ~2)


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    """Wilder RSI."""
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    r = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    return r.where(~((dn == 0) & (up > 0)), 100.0)             # only losses absent -> 100; warm-up NaN stays NaN


def macd_hist(close: pd.Series, fast: int = 12, slow: int = 26, sig: int = 9) -> pd.Series:
    line = ema(close, fast) - ema(close, slow)
    return line - line.ewm(span=sig, adjust=False, min_periods=sig).mean()


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    """Wilder ATR in index points."""
    pc = close.shift(1)
    tr = pd.concat([high - low, (high - pc).abs(), (low - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def vwap_by_day(df: pd.DataFrame) -> pd.Series:
    """Session-anchored VWAP from typical price x volume, up to and including each bar. NaN when the day has no volume yet."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    day = df["ts"].dt.strftime("%Y-%m-%d")
    pv = (tp * df["volume"]).groupby(day).cumsum()
    v = df["volume"].groupby(day).cumsum()
    return pv / v.where(v > 0)


def resample(df: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Aggregate 5-min bars into `minutes`-bars from the 09:15 open, inside each day. `ts_close` is the bar's NOMINAL end (start + minutes,
    never past 15:30), so a bar still forming is never treated as complete - the same answer in a live run and in a finished-day backtest."""
    d = df.sort_values("ts").copy()
    day = d["ts"].dt.strftime("%Y-%m-%d")
    mins = d["ts"].dt.hour * 60 + d["ts"].dt.minute - (9 * 60 + 15)
    d["_bin"] = mins // minutes
    d["_start"] = d["ts"].dt.normalize() + pd.Timedelta(hours=9, minutes=15) + pd.to_timedelta(d["_bin"] * minutes, unit="min")
    g = d.groupby([day, "_bin"], sort=True)
    out = g.agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
                volume=("volume", "sum"), start=("_start", "first")).reset_index(drop=True)
    close_of_day = out["start"].dt.normalize() + pd.Timedelta(hours=15, minutes=30)
    out["ts_close"] = (out["start"] + pd.Timedelta(minutes=minutes)).where(lambda x: x <= close_of_day, close_of_day)
    return out.drop(columns="start")


def _htf(base_close: pd.Series, df5: pd.DataFrame, minutes: int, tag: str) -> pd.DataFrame:
    """RSI / MACD histogram / ATR on `minutes` bars, joined onto the 5-min bars by the latest COMPLETED higher-timeframe bar."""
    b = resample(df5, minutes)
    b[f"rsi{tag}"] = rsi(b["close"])
    b[f"macd{tag}"] = macd_hist(b["close"])
    b[f"atr{tag}"] = atr(b["high"], b["low"], b["close"])
    left = pd.DataFrame({"ts_close": base_close.sort_values().to_numpy()})
    j = pd.merge_asof(left, b[["ts_close", f"rsi{tag}", f"macd{tag}", f"atr{tag}"]].sort_values("ts_close"), on="ts_close", direction="backward")
    return j.drop(columns="ts_close")


def features(df5: pd.DataFrame) -> pd.DataFrame:
    """One row per 5-min bar (same order as df5 sorted by ts), indexed by position. Columns: ts_close, rsi5/macd5/atr5, rsi15/macd15/atr15,
    rsi30/macd30/atr30, vwap, mom15, mom30 (close minus the close 15 / 30 min earlier, across days)."""
    d = df5.sort_values("ts").reset_index(drop=True)
    out = pd.DataFrame({"ts": d["ts"], "ts_close": d["ts"] + pd.Timedelta(minutes=STEP), "close": d["close"]})
    out["rsi5"], out["macd5"], out["atr5"] = rsi(d["close"]), macd_hist(d["close"]), atr(d["high"], d["low"], d["close"])
    for minutes, tag in ((15, "15"), (30, "30")):
        out = pd.concat([out, _htf(out["ts_close"], d, minutes, tag)], axis=1)
    out["vwap"] = vwap_by_day(d)
    out["mom15"], out["mom30"] = d["close"] - d["close"].shift(3), d["close"] - d["close"].shift(6)
    return out


def day_features(store, sym: str, day: date, warm_days: int = WARM_DAYS) -> pd.DataFrame:
    """Indicator rows for `day`'s bars, warmed up on the previous trading days (looks back at most 3 x warm_days calendar days)."""
    frames, n = [], 0
    for back in range(0, warm_days * 3 + 1):
        d = day - timedelta(days=back)
        if d.weekday() >= 5:
            continue
        f = store.get_day(sym, d)
        if not f.empty:
            frames.append(f)
            n += 1
            if n > warm_days:
                break
    if not frames:
        return pd.DataFrame()
    allb = pd.concat(frames[::-1], ignore_index=True)
    f = features(allb)
    return f[f["ts"].dt.strftime("%Y-%m-%d") == f"{day:%Y-%m-%d}"].reset_index(drop=True)


def passes(row, side: int, rules: dict) -> bool:
    """Do the v6 rules allow a candidate of direction `side` (+1 CE / -1 PE) on this bar? `row` is one features() row (+ the candidate's m5).
    Rules (all optional, all must hold; a needed NaN fails):
      vwap      true  -> price on the signal's side of VWAP
      macd15/30 true  -> MACD histogram of that timeframe has the signal's sign
      rsi15/30  [lo,hi] -> side*(RSI-50) strictly between lo and hi (e.g. [0, 25]: trending, not stretched)
      mom15/30  true  -> price change over that window has the signal's sign
      atr_k     k     -> |5-min burst| >= k x ATR(14) of the 5-min bars
    """
    def ok(x):
        return x is not None and x == x
    r = rules or {}
    if r.get("vwap"):
        if not (ok(row["vwap"]) and side * (row["close"] - row["vwap"]) > 0):
            return False
    for t in ("15", "30"):
        if r.get(f"macd{t}") and not (ok(row[f"macd{t}"]) and side * row[f"macd{t}"] > 0):
            return False
        if r.get(f"mom{t}") and not (ok(row[f"mom{t}"]) and side * row[f"mom{t}"] > 0):
            return False
        if r.get(f"rsi{t}"):
            lo, hi = r[f"rsi{t}"]
            if not (ok(row[f"rsi{t}"]) and lo < side * (row[f"rsi{t}"] - 50) < hi):
                return False
    if r.get("atr_k"):
        if not (ok(row["atr5"]) and ok(row.get("m5")) and abs(row["m5"]) >= r["atr_k"] * row["atr5"]):
            return False
    return True
