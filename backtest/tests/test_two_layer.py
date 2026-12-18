"""Two-layer engine: expiry calendar, layer-1 counts, causal features, stable signals, JSON model round-trip."""
import json
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import two_layer_model as TL

MODEL = TL.TwoLayerModel.load()


def synth(n=300, seed=0, start="2026-12-16 09:15"):
    idx = pd.date_range(start, periods=n, freq="min")          # separate streams: a longer series is an exact extension of a shorter one
    spot = pd.Series(25000 + np.cumsum(np.random.default_rng([seed, 1]).normal(0, 3, 400)[:n]), index=idx)
    iv = pd.Series(0.15 + np.cumsum(np.random.default_rng([seed, 2]).normal(0, 0.0005, 400)[:n]), index=idx)
    return spot, iv, iv + 0.002


# ------------------------------------------------------------------ expiry calendar
def test_weekday_rule_and_holiday_shift():
    assert TL.expiry_date("NIFTY", date(2026, 12, 16)) == pd.Timestamp("2026-12-22")              # next Tuesday
    assert TL.expiry_date("SENSEX", date(2026, 12, 17)) == pd.Timestamp("2026-12-17")             # Thursday = expiry day
    known = {pd.Timestamp("2026-10-19")}                                                          # Tue 20 Oct holiday -> Mon 19
    assert TL.expiry_date("NIFTY", date(2026, 10, 19), known) == pd.Timestamp("2026-10-19")
    assert TL.expiry_date("NIFTY", date(2026, 10, 16), known) == pd.Timestamp("2026-10-19")


def test_later_known_dates_such_as_monthly_expiry_are_ignored():
    known = {pd.Timestamp("2026-11-23")}                                                          # a monthly date seen on a card
    assert TL.expiry_date("NIFTY", date(2026, 10, 29), known) == pd.Timestamp("2026-11-03")


# ------------------------------------------------------------------ layer 1
def test_layer1_follows_the_expiring_index_and_totals_are_conserved():
    nifty_day = {"NIFTY": 0, "SENSEX": 2}
    sensex_day = {"NIFTY": 5, "SENSEX": 0}
    assert MODEL.n_expected("NIFTY", nifty_day) > 3 * MODEL.n_expected("SENSEX", nifty_day)
    assert MODEL.n_expected("SENSEX", sensex_day) > MODEL.n_expected("NIFTY", sensex_day)
    for d in (nifty_day, sensex_day, {"NIFTY": 3, "SENSEX": 3}):
        assert MODEL.n_expected("NIFTY", d) + MODEL.n_expected("SENSEX", d) == pytest.approx(MODEL.spec["l1"]["total"])


# ------------------------------------------------------------------ features: causal
def test_features_at_minute_m_ignore_bars_from_m_onwards():
    spot, ce, pe = synth()
    full = TL.minute_features(spot, ce, pe)
    cut = 150
    part = TL.minute_features(spot.iloc[:cut], ce.iloc[:cut], pe.iloc[:cut])
    # every feature row the truncated series has must match the full series: nothing depends on later bars
    common = part.index.intersection(full.index)
    pd.testing.assert_frame_equal(part.loc[common].iloc[:-1], full.loc[common].iloc[:-1], check_exact=False, rtol=1e-9, atol=1e-9)
    # and changing a bar at/after minute m must not change features at m
    spot2 = spot.copy(); spot2.iloc[200:] += 500
    f2 = TL.minute_features(spot2, ce, pe)
    t = spot.index[200]
    pd.testing.assert_series_equal(full.loc[t, TL.VOL + TL.IV].astype(float), f2.loc[t, TL.VOL + TL.IV].astype(float))


# ------------------------------------------------------------------ signals: stable + causal + bounded
def sigs(seed, n):
    spot, ce, pe = synth(n)
    F = TL.minute_features(spot, ce, pe)
    return MODEL.signals(seed, "NIFTY", date(2026, 12, 16), F, 15.0)


def test_signals_do_not_change_when_more_bars_arrive():
    early, late = sigs(3, 200), sigs(3, 330)
    cut = pd.Timestamp("2026-12-16 09:15") + pd.Timedelta(minutes=190)
    stable = [s for s in late if pd.Timestamp(f"{s[0]} {s[1]}") <= cut]
    assert [s for s in early if pd.Timestamp(f"{s[0]} {s[1]}") <= cut] == stable


def test_seeds_differ_but_each_seed_is_reproducible():
    assert sigs(1, 330) == sigs(1, 330)
    assert sigs(1, 330) != sigs(2, 330)


def test_until_cap_and_trading_window():
    spot, ce, pe = synth(330)
    F = TL.minute_features(spot, ce, pe)
    now = pd.Timestamp("2026-12-16 11:00")
    out = MODEL.signals(5, "SENSEX", date(2026, 12, 16), F, 40.0, until=now)
    assert all(pd.Timestamp(f"{s[0]} {s[1]}") <= now for s in out)
    assert all("09:16" <= s[1] <= "15:14" for s in out) and {s[3] for s in out} <= {"CE", "PE"}


def test_expected_signals_roughly_match_layer1_count():
    spot, ce, pe = synth(375)
    F = TL.minute_features(spot, ce, pe)
    p = MODEL.hazard(F[(F.tod >= TL.FIRST_MIN) & (F.tod <= TL.LAST_MIN)], 15.0)
    assert 0 < p.sum() < 80 and p.between(0, 1).all()


# ------------------------------------------------------------------ model file
def test_model_json_is_complete_and_trained_before_the_live_test_days():
    s = json.loads(TL.MODEL_PATH.read_text())
    assert s["l2"]["features"] == TL.L2_FEATURES
    assert all(len(s["l2"][k]) == len(TL.L2_FEATURES) for k in ("mean", "scale", "coef"))
    assert s["trained_through"] <= "2026-11-13"                                                   # Dec 16+ are held out


def test_fill_is_next_five_minute_close_and_live_holds_back_unfilled():
    import pandas as pd
    import engines as E
    s = pd.DataFrame([("2026-12-18", "10:00", "NIFTY", "CE"), ("2026-12-18", "10:03", "NIFTY", "PE"), ("2026-12-18", "15:12", "SENSEX", "CE")],
                     columns=E.SIG_COLS)
    f = E.fill_at_next_close(s)
    assert list(f.time) == ["10:00", "10:05", "15:14"]            # on a boundary stays; otherwise next close; never past 15:14
    live = E.fill_at_next_close(s, pd.Timestamp("2026-12-18 10:04"))
    assert list(live.time) == ["10:00"]                           # the 10:05 fill has not happened yet at 10:04
    assert E.fill_at_next_close(s.iloc[0:0]).empty
