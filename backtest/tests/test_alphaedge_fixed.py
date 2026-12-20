"""AlphaEdge fixed engines (alphaedge_fixed.py): limit entry at the card's price, the card's own SL/T1/T2, net P&L, live first-seen rule."""
import ast
import copy
from collections import namedtuple
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import alphaedge_fixed as AF
import premium as P
from dhan_client import load_config

CFG0 = load_config("v4")                                    # explicit: importing engines here would set BACKTEST_VERSION for modules collected later
DAY = date(2026, 10, 20)                                    # a Tuesday: NIFTY's expiry weekday
Card = namedtuple("Card", "day time m sym opt strike entry sl t1 t2 units expiry")


def card(m=10, entry=100.0, sl=90.0, t1=110.0, t2=120.0, sym="NIFTY", units=65, day=DAY, expiry=DAY, opt="CE", strike=25000.0):
    return Card(day, AF.hhmm(m), m, sym, opt, strike, entry, sl, t1, t2, units, expiry)


def bars(close, n=AF.N_BARS, live=None):
    """Flat series (o=h=l=c) at `close`; edit single bars afterwards."""
    c = np.full(n, float(close))
    return [c.copy(), c.copy(), c.copy(), c.copy(), np.ones(n, bool) if live is None else live]


def run(arr, cd, mode="card", limit=True, last_bar=AF.N_BARS - 1, slip=0.003, m_ref=None):
    return AF.trade_card(cd, tuple(arr), mode, limit, last_bar, slip, m_ref)


# --------------------------------------------------------------------------- entry
def test_limit_buys_at_market_when_market_is_at_or_below_the_card():
    a = bars(99.0); a[1][20] = 111.0                          # market 99 x 1.003 = 99.30 <= 100 -> market fill; T1 at bar 20
    r = run(a, card())
    assert r["verdict"] == "TAKE" and r["entry"] == pytest.approx(99.0 * 1.003, abs=0.01) and r["exit_reason"] == "T1"
    assert r["exit"] == 110.0 and r["exit_time"] == AF.hhmm(20)


def test_limit_waits_for_a_dip_to_the_card_price_and_fills_at_it():
    a = bars(104.0); a[2][13] = 99.5; a[1][13] = 115.0; a[1][14] = 111.0   # dip at bar 13 (also spikes over T1 in the same bar)
    r = run(a, card())
    assert r["entry"] == 100.0 and r["exit_reason"] == "T1"
    assert r["exit_time"] == AF.hhmm(14)                      # the fill bar may not book T1 (order of high/low unknown)


def test_stop_inside_the_fill_bar_is_taken():
    a = bars(104.0); a[2][12] = 89.0                          # the dip that fills also breaks the 90 stop
    r = run(a, card())
    assert r["exit_reason"] == "SL" and r["exit"] == pytest.approx(90.0 * 0.997, abs=0.01) and r["exit_time"] == AF.hhmm(12)


def test_no_fill_within_five_minutes_is_nofill():
    a = bars(104.0); a[2][16] = 99.0                          # dip only at bar 16 = m + 6
    assert run(a, card()) == dict(verdict="SKIP", skip_reason="NOFILL")


def test_limit_still_inside_its_window_is_waiting():
    a = bars(104.0)
    assert run(a, card(), last_bar=13)["skip_reason"] == "WAITING"


def test_carried_forward_price_is_never_traded():
    live = np.ones(AF.N_BARS, bool); live[10] = False         # no trade in the card's minute
    assert run(bars(99.0, live=live), card())["skip_reason"] == "NOREAL"
    live = np.ones(AF.N_BARS, bool); live[12] = False
    a = bars(104.0, live=live); a[2][12] = 99.0               # a "dip" on a bar with no trade cannot fill the limit
    assert run(a, card())["skip_reason"] == "NOFILL"


def test_ungated_buys_at_market_even_above_the_card():
    a = bars(104.0); a[1][30] = 111.0
    r = run(a, card(), limit=False)
    assert r["entry"] == pytest.approx(104.0 * 1.003, abs=0.01) and r["exit_reason"] == "T1"


