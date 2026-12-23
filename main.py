"""Solana 1H paper bot: regime-gated cross-sectional momentum rotation.

Protocol: agent-fun/bars-replay/v1 via the kit SDK vendored in vendor/.
The hello message opens the run, each batch carries one hourly bar per
symbol, and we answer with orders for that bar. Orders fill at the next
bar's open (1-bar latency), so every signal uses closes up to now only.

Strategy sketch (v1):
  * Bar 0: buy an equal slice of every priced symbol (98% gross), so a
    rally from the open is not missed while momentum history builds.
  * Every 12 bars: rank symbols by a volatility-normalised blend of
    6h/12h/24h log momentum plus distance above a 12h EMA, keep the
    top 3, weight them by a mild softmax, capped at the 25% weight cap.
  * Regime gate on the median symbol's 12h momentum: deeply negative
    means hold cash, mildly negative means only 30% gross, otherwise
    98% gross. Beating buy-and-hold in a falling 72h window mostly
    means not holding; in a rising window it means concentrating in
    the strongest names.
  * Targets are reached over as many bars as needed: sells go first
    and buys only spend cash already on hand, because a sell's
    proceeds never fund a buy in the same reply.

Deterministic, standard library only, no clock, no network, no random.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

REBALANCE_EVERY = 12        # bars between momentum rotations
TOP_N = 3                   # names held after a rotation
BULL_TOP_N = 5              # revision 2: broaden in a rising regime (below)
GROSS = 0.98                # target invested fraction in a healthy regime
# Revision 2: flat-regime gross 0.45 -> 0.30. On the dev window's rolling
# 72h slices the milder setting kept too much exposure through slow
# bleeds; 0.30 beat buy-and-hold on more slices with a shallower worst
# case, and the 12h rotation re-risks quickly if the regime turns up.
FLAT_GROSS = 0.30           # mildly negative regime
# Revision 2 tried a crash guard (exit all on a broad 3h drop); a rough
# local simulator liked it, but grade-local on the real harness did
# not: -4.24% with it vs -3.73% for v1, and conditioning it on an
# already-bearish 12h median (revision 3 draft) still graded -4.27%.
# It sold dips that recovered before the next rotation and paid the
# round-trip fees for the privilege, so revision 3 removes it: the
# 12h regime gate alone decides exposure. Drawdown headroom is ample
# (dev max drawdown ~5% against a 25% guardrail).
BEAR_MEDIAN_12H = -0.015    # median 12h log return below this: cash
FLAT_MEDIAN_12H = -0.003    # below this (but not bear): FLAT_GROSS
MIN_SCORE = -0.2            # a top name scoring below this is skipped
SOFTMAX_TEMP = 0.35         # how sharply score gaps tilt the weights
MAX_SLIPPAGE_BPS = 300      # refuse fills that gap >3% from the close
DUST_FRACTION = 0.004       # ignore target gaps under 0.4% of equity

history = {}   # symbol -> list of closes (ints, price_scale units)
target = None  # symbol -> target weight of equity, or None before bar 0
bars_seen = 0


def log_momentum(closes, n):
    """Log return over the last n bars, or since the start if shorter."""
    if len(closes) < 2:
        return 0.0
    back = closes[-1 - n] if len(closes) > n else closes[0]
    return math.log(closes[-1] / back)


def ema(values, n):
    alpha = 2.0 / (n + 1)
    out = float(values[0])
    for v in values[1:]:
        out = alpha * v + (1.0 - alpha) * out
    return out


def score(symbol):
    """Vol-normalised momentum blend; ~1.0 means a strong, steady trend."""
    closes = history[symbol]
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(max(1, len(closes) - 24), len(closes))]
    vol = statistics.pstdev(rets) if len(rets) > 2 else 0.01
    vol = max(vol, 0.001)
    blend = 0.3 * log_momentum(closes, 6) + 0.5 * log_momentum(closes, 12) + 0.2 * log_momentum(closes, 24)
    trend = math.log(closes[-1] / ema(closes[-24:], 12))
    return blend / (vol * math.sqrt(12)) + 0.15 * trend / vol


def rotation_target(state):
    """Fresh target weights from the current ranking and regime."""
    symbols = [s for s in history if len(history[s]) >= 2]
    if not symbols:
        return {}
    median_12h = statistics.median(log_momentum(history[s], 12) for s in symbols)
    if median_12h < BEAR_MEDIAN_12H:
        return {}
    gross = FLAT_GROSS if median_12h < FLAT_MEDIAN_12H else GROSS
    ranked = sorted(symbols, key=lambda s: (-score(s), s))
    # Revision 2: with a 25% per-name cap, top-3 can only reach 75%
    # gross, which structurally trails buy-and-hold in a broad rally.
    # When the median 12h momentum is positive, hold the top 5 instead
    # so gross can approach GROSS; concentration is for flat tape.
    top_n = BULL_TOP_N if median_12h > 0 else TOP_N
    picks = [s for s in ranked[:top_n] if score(s) > MIN_SCORE]
    if not picks:
        return {}
    cap = state.hello["caps"]["max_weight_bps"] / 10000.0
    weights = {s: math.exp(SOFTMAX_TEMP * score(s)) for s in picks}
    total = sum(weights.values())
    return {s: min(cap, gross * weights[s] / total) for s in picks}


def orders_toward_target(state):
    """Sell overweight names, then buy underweight ones with cash on hand."""
    equity = state.equity
    if equity <= 0:
        return []
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    orders = []
    held_value = {}
    for symbol, holding in state.positions.items():
        held_value[symbol] = state.value(symbol, holding.qty)
    # Sells first: trim anything above its target weight.
    for symbol in sorted(held_value):
        want = int(target.get(symbol, 0.0) * equity)
        excess = held_value[symbol] - want
        if excess <= DUST_FRACTION * equity or held_value[symbol] <= 0:
            continue
        qty = state.positions[symbol].qty
        sell_qty = qty if want == 0 else qty * excess // held_value[symbol]
        if sell_qty > 0:
            orders.append({"side": "sell", "symbol": symbol, "qty": sell_qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
    # Buys: only cash already settled can be spent this bar.
    cash = state.cash
    for symbol in sorted(target):
        want = int(target[symbol] * equity)
        gap = want - held_value.get(symbol, 0)
        if gap <= DUST_FRACTION * equity:
            continue
        spend = min(gap, cash, state.weight_room(symbol))
        if spend >= min_notional:
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": spend,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            cash -= spend
    return orders[: state.hello["caps"]["max_orders_per_bar"]]


def on_batch(state, batch):
    global target, bars_seen
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []
    bars_seen += 1
    if target is None:
        priced = [s["symbol"] for s in state.hello["symbols"] if state.close(s["symbol"]) is not None]
        if not priced:
            return []
        target = {s: GROSS / len(priced) for s in priced}
    elif (bars_seen - 1) % REBALANCE_EVERY == 0:
        target = rotation_target(state)
    return orders_toward_target(state)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
