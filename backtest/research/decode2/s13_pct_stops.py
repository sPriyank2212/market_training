"""Step 13: stop a fixed % below entry (5-20%), with and without a % target, on the Momentum + range levels entries.

Same entries and fills as the live engine (fill one bar after the signal, full costs, real Dhan bars, 8 Oct 2025 - 18 Dec 2026).
  cap X%      stop = X% below entry (range target kept, usually far away)
  X% / 2X%    stop X% below, target 2X% above entry
Also a Rs1 lakh account with 1 lot fixed: worst day as % of the account that morning.
Picked after the 14 months were known: not a clean test.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

import s11_fixes as S  # sets up paths and imports
from s11_fixes import AF, MR, load_config

OUT = Path(__file__).parent / "out"
VARIANTS = {"now (live engine)": dict()}
for b in (False, True):
    tag = "one per burst, " if b else ""
    for p in (0.05, 0.10, 0.15, 0.20):
        VARIANTS[f"{tag}stop {p:.0%}"] = dict(burst1=b, stop=p)
        VARIANTS[f"{tag}stop {p:.0%} / target {2 * p:.0%}"] = dict(burst1=b, stop=p, tgt=2 * p)
VARIANTS["one entry per burst"] = dict(burst1=True)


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
        if len(open_until) >= MR.MAX_OPEN:
            continue
        o, h, l_, c, live, _, _ = legs[s["opt"]][s["strike"]]
        f = d + MR.DELAY
        if f > last or not live[f]:
            continue
        e = c[f] * (1 + AF.SLIP[MR.SYM])
        r = s["range"]
        sl, tg = e - MR.KS * r, e + MR.KT * r
        if v.get("stop"):
            sl = e * (1 - v["stop"])
        if v.get("tgt"):
            tg = e * (1 + v["tgt"])
        card = SimpleNamespace(m=f, units=MR.UNITS, entry=e, sl=sl, t1=tg, t2=tg)
        t = AF.trade_card(card, (o, h, l_, c, live), "card", False, last, AF.SLIP[MR.SYM])
        if t.get("verdict") != "TAKE":
            continue
        hh, mm = map(int, t["exit_time"].split(":"))
        open_until.append(hh * 60 + mm - AF.OPEN_MIN)
        rows.append(dict(date=f"{dd:%Y-%m-%d}", time=AF.hhmm(f), **t))
    return rows


def main():
    cfg = load_config("v4")
    days = [d.date() for d in pd.bdate_range(date(2025, 10, 8), date(2026, 12, 18))]
    alld = sorted(pd.read_pickle(OUT / "s8_cands_NIFTY.pkl").day.unique())
    out = []
    for name, v in VARIANTS.items():
        rows = []
        for dd in days:
            rows += day(cfg, dd, v)
        t = pd.DataFrame(rows)
        daily = t.groupby("date").pnl.sum().reindex(alld).fillna(0)
        cap = 100000 + daily.cumsum()
        prev = cap.shift().fillna(100000)
        ex = t.exit_reason.value_counts(normalize=True) * 100
        out.append(dict(version=name, net=round(t.pnl.sum()), six_months=round(t[t.date >= "2026-06-19"].pnl.sum()),
                        trades=len(t), win=round((t.pnl > 0).mean() * 100),
                        stop_hit=round(ex.get("SL", 0)), target_hit=round(ex.filter(like="T").drop("TIME", errors="ignore").sum()),
                        held_1515=round(ex.get("TIME", 0)),
                        worst_day=round(daily.min()), worst_day_pct=round((daily / prev * 100).min(), 1),
                        account_end=round(cap.iloc[-1]), lowest=round(cap.min()),
                        max_fall_pct=round(((cap.cummax() - cap) / cap.cummax()).max() * 100, 1),
                        months_up=int((t.assign(m=t.date.str[:7]).groupby("m").pnl.sum() > 0).sum())))
        print(f"  {name} done", flush=True)
    R = pd.DataFrame(out)
    R.to_csv(OUT / "s13_pct_stops.csv", index=False)
    pd.set_option("display.width", 250)
    print(R.to_string(index=False))


if __name__ == "__main__":
    main()
