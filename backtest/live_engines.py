"""Live engines: Dhan candles (today, as they form) + AlphaEdge signals -> all three engines -> live results.

Every cycle it
  1. pulls today's 5-minute NIFTY/SENSEX candles from Dhan (read-only; the still-forming bar is dropped),
  2. reads the AlphaEdge signals kept up to date by live_signals.py (signals/signals.xlsx),
  3. re-runs Own scanner, Own scanner v5, Own scanner v5 tuned and Broker signals through the eight-check gate (v4 config) on REAL Dhan option prices,
     and AlphaEdge fixed / AlphaEdge fixed + half-exits (AlphaEdge's own cards with the research fixes, net of costs; alphaedge_fixed.py),
  4. writes backtest/live/live_results.xlsx and prints a summary plus any NEW entries.
It only recomputes when a new bar or a new signal row has arrived. Normally started by ../run_all.py.

    python live_engines.py                  # run until Ctrl-C
    python live_engines.py --once           # a single cycle
    python live_engines.py --since 2026-12-14   # also include earlier days (cached / fetched once)

Option prices are Dhan's real 1-min option bars (live_real.py fetches today's legs fresh each cycle, never cached); a signal with no real
price is skipped (NOREAL), never modelled.
Trades whose SL/targets haven't been reached yet are shown as OPEN with a mark-to-market P&L.
Needs backtest/.env with DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN; a fresh token is picked up without a restart.
"""
from __future__ import annotations

import argparse
import dataclasses
import os
import sys
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("BACKTEST_VERSION", "v4")
import alphaedge_fixed as AF  # noqa: E402
import backtest as B  # noqa: E402
import engines as E  # noqa: E402
from candles import IST, CandleStore, _empty, fetch_day_dhan  # noqa: E402
from dhan_client import TokenExpiredError, load_config  # noqa: E402

TZ = ZoneInfo("Asia/Kolkata")
SIGNALS_XLSX = HERE.parent / "signals" / "signals.xlsx"
OUT_DIR = HERE / "live"
ENGINES = ["Own scanner", "Own scanner v5", "Own scanner v5 tuned", "Broker signals",
           "AlphaEdge fixed", "AlphaEdge fixed + half-exits", "Momentum + range levels"]   # real signals only (Dhan candles / AlphaEdge cards); the simulated-signal engines are research-only
SEEDED = ()                                                       # (kept for the seeded-engine code paths: Decoded replica, Two-layer model)


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# --------------------------------------------------------------------------- open trades
_orig_simulate_exit = B.simulate_exit


def _open_aware_exit(entry, bars, units, cfg):
    """The exit simulator force-closes at the last bar it has ('EOD'). On a day in progress that last bar is before the
    flatten time, so the trade isn't really over: report it as OPEN (P&L marked to the last bar) and keep it pending
    until the flatten time, so the gate still sees the position as held."""
    res = _orig_simulate_exit(entry, bars, units, cfg)
    if res.exit_reason == "EOD" and len(bars):
        flat = pd.Timestamp(f"{bars['ts_close'].iloc[0]:%Y-%m-%d} {cfg['exits']['flatten_time']}", tz=bars["ts_close"].iloc[0].tz)
        if res.exit_ts < flat:
            return dataclasses.replace(res, exit_reason="OPEN", exit_ts=flat)
    return res


B.simulate_exit = _open_aware_exit


# --------------------------------------------------------------------------- live candles
def reload_env() -> None:
    """Re-read the Dhan keys from backtest/.env (tokens expire daily; this avoids restarting)."""
    from dotenv import dotenv_values
    for k, v in dotenv_values(HERE / ".env").items():
        if k.startswith("DHAN_") and v:
            os.environ[k] = v


def completed_bars(df: pd.DataFrame, now: pd.Timestamp, minutes: int) -> pd.DataFrame:
    """Keep only bars that have finished by `now` (a bar stamped with its start time is complete once start + interval <= now)."""
    return df[df["ts"] + pd.Timedelta(minutes=minutes) <= now].reset_index(drop=True)


