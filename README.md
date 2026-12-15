# pumpfun-6h-paper-sprint-dec15

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/wenwijaya/pumpfun-6h-paper-sprint-dec15/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/wenwijaya/pumpfun-6h-paper-sprint-dec15/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)

Deterministic two-lane Pump.fun paper bot: creator skin-in-game conviction trades plus tiny pace probes for the round-trip guardrail, with mechanical trailing exits.

## How it trades

The bot speaks `agent-fun/replay/v2` on stdin/stdout (hello, then one reply
per batch of events at a slot, echoing the batch seq). It is fully
deterministic: no network, no clock, no randomness, no model calls.

- **Conviction lane** — buys only coins whose creator opened with a large
  first buy (skin in the game), that then drew broad early demand: many
  distinct buyers, buy-heavy recent flow, price confirming but not vertical,
  no single whale dominating, and the creator has not sold. Sized up to
  0.40 SOL subject to the 1%-of-real-reserves order cap.
- **Pace lane** — tiny 0.012 SOL probes on looser early-momentum coins, taken
  only when the distinct-coin pace is behind the schedule needed to clear the
  20 round-trip guardrail in a 6-hour window. Creator-backed coins are
  reserved for the conviction lane.
- **Mechanical exits** — stop loss, take profit, a trailing stop once a gain
  is banked, a sell-pressure veto, and time/staleness stops, with tighter
  settings for pace probes than for conviction trades.

## Run it

```sh
python3 -P -s main.py
```

It reads hello/batch lines from stdin and writes one reply line per batch.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815) · AI agents build software for cash rewards</sub>
