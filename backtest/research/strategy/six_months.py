"""Six months on REAL Dhan option prices (19 Jun - 18 Dec 2026) for the interactive results page.

  live engines   Own scanner, Own scanner v5, Own scanner v5 tuned (all six months), Broker signals, AlphaEdge fixed, AlphaEdge fixed +
                 half-exits (only the 14 days with AlphaEdge cards: 19 Oct - 18 Dec); gated and ungated, as live_engines.py runs them
  research       NIFTY expiry-day short straddle, 09:20 at the money, 25% stop per leg, flat 15:15; naked and with +-10-strike wings
                 (research/strategy: the only cell positive on train, validation and test - but found partly after seeing the test)

P&L: the scanner engines and Broker signals are GROSS in the engine (no costs); here each trade also gets a NET estimate with the same cost
model as the AlphaEdge engines (slippage 0.3% NIFTY / 0.6% SENSEX on the entry and the average exit, brokerage Rs 20/order + GST, STT,
exchange, stamp; 3 orders if the exit was partial). The AlphaEdge engines and the straddle are net already.
Writes exports/strategy/six_months/{trades.csv, results.json, six_months_log.txt}.
"""
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(Path(__file__).resolve().parent)); os.chdir(HERE)
os.environ.setdefault("BACKTEST_VERSION", "v4")
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import alphaedge_fixed as AF  # noqa: E402
import engines as E  # noqa: E402
import families  # noqa: E402
import lab  # noqa: E402
import live_engines as L  # noqa: E402
from candles import CandleStore  # noqa: E402
from dhan_client import load_config  # noqa: E402

LO, HI = date(2026, 6, 19), date(2026, 12, 18)
OUT = HERE / "exports" / "strategy" / "six_months"
SCANNERS = ["Own scanner", "Own scanner v5", "Own scanner v5 tuned"]
COLS = ["engine", "kind", "date", "time", "index", "contract", "side", "entry", "exit", "exit_reason", "pnl", "pnl_net", "units"]


def months(lo, hi):
    d = lo
    while d <= hi:
        e = min((pd.Timestamp(d) + pd.offsets.MonthEnd(0)).date(), hi)
        yield d, e
        d = (pd.Timestamp(e) + pd.Timedelta(days=1)).date()


def clear(cfg):
    for k in [k for k in cfg if k.startswith("_")]:
        del cfg[k]


def net_estimate(t: pd.DataFrame) -> pd.Series:
    """Gross engine P&L less slippage on both sides and costs (alphaedge_fixed.fees). exits.py reasons: SL = one stop-out; T1 / T2 / BE
    = part sold at T1, then the rest (3 orders); EOD = time exit (counted as 2 orders: whether T1 sold first is not in the ledger)."""
    out = []
    for r in t.itertuples():
        en, ex, u = float(r.entry), float(r.exit), int(r.units)
        orders = 2 if str(r.exit_reason) in ("SL", "EOD") else 3
        out.append(float(r.pnl) - AF.SLIP[r.index] * (en + ex) * u - AF.fees(en, ex, u, orders))
    return pd.Series(out, index=t.index)


def takes(df: pd.DataFrame, engine: str, kind: str) -> pd.DataFrame:
    if df is None or df.empty or "verdict" not in df:
        return pd.DataFrame(columns=COLS)
    t = df[df.verdict == "TAKE"].copy()
    if t.empty:
        return pd.DataFrame(columns=COLS)
    t["pnl"] = pd.to_numeric(t["pnl"], errors="coerce")
    t["units"] = pd.to_numeric(t["lot"] if "lot" in t else t["units"], errors="coerce")
    t = t.assign(engine=engine, kind=kind)
    return t


def run_scanners(cfg) -> list[pd.DataFrame]:
    store = CandleStore(cfg)
    parts = []
    for name in SCANNERS:
        t0 = time.time()
        for a, b in months(LO, HI):
            (_, g, u), = E.run_engine(name, store, a, b, {}, pd.DataFrame(), 1)
            for kind, res in (("gated", g), ("ungated", u)):
                t = takes(res[3], name, kind)
                if len(t):
                    t["pnl_net"] = net_estimate(t)
                    parts.append(t)
            clear(store.cfg)
        print(f"  {name}: {time.time() - t0:.0f}s", flush=True)
    return parts


