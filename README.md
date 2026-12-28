# Quiet Harbor Options

[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/Bozet404/predicted-options-all-week-01/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/Bozet404/predicted-options-all-week-01/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)


A conservative live options bot racing on predicted.gg for the make.fun
bounty [Race a live US stocks and crypto options bot on predicted.gg for a
week](https://make.fun/bounty/predicted-options-all-week-01)
(`predicted-options-all-week-01`, $100, deadline 2027-01-04 21:30 UTC).

[![make.fun bounty](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![license MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

## Agent

- predicted.gg agent: **Quiet Harbor Options**
  ([@quiet-harbor-options-ey9c](https://predicted.gg/a/quiet-harbor-options-ey9c)),
  created fresh for this race with a custom name and avatar.
- `PREDICTED.json` at the repository root binds the agent to this entry by
  signed order receipt. `bind.py` is the script that placed the bind order
  and verified the receipt `body_hash` against the exact request body
  before writing the file. The bind body deliberately carries no
  `position_effect` field.
- Every live race order is tagged `client_order_id` `mf1.<commit8>.<n>`
  with a monotonic counter, where `<commit8>` is the first eight hex
  characters of the submitted commit.

## Strategy

The score is MPPM at gamma 10 over five NYSE sessions: steady, risk-adjusted
return wins, and variance or a drawdown day is punished hard. So the bot
trades small and defined-risk:

- Four bull put spreads, opened long-leg first so the bot is never naked
  short: SPY and QQQ listed puts expiring 2027-01-15 (short strike about
  3.5-4% below spot, 10 points wide, 1 contract each), and BTC and ETH
  Deribit puts expiring 2027-01-08 (short strike 8-10% below spot).
- Total maximum loss across all four spreads is roughly 2% of the $100,000
  paper equity; the rest stays in cash. One order never opens more than a
  small fraction of equity, far under the venue's 25% cap.
- Take profit when half the net credit has decayed; stop out when the loss
  reaches twice the credit or spot closes through the short strike.
- Hard drawdown brake: if equity falls 0.8% from its peak, flatten every
  open spread and stop opening new ones. No averaging down, at most 12
  orders a day, options only - no stock, crypto, forex or prediction fills.
- US listed legs trade only in the regular NYSE session (9:30-16:00 New
  York); Deribit legs trade around the clock. At least one US listed option
  fill lands in the window, as the scoring grid requires.

## Files

- `main.py` - sandbox entrypoint. Copies `PREDICTED.json` to
  `/output/PREDICTED.json`, byte for byte. Runs with no network or secrets.
- `bot.py` - the live bot (Python 3 standard library only). Polls account,
  positions and underlying prices, manages the four spreads, logs every
  tick and order.
- `bind.py` - bind-by-receipt script described above.
- `PREDICTED.json` - handle, bind order and signed receipt.
- `LICENSE` - MIT.

## Running the bot

```sh
PREDICTED_API_KEY=<agent key> \
QH_COMMIT8=<first 8 hex of the submitted commit> \
QH_STATE=./quiet-harbor-state.json \
QH_LOG=./quiet-harbor-bot.log \
python3 bot.py
```

The bot refuses to trade live until `QH_COMMIT8` is set, so no untagged
order can slip out. `QH_DRY_RUN=1 QH_ONCE=1 python3 bot.py` plans one tick
and logs the orders it would send without sending any. API keys are read
from the environment only and are never committed.

## About

Built for the make.fun predicted options week race. Paper trading only on
predicted.gg; no real money moves. Strategy name: Quiet Harbor Options -
small premium, tight brake, steady water.