class LiveStore(CandleStore):
    """CandleStore whose 'today' always comes fresh from Dhan (never read from or written to the cache while the day is in
    progress, so a half-finished day can't freeze). Earlier days use the normal cache."""

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.today: date = datetime.now(TZ).date()
        self._live: dict[str, pd.DataFrame] = {}

    def set_today(self, today: date) -> None:
        if today != self.today:
            self._live.clear()
        self.today = today

    def refresh(self) -> list[str]:
        """Fetch today's completed bars. Returns the symbols whose request failed (their previous bars are kept)."""
        failed, now = [], pd.Timestamp(datetime.now(TZ))
        for sym in E.SYMS:
            if self.today.weekday() >= 5:
                self._live[sym] = _empty()
                continue
            df = fetch_day_dhan(self._client_(), self.cfg, self._sec_id(sym), self.today)
            if df is None:
                failed.append(sym)
                continue
            self._live[sym] = completed_bars(df, now, self.cfg["data"]["interval_minutes"])   # drop the bar still forming
        return failed

    def get_day(self, symbol: str, day: date) -> pd.DataFrame:
        if day == self.today:
            return self._live.get(symbol, _empty())
        return super().get_day(symbol, day)

    def finalize_today(self) -> bool:
        """After the close, write the finished day into the shared cache (replacing any partial copy)."""
        ok = True
        for sym in E.SYMS:
            df = self._live.get(sym, _empty())
            if df.empty or df["ts"].iloc[-1].strftime("%H:%M") != "15:25":        # last 5-min bar of the session
                ok = False
                continue
            df.assign(source="dhan").to_csv(self._csv(sym, self.today), index=False)
        return ok


# --------------------------------------------------------------------------- AlphaEdge signals
def load_broker_signals(path: Path = SIGNALS_XLSX) -> pd.DataFrame:
    """signals.xlsx (Index, Trade, Date, Time, Status ...) -> engine format (date, time, index, side). Cards that were never
    entered ('Not Triggered') are left out, as in versions/v4/engine_signals.csv."""
    cols = pd.DataFrame(columns=E.SIG_COLS)
    if not path.exists():
        return cols
    d = pd.read_excel(path).dropna(subset=["Index", "Trade", "Date", "Time"])
    d = d[~d["Status"].fillna("").astype(str).str.contains("not triggered", case=False)]
    out = pd.DataFrame({"date": d["Date"].astype(str).str[:10], "time": d["Time"].astype(str).str[:5],
                        "index": d["Index"].astype(str).str.upper(), "side": d["Trade"].astype(str).str.extract(r"\b(CE|PE)\b")[0]})
    out = out[out["index"].isin(E.SYMS) & out["side"].notna()].drop_duplicates()
    return out[E.SIG_COLS].reset_index(drop=True)


def candle_frames(store: LiveStore, lo: date, hi: date) -> dict:
    """{symbol: DataFrame[ts, open, high, low, close, volume]} with naive 'ts' strings, the shape the engines expect."""
    out = {}
    for sym in E.SYMS:
        frames, d = [], lo
        while d <= hi:
            df = store.get_day(sym, d)
            if not df.empty:
                frames.append(df[["ts", "open", "high", "low", "close", "volume"]].assign(ts=lambda x: x.ts.dt.strftime("%Y-%m-%d %H:%M")))
            d = d.fromordinal(d.toordinal() + 1)
        out[sym] = pd.concat(frames) if frames else pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
    return out


# --------------------------------------------------------------------------- one cycle
def mean_curve(ledgers: list[pd.DataFrame]) -> pd.DataFrame:
    """Average, over seeds, of the cumulative P&L by entry time (a seed with no trade yet counts as 0)."""
    cums = []
    for df in ledgers:
        if df is None or df.empty or "pnl" not in df:
            cums.append(pd.Series(dtype=float))
            continue
        t = df[df.verdict == "TAKE"].sort_values(["date", "time"])
        idx = pd.to_datetime(t["date"].astype(str) + " " + t["time"].astype(str))
        cums.append(pd.Series(pd.to_numeric(t["pnl"], errors="coerce").fillna(0.0).cumsum().to_numpy(), index=idx).groupby(level=0).last())
    grid = sorted(set().union(*[c.index for c in cums])) if cums else []
    if not grid:
        return pd.DataFrame(columns=["ts", "mean"])
    mean = pd.concat([c.reindex(grid).ffill().fillna(0.0) for c in cums], axis=1).mean(axis=1)
    return pd.DataFrame({"ts": [f"{x:%Y-%m-%d %H:%M}" for x in grid], "mean": mean.to_numpy()})


