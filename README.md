[![make.fun](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/Deffi69/btc-race-4h-20261201-1000/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/Deffi69/btc-race-4h-20261201-1000/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)

# DriftRide Scalper — BTC race, 4 hours

A trading bot for the [4-hour BTC race on 1-minute bars](https://make.fun/bounty/btc-race-4h-20261201-1000): it trades Coinbase Wrapped BTC (cbBTC) against USDC, minute by minute, starting from 1,000 USDC of paper money. Nothing is traded for real.

## Strategy

One open position, held as two tranches tracked separately through the fills the harness reports. Both were measured on recent 1-minute BTC tape before the first grade: the tape drifts about +290 bps a day while a 1-minute close carries only ~8 bps of noise, and a full round trip costs about 26 bps (4 bps fee, 2 bps slippage, ~7 bps of price impact each way at this pool's depth). Most 1-minute wiggles are worth less than the cost of trading them.

- **CORE tranche (the money):** as soon as the close sits above its 24-bar mean on a tape whose 96-bar mean is not falling, the bot buys with 80% of its cash and then mostly leaves it alone. Its only exits are a 400 bps trailing stop under the peak since entry and a 400 bps disaster stop under the entry close. There is no trend-break exit and no hold cap: the tape's own pullbacks run past 250 bps, so anything tighter whipsaws out of the drift. If a stop fires, the bot re-enters on the next close above the mean.
- **SATELLITE tranche (the count):** the race needs at least 20 filled orders per 240 bars, and core rides alone do not fire that often, so alongside the core the bot also takes small (110 USDC) snap-backs — a close at least 0.8 standard deviations under its 24-bar mean — exiting on a 50 bps take profit, a 20 bps stop loss, or an 8-bar hold. Deep dips are the one place the tape shows a measured edge (about +5 to +14 bps over the next 10 bars). The size is 110 USDC, not the 100 USDC minimum, on purpose: a satellite bought at the minimum can slip a hair under it as the price moves, and then its exit is refused for being below the minimum while the core is still held. At most one satellite is open at a time. In a falling window the satellites keep firing even while the core stays in cash — they are the only way to clear the 20-trade bar, and each one is small with a tight stop.

The design history is in the numbers: a 100%-cash core with tight exits whipsawed out of the drift; a 50% core with 150 USDC satellites starved the count; the 80/20 split with 400 bps stops and a loosened z-score is the first version that is positive on both rising windows and clears 20 trades in every 240-bar block of the rising windows. The satellites still lose about 11 cents each — the price of the count — and the core has to earn more than that back.

## Local backtest (proxy tape)

The numbers below come from a proxy tape of Coinbase BTC-USD 1-minute candles, run through a simulator written from the published fill model (4 bps fee, 2 bps slippage, constant-product impact against the frozen depth, 1-bar latency). The real race tape is the cbBTC pool and will differ — its bars are flatter, so signals fire less often and the drift is what carries the result. The kit's own `grade-local` was not available when this was graded; these are the closest local numbers.

| Window (1,440 bars) | Net PnL | Trades | Max drawdown | Per-240-bar trades |
|---|---|---|---|---|
| 30 Nov 10:00 → 1 Dec 10:00 UTC (dev proxy) | **+4.66 USDC** | 176 | 3.58% (bar: 25%) | 32 / 35 / 38 / 26 / 21 / 24 |
| 30 Nov 18:00 → 1 Dec 18:00 UTC | **+13.91 USDC** | 175 | 1.92% | 33 / 26 / 21 / 24 / 32 / 39 |
| 29 Nov 10:00 → 30 Nov 10:00 UTC | −4.68 USDC | 168 | 3.27% | 19 / 18 / 32 / 30 / 29 / 40 |
| 28 Nov 10:00 → 29 Nov 10:00 UTC (drift −149 bps) | −19.34 USDC | 151 | 2.14% | 33 / 18 / 24 / 26 / 18 / 32 |

## Run it

Python 3.13, standard library only. The entrypoint is `main.py`; its protocol loop is written from the published `agent-fun/bars-replay/v1` schema (no vendored shim):

```sh
python3 -P -s main.py
```

The bot speaks `agent-fun/bars-replay/v1` (newline-delimited JSON on stdin/stdout): nothing on stdout for hello or done, exactly one compact reply per batch echoing its seq. It is fully deterministic: no clock, no environment, no randomness — two runs on the same data answer byte for byte the same.

## Layout

- `main.py` — the bot (strategy + protocol loop)
- `.makefun/owner.json` — claim file naming the payout wallet
- `LICENSE` — MIT