# --------------------------------------------------------------------------- exits
def test_stop_first_when_a_bar_spans_stop_and_target():
    a = bars(99.0); a[1][15] = 112.0; a[2][15] = 89.0
    assert run(a, card())["exit_reason"] == "SL"


def test_gap_through_the_stop_fills_at_the_open():
    a = bars(99.0); a[0][15] = 85.0; a[2][15] = 84.0; a[3][15] = 86.0
    r = run(a, card())
    assert r["exit_reason"] == "SL" and r["exit"] == pytest.approx(85.0 * 0.997, abs=0.01)


def test_time_exit_at_15_15_close():
    a = bars(99.0); a[3][AF.FLAT] = 105.0
    r = run(a, card())
    assert r["exit_reason"] == "TIME" and r["exit"] == pytest.approx(105.0 * 0.997, abs=0.01) and r["exit_time"] == "15:15"


def after_t1(level=105.0):
    """Entry at market 99 (x1.003), T1 (110) touched in bar 20, then the option holds at `level` (above the entry)."""
    a = bars(99.0)
    for x in a[:4]:
        x[21:] = level
    a[1][20] = 111.0
    return a


def test_half_exits_t1_then_cost_stop():
    a = after_t1(); a[2][25] = 98.0; a[0][25] = 101.0
    r = run(a, card(), mode="half")
    e = 99.0 * 1.003
    assert r["exit_reason"] == "T1+BE" and r["exit_time"] == AF.hhmm(25)
    assert r["exit"] == pytest.approx((32 * 110.0 + 33 * min(e, 101.0) * 0.997) / 65, abs=0.01)


def test_half_exits_t1_then_t2():
    a = after_t1(); a[1][40] = 121.0
    r = run(a, card(), mode="half")
    assert r["exit_reason"] == "T1+T2" and r["exit"] == pytest.approx((32 * 110.0 + 33 * 120.0) / 65, abs=0.01)


def test_net_pnl_is_gross_less_costs_with_one_order_per_leg():
    a = after_t1(); a[1][40] = 121.0
    r = run(a, card(), mode="half")
    assert r["pnl"] == pytest.approx(r["pnl_gross"] - AF.fees(r["entry"], r["exit"], 65, orders=3), abs=0.02)
    r = run(a, card())
    assert r["pnl"] == pytest.approx(r["pnl_gross"] - AF.fees(r["entry"], r["exit"], 65, orders=2), abs=0.02) and r["pnl"] < r["pnl_gross"]


def test_day_in_progress_marks_an_unfinished_trade_open():
    a = bars(99.0, n=61); a[3][60] = 103.0
    r = run(a, card(), last_bar=60)
    assert r["exit_reason"] == "OPEN" and r["exit"] == pytest.approx(103.0 * 0.997, abs=0.01)


def test_decision_is_taken_at_the_seen_minute():
    a = bars(104.0); a[3][13] = 99.0                          # market reaches the card's price only at bar 13
    assert run(a, card(), m_ref=13)["entry"] == pytest.approx(99.0 * 1.003, abs=0.01)


# --------------------------------------------------------------------------- ledgers
def cards_df(rows):
    return pd.DataFrame([r._asdict() for r in rows])


@pytest.fixture
def cfg():
    return copy.deepcopy(CFG0)


def fake_series(monkeypatch, arr_by_strike):
    monkeypatch.setattr(AF, "option_series", lambda cfg, sym, day, opt, strike, last_bar, strikes=(): (
        None if strike not in arr_by_strike else tuple(x[: last_bar + 1] for x in arr_by_strike[strike])))


def test_sensex_is_skipped_by_the_fixes_but_traded_raw(cfg, monkeypatch):
    a = bars(99.0); a[1][20] = 111.0
    fake_series(monkeypatch, {25000.0: a})
    C = cards_df([card(sym="SENSEX", units=20, expiry=date(2026, 10, 22))])
    g, u = AF.ledgers(cfg, DAY, DAY, "card", cards=C)
    assert g[0]["skip_reason"] == "SENSEX" and u[0]["verdict"] == "TAKE" and u[0]["entry"] == pytest.approx(99.0 * 1.006, abs=0.01)


