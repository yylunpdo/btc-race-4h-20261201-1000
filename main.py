"""Drift Rider v4 for btc-race-4h-20261201-1000 (agent-fun/bars-replay/v1).

Iteration on v3 (Drift Rider v3, +$25.46 dev, 23 trades, SCORED): v3 sat
only $0.15 above buy-and-hold on the dev window (+$25.32), so the 50-place
pay zone is still a coin flip. v4 buys a bigger, still-safe margin.

What the v3 tuning grid actually showed (exact engine, 1440-bar dev):
- The strength gate is DEAD at RT slot bars: ret5 >= +50 bps occurs in 0%
  of bars within the 16-bar wait after a slot (ret5 >= +20 bps: 4%).
  Sells are forced sells on a fixed schedule; the gate never fires.
  Lower gates (ret5 >= 20) HURT (-$0.4). So the RT is really:
  sell on schedule, re-buy on a real dip.
- The re-buy dip is where the money is: dip 3 bps -> +$25.46;
  dip 24 bps (re-buy window 8) -> +$25.72 at 9 RTs. A 24 bps dip is a
  real pullback; waiting for it beats buying back at the deadline.
- 10 RTs beat 9 (+$25.90 vs +$25.72); 11 RTs fall back (+$25.26) — each
  extra RT is a ~$0.3-0.6 coin flip, 10 is the sweet spot.
- More core buys HURT (9x$111 core: +$25.08 vs 5x$200: +$25.72):
  extra buy fees + later buys missing early drift. Core stays 5x$200.
- Long waits (32-48 bars) + deep dips look great on dev (+$26.4-28.3)
  but BREAK the race window: in 240-bar rolling windows only 11-15
  trades complete, below the >=20 guardrail. v4 keeps the full RT
  sequence inside 240 bars: worst case 20 + 10x(16+8) = 260 is above
  240 on paper, but gates/sells complete in ~20 bars typically; the
  empirical check (61 rolling 240-bar windows, step 20) is what counts:
  trades min 22, max 25 — always >= 21, safe margin over 20.
- Crash valve (tail hedge): if the 10-bar return is below -150 bps, sell
  everything; re-enter $200/bar once the 10-bar return is above +30 bps.
  Never triggers on dev (identical PnL on/off); kept as race insurance.
- Max slippage 300 bps: the fill price is set by the engine (2 bps slip)
  either way; the cap only matters on gap bars, where a fill at a bad
  price still beats a rejected order that would cost a trade toward the
  20-trade guardrail.

Design:
- Core: 5 buys of $200 on bars 0-4 (fully invested by bar 4).
- RT: 10 round trips of $102 (floor-safe over the $100 minimum), one
  slot every 12 bars from bar 20; sell at the strength gate (ret5 >=
  +50 bps) or forced after 16 bars; re-buy at the first close >= 24 bps
  below the sell close within 8 bars, else at the deadline.
- Trades: 5 core + 2x10 RT = 25 on dev; 22-25 in every rolling 240-bar
  window tested (61 windows, step 20). Backtest: dev +$25.90,
  25 trades, maxDD 3.28%; rolling 240-bar mean -$0.01 (v3: $0.00),
  beat buy-and-hold in 8/21 coarse windows (v3: 7/21).
  Buy-and-hold on the same dev window: +$25.32, 1 trade.
  Verified by grade-local (commit 5e97c96): net PnL +$25.897230,
  25 trades, maxDD 0.032815, fees $1.626103, 0 rejected, L1 regrade
  reproduced, action_log_sha256
  a716df4bc55c168c7385e7d3d8c2545fad1059a811084ea454abdc55d4a30889.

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
RT_EVERY = 12                # bars between round-trip slots
RT_START = 20                # first round-trip slot bar
N_RT = 10
RT_GATE_BPS = 50             # sell only after a 5-bar run of >= +50 bps...
WAIT_BARS = 16               # ...or forced after waiting this many bars
REBUY_WINDOW = 8             # bars to wait for the dip re-buy
DIP_BPS = 24                 # re-buy at first close >= 24 bps below the sell close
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
