"""Real Dhan option prices for the day IN PROGRESS (used by live_engines.py).

premium.py's real mode reads each option leg from a per-day disk cache. That is right for finished days but wrong for today: a half-finished
day would be frozen on disk. This module swaps in a fetcher that, for TODAY only, asks Dhan (read-only /charts/rollingoption) every time and
never writes the cache; every other day still uses the normal cache. It also narrows the strikes pulled to ATM +/- 5 (11 legs per index and
side instead of 21) because the legs are re-fetched every cycle, and only for index/sides that actually have a candidate.
A trade with no real price is skipped (backtest.run_day, reason NOREAL); nothing is ever modelled.
"""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

import premium as P

TZ = ZoneInfo("Asia/Kolkata")
LIVE_KS = range(-5, 6)
_installed = False


def fetch_leg_today(cfg: dict, index: str, day: date, side: int, k: int) -> pd.DataFrame:
    """One ATM+k leg for `day` straight from Dhan; same columns as the cached files (ts string, open..spot). Not cached."""
    import time as _t
    from dhan_client import DhanClient
    if "_dhan_client" not in cfg:
        cfg["_dhan_client"] = DhanClient(cfg)
    sec, seg = P._OPT_SEC[index]
    body = {"exchangeSegment": seg, "interval": "1", "securityId": sec, "instrument": "OPTIDX", "expiryFlag": "WEEK", "expiryCode": 1,
            "strike": "ATM" if k == 0 else f"ATM{k:+d}", "drvOptionType": "CALL" if side > 0 else "PUT",
            "requiredData": ["open", "high", "low", "close", "iv", "volume", "strike", "oi", "spot"], "fromDate": str(day), "toDate": str(day)}
    r = cfg["_dhan_client"].post("/charts/rollingoption", body)
    _t.sleep(0.2)
    leg = (r.get("data") or {}).get("ce" if side > 0 else "pe") or {}
    df = pd.DataFrame({c: leg.get(c) or [] for c in P._OPT_COLS})
    if len(df):
        df.insert(0, "ts", pd.DatetimeIndex(pd.to_datetime(df.pop("timestamp"), unit="s", utc=True)).tz_convert(P.IST).strftime("%Y-%m-%d %H:%M:%S"))
    else:
        df = df.drop(columns="timestamp")
        df.insert(0, "ts", [])
    return df


def install() -> None:
    """Patch premium.py (in this process only): today's legs are fetched fresh and uncached, and the strike range is ATM +/- 5."""
    global _installed
    if _installed:
        return
    orig = P._fetch_opt_leg

    def wrapped(cfg: dict, index: str, day: date, side: int, k: int) -> pd.DataFrame:
        if day == datetime.now(TZ).date():
            return fetch_leg_today(cfg, index, day, side, k)
        return orig(cfg, index, day, side, k)

    P._fetch_opt_leg = wrapped
    P._OPT_KS = LIVE_KS
    _installed = True
