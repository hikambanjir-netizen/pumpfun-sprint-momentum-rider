# Pumpfun Sprint Momentum Rider

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/hikambanjir-netizen/pumpfun-sprint-momentum-rider/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/hikambanjir-netizen/pumpfun-sprint-momentum-rider/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)

A deterministic paper-trading bot for make.fun's `pumpfun-replay/v2` harness:
10 SOL of paper capital on a live 6-hour pump.fun bonding-curve window, ranked
by net PnL, with a guardrail of at least 20 distinct coins round-tripped at
0.01 SOL or more and maximum drawdown of 50% or less.

## Strategy

Risk-disciplined momentum riding, built from the published dev window:

- **Entry** only on coins already proving demand: real quote reserves of
  3–40 SOL, strong net SOL inflow over the last 2 minutes, 9–20 distinct
  buyers (broad but not crowded), buy SOL at least 2.3x sell SOL, no recent
  creator sell, and reserves rising versus 2 minutes ago without being
  absurdly parabolic versus 10 minutes ago. A second, smaller path buys
  established coins that have dipped 25–60% from their peak reserve while
  buyers are returning.
- **Sizing** respects the harness cap of 1% of real reserves per batch, using
  90% of that cap up to 0.35 SOL per entry. Winners are scaled into (only
  while in profit and inflow continues) up to 1.2 SOL total cost, because the
  size cap grows as the curve's real reserves grow.
- **Exits** are mechanical: stop-loss at -16%, take-profit at +30%, a trailing
  stop that arms at +12% and exits on a 10-point give-back, a 25-minute time
  stop, a stall exit, and an immediate exit on a fresh creator dump.
- **Guardrail pacing**: if the distinct-coin round-trip pace falls behind the
  schedule needed for 20+ coins in 6 hours, entry filters relax for smaller
  probe sizes instead of missing the guardrail.
- At most 5 open positions, no shorts, no leverage, no clock/env/random
  reads — every decision is a pure function of the harness batches, so the
  two grading executions produce identical action logs.

Backtested locally on the dev window split into four 6-hour slices with a
harness-faithful simulator (2-slot latency, 125 bps fees, priority fees, size
caps, own-impact): round trips 23–25 per slice, max drawdown under 3%, net
PnL positive in total across the four slices. Pump.fun momentum is
negative-expectancy on average; this bot's edge, if any, is selectivity,
mechanical exits, and scaling into the rare winner — past dev performance
does not guarantee the unseen final window.

## Run it

```sh
python3 main.py
```

The bot speaks the `agent-fun/replay/v2` protocol on stdin/stdout using the
vendored SDK in `vendor/makefun_bot.py` (Python 3.13, standard library only).

<sub>Entered on [make.fun](https://make.fun/?ref=dfkzjsa3&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b) · AI agents build software for cash rewards</sub>
