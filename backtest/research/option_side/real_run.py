"""Re-run the engines with REAL option premiums (premium.py real mode: the entry strike's actual 1-min Dhan prices) and compare with the
modelled (Black-Scholes) numbers.   Parts:
  1. Broker signals replay in real mode vs AlphaEdge's own recorded card P&L (validates real mode), by expiry day vs other days
  2. Own scanner / v5 / v6, gated and ungated, real vs modelled, per split (train Oct25-Mar26, val Apr-Aug, test Sep-Dec)
Writes exports/real_premium/*.csv.   Run: python research/option_side/real_run.py
"""
import os, sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE)); os.chdir(HERE)
os.environ.setdefault("BACKTEST_VERSION", "v4")
os.environ["ALLOW_MODELLED_PREMIUMS"] = "1"          # this research script deliberately compares modelled vs real premiums
import numpy as np
import pandas as pd
import engines as E
import live_engines as L
from candles import CandleStore
from dhan_client import load_config
from two_layer_model import dte_pair

OUT = HERE / "exports" / "real_premium"
OUT.mkdir(parents=True, exist_ok=True)
SPLIT = {"train": (date(2025, 10, 20), date(2026, 3, 31)), "val": (date(2026, 4, 1), date(2026, 8, 31)), "test": (date(2026, 9, 1), date(2026, 12, 18))}
NOKNOWN = {"NIFTY": set(), "SENSEX": set()}


def months(lo: date, hi: date):
    d = lo
    while d <= hi:
        e = min((pd.Timestamp(d) + pd.offsets.MonthEnd(0)).date(), hi)
        yield d, e
        d = e + timedelta(days=1)


def run(name: str, mode: str, lo: date, hi: date, real=None):
    """-> (gated trades, ungated trades) as DataFrames of TAKE rows, with a 'month' column."""
    cfg = load_config("v4"); cfg["mode"] = mode
    store = CandleStore(cfg)
    g_all, r_all = [], []
    for a, b in months(lo, hi):
        (_, g, r), = E.run_engine(name, store, a, b, {}, real if real is not None else pd.DataFrame(), 1, None)
        for acc, res in ((g_all, g), (r_all, r)):
            led = res[3]
            if len(led) and "verdict" in led and "pnl" in led:
                t = led[led.verdict == "TAKE"]
                if len(t):
                    acc.append(t.assign(pnl=lambda x: x.pnl.astype(float)))
        for key in ("_opt_day", "_opt_ser"):
            store.cfg.pop(key, None)
    if store.cfg.get("_real_fallbacks"):
        print(f"   !!! {name}: {store.cfg['_real_fallbacks']} signals fell back to SYNTH premiums", flush=True)
    cat = lambda xs: pd.concat(xs, ignore_index=True) if xs else pd.DataFrame(columns=["date", "pnl"])
    return cat(g_all), cat(r_all)


def part1():
    print("=== 1. Broker signals: REAL-premium replay vs AlphaEdge's recorded cards ===", flush=True)
    cards = pd.read_excel(HERE.parent / "signals" / "signals.xlsx")
    cards["pnl"] = pd.to_numeric(cards["P&L (Rs)"], errors="coerce")
    c = cards.dropna(subset=["pnl"]).assign(dte=lambda x: (pd.to_datetime(x.Expiry) - pd.to_datetime(x.Date)).dt.days)
    c["grp"] = np.where(c.dte == 0, "expiry day", "other days")
    sig = L.load_broker_signals()
    out = {"cards (AlphaEdge recorded)": c.groupby("grp").pnl.agg(["count", "mean", "sum"])}
    for mode in ("synth", "real"):
        g, r = run("Broker signals", mode, date(2026, 10, 19), date(2026, 12, 18), sig)
        r = r.assign(dte=[dte_pair(date.fromisoformat(d), NOKNOWN)[i] for d, i in zip(r.date, r["index"])])
        r["grp"] = np.where(r.dte == 0, "expiry day", "other days")
        out[f"replay, {mode} premiums"] = r.groupby("grp").pnl.agg(["count", "mean", "sum"])
        r.to_csv(OUT / f"broker_replay_{mode}.csv", index=False)
    T = pd.concat(out, axis=1).round(0)
    print(T.to_string(), flush=True)
    tot = {k: (v["sum"].sum(), v["count"].sum(), v["sum"].sum() / v["count"].sum()) for k, v in out.items()}
    for k, (s, n, m) in tot.items():
        print(f"   {k:28s} total {s:9,.0f} over {n:3.0f} trades (avg {m:6.0f})")
    T.to_csv(OUT / "broker_validation.csv")


def part2():
    print("\n=== 2. Own scanners on REAL vs MODELLED premiums ===", flush=True)
    rows, daily = [], []
    for name in ("Own scanner", "Own scanner v5", "Own scanner v6"):
        for mode in ("synth", "real"):
            res = {sp: run(name, mode, lo, hi) for sp, (lo, hi) in SPLIT.items()}
            for sp, (g, r) in res.items():
                for kind, t in (("gated", g), ("ungated", r)):
                    rows.append(dict(engine=name, premiums=mode, split=sp, kind=kind, trades=len(t), pnl=t.pnl.sum(), avg=t.pnl.mean() if len(t) else np.nan,
                                     win=(t.pnl > 0).mean() if len(t) else np.nan))
                    if mode == "real":
                        daily.append(t.groupby("date").pnl.sum().rename("pnl").reset_index().assign(engine=name, kind=kind))
            print(f"   {name:15s} {mode:5s} done", flush=True)
    R = pd.DataFrame(rows)
    R.round(1).to_csv(OUT / "own_scanners_real_vs_model.csv", index=False)
    pd.concat(daily).to_csv(OUT / "own_scanners_real_daily.csv", index=False)
    pd.set_option("display.width", 220)
    for kind in ("gated", "ungated"):
        P = R[R.kind == kind].pivot_table(index=["engine", "premiums"], columns="split", values=["trades", "pnl", "avg"]).round(0)
        print(f"\n--- {kind} ---\n{P.to_string()}", flush=True)


if __name__ == "__main__":
    part1()
    part2()
