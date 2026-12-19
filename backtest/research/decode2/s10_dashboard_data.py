"""Data files for the "Momentum + range levels" dashboard, made by the engine itself (momentum_range.py) on real Dhan 1-min option bars.

trades.json   every trade of the engine, 8 Oct 2025 - 18 Dec 2026, live setting (fill one bar after the signal), 'gated' = the rule,
              'ungated' = the bare core; plus AlphaEdge fixed / + half-exits trades (gated) from the six-month export for comparison
evidence.json the research checks: fill delay 0/1/2 minutes (engine, gated), the 24 simple rules (s9, walk-forward months), and the
              walk-forward entry models on every feature vs the simple rule (s8)
Each file is {rows, meta}; meta holds this script's and the engine's code, as read from disk.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
BT = HERE.parents[1]
sys.path.insert(0, str(BT))
os.environ.setdefault("BACKTEST_VERSION", "v4")
import momentum_range as MR  # noqa: E402
from dhan_client import load_config  # noqa: E402

OUT = BT / "exports" / "strategy" / "momentum" / "dashboard"
LO, HI = date(2025, 10, 8), date(2026, 12, 18)
SIX = BT / "exports" / "strategy" / "six_months" / "trades.csv"


def meta(inputs: str) -> list[dict]:
    return [dict(label="s10_dashboard_data.py", value=Path(__file__).read_text(), type="code", lang="python"),
            dict(label="momentum_range.py", value=(BT / "momentum_range.py").read_text(), type="code", lang="python"),
            dict(label="Input", value=inputs)]


def clean(df: pd.DataFrame) -> list[dict]:
    return json.loads(df.astype(object).where(df.notna(), None).to_json(orient="records"))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = load_config("v4")
    g, u = MR.ledgers(cfg, LO, HI)
    rows = []
    for kind, led in (("gated", g), ("ungated", u)):
        t = pd.DataFrame(led)
        t = t[t.verdict == "TAKE"]
        rows.append(pd.DataFrame(dict(engine="Momentum + range levels", kind=kind, date=t.date, time=t.time, signal=t.signal,
                                      contract=t.contract, exit_reason=t.exit_reason, entry=t.entry, exit=t.exit,
                                      pnl=t.pnl_gross.round(0), pnl_net=t.pnl.round(0), exit_time=t.exit_time)))
    ae = pd.read_csv(SIX)
    ae = ae[ae.engine.str.startswith("AlphaEdge") & (ae.kind == "gated")]
    rows.append(pd.DataFrame(dict(engine=ae.engine, kind="gated", date=ae.date, time=ae.time, signal=ae.time, contract=ae.contract,
                                  exit_reason=ae.exit_reason, entry=ae.entry, exit=ae.exit, pnl=ae.pnl.round(0), pnl_net=ae.pnl_net.round(0),
                                  exit_time=ae.exit_time)))
    T = pd.concat(rows, ignore_index=True).sort_values(["date", "time", "engine"]).reset_index(drop=True)
    T.insert(0, "id", range(1, len(T) + 1))
    T["month"] = T.date.str[:7]
    json.dump(dict(rows=clean(T), meta=meta("cached Dhan rolling-option bars (backtest/data/cache/signals), 8 Oct 2025 - 18 Dec 2026; "
                                            "AlphaEdge rows: backtest/exports/strategy/six_months/trades.csv")),
              open(OUT / "trades.json", "w"), allow_nan=False)

    ev = []
    for dl in (0, 1, 2):
        gg, _ = MR.ledgers(cfg, LO, HI, delay=dl)
        t = pd.DataFrame(gg)
        t = t[t.verdict == "TAKE"]
        ev.append(dict(test="delay", label=f"Filled {dl} min after the signal" + (" (live setting)" if dl == MR.DELAY else ""),
                       net=round(t.pnl.sum()), trades=len(t), win=round((t.pnl > 0).mean() * 100), t=None))
    s9 = pd.read_csv(HERE / "out" / "s9_rules_NIFTY.csv")
    for r in s9.itertuples():
        ev.append(dict(test="rules", label=r.rule, net=int(r.net), trades=int(r.trades), win=int(r.win), t=float(r.t)))
    s8 = pd.read_csv(HERE / "out" / "s8_walk_summary_NIFTY.csv")
    names = {"binned, 98th pct (main)": "Model on 91 features (main)", "binned, 95th pct": "Model on 91 features, more trades",
             "binned, 99th pct": "Model on 91 features, fewer trades", "straight-line, 98th pct": "Straight-line model on 91 features",
             "s7 lead rule (no model)": "Simple rule, no model (15:00 cut-off)"}
    for r in s8.itertuples():
        ev.append(dict(test="model", label=names.get(r.setting, r.setting), net=int(r.net), trades=int(r.trades), win=int(r.win), t=float(r.t)))
    json.dump(dict(rows=ev, meta=meta("research/decode2/out/s9_rules_NIFTY.csv and s8_walk_summary_NIFTY.csv (walk-forward Feb-Dec 2026); "
                                      "delay rows from the engine, 8 Oct 2025 - 18 Dec 2026")),
              open(OUT / "evidence.json", "w"), allow_nan=False)
    print(len(T), "trades;", len(ev), "evidence rows ->", OUT)


if __name__ == "__main__":
    main()
