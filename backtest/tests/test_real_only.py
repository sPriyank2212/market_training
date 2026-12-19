"""Real-data-only testing: a signal with no real Dhan option price is skipped (NOREAL), never priced by the model."""
import copy
from datetime import date

import numpy as np
import pandas as pd

import backtest as B
import engines as E
import live_real
import premium as P
from candles import IST
from dhan_client import load_config

CFG0 = load_config()
DAY = date(2026, 10, 12)


class Store:
    """NIFTY: flat then a +60-point burst on the bar starting 11:45; SENSEX: no session."""
    def get_day(self, sym, d):
        if sym != "NIFTY" or d != DAY:
            return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
        ts = pd.date_range(f"{d} 09:15", periods=75, freq="5min", tz=IST)
        close = np.full(75, 22500.0); close[30:] += 60.0; close[:30] += np.linspace(0, 20, 30)
        return pd.DataFrame({"ts": ts, "open": close - 1, "high": close + 4, "low": close - 4, "close": close, "volume": 1.0})


def cfg(mode):
    c = copy.deepcopy(CFG0); c["run"]["scanner"] = "own"; c["gate"]["th_trig"]["NIFTY"] = 20; c["mode"] = mode
    c["synth"]["expiry_dates"] = {"NIFTY": [date(2026, 10, 13)], "SENSEX": [date(2026, 10, 15)]}
    return c


def test_real_mode_without_real_price_skips_and_never_models(monkeypatch):
    called = {"get_path": 0}
    monkeypatch.setattr(P, "real_path", lambda *a, **k: (_ for _ in ()).throw(P.RealPremiumUnavailable("no bars")))
    monkeypatch.setattr(P, "get_path", lambda *a, **k: called.__setitem__("get_path", called["get_path"] + 1))
    rows = pd.DataFrame(B.run_day(cfg("real"), Store(), DAY, False))
    assert len(rows) >= 1 and (rows.verdict == "SKIP").all() and (rows.skip_reason == "NOREAL").all()
    assert called["get_path"] == 0                              # the modelled fallback is never reached


def test_real_mode_uses_real_path_when_available(monkeypatch):
    seen = {}
    def fake_real(feat, i, side, index, c):
        seen["n"] = seen.get("n", 0) + 1
        return P.synth_path(feat, i, side, index, c)             # any valid path: here we only check the dispatch
    monkeypatch.setattr(P, "real_path", fake_real)
    rows = pd.DataFrame(B.run_day(cfg("real"), Store(), DAY, False))
    assert seen["n"] >= 1 and (rows.skip_reason != "NOREAL").all()


def test_engines_force_real_prices(monkeypatch):
    class S:
        cfg = {"mode": "synth", "run": {}}
    monkeypatch.delenv("ALLOW_MODELLED_PREMIUMS", raising=False)
    try:
        E.run_engine("Broker signals", S(), DAY, DAY, {}, pd.DataFrame(), 1)
    except Exception:
        pass                                                    # only the mode switch matters here
    assert S.cfg["mode"] == "real"


def test_live_real_today_is_never_cached_but_other_days_are(monkeypatch, tmp_path):
    from datetime import datetime
    calls = []
    monkeypatch.setattr(live_real, "_installed", False)
    monkeypatch.setattr(P, "_fetch_opt_leg", lambda cfg, index, day, side, k: calls.append(("cache", day)) or pd.DataFrame())
    monkeypatch.setattr(live_real, "fetch_leg_today", lambda cfg, index, day, side, k: calls.append(("fresh", day)) or pd.DataFrame())
    old_ks = P._OPT_KS
    try:
        live_real.install()
        today = datetime.now(live_real.TZ).date()
        P._fetch_opt_leg({}, "NIFTY", today, 1, 0)
        P._fetch_opt_leg({}, "NIFTY", date(2026, 10, 12), 1, 0)
        assert calls == [("fresh", today), ("cache", date(2026, 10, 12))]
        assert list(P._OPT_KS) == list(range(-5, 6))
    finally:
        P._OPT_KS = old_ks


def test_sized_units_equal_risk():
    import backtest as B
    cfg = {"risk": {"lot_size": {"NIFTY": 65}}, "exits": {"sl_pct": 0.15}}
    assert B.sized_units(cfg, "NIFTY", 160.0) == 65                       # default: one lot
    cfg["risk"]["risk_rupees"] = 3000                                     # 0.15 x 160 x 65 = 1560 per lot -> 2 lots
    assert B.sized_units(cfg, "NIFTY", 160.0) == 130
    assert B.sized_units(cfg, "NIFTY", 400.0) == 65                       # dearer option -> fewer lots, never below 1
    cfg["risk"]["max_lots"] = 2
    assert B.sized_units(cfg, "NIFTY", 20.0) == 130                       # capped


def _bars(rows):
    import pandas as pd
    ts = pd.date_range("2026-12-18 10:05", periods=len(rows), freq="5min", tz="Asia/Kolkata")
    return pd.DataFrame({"ts_close": ts, "p_high": [r[0] for r in rows], "p_low": [r[1] for r in rows], "p_close": [r[2] for r in rows]})


def test_breakeven_guard_saves_near_miss_and_is_off_by_default():
    from exits import simulate_exit
    base = {"sl_pct": 0.15, "t1_pct": 0.10, "t1_fraction": 0.25, "t2_pct": 0.35, "flatten_time": "15:00", "intrabar_tiebreak": "sl_first"}
    # price rises to +8% (not T1), then falls through the stop
    bars = _bars([(108, 99, 105), (106, 80, 82)])
    assert simulate_exit(100.0, bars, 100, {"exits": base}).exit_reason == "SL"
    r = simulate_exit(100.0, bars, 100, {"exits": {**base, "be_trigger": 0.06}})
    assert r.exit_reason == "BE" and abs(r.pnl) < 1e-9                    # stopped at cost instead of -15%
    r2 = simulate_exit(100.0, _bars([(108, 99, 105), (112, 101, 110)]), 100, {"exits": {**base, "be_trigger": 0.06}})
    assert r2.exit_reason in ("T1", "T2", "EOD") and r2.pnl > 0           # still reaches T1