def test_other_expiry_and_no_real_price(cfg, monkeypatch):
    fake_series(monkeypatch, {})
    C = cards_df([card(expiry=date(2026, 10, 27)), card(m=20)])       # next week's contract; no bars at all
    g, u = AF.ledgers(cfg, DAY, DAY, "card", cards=C)
    assert [r["skip_reason"] for r in g] == ["OTHER_EXPIRY", "NOREAL"] == [r["skip_reason"] for r in u]


def test_live_day_uses_completed_bars_only_and_the_first_seen_minute(cfg, monkeypatch):
    a = bars(104.0); a[3][13:] = 99.0
    fake_series(monkeypatch, {25000.0: a})
    C = cards_df([card(m=10), card(m=10, strike=25100.0), card(m=30)])
    a2 = bars(104.0); fake_series(monkeypatch, {25000.0: a, 25100.0: a2})
    seen = {AF.card_key(DAY, AF.hhmm(10), "NIFTY", 25000.0, "CE"): pd.Timestamp(f"{DAY} {AF.hhmm(13)}:40", tz=AF.TZ),
            AF.card_key(DAY, AF.hhmm(10), "NIFTY", 25100.0, "CE"): pd.Timestamp(f"{DAY} {AF.hhmm(16)}:05", tz=AF.TZ)}
    now = pd.Timestamp(f"{DAY} {AF.hhmm(25)}:30", tz=AF.TZ)          # bars up to m=24 are complete; the m=30 card is in the future
    g, u = AF.ledgers(cfg, DAY, DAY, "card", until=now, cards=C, seen=seen)
    assert len(g) == 2                                                # m=30 not shown yet
    assert g[0]["verdict"] == "TAKE" and g[0]["seen"] == AF.hhmm(13) and g[0]["entry"] == pytest.approx(99.0 * 1.003, abs=0.01)
    assert g[0]["exit_reason"] == "OPEN"
    assert g[1]["skip_reason"] == "LATE" and u[1]["skip_reason"] == "LATE"   # first seen 6 minutes after the card


def test_live_day_records_unseen_cards(cfg, monkeypatch):
    fake_series(monkeypatch, {25000.0: bars(99.0)})
    seen = {}
    now = pd.Timestamp(f"{DAY} {AF.hhmm(40)}:10", tz=AF.TZ)
    AF.ledgers(cfg, DAY, DAY, "card", until=now, cards=cards_df([card(m=38)]), seen=seen)
    assert list(seen.values()) == [now]


def test_note_seen_persists_and_never_moves_a_first_sighting(tmp_path):
    p = tmp_path / "seen.csv"
    C = cards_df([card(m=5), card(m=7, day=date(2026, 10, 19), expiry=date(2026, 10, 20))])
    t1 = pd.Timestamp(f"{DAY} 09:21:30", tz=AF.TZ)
    assert AF.note_seen(t1, p, C) == 1                                # only today's card
    assert AF.note_seen(t1 + pd.Timedelta(minutes=3), p, C) == 0
    s = AF.load_seen(p)
    assert list(s) == [AF.card_key(DAY, AF.hhmm(5), "NIFTY", 25000.0, "CE")] and s[list(s)[0]] == t1


