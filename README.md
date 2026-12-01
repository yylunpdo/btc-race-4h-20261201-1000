# Drift Rider v2 — BTC scalp race bot

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/c/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/yylunpdo/btc-race-4h-20261201-1000/rank.svg)](https://make.fun/c/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/yylunpdo/btc-race-4h-20261201-1000/reward.svg)](https://make.fun/c/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A trading bot for the [make.fun](https://make.fun/r/8ynwkz68) BTC scalp race
on 1-minute bars: it races Coinbase Wrapped BTC (cbBTC) against USDC with
$1,000 of paper money, one bar at a time, for the highest net PnL.

## Strategy

1-minute BTC is near-efficient after costs, so the edge is the drift
itself: get fully invested early, then harvest a fixed rhythm of small
round trips while the drift pays for them, and hold.

- **Core:** 4 buys of $250 on scored bars 0–3 (fully invested by bar 3).
- **Round trips:** 12 trips of $110, one per 16 bars starting at bar 20 —
  sell $110, re-buy $110 at the first dip below the sell close within
  6 bars, otherwise forced at +6 bars.
- **Crash valve:** if the 10-bar return falls to −150 bps or worse, sell
  everything; re-enter $250/bar once it recovers to +30 bps.
- Every order carries `max_slippage_bps: 150`. All math is integer,
  fully deterministic — no clock, no randomness, no network.

## Results (dev window, 1,440 bars)

| Metric | Value |
| --- | --- |
| Net PnL | **+$24.42** (passes the dev gate: PnL > $0) |
| Trades | 28 |
| Max drawdown | 3.32% |
| Fees | $1.87 |

Rolling 240-bar windows (the race length): 28 trades in every window,
max drawdown at most 2.74% — comfortably inside the guardrails
(≥ 20 trades, max drawdown ≤ 25%).

## Run

```sh
python3 main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```

Python 3.13, standard library only. The SDK shim is vendored at
`vendor/makefun_bars.py`.
