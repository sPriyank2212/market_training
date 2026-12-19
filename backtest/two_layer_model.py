"""Two-layer engine model (research: research/signals/two_layer.py, l1_compare.py) as a live engine.

Layer 1 - how many signals an index fires today:   N(index) = mean total/day x P(index | expiry state of BOTH indices)
Layer 2 - which minutes: a per-minute hazard from time of day, spot volatility, ATM implied vol and the layer-1 count.
Direction - sign(EMA5 - EMA20) of 1-min spot closes at the last closed bar (trend following, as in the decoded replica).

Honest status: out-of-sample the minute hazard is NOT better than time of day alone (AUC ~0.65); layer 1 (counts) is the part that
works (leave-one-day-out count error 2.4 vs 6.4 for a per-index mean). Treat this as a better-calibrated replica, not a proven trigger.

numpy / pandas only (the live venv has no scikit-learn): the fitted coefficients live in models/two_layer_v1.json, written by
research/signals/train_two_layer.py. The SAME feature code is used for training and live, so there is no train/serve skew.
Signals are causal (minute m uses bars <= m-1) and stable (a minute's random draw depends only on seed/index/day/minute, so a signal
that has fired never changes when a later cycle adds data).
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
MODEL_PATH = HERE / "models" / "two_layer_v1.json"
CACHE = HERE / "data" / "cache" / "two_layer"
SYMS = ("NIFTY", "SENSEX")
OPT = {"NIFTY": dict(sec=13, seg="NSE_FNO", weekday=1), "SENSEX": dict(sec=51, seg="BSE_FNO", weekday=3)}   # weekly expiry: Tue / Thu
VOL = ["rv5", "rv15", "rv30", "rv60", "rv_ratio5_30", "rv_ratio15_60", "rng5", "rng15", "rng5_x", "dayrng", "absret1", "absret_x", "vol_of_vol"]
IV = ["atm_iv", "ivchg3", "ivchg15", "iv_z60", "ivrv15", "ivrv30", "iv_dayrank"]
L2_FEATURES = ["tod"] + VOL + IV + ["logN"]
FIRST_MIN, LAST_MIN = 9 * 60 + 16, 15 * 60 + 14           # minutes of the day a signal may fire


# --------------------------------------------------------------------------- expiry calendar
def expiry_date(sym: str, day: date, known: set[pd.Timestamp] | None = None) -> pd.Timestamp:
    """This index's weekly expiry on/after `day`: the weekday rule (NIFTY Tue, SENSEX Thu), or an EARLIER known date (holiday shift,
    e.g. Mon 19 Oct) taken from the AlphaEdge cards' Expiry column. Later known dates (monthly expiries) are ignored."""
    d0 = pd.Timestamp(day)
    rule = d0 + pd.Timedelta(days=(OPT[sym]["weekday"] - d0.weekday()) % 7)
    cand = [e for e in (known or ()) if d0 <= e <= rule]
    return min(cand + [rule])


def known_expiries(signals_xlsx: Path) -> dict[str, set]:
    out = {s: set() for s in SYMS}
    if signals_xlsx.exists():
        d = pd.read_excel(signals_xlsx).dropna(subset=["Index", "Expiry"])
        for s in SYMS:
            out[s] = set(pd.to_datetime(d[d["Index"].astype(str).str.upper() == s]["Expiry"], errors="coerce").dropna())
    return out


def dte_pair(day: date, known: dict[str, set]) -> dict[str, int]:
    return {s: int((expiry_date(s, day, known[s]) - pd.Timestamp(day)).days) for s in SYMS}


# --------------------------------------------------------------------------- features (shared by training and live)
def minute_features(spot: pd.Series, ce_iv: pd.Series, pe_iv: pd.Series) -> pd.DataFrame:
    """1-min spot + ATM call/put IV (fractions, NaN = no quote) -> features for each minute m, built from bars <= m-1 only."""
    spot = spot.astype(float)
    F = pd.DataFrame(index=spot.index)
    F["atm_iv"] = pd.concat([ce_iv, pe_iv], axis=1).mean(axis=1)
    a = F["atm_iv"]
    ret = np.log(spot).diff()
    for n in (3, 15):
        F[f"ivchg{n}"] = (a - a.shift(n)) * 100
    F["iv_z60"] = (a - a.rolling(60, min_periods=20).mean().shift(1)) / a.rolling(60, min_periods=20).std().shift(1)
    F["iv_dayrank"] = a.expanding(min_periods=10).apply(lambda x: (x[:-1] < x[-1]).mean(), raw=True)
    for n in (5, 15, 30, 60):
        F[f"rv{n}"] = ret.rolling(n).std() * np.sqrt(375 * 252)
    for n in (15, 30):
        F[f"ivrv{n}"] = (a - F[f"rv{n}"]) * 100
    F["rv_ratio5_30"], F["rv_ratio15_60"] = F.rv5 / F.rv30, F.rv15 / F.rv60
    for n in (5, 15):
        F[f"rng{n}"] = (spot.rolling(n).max() - spot.rolling(n).min()) / spot * 1e4
    F["rng5_x"] = F.rng5 / F.rng15.rolling(60, min_periods=15).mean().shift(1)
    F["dayrng"] = (spot.cummax() - spot.cummin()) / spot * 1e4
    F["absret1"] = ret.abs() * 1e4
    F["absret_x"] = F.absret1 / F.absret1.rolling(30, min_periods=10).mean().shift(1)
    F["vol_of_vol"] = F.rv15.rolling(30, min_periods=10).std()
    F = F.shift(1)                                                       # decision at minute m sees the last CLOSED bar (m-1)
    F["tod"] = F.index.hour * 60 + F.index.minute
    F["trend"] = (spot.ewm(span=5, adjust=False).mean() - spot.ewm(span=20, adjust=False).mean()).shift(1)   # direction input
    return F[(F.tod >= FIRST_MIN) & (F.tod <= LAST_MIN + 11)]


