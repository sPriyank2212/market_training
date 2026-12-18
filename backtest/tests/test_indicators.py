"""indicators.py: Wilder RSI/ATR, MACD, session VWAP, causal higher-timeframe bars, and the v6 rule filter."""
import numpy as np
import pandas as pd

import engines as E
import indicators as I
from candles import IST


def bars(days=("2026-11-16", "2026-11-17", "2026-11-18"), seed=1):
    rng = np.random.default_rng(seed)
    parts, px = [], 25000.0
    for d in days:
        ts = pd.date_range(f"{d} 09:15", periods=75, freq="5min", tz=IST)
        c = px + np.cumsum(rng.normal(0, 8, 75))
        o = np.r_[px, c[:-1]]
        parts.append(pd.DataFrame({"ts": ts, "open": o, "high": np.maximum(o, c) + rng.uniform(0, 4, 75), "low": np.minimum(o, c) - rng.uniform(0, 4, 75),
                                   "close": c, "volume": rng.integers(1_000_000, 9_000_000, 75).astype(float)}))
        px = c[-1] + 20
    return pd.concat(parts, ignore_index=True)


def test_rsi_matches_independent_wilder_loop_after_warmup():
    x = bars().close.to_numpy()
    n, dl = 14, np.diff(x)
    g, l = np.clip(dl, 0, None), np.clip(-dl, 0, None)
    ag, al, ref = g[:n].mean(), l[:n].mean(), [np.nan] * n + [None]
    ref[n] = 100 - 100 / (1 + ag / al)
    for i in range(n, len(dl)):
        ag, al = (ag * (n - 1) + g[i]) / n, (al * (n - 1) + l[i]) / n
        ref.append(100 - 100 / (1 + ag / al))
    mine = I.rsi(pd.Series(x)).to_numpy()
    assert np.nanmax(np.abs(mine[120:] - np.array(ref, dtype=float)[120:])) < 0.05
    assert np.isnan(mine[:13]).all()                              # warm-up stays NaN (never a fake 100)


def test_vwap_is_cumulative_and_resets_each_day():
    d = bars(("2026-11-17", "2026-11-18"))
    v = I.vwap_by_day(d)
    tp = (d.high + d.low + d.close) / 3
    first = d.iloc[:75]
    assert abs(v.iloc[74] - (tp[:75] * first.volume).sum() / first.volume.sum()) < 1e-6
    assert abs(v.iloc[75] - tp.iloc[75]) < 1e-9                    # new day starts from its own first bar


def test_features_are_causal_prefix_stable():
    d = bars()
    full = I.features(d)
    for cut in (10, 33, 47, 101):
        c = I.features(d.iloc[:-cut])
        a, b = full.iloc[:len(c)].drop(columns=["ts", "ts_close"]), c.drop(columns=["ts", "ts_close"])
        assert np.allclose(a.fillna(-999).to_numpy(), b.fillna(-999).to_numpy())


def test_resample_uses_nominal_close_and_stays_inside_the_day():
    d = bars(("2026-11-18",))
    r15, r30 = I.resample(d, 15), I.resample(d, 30)
    assert len(r15) == 25 and len(r30) == 13
    assert r15.ts_close.iloc[0].strftime("%H:%M") == "09:30" and r30.ts_close.iloc[-1].strftime("%H:%M") == "15:30"   # last 30-min bin ends at the close
    assert abs(r15.volume.sum() - d.volume.sum()) < 1e-6 and r15.high.iloc[0] == d.high.iloc[:3].max()


def row(**kw):
    base = dict(close=100.0, vwap=99.0, macd15=1.0, macd30=1.0, rsi15=60.0, rsi30=60.0, mom15=1.0, mom30=1.0, atr5=10.0, m5=20.0)
    return {**base, **kw}


def test_rules_are_side_aware_and_nan_fails():
    r = E.V6["gate"]["v6"]
    assert I.passes(row(), +1, r)
    assert not I.passes(row(), -1, r)                              # long-looking bar can't pass a short signal
    assert I.passes(row(close=98.0, macd15=-1.0, rsi15=40.0, m5=-20.0), -1, r)
    assert not I.passes(row(rsi15=80.0), +1, r)                    # stretched (RSI > 75) is vetoed
    assert not I.passes(row(m5=5.0), +1, r)                        # burst below 0.65 x ATR
    assert not I.passes(row(vwap=float("nan")), +1, r)             # NaN fails
    assert I.passes(row(vwap=float("nan")), +1, {})                # no rules -> everything passes


def test_v6_variant_is_registered_and_does_not_touch_base():
    assert E.VARIANTS["Own scanner v6"] is E.V6 and E.V6["gate"]["gap_min"] == 0.20 and E.V6["exits"]["t2_pct"] == 0.35
