"""Step 11: what went wrong in Momentum + range levels, and candidate fixes, all on the engine's own code and real Dhan bars.

Found: the option's 'average 1-min range' (EMA of high-low from 09:15) is inflated by the opening minutes, so morning trades get a stop
below zero and an unreachable target: they are held to 15:15. And a burst of signal minutes stacks up to 3 lots on one move.
Variants (same entries, fill one bar after the signal as live, full costs, 8 Oct 2025 - 18 Dec 2026):
  burst1   one entry per burst (a run of consecutive signal minutes on the same side)
  open1    at most one position open
  clean    range = mean high-low of the last 14 minutes, ignoring 09:15-09:19 (bars 0-4)
  cap30    stop no more than 30% below entry
These were looked at after the 14 months were known: a pick from them is not a clean test either.
"""
from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

BT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BT))
os.environ.setdefault("BACKTEST_VERSION", "v4")
import alphaedge_fixed as AF  # noqa: E402
import momentum_range as MR  # noqa: E402
from dhan_client import load_config  # noqa: E402

VARIANTS = {
    "now (live engine)": dict(),
    "one entry per burst": dict(burst1=True),
    "one position at a time": dict(open1=True),
    "clean range": dict(clean=True),
    "stop capped at 30%": dict(cap=0.30),
    "clean range + one per burst": dict(clean=True, burst1=True),
    "clean range + one at a time": dict(clean=True, open1=True),
    "one per burst + stop cap 30%": dict(burst1=True, cap=0.30),
}


def clean_range(h, l_, d):
    lo = max(5, d - 13)
    if d < lo:
        return np.nan
    return float(np.mean(h[lo:d + 1] - l_[lo:d + 1]))


def day(cfg, dd, v):
    bars = {o: AF.day_bars(cfg, MR.SYM, dd, 1 if o == "CE" else -1) for o in ("CE", "PE")}
    last = AF.N_BARS - 1
    spot = MR._spot(bars["CE"], bars["PE"], last)
    if spot is None:
        return []
    legs = {o: MR._strike_arrays(b, last) for o, b in bars.items() if b is not None}
    rows, open_until, prev = [], [], None
    for s in MR.signals(spot, legs, last, "gated"):
        d = s["d"]
        new_burst = prev is None or not (d == prev[0] + 1 and s["side"] == prev[1])
        prev = (d, s["side"])
        if v.get("burst1") and not new_burst:
            continue
        open_until = [x for x in open_until if x >= d]
        if len(open_until) >= (1 if v.get("open1") else MR.MAX_OPEN):
            continue
        o, h, l_, c, live, _, _ = legs[s["opt"]][s["strike"]]
        f = d + MR.DELAY
        if f > last or not live[f]:
            continue
        e = c[f] * (1 + AF.SLIP[MR.SYM])
        r = clean_range(h, l_, d) if v.get("clean") else s["range"]
        r = max(r, MR.MIN_RANGE) if r == r else s["range"]
        sl = e - MR.KS * r
        if v.get("cap"):
            sl = max(sl, e * (1 - v["cap"]))
        card = SimpleNamespace(m=f, units=MR.UNITS, entry=e, sl=sl, t1=e + MR.KT * r, t2=e + MR.KT * r)
        t = AF.trade_card(card, (o, h, l_, c, live), "card", False, last, AF.SLIP[MR.SYM])
        if t.get("verdict") != "TAKE":
            continue
        hh, mm = map(int, t["exit_time"].split(":"))
        open_until.append(hh * 60 + mm - AF.OPEN_MIN)
        rows.append(dict(date=f"{dd:%Y-%m-%d}", time=AF.hhmm(f), stop_pct=(e - sl) / e * 100, **t))
    return rows


def main():
    cfg = load_config("v4")
    days = [d.date() for d in pd.bdate_range(date(2025, 10, 8), date(2026, 12, 18))]
    alld = sorted(pd.read_pickle(Path(__file__).parent / "out" / "s8_cands_NIFTY.pkl").day.unique())
    out, ledg = [], {}
    for name, v in VARIANTS.items():
        rows = []
        for dd in days:
            rows += day(cfg, dd, v)
        t = pd.DataFrame(rows)
        ledg[name] = t
        daily = t.groupby("date").pnl.sum().reindex(alld).fillna(0)
        cum = daily.cumsum()
        six = t[t.date >= "2026-06-19"].pnl.sum()
        out.append(dict(variant=name, net=round(t.pnl.sum()), six_months=round(six), trades=len(t), win=round((t.pnl > 0).mean() * 100),
                        worst_day=round(daily.min()), max_fall=round((cum.cummax() - cum).max()),
                        t=round(daily.mean() / (daily.std() / np.sqrt(len(daily))), 2),
                        months_up=int((t.assign(m=t.date.str[:7]).groupby("m").pnl.sum() > 0).sum()),
                        held_to_1515=round((t.exit_reason == "TIME").mean() * 100), median_stop_pct=round(t.stop_pct.median())))
        print(f"  {name} done", flush=True)
    R = pd.DataFrame(out)
    R.to_csv(Path(__file__).parent / "out" / "s11_fixes.csv", index=False)
    print(R.to_string(index=False))
    w = ledg["now (live engine)"]
    print("\n17 Dec under each variant:", {k: round(v[v.date == "2026-12-17"].pnl.sum()) for k, v in ledg.items()})


if __name__ == "__main__":
    main()
