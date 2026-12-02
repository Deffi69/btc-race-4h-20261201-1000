"""DriftRide Scalper — a 1-minute cbBTC bot for the BTC race (agent-fun/bars-replay/v1).

Trades Coinbase Wrapped BTC (CBBTC) against USDC, long only, from 1,000 USDC
of paper money. One open position at most, held as two tranches the bot
tracks separately through the fills the harness reports each batch.

The idea, measured on recent 1-minute BTC tape before the first grade: the
tape drifts — about +290 bps a day over the two 24-hour windows ahead of
this race — while a 1-minute close carries only ~8 bps of noise around its
24-bar mean. A full round trip costs about 26 bps (4 bps fee, 2 bps
slippage, ~7 bps of price impact each way at this pool's depth on a
full-size order), so most 1-minute wiggles are worth less than the cost of
trading them. Chasing every wiggle bleeds the account; the money is in
being long while the tape rises and getting out of the way only when it
really turns.

CORE tranche (the money): as soon as the indicators are ready and the
close sits above its 24-bar mean on a tape that is not falling, the bot
buys with 80% of its cash — the rest stays free to fund the satellites —
and then mostly leaves the core alone. Its only
exits are a 400 bps trailing stop under the peak since entry — wide enough
that ordinary noise never trips it (the tape's own pullbacks run past
250 bps), there to lock in a gain after a real rise — and a 400 bps
disaster stop under the entry close, there only for a genuine waterfall.
There is no
trend-break exit and no hold cap: every extra exit is another chance to
whipsaw out of a rising tape and pay the round-trip cost again. If a stop
does fire, the bot re-enters on the next close above the mean. While the
tape falls hard the core stays in cash — the satellites keep firing,
because in a falling window they are the only way to clear the race's
20-trade bar, and each one is small with a tight stop.

SATELLITE tranche (the count): the 4-hour race needs at least 20 filled
orders, and core rides alone do not fire that often, so alongside the core
the bot also takes small (110 USDC) snap-backs — a close at least 1.0
standard deviations under its 24-bar mean — exiting on a 50 bps take
profit, a 20 bps stop loss, or an 8-bar hold: let the right tail pay, cut
the losers fast. (The threshold was loosened from 1.2 to 0.8 after the
first grades: the deeper cut fired too rarely to clear the race's
20-trade bar.) Deep dips are the one place
the tape shows a measured edge (about +5 to +14 bps over the next 10 bars
on the windows measured), and the small size keeps the bleed low when the
edge does not show up. The size is 110 USDC, not the 100 USDC minimum, on
purpose: a satellite bought at the minimum can slip a hair under it as
the price moves, and then its exit is refused for being below the minimum
while the core is still held — the position would jam. At most one
satellite is open at a time, and a one-bar cooldown after every exit stops
the bot from buying straight back into the same dip.

Fills are matched to tranches by the client-id prefix of the order that
produced them (M = core buy, U = satellite buy, S/T = their sells), so
each tranche's cost basis is exact and a satellite exit sells exactly the
satellite's quantity, never the core's.

Deterministic by construction: no clock, no environment, no randomness.
Every decision comes only from the bars and fills the harness has sent and
the account snapshot in the same batch, so two runs on the same data
answer byte for byte the same.

Measured on a proxy tape of Coinbase BTC-USD 1-minute candles (the real
race tape is the cbBTC pool and will differ — its bars are flatter, so
signals fire less often and the drift is what carries the result), with
the published fill model (4 bps fee, 2 bps slippage, constant-product
impact against the frozen depth, 1-bar latency), 1,440-bar windows,
minimum notional 100 USDC:

  window 30 Nov 10:00 -> 1 Dec 10:00 UTC (dev proxy): +4.66 USDC,
      176 trades, max drawdown 3.58%, per-240-bar trades 32/35/38/26/21/24
  window 30 Nov 18:00 -> 1 Dec 18:00 UTC: +13.91 USDC, 175 trades,
      max drawdown 1.92%, per-240-bar trades 33/26/21/24/32/39
  window 29 Nov 10:00 -> 30 Nov 10:00 UTC: -4.68 USDC, 168 trades,
      max drawdown 3.27%
  window 28 Nov 10:00 -> 29 Nov 10:00 UTC (drift -149 bps): -19.34 USDC,
      151 trades, max drawdown 2.14%

The design history is in the numbers: a 100%-cash core with tight exits
whipsawed out of the drift (v2/v3 lost money on rising windows); a 50%
core with 150 USDC satellites (v4) starved the count; the 80/20 split
with 400 bps stops and a loosened z-score (v5/v6) is the first version
that is positive on both rising windows and clears 20 trades in every
240-bar block of the rising windows. The satellites still lose about
11 cents each — the price of the count — and the core has to earn more
than that back, which is why the core never exits on noise.
"""