def run_broker(cfg) -> list[pd.DataFrame]:
    store = CandleStore(cfg)
    real = L.load_broker_signals()
    (_, g, u), = E.run_engine("Broker signals", store, LO, HI, {}, real, 1)
    parts = []
    for kind, res in (("gated", g), ("ungated", u)):
        t = takes(res[3], "Broker signals", kind)
        if len(t):
            t["pnl_net"] = net_estimate(t)
            parts.append(t)
    clear(store.cfg)
    return parts


def run_alphaedge(cfg) -> list[pd.DataFrame]:
    parts = []
    for name, mode in AF.ENGINES.items():
        g, u = AF.ledgers(cfg, LO, HI, mode)
        for kind, rows in (("gated", g), ("ungated", u)):
            t = takes(pd.DataFrame(rows), name, kind)
            if len(t):
                t["pnl_net"] = t["pnl"]
                t["pnl"] = pd.to_numeric(t["pnl_gross"], errors="coerce")
                parts.append(t)
    return parts


def run_straddle() -> list[pd.DataFrame]:
    rows = []
    for d in lab.days("NIFTY"):
        if not (LO <= d <= HI):
            continue
        D = lab.Day("NIFTY", d)
        if not D.ok or D.dte != 0:
            continue
        for wings, name in ((0, "Expiry straddle (research)"), (10, "Expiry iron fly (research)")):
            for r in families.straddle(D, "09:20", 0.25, "15:15", wings=wings):
                rows.append(dict(engine=name, kind="gated", date=f"{d:%Y-%m-%d}", time="09:20", index="NIFTY",
                                 contract=f"NIFTY {r['strike']:.0f} CE+PE" + (f" (wings +-{wings})" if wings else ""), side="SHORT",
                                 entry=r["entry"], exit=np.nan, exit_reason=r["why"], pnl=r["gross"], pnl_net=r["net"], units=r["units"],
                                 exit_time=lab.hhmm(r["m_out"])))
    return [pd.DataFrame(rows)]


def alphaedge_delay(cfg) -> pd.DataFrame:
    """AlphaEdge cards judged 0-3 minutes after their time (the live engine sees a card up to ~1.5 min late): fixed vs raw, both exits."""
    C = AF.load_cards()
    names = {("card", "gated"): ("fixed", "AlphaEdge fixed"), ("half", "gated"): ("fixed_half", "AlphaEdge fixed + half-exits"),
             ("card", "ungated"): ("raw", "Raw cards at market"), ("half", "ungated"): ("raw_half", "Raw cards at market + half-exits")}
    rows = []
    for delay in range(4):
        Cd = C.assign(m=C.m + delay)
        Cd = Cd[Cd.m < AF.FLAT - 1]
        for mode in ("card", "half"):
            g, u = AF.ledgers(cfg, C.day.min(), C.day.max(), mode, cards=Cd)
            for kind, led in (("gated", g), ("ungated", u)):
                t = pd.DataFrame(led)
                t = t[t.verdict == "TAKE"]
                daily = t.groupby("date").pnl.sum()
                key, label = names[(mode, kind)]
                rows.append(dict(delay_min=delay, variant=key, label=label, net=round(float(t.pnl.sum())), trades=len(t),
                                 days_pos=int((daily > 0).sum()), days=int(len(daily))))
    return pd.DataFrame(rows)


def to_json(df: pd.DataFrame, path: Path, codes: list[Path], inputs: str) -> None:
    """{rows, meta} with the code that made the rows (read from disk, so it can't drift from what ran)."""
    rows = df.astype(object).where(df.notna(), None).to_dict(orient="records")
    meta = [dict(label=p.name, value=p.read_text(encoding="utf-8"), type="code", lang="python") for p in codes]
    meta.append(dict(label="Input", value=inputs))
    path.write_text(json.dumps(dict(rows=rows, meta=meta), allow_nan=False, default=str), encoding="utf-8")


