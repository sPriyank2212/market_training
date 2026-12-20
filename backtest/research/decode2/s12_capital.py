"""Step 12: each s11 version as an account that starts with Rs 1,00,000 on 8 Oct 2025, run to 18 Dec 2026 on real Dhan bars.

Trades come from s11 (same entries, exits, fill one bar after the signal). The account adds what the trade-by-trade view leaves out:
  cash     an entry is taken only if the cash not tied up in open positions pays for it (premium x 65 x lots)
  fees     slippage is in the prices; brokerage, GST, STT, exchange and stamp are worked out for the real number of lots
  ruin     an account that can no longer pay for one lot stops trading
Sizing:
  fixed    1 lot (65) per entry, as in all the research so far
  growing  each entry uses up to 25% of the account (cash + open positions at cost), at least 1 lot, so size follows the account
  stepped  1 lot for every full Rs 1,00,000 in the account, set at the start of each month (at least 1)
Writes out/s12_capital.csv, out/s12_curves.csv and out/s12_trades.csv.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("s11", HERE / "s11_fixes.py")
s11 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s11)
AF, MR = s11.AF, s11.MR
START = 100_000.0
LOT = 65
SHARE = 0.25
KEEP = ["now (live engine)", "one entry per burst", "one position at a time", "clean range", "stop capped at 30%",
        "clean range + one per burst"]


def minute(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:5]) - AF.OPEN_MIN


def account(t: pd.DataFrame, sizing: str, days: list[str]):
    cash, open_pos, rows, curve = START, [], [], []
    month, month_lots = None, 1
    for d in days:
        if d[:7] != month:
            month, month_lots = d[:7], max(1, int(cash // 100_000))
        g = t[t.date == d].sort_values("time")
        events = []
        for r in g.itertuples():
            events.append((minute(r.time), 1, r))
        for r_ in sorted(events, key=lambda e: e[0]):
            m, _, r = r_
            for p in [p for p in open_pos if p["exit_m"] <= m]:      # settle positions closed before this entry
                cash += p["proceeds"]; open_pos.remove(p)
            cost1 = r.entry * LOT
            equity = cash + sum(p["cost"] for p in open_pos)
            if sizing == "fixed":
                lots = 1
            elif sizing == "stepped":
                lots = month_lots
            else:
                lots = max(1, int(SHARE * equity // cost1))
            lots = min(lots, int(cash // cost1))
            if lots < 1:
                rows.append(dict(date=d, time=r.time, lots=0, pnl=0.0, skipped="no cash"))
                continue
            units = lots * LOT
            fee = AF.fees(r.entry, r.exit, units, orders=2)
            pnl = (r.exit - r.entry) * units - fee
            cash -= r.entry * units
            open_pos.append(dict(exit_m=minute(r.exit_time), cost=r.entry * units, proceeds=r.entry * units + pnl))
            rows.append(dict(date=d, time=r.time, lots=lots, pnl=pnl, skipped=""))
        for p in open_pos:                                            # everything is flat by 15:15
            cash += p["proceeds"]
        open_pos = []
        curve.append(dict(date=d, capital=cash))
    return pd.DataFrame(rows), pd.DataFrame(curve)


def main():
    cfg = s11.load_config("v4")
    alld = sorted(pd.read_pickle(HERE / "out" / "s8_cands_NIFTY.pkl").day.unique())
    bdays = [d.date() for d in pd.bdate_range(date(2025, 10, 8), date(2026, 12, 18))]
    out, curves, trades = [], [], []
    for name in KEEP:
        rows = []
        for dd in bdays:
            rows += s11.day(cfg, dd, s11.VARIANTS[name])
        t = pd.DataFrame(rows)
        for sizing in ("fixed", "stepped", "growing"):
            led, cur = account(t, sizing, alld)
            cap = cur.capital
            peak = cap.cummax()
            dd_pct = ((peak - cap) / peak).max() * 100
            daily = cap.diff().fillna(cap.iloc[0] - START)
            took = led[led.lots > 0]
            out.append(dict(version=name, sizing=sizing, start=START, end=round(cap.iloc[-1]), return_pct=round((cap.iloc[-1] / START - 1) * 100, 1),
                            lowest=round(min(START, cap.min())), max_fall_pct=round(dd_pct, 1), worst_day=round(daily.min()),
                            worst_day_pct=round((daily / cap.shift().fillna(START)).min() * 100, 1), trades=len(took),
                            skipped_no_cash=int((led.skipped == "no cash").sum()), max_lots=int(took.lots.max()) if len(took) else 0,
                            win=round((took.pnl > 0).mean() * 100) if len(took) else 0,
                            months_up=int((cur.assign(m=cur.date.str[:7]).groupby("m").capital.last().diff().fillna(
                                cur.groupby(cur.date.str[:7]).capital.last().iloc[0] - START) > 0).sum())))
            curves.append(cur.assign(version=name, sizing=sizing))
            trades.append(led.assign(version=name, sizing=sizing))
        print(f"  {name} done", flush=True)
    R = pd.DataFrame(out)
    R.to_csv(HERE / "out" / "s12_capital.csv", index=False)
    pd.concat(curves).to_csv(HERE / "out" / "s12_curves.csv", index=False)
    pd.concat(trades).to_csv(HERE / "out" / "s12_trades.csv", index=False)
    pd.set_option("display.width", 250)
    print(R.to_string(index=False))


if __name__ == "__main__":
    main()
