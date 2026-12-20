"""Why did the Own scanner edge fade after Aug 2026? Month-by-month: regime (daily range, burst frequency), burst follow-through, trade mix."""
import os, sys
from datetime import date
from pathlib import Path
HERE = Path(__file__).resolve().parents[2]; sys.path.insert(0, str(HERE)); os.chdir(HERE)
import numpy as np, pandas as pd
from candles import CandleStore
from dhan_client import load_config
pd.set_option("display.width", 220); pd.set_option("display.max_columns", 30)
cfg = load_config("v4"); store = CandleStore(cfg, offline=True)
TH = cfg["gate"]["th_trig"]
rows, drows = [], []
days = store.trading_days("NIFTY", date(2025,10,20), date(2026,12,18))
for d in days:
    for sym in ("NIFTY","SENSEX"):
        df = store.get_day(sym, d)
        if df is None or len(df) < 20: continue
        c = df["close"].astype(float).reset_index(drop=True)
        drows.append(dict(date=pd.Timestamp(d), sym=sym, close=c.iloc[-1], rng_pct=(df.high.max()-df.low.min())/c.iloc[0]*100,
                          ret=(c.iloc[-1]/c.iloc[0]-1)*100, absbar=(c.diff().abs().mean()), n=len(c)))
        m5 = c.diff(1)  # 5-min bars
        for i in range(6, len(c)-7):
            if abs(m5[i]) >= TH[sym]:
                s = np.sign(m5[i])
                rows.append(dict(date=pd.Timestamp(d), sym=sym, mag=abs(m5[i]), f1=s*(c[i+1]-c[i]), f3=s*(c[i+3]-c[i]), f6=s*(c[i+6]-c[i]),
                                 prev=s*(c[i]-c[i-6])))
D = pd.DataFrame(drows); B = pd.DataFrame(rows)
D["m"] = D.date.dt.to_period("M"); B["m"] = B.date.dt.to_period("M")
for sym in ("NIFTY","SENSEX"):
    d = D[D.sym==sym]; b = B[B.sym==sym]
    t = d.groupby("m").agg(days=("date","nunique"), level=("close","mean"), rng_pct=("rng_pct","mean"), absret=("ret", lambda x: x.abs().mean()), bar_pts=("absbar","mean"))
    t["bursts_day"] = b.groupby("m").size()/t.days
    t["mag"] = b.groupby("m").mag.mean()
    for k in ("f1","f3","f6"): t[k+"_pts"] = b.groupby("m")[k].mean()
    t["f3_pos"] = b.groupby("m").f3.apply(lambda x: (x>0).mean())
    # follow-through relative to the burst size
    t["f3/mag"] = t.f3_pts / t.mag
    print("=====", sym); print(t.round(2))
D.to_csv("exports/fade/daily_regime.csv", index=False); B.to_csv("exports/fade/bursts.csv", index=False)