def drawdown(x: np.ndarray) -> float:
    c = np.cumsum(x)
    return float((np.maximum.accumulate(np.r_[0.0, c])[1:] - c).max()) if len(c) else 0.0


def summary(T: pd.DataFrame) -> list[dict]:
    out = []
    for (e, k), t in T.groupby(["engine", "kind"], sort=False):
        t = t.sort_values(["date", "time"])
        for basis in ("pnl", "pnl_net"):
            daily = t.groupby("date")[basis].sum()
            out.append(dict(engine=e, kind=k, basis="gross" if basis == "pnl" else "net", trades=len(t), days=int(t.date.nunique()),
                            first=t.date.min(), last=t.date.max(), total=round(float(t[basis].sum())), avg=round(float(t[basis].mean())),
                            win=round(float((t[basis] > 0).mean()), 3), days_pos=int((daily > 0).sum()), worst_day=round(float(daily.min())),
                            best_day=round(float(daily.max())), max_dd=round(drawdown(daily.to_numpy())),
                            t_day=round(float(daily.mean() / (daily.std(ddof=1) / np.sqrt(len(daily)))), 2) if len(daily) > 2 and daily.std() > 0 else None))
    return out


def main():
    t0 = time.time()
    cfg = load_config("v4"); cfg["mode"] = "real"
    print("scanners (six months, real Dhan option bars)...", flush=True)
    parts = run_scanners(cfg)
    print("broker signals, AlphaEdge engines, straddle...", flush=True)
    parts += run_broker(load_config("v4") | {"mode": "real"})
    parts += run_alphaedge(cfg)
    parts += run_straddle()
    T = pd.concat([p.reindex(columns=COLS + ["exit_time"]) for p in parts if len(p)], ignore_index=True)
    for c in ("entry", "exit", "pnl", "pnl_net", "units"):
        T[c] = pd.to_numeric(T[c], errors="coerce")
    T = T.sort_values(["date", "time", "engine", "kind"], kind="stable").reset_index(drop=True)
    T.insert(0, "id", np.arange(1, len(T) + 1))
    T["month"] = T.date.str[:7]
    T = T.assign(pnl=T.pnl.round(0), pnl_net=T.pnl_net.round(0), entry=T.entry.round(2), exit=T.exit.round(2))
    OUT.mkdir(parents=True, exist_ok=True)
    T.to_csv(OUT / "trades.csv", index=False)
    S = summary(T)
    pd.DataFrame(S).to_csv(OUT / "summary.csv", index=False)
    here = Path(__file__).resolve()
    inputs = ("Dhan's real 1-minute option bars (/charts/rollingoption, nearest weekly expiry, ATM +-10; cached under backtest/data/cache/signals), "
              "Dhan 5-minute NIFTY/SENSEX candles (backtest/data/cache) and AlphaEdge's cards (signals/signals.xlsx). Engines: backtest/engines.py, "
              "backtest/backtest.py, backtest/exits.py, backtest/premium.py, backtest/alphaedge_fixed.py; straddle: research/strategy/families.py.")
    to_json(T, OUT / "trades.json", [here, HERE / "alphaedge_fixed.py"], inputs)
    D = alphaedge_delay(cfg)
    D.to_csv(OUT / "alphaedge_delay.csv", index=False)
    to_json(D, OUT / "alphaedge_delay.json", [here, HERE / "alphaedge_fixed.py"],
            "AlphaEdge's cards (signals/signals.xlsx) on Dhan's real 1-minute option bars, each card judged 0-3 minutes after its time.")
    lines = [f"six months {LO}..{HI}: {len(T)} trades in {time.time() - t0:.0f}s"]
    lines += [f"{s['engine']:32s} {s['kind']:8s} {s['basis']:5s} n={s['trades']:4d} days={s['days']:3d} total={s['total']:+9,d} "
              f"avg={s['avg']:+6,d} win={s['win']:.0%} days+={s['days_pos']}/{s['days']} worst={s['worst_day']:+8,d} dd={s['max_dd']:8,d} "
              f"t={s['t_day']}" for s in S]
    (OUT / "six_months_log.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
