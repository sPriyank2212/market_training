"""Premium model.

SYNTH (default): Black-Scholes on the index spot path. Theta is NOT added separately — it emerges from
T shrinking bar by bar. Contract (strike) is fixed at entry from the entry-bar spot.
REAL: Dhan expired/rolling option history (see RealPremium) — falls back to SYNTH loudly if unavailable.

Per-bar premium range: for a fixed strike and the bar's end-time T, premium is monotonic in spot, so a
bar's premium high/low come from the bar's spot high/low (CE: high<-spot high; PE: high<-spot low).
This gives the exit simulator an intra-bar range so SL-vs-target ties can be detected.
No tick rounding, no slippage, no brokerage (approximate MARKET fill at the signal-bar close premium).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd
from scipy.stats import norm

MIN_PER_YEAR = 365.0 * 24 * 60
IST = "Asia/Kolkata"


# ------------------------------------------------------------------ Black-Scholes
def bs_price(S, K, T, r, sigma, is_call: bool):
    """European Black-Scholes, no dividends. Vectorised over S and T."""
    S, T = np.asarray(S, dtype=float), np.asarray(T, dtype=float)
    sq = sigma * np.sqrt(T)
    d1 = (np.log(S / K) + (r + 0.5 * sigma**2) * T) / sq
    d2 = d1 - sq
    if is_call:
        return S * norm.cdf(d1) - K * np.exp(-r * T) * norm.cdf(d2)
    return K * np.exp(-r * T) * norm.cdf(-d2) - S * norm.cdf(-d1)


def bs_delta(S, K, T, r, sigma, is_call: bool):
    d1 = (np.log(S / K) + (r + 0.5 * sigma**2) * T) / (sigma * np.sqrt(T))
    return norm.cdf(d1) if is_call else norm.cdf(d1) - 1.0


# ------------------------------------------------------------------ contract helpers
def expiry_datetime(day: date, index: str, cfg: dict) -> pd.Timestamp:
    """Nearest weekly expiry on/after `day`, at 15:30 IST. Uses the resolved list in cfg['synth']['expiry_dates'] (holiday shifts, see expiries.py)
    when attached; otherwise falls back to the plain weekday rule."""
    resolved = (cfg["synth"].get("expiry_dates") or {}).get(index)
    if resolved:
        nxt = [e for e in resolved if e >= day]
        if not nxt:
            raise ValueError(f"no resolved {index} expiry on/after {day}")
        d = nxt[0]
    else:
        wd = cfg["synth"]["expiry_weekday"][index]
        d = day + timedelta(days=(wd - day.weekday()) % 7)
    return pd.Timestamp(f"{d:%Y-%m-%d} {cfg['data']['market_close']}", tz=IST)


def strike_for(spot: float, side: int, index: str, cfg: dict) -> float:
    """ATM strike (nearest step), optionally N steps ITM (CE: lower strike, PE: higher strike)."""
    step = cfg["synth"]["strike_step"][index]
    atm = round(spot / step) * step
    return atm - side * cfg["synth"]["itm_steps"] * step


def years_to_expiry(now: pd.Series | pd.Timestamp, expiry: pd.Timestamp, cfg: dict):
    """Calendar time to expiry in years, floored at synth.min_T_minutes (guards expiry-day T -> 0)."""
    mins = (expiry - now) / pd.Timedelta(minutes=1)
    return np.maximum(np.asarray(mins, dtype=float), cfg["synth"]["min_T_minutes"]) / MIN_PER_YEAR


@dataclass(frozen=True)
class Contract:
    index: str
    side: int          # +1 CE, -1 PE
    strike: float
    expiry: pd.Timestamp
    mode: str          # "synth" | "real"

    @property
    def label(self) -> str:
        return f"{self.index} {self.expiry:%d%b%y} {self.strike:.0f} {'CE' if self.side > 0 else 'PE'}"


def synth_path(feat: pd.DataFrame, i0: int, side: int, index: str, cfg: dict):
    """Contract fixed at the entry bar (row i0); premium path (close/high/low per bar) from i0 onward.
    Returns (Contract, DataFrame[ts, ts_close, p_close, p_high, p_low])."""
    s = cfg["synth"]
    row = feat.iloc[i0]
    expiry = expiry_datetime(row["ts"].date(), index, cfg)
    K = strike_for(float(row["close"]), side, index, cfg)
    if s.get("dynamic_itm", False):
        # research doc Section 6: if the ATM premium is below the C8 sanity band, step ONE strike ITM; never step OTM.
        lo = cfg["gate"]["premium_band"][index][0]
        T0 = float(years_to_expiry(row["ts_close"], expiry, cfg))
        p_atm = float(bs_price(float(row["close"]), K, T0, s["risk_free"], s["iv"][index], side > 0))
        if p_atm < lo:
            K = K - side * s["strike_step"][index]
    c = Contract(index, side, K, expiry, "synth")
    f = feat.iloc[i0:]
    T = years_to_expiry(f["ts_close"], expiry, cfg)          # time at each bar's END
    is_call, iv, r = side > 0, s["iv"][index], s["risk_free"]
    p_close = bs_price(f["close"].to_numpy(), K, T, r, iv, is_call)
    p_hi_spot = bs_price(f["high"].to_numpy(), K, T, r, iv, is_call)
    p_lo_spot = bs_price(f["low"].to_numpy(), K, T, r, iv, is_call)
    hi, lo = (p_hi_spot, p_lo_spot) if is_call else (p_lo_spot, p_hi_spot)
    out = pd.DataFrame({"ts": f["ts"].to_numpy(), "ts_close": f["ts_close"].to_numpy(),
                        "p_close": p_close, "p_high": np.maximum.reduce([hi, lo, p_close]),
                        "p_low": np.minimum.reduce([hi, lo, p_close])})
    out["ts"] = pd.to_datetime(out["ts"]).dt.tz_convert(IST) if out["ts"].dt.tz is not None else out["ts"]
    return c, out.reset_index(drop=True)


# ------------------------------------------------------------------ REAL mode
class RealPremiumUnavailable(RuntimeError):
    pass


# Dhan rolling-option history (read-only, POST /charts/rollingoption): 1-minute bars of the ATM+k strike, expiryFlag WEEK, expiryCode 1 =
# nearest weekly. The strike rolls with spot, so a FIXED contract K is stitched together minute by minute from whichever k has strike == K.
_OPT_SEC = {"NIFTY": (13, "NSE_FNO"), "SENSEX": (51, "BSE_FNO")}
_OPT_KS = range(-10, 11)                      # API maximum
_OPT_COLS = ["timestamp", "open", "high", "low", "close", "iv", "volume", "oi", "strike", "spot"]
_MIN_BARS = 30                                # fewer real bars than this for the chosen strike -> unavailable (loud synth fallback)


def _opt_cache_dir(cfg: dict):
    from pathlib import Path
    d = Path(__file__).resolve().parent / "data" / "cache" / "signals"   # persistent, independent of any temporary candle cache; same files/naming as research/signals/fetch_data.py
    d.mkdir(parents=True, exist_ok=True)
    return d


def _fetch_opt_leg(cfg: dict, index: str, day: date, side: int, k: int) -> pd.DataFrame:
    import time as _t
    f = _opt_cache_dir(cfg) / f"opt_{index}_{day}_c1_{'CE' if side > 0 else 'PE'}_k{k:+d}.csv"
    if f.exists():
        return pd.read_csv(f)
    from dhan_client import DhanClient
    if "_dhan_client" not in cfg:
        cfg["_dhan_client"] = DhanClient(cfg)
    cl = cfg["_dhan_client"]
    sec, seg = _OPT_SEC[index]
    body = {"exchangeSegment": seg, "interval": "1", "securityId": sec, "instrument": "OPTIDX", "expiryFlag": "WEEK", "expiryCode": 1,
            "strike": "ATM" if k == 0 else f"ATM{k:+d}", "drvOptionType": "CALL" if side > 0 else "PUT",
            "requiredData": ["open", "high", "low", "close", "iv", "volume", "strike", "oi", "spot"], "fromDate": str(day), "toDate": str(day)}
    r = cl.post("/charts/rollingoption", body)
    _t.sleep(0.2)
    leg = (r.get("data") or {}).get("ce" if side > 0 else "pe") or {}
    df = pd.DataFrame({c: leg.get(c) or [] for c in _OPT_COLS})
    if len(df):
        df.insert(0, "ts", pd.DatetimeIndex(pd.to_datetime(df.pop("timestamp"), unit="s", utc=True)).tz_convert(IST).strftime("%Y-%m-%d %H:%M:%S"))
    else:
        df = df.drop(columns="timestamp"); df.insert(0, "ts", [])
    df.to_csv(f, index=False)                                   # empty answers are cached too (header only)
    return df


def _day_option_bars(cfg: dict, index: str, day: date, side: int) -> pd.DataFrame:
    cache = cfg.setdefault("_opt_day", {})
    key = (index, day, side)
    if key not in cache:
        parts = []
        for k in _OPT_KS:
            try:
                df = _fetch_opt_leg(cfg, index, day, side, k)
            except Exception as e:
                if "TokenExpired" in type(e).__name__:
                    raise
                continue                                       # a k the API rejects is simply absent
            if len(df):
                parts.append(df)
        if not parts:
            raise RealPremiumUnavailable(f"no option bars for {index} {day}")
        a = pd.concat(parts)
        a["ts"] = pd.to_datetime(a["ts"]).dt.tz_localize(IST)
        cache[key] = a.dropna(subset=["strike", "close"])
    return cache[key]


def _strike_series(cfg: dict, bars: pd.DataFrame, index: str, day: date, side: int, K: float) -> pd.DataFrame:
    """Fixed-strike series, cached per (index, day, side, K), returned as 5-minute bars (p_close/p_high/p_low, label = bar start).
    Built once per strike instead of once per candidate (this was the slow part of real mode)."""
    cache = cfg.setdefault("_opt_ser", {})
    key = (index, day, side, K)
    if key not in cache:
        s = bars[bars["strike"] == K].drop_duplicates("ts").set_index("ts").sort_index()
        if len(s) < _MIN_BARS:
            raise RealPremiumUnavailable(f"only {len(s)} real 1-min bars for strike {K:.0f}")
        s = s.reindex(pd.date_range(s.index[0], s.index[-1], freq="1min"))
        s["close"] = s["close"].ffill()                         # an illiquid minute keeps the last traded price
        for c in ("high", "low"):
            s[c] = s[c].fillna(s["close"])
        r = s.resample("5min", label="left", closed="left")
        cache[key] = pd.DataFrame({"p_close": r["close"].last(), "p_high": r["high"].max(), "p_low": r["low"].min()}).dropna(subset=["p_close"])
        cache[(key, "m1")] = s["close"]
    return cache[key]


def real_path(feat: pd.DataFrame, i0: int, side: int, index: str, cfg: dict):
    """Same contract as synth_path, with REAL 1-min option prices. Strike = ATM at the entry bar's spot (one step ITM if the real premium is
    below the C8 band, as in synth). Per 5-min bar: p_close = close of the last 1-min bar, p_high/p_low = max high / min low of its 1-min bars;
    a 5-min window with no real bar carries the previous close."""
    s = cfg["synth"]
    row = feat.iloc[i0]
    day = row["ts"].date()
    expiry = expiry_datetime(day, index, cfg)
    bars = _day_option_bars(cfg, index, day, side)
    K = strike_for(float(row["close"]), side, index, cfg)
    ser = _strike_series(cfg, bars, index, day, side, K)
    entry_min = row["ts_close"] - pd.Timedelta(minutes=1)
    m1 = cfg["_opt_ser"][((index, day, side, K), "m1")]
    if s.get("dynamic_itm", False) and entry_min in m1.index and float(m1.at[entry_min]) < cfg["gate"]["premium_band"][index][0]:
        K = K - side * s["strike_step"][index]
        ser = _strike_series(cfg, bars, index, day, side, K)
    f = feat.iloc[i0:]
    out = ser[["p_close", "p_high", "p_low"]].reindex(pd.DatetimeIndex(f["ts"]))
    out["p_close"] = out["p_close"].ffill()
    if out["p_close"].isna().any():
        raise RealPremiumUnavailable(f"no real bar at entry {row['ts_close']}")
    out["p_high"] = out["p_high"].fillna(out["p_close"]).clip(lower=out["p_close"])
    out["p_low"] = out["p_low"].fillna(out["p_close"]).clip(upper=out["p_close"])
    out.insert(0, "ts_close", f["ts_close"].to_numpy())
    out.insert(0, "ts", f["ts"].to_numpy())
    return Contract(index, side, K, expiry, "real"), out.reset_index(drop=True)


def get_path(feat, i0, side, index, cfg):
    """Dispatch on cfg['mode']; REAL failure falls back to SYNTH with a LOUD warning."""
    if cfg["mode"] == "real":
        try:
            return real_path(feat, i0, side, index, cfg)
        except Exception as e:
            if "TokenExpired" in type(e).__name__:
                raise
            cfg["_real_fallbacks"] = cfg.get("_real_fallbacks", 0) + 1
            print(f"!!! WARNING: REAL premium unavailable ({e}); FALLING BACK TO SYNTH for this signal !!!")
    return synth_path(feat, i0, side, index, cfg)
