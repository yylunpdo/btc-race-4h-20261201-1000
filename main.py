"""Drift Rider v3 for btc-race-4h-20261201-1000 (agent-fun/bars-replay/v1).

Iteration on v2 (Drift Rider v2, +$24.42 dev, 28 trades, SCORED): v2 sat
$0.90 BELOW buy-and-hold on the dev window (+$25.32), so it plausibly
misses the 50-place pay zone. v3 fixes the round-trip economics.

Design (from backtests on this kit's 1440-bar dev window, exact engine):
- 1-minute BTC is near-efficient after costs: every active strategy tested
  (EMA cross -74.32, RSI/Bollinger, momentum scalper) loses; only
  buy-and-hold (+25.32) wins. So ride the drift, don't fight it.
- A full-size round trip pays ~26 bps in fees, slippage and impact, so
  plain round trips are a tax: v2's 12 plain RTs cost ~$1.82. v3 makes
  each RT pay for itself by selling ONLY into short-term strength:
  after a 5-bar run of +50 bps or more, the next 6 bars mean-revert
  about -12 bps on average (n=23 on dev). The RT waits up to 16 bars
  for that signal (forced sell at the deadline so the trade count stays
  deterministic), then re-buys at the first close 3+ bps below the sell
  close within 6 bars, else at the deadline.
- Core: 5 buys of $200 on bars 0-4 (fully invested by bar 4; 4x$250 and
  5x$200 tie on core-only PnL, +$26.24, and 5 buys need one fewer RT
  for the same trade count). Small buys also cut price impact: a $1000
  buy pays ~13 bps of impact, a $200 buy ~2.5 bps.
- RT size $102 (not $100: integer flooring makes a $100 notional's
  floored quantity worth a hair under the $100 minimum, so the engine
  rejects it; $102 is the cheapest floor-safe size). 9 RTs of $102.
- Crash valve (tail hedge): if the 10-bar return is below -150 bps, sell
  everything; re-enter $200/bar once the 10-bar return is above +30 bps.
- Max slippage 300 bps (not 150): the fill price is set by the engine
  (2 bps slip) either way; the cap only matters on gap bars, where a
  fill at a bad price still beats a rejected order that would cost a
  trade toward the 20-trade guardrail.
- Trades: 5 core + 2x9 RT = 23, in every rolling 240-bar window tested
  (61 windows, step 20: always exactly 23). Backtest: dev +$25.46,
  23 trades, maxDD 3.31%; rolling 240-bar maxDD <= 2.66%.
  Buy-and-hold on the same dev window: +$25.32, 1 trade.
  Verified by grade-local (commit c57df97): net PnL +$25.460943,
  23 trades, maxDD 0.033076, fees $1.544402, 0 rejected, L1 regrade
  reproduced, action_log_sha256
  c0f9359b75d6e10cced03beb5ef7d6301445ed41ef88f6ee9779fb3b3d827fc9.

Deterministic: no network, no wall clock, no files outside the repo, no
random. Python 3.13 stdlib only, via the vendored SDK shim.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
BPS = 10_000
MIN_NOTIONAL = 100_000_000  # $100 in quote units (scale 6)

CORE_N = 5
CORE_BUY = 200_000_000       # $200 per core buy, 5 buys = $1000
RT_NOTIONAL = 102_000_000    # $102 round-trip size (floor-safe over the $100 minimum)
RT_EVERY = 16                # bars between round-trip slots
RT_START = 20                # first round-trip slot bar
N_RT = 9
RT_GATE_BPS = 50             # sell only after a 5-bar run of >= +50 bps...
WAIT_BARS = 16               # ...or forced after waiting this many bars
REBUY_WINDOW = 6             # bars to wait for the dip re-buy
DIP_BPS = 3                  # re-buy at first close >= 3 bps below the sell close
MAX_SLIP = 300               # max_slippage_bps on every order
CRASH_BPS = 150              # 10-bar return below this -> sell all
RECOVER_BPS = 30             # 10-bar return above this -> re-enter


def _qty_for_notional(notional, close):
    """Quantity of CBBTC worth `notional` quote units at `close` (price scale 5, qty scale 8)."""
    return notional * 10 ** (8 + 5) // (close * 10 ** 6)


def _value(qty, close):
    return qty * close * 10 ** 6 // 10 ** (8 + 5)


def make_decide():
    closes = []
    core_buys = 0
    rt_done = 0
    pending_rebuy = None  # (sell_close, deadline_seq)
    rt_open = None        # bar the current RT slot opened (waiting for the gate)
    crashed = False

    def on_batch(state, batch):
        nonlocal core_buys, rt_done, pending_rebuy, rt_open, crashed
        close = state.close(SYMBOL)
        if close is None:
            return []
        closes.append(close)
        seq = state.seq
        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding is not None else 0
        orders = []
        n = len(closes)

        def ret(k):
            if n <= k:
                return 0
            return (close - closes[-1 - k]) * BPS // closes[-1 - k]

        # Crash valve: sell everything on a sharp 10-bar drop.
        if not crashed and qty > 0 and ret(10) <= -CRASH_BPS:
            orders.append({"side": "sell", "symbol": SYMBOL, "qty": qty,
                           "max_slippage_bps": MAX_SLIP})
            crashed = True
            pending_rebuy = None
            rt_open = None
            return orders
        if crashed:
            if ret(10) >= RECOVER_BPS and core_buys < CORE_N:
                size = min(CORE_BUY, state.cash)
                if size >= MIN_NOTIONAL:
                    orders.append({"side": "buy", "symbol": SYMBOL,
                                   "notional_quote_units": size,
                                   "max_slippage_bps": MAX_SLIP})
                    core_buys += 1
            elif core_buys >= CORE_N:
                crashed = False
            return orders

        # Phase A: build the core, 5 x $200 on bars 0..4.
        if core_buys < CORE_N:
            size = min(CORE_BUY, state.cash)
            if size >= MIN_NOTIONAL:
                orders.append({"side": "buy", "symbol": SYMBOL,
                               "notional_quote_units": size,
                               "max_slippage_bps": MAX_SLIP})
                core_buys += 1
            return orders

        # Pending re-buy: first close >= 3 bps below the sell close within
        # 6 bars, else at the deadline.
        if pending_rebuy is not None:
            sell_close, deadline = pending_rebuy
            dip_target = sell_close * (BPS - DIP_BPS) // BPS
            if close < dip_target or seq >= deadline:
                size = min(RT_NOTIONAL, state.cash)
                if size >= MIN_NOTIONAL:
                    orders.append({"side": "buy", "symbol": SYMBOL,
                                   "notional_quote_units": size,
                                   "max_slippage_bps": MAX_SLIP})
                    pending_rebuy = None
                elif seq >= deadline + 6:
                    pending_rebuy = None
            return orders

        # Phase B: round trips, one per RT_EVERY bars. Wait for the
        # strength gate (5-bar return >= +50 bps); forced sell after
        # WAIT_BARS so the trade count stays deterministic (23 trades).
        if rt_done < N_RT:
            slot = RT_START + rt_done * RT_EVERY
            if seq >= slot:
                if rt_open is None:
                    rt_open = seq
                gate_ok = ret(5) >= RT_GATE_BPS
                forced = seq >= rt_open + WAIT_BARS
                if gate_ok or forced:
                    if qty > 0:
                        sell_qty = _qty_for_notional(RT_NOTIONAL, close)
                        if 0 < sell_qty <= qty and _value(sell_qty, close) >= MIN_NOTIONAL:
                            orders.append({"side": "sell", "symbol": SYMBOL, "qty": sell_qty,
                                           "max_slippage_bps": MAX_SLIP})
                            pending_rebuy = (close, seq + REBUY_WINDOW)
                            rt_done += 1
                            rt_open = None
        return orders

    return on_batch


makefun_bars.run(make_decide())
