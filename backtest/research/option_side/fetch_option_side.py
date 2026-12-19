"""Fetch (read-only) the option-side data we have not used yet, into data/cache/option_side/ (git-ignored):
  * ATM call/put of the nearest weekly expiry, 1-min: premium (close), iv, volume, oi, strike, spot   (/charts/rollingoption, 2 calls per index-day)
  * India VIX 5-min candles (/charts/intraday, IDX_I id 21), in 80-day chunks
Resumable: days already on disk are skipped. Usage:  python research/option_side/fetch_option_side.py [from] [to]"""
import os, sys, time
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE)); os.chdir(HERE)
os.environ.setdefault("BACKTEST_VERSION", "v4")
import pandas as pd
from candles import CandleStore, IST
from dhan_client import load_config
from two_layer_model import OPT

OUT = HERE / "data" / "cache" / "option_side"
OUT.mkdir(parents=True, exist_ok=True)
FIELDS = ["open", "high", "low", "close", "iv", "volume", "strike", "oi", "spot"]


def fetch(client, sym, day):
    s, legs = OPT[sym], {}
    for side, key in (("CE", "ce"), ("PE", "pe")):
        body = {"exchangeSegment": s["seg"], "interval": "1", "securityId": s["sec"], "instrument": "OPTIDX", "expiryFlag": "WEEK", "expiryCode": 1,
                "strike": "ATM", "drvOptionType": "CALL" if side == "CE" else "PUT", "requiredData": FIELDS, "fromDate": str(day), "toDate": str(day)}
        leg = (client.post("/charts/rollingoption", body).get("data") or {}).get(key) or {}
        if not leg.get("timestamp"):
            return pd.DataFrame()
        ts = pd.DatetimeIndex(pd.to_datetime(leg["timestamp"], unit="s", utc=True)).tz_convert("Asia/Kolkata").tz_localize(None)
        legs[key] = pd.DataFrame({f"{key}_{k}": leg.get(k) for k in ("close", "iv", "volume", "oi", "strike", "spot")}, index=ts)
    out = legs["ce"].join(legs["pe"], how="outer").sort_index()
    out["spot"] = out["ce_spot"].combine_first(out["pe_spot"])
    return out.drop(columns=["ce_spot", "pe_spot"])[lambda x: ~x.index.duplicated()]


def main():
    cfg = load_config("v4"); st = CandleStore(cfg); client = st._client_()
    lo = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date(2025, 10, 20)
    hi = date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else date.today()
    days = st.trading_days("NIFTY", lo, hi)
    todo = [(s, d) for d in days for s in OPT if not (OUT / f"{s}_{d}.csv").exists()]
    print(f"{len(days)} trading days, {len(todo)} index-days to fetch", flush=True)
    t0 = time.time(); bad = 0
    for i, (sym, d) in enumerate(todo, 1):
        try:
            df = fetch(client, sym, d)
        except Exception as e:
            print(f"  {sym} {d}: {e}", flush=True); bad += 1
            if bad > 25: print("too many failures, stopping"); return 1
            continue
        if len(df): df.to_csv(OUT / f"{sym}_{d}.csv")
        else: (OUT / f"{sym}_{d}.csv").write_text("")
        if i % 50 == 0: print(f"  {i}/{len(todo)} ({time.time()-t0:.0f}s)", flush=True)
    vix_path = OUT / "VIX_5m.csv"
    if not vix_path.exists() or hi >= date.today():
        parts, d = [], lo
        while d <= hi:
            e = min(d + timedelta(days=79), hi)
            r = client.post("/charts/intraday", {"securityId": "21", "exchangeSegment": "IDX_I", "instrument": "INDEX", "interval": "5", "oi": False,
                                                 "fromDate": f"{d} 09:00:00", "toDate": f"{e} 15:30:00"})
            if r.get("timestamp"):
                x = pd.DataFrame({k: r[k] for k in ("open", "high", "low", "close")}); x["ts"] = pd.to_datetime(r["timestamp"], unit="s", utc=True).tz_convert(IST); parts.append(x)
            d = e + timedelta(days=1)
        if parts: pd.concat(parts).drop_duplicates("ts").sort_values("ts").to_csv(vix_path, index=False); print("VIX rows:", sum(len(p) for p in parts))
    print("done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
