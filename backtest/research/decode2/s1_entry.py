"""Decode step 1: line every AlphaEdge card up with the real 1-minute bars of its exact option (strike + CE/PE).

Uses only cached Dhan rolling-option bars (ATM +-10, nearest weekly expiry). For each card: price around the card
minute, where the card's entry sits relative to it, and when (if ever) the option first trades at the entry.
Writes out/cards_path.csv.
"""
from __future__ import annotations

import glob
import os
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
BT = HERE.parents[1]
CACHE = BT / "data" / "cache" / "signals"
OUT = HERE / "out"
OUT.mkdir(exist_ok=True)


def cards() -> pd.DataFrame:
    d = pd.read_excel(BT.parent / "signals" / "signals.xlsx")
    d = d[d.Date.notna() & d.Time.notna() & d.Trade.notna()].copy()
    parts = d.Trade.astype(str).str.split()
    out = pd.DataFrame({
        "day": pd.to_datetime(d.Date.astype(str).str[:10]).dt.date.astype(str),
        "time": d.Time.astype(str).str[:5], "sym": d.Index.astype(str).str.upper(),
        "strike": pd.to_numeric(parts.str[0], errors="coerce"), "opt": parts.str[1].astype(str).str.upper(),
        "entry": pd.to_numeric(d["Entry Premium"], errors="coerce"), "sl": pd.to_numeric(d["Premium SL"], errors="coerce"),
        "t1": pd.to_numeric(d["Target 1"], errors="coerce"), "t2": pd.to_numeric(d["Target 2"], errors="coerce"),
        "exit_px": pd.to_numeric(d["Exit Premium"], errors="coerce"), "status": d.Status.astype(str),
        "expiry": d.Expiry.astype(str).str[:10], "source": d.Source.astype(str), "notes": d.Notes,
    })
    hm = out.time.str.extract(r"^(\d{1,2}):(\d{2})$").astype(float)
    out["m"] = (hm[0] * 60 + hm[1] - 555)
    return out[out.m.notna() & out.strike.notna()].reset_index(drop=True)


_day_cache: dict = {}


def chain(sym: str, day: str, opt: str) -> pd.DataFrame | None:
    """All cached legs of that day/side stacked: one row per (minute, strike)."""
    key = (sym, day, opt)
    if key not in _day_cache:
        fs = glob.glob(str(CACHE / f"opt_{sym}_{day}_c1_{opt}_k*.csv"))
        if not fs:
            _day_cache[key] = None
        else:
            df = pd.concat([pd.read_csv(f) for f in fs], ignore_index=True)
            df["ts"] = pd.to_datetime(df.ts)
            df["m"] = (df.ts.dt.hour * 60 + df.ts.dt.minute - 555).astype(int)
            _day_cache[key] = df.drop_duplicates(["m", "strike"]).sort_values(["strike", "m"])
    return _day_cache[key]


def main() -> None:
    c = cards()
    rows = []
    for r in c.itertuples():
        ch = chain(r.sym, r.day, r.opt)
        rec = r._asdict()
        if ch is None:
            rec["has_data"] = False
            rows.append(rec)
            continue
        s = ch[ch.strike == r.strike].set_index("m").sort_index()
        m = int(r.m)
        rec["has_data"] = m in s.index
        rec["n_strike_bars"] = len(s)
        if m in s.index:
            b = s.loc[m]
            rec.update(o0=b.open, h0=b.high, l0=b.low, c0=b.close, spot0=b.spot, iv0=b.iv, oi0=b.oi, vol0=b.volume)
            for lag in (1, 2, 3, 5):
                if m - lag in s.index:
                    rec[f"c_m{lag}"] = s.loc[m - lag].close
            prev = s.loc[max(0, m - 15):m - 1]
            if len(prev):
                rec.update(hi15=prev.high.max(), lo15=prev.low.min())
            prevday = s.loc[:m - 1]
            if len(prevday):
                rec.update(day_hi=prevday.high.max(), day_lo=prevday.low.min(), day_open=prevday.iloc[0].open)
            # ATM distance: the strike whose k==0 leg is at this minute
            atm = ch[(ch.m == m)]
            if len(atm):
                rec["atm_strike"] = float(atm.iloc[(atm.spot - atm.strike).abs().argsort().iloc[0]].strike)
            nxt = s.loc[m:]
            if not np.isnan(r.entry):
                touch = nxt[(nxt.low <= r.entry) & (nxt.high >= r.entry)]
                rec["first_touch_m"] = touch.index[0] if len(touch) else np.nan
                above = nxt[nxt.high >= r.entry]
                below = nxt[nxt.low <= r.entry]
                rec["first_up_m"] = above.index[0] if len(above) else np.nan
                rec["first_down_m"] = below.index[0] if len(below) else np.nan
            # premiums of neighbouring strikes at the card minute (what was on offer)
            at = ch[ch.m == m][["strike", "close"]].sort_values("strike")
            rec["chain_strikes"] = ";".join(f"{int(a)}:{b:.2f}" for a, b in at.itertuples(index=False))
        rows.append(rec)
    out = pd.DataFrame(rows).drop(columns=["Index"])
    out.to_csv(OUT / "cards_path.csv", index=False)
    print(f"{len(out)} cards, with exact-strike bar at card minute: {int(out.has_data.sum())}")


if __name__ == "__main__":
    main()