# --------------------------------------------------------------------------- data
def test_load_cards(tmp_path):
    p = tmp_path / "signals.xlsx"
    pd.DataFrame([
        dict(Index="NIFTY", Trade="25000 CE", Date="2026-10-20", Time="09:25", **{"Entry Premium": 100, "Premium SL": 90, "Target 1": 110,
             "Target 2": None, "Lot": 65, "Expiry": "2026-10-20", "Notes": None}),
        dict(Index="NIFTY", Trade="25000 CE", Date="2026-10-20", Time="09:25", **{"Entry Premium": 100, "Premium SL": 90, "Target 1": 110,
             "Target 2": None, "Lot": 65, "Expiry": "2026-10-20", "Notes": None}),             # duplicate
        dict(Index="SENSEX", Trade="81000 PE", Date="2026-10-20", Time="10:00", **{"Entry Premium": 300, "Premium SL": 260, "Target 1": 330,
             "Target 2": 360, "Lot": 20, "Expiry": "2026-10-22", "Notes": "ocr"}),            # note -> out
        dict(Index="NIFTY", Trade="25100 PE", Date="2026-10-20", Time="11:00", **{"Entry Premium": 90, "Premium SL": 95, "Target 1": 110,
             "Target 2": None, "Lot": 65, "Expiry": "2026-10-20", "Notes": None}),             # SL above entry -> out
        dict(Index="NIFTY", Trade="25200 CE", Date="2026-10-20", Time="15:20", **{"Entry Premium": 50, "Premium SL": 40, "Target 1": 60,
             "Target 2": None, "Lot": 65, "Expiry": "2026-10-20", "Notes": None}),             # after 15:13 -> out
    ]).to_excel(p, index=False)
    C = AF.load_cards(p)
    assert len(C) == 1 and C.iloc[0].m == 10 and C.iloc[0].t2 == pytest.approx(165.0) and C.iloc[0].expiry == DAY


def test_finished_day_reads_all_21_legs_and_today_adds_the_legs_a_strike_moved_into(cfg, monkeypatch):
    calls = []

    def leg(cfg_, index, day, side, k):                       # index climbs 25000 -> 25600 through the day; strike = ATM + 50k
        calls.append((day, k))
        ts = pd.date_range(f"{day} 09:15", periods=AF.N_BARS, freq="1min")
        spot = np.linspace(25000, 25600, AF.N_BARS)
        atm = np.round(spot / 50) * 50
        return pd.DataFrame({"ts": ts.strftime("%Y-%m-%d %H:%M:%S"), "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                             "iv": 10.0, "volume": 1.0, "oi": 1.0, "strike": atm + 50 * k, "spot": spot})

    monkeypatch.setattr(P, "_fetch_opt_leg", leg)
    monkeypatch.setattr(P, "_OPT_KS", range(-5, 6))           # as live_real.install() leaves it
    monkeypatch.setattr(AF, "_PAST", {})
    monkeypatch.setattr(AF, "_today", lambda: DAY)
    past = date(2026, 10, 19)
    AF.day_bars(cfg, "NIFTY", past, 1)
    assert sorted(k for d, k in calls if d == past) == list(range(-10, 11))
    a = AF.option_series(cfg, "NIFTY", DAY, "CE", 25000.0, AF.N_BARS - 1)     # 25000 ends the day 12 strikes below the money
    ks = sorted(k for d, k in calls if d == DAY)
    assert set(range(-10, -5)) <= set(ks) and a is not None
    live = a[4]
    k_of = np.round((25000.0 - np.round(np.linspace(25000, 25600, AF.N_BARS) / 50) * 50) / 50)
    assert live[k_of >= -10].all() and not live[k_of < -10].any()  # real bars wherever Dhan has the strike, nothing beyond ATM-10


# --------------------------------------------------------------------------- wiring
def test_registered_in_engines_live_runner_and_dashboard(monkeypatch):
    import engines as E
    import live_engines as L
    rows = [dict(date="2026-10-20", time="09:25", index="NIFTY", side="CE", pnl=500.0, verdict="TAKE", exit_reason="T1")]
    monkeypatch.setattr(AF, "run", lambda cfg, lo, hi, mode, until=None: (rows, rows + [dict(verdict="SKIP", skip_reason="NOREAL")]))

    class Store:
        cfg = copy.deepcopy(CFG0)

    res = E.run_engine("AlphaEdge fixed + half-exits", Store(), DAY, DAY, {}, pd.DataFrame(), 1)
    assert len(res) == 1 and res[0][1][:3] == (500.0, 1, 1.0) and res[0][2][1] == 1
    assert set(AF.ENGINES) <= set(L.ENGINES)
    tree = ast.parse((Path(AF.__file__).parent / "dashboard.py").read_text())
    dash = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "ENGINES")
    assert dash == L.ENGINES
    names = [f"{e} {k}"[:31] for e in L.ENGINES for k in ("gated", "ungated")]
    assert len(set(names)) == len(names)                      # Excel's 31-character sheet names stay distinct
