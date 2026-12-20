"""Q1 - is AlphaEdge worth copying? Re-price every AlphaEdge card on Dhan's REAL 1-min option bars and compare with what the card claims.

Exits always use the card's own SL and T1 levels (full exit at T1, which is what the cards record; SL first if one bar spans both;
flat at 15:15 if neither is hit). Follower variants:
  claimed   the card's recorded P&L (Not Triggered = 0)
  recorded  enter at the card's recorded entry price, in the first bar (signal minute .. +15) whose range contains it (research/signals H5)
  market    buy at market at the close of the signal minute (slippage and all costs)
  late1     the same, one minute later
  limit5    a buy limit at the card's entry price, valid 5 minutes (a marketable limit fills at the better of entry / market)
Only cards on the nearest weekly expiry can be priced (the cache holds that expiry)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lab import *  # noqa: E402,F403

FLAT = bar_of("15:15")


def cards() -> pd.DataFrame:
    d = pd.read_excel(BT.parent / "signals" / "signals.xlsx")
    d = d.rename(columns={"Index": "sym", "Entry Premium": "entry", "Exit Premium": "exit", "Target 1": "t1", "Target 2": "t2",
                          "Premium SL": "sl", "Expiry": "expiry", "Lot": "lot", "P&L (Rs)": "pnl", "Status": "status", "Notes": "notes"})
    parts = d["Trade"].astype(str).str.split()
    d["strike"] = pd.to_numeric(parts.str[0], errors="coerce")
    d["opt"] = parts.str[1]
    d = d[d.Date.notna() & d.Time.notna() & d.notes.isna()].copy()
    d["day"] = pd.to_datetime(d.Date.astype(str)).dt.date
    d["m"] = d.Time.astype(str).str[:5].map(bar_of)
    d["expiry"] = pd.to_datetime(d.expiry.astype(str), errors="coerce").dt.date
    return d.reset_index(drop=True)


def run() -> pd.DataFrame:
    C = cards()
    days_cache: dict = {}
    rows = []
    for r in C.itertuples():
        key = (r.sym, r.day)
        if key not in days_cache:
            days_cache[key] = Day(r.sym, r.day)
        D = days_cache[key]
        units = int(r.lot) if pd.notna(r.lot) else LOT[r.sym]
        base = dict(sym=r.sym, day=r.day, time=r.Time, contract=f"{r.strike:.0f} {r.opt}", status=r.status,
                    claimed=float(r.pnl) if pd.notna(r.pnl) else 0.0, card_entry=r.entry, sl=r.sl, t1=r.t1, units=units, why="")
        if not D.ok:
            rows.append({**base, "why": "NODATA"}); continue
        if r.expiry != D.expiry:
            rows.append({**base, "why": "OTHER_EXPIRY"}); continue
        s = D.series(r.opt, r.strike)
        if s is None or not (0 <= r.m < FLAT - 1) or pd.isna(r.entry) or pd.isna(r.sl) or pd.isna(r.t1):
            rows.append({**base, "why": "NOSTRIKE_OR_LATE"}); continue
        o, h, l, c = (s[x].to_numpy() for x in ("open", "high", "low", "close"))
        out = dict(base, live_at_signal=bool(s["live"].iloc[r.m]), mkt_px=round(c[r.m], 2), dte=D.dte)

        def trade(name, entry_px, first_bar, entry_slipped):
            m, px, why = long_exit(s, entry_px, first_bar, FLAT, r.sl, r.t1, r.sym)
            gross = (px - entry_px) * units
            out[f"{name}_entry"], out[f"{name}_exit"], out[f"{name}_why"] = round(entry_px, 2), round(px, 2), why
            out[f"{name}_gross"] = round(gross, 2)
            out[f"{name}_net"] = round(gross - fees(entry_px, px, units), 2)
            out[f"{name}_bars"] = m - first_bar + 1

        # recorded: the bar whose range contains the card's entry
        hit = [m for m in range(r.m, min(r.m + 16, FLAT)) if l[m] - 0.5 <= r.entry <= h[m] + 0.5]
        if hit:
            trade("recorded", float(r.entry), hit[0] + 1, False)
        trade("market", c[r.m] * (1 + slip(r.sym)), r.m + 1, True)
        trade("late1", c[r.m + 1] * (1 + slip(r.sym)), r.m + 2, True)
        if c[r.m] * (1 + slip(r.sym)) <= r.entry:
            trade("limit5", c[r.m] * (1 + slip(r.sym)), r.m + 1, True)
        else:
            f = [m for m in range(r.m + 1, min(r.m + 6, FLAT)) if l[m] <= r.entry]
            if f:
                trade("limit5", float(r.entry), f[0] + 1, False)
        rows.append(out)
    return pd.DataFrame(rows)


def concurrency(R: pd.DataFrame, name: str) -> int:
    best = 0
    for (sym_day), g in R.dropna(subset=[f"{name}_net"]).groupby("day"):
        ev = []
        for x in g.itertuples():
            a = bar_of(str(x.time)[:5]) + 1
            ev += [(a, 1), (a + int(getattr(x, f"{name}_bars")), -1)]
        cur = 0
        for _, e in sorted(ev):
            cur += e
            best = max(best, cur)
    return best


if __name__ == "__main__":
    R = run()
    (OUT / "alphaedge").mkdir(parents=True, exist_ok=True)
    R.to_csv(OUT / "alphaedge" / "cards_real.csv", index=False)
    print(f"cards with date+time: {len(R)} | priced on real bars: {(R.why == '').sum()} | not priced: {R[R.why != ''].why.value_counts().to_dict()}")
    print("card status:", R.status.value_counts().to_dict())
    P = R[R.why == ""]
    print(f"\nsignal minute has a real bar for the contract: {P.live_at_signal.mean():.0%}")
    print("\n=== P&L per variant (priced cards; Rs, 1 lot each) ===")
    print(f"{'variant':10s} {'trades':>6s} {'gross':>9s} {'net':>9s} {'avg net':>8s} {'win':>5s} {'PF':>5s} {'+-95%':>7s}")
    s = stats(P.claimed)
    print(f"{'claimed':10s} {s['n']:6d} {P.claimed.sum():9.0f} {'':>9s} {s['avg']:8.1f} {s['win']:5.0%}   (card's own P&L, no costs)")
    for name in ("recorded", "market", "late1", "limit5"):
        g = P[f"{name}_net"].dropna()
        s = stats(g)
        print(f"{name:10s} {s['n']:6d} {P[f'{name}_gross'].sum():9.0f} {s['total']:9.0f} {s['avg']:8.1f} {s['win']:5.0%} {s['pf']:5.2f} {s['ci95']:7.1f}")
    print("\nby index (market variant, net):")
    for sym, g in P.groupby("sym"):
        s = stats(g.market_net); print(f"  {sym:6s} n {s['n']:3d} total {s['total']:8.0f} avg {s['avg']:7.1f} win {s['win']:.0%}  | claimed {g.claimed.sum():8.0f}")
    print("\nper day (market net vs claimed):")
    d = P.groupby("day").agg(n=("market_net", "size"), market=("market_net", "sum"), claimed=("claimed", "sum")).round(0)
    print(d.to_string())
    print(f"days positive (market): {(d.market > 0).sum()} of {len(d)} | max concurrent positions (market): {concurrency(P, 'market')}")
    print("\nby entry hour (market net):")
    print(P.assign(hr=P.time.astype(str).str[:2]).groupby("hr").market_net.agg(["size", "sum", "mean"]).round(0).to_string())
    print("\nexit reasons (market):", P.market_why.value_counts().to_dict())
    print("entry gap: market fill minus card entry (Rs, median / mean):", round((P.market_entry - P.card_entry).median(), 2), "/", round((P.market_entry - P.card_entry).mean(), 2))
