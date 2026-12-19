"""Decode step 5: a self-running AlphaEdge replica on real Dhan option prices, tuned on old months, tested on unseen ones.

What was decoded (s1-s4): trend side (EMA5 vs EMA20 of the index, option above its own VWAP), cards come after the market has
moved, strike = premium nearest Rs 160 (NIFTY), stop and target 1 as a rupee template from entry (most often SL -30 / T1 +10).
The replica, each minute d (decision at the close of bar d, filled at that close + slippage, exits from bar d+1, costs as in
AlphaEdge fixed):
  side   = sign(EMA5 - EMA20 of spot) and, if `mom_n`, the same sign of the mom_n-minute spot move with |move| >= mom_bps
  strike = the side's strike whose close at d is nearest Rs 160 (a real traded bar at d is required)
  confirm (optional) = that option's close above its own VWAP since 09:15
  levels = SL entry - sl, T1 entry + t1 (T2 entry + t2 for half-exits); at most `max_open` positions, `gap` minutes between entries,
  no new entries after `cutoff`.
DESIGN window 2025-10-08..2026-06-18 picks the settings; TEST window 2026-06-19..2026-12-18 is reported once for the pick and for
a pre-registered "pure decode" setting fixed before any test number was seen. Writes out/replica_*.csv.
"""
from __future__ import annotations

import glob
import itertools
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
BT = HERE.parents[1]
sys.path.insert(0, str(BT))
import alphaedge_fixed as AF  # noqa: E402

CACHE = BT / "data" / "cache" / "signals"
OUT = HERE / "out"
DESIGN = ("2025-10-08", "2026-06-18")
TEST = ("2026-06-19", "2026-12-18")
PREM = {"NIFTY": 160.0, "SENSEX": 300.0}
UNITS = {"NIFTY": 65, "SENSEX": 20}
LEVELS = {"NIFTY": [(30, 10, 30), (20, 5, 20), (30, 15, 35)], "SENSEX": [(40, 15, 60), (40, 20, 70)]}
FLAT = AF.FLAT
PURE = dict(mom_n=15, mom_bps=0, confirm=True, gap=1, max_open=1, cutoff=345, lv=0)   # fixed before testing


