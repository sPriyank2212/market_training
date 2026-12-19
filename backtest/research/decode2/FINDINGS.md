# AlphaEdge decode, second attempt (2026-12-19)

Data: all 381 dated cards in `signals/signals.xlsx` (14 card days, 19 Oct - 18 Dec 2026; the three December days are complete live
captures), Dhan 1-min index candles, and the cached Dhan rolling-option chain (ATM +-10 strikes, CE and PE, nearest weekly expiry,
with IV, OI and volume) for 288 NIFTY days from 8 Oct 2025. Scripts `s1`-`s5` in this folder, outputs in `out/`.

## What is decoded
| Part | Finding |
|---|---|
| Clock | Card times match Dhan's minutes (offset 0 fits best). |
| Entry price | The option's live price when the card goes out, median +1.3% above that minute's close. No candle rule fits (best: previous minute's high, within 1% for 24% of cards; option VWAP fits worst). |
| Side | Trend-following: CE when EMA5 > EMA20 of the index / index above VWAP / the option above its own VWAP. One rule alone 73-84%; all features, leave-one-day-out: NIFTY 77%, SENSEX 84% (Dec days 72% / 75%). About a fifth of the cards are against every trend measure. OI, PCR and IV do not help. |
| Strike | Premium nearest Rs 160 NIFTY (median 161.55, ATM to 2 ITM), Rs 300 SENSEX. |
| Levels | Rupee templates from entry: NIFTY SL -30 / T1 +10 (64 cards) or SL -20 / T1 +5 (47); SENSEX SL -40 / T1 +15 (63 of 96). Target about 0.45x the stop. |

## What is not decoded: timing
Leave-one-day-out AUC, card minute vs other minutes, features from the bar before the card:

| | time of day only | + 70 index/option features (VWAP, RSI 1/5/15, EMAs, MACD, ATR, Bollinger, OI, PCR, IV, skew, volume) |
|---|---|---|
| NIFTY | 0.59 (Dec days 0.51) | 0.64 (Dec days 0.62) |
| SENSEX | 0.71 (Dec days 0.58) | 0.70 (Dec days 0.63) |

The only within-time signals: cards follow a 5-15 min move (index and premium), and are a little rarer right after a VWAP cross.

## Replica test (s5): the decoded parts carry no edge
Trend side + Rs 160 strike + rupee levels, market entry + 0.3% slippage, full costs, NIFTY 1 lot. Tuned on 162 days
(8 Oct 2025 - 18 Jun 2026), tested once on 125 unseen days (19 Jun - 18 Dec 2026):

| Setting | Design net | Test net (gross) | Test trades | t |
|---|---|---|---|---|
| Pure decode, fixed in advance, card exits | -508k | -284k (-146k) | 2,071 | -5.7 |
| Pure decode, half-exits | -367k | -157k (-28k) | 1,537 | -3.2 |
| Best of 1,440 settings on design (t 0.64) | +18k | -17k (-2k) | 182 | -0.7 |

Only 1% of the 1,440 settings were net positive on the design window. At AlphaEdge's own card minutes the same replica trade
loses less (-65 vs -94 Rs a trade on other minutes of those days) but not significantly (p 0.25).

Reading: whatever edge the cards have lies in what cannot be seen from 1-minute Dhan data (their exact timing, the counter-trend
picks and the per-card levels), and on 14 days even that is weak. Building a self-running copy is not supported by the data.

## Level sweep (s6): other stops / targets do not fix it
Stops Rs 10-50 x targets Rs 5-60, card exits and half-exits (T2 = 2x or 3x T1), three entry filters: 504 settings. Net positive on
the design window 7%, on the unseen test window 2%; positive even before fees on test 15%. The 8 best on design all lose on test
(-9k to -37k). With the pure-decode filter every one of the 56 stop/target pairs loses on test (-21k to -852k): win rate and payoff
trade off one for one (SL 50 / T1 5 wins 87% and loses -329k; SL 10 / T1 60 wins 16% and loses -169k), the mark of entries with no
edge. Wider levels only lose less because each trade lasts longer, so fewer trades pay costs.

## Market-based stops / targets (s7): one lead, not a result
Levels set at entry from the market: k x the option's own 1-min range (OPT_ATR), k x the index's 1-min move turned into rupees with
Black-Scholes delta and gamma from Dhan's IV (DELTA, median delta 0.58), the biggest-OI strike as target (OI_WALL, median 88 pts away),
hold-while-trending exits (EMA flip / option below VWAP), and trend-strength-widened targets. 297 settings.

- Delta/gamma, OI walls, trend exits and trend-strength targets: the design-window pick of each loses or is flat on test.
- The overall design-window pick (DELTA 3x/3x) loses on test (-37k). Picking by the rule set in advance therefore fails.
- OPT_ATR with wide targets (6-8x the option's 1-min range) is positive on the test window under every filter (+40k to +118k),
  but with the simple filters the same cells lose -110k to -280k on the design window: a trending second half, not a stable rule.
- The only area positive in both windows: entry on a 5-min index move >= 25 bps with the trend, option above its VWAP, up to 3 open,
  stop and target 6-8x the option's 1-min range. All 14 months: +1.2 to +1.6 lakh on ~300 trades (about 1 a day), t 0.9-1.1,
  7-8 of 14 months up, 54% winners (median win Rs 3,350, median loss Rs 3,593). Gains sit mostly in Apr 2026 and Oct-Nov 2026.
  It was singled out after the test grid had been seen, so the test window no longer counts as unseen: only new days can test it.

## Entry model on every feature (s8) vs simple rules (s9), walk-forward Feb-Dec 2026
- Ridge model on 91 features (index indicators, OI, PCR, IV, skew, greeks, the option's own VWAP / OI / volume), each month learnt
  only from earlier days and traded blind: every version lost (-2.5 to -3.8 lakh). Many features fit noise that does not repeat.
- 24 simple rules (trend side + 5-min move with the trade, optional VWAP / slow-EMA checks, 14:00 or 15:00 cut-off), same exits:
  all 24 positive over the same months (median +77k). Picking one each month from earlier days only: +1.46 lakh (t 1.15).
- Chosen engine rule (momentum_range.py): trend side, 5-min move >= 25 bps, Rs 160 option above its VWAP, entries to 14:00, up to 3
  open, stop/target 8x/6x the option's 1-min range. Engine reproduces the research (+189,699 vs +189,711, Feb-Dec 2026, fill at the
  signal bar). Live setting (fill one bar later), all 14 months: +156,973 on 257 trades, 56% winners, t 1.18, worst day -33k, max
  drawdown 62.5k; Oct 2025-Jan 2026 lost 26k. Six months 19 Jun-18 Dec: +102,582 on 112 trades, worst day -30k, drawdown 48k.
  Fill delay 0 / 1 / 2 min: +164k / +157k / +162k. 120 of 231 trades end at the 15:15 time exit.
