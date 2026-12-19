"""Dump real-premium gated+ungated Own scanner trades (Oct25-Dec26) to exports/fade/trades_<engine>.csv"""
import os, sys
from datetime import date
from pathlib import Path
HERE = Path(__file__).resolve().parents[2]; sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE/"research"/"option_side")); os.chdir(HERE)
os.environ.setdefault("BACKTEST_VERSION", "v4")
import pandas as pd
import real_run as R
OUT = HERE/"exports"/"fade"; OUT.mkdir(parents=True, exist_ok=True)
for name in ("Own scanner", "Own scanner v5"):
    g, r = R.run(name, "real", date(2025,10,20), date(2026,12,18))
    g.to_csv(OUT/f"trades_{name.replace(' ','_')}_gated.csv", index=False)
    r.to_csv(OUT/f"trades_{name.replace(' ','_')}_ungated.csv", index=False)
    print(name, len(g), len(r), flush=True)
print(list(g.columns))