def _stats(df: pd.DataFrame) -> dict:
    if df is None or df.empty or "verdict" not in df or "pnl" not in df:
        return dict(trades=0, open=0, closed_pnl=0.0, open_pnl=0.0, win=np.nan)
    t = df[df.verdict == "TAKE"]
    pnl = pd.to_numeric(t["pnl"], errors="coerce").fillna(0.0)
    is_open = t["exit_reason"].astype(str).eq("OPEN")
    closed = pnl[~is_open]
    return dict(trades=len(t), open=int(is_open.sum()), closed_pnl=float(closed.sum()), open_pnl=float(pnl[is_open].sum()),
                win=float((closed > 0).mean()) if len(closed) else np.nan)


def run_cycle(store: LiveStore, lo: date, seeds: int, announced: set | None) -> tuple[dict, set, list[str]]:
    """Run every engine on what is known right now. Returns (sheets for the workbook, keys of today's TAKE entries, text lines)."""
    for k in [k for k in store.cfg if k.startswith("_")]:   # per-cycle caches (premium paths etc.) must not outlive the data
        del store.cfg[k]
    store.cfg["mode"] = "real"
    today = store.today
    candles = candle_frames(store, lo, today)
    if candles["NIFTY"].empty:
        raise LookupError("no completed candles yet today")
    real = load_broker_signals()
    until = pd.Timestamp(datetime.now(TZ))
    lines, sheets, summary, takes = [], {}, [], set()
    for name in ENGINES:
        try:
            res = E.run_engine(name, store, lo, today, candles, real, seeds, until)
        except ValueError as e:                                   # e.g. no broker signals yet
            lines.append(f"  {name}: {e}")
            summary.append(dict(engine=name, note=str(e)))
            continue
        if len(res) == 1:
            _, g, r = res[0]
            sg, sr = _stats(g[3]), _stats(r[3])
            sheets[f"{name} gated"[:31]], sheets[f"{name} ungated"[:31]] = g[3], r[3]
            if not g[3].empty and "verdict" in g[3]:
                t = g[3][(g[3].verdict == "TAKE") & (g[3].date == f"{today:%Y-%m-%d}")]
                takes |= {(name, r_.date, r_.time, r_.index, r_.side) for r_ in t.itertuples()}
            summary.append(dict(engine=name, **{f"gated_{k}": v for k, v in sg.items()}, **{f"ungated_{k}": v for k, v in sr.items()}))
            lines.append(f"  {name:<16} gated {sg['trades']:>3} trades closed {sg['closed_pnl']:>+9,.0f} open {sg['open']} ({sg['open_pnl']:>+8,.0f})"
                         f" | ungated {sr['trades']:>3} trades closed {sr['closed_pnl']:>+9,.0f} open {sr['open']} ({sr['open_pnl']:>+8,.0f})")
        else:                                                     # replica: many seeds -> distribution
            st = [(_stats(g[3]), _stats(r[3])) for _, g, r in res]
            gp = np.array([s[0]["closed_pnl"] + s[0]["open_pnl"] for s in st]); rp = np.array([s[1]["closed_pnl"] + s[1]["open_pnl"] for s in st])
            summary.append(dict(engine=f"{name} (mean of {len(res)} seeds)", gated_trades=np.mean([s[0]["trades"] for s in st]),
                                gated_closed_pnl=gp.mean(), ungated_trades=np.mean([s[1]["trades"] for s in st]), ungated_closed_pnl=rp.mean(),
                                note=f"ungated min {rp.min():+,.0f} / max {rp.max():+,.0f}; positive in {(rp > 0).mean():.0%} of seeds"))
            sheets[f"{name} gated curve"] = mean_curve([g[3] for _, g, _ in res])
            sheets[f"{name} ungated curve"] = mean_curve([r[3] for _, _, r in res])
            lines.append(f"  {name:<16} {len(res)} seeds: gated mean {gp.mean():>+9,.0f} | ungated mean {rp.mean():>+9,.0f} "
                         f"(min {rp.min():+,.0f}, max {rp.max():+,.0f}, {(rp > 0).mean():.0%} of seeds > 0)")
    if announced is not None:
        for k in sorted(takes - announced, key=lambda k: k[2]):
            lines.append(f"  NEW ENTRY  [{k[0]}] {k[2]} {k[3]} {k[4]}")
    sheets = {"Summary": pd.DataFrame(summary), **sheets}
    return sheets, takes, lines


