"""What is wrong with AlphaEdge's signals, and can fixing it make them profitable? REAL Dhan 1-min option bars only.

Part 1 - diagnosis: where the money is lost (index, side, hour, days to expiry, against-trend cards, stacked positions, reward/risk of
the card's levels, entry price vs market), with how many of the 14 days agree.

Part 2 - fixes, each with a mechanism, declared before any score (and stacked in this order):
  nifty     NIFTY cards only (SENSEX cards lose even by AlphaEdge's own recorded P&L; SENSEX options cost more to trade)
  limit     a buy limit at the card's entry price for 5 minutes, instead of buying at market (do not pay up)
  trend     skip cards against the 1-min EMA9/EMA21 trend of the index (AlphaEdge is trend-following; ~15-20% of its cards are not)
  one_open  skip a card while a position on the same index is still open (repeated / stacked signals concentrate risk)
  rr        skip cards whose T1 is less than half their SL distance (the levels need a very high win rate)
  exits     sell half at T1; the rest runs to T2 with its stop moved to the entry price (let winners run)
Scored on the first 8 card days (fit, 19 Oct - 4 Nov) and the last 6 (holdout, 5 Nov - 18 Dec), and day by day.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lab import *  # noqa: E402,F403
from alphaedge_real import cards  # noqa: E402
from families import ema  # noqa: E402

FLAT = bar_of("15:15")
FIXES = ["nifty", "limit", "trend", "one_open", "rr", "exits"]
LIMIT_THROUGH = 0.0          # a resting limit counts as filled only if the bar's low trades this many rupees below it (queue risk)


def simulate(a, entry: float, first: int, sl: float, t1: float, t2: float, sym: str, units: int, mode: str,
             fill_bar: int | None = None) -> dict:
    """Exit a long position (entered at `entry`, exits scanned from bar `first`). mode 'card': all out at T1 or SL; 'half': half at T1,
    the rest to T2 with the stop at entry from the bar after T1. SL first in an ambiguous bar; flat 15:15.
    fill_bar: a limit filled inside this bar - only the stop is checked in it (the order of the bar's high and low is unknown)."""
    o, h, l, c, _ = a
    sp = slip(sym)
    half = units // 2 if mode == "half" else units
    legs, left, stop, t1_done = [], units, sl, False
    if fill_bar is not None and l[fill_bar] <= sl:
        px = sl * (1 - sp)
        return dict(net=(px - entry) * units - fees(entry, px, units), gross=(px - entry) * units, why="SL", exit_bar=fill_bar)
    m = first
    while m <= FLAT:
        if l[m] <= stop:
            legs.append((left, min(stop, o[m]) * (1 - sp), "SL" if not t1_done else "BE"))
            left = 0
            break
        if not t1_done and h[m] >= t1:
            if mode == "card":
                legs.append((units, t1, "T1")); left = 0; break
            legs.append((half, t1, "T1")); left -= half; t1_done = True
            if h[m] >= t2:
                legs.append((left, t2, "T2")); left = 0; break
            stop = entry                          # cost stop from the next bar
            m += 1
            continue
        if t1_done and h[m] >= t2:
            legs.append((left, t2, "T2")); left = 0; break
        m += 1
    if left:
        legs.append((left, c[FLAT] * (1 - sp), "TIME"))
    out_units = sum(u for u, _, _ in legs)
    avg_exit = sum(u * p for u, p, _ in legs) / out_units
    gross = (avg_exit - entry) * units
    net = gross - fees(entry, avg_exit, units, orders=1 + len(legs))
    return dict(net=net, gross=gross, why="+".join(w for _, _, w in legs), exit_bar=min(m, FLAT))


def build() -> pd.DataFrame:
    C = cards()
    rows, cache = [], {}
    for r in C.itertuples():
        if (r.sym, r.day) not in cache:
            cache[(r.sym, r.day)] = Day(r.sym, r.day)
        D = cache[(r.sym, r.day)]
        if not D.ok or r.expiry != D.expiry or pd.isna(r.entry) or pd.isna(r.sl) or pd.isna(r.t1) or not (0 <= r.m < FLAT - 1):
            continue
        a = D.arrays(r.opt, r.strike)
        if a is None:
            continue
        o, h, l, c, live = a
        units = int(r.lot) if pd.notna(r.lot) else LOT[r.sym]
        t2 = r.t2 if pd.notna(r.t2) and r.t2 > r.t1 else r.t1 * 1.5
        side = 1 if r.opt == "CE" else -1
        e9, e21 = ema(D.spot, 9), ema(D.spot, 21)
        base = dict(sym=r.sym, day=r.day, time=str(r.Time)[:5], m=r.m, opt=r.opt, strike=r.strike, card_entry=r.entry, sl=r.sl, t1=r.t1,
                    t2=t2, units=units, dte=D.dte, hour=str(r.Time)[:2], status=r.status,
                    trend_ok=bool(side * (e9[r.m] - e21[r.m]) > 0),
                    rr=(r.t1 - r.entry) / (r.entry - r.sl) if r.entry > r.sl else np.nan,
                    mkt_vs_card=c[r.m] * (1 + slip(r.sym)) - r.entry)
        for exe in ("market", "limit"):
            fill_bar = None
            if exe == "market":
                px, first = c[r.m] * (1 + slip(r.sym)), r.m + 1
            else:
                mk = c[r.m] * (1 + slip(r.sym))
                if mk <= r.entry:
                    px, first = mk, r.m + 1
                else:
                    f = [x for x in range(r.m + 1, min(r.m + 6, FLAT)) if l[x] <= r.entry - LIMIT_THROUGH]
                    if not f:
                        continue                     # limit never filled: no trade
                    px, first, fill_bar = float(r.entry), f[0] + 1, f[0]
            for mode in ("card", "half"):
                s = simulate(a, px, first, r.sl, r.t1, t2, r.sym, units, mode, fill_bar=fill_bar)
                rows.append({**base, "exe": exe, "mode": mode, "entry_px": px, "entry_bar": first - 1, **s})
    return pd.DataFrame(rows)


def apply(R: pd.DataFrame, fixes: set[str]) -> pd.DataFrame:
    x = R[(R.exe == ("limit" if "limit" in fixes else "market")) & (R["mode"] == ("half" if "exits" in fixes else "card"))]
    if "nifty" in fixes:
        x = x[x.sym == "NIFTY"]
    if "trend" in fixes:
        x = x[x.trend_ok]
    if "rr" in fixes:
        x = x[x.rr >= 0.5]
    if "one_open" in fixes:                          # sequential: skip while a taken position on the same index is open
        keep = []
        for (_, _), g in x.sort_values("entry_bar").groupby(["day", "sym"]):
            busy_until = -1
            for i, t in g.iterrows():
                if t.entry_bar >= busy_until:
                    keep.append(i); busy_until = t.exit_bar
        x = x.loc[keep]
    return x


def line(name: str, x: pd.DataFrame, base_daily: pd.Series, fit_days: set) -> str:
    daily = x.groupby("day").net.sum().reindex(base_daily.index).fillna(0.0)
    fit, hold = x[x.day.isin(fit_days)], x[~x.day.isin(fit_days)]
    better = (daily > base_daily + 1e-9).sum() if name != "baseline" else 0
    return (f"{name:28s} fit {fit.net.sum():+8.0f} (n{len(fit):3d}) | holdout {hold.net.sum():+8.0f} (n{len(hold):3d}) | ALL {x.net.sum():+8.0f} "
            f"avg {x.net.mean() if len(x) else 0:+6.0f} win {(x.net > 0).mean() if len(x) else 0:4.0%} | days+ {(daily > 0).sum():2d}/14 | "
            f"days better than baseline {better:2d}/14")


if __name__ == "__main__":
    R = build()
    (OUT / "alphaedge").mkdir(parents=True, exist_ok=True)
    R.to_csv(OUT / "alphaedge" / "fix_trades.csv", index=False)
    all_days = sorted(R.day.unique())
    fit_days = set(all_days[:8])
    B = apply(R, set())
    print(f"priced cards: {len(B)} on {len(all_days)} days | fit {all_days[0]}..{all_days[7]} | holdout {all_days[8]}..{all_days[-1]}")

    print("\n=== Part 1: where AlphaEdge loses (buy at market, card's own SL/T1; Rs net per lot) ===")
    def table(col):
        g = B.groupby(col)
        t = pd.DataFrame({"n": g.size(), "net": g.net.sum().round(0), "avg": g.net.mean().round(0), "win": g.net.apply(lambda s: (s > 0).mean()).round(2),
                          "days+": g.apply(lambda q: f"{(q.groupby('day').net.sum() > 0).sum()}/{q.day.nunique()}")})
        print(f"-- by {col}\n" + t.to_string())
    B = B.assign(rr_bucket=pd.cut(B.rr, [-np.inf, 0.5, 0.75, 1.0, np.inf], labels=["<0.5", "0.5-0.75", "0.75-1", ">=1"]),
                 chase=pd.cut(B.mkt_vs_card, [-np.inf, -3, 0, 3, np.inf], labels=["mkt >3 below card", "0-3 below", "0-3 above", ">3 above"]),
                 dte_b=B.dte.map(lambda d: "0 (expiry)" if d == 0 else ("1" if d == 1 else "2+")))
    for col in ("sym", "opt", "hour", "dte_b", "trend_ok", "rr_bucket", "chase"):
        table(col)
    rep = B.sort_values("m").groupby(["day", "sym", "strike", "opt"]).cumcount()
    B = B.assign(repeat=np.where(rep > 0, "repeat of a contract", "first card on it"))
    table("repeat")

    print("\n=== Part 2: fixes (declared before scoring) ===")
    base_daily = B.groupby("day").net.sum()
    print(line("baseline", B, base_daily, fit_days))
    for f in FIXES:
        print(line(f"only {f}", apply(R, {f}), base_daily, fit_days))
    print("-- stacked in the declared order")
    cur = set()
    for f in FIXES:
        cur = cur | {f}
        print(line("+ " + f, apply(R, cur), base_daily, fit_days))
    full = apply(R, set(FIXES))
    print("\nper day, all fixes vs baseline:")
    d = pd.DataFrame({"baseline": base_daily.round(0), "all fixes": full.groupby("day").net.sum().reindex(base_daily.index).fillna(0).round(0),
                      "trades": full.groupby("day").size().reindex(base_daily.index).fillna(0).astype(int)})
    print(d.to_string())