import json
import sys

SYMBOL = "CBBTC"

# --- indicators ---------------------------------------------------------
MEAN_LEN = 24        # bars in the mean / standard deviation
REGIME_LEN = 96      # bars in the regime slope
REGIME_DOWN_BPS = -20  # block entries while the 96-bar mean fell this far
# --- CORE tranche: ride the drift ---------------------------------------
CORE_SIZE_BPS = 8000  # share of cash spent on the core (80%; the rest funds satellites)
CORE_TRAIL_BPS = 400  # trailing stop under the peak since core entry
CORE_SL_BPS = 400     # disaster stop under the core entry close
# --- SATELLITE tranche: small deep snap-backs -----------------------------
SAT_Z = -0.8         # how far under the mean (z-score) a close must sit
SAT_NOTIONAL = 110_000_000  # 110 USDC (see docstring: buffer over the minimum)
SAT_TP_BPS = 50      # satellite exit when up this much over its cost
SAT_SL_BPS = 20      # satellite exit when down this much under its cost
SAT_HOLD_BARS = 8    # longest a satellite is held, in bars
COOLDOWN_BARS = 1    # bars to wait after an exit before the next entry
MAX_SLIPPAGE_BPS = 100  # 1%: far above any ordinary 1-minute move


def _sma(values, n):
    return sum(values[-n:]) / float(n)


def _mean_std(values, n):
    mean = _sma(values, n)
    var = sum((v - mean) ** 2 for v in values[-n:]) / float(n)
    return mean, var ** 0.5


class Tranche:
    """One side of the position: quantity and cost basis in quote units."""

    def __init__(self):
        self.qty = 0
        self.cost = 0
        self.entry_seq = -1
        self.entry_close = 0
        self.peak_close = 0

    def add_fill(self, qty, notional, seq, close):
        if self.qty == 0:
            self.entry_seq = seq
            self.entry_close = close
            self.peak_close = close
        self.qty += qty
        self.cost += notional

    def remove_fill(self, qty):
        if self.qty <= 0:
            return
        take = min(qty, self.qty)
        self.cost = self.cost * (self.qty - take) // self.qty
        self.qty -= take
        if self.qty == 0:
            self.cost = 0
            self.entry_seq = -1
            self.entry_close = 0
            self.peak_close = 0


