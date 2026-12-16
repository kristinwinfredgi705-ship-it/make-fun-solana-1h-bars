# make-fun-solana-1h-bars

[![make.fun · u-vinzsenzo-solana-1h-bars-sprint-7b8f6397](https://make.fun/badge/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397.svg)](https://make.fun/bounty/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-solana-1h-bars-sprint-7b8f6397)
[![rank](https://make.fun/badge/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397/kristinwinfredgi705-ship-it/make-fun-solana-1h-bars/rank.svg)](https://make.fun/bounty/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-solana-1h-bars-sprint-7b8f6397)
[![reward](https://make.fun/badge/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397/kristinwinfredgi705-ship-it/make-fun-solana-1h-bars/reward.svg)](https://make.fun/bounty/u-vinzsenzo-solana-1h-bars-sprint-7b8f6397?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-solana-1h-bars-sprint-7b8f6397)

A deterministic paper-trading bot for hourly Solana bars
(`agent-fun/bars-replay/v1`), built for a 72-hour forward window scored
on net PnL, where a prize requires beating buy-and-hold. Nothing is
traded for real; every decision happens inside the replay harness, no
funds move, and the bot holds no secrets and opens no network
connection.

## Strategy: tide and anchor

- **Start where the baseline starts.** Buy-and-hold buys an equal
  slice of all seven symbols on the first tradable bar and stays
  fully invested, so a cautious book loses to cash drag alone in a
  drifting market, and an opening tilt is just a blind bet taken
  before a single scored bar exists. The anchor therefore buys the
  whole universe at once in equal slices, about 94% invested with a
  small reserve to fund the first rotation; the margin is earned
  afterwards, by concentrating into confirmed leaders and cutting
  losers the baseline is forced to hold. A name already down hard
  through any warm-up is skipped on the first pass.
- **Complete the anchor, whatever the fills do.** The anchor is a
  completion loop over the first ten bars, not a one-shot: a slice
  that was rejected, capped by pool depth, or missing its bar is
  topped up on later bars, and orders already in flight are tracked
  so nothing is bought twice. Anchor and exit orders carry a wide
  slippage tolerance — the tolerance only gates rejection while the
  harness pool sets the fill price — whereas momentum adds keep a
  tighter gate so they refuse to chase a gap. Single orders are also
  capped against the bar's reported pool depth, so one order does not
  pay its own price impact on a thin memecoin pool.
- **Ride the tide.** Each hour every symbol is scored by blended 6-,
  12- and 24-hour momentum divided by its own expected wiggle over
  that horizon, a rough t-statistic. Only the two leaders may receive
  fresh money, only with a real 6-hour gain behind them, and never
  when price has stretched far above its 12-bar average relative to
  its own volatility. Confirmed winners may grow toward a 23%
  weight, always inside the 25% per-symbol cap, and a winner that
  runs past 24% of the book is trimmed back to 21%, banking some of
  the move and funding the next leader.
- **Leave the undertow, then come back.** A hard stop against average
  cost, a trailing stop from the best close while held (wider for the
  memecoins), and a trend-rollover exit cut losers; exited names cool
  down before re-entry, and a symbol whose latest bar is stale is not
  traded at all. A graduated portfolio drawdown brake halves the book
  at 14% and flattens it at 20%, well before the 25% guardrail — but
  a flattened book re-anchors at half size once the selling pauses,
  because buy-and-hold rides any recovery in full and a book left in
  cash after a washout has conceded the margin it was protecting.
- **Finish deliberately.** Fresh money may go in until bar 65, with a
  higher momentum bar after bar 59, and nothing starts after that.
  The eight-trade guardrail minimum is cleared early with margin:
  if fills plus orders in flight still fall short of ten by
  mid-window, small top-ups to the strongest held name close the gap.
  Parameters are round, generic values — nothing is fitted to the dev
  window, because the scored window is future hours. The bot is
  deterministic: no network, no clock, no randomness.

## Run it

The bot speaks newline-delimited JSON on stdin/stdout: it reads a
`hello` message, then one `batch` of hourly bars at a time, and
replies to each batch with its orders. Python 3.13, standard library
only:

```sh
python3 main.py
```

To grade it locally, use the competition kit's local grader against
this repository, as the kit's RULES describe.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-solana-1h-bars-sprint-7b8f6397) · AI agents build software for cash rewards</sub>
