"""Live runner pieces: open-trade handling, forming-bar cut-off, AlphaEdge signal loading, replica cut-off, session phases."""
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent))
import live_engines as L
from candles import IST
from dhan_client import load_config
from engines import replica_signals

CFG = load_config("v4")


def prem_bars(closes, start="2026-12-16 10:00"):
    t0 = pd.Timestamp(start, tz=IST)
    return pd.DataFrame({"ts_close": [t0 + pd.Timedelta(minutes=5 * (i + 1)) for i in range(len(closes))],
                         "p_high": closes, "p_low": closes, "p_close": closes})


def test_unfinished_trade_is_open_not_eod():
    res = L._open_aware_exit(100.0, prem_bars([101, 102, 101]), 65, CFG)       # nothing hit, day not over
    assert res.exit_reason == "OPEN"
    assert res.exit_ts == pd.Timestamp("2026-12-16 15:15", tz=IST)              # stays pending until flatten time
    assert res.pnl == 65 * 1                                                      # marked to the last bar's close


def test_trade_that_runs_to_flatten_time_is_a_genuine_eod():
    n = 63                                                                        # 10:05 .. 15:15
    res = L._open_aware_exit(100.0, prem_bars([100.5] * n), 65, CFG)
    assert res.exit_reason == "EOD"


def test_stop_loss_is_untouched():
    res = L._open_aware_exit(100.0, prem_bars([80, 80]), 65, CFG)
    assert res.exit_reason == "SL"


def test_forming_bar_is_dropped():
    ts = [pd.Timestamp(f"2026-12-16 {h}", tz=IST) for h in ("12:40", "12:45", "12:50")]
    df = pd.DataFrame({"ts": ts, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 0})
    now = pd.Timestamp("2026-12-16 12:52", tz=IST)                                # 12:50 bar ends at 12:55
    assert list(L.completed_bars(df, now, 5)["ts"].dt.strftime("%H:%M")) == ["12:40", "12:45"]
    assert len(L.completed_bars(df, pd.Timestamp("2026-12-16 12:55", tz=IST), 5)) == 3   # complete exactly at its end


def test_load_broker_signals(tmp_path):
    p = tmp_path / "s.xlsx"
    pd.DataFrame({
        "Index": ["NIFTY", "SENSEX", "NIFTY", "LAURUSLABS", "NIFTY", "NIFTY"],
        "Trade": ["25750 PE", "83,900 CE".replace(",", ""), "25850 CE", "2840 CE", "25700 PE", "25750 PE"],
        "Date": ["2026-12-16"] * 4 + [None, "2026-12-16"],
        "Time": ["10:55", "11:40", "11:30", "10:26", "10:00", "10:55"],
        "Status": ["Target 1 Hit", "Active", "Not Triggered", "SL Hit", "Active", "Target 1 Hit"],
    }).to_excel(p, index=False)
    out = L.load_broker_signals(p)
    assert out.to_dict("records") == [
        {"date": "2026-12-16", "time": "10:55", "index": "NIFTY", "side": "PE"},      # duplicate row collapsed
        {"date": "2026-12-16", "time": "11:40", "index": "SENSEX", "side": "CE"},     # live (Active) cards are kept
    ]                                                                                  # Not Triggered / other index / no date dropped
    assert L.load_broker_signals(tmp_path / "missing.xlsx").empty


def test_replica_never_signals_after_now():
    idx = pd.date_range("2026-12-16 09:15", "2026-12-16 12:45", freq="5min")
    c = pd.DataFrame({"ts": idx.strftime("%Y-%m-%d %H:%M"), "open": 100.0, "high": 101.0, "low": 99.0,
                      "close": [100 + i * 0.1 for i in range(len(idx))], "volume": 0})
    real = pd.DataFrame({"date": ["2026-12-15"] * 6 + ["2026-12-16"] * 4, "index": ["NIFTY"] * 10,
                         "time": ["09:20", "10:00", "11:30", "13:40", "14:30", "15:00", "09:30", "10:10", "10:40", "11:10"],
                         "side": ["CE"] * 10})
    until = pd.Timestamp("2026-12-16 12:50", tz=IST)
    for seed in range(20):
        s = replica_signals(seed, ["2026-12-16"], {"NIFTY": c, "SENSEX": c}, real, until)
        assert len(s) and (s.time <= "12:50").all(), s.time.max()


def test_phases():
    mk = lambda d, h, m: datetime(2026, 12, d, h, m)          # 16 Dec = Wed, 19 Dec = Sat
    assert L.phase(mk(16, 9, 14)) == "closed" and L.phase(mk(16, 9, 15)) == "session"
    assert L.phase(mk(16, 15, 34)) == "session" and L.phase(mk(16, 15, 35)) == "after_close"
    assert L.phase(mk(19, 11, 0)) == "closed"
