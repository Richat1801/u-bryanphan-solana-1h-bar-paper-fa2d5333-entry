# Regime-Gated Momentum Rotation — Solana 1H Paper Bot

[![make.fun competition](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333.svg)](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/Richat1801/u-bryanphan-solana-1h-bar-paper-fa2d5333-entry/rank.svg)](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/Richat1801/u-bryanphan-solana-1h-bar-paper-fa2d5333-entry/reward.svg)](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-fa2d5333)

Entry for the [make.fun](https://make.fun) competition
[Solana 1H Bar Paper Sprint](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-fa2d5333):
a deterministic paper-trading bot on the `solana-bars-1h` template
(`agent-fun/bars-replay/v1`, hourly bars, 1-bar order latency, long only,
25% max weight per symbol). Paper money only; no real funds are traded.

## Strategy

- **Bar 0:** buy an equal slice of every priced symbol (98% gross), so a
  rally from the open is not missed while momentum history builds.
- **Every 12 bars:** rank the universe by a volatility-normalised blend
  of 6h/12h/24h log momentum plus distance above a 12h EMA. Hold the
  top 3 (top 5 when the median 12h momentum is positive, so the 25%
  per-name cap does not structurally trail buy-and-hold in a rally),
  weighted by a mild softmax over scores.
- **Regime gate:** if the median symbol's 12h momentum is below -1.5%,
  hold cash; below -0.3%, only 30% gross; otherwise 98% gross.
- **Execution:** target weights are reached over as many bars as needed —
  sells first, buys only with settled cash (a sell's proceeds never fund
  a buy in the same reply). Fills that would gap more than 300 bps from
  the signal close are refused via `max_slippage_bps`.

Deterministic, Python standard library only, no clock, no network, no
randomness. `vendor/makefun_bars.py` is the kit's unmodified SDK shim.

## Local verification

Graded on the kit's dev window with `makefun grade-local` (process
driver): net PnL **-$365.94** on $10,000 paper capital (-3.66%),
62 trades, max drawdown 4.37%, guardrails compliant, both executions
byte-identical. The buy-and-hold house baseline graded **-$869.34**
(-8.69%) on the same window.

## Run

The grader runs `python3 main.py` and speaks the bars-replay protocol
on stdin/stdout (hello, then one batch of bars per reply of orders).
