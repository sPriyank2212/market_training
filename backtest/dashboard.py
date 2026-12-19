"""Live performance dashboard. Reads backtest/live/live_results.xlsx (written by live_engines.py) and refreshes itself.

    streamlit run dashboard.py        (started automatically by ../run_all.py -> http://localhost:8501)
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st

os.environ.setdefault("BACKTEST_VERSION", "v4")
from live_engines import _stats  # noqa: E402  (same P&L / open-trade arithmetic as the engines' own log)

RESULTS = Path(__file__).resolve().parent / "live" / "live_results.xlsx"
TZ = ZoneInfo("Asia/Kolkata")
ENGINES = ["Own scanner", "Own scanner v5", "Own scanner v5 tuned", "Broker signals", "AlphaEdge fixed", "AlphaEdge fixed + half-exits",
           "Momentum + range levels"]
NET = {"AlphaEdge fixed", "AlphaEdge fixed + half-exits", "Momentum + range levels"}   # P&L after slippage and costs; the others are gross
SEEDED = ()                                    # simulated-signal engines are research-only
COLS = ["date", "time", "index", "contract", "side", "entry", "exit", "exit_reason", "pnl", "verdict", "skip_reason"]

st.set_page_config(page_title="Live engines", layout="wide")


@st.cache_data(show_spinner=False)
def load(path: str, mtime: float) -> dict:                  # mtime in the key -> re-read only when the file changed
    return pd.read_excel(path, sheet_name=None)


def sheet(engine: str, kind: str) -> str:
    return f"{engine} {kind}"[:31]                         # Excel's limit on sheet names (live_engines writes them cut the same way)


def money(x: float) -> str:
    return f"{x:+,.0f}"


def curve(ledger: pd.DataFrame) -> pd.Series | None:
    """Cumulative P&L of the entered trades in entry-time order (open trades at their mark-to-market)."""
    if ledger is None or ledger.empty or "pnl" not in ledger:
        return None
    t = ledger[ledger.verdict == "TAKE"].copy()
    if t.empty:
        return None
    t["pnl"] = pd.to_numeric(t["pnl"], errors="coerce").fillna(0.0)
    t = t.sort_values(["date", "time"])
    cum = pd.Series(t["pnl"].cumsum().to_numpy(), index=pd.to_datetime(t["date"].astype(str) + " " + t["time"].astype(str)))
    return cum.groupby(level=0).last()                      # two trades in the same minute -> one point


@st.fragment(run_every="10s")
def body() -> None:
    if not RESULTS.exists():
        st.info("Waiting for the first results - live_engines.py writes them once Dhan candles are in.")
        return
    sheets = load(str(RESULTS), RESULTS.stat().st_mtime)
    stt = sheets.get("Status", pd.DataFrame()).iloc[0].to_dict() if len(sheets.get("Status", [])) else {}
    summ = sheets.get("Summary", pd.DataFrame())

    # ---- header / health
    now = datetime.now(TZ)
    upd = pd.Timestamp(stt["updated"], tz=TZ) if stt.get("updated") else None
    age = (now - upd).total_seconds() / 60 if upd is not None else None
    c = st.columns(5)
    c[0].metric("Updated", f"{upd:%H:%M:%S}" if upd is not None else "-")
    c[1].metric("Last bar closed", stt.get("last_bar_close", "-") or "-")
    c[2].metric("Bars (NIFTY / SENSEX)", f"{stt.get('bars_NIFTY', '-')} / {stt.get('bars_SENSEX', '-')}")
    c[3].metric("AlphaEdge signals today", stt.get("broker_signals", "-"))
    c[4].metric("Option prices", "real (Dhan)")
    in_session = now.weekday() < 5 and (9, 15) <= (now.hour, now.minute) < (15, 35)   # real clock, not the phase saved at the last write
    if age is not None and in_session and stt.get("phase") == "session" and age > 6:
        st.error(f"Results are {age:.0f} min old during market hours - the engines may be stuck (Dhan token expired? Safari closed?). Check signals/logs/run_all.log")

    # ---- controls
    left, right = st.columns([2, 3])
    mode = left.radio("Trades counted", ["Gated (eight-check gate / AlphaEdge fixes)", "Ungated (raw engine / every card at market)"], horizontal=True)
    gated = mode.startswith("Gated")
    kind = "gated" if gated else "ungated"
    days = sorted({str(d) for e in ENGINES for d in sheets.get(sheet(e, kind), pd.DataFrame()).get("date", pd.Series(dtype=object)).dropna()})   # an engine with no trades has an empty sheet with no 'date' column
    day = right.selectbox("Day", ["All days"] + days[::-1], index=1 if days else 0)

    def led(e: str) -> pd.DataFrame | None:
        d = sheets.get(sheet(e, kind))
        if d is None or d.empty or "date" not in d:
            return d
        return d if day == "All days" else d[d["date"].astype(str) == day]

    # ---- one card per engine, three to a row
    cols = [c_ for i in range(0, len(ENGINES), 3) for c_ in st.columns(3)][: len(ENGINES)]
    for col, e in zip(cols, ENGINES):
        with col.container(border=True):
            st.subheader(e)
            d = led(e)
            if e in SEEDED or d is None:
                row = summ[summ.engine.astype(str).str.startswith(e)] if len(summ) and "engine" in summ else pd.DataFrame()
                if row.empty:
                    st.caption("no data yet")
                else:
                    r = row.iloc[0]
                    mean = r.get(f"{kind}_closed_pnl", np.nan)
                    st.metric(f"Mean P&L over seeds ({kind})", money(mean) if pd.notna(mean) else "-")
                    st.caption(f"{r.get(f'{kind}_trades', 0):.1f} trades on average. {r.get('note', '') if kind == 'ungated' else ''}")
                    st.caption("Simulated signals - a distribution, not a record of real trades.")
                continue
            s = _stats(d)
            total = s["closed_pnl"] + s["open_pnl"]
            st.metric("Total P&L (₹, 1 lot, net of costs)" if e in NET else "Total P&L (₹, 1 lot)", money(total),
                      delta=f"{money(s['open_pnl'])} open" if s["open"] else None, delta_color="off")
            a, b, w = st.columns(3)
            a.metric("Trades", s["trades"])
            b.metric("Open", s["open"])
            w.metric("Win rate", "-" if np.isnan(s["win"]) else f"{s['win']:.0%}")
            st.caption(f"Closed {money(s['closed_pnl'])} · open (marked to last bar) {money(s['open_pnl'])}")

    # ---- equity curves: every engine, even one with no trades yet (flat at 0)
    series = {e: curve(led(e)) for e in [e for e in ENGINES if e not in SEEDED]}
    for sname in SEEDED:
        rep = sheets.get(f"{sname} {kind} curve")
        if rep is not None and len(rep):
            rep = rep[rep["ts"].astype(str).str[:10] == day] if day != "All days" else rep
            if len(rep):
                series[f"{sname} (mean of seeds)"] = pd.Series(rep["mean"].to_numpy(), index=pd.to_datetime(rep["ts"]))
    idx = sorted(set().union(*[s_.index for s_ in series.values() if s_ is not None]))
    if idx:
        st.subheader("Cumulative P&L by entry time - all engines")
        st.line_chart(pd.DataFrame({k: (v.reindex(idx).ffill().fillna(0.0) if v is not None else 0.0) for k, v in series.items()}, index=idx))
        if any(v is None for v in series.values()):
            st.caption("An engine drawn flat at 0 has not entered any trade " + ("(the gate rejected its signals). " if gated else "yet. ")
                       + "Decoded replica and Two-layer model are simulated, so they appear as the mean over their seeds.")

    # ---- trades from every engine in one table
    st.subheader("Trades")
    only_take = st.checkbox("Entered trades only", value=True)
    parts = []
    for e in [e for e in ENGINES if e not in SEEDED]:
        d = led(e)
        if d is not None and not d.empty:
            parts.append(d[[c for c in COLS if c in d]].assign(engine=e))
    if not parts:
        st.caption("no signals yet")
    else:
        d = pd.concat(parts)
        d = d[d.verdict == "TAKE"] if only_take and "verdict" in d else d
        picked = st.multiselect("Engines", sorted(d.engine.unique()), default=sorted(d.engine.unique()), label_visibility="collapsed")
        d = d[d.engine.isin(picked)].sort_values(["date", "time"], ascending=False).reset_index(drop=True)
        st.dataframe(d[["engine"] + [c for c in COLS if c in d]].style.apply(
            lambda r: ["background-color: #fff4d6" if str(r.get("exit_reason")) == "OPEN" else "" for _ in r], axis=1),
            hide_index=True, width="stretch")
    st.caption("Option prices are Dhan's real 1-min option bars (a signal with no real price is skipped); OPEN = SL/targets not reached yet. "
               "Own scanner engines and Broker signals: no slippage or brokerage; gated = the eight-check gate, ungated = every signal. "
               "AlphaEdge fixed engines: AlphaEdge's own cards and levels, NET of slippage and costs; gated = the fixes (NIFTY only, 5-minute "
               "limit at the card's price; NOFILL = never reached it, LATE = card seen more than 5 min after its time), ungated = every card "
               "bought at market. Momentum + range levels: our own NIFTY rule, NET of slippage and costs; gated = trend side, a 5-min "
               "index move of 0.25% with the trade, the Rs 160 option above its VWAP, entries until 14:00, stop/target 8x/6x the option's "
               "1-min range; ungated = the same without the VWAP check, entries until 15:00. Refreshes every 10 s.")


st.title("Live engine performance")
body()
