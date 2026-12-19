"""The three engines, shared by the Streamlit app (app.py) and the live runner (live_engines.py).

  Own scanner     - 5-min bursts found in the candles, through the eight-check gate
  Own scanner v5  - the same scanner, but no trades on days that open within 0.20% of yesterday's close, and a wider T2 target (0.35)
  Own scanner v5 tuned - v5 entries, exits tuned on real prices (T1 +10% sells 25%, flat 15:00, max 4 trades/day)
  Own scanner v6  - v5 plus multi-timeframe indicator rules from Dhan candles (indicators.py): price above/below VWAP, 15-min MACD and RSI
                    (not stretched), and a burst of at least 0.65 x ATR(14) of the 5-min bars
  Broker signals  - AlphaEdge signals (date, time, index, side) replayed through the gate
  AlphaEdge fixed - AlphaEdge's own cards (strike, entry, SL, T1) with the research fixes: NIFTY only, a 5-minute buy limit at the card's
                    price; all out at T1/SL. "+ half-exits": half at T1, the rest to T2 with a cost stop. P&L NET of slippage and costs;
                    ungated = every card at market (AlphaEdge as it is). See alphaedge_fixed.py
  Momentum + range levels - our own NIFTY strategy (research/decode2): trend side, a 5-min index move >= 0.25% with the trade,
                    the Rs 160 strike above its own VWAP, stop/target 8x/6x the option's 1-min range; NET. See momentum_range.py
  Decoded replica - random signal times (pattern from the broker signals) + EMA-trend direction; many seeds
  Two-layer model - expiry-aware daily signal count x per-minute volatility/IV hazard + trend direction; many seeds (two_layer_model.py);
                    filled at the next 5-min close (see fill_at_next_close)
Moved out of app.py unchanged, except for the optional `until` cut-off used when the day is still in progress.
"""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

os.environ.setdefault("BACKTEST_VERSION", "v4")
import alphaedge_fixed as AF
import momentum_range as MR
import backtest as B
from candles import CandleStore

SYMS = ("NIFTY", "SENSEX")
SIG_COLS = ["date", "time", "index", "side"]
V5 = {"gate": {"gap_min": 0.20}, "exits": {"t2_pct": 0.35}}      # chosen on Oct 2025-Aug 2026 only (research notes: Sep-Dec 2026 was the untouched test)
V6 = {"gate": {"gap_min": 0.20, "v6": {"vwap": True, "macd15": True, "rsi15": [-50, 25], "atr_k": 0.65}}, "exits": {"t2_pct": 0.35}}
# v5 entries with exits tuned on REAL prices (research/exits_sizing, train Oct25-Mar26 + validation Apr-Aug26 only): T1 +10% selling a quarter,
# stop 15%, T2 +35%, flat at 15:00, at most 4 trades a day. On the untouched Sep-Dec 2026 test it still lost (-9.4k vs v5 -19.1k): a live comparison, not a proven edge.
V5T = {"gate": {"gap_min": 0.20}, "exits": {"sl_pct": 0.15, "t1_pct": 0.10, "t1_fraction": 0.25, "t2_pct": 0.35, "flatten_time": "15:00"},
       "risk": {"max_trades_per_day": 4}}
VARIANTS = {"Own scanner v5": V5, "Own scanner v5 tuned": V5T, "Own scanner v6": V6}


def summarize(rows: list[dict]) -> tuple[float, int, float, pd.DataFrame]:
    df = pd.DataFrame(rows)
    if df.empty or "pnl" not in df:
        return 0.0, 0, 0.0, df
    t = df[df.verdict == "TAKE"]
    p = pd.to_numeric(t.pnl)
    return float(p.sum()), len(t), float((p > 0).mean()) if len(t) else 0.0, df


def replica_signals(seed: int, days: list[str], candles: dict, real: pd.DataFrame, until: pd.Timestamp | None = None) -> pd.DataFrame:
    """Decoded replica (engine_decode/FINDINGS.md s.4): times from the real time-of-day pattern (other days; falls back to a morning-weighted
    default), count per index-day = real count (or a default), direction = sign(last completed 5-min close - EMA4 of 5-min closes)."""
    rng, out = np.random.default_rng(seed), []
    default_n = {"NIFTY": 20, "SENSEX": 8}
    mins = lambda t: int(t[:2]) * 60 + int(t[3:5])
    for sym in SYMS:
        c = candles[sym].assign(dt=lambda x: pd.to_datetime(x.ts))
        for d in days:
            day = c[c.dt.dt.strftime("%Y-%m-%d") == d].reset_index(drop=True)
            if day.empty:
                continue
            r = real[(real["index"] == sym)] if len(real) else real
            n = int((r.date == d).sum()) if len(r) else 0
            n = n or default_n[sym]
            pool = r[r.date != d].time.map(mins).values if len(r) else np.array([])
            cap = mins(until.strftime('%H:%M')) if until is not None and d == f"{until:%Y-%m-%d}" else 15 * 60 + 14
            pool = pool[pool <= cap]                                   # (live) only times that have already happened
            if cap < 9 * 60 + 20:
                continue
            ms = rng.choice(pool, n) + rng.integers(-3, 4, n) if len(pool) else (9 * 60 + 20 + rng.triangular(0, 0, max(cap - 9 * 60 - 20, 1), n)).astype(int)
            ema = day.close.ewm(span=4, adjust=False).mean()
            for m in ms:
                m = int(min(max(m, 9 * 60 + 20), cap))
                done = day.index[day.dt.dt.hour * 60 + day.dt.dt.minute + 5 <= m]       # bars fully closed by minute m
                j = done[-1] if len(done) else 0
                out.append((d, f"{m // 60:02d}:{m % 60:02d}", sym, "CE" if day.close[j] >= ema[j] else "PE"))
    return pd.DataFrame(out, columns=SIG_COLS)


