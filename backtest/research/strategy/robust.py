"""Stress tests of the only pick that survived the test months: NIFTY expiry-day (DTE 0) trend buying
(families.replica: every 30 min from 09:20 to 14:30, EMA9 vs EMA21 of 1-min spot -> CE/PE, the strike nearest Rs 160, SL Rs 35, target Rs 25,
flat 15:15). Everything here is a fragility check AFTER the test; nothing in it is used to change the rule."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lab import *  # noqa: E402,F403
from families import replica  # noqa: E402
from alphaedge_real import run as alphaedge_cards  # noqa: E402

PICK = dict(every=30, rule="ema", sl_rs=35, t1_rs=25)


def trades(sym: str, dte0_only=True, **kw) -> pd.DataFrame:
    rows = []
    for d in days(sym):
        D = Day(sym, d)
        if not D.ok or (dte0_only and D.dte != 0):
            continue
        for t in replica(D, **kw):
            t["split"] = split_of(d)
            rows.append(t)
    return pd.DataFrame(rows)


def line(name: str, T: pd.DataFrame) -> str:
    parts = []
    for sp in ("train", "val", "test"):
        g = T[T.split == sp] if len(T) else T
        parts.append(f"{sp} {g.net.sum() if len(g) else 0:+8.0f} (n{len(g)})")
    daily = T.groupby("day").net.sum() if len(T) else pd.Series(dtype=float)
    return f"{name:34s} " + " | ".join(parts) + f" | ALL {T.net.sum() if len(T) else 0:+8.0f}, days+ {(daily > 0).mean() if len(daily) else 0:.0%}"


if __name__ == "__main__":
    base = trades("NIFTY", **PICK)
    base.to_csv(OUT / "search" / "pick_trades.csv", index=False)
    print("=== the pick, every NIFTY expiry day (Oct 2025 - Dec 2026) ===")
    print(line("pick", base))
    daily = base.groupby("day").net.sum().sort_values()
    s = stats(daily)
    print(f"per expiry day: n {s['n']}, mean {s['avg']:+.0f} (+-{s['ci95']}), positive {s['win']:.0%}, worst {daily.min():+.0f}, best {daily.max():+.0f}")
    top5 = daily.sort_values(ascending=False).head(5).sum()
    print(f"share of the total from the 5 best days: {top5 / daily.sum():.0%} | total without them: {daily.sum() - top5:+.0f}")
    print(f"max drawdown (daily): {max_drawdown(daily.sort_index()):.0f} | t-stat of the daily mean: {daily.mean() / (daily.std(ddof=1) / np.sqrt(len(daily))):.2f}")

    print("\n=== execution: later fills, higher costs ===")
    for dl in (1, 2):
        print(line(f"fill {dl} min after the decision", trades("NIFTY", **PICK, delay=dl)))
    print(line("slippage x2", trades("NIFTY", **PICK, slip_mult=2.0)))
    print(line("slippage x3", trades("NIFTY", **PICK, slip_mult=3.0)))

    print("\n=== one-step neighbours (all three periods) ===")
    for name, kw in [("every 15 min", dict(PICK, every=15)), ("range side instead of EMA", dict(PICK, rule="range")),
                     ("SL 30 / target 15", dict(PICK, sl_rs=30, t1_rs=15)), ("SL 20 / target 10", dict(PICK, sl_rs=20, t1_rs=10)),
                     ("premium Rs 120", dict(PICK, premium=120)), ("premium Rs 200", dict(PICK, premium=200)),
                     ("flat 15:00", dict(PICK, flat="15:00")), ("last entry 13:00", dict(PICK, last="13:00")),
                     ("first entry 09:35 (offset clock)", dict(PICK, first="09:35"))]:
        print(line(name, trades("NIFTY", **kw)))

    print("\n=== same rule elsewhere ===")
    print(line("NIFTY, day before expiry (DTE 1)", trades("NIFTY", dte0_only=False, **PICK).pipe(lambda t: t[t.dte == 1])))
    print(line("NIFTY, DTE 2+", trades("NIFTY", dte0_only=False, **PICK).pipe(lambda t: t[t.dte >= 2])))
    print(line("SENSEX expiry day (SL 45 / tgt 30)", trades("SENSEX", every=30, rule="ema", sl_rs=45, t1_rs=30)))
    print(line("SENSEX expiry day (SL 60 / tgt 40)", trades("SENSEX", every=30, rule="ema", sl_rs=60, t1_rs=40)))

    print("\n=== where the money comes from (all periods) ===")
    b = base.assign(hr=base.m_in.map(lambda m: hhmm(m)[:2]))
    print(b.groupby("side").net.agg(["size", "sum", "mean"]).round(0).to_string())
    print(b.groupby("hr").net.agg(["size", "sum", "mean"]).round(0).to_string())
    print("exit reasons:", b.why.value_counts().to_dict())
    print("entry premium p10/p50/p90:", base.entry.quantile([.1, .5, .9]).round(1).tolist())

    print("\n=== on AlphaEdge's own days (NIFTY, expiry days only) ===")
    A = alphaedge_cards()
    A = A[(A.why == "") & (A.sym == "NIFTY")]
    ae_days = sorted({d for d in A.day if Day("NIFTY", d).dte == 0})
    for d in ae_days:
        a = A[A.day == d]
        r = base[base.day == d]
        print(f"  {d}: AlphaEdge market-follow {a.market_net.sum():+7.0f} (n{len(a)}) | pick {r.net.sum():+7.0f} (n{len(r)})")
