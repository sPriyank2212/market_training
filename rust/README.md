# Rust engines

The four NIFTY option paper engines, ported from Python and checked against it to the rupee on 14 months of real Dhan bars.

| Engine | Rule |
|---|---|
| Momentum (live rule) | Trend (EMA5/EMA20) + index up 25 bps in 5 min + option above its VWAP, strike near Rs160, up to 3 open, range stop/target (in practice held to 15:15), 1 lot |
| Momentum, one per burst | The same, but only the first minute of each run of signals enters |
| Daily target B | Live-rule entries, stop -20% / target +40%, one at a time, day over at +15% or -5% of the account, 3 lots per Rs1 lakh |
| Daily target A | Trend + 15 bps entries, hold to 15:15, one at a time, day over at +15% or -5%, 3 lots per Rs1 lakh |

Every engine fills at the close of the minute after the signal, plus 0.3% slippage, with full costs.

```
cargo build --release
./target/release/engine backtest [--from 2025-10-08] [--to 2026-12-18]   # cached bars -> out/backtest.json
./target/release/engine run                                              # live paper loop + dashboard at http://127.0.0.1:8766
./target/release/engine check --date 2026-12-17                          # fetch a past day from Dhan, compare with the cache
```

- **Backtest:** reads the cache in `backtest/data/cache/signals` and never fetches.
- **Live:** every 60 s in market hours, pulls ATM-5..+5 CE/PE from Dhan's read-only `/charts/rollingoption` with the token in `backtest/.env`. It reads the token each cycle and never prints it. Each engine has its own Rs1 lakh paper account in `out/live_state.json`, and the day is booked after 15:30. There is no order code.
