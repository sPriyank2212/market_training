"""Decode step 6: does a different stop / target fix the replica? Same entries as s5, every level pair at once.

For each would-be entry (trend side, Rs 160 strike, market fill at the decision bar's close + slippage) the first bar at which each
stop and each target is reached is found in one pass (running min of lows / max of highs), with the same rules as AlphaEdge fixed:
stop checked first inside a bar, a gap through the stop fills at the open, stop exits pay slippage, targets fill at the level,
anything open at 15:15 sold at market, full costs. Half-exits: half at T1, the rest to T2 with the stop moved to entry.
Levels are picked on the DESIGN window only, then the pick is run once on the TEST window. Writes out/levels_*.csv.
"""
from __future__ import annotations

import glob
import importlib.util
import itertools
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("s5", HERE / "s5_replica.py")
s5 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s5)
AF = s5.AF
OUT = HERE / "out"
SLS = np.array([10, 15, 20, 25, 30, 40, 50], float)
T1S = np.array([5, 10, 15, 20, 25, 30, 40, 60], float)
T2X = (2, 3)
FLAT = AF.FLAT


def fees_v(buy, sell, units, orders):
    C = AF.COST
    tb, ts = buy * units, sell * units
    brok = orders * C["brokerage"]
    ex, se = C["exch"] * (tb + ts), C["sebi"] * (tb + ts)
    return brok + ex + se + C["gst"] * (brok + ex + se) + C["stt_sell"] * ts + C["stamp_buy"] * tb


def outcomes(o, h, l, c, d, sym):
    """Net and gross P&L (rupees, 1 lot) and exit bar for every (SL, T1) in card mode and (SL, T1, T2x) in half mode."""
    u, sl_ = s5.UNITS[sym], AF.SLIP[sym]
    e = c[d] * (1 + sl_)
    L, H, O = l[d + 1:FLAT + 1], h[d + 1:FLAT + 1], o[d + 1:FLAT + 1]
    n = len(L)
    cm, cx = np.minimum.accumulate(L), np.maximum.accumulate(H)
    stops, tgts = e - SLS, e + T1S
    i_s = np.searchsorted(-cm, -stops, "left")          # first bar index (n = never) the stop is reached
    i_t = np.searchsorted(cx, tgts, "left")
    time_px = c[FLAT] * (1 - sl_)
    stop_px = np.where(i_s < n, np.minimum(stops, O[np.minimum(i_s, n - 1)]) * (1 - sl_), np.nan)
    out = {}
    S, T = np.meshgrid(np.arange(len(SLS)), np.arange(len(T1S)), indexing="ij")
    is_, it_ = i_s[S], i_t[T]
    sl_first = (is_ <= it_) & (is_ < n)
    tg = (it_ < is_) & (it_ < n)
    px = np.where(sl_first, stop_px[S], np.where(tg, tgts[T], time_px))
    gross = (px - e) * u
    out["card"] = (gross - fees_v(e, px, u, 2), gross, np.where(sl_first, is_, np.where(tg, it_, n)) + d + 1)
    for k in T2X:
        net = np.empty(S.shape); gr = np.empty(S.shape); xb = np.empty(S.shape)
        half = u // 2
        for j, t1 in enumerate(tgts):
            t2 = e + k * T1S[j]
            for i in range(len(SLS)):
                if sl_first[i, j] or not tg[i, j]:
                    net[i, j], gr[i, j], xb[i, j] = out["card"][0][i, j], out["card"][1][i, j], out["card"][2][i, j]
                    continue
                x1 = it_[i, j]
                if H[x1] >= t2:                          # both targets in the T1 bar
                    avg, orders, xe = (half * t1 + (u - half) * t2) / u, 3, x1
                else:
                    Lr, Hr, Or = L[x1 + 1:], H[x1 + 1:], O[x1 + 1:]
                    if len(Lr) == 0:
                        p2, xe = time_px, n
                    else:
                        js = np.searchsorted(-np.minimum.accumulate(Lr), -e, "left")
                        jt = np.searchsorted(np.maximum.accumulate(Hr), t2, "left")
                        m = len(Lr)
                        if js <= jt and js < m:
                            p2, xe = min(e, Or[js]) * (1 - sl_), x1 + 1 + js
                        elif jt < m:
                            p2, xe = t2, x1 + 1 + jt
                        else:
                            p2, xe = time_px, n
                    avg, orders = (half * t1 + (u - half) * p2) / u, 3
                g = (avg - e) * u
                net[i, j], gr[i, j], xb[i, j] = g - fees_v(e, avg, u, orders), g, xe + d + 1
        out[f"half{k}"] = (net, gr, xb)
    return out


