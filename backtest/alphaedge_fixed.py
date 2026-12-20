"""AlphaEdge fixed: AlphaEdge's own cards (strike, entry, SL, T1, T2 from signals/signals.xlsx) with the two fixes found in
research/strategy/alphaedge_fix.py, priced on REAL Dhan 1-minute option bars (nearest weekly expiry; no real price -> NOREAL).

  NIFTY only     SENSEX cards lost on 11 of 13 days, even by AlphaEdge's own recorded P&L
  limit entry    a buy limit at the card's entry price for 5 minutes: if the market (+slippage) is already at or below it, buy at the
                 market; otherwise wait for a traded 1-min low at the card's price (only the stop is checked in the fill bar); no fill -> NOFILL
Exits use the card's own levels. 'card' (engine "AlphaEdge fixed"): all out at T1 or SL. 'half' ("AlphaEdge fixed + half-exits"): half at
T1, the rest runs to T2 with its stop moved to the entry price. SL first if one bar spans both; flat at 15:15.

P&L is NET: slippage on market fills (0.3% NIFTY / 0.6% SENSEX a side; limit fills at their price) and costs (brokerage Rs 20/order + GST,
STT 0.1% on sells, exchange 0.035%, stamp 0.003% on buys). The 'ungated' ledger is every card, both indices, bought at market with the
same exits - AlphaEdge as it is - so the dashboard can show raw vs fixed side by side.
A card's status in the workbook is never used (it is AlphaEdge's later record, not known when the card appears).

Live, the engine can only act once it has SEEN a card (live_signals polls every 30 s, the engines cycle every 60 s): the first time a card
is seen is kept in live/alphaedge_seen.csv, entry is judged at max(card minute, seen minute), and a card seen more than 5 minutes after
its time is skipped (LATE - e.g. the Mac was asleep). On the research days the fixed version held up with a 1-3 minute delay
(+35k / +30k / +31k against +34k on time), raw at-market did not (+2k on time, -4k at 1 minute, -14k at 3).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

import premium as P

TZ = ZoneInfo("Asia/Kolkata")
HERE = Path(__file__).resolve().parent
SIGNALS_XLSX = HERE.parent / "signals" / "signals.xlsx"
SEEN_CSV = HERE / "live" / "alphaedge_seen.csv"
OPEN_MIN = 9 * 60 + 15                       # bar m covers minute OPEN_MIN + m (09:15 .. 15:29)
N_BARS = 375
FLAT = 15 * 60 + 15 - OPEN_MIN               # 15:15
LIMIT_BARS = 5
SLIP = {"NIFTY": 0.003, "SENSEX": 0.006}
STEP = {"NIFTY": 50, "SENSEX": 100}
FULL_KS = range(-10, 11)                     # Dhan's rolling option data: ATM-10 .. ATM+10
COST = dict(brokerage=20.0, gst=0.18, stt_sell=0.001, exch=0.00035, stamp_buy=0.00003, sebi=1e-6)
ENGINES = {"AlphaEdge fixed": "card", "AlphaEdge fixed + half-exits": "half"}
_PAST: dict = {}                             # finished days never change: their legs are kept for the life of the process


def fees(buy_px: float, sell_px: float, units: int, orders: int = 2) -> float:
    tb, ts = buy_px * units, sell_px * units
    brok = orders * COST["brokerage"]
    exch, sebi = COST["exch"] * (tb + ts), COST["sebi"] * (tb + ts)
    return brok + exch + sebi + COST["gst"] * (brok + exch + sebi) + COST["stt_sell"] * ts + COST["stamp_buy"] * tb


def hhmm(m: int) -> str:
    t = OPEN_MIN + int(m)
    return f"{t // 60:02d}:{t % 60:02d}"


def _today() -> date:
    return datetime.now(TZ).date()


def card_key(day: date, time: str, sym: str, strike: float, opt: str) -> str:
    return f"{day:%Y-%m-%d} {time} {sym} {strike:.0f} {opt}"


# --------------------------------------------------------------------------- cards
def load_cards(path: Path = SIGNALS_XLSX) -> pd.DataFrame:
    """Cards with everything needed to trade them: day, time, m, sym, opt, strike, entry, sl, t1, t2, units, expiry. Rows with an OCR
    note, or missing date/time/strike/entry/SL/T1, are left out (as in the research)."""
    cols = ["day", "time", "m", "sym", "opt", "strike", "entry", "sl", "t1", "t2", "units", "expiry"]
    if not path.exists():
        return pd.DataFrame(columns=cols)
    d = pd.read_excel(path)
    if "Notes" in d:
        d = d[d["Notes"].isna()]
    d = d.dropna(subset=["Index", "Trade", "Date", "Time", "Entry Premium", "Premium SL", "Target 1"]).copy()
    if d.empty:
        return pd.DataFrame(columns=cols)
    parts = d["Trade"].astype(str).str.split()
    col = lambda name: pd.to_numeric(d[name], errors="coerce") if name in d else pd.Series(np.nan, index=d.index)  # noqa: E731
    out = pd.DataFrame({
        "day": pd.to_datetime(d["Date"].astype(str).str[:10], errors="coerce").dt.date,
        "time": d["Time"].astype(str).str[:5],
        "sym": d["Index"].astype(str).str.upper(),
        "strike": pd.to_numeric(parts.str[0], errors="coerce"),
        "opt": parts.str[1].astype(str).str.upper(),
        "entry": col("Entry Premium"), "sl": col("Premium SL"), "t1": col("Target 1"), "t2": col("Target 2"), "units": col("Lot"),
        "expiry": (pd.to_datetime(d["Expiry"].astype(str).str[:10], errors="coerce").dt.date if "Expiry" in d
                   else pd.Series(None, index=d.index, dtype=object)),
    })
    ok = out.time.str.fullmatch(r"\d{2}:\d{2}")
    out = out[ok & out.sym.isin(["NIFTY", "SENSEX"]) & out.opt.isin(["CE", "PE"]) & out.day.notna() & out.strike.notna()]
    out = out[out.entry > out.sl]
    m = out.time.str[:2].astype(int) * 60 + out.time.str[3:5].astype(int) - OPEN_MIN
    out = out.assign(m=m)[(m >= 0) & (m < FLAT - 1)]
    out["t2"] = np.where(out.t2 > out.t1, out.t2, out.t1 * 1.5)
    return out[cols].drop_duplicates(["day", "time", "sym", "strike", "opt"]).sort_values(["day", "m"]).reset_index(drop=True)


def nearest_expiry_ok(card_expiry: date | None, day: date, sym: str, cfg: dict) -> bool:
    """The cache / Dhan rolling data hold the NEAREST weekly expiry. The card qualifies if its expiry lies between its day and the next
    rule weekday (a holiday only ever moves an expiry earlier)."""
    if card_expiry is None or pd.isna(card_expiry):
        return False
    wd = cfg["synth"]["expiry_weekday"][sym]
    rule = day + timedelta(days=(wd - day.weekday()) % 7)
    return day <= card_expiry <= rule


# --------------------------------------------------------------------------- real option bars
def _legs(cfg: dict, sym: str, day: date, side: int, ks) -> list[pd.DataFrame]:
    parts = []
    for k in ks:
        try:
            df = P._fetch_opt_leg(cfg, sym, day, side, k)
        except Exception as e:                                       # a leg the API rejects is simply absent (as in premium.py)
            if "TokenExpired" in type(e).__name__:
                raise
            continue
        if len(df):
            parts.append(df)
    return parts


def _frame(parts: list[pd.DataFrame]) -> pd.DataFrame:
    a = pd.concat(parts, ignore_index=True)
    a["ts"] = pd.to_datetime(a["ts"]).dt.tz_localize(P.IST)
    return a.dropna(subset=["strike", "close"])


def _extra_ks(bars: pd.DataFrame, strikes, step: int) -> set[int]:
    """Rolling legs (ATM+k) that `strikes` sat in at some point so far, from the index's range that day (the legs' spot column), +-1 for
    rounding at the edges, within what Dhan offers."""
    spot = pd.to_numeric(bars["spot"], errors="coerce").dropna() if "spot" in bars else pd.Series(dtype=float)
    if spot.empty:
        return set()
    lo, hi = float(spot.min()), float(spot.max())
    ks: set[int] = set()
    for K in strikes:
        ks |= set(range(int(np.floor((K - hi) / step)) - 1, int(np.ceil((K - lo) / step)) + 2))
    return ks & set(FULL_KS)


def day_bars(cfg: dict, sym: str, day: date, side: int, strikes=()) -> pd.DataFrame | None:
    """Every rolling leg for the day (side 1 = CE, -1 = PE), or None. A finished day: all 21 legs (ATM+-10) from the cache. Today: the legs
    this cycle already pulled for the other engines (premium._day_option_bars; ATM+-5 in the live run) plus any further leg one of
    `strikes` moved into as the index moved (fetched fresh, kept for this cycle only)."""
    if day < _today():
        key = (sym, day, side)
        if key not in _PAST:
            parts = _legs(cfg, sym, day, side, FULL_KS)
            if not parts:
                return None
            _PAST[key] = _frame(parts)
        return _PAST[key]
    cache = cfg.setdefault("_ae_bars", {})
    key = (sym, day, side, tuple(sorted(strikes)))
    if key in cache:
        return cache[key]
    try:
        bars = P._day_option_bars(cfg, sym, day, side)
    except P.RealPremiumUnavailable:
        cache[key] = None
        return None
    legs = cfg.setdefault("_ae_legs", {})
    parts = []
    for k in sorted(_extra_ks(bars, strikes, STEP[sym]) - set(P._OPT_KS)):
        if (sym, day, side, k) not in legs:
            got = _legs(cfg, sym, day, side, [k])
            legs[(sym, day, side, k)] = _frame(got) if got else None
        if legs[(sym, day, side, k)] is not None:
            parts.append(legs[(sym, day, side, k)])
    cache[key] = pd.concat([bars, *parts], ignore_index=True) if parts else bars
    return cache[key]


def option_series(cfg: dict, sym: str, day: date, opt: str, strike: float, last_bar: int, strikes=()):
    """(open, high, low, close, live) arrays for bars 0..last_bar of the fixed contract. Minutes with no trade carry the last close and
    are marked live=False. None if the strike has no real bar at all."""
    cache = cfg.setdefault("_ae_ser", {})
    key = (sym, day, opt, float(strike), last_bar)
    if key in cache:
        return cache[key]
    bars = day_bars(cfg, sym, day, 1 if opt == "CE" else -1, strikes or (strike,))
    cache[key] = None if bars is None else _series(bars, strike, last_bar)
    return cache[key]


def _series(bars: pd.DataFrame, strike: float, last_bar: int):
    s = bars[bars["strike"] == strike].drop_duplicates("ts")
    if s.empty:
        return None
    ts = pd.DatetimeIndex(s["ts"])
    s = s.assign(m=(ts.hour * 60 + ts.minute - OPEN_MIN).to_numpy())
    s = s[(s.m >= 0) & (s.m <= last_bar)].set_index("m").sort_index()
    if s.empty:
        return None
    s = s.reindex(range(0, last_bar + 1))
    live = s["close"].notna().to_numpy()
    c = s["close"].ffill()
    o, h, lo = (s[x].fillna(c).to_numpy(dtype=float) for x in ("open", "high", "low"))
    return o, h, lo, c.to_numpy(dtype=float), live


# --------------------------------------------------------------------------- one card
def trade_card(card, arr, mode: str, limit: bool, last_bar: int, slip_pct: float, m_ref: int | None = None) -> dict:
    """One card -> ledger fields (entry, exit, exit_reason, pnl net/gross, verdict, skip_reason, exit_time). The decision is taken at
    the close of bar m_ref (default: the card's own minute). last_bar < FLAT means the day is in progress: a position not yet closed is
    OPEN (marked to the last bar); a limit still inside its window is WAITING."""
    o, h, l, c, live = arr
    m = int(card.m if m_ref is None else m_ref)
    units = int(card.units)
    if m > last_bar:
        return dict(verdict="SKIP", skip_reason="WAITING")
    if not live[m]:
        return dict(verdict="SKIP", skip_reason="NOREAL")             # no traded price in that minute (never a carried-forward one)
    mk = c[m] * (1 + slip_pct)
    fill_bar = None
    if not limit or mk <= card.entry:
        entry, first = mk, m + 1
    else:
        hit = [x for x in range(m + 1, min(m + 1 + LIMIT_BARS, FLAT, last_bar + 1)) if live[x] and l[x] <= card.entry]
        if not hit:
            window_done = min(m + LIMIT_BARS, FLAT - 1) <= last_bar
            return dict(verdict="SKIP", skip_reason="NOFILL" if window_done else "WAITING")
        entry, first, fill_bar = float(card.entry), hit[0] + 1, hit[0]
    legs, left, stop, t1_done = [], units, float(card.sl), False
    half = units // 2 if mode == "half" else units
    end = min(FLAT, last_bar)
    x = first
    if fill_bar is not None and l[fill_bar] <= stop:                 # stopped inside the bar that filled the limit
        legs.append((left, stop * (1 - slip_pct), "SL")); left = 0; x = fill_bar
    while left and x <= end:
        if l[x] <= stop:
            legs.append((left, min(stop, o[x]) * (1 - slip_pct), "SL" if not t1_done else "BE")); left = 0; break
        if not t1_done and h[x] >= card.t1:
            if mode == "card":
                legs.append((units, float(card.t1), "T1")); left = 0; break
            legs.append((half, float(card.t1), "T1")); left -= half; t1_done = True
            if h[x] >= card.t2:
                legs.append((left, float(card.t2), "T2")); left = 0; break
            stop = entry                                              # cost stop from the next bar
        elif t1_done and h[x] >= card.t2:
            legs.append((left, float(card.t2), "T2")); left = 0; break
        x += 1
    reason = "+".join(w for _, _, w in legs)
    if left:
        if end >= FLAT:
            legs.append((left, c[FLAT] * (1 - slip_pct), "TIME")); reason = "+".join(w for _, _, w in legs); x = FLAT
        else:                                                         # day in progress: open at the last completed bar
            legs.append((left, c[end] * (1 - slip_pct), "OPEN")); reason = "OPEN"; x = end
    avg_exit = sum(u * p for u, p, _ in legs) / units
    gross = (avg_exit - entry) * units
    return dict(entry=round(entry, 2), exit=round(avg_exit, 2), exit_reason=reason, pnl_gross=round(gross, 2),
                pnl=round(gross - fees(entry, avg_exit, units, orders=1 + len(legs)), 2), verdict="TAKE", skip_reason="",
                exit_time=hhmm(min(x, FLAT)))


# --------------------------------------------------------------------------- ledgers
def ledgers(cfg: dict, lo: date, hi: date, mode: str, until: pd.Timestamp | None = None, cards: pd.DataFrame | None = None,
            seen: dict | None = None) -> tuple[list[dict], list[dict]]:
    """(gated = fixed: NIFTY only + limit entry, ungated = every card at market) ledger rows for cards dated lo..hi.
    until: 'now' on a day in progress - only completed 1-min bars are used. seen: card key -> when the engine first saw the card; cards of
    the day in progress that aren't in it yet are added with 'now' (the caller keeps the map). A card in `seen` is judged at its seen
    minute, LATE if that is more than LIMIT_BARS after the card's time; a card not in it at its own minute (as in the research)."""
    C = load_cards() if cards is None else cards
    C = C[(C.day >= lo) & (C.day <= hi)]
    now = None
    if until is not None:
        now = until.tz_convert(TZ) if until.tzinfo else until.tz_localize(TZ)
    strikes = {k: tuple(sorted(set(v))) for k, v in C.groupby(["sym", "day", "opt"]).strike}
    gated, ungated = [], []
    for card in C.itertuples():
        if now is not None and card.day > now.date():
            continue
        live_day = now is not None and card.day == now.date()
        key = card_key(card.day, card.time, card.sym, card.strike, card.opt)
        if live_day and seen is not None and key not in seen:
            seen[key] = now
        s = seen.get(key) if seen is not None else None
        m_ref = int(card.m) if s is None else max(int(card.m), s.hour * 60 + s.minute - OPEN_MIN)
        last_bar = min(N_BARS - 1, now.hour * 60 + now.minute - OPEN_MIN - 1) if live_day else N_BARS - 1   # last COMPLETED 1-min bar
        units = int(card.units) if pd.notna(card.units) else int(cfg["risk"]["lot_size"][card.sym])
        card = card._replace(units=units)
        base = dict(date=f"{card.day:%Y-%m-%d}", time=card.time, index=card.sym, contract=f"{card.sym} {card.strike:.0f} {card.opt}",
                    side=card.opt, card_entry=card.entry, sl=card.sl, t1=card.t1, t2=card.t2, units=units,
                    seen=hhmm(m_ref) if s is not None else "")
        late = m_ref - card.m > LIMIT_BARS or m_ref >= FLAT - 1 or (s is not None and s.date() != card.day)
        if not late and m_ref > last_bar:
            continue                                                  # that minute hasn't closed yet
        arr, why = None, "LATE"
        if not late:
            if not nearest_expiry_ok(card.expiry, card.day, card.sym, cfg):
                why = "OTHER_EXPIRY"
            else:
                arr = option_series(cfg, card.sym, card.day, card.opt, card.strike, last_bar, strikes[(card.sym, card.day, card.opt)])
                why = "NOREAL" if arr is None else ""
        for out, limit in ((gated, True), (ungated, False)):
            if limit and card.sym != "NIFTY":
                out.append({**base, "verdict": "SKIP", "skip_reason": "SENSEX"})
            elif arr is None:
                out.append({**base, "verdict": "SKIP", "skip_reason": why})
            else:
                out.append({**base, **trade_card(card, arr, mode, limit, last_bar, SLIP[card.sym], m_ref)})
    return gated, ungated


def load_seen(path: Path = SEEN_CSV) -> dict:
    if not path.exists():
        return {}
    d = pd.read_csv(path, dtype=str)
    return {k: pd.Timestamp(v) for k, v in zip(d["key"], d["seen"])}


def save_seen(seen: dict, path: Path = SEEN_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    pd.DataFrame({"key": list(seen), "seen": [v.isoformat() for v in seen.values()]}).to_csv(tmp, index=False)
    tmp.replace(path)


def note_seen(until: pd.Timestamp, seen_path: Path = SEEN_CSV, cards: pd.DataFrame | None = None) -> int:
    """Record `until` as the first-seen time of today's cards not seen before. live_engines calls it on every loop, so a card is noted
    even while the engines can't run yet (before the first 5-minute candle, Dhan down). Returns how many were new."""
    now = until.tz_convert(TZ) if until.tzinfo else until.tz_localize(TZ)
    C = load_cards() if cards is None else cards
    seen = load_seen(seen_path)
    new = [card_key(c.day, c.time, c.sym, c.strike, c.opt) for c in C[C.day == now.date()].itertuples()]
    new = [k for k in new if k not in seen]
    if new:
        seen.update({k: now for k in new})
        save_seen(seen, seen_path)
    return len(new)


def run(cfg: dict, lo: date, hi: date, mode: str, until: pd.Timestamp | None = None, seen_path: Path = SEEN_CSV):
    """The two ledgers for engines.run_engine. Live (until given): first-seen times persist in seen_path across cycles and restarts."""
    if until is None:
        return ledgers(cfg, lo, hi, mode)
    seen = load_seen(seen_path)
    n = len(seen)
    out = ledgers(cfg, lo, hi, mode, until, seen=seen)
    if len(seen) != n:
        save_seen(seen, seen_path)
    return out
