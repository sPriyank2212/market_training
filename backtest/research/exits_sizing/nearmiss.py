"""Near-miss study on REAL option paths (Own scanner v5 entries, tuned exits): how often does price get close to a target (T1/T2) without filling,
then reverse; what does it cost; and do entry-time conditions (trend, indicators) tell the trades that complete from those that reverse?
Writes exports/decode/nearmiss_trades.csv (one row per trade, ungated universe) and prints the summary."""
import sys; sys.path.insert(0, "research/exits_sizing")
from harness import *
import indicators as IND
REC = []
_orig = B.simulate_exit
def rec(entry, bars, units, cfg):
    res = _orig(entry, bars, units, cfg)
    if len(bars):
        b = bars[bars.ts_close <= res.exit_ts] if res.exit_ts is not pd.NaT else bars
        hi = b.p_high.values / entry - 1; lo = b.p_low.values / entry - 1
        post = bars[bars.ts_close > res.exit_ts] if res.exit_ts is not pd.NaT else bars.iloc[0:0]
        REC.append(dict(date=f"{bars.ts_close.iloc[0]:%Y-%m-%d}", entry=round(entry, 2), mfe=hi.max() if len(hi) else 0.0, mae=lo.min() if len(lo) else 0.0,
                        bars_held=len(b), post_mfe=(post.p_high.max() / entry - 1) if len(post) else np.nan,
                        mfe_after_t1=np.nan))
    return res
B.simulate_exit = rec
EX = {"sl_pct": 0.15, "t1_pct": 0.10, "t1_fraction": 0.25, "t2_pct": 0.35, "flatten_time": "15:00"}
tr = trades(exits=EX, risk={"max_trades_per_day": 99}, gated=False)
T = pd.concat([t.assign(split=sp) for sp, t in tr.items()], ignore_index=True)
R = pd.DataFrame(REC); print(len(T), len(R))
assert len(T) == len(R), "ledger / recorder mismatch"
T = pd.concat([T.reset_index(drop=True), R.drop(columns=["date", "entry"])], axis=1)
# entry-time indicators
feats = {}
for (d, s), g in T.groupby(["date", "index"]):
    f = IND.day_features(__import__("harness").STORE, s, date.fromisoformat(d)); f["hm"] = f.ts_close.dt.strftime("%H:%M"); feats[(d, s)] = f.set_index("hm")
cols = ["rsi5", "rsi15", "rsi30", "macd5", "macd15", "macd30", "atr5", "atr15", "vwap", "adx15", "di15", "st15", "pctb15", "bbw15", "stoch15", "ema_f15", "ema_s15", "relvol", "close", "or_hi", "or_lo", "pdc"]
rows = []
for r in T.itertuples():
    f = feats[(r.date, r.index)]
    rows.append(f.loc[r.time, cols].to_dict() if r.time in f.index else {})
T = pd.concat([T, pd.DataFrame(rows, index=T.index).add_prefix("f_")], axis=1)
T.to_csv("exports/decode/nearmiss_trades.csv", index=False)
t1, t2 = EX["t1_pct"], EX["t2_pct"]
print("\ntrades", len(T), "| exit reasons", T.exit_reason.value_counts().to_dict())
for lab, a, b_ in (("reached 50-79% of T1 but never T1", .5, .79), ("reached 80-99% of T1 but never T1", .8, .9999)):
    m = (T.mfe >= a * t1) & (T.mfe < b_ * t1) & (T.exit_reason == "SL")
    print(f"{lab}: {m.sum()} trades ({m.mean():.0%} of all, {m.sum()/(T.exit_reason=='SL').sum():.0%} of the stop-outs); avg pnl {T.pnl[m].mean():+.0f}; would be +{(T.entry*T.lot)[m].mean()*a*t1:.0f} at {a:.0%} of T1")
m1 = T.exit_reason.isin(["T1"])
print(f"T1 filled then stopped at cost: {m1.sum()} ({m1.mean():.0%}); of them reached 80-99% of T2 first: ", end="")
print(((T.mfe >= .8 * t2) & (T.mfe < t2) & m1).sum())
print("\nMFE distribution of the stop-outs (share of trades that first went +x% before hitting the stop):")
sl = T[T.exit_reason == "SL"]
for x in (0.02, 0.04, 0.06, 0.08, 0.099): print(f"   +{x:.0%}: {(sl.mfe >= x).mean():.0%} of {len(sl)} stop-outs")
print("\nafter the exit: of SL trades, share whose price later reached T1:", f"{(sl.post_mfe >= t1).mean():.0%}")
