"""Strategy step 9: walk-forward choice among a SMALL family of simple rules (fixed before any result was seen).

Rules (all on the s8 candidates, exits 8x / 6x option range, up to 3 open):
  side agrees with EMA5-EMA20; the 5-min index move with the trade >= mom (15 / 25 / 35 bps); optional: option above its own VWAP;
  optional: the slower EMA20-EMA50 agrees too; last entry 14:00 or 15:00.  -> 24 rules.
Each month: pick the rule with the best t-stat of daily net P&L on all earlier days (at least 60, and at least 40 trades), trade it
blind that month. Also shown: each rule's own walk-forward months (no picking), so the spread of outcomes is visible.
"""
from __future__ import annotations

import importlib.util
import itertools
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("s8w", HERE / "s8_walk.py")
s8w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s8w)
s6 = s8w.s6
OUT = HERE / "out"


def main(sym="NIFTY"):
    c = pd.read_pickle(OUT / f"s8_cands_{sym}.pkl").sort_values(["day", "d", "side"]).reset_index(drop=True)
    c["month"] = c.day.str[:7]
    months = sorted(c.month.unique())
    net, gross, xb = c.net.to_numpy(), c.gross.to_numpy(), c.exit_bar.to_numpy()
    base = (np.sign(c.i_ema5_20_bps) == c.side).to_numpy()
    rules = {}
    for mom, vw, slow, cut in itertools.product((15, 25, 35), (True, False), (True, False), (285, 345)):
        ok = base & (c.w_ret5_bps >= mom).to_numpy() & (c.d <= cut).to_numpy()
        if vw:
            ok &= (c.opt_vwap > 0).to_numpy()
        if slow:
            ok &= (c.w_ema20_50_bps > 0).to_numpy()
        rules[f"mom>={mom} vwap={'y' if vw else 'n'} slowEMA={'y' if slow else 'n'} until={'14:00' if cut == 285 else '15:00'}"] = ok
    # full ledgers per rule once (position limits are within a day, so a month's trades don't depend on other months)
    led = {k: s6.simulate(c, ok, net, gross, xb, 3) for k, ok in rules.items()}
    daily = {k: v.groupby("day").net.sum() for k, v in led.items()}
    alldays = sorted(c.day.unique())
    first_trade_month = None
    picks, parts = [], []
    for M in months:
        prior = [d for d in alldays if d < M + "-01"]
        if len(prior) < 60:
            continue
        first_trade_month = first_trade_month or M
        best, best_t = None, -1e9
        for k in rules:
            dd = daily[k].reindex(prior).fillna(0)
            n_tr = int((led[k].day < M + "-01").sum())
            if n_tr < 40 or dd.std() == 0:
                continue
            t = dd.mean() / (dd.std() / np.sqrt(len(dd)))
            if t > best_t:
                best, best_t = k, t
        lm = led[best][led[best].day.str[:7] == M]
        picks.append(dict(month=M, rule=best, past_t=round(best_t, 2), trades=len(lm), net=round(lm.net.sum())))
        parts.append(lm)
    P = pd.DataFrame(picks)
    W = pd.concat(parts)
    tdays = [d for d in alldays if d >= first_trade_month + "-01"]
    print("walk-forward pick each month (rule chosen on earlier days only):")
    print(P.to_string(index=False))
    print("\nwalk-forward total:", s6.stats(W, tdays))
    rows = []
    for k, v in led.items():
        s = s6.stats(v[v.day >= first_trade_month + "-01"], tdays)
        rows.append(dict(rule=k, **s))
    R = pd.DataFrame(rows).sort_values("net", ascending=False)
    R.to_csv(OUT / f"s9_rules_{sym}.csv", index=False)
    print(f"\nevery rule over the same months ({first_trade_month}..), not picked - spread of outcomes:")
    print(f"positive: {(R.net > 0).sum()} of {len(R)}; median {R.net.median():+,.0f}")
    print(R.head(6).to_string(index=False))
    print(R.tail(3).to_string(index=False))
    W.to_csv(OUT / f"s9_walk_trades_{sym}.csv", index=False)


if __name__ == "__main__":
    main()
