"""Own scanner v5: the opening-gap rule (no trades on days that open near yesterday's close) and the v5 overrides."""
import copy
from datetime import date

import numpy as np
import pandas as pd

import backtest as B
import engines as E
from candles import IST
from dhan_client import load_config

CFG0 = load_config()
PREV, DAY = date(2026, 10, 9), date(2026, 10, 12)          # Fri -> Mon (the weekend is skipped by the look-back)


class Store:
    """NIFTY: Friday closes at 22500; Monday opens `gap` points away, then a +30 burst on the 11:45 bar. SENSEX: no session."""
    def __init__(self, gap, with_prev=True):
        self.gap, self.with_prev = gap, with_prev

    def get_day(self, sym, d):
        empty = pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
        if sym != "NIFTY" or (d == PREV and not self.with_prev) or d not in (PREV, DAY):
            return empty
        ts = pd.date_range(f"{d} 09:15", periods=75, freq="5min", tz=IST)
        if d == PREV:
            close = np.full(75, 22500.0)
        else:
            close = np.full(75, 22500.0 + self.gap)
            close[30:] += 50.0
            close[:30] += np.linspace(0, 20, 30)
        return pd.DataFrame({"ts": ts, "open": close - 1 if d == DAY else close, "high": close + 4, "low": close - 4, "close": close, "volume": 1})


def cfg(gap_min=0.0):
    c = copy.deepcopy(CFG0)
    c["run"]["scanner"] = "own"
    c["gate"]["th_trig"]["NIFTY"] = 20
    c["gate"]["gap_min"] = gap_min
    c["synth"]["expiry_dates"] = {"NIFTY": [date(2026, 10, 13)], "SENSEX": [date(2026, 10, 15)]}
    return c


def test_gap_is_measured_from_previous_close_to_first_open():
    g = B.opening_gap_pct(cfg(), Store(gap=45), "NIFTY", DAY)      # open = 22545 - 1 = 22544 vs 22500
    assert abs(g - 44 / 22500 * 100) < 1e-9


def test_no_previous_day_is_nan():
    assert np.isnan(B.opening_gap_pct(cfg(), Store(gap=45, with_prev=False), "NIFTY", DAY))


def test_small_gap_day_has_no_candidates_big_gap_day_does():
    small = B.run_day(cfg(0.20), Store(gap=2), DAY, False)         # ~0.01% gap -> skipped entirely
    big = B.run_day(cfg(0.20), Store(gap=100), DAY, False)         # ~0.44% gap -> traded
    assert small == [] and len(big) >= 1


def test_rule_off_by_default_and_missing_previous_day_blocks_when_on():
    assert len(B.run_day(cfg(0.0), Store(gap=2), DAY, False)) >= 1
    assert B.run_day(cfg(0.20), Store(gap=100, with_prev=False), DAY, False) == []


def test_v5_overrides_do_not_leak_into_the_base_config():
    assert E.V5 == {"gate": {"gap_min": 0.20}, "exits": {"t2_pct": 0.35}}
    base = cfg()
    v5 = {**base, **{k: {**base[k], **v} for k, v in E.V5.items()}}
    assert v5["gate"]["gap_min"] == 0.20 and v5["exits"]["t2_pct"] == 0.35
    assert base["gate"]["gap_min"] == 0.0 and base["exits"]["t2_pct"] == CFG0["exits"]["t2_pct"]


def test_v5_tuned_variant_overrides_only_exits_and_cap():
    import engines as E
    from dhan_client import load_config
    cfg = load_config("v4"); v = E.VARIANTS["Own scanner v5 tuned"]
    merged = {**cfg, **{k: {**cfg[k], **x} for k, x in v.items()}}
    assert merged["gate"]["gap_min"] == 0.20 and merged["gate"]["th_trig"] == cfg["gate"]["th_trig"]     # entries identical to v5
    assert (merged["exits"]["t1_pct"], merged["exits"]["t1_fraction"], merged["exits"]["flatten_time"]) == (0.10, 0.25, "15:00")
    assert merged["risk"]["max_trades_per_day"] == 4 and merged["risk"]["lot_size"] == cfg["risk"]["lot_size"]
    assert merged["exits"]["sl_pct"] == cfg["exits"]["sl_pct"]