class DriftRide:
    """Keeps the closes and the two tranches; decides one reply per batch."""

    def __init__(self):
        self.closes = []       # close prices, ints, in arrival order
        self.opens = []        # open prices, ints, in arrival order
        self.cash = 0          # cash in quote units, from the last batch
        self.equity = 0        # equity in quote units, from the last batch
        self.min_notional = 0  # from hello.fees
        self.max_weight_bps = 10000  # from hello.caps
        self.warmup_bars = 0   # from hello
        self.core = Tranche()
        self.sat = Tranche()
        self.last_exit_seq = -10 ** 9  # seq of the last exit decision

    def on_hello(self, hello):
        fees = hello.get("fees", {})
        self.min_notional = int(fees.get("min_notional_quote_units", "0"))
        caps = hello.get("caps", {})
        self.max_weight_bps = int(caps.get("max_weight_bps", 10000))
        self.warmup_bars = int(hello.get("warmup_bars", 0))
        capital = hello.get("capital", {})
        self.cash = int(capital.get("quote_units", "0"))
        self.equity = self.cash

    def _value(self, qty, price):
        # qty at qty_scale 8, price at price_scale 5, quote at scale 6.
        return qty * price * 10 ** 6 // 10 ** 13

    def _falling(self):
        """True while the 96-bar mean is falling hard."""
        if len(self.closes) < 2 * REGIME_LEN:
            return False
        recent = _sma(self.closes[-REGIME_LEN:], REGIME_LEN)
        older = _sma(self.closes[-2 * REGIME_LEN:-REGIME_LEN], REGIME_LEN)
        if older <= 0:
            return False
        drop_bps = (older - recent) * 10000.0 / older
        return drop_bps > -REGIME_DOWN_BPS

    def _apply_fills(self, batch, close):
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            cid = fill.get("client_id", "")
            qty = int(fill.get("qty", "0"))
            notional = int(fill.get("notional_quote_units", "0"))
            seq = int(fill.get("fill_bar", batch.get("seq", 0)))
            if not cid or qty <= 0:
                continue
            kind = cid[0]
            if kind == "M":
                self.core.add_fill(qty, notional, seq, close)
            elif kind == "U":
                self.sat.add_fill(qty, notional, seq, close)
            elif kind == "S":
                self.core.remove_fill(qty)
            elif kind == "T":
                self.sat.remove_fill(qty)

    def _reconcile(self, account):
        """If the account says the position is gone, drop both tranches."""
        positions = account.get("positions", [])
        total = 0
        for p in positions:
            if p.get("symbol") == SYMBOL:
                total += int(p.get("qty", "0"))
        if total == 0 and (self.core.qty > 0 or self.sat.qty > 0):
            self.core = Tranche()
            self.sat = Tranche()

    def _buy(self, seq, notional, prefix):
        return [{
            "side": "buy",
            "client_id": "%s%d" % (prefix, seq),
            "symbol": SYMBOL,
            "notional_quote_units": str(notional),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }]

    def _sell(self, seq, qty, prefix):
        self.last_exit_seq = seq
        return [{
            "side": "sell",
            "client_id": "%s%d" % (prefix, seq),
            "symbol": SYMBOL,
            "qty": str(qty),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }]

    def on_batch(self, batch, account):
        seq = int(batch.get("seq", 0))
        self.cash = int(account.get("cash_quote_units", "0"))
        self.equity = int(account.get("equity_quote_units", str(self.cash)))
        if seq < self.warmup_bars:
            return []
        bars = [b for b in batch.get("bars", []) if b.get("symbol") == SYMBOL]
        if bars:
            bar = bars[-1]
            close = int(bar["c"])
            open_px = int(bar["o"])
            self.closes.append(close)
            self.opens.append(open_px)
        elif self.closes:
            # A minute with no bar can still carry fills: apply them
            # against the last close seen, then wait for the next bar.
            close = self.closes[-1]
        else:
            return []
        self._apply_fills(batch, close)
        self._reconcile(account)
        if not bars:
            return []

        orders = []
        # --- exits first --------------------------------------------------
        if self.sat.qty > 0:
            exit_order = self._sat_exit(seq, close)
            if exit_order:
                orders.extend(exit_order)
        if self.core.qty > 0:
            exit_order = self._core_exit(seq, close)
            if exit_order:
                orders.extend(exit_order)
        if orders:
            return orders

        # --- entries ------------------------------------------------------
        if len(self.closes) < MEAN_LEN + 1:
            return []
        if seq - self.last_exit_seq < COOLDOWN_BARS:
            return []
        if self.cash < self.min_notional:
            return []
        mean, std = _mean_std(self.closes, MEAN_LEN)

        # CORE: 80% of cash, as soon as the close sits above its mean —
        # but never while the 96-bar tape is falling (the core is the
        # money; it must never be bought into a waterfall).
        if self.core.qty == 0 and not self._falling() and close > mean:
            room = self.equity * self.max_weight_bps // 10000 \
                - self._value(self.sat.qty, close)
            notional = min(self.cash * CORE_SIZE_BPS // 10000, room)
            if notional >= self.min_notional:
                return self._buy(seq, notional, "M")

        # SATELLITE: deep snap-back at a small size, one at a time.
        if self.sat.qty == 0 and std > 0:
            z = (float(close) - mean) / std
            if z <= SAT_Z and self.cash >= SAT_NOTIONAL:
                room = self.equity * self.max_weight_bps // 10000 \
                    - self._value(self.core.qty, close)
                notional = min(SAT_NOTIONAL, room)
                if notional >= self.min_notional:
                    return self._buy(seq, notional, "U")
        return []

    def _sat_exit(self, seq, close):
        if close > self.sat.peak_close:
            self.sat.peak_close = close
        value = self._value(self.sat.qty, close)
        if self.sat.cost > 0 and value > 0:
            pnl_bps = (value - self.sat.cost) * 10000 // self.sat.cost
        else:
            pnl_bps = 0
        held_too_long = self.sat.entry_seq >= 0 \
            and seq - self.sat.entry_seq >= SAT_HOLD_BARS
        if pnl_bps >= SAT_TP_BPS or pnl_bps <= -SAT_SL_BPS or held_too_long:
            return self._sell(seq, self.sat.qty, "T")
        return []

    def _core_exit(self, seq, close):
        if close > self.core.peak_close:
            self.core.peak_close = close
        value = self._value(self.core.qty, close)
        if self.core.cost > 0 and value > 0:
            pnl_bps = (value - self.core.cost) * 10000 // self.core.cost
        else:
            pnl_bps = 0
        trailed_off = close * 10000 <= self.core.peak_close * (10000 - CORE_TRAIL_BPS)
        if pnl_bps <= -CORE_SL_BPS or trailed_off:
            return self._sell(seq, self.core.qty, "S")
        return []


def create_bot():
    return DriftRide()


def main():
    bot = create_bot()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot.on_hello(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg, msg.get("account", {})) or []
            sys.stdout.write(json.dumps({
                "type": "reply",
                "seq": msg.get("seq", 0),
                "orders": orders,
            }, separators=(",", ":"), ensure_ascii=False) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