def two_layer_signals(store: CandleStore, days: list[str], seeds: int, until: pd.Timestamp | None) -> list[pd.DataFrame]:
    """Two-layer model (two_layer_model.py): one signal frame per seed. Needs 1-min ATM option data (4 Dhan calls per cycle for today;
    finished days are cached) plus the AlphaEdge cards' Expiry column for holiday-shifted expiries."""
    import two_layer_model as TL
    model, client = TL.TwoLayerModel.load(), store._client_()
    known = TL.known_expiries(Path(__file__).resolve().parent.parent / "signals" / "signals.xlsx")
    now = until.replace(tzinfo=None) if until is not None else None
    today = now.date() if now is not None else date.today()      # today is fetched fresh, earlier days are cached
    feats = {}
    for d in days:
        day = date.fromisoformat(d)
        dte = TL.dte_pair(day, known)
        for sym in SYMS:
            A = TL.atm_day(client, sym, day, today)
            if len(A) < 20:
                continue
            feats[(sym, d)] = (TL.minute_features(A["spot"], A["ce_iv"], A["pe_iv"]), model.n_expected(sym, dte))
    if not feats:
        raise ValueError("no ATM option data from Dhan yet")
    out = []
    for seed in range(seeds):
        rows = []
        for (sym, d), (F, n) in feats.items():
            cap = now if (now is not None and d == f"{now:%Y-%m-%d}") else None
            rows += model.signals(seed, sym, date.fromisoformat(d), F, n, cap)
        out.append(fill_at_next_close(pd.DataFrame(rows, columns=SIG_COLS), until))
    return out


def fill_at_next_close(sigs: pd.DataFrame, until: pd.Timestamp | None = None) -> pd.DataFrame:
    """A signal at 10:03 is built from 1-min data up to 10:02, but the replay prices entries off 5-min bars. Priced at the 10:00 close
    it would buy at a stale price the market has already left (found by test: +137k -> +25k over 6 months). So the fill is the next
    5-min close (10:05; never later than 15:14), and in a live run a signal whose fill time has not arrived yet is held back."""
    if sigs.empty:
        return sigs
    m = sigs.time.str[:2].astype(int) * 60 + sigs.time.str[3:5].astype(int)
    f = np.minimum(np.ceil(m / 5).astype(int) * 5, 15 * 60 + 14)
    out = sigs.assign(time=[f"{x // 60:02d}:{x % 60:02d}" for x in f])
    if until is not None:
        now = f"{until:%Y-%m-%d} {until:%H:%M}"
        out = out[(out.date + " " + out.time) <= now]
    return out.reset_index(drop=True)


def run_engine(name: str, store: CandleStore, lo: date, hi: date, candles: dict, real: pd.DataFrame, seeds: int,
               until: pd.Timestamp | None = None):
    cfg = store.cfg
    if cfg.get("mode") != "real" and not os.environ.get("ALLOW_MODELLED_PREMIUMS"):
        cfg["mode"] = "real"                                     # real Dhan option prices only (research comparison: ALLOW_MODELLED_PREMIUMS=1)
    if name in AF.ENGINES:                                       # own card pricing on real 1-min bars (never modelled), net of costs
        g, u = AF.run(cfg, lo, hi, AF.ENGINES[name], until)
        return [("", summarize(g), summarize(u))]
    if name in MR.ENGINES:                                       # our own NIFTY momentum strategy on real 1-min option bars, net of costs
        g, u = MR.run(cfg, lo, hi, MR.ENGINES[name], until)
        return [("", summarize(g), summarize(u))]
    if name == "Own scanner" or name in VARIANTS:
        cfg["run"]["scanner"] = "own"
        if name in VARIANTS:                                     # same config with the variant's overrides; premium paths are shared (same keys)
            cfg = {**cfg, **{k: {**cfg[k], **v} for k, v in VARIANTS[name].items()}}
        return [("", summarize(B.run_range(cfg, store, lo, hi, True)), summarize(B.run_range(cfg, store, lo, hi, False)))]
    cfg["run"]["scanner"] = "engine_gate"

    def replay(sigs):
        cfg["_engine_signals"] = sigs.assign(side=sigs.side.map(lambda x: 1 if x == "CE" else -1))
        return summarize(B.run_range(cfg, store, lo, hi, True)), summarize(B.run_range(cfg, store, lo, hi, False))

    if name == "Broker signals":
        if len(real) and until is not None:                       # (live) a signal can't be later than 'now'
            real = real[(real.date < f"{until:%Y-%m-%d}") | ((real.date == f"{until:%Y-%m-%d}") & (real.time <= f"{until:%H:%M}"))]
        if real.empty:
            raise ValueError("the workbook's Signals sheet is empty")
        filled = fill_at_next_close(real, until)                  # filled at the next 5-min close, like Two-layer (a card's time is when it showed)
        if filled.empty:
            raise ValueError("no AlphaEdge signal has been filled yet")
        g, r = replay(filled)
        return [("", g, r)]
    days = sorted({d.strftime("%Y-%m-%d") for d in pd.to_datetime(candles["NIFTY"]["ts"])})
    out = []
    frames = two_layer_signals(store, days, seeds, until) if name == "Two-layer model" else None
    for s in range(seeds):
        g, r = replay(frames[s] if frames is not None else replica_signals(s, days, candles, real, until))
        out.append((f"seed {s}", g, r))
    return out