# --------------------------------------------------------------------------- the model
def _sigmoid(z):
    return 1.0 / (1.0 + np.exp(-z))


class TwoLayerModel:
    def __init__(self, spec: dict):
        self.spec = spec

    @classmethod
    def load(cls, path: Path = MODEL_PATH) -> "TwoLayerModel":
        return cls(json.loads(Path(path).read_text()))

    # layer 1 -----------------------------------------------------------------
    def n_expected(self, sym: str, dte: dict[str, int]) -> float:
        """Expected signals for `sym` today given both indices' days to expiry."""
        l1 = self.spec["l1"]
        dn, ds = dte["NIFTY"], dte["SENSEX"]
        x = np.array([dn == 0, ds == 0, min(dn, 7) - min(ds, 7)], dtype=float)
        pn = float(_sigmoid(x @ np.array(l1["coef"]) + l1["intercept"]))
        return l1["total"] * (pn if sym == "NIFTY" else 1.0 - pn)

    # layer 2 -----------------------------------------------------------------
    def hazard(self, F: pd.DataFrame, n_expected: float) -> pd.Series:
        """P(a signal fires in minute m) for each row of F (minute_features output)."""
        l2 = self.spec["l2"]
        X = F.reindex(columns=L2_FEATURES[:-1]).assign(logN=np.log(max(n_expected, 0.5)))
        X = X.fillna(pd.Series(l2["median"]))[L2_FEATURES]
        z = ((X.to_numpy(float) - np.array(l2["mean"])) / np.array(l2["scale"])) @ np.array(l2["coef"]) + l2["intercept"]
        return pd.Series(_sigmoid(z), index=F.index)

    # signals -----------------------------------------------------------------
    def signals(self, seed: int, sym: str, day: date, F: pd.DataFrame, n_expected: float, until: pd.Timestamp | None = None) -> list[tuple]:
        """Draw this seed's signals for one index-day. Stable: minute m fires iff u[m] < hazard(m), with u fixed by (seed, index, day)."""
        if F.empty:
            return []
        p = self.hazard(F, n_expected)
        u = np.random.default_rng([int(seed), SYMS.index(sym), int(f"{day:%Y%m%d}")]).random(24 * 60)
        out = []
        for ts, ph in p.items():
            m = ts.hour * 60 + ts.minute
            if not (FIRST_MIN <= m <= LAST_MIN):
                continue
            if until is not None and ts > until:            # `until`: naive IST "now"; a signal cannot be in the future
                continue
            if u[m] < ph:
                tr = F.at[ts, "trend"]
                out.append((f"{day:%Y-%m-%d}", f"{m // 60:02d}:{m % 60:02d}", sym, "CE" if (pd.isna(tr) or tr >= 0) else "PE"))
        return out


# --------------------------------------------------------------------------- Dhan: ATM IV + spot, 1-minute
def fetch_atm_day(client, sym: str, day: date) -> pd.DataFrame:
    """ATM call/put of the nearest weekly expiry, 1-min (rolling-option endpoint; read-only). -> index ts (naive IST),
    columns spot, ce_iv, pe_iv (IV as a fraction, NaN where Dhan has no quote). 2 API calls."""
    s = OPT[sym]
    legs = {}
    for side, key in (("CE", "ce"), ("PE", "pe")):
        body = {"exchangeSegment": s["seg"], "interval": "1", "securityId": s["sec"], "instrument": "OPTIDX", "expiryFlag": "WEEK",
                "expiryCode": 1, "strike": "ATM", "drvOptionType": "CALL" if side == "CE" else "PUT",
                "requiredData": ["open", "high", "low", "close", "iv", "volume", "strike", "oi", "spot"], "fromDate": str(day), "toDate": str(day)}
        r = client.post("/charts/rollingoption", body)
        leg = (r.get("data") or {}).get(key) or {}
        if not leg.get("timestamp"):
            legs[side] = pd.DataFrame(columns=["spot", "iv"])
            continue
        ts = pd.DatetimeIndex(pd.to_datetime(leg["timestamp"], unit="s", utc=True)).tz_convert("Asia/Kolkata").tz_localize(None)
        legs[side] = pd.DataFrame({"spot": leg.get("spot"), "iv": leg.get("iv")}, index=ts)
    ce, pe = legs["CE"], legs["PE"]
    out = pd.DataFrame({"spot": ce["spot"].combine_first(pe["spot"]),
                        "ce_iv": ce["iv"].where(ce["iv"] > 1) / 100, "pe_iv": pe["iv"].where(pe["iv"] > 1) / 100}).sort_index()
    return out[~out.index.duplicated()]


def atm_day(client, sym: str, day: date, today: date) -> pd.DataFrame:
    """Finished days are cached on disk; today is always fetched fresh (it is still forming)."""
    p = CACHE / f"{sym}_{day}.csv"
    if day < today and p.exists():
        d = pd.read_csv(p, index_col=0, parse_dates=True)
        return d
    d = fetch_atm_day(client, sym, day)
    if day < today and len(d):
        CACHE.mkdir(parents=True, exist_ok=True)
        d.to_csv(p)
    return d
