import pandas as pd, numpy as np
P="exports/fade/"; pd.set_option("display.width",200)
g=pd.read_csv(P+"trades_Own_scanner_gated.csv",parse_dates=["date"])
g["per"]=np.where(g.date<"2026-09-01","Oct25-Aug26","Sep-Dec26"); g["hr"]=g.time.astype(str).str[:2].astype(int)
g["win"]=g.pnl>0; g["cost"]=g.entry*g.lot
g["ret"]=g.pnl/g.cost.replace(0,np.nan)
def t(k): 
    x=g.groupby(["per",k]).agg(n=("pnl","size"),pnl=("pnl","sum"),avg=("pnl","mean"),win=("win","mean"),sl=("exit_reason",lambda s:(s=="SL").mean()),t2=("exit_reason",lambda s:(s=="T2").mean())).round(2)
    print(x,"\n")
for k in ("index","side","hr"): t(k)
g["eb"]=pd.qcut(g.entry,4,duplicates="drop"); t("eb")
print(g.groupby("per")[["entry","sm5","sm30","rng"]].describe().T.round(2).loc[(slice(None),["mean","50%"]),:])
# consecutive-SL / streak, time-in-trade proxy: SL share by index x period
print(g.groupby(["per","index"]).agg(n=("pnl","size"),avg=("pnl","mean")))
# permutation / sign test: is early period distinguishable from zero? is late different from early?
rng=np.random.default_rng(0)
a=g[g.per=="Oct25-Aug26"].pnl.values; b=g[g.per=="Sep-Dec26"].pnl.values
se=lambda x:x.std(ddof=1)/np.sqrt(len(x))
print("early mean %.0f ±%.0f (n=%d)  late mean %.0f ±%.0f (n=%d)"%(a.mean(),1.96*se(a),len(a),b.mean(),1.96*se(b),len(b)))
pool=np.r_[a,b]; obs=a.mean()-b.mean(); cnt=0
for _ in range(20000):
    rng.shuffle(pool); cnt+= (pool[:len(a)].mean()-pool[len(a):].mean())>=obs
print("perm p(early-late diff this big by chance)=%.3f"%(cnt/20000))
# rolling 40-trade avg to see if decline is gradual
g=g.sort_values(["date","time"]); r=g.pnl.rolling(40).mean()
print(r.iloc[39::20].round(0).to_string())
