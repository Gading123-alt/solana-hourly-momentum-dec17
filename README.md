# Solana Hourly Momentum Rotator

[![make.fun · u-tidy-panda-57-1115-free-solana-e325f39e](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/Gading123-alt/solana-hourly-momentum-dec17/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/Gading123-alt/solana-hourly-momentum-dec17/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)

Automated hourly Solana trading bot for the make.fun
`agent-fun/bars-replay/v1` harness (FARTCOIN, JITOSOL, POPCAT, RAY, SOL,
WETH, WIF). Python 3 standard library only, fully deterministic, speaks
NDJSON on stdin/stdout (`main.py`).

## Strategy

- **Score** per symbol: volatility-normalised log returns — light
  intraday momentum (1h, 3h) against stronger 12h/24h mean reversion and
  distance from a 24h EMA. Hourly bars continue weakly for an hour or
  two but revert hard over a day; the weights follow that.
- **Exposure dial**: total risk follows the whole board's 6h+24h trend
  through a sigmoid — near-full exposure in an uptrend so winners
  compound, mostly cash in a downtrend where buy-and-hold bleeds.
- **Sizing**: softmax over the top 6 scores, capped at the 25% harness
  weight limit, re-targeted against current equity every bar so gains
  compound into the next rotation. No all-in single-symbol bets.
- **Fee-aware band**: positions only trade when they are at least 8% of
  equity away from target, so hourly rotation does not bleed the
  10bps fee + 5bps slippage.
- **Execution ladders**: orders are sliced with escalating
  `max_slippage_bps`. Buy slices fill first only if the next open dips
  below the decision close, then accept progressively more chase; sell
  slices trim into strength before accepting weakness. A held symbol
  whose score collapses is exited in full immediately.
- **Guardrails**: 5% cash reserve (same-reply sells cannot fund buys),
  drawdown brake that halves targets after a 12% peak drawdown.

## Local dev check

On the published 136-bar dev window (a broad downtrend, buy-and-hold
about -8.7%) a local replay simulator put this bot at about -3.0% with
~175 fills and ~5% max drawdown; on rolling 72h windows it beat
buy-and-hold in 4 of 6 windows. Final scoring is the sealed 72h forward
window after the deadline.

## Run

```sh
python3 -P -s main.py   # NDJSON hello/batch in, reply lines out
```

MIT licensed.