def build(sym: str = "NIFTY") -> tuple[pd.DataFrame, dict]:
    path = OUT / f"levels_cands_{sym}.pkl"
    if path.exists():
        return pd.read_pickle(path)
    base = s5.build(sym)[["day", "d", "side", "strike", "above_vwap", "mom5", "mom15", "mom30"]]
    arrays = {m: ([], [], []) for m in ("card",) + tuple(f"half{k}" for k in T2X)}
    keep = []
    for day, g in base.groupby("day", sort=True):
        got = s5.load_day(sym, day)
        if got is None:
            continue
        _, legs = got
        for r in g.itertuples():
            o, h, l, c, live, vw = legs["CE" if r.side > 0 else "PE"][r.strike]
            res = outcomes(o, h, l, c, r.d, sym)
            for m, (a, b, x) in res.items():
                arrays[m][0].append(a); arrays[m][1].append(b); arrays[m][2].append(x)
            keep.append(r.Index)
    cands = base.loc[keep].reset_index(drop=True)
    arr = {m: tuple(np.stack(v) for v in vals) for m, vals in arrays.items()}
    pd.to_pickle((cands, arr), path)
    return cands, arr


FILTERS = {"pure decode filter (15-min move with trend, option above VWAP, 1 open)":
           dict(mom_n=15, mom_bps=0, confirm=True, max_open=1),
           "s5 best filter (5-min move >= 25 bps, option above VWAP, up to 3 open)":
           dict(mom_n=5, mom_bps=25, confirm=True, max_open=3),
           "trend only, 1 open": dict(mom_n=0, mom_bps=0, confirm=False, max_open=1)}


def select(c: pd.DataFrame, f: dict) -> np.ndarray:
    ok = np.ones(len(c), bool)
    if f["mom_n"]:
        mv = c[f"mom{f['mom_n']}"].to_numpy()
        ok &= (np.sign(mv) == c.side.to_numpy()) & (np.abs(mv) >= f["mom_bps"])
    if f["confirm"]:
        ok &= c.above_vwap.to_numpy()
    return ok & (c.d.to_numpy() <= 345)


def simulate(c, ok, net, gross, xbar, max_open):
    """Position-limited pass; returns per-trade (day, net, gross)."""
    days, ds = c.day.to_numpy(), c.d.to_numpy()
    idx = np.flatnonzero(ok)
    taken, cur, open_until = [], None, []
    for i in idx:
        if days[i] != cur:
            cur, open_until = days[i], []
        open_until = [x for x in open_until if x >= ds[i]]
        if len(open_until) >= max_open:
            continue
        taken.append(i)
        open_until.append(xbar[i])
    t = np.array(taken, int)
    return pd.DataFrame({"day": days[t], "net": net[t], "gross": gross[t]})


def stats(t, days):
    daily = t.groupby("day").net.sum().reindex(days).fillna(0)
    sd = daily.std()
    return dict(net=round(t.net.sum()), gross=round(t.gross.sum()), trades=len(t), win=round((t.net > 0).mean() * 100) if len(t) else 0,
                up_days=int((daily > 0).sum()), days=len(days), t=round(daily.mean() / (sd / np.sqrt(len(daily))), 2) if sd > 0 else 0)


def main(sym: str = "NIFTY") -> None:
    c, arr = build(sym)
    dz = sorted(d for d in c.day.unique() if s5.DESIGN[0] <= d <= s5.DESIGN[1])
    tz = sorted(d for d in c.day.unique() if s5.TEST[0] <= d <= s5.TEST[1])
    inD, inT = c.day.isin(dz).to_numpy(), c.day.isin(tz).to_numpy()
    rows = []
    for fname, f in FILTERS.items():
        ok = select(c, f)
        for mode, (NET, GR, XB) in arr.items():
            for i, j in itertools.product(range(len(SLS)), range(len(T1S))):
                rec = dict(filter=fname, mode=mode, sl=SLS[i], t1=T1S[j])
                for win, m, dd in (("D", inD, dz), ("T", inT, tz)):
                    s = stats(simulate(c, ok & m, NET[:, i, j], GR[:, i, j], XB[:, i, j], f["max_open"]), dd)
                    rec.update({f"{win}_{k}": v for k, v in s.items()})
                rows.append(rec)
    R = pd.DataFrame(rows)
    R.to_csv(OUT / f"levels_grid_{sym}.csv", index=False)
    print(f"{len(R)} filter x exit x level settings")
    print(f"net positive on DESIGN: {(R.D_net > 0).mean():.0%} | on TEST: {(R.T_net > 0).mean():.0%} | "
          f"gross (before fees) positive on TEST: {(R.T_gross > 0).mean():.0%}")
    print("\nbest 8 on DESIGN (by t), with their TEST result:")
    cols = ["filter", "mode", "sl", "t1", "D_net", "D_trades", "D_t", "T_net", "T_gross", "T_trades", "T_win", "T_t"]
    top = R[R.D_trades >= 100].sort_values("D_t", ascending=False).head(8)
    print(top[cols].assign(filter=top["filter"].str[:22]).to_string(index=False))
    print("\nTEST net by stop (rows) and target 1 (cols), pure decode filter, card exits:")
    g = R[(R["filter"].str.startswith("pure")) & (R["mode"] == "card")].pivot(index="sl", columns="t1", values="T_net")
    print((g / 1000).round(0).astype(int).to_string())
    print("\nTEST win % for the same grid:")
    print(R[(R["filter"].str.startswith("pure")) & (R["mode"] == "card")].pivot(index="sl", columns="t1", values="T_win").to_string())


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "NIFTY")