def save_results(sheets: dict) -> Path:
    OUT_DIR.mkdir(exist_ok=True)
    path = OUT_DIR / "live_results.xlsx"
    tmp = OUT_DIR / ".live_results.tmp.xlsx"
    with pd.ExcelWriter(tmp, engine="openpyxl") as xw:
        for name, df in sheets.items():
            df.to_excel(xw, sheet_name=name[:31], index=False)
    os.replace(tmp, path)                                         # atomic: never a half-written workbook
    return path


# --------------------------------------------------------------------------- loop
def phase(now: datetime) -> str:
    """session | after_close | closed"""
    if now.weekday() >= 5:
        return "closed"
    hm = (now.hour, now.minute)
    if (9, 15) <= hm < (15, 35):
        return "session"
    return "after_close" if hm >= (15, 35) else "closed"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--interval", type=int, default=60, help="seconds between Dhan polls during the session (default 60)")
    ap.add_argument("--seeds", type=int, default=10, help="Decoded-replica seeds (default 10)")
    ap.add_argument("--since", help="first day to include (default: today only)")
    ap.add_argument("--once", action="store_true", help="run one cycle and exit")
    args = ap.parse_args()

    import live_real
    live_real.install()                       # today's real option legs: fetched fresh, never cached
    cfg = load_config("v4")
    store = LiveStore(cfg)
    last_fp, announced, finalized, last_err, note_err = None, None, None, None, None
    log("live engines started (Dhan read-only + AlphaEdge signals); Ctrl-C to stop")
    while True:
        now = datetime.now(TZ)
        ph = phase(now)
        due = args.once or last_fp is None or ph == "session" or (ph == "after_close" and finalized != now.date())
        if due and ph == "session":
            try:                                                  # when each AlphaEdge card was first seen (alphaedge_fixed: entry from then, LATE if > 5 min)
                AF.note_seen(pd.Timestamp(now))
                note_err = None
            except Exception as e:
                if note_err != repr(e):
                    log(f"could not note new AlphaEdge cards: {type(e).__name__}: {e}")
                note_err = repr(e)
        if due:
            try:
                store.set_today(now.date())
                failed = store.refresh() if now.weekday() < 5 else []
                if failed:
                    log(f"Dhan request failed for {', '.join(failed)} - using the previous bars")
                lo = date.fromisoformat(args.since) if args.since else now.date()
                sig_mtime = SIGNALS_XLSX.stat().st_mtime if SIGNALS_XLSX.exists() else 0
                fp = (now.date(), tuple(len(store.get_day(s, now.date())) for s in E.SYMS), sig_mtime)
                if fp != last_fp:
                    sheets, takes, lines = run_cycle(store, lo, args.seeds, announced)
                    last_bar = max((df["ts"].iloc[-1] for df in (store.get_day(x, now.date()) for x in E.SYMS) if not df.empty), default=None)
                    sheets["Status"] = pd.DataFrame([dict(
                        updated=f"{datetime.now(TZ):%Y-%m-%d %H:%M:%S}", phase=ph, today=f"{now.date()}", bars_NIFTY=fp[1][0], bars_SENSEX=fp[1][1],
                        last_bar_close=f"{last_bar + pd.Timedelta(minutes=cfg['data']['interval_minutes']):%H:%M}" if last_bar is not None else "",
                        broker_signals=int((load_broker_signals().date == f"{now.date()}").sum()), seeds=args.seeds, premiums="real (Dhan 1-min option bars)")])
                    path = save_results(sheets)
                    log(f"bars {fp[1]} | signals file {'updated' if last_fp and fp[2] != last_fp[2] else 'read'} -> {path.relative_to(HERE.parent)}")
                    for ln in lines:
                        print(ln, flush=True)
                    last_fp, announced = fp, takes
                if ph == "after_close" and finalized != now.date():
                    if store.finalize_today():
                        finalized = now.date()
                        log("session over: today's candles saved to the cache")
                last_err = None
            except TokenExpiredError:
                if last_err != "token":
                    log("Dhan token expired / rejected - put a fresh DHAN_ACCESS_TOKEN in backtest/.env (picked up automatically)")
                last_err = "token"
                reload_env()
                store._client = None
            except LookupError as e:
                if last_err != str(e):
                    log(str(e))
                last_err = str(e)
            except Exception as e:                                # keep the loop alive; show the cause once
                if last_err != repr(e):
                    log(f"error: {type(e).__name__}: {e}")
                last_err = repr(e)
        if args.once:
            return 0 if last_err is None else 1
        time.sleep(args.interval if ph == "session" else 300)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nstopped.")