def ema(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()


def load_day(sym: str, day: str):
    legs = {}
    spot = None
    for opt in ("CE", "PE"):
        fs = glob.glob(str(CACHE / f"opt_{sym}_{day}_c1_{opt}_k*.csv"))
        if len(fs) < 15:
            return None
        x = pd.concat([pd.read_csv(f) for f in fs], ignore_index=True)
        x["m"] = pd.to_datetime(x.ts).dt.hour * 60 + pd.to_datetime(x.ts).dt.minute - 555
        x = x[(x.m >= 0) & (x.m < 375)].drop_duplicates(["m", "strike"])
        if spot is None:
            sp = x.groupby("m").spot.first().reindex(range(375)).ffill().bfill()
            spot = sp.to_numpy()
        series = {}
        for strike, g in x.groupby("strike"):
            g = g.set_index("m").reindex(range(375))
            live = g.close.notna().to_numpy()
            c = g.close.ffill().to_numpy()
            o = g.open.fillna(g.close).ffill().to_numpy()
            h = g.high.fillna(g.close).ffill().to_numpy()
            l_ = g.low.fillna(g.close).ffill().to_numpy()
            tp = ((g.high + g.low + g.close) / 3).fillna(0).to_numpy()
            v = g.volume.fillna(0).to_numpy()
            cv = np.cumsum(v)
            vwap = np.where(cv > 0, np.cumsum(tp * v) / np.where(cv > 0, cv, 1), np.nan)
            series[strike] = (o, h, l_, c, live, vwap)
        legs[opt] = series
    return spot, legs


def candidates(sym: str, day: str):
    """Every minute's would-be trade (side, strike, outcome per level template and exit mode). Filters are applied later."""
    got = load_day(sym, day)
    if got is None:
        return None
    spot, legs = got
    trend = np.sign(ema(spot, 5) - ema(spot, 20))
    rows = []
    for d in range(2, FLAT - 1):
        side = int(trend[d])
        if side == 0:
            continue
        opt = "CE" if side > 0 else "PE"
        best, gap_ = None, 1e9
        for strike, (o, h, l_, c, live, vw) in legs[opt].items():
            if live[d] and abs(c[d] - PREM[sym]) < gap_:
                best, gap_ = strike, abs(c[d] - PREM[sym])
        if best is None or gap_ > 0.35 * PREM[sym]:
            continue
        o, h, l_, c, live, vw = legs[opt][best]
        rec = dict(day=day, sym=sym, d=d, side=side, strike=best, px=c[d],
                   above_vwap=bool(c[d] > vw[d]) if not np.isnan(vw[d]) else False,
                   **{f"mom{n}": (spot[d] / spot[d - n] - 1) * 1e4 if d >= n else np.nan for n in (5, 15, 30)})
        mk = c[d] * (1 + AF.SLIP[sym])
        for i, (sl, t1, t2) in enumerate(LEVELS[sym]):
            card = SimpleNamespace(m=d, units=UNITS[sym], entry=mk, sl=mk - sl, t1=mk + t1, t2=mk + t2)
            for mode in ("card", "half"):
                r = AF.trade_card(card, (o, h, l_, c, live), mode, False, FLAT, AF.SLIP[sym])
                hh, mm = map(int, r["exit_time"].split(":"))
                rec[f"pnl_{i}_{mode}"] = r["pnl"]
                rec[f"gross_{i}_{mode}"] = r["pnl_gross"]
                rec[f"exit_{i}_{mode}"] = hh * 60 + mm - 555
                rec[f"why_{i}_{mode}"] = r["exit_reason"]
        rows.append(rec)
    return pd.DataFrame(rows)


def build(sym: str) -> pd.DataFrame:
    path = OUT / f"replica_cands_{sym}.pkl"
    if path.exists():
        return pd.read_pickle(path)
    days = sorted({Path(f).name.split("_")[2] for f in glob.glob(str(CACHE / f"opt_{sym}_*_c1_CE_k+0.csv"))})
    parts = []
    for i, day in enumerate(days):
        x = candidates(sym, day)
        if x is not None and len(x):
            parts.append(x)
        if i % 25 == 0:
            print(f"  {sym} {day} ({i + 1}/{len(days)})", flush=True)
    df = pd.concat(parts, ignore_index=True)
    df.to_pickle(path)
    return df


def run(c: pd.DataFrame, p: dict, mode: str) -> pd.DataFrame:
    """Apply filters + position limits day by day; returns the trades taken."""
    ok = pd.Series(True, index=c.index)
    if p["mom_n"]:
        mv = c[f"mom{p['mom_n']}"]
        ok &= (np.sign(mv) == c.side) & (mv.abs() >= p["mom_bps"])
    if p["confirm"]:
        ok &= c.above_vwap
    ok &= c.d <= p["cutoff"]
    x = c[ok]
    pn, ex = f"pnl_{p['lv']}_{mode}", f"exit_{p['lv']}_{mode}"
    taken = []
    for day, g in x.groupby("day", sort=True):
        open_until, last = [], -999
        for r in g.itertuples(index=False):
            open_until = [e for e in open_until if e >= r.d]
            if len(open_until) >= p["max_open"] or r.d - last < p["gap"]:
                continue
            taken.append(r)
            open_until.append(getattr(r, ex))
            last = r.d
    t = pd.DataFrame(taken, columns=x.columns) if taken else pd.DataFrame(columns=x.columns)
    t["pnl"] = t[pn] if len(t) else []
    t["gross"] = t[f"gross_{p['lv']}_{mode}"] if len(t) else []
    t["why"] = t[f"why_{p['lv']}_{mode}"] if len(t) else []
    return t


def stats(t: pd.DataFrame, days: list[str]) -> dict:
    daily = t.groupby("day").pnl.sum().reindex(days).fillna(0)
    n = len(daily)
    tstat = daily.mean() / (daily.std() / np.sqrt(n)) if n > 1 and daily.std() > 0 else 0
    return dict(net=round(t.pnl.sum()), gross=round(t.gross.sum()), trades=len(t), days=n, up_days=int((daily > 0).sum()),
                win=round((t.pnl > 0).mean() * 100) if len(t) else 0, t=round(tstat, 2), worst_day=round(daily.min()),
                max_dd=round((daily.cumsum().cummax() - daily.cumsum()).max()))


def main(sym: str = "NIFTY") -> None:
    c = build(sym)
    alldays = sorted(c.day.unique())
    dz = [d for d in alldays if DESIGN[0] <= d <= DESIGN[1]]
    tz = [d for d in alldays if TEST[0] <= d <= TEST[1]]
    cD, cT = c[c.day.isin(dz)], c[c.day.isin(tz)]
    print(f"{sym}: {len(dz)} design days, {len(tz)} test days, {len(c)} candidate minutes")
    grid = dict(mom_n=[0, 5, 15, 30], mom_bps=[0, 10, 25], confirm=[False, True], gap=[1, 10, 30], max_open=[1, 3],
                cutoff=[285, 345], lv=list(range(len(LEVELS[sym]))))
    res = []
    for vals in itertools.product(*grid.values()):
        p = dict(zip(grid, vals))
        if p["mom_n"] == 0 and p["mom_bps"]:
            continue
        for mode in ("card", "half"):
            s = stats(run(cD, p, mode), dz)
            res.append({**p, "mode": mode, **{f"D_{k}": v for k, v in s.items()}})
    R = pd.DataFrame(res)
    R.to_csv(OUT / f"replica_grid_{sym}.csv", index=False)
    print(f"{len(R)} settings tried on the design window; net > 0 in {(R.D_net > 0).mean():.0%} of them")
    R = R[R.D_trades >= 100]
    pick = R.sort_values("D_t", ascending=False).iloc[0]
    print("top 5 on DESIGN by t-stat:")
    print(R.sort_values("D_t", ascending=False).head(5).drop(columns=[c for c in R.columns if c.startswith("D_") and c not in
          ("D_net", "D_trades", "D_t", "D_up_days", "D_days")]).to_string(index=False))
    out = []
    p_pick = {k: (int(pick[k]) if k != "confirm" else bool(pick[k])) for k in grid}
    for name, p, mode in (("pure decode (fixed in advance), card exits", PURE, "card"),
                          ("pure decode (fixed in advance), half-exits", PURE, "half"),
                          ("best on design window", p_pick, pick["mode"])):
        for win, cc, dd in (("design", cD, dz), ("TEST", cT, tz)):
            t = run(cc, p, mode)
            out.append(dict(setting=name, window=win, **stats(t, dd)))
            if win == "TEST":
                t.assign(setting=name).to_csv(OUT / f"replica_test_trades_{sym}_{'pick' if 'best' in name else 'pure_' + mode}.csv",
                                              index=False)
    O = pd.DataFrame(out)
    O.to_csv(OUT / f"replica_result_{sym}.csv", index=False)
    print("\nsettings picked:", p_pick, pick["mode"])
    print(O.to_string(index=False))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "NIFTY")
