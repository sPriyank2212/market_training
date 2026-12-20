"""Run the picks ONCE on the untouched test months (Sep - Dec 2026) and report the last month separately.

Picks (fixed by search.py's rules): the passing config with the best train+val return/drawdown in each family.
Diagnostic (not used to pick anything): every config is also scored on the test, to see whether train+val results carry over at all
(rank correlation between train+val net and test net, and the share of configs that are positive on the test)."""
from __future__ import annotations

import ast
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lab import *  # noqa: E402,F403
from search import DTE_SETS, grid, run  # noqa: E402

LAST_MONTH = (date(2026, 11, 18), date(2026, 12, 18))


def summary(g: pd.DataFrame) -> dict:
    s = stats(g.net)
    daily = g.groupby("day").net.sum()
    mon = g.assign(mon=g.day.map(lambda d: f"{d:%Y-%m}")).groupby("mon").net.sum().round(0).to_dict()
    return dict(**s, days=len(daily), days_pos=round((daily > 0).mean(), 2) if len(daily) else np.nan,
                max_dd=round(max_drawdown(daily.sort_index()), 0), months=mon)


if __name__ == "__main__":
    S = pd.read_csv(OUT / "search" / "scores.csv").rename(columns={"pass": "passed"})
    picks = S[S.passed].sort_values("ret_dd", ascending=False).groupby("fam").head(1)
    print("picks (from train+val only):")
    print(picks[["sym", "fam", "params", "dte_set", "tv_net", "ret_dd", "months_pos"]].to_string(index=False) if len(picks) else "  none passed")

    T = run(splits=("test",))                                   # every config, test months only
    T.to_pickle(OUT / "search" / "trades_test.pkl")
    rows = []
    for r in S.itertuples():
        g = T[(T.cfg == f"{r.sym}|{r.fam}|{r.params}") & T.dte.map(DTE_SETS[r.dte_set])]
        rows.append(dict(sym=r.sym, fam=r.fam, params=r.params, dte_set=r.dte_set, tv_net=r.tv_net, test_net=round(g.net.sum(), 0),
                         test_n=len(g), passed=bool(r.passed)))
    A = pd.DataFrame(rows)
    A.to_csv(OUT / "search" / "test_all_configs.csv", index=False)

    print("\n=== picks on the TEST months (Sep 1 - Dec 18 2026), run once ===")
    for r in picks.itertuples():
        g = T[(T.cfg == f"{r.sym}|{r.fam}|{r.params}") & T.dte.map(DTE_SETS[r.dte_set])]
        s = summary(g)
        lm = g[(g.day >= LAST_MONTH[0]) & (g.day <= LAST_MONTH[1])]
        print(f"\n{r.sym} {r.fam} {r.params} dte={r.dte_set}")
        print(f"  test: n {s['n']}, net {s['total']:+.0f}, avg {s['avg']:+.1f} (+-{s['ci95']}), win {s['win']:.0%}, PF {s['pf']}, "
              f"days positive {s['days_pos']:.0%} of {s['days']}, max drawdown {s['max_dd']:.0f}")
        print(f"  by month: {s['months']}")
        print(f"  last month {LAST_MONTH[0]}..{LAST_MONTH[1]}: n {len(lm)}, net {lm.net.sum():+.0f}, win {(lm.net > 0).mean() if len(lm) else float('nan'):.0%}")
        T2 = run(splits=("test",), configs={r.sym: [(r.fam, ast.literal_eval(r.params))]}, slip_mult=2.0)
        g2 = T2[T2.dte.map(DTE_SETS[r.dte_set])] if len(T2) else T2
        print(f"  with slippage doubled: test net {g2.net.sum() if len(g2) else 0:+.0f}")

    print("\n=== diagnostic: do train+val results carry over to the test? (all configs) ===")
    for fam, x in A.groupby("fam"):
        rho = x[["tv_net", "test_net"]].corr(method="spearman").iloc[0, 1]
        print(f"  {fam:9s} configs {len(x):3d} | positive on train+val {(x.tv_net > 0).mean():.0%} | positive on test {(x.test_net > 0).mean():.0%} "
              f"| rank corr train+val vs test {rho:+.2f}")
