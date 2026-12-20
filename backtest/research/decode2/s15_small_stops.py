"""Step 15: AlphaEdge-style rupee exits with SMALL stops (Rs5-20), targets Rs10-20, same engine and costs as s14."""
from __future__ import annotations

import s14_daily_target as S

S.ENTRY = {"gated 25bps": ("gated", 25.0), "gated 15bps": ("gated", 15.0)}
S.EXIT = {f"-{a}/+{b}": ("rs", a, b) for a in (5, 10, 15, 20) for b in (10, 15, 20)}
S.GUARD = {"+15%/-5%": (0.15, 0.05), "no daily limit": (None, None)}
S.SIZE = {"1 lot/lakh": 1}
S.OUT_NAME = "s15_small_stops.csv"

if __name__ == "__main__":
    S.main()
