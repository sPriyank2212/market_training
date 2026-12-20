"""Momentum + range levels (momentum_range.py): entry rule, position limit, fill delay, exits, live cut-off, wiring."""
import ast
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import alphaedge_fixed as AF
import momentum_range as MR
from dhan_client import load_config

CFG0 = load_config("v4")
DAY = date(2026, 10, 21)
N = AF.N_BARS


def leg(close, volume=1000.0, rng=1.0):
    """(o, h, l, c, live, vwap, range) arrays for a flat option at `close` (vwap = close), editable afterwards."""
    c = np.full(N, float(close))
    return [c.copy(), c + rng / 2, c - rng / 2, c.copy(), np.ones(N, bool), c.copy() - 1.0, np.full(N, rng)]


def ramp_spot(start=25000.0, up_from=20, bps_per_min=6.0):
    """Flat index, then rising bps_per_min a minute from bar `up_from`: EMA5 > EMA20 and a 5-min move of 5 x bps_per_min."""
    s = np.full(N, start)
    for m in range(up_from, N):
        s[m] = s[m - 1] * (1 + bps_per_min / 1e4)
    return s


def test_signal_needs_trend_momentum_and_vwap():
    legs = {"CE": {25000.0: leg(160.0)}, "PE": {25000.0: leg(160.0)}}
    sig = MR.signals(ramp_spot(bps_per_min=6.0), legs, N - 1, "gated")
    assert sig and sig[0]["side"] == 1 and sig[0]["opt"] == "CE" and sig[0]["d"] >= 24      # 5 x 6 bps = 30 >= 25 once 5 bars have risen
    assert all(s["d"] <= MR.LAST_ENTRY["gated"] for s in sig)
    assert MR.signals(ramp_spot(bps_per_min=4.0), legs, N - 1, "gated") == []               # 5 x 4 = 20 bps < 25
    below = {"CE": {25000.0: leg(160.0)}, "PE": {}}
    below["CE"][25000.0][5] = np.full(N, 170.0)                                               # option below its VWAP
    assert MR.signals(ramp_spot(), below, N - 1, "gated") == []
    assert MR.signals(ramp_spot(), below, N - 1, "ungated")                                   # ungated has no VWAP check


def test_strike_nearest_rs160_with_a_real_bar():
    a, b, far = leg(150.0), leg(175.0), leg(400.0)
    a[4][:] = False                                                                           # 150 never traded: not eligible
    sig = MR.signals(ramp_spot(), {"CE": {25000.0: a, 24900.0: b, 24500.0: far}, "PE": {}}, N - 1, "ungated")
    assert {s["strike"] for s in sig} == {24900.0}
    assert MR.signals(ramp_spot(), {"CE": {24500.0: far}, "PE": {}}, N - 1, "ungated") == []  # nothing within 35% of 160


def fake_day(monkeypatch, spot, legs):
    monkeypatch.setattr(MR.AF, "day_bars", lambda cfg, sym, day, side, strikes=(): pd.DataFrame({"x": [1]}))
    monkeypatch.setattr(MR, "_spot", lambda a, b, last_bar: spot[: last_bar + 1])
    monkeypatch.setattr(MR, "_strike_arrays", lambda bars, last_bar: {k: [x[: last_bar + 1] for x in v] for k, v in legs.pop(0).items()})


def test_at_most_three_open_and_fill_one_bar_later(monkeypatch):
    ce = leg(160.0)
    ce[3][30:] = 161.0                                                     # fill price from bar 30 on
    legs_ce = {25000.0: ce}
    fake_day(monkeypatch, ramp_spot(), [legs_ce, {}])
    rows = MR.day_trades(CFG0, DAY, N - 1, "gated")
    assert len(rows) == 3                                                   # flat afterwards: nothing hits stop or target, all held to 15:15
    first = rows[0]
    assert first["exit_reason"] == "TIME"
    d0 = MR.signals(ramp_spot(), {"CE": legs_ce, "PE": {}}, N - 1, "gated")[0]["d"]
    assert first["time"] == AF.hhmm(d0 + MR.DELAY)
    assert first["entry"] == pytest.approx(ce[3][d0 + MR.DELAY] * 1.003, abs=0.01)
    assert first["sl"] == pytest.approx(first["entry"] - 8 * 1.0, abs=0.01) and first["t1"] == pytest.approx(first["entry"] + 6, abs=0.01)


def test_target_and_stop_exits_net_of_costs(monkeypatch):
    ce = leg(160.0)
    spot = ramp_spot()
    d0 = MR.signals(spot, {"CE": {25000.0: ce}, "PE": {}}, N - 1, "gated")[0]["d"]
    e = 160.0 * 1.003
    ce[1][d0 + 3] = e + 6.5                                                 # target reached 2 bars after the fill
    fake_day(monkeypatch, spot, [{25000.0: ce}, {}])
    r = MR.day_trades(CFG0, DAY, N - 1, "gated")[0]
    assert r["exit_reason"] == "T1" and r["exit"] == pytest.approx(e + 6, abs=0.01)
    assert r["pnl_gross"] == pytest.approx(6 * 65, abs=0.5) and r["pnl"] < r["pnl_gross"]
    ce2 = leg(160.0)
    ce2[2][d0 + 2] = e - 9                                                  # stop (8 x range) hit
    fake_day(monkeypatch, spot, [{25000.0: ce2}, {}])
    r = MR.day_trades(CFG0, DAY, N - 1, "gated")[0]
    assert r["exit_reason"] == "SL" and r["exit"] == pytest.approx((e - 8) * 0.997, abs=0.01)


def test_live_uses_completed_bars_and_waits_for_the_fill_bar(monkeypatch):
    ce = leg(160.0)
    spot = ramp_spot()
    d0 = MR.signals(spot, {"CE": {25000.0: ce}, "PE": {}}, N - 1, "gated")[0]["d"]
    fake_day(monkeypatch, spot, [{25000.0: ce}, {}])
    assert MR.day_trades(CFG0, DAY, d0, "gated") == []                     # signal bar done, fill bar not yet
    fake_day(monkeypatch, spot, [{25000.0: ce}, {}])
    r = MR.day_trades(CFG0, DAY, d0 + 1, "gated")
    assert len(r) == 1 and r[0]["exit_reason"] == "OPEN"


def test_ledgers_skip_future_days_and_cut_today(monkeypatch):
    seen = []
    monkeypatch.setattr(MR, "day_trades", lambda cfg, day, last_bar, kind, delay=MR.DELAY: seen.append((day, last_bar, kind)) or [])
    now = pd.Timestamp("2026-10-21 10:00:30", tz=AF.TZ)
    MR.ledgers(CFG0, date(2026, 10, 20), date(2026, 10, 23), until=now)
    assert {(d, k) for d, _, k in seen} == {(date(2026, 10, 20), "gated"), (date(2026, 10, 20), "ungated"),
                                            (date(2026, 10, 21), "gated"), (date(2026, 10, 21), "ungated")}
    assert [lb for d, lb, _ in seen if d == date(2026, 10, 21)] == [10 * 60 - AF.OPEN_MIN - 1] * 2


def test_wiring():
    import engines as E
    import live_engines as L
    assert "Momentum + range levels" in L.ENGINES and set(MR.ENGINES) <= set(L.ENGINES)
    tree = ast.parse(Path(L.__file__).with_name("dashboard.py").read_text())
    dash = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "ENGINES")
    assert dash == L.ENGINES
    names = [f"{e} {k}"[:31] for e in L.ENGINES for k in ("gated", "ungated")]
    assert len(set(names)) == len(names)
    assert "MR.run" in Path(E.__file__).read_text()
