import pandas as pd, numpy as np
P="exports/fade/"; pd.set_option("display.width",200)
g=pd.read_csv(P+"trades_Own_scanner_gated.csv",parse_dates=["date"]); g["hr"]=g.time.astype(str).str[:2].astype(int)
g["per"]=np.where(g.date<"2026-09-01","early","late"); g["dow"]=g.date.dt.dayofweek
late=g[g.per=="late"]
print("late daily pnl, worst 10 days"); d=late.groupby("date").pnl.agg(["sum","size"]); print(d.sort_values("sum").head(10)); print("days",len(d),"neg days",(d["sum"]<0).sum(),"total",d["sum"].sum().round(0),"worst5 share",(d["sum"].sort_values().head(5).sum()/d["sum"].sum()).round(2))
print("\nby weekday (late vs early), avg pnl / n")
print(g.groupby(["per","index","dow"]).pnl.agg(["size","mean"]).round(0).unstack(0))
# burst follow-through by hour & period, gated-like side (all bursts)
b=pd.read_csv(P+"bursts.csv",parse_dates=["date"]); 
D=pd.read_csv(P+"daily_regime.csv",parse_dates=["date"])
# trade holding: entry vs exit time
g["held"]=pd.to_datetime(g.exit.astype(str).str[:19],errors="coerce")
print(g.groupby("per")[["sm5","sm30","rng"]].agg(["mean","median"]).round(1))
# did SL trades reverse? what share of trades moved >=8% (T1) first then SL (whipsaw)
print(pd.crosstab(g.per,g.exit_reason,normalize="index").round(2))
print(g.groupby(["per","exit_reason"]).pnl.agg(["size","mean"]).round(0))
# choppiness of days: late vs early, using daily regime
D["per"]=np.where(D.date<"2026-09-01","early","late")
D["eff"]=D.ret.abs()/D.rng_pct  # trend efficiency: |close-open| / day range
print(D.groupby(["sym","per"]).eff.mean().round(3))
# per-day gated pnl vs day efficiency
dd=g.groupby(["date","index"]).pnl.sum().reset_index().merge(D.rename(columns={"sym":"index"})[["date","index","eff","rng_pct"]],on=["date","index"])
dd["per"]=np.where(dd.date<"2026-09-01","early","late")
print(dd.groupby("per")[["pnl","eff","rng_pct"]].corr().round(2).loc[(slice(None),"pnl"),:])
