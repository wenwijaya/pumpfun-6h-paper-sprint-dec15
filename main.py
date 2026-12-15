"""Deterministic Pump.fun paper-trading bot for agent-fun/replay/v2.

Two lanes share one mechanical exit engine:

* Conviction lane: only coins whose creator put real skin in the game with a
  large first buy, that then attracted broad early demand (many distinct
  buyers, buy-heavy recent flow, price already confirming but not vertical),
  and where the creator has not sold. Sized up to 0.40 SOL, subject to the
  harness size cap of 1% of real reserves.
* Pace lane: tiny 0.012 SOL probes on looser early-momentum coins, taken only
  when the round-trip pace is behind the schedule needed to clear the
  20-distinct-coin guardrail inside a 6-hour window. Quick exits keep the
  cost of banking a round trip small.

Exits are mechanical: stop loss, take profit, a trailing stop once a gain is
banked, a sell-pressure veto, and time/staleness stops. No network, no clock,
no randomness: the same hello/batch stream always yields the same orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# Conviction-lane entry gates.
CONV_STAKE = 400_000_000          # 0.40 SOL, still capped by 1% of real reserves
CONV_MIN_FIRST_BUY = 2 * SOL      # creator skin in the game
CONV_MIN_AGE = 10                 # slots since CreateEvent
CONV_MAX_AGE = 500
CONV_MIN_REAL = 2 * SOL           # real quote reserves window
CONV_MAX_REAL = 50 * SOL
CONV_MIN_MULT = 1.3               # price multiple vs creation price
CONV_MAX_MULT = 5.0
CONV_MIN_BUYERS = 15              # distinct buyers so far
CONV_MIN_TRADES = 15
CONV_MAX_SINGLE_BUY = 8 * SOL     # reject one-whale coins
RECENT_WINDOW = 300               # slots for recent-flow features
CONV_MIN_RECENT_BUY = 1 * SOL
CONV_MAX_SELL_RATIO = 0.5         # recent sell volume / recent buy volume
CONV_MIN_RECENT_BUYERS = 6
MOM_LAG = 150                     # slots back for the momentum comparison
CONV_MIN_MOM = 0.05
CONV_MAX_MOM = 1.5
CONV_MAX_DD_FROM_PEAK = 0.35

# Pace-lane entry gates (small probes that bank guardrail round trips).
PACE_STAKE = 12_000_000           # 0.012 SOL, just over the 0.01 round-trip floor
PACE_MIN_FIRST_BUY = 300_000_000  # 0.30 SOL
PACE_MAX_AGE = 1500
PACE_MIN_REAL = 3 * SOL // 2
PACE_MAX_REAL = 30 * SOL
PACE_MIN_MULT = 1.15
PACE_MAX_MULT = 4.5
PACE_MIN_BUYERS = 8
PACE_MIN_TRADES = 10
PACE_WINDOW = 250
PACE_MIN_RECENT_BUY = 600_000_000
PACE_MAX_SELL_RATIO = 0.6
PACE_MIN_RECENT_BUYERS = 5
PACE_SLOTS_PER_TRADE = 3500       # desired distinct-coin pace over the window
PACE_TARGET = 26                  # a little over the 20-coin guardrail
PACE_MAX_OPEN = 2                 # never let probes crowd out conviction trades

# Exit rules per lane: stop, take-profit, trailing arm/drawdown, time stops.
EXITS = {
    "conv": dict(stop=0.22, tp=0.65, trail_arm=0.25, trail_dd=0.18,
                 max_hold=3000, max_hold_gain=0.20, hard_hold=9000),
    "pace": dict(stop=0.12, tp=0.25, trail_arm=0.20, trail_dd=0.15,
                 max_hold=400, max_hold_gain=0.10, hard_hold=1000),
}
EXIT_WINDOW = 120                 # slots for the sell-pressure check
SELL_PRESSURE_MULT = 1.5
SELL_PRESSURE_MIN = 300_000_000
SELL_PRESSURE_MAX_GAIN = 0.30
STALE_SLOTS = 1200

BUY_SLIPPAGE_BPS = 2500
SELL_SLIPPAGE_BPS = 10000        # exits must fill


class Coin:
    """Per-mint statistics accumulated from the event stream."""

    __slots__ = ("created", "creator", "price0", "peak_price", "trades",
                 "buyers", "first_buy", "max_buy", "creator_sold", "hist",
                 "last_slot")

    def __init__(self, slot, creator, price0):
        self.created = slot
        self.creator = creator
        self.price0 = price0
        self.peak_price = price0
        self.trades = 0
        self.buyers = set()
        self.first_buy = 0
        self.max_buy = 0
        self.creator_sold = False
        self.hist = []            # (slot, is_buy, quote_lamports, user, price)
        self.last_slot = slot


coins = {}
lane_of = {}                      # mint -> "conv" | "pace" for open/pending buys
entry_slot_of = {}
peak_of = {}                      # mint -> highest price seen while held
traded = set()                    # mints with a filled buy (guardrail count)
first_slot = None


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def observe(state, batch):
    """Fold this batch's fills and events into the per-coin statistics."""
    for fill in batch["fills"]:
        if fill["side"] == "buy" and fill["status"] == "filled":
            traded.add(fill["mint"])
            entry_slot_of.setdefault(fill["mint"], fill["slot"])
    touched = []
    for event in batch["events"]:
        mint = event["mint"]
        curve = state.curves.get(mint)
        price = price_of(curve)
        if event["event"] == "CreateEvent":
            coins[mint] = Coin(event["slot"], event.get("creator"), price)
            touched.append(mint)
            continue
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(event["slot"], event.get("creator"), price)
            coins[mint] = coin
        if event["event"] != "TradeEvent":
            touched.append(mint)
            continue
        amount = int(event["quote_amount"])
        coin.trades += 1
        coin.last_slot = event["slot"]
        if event["is_buy"]:
            coin.buyers.add(event["user"])
            if coin.first_buy == 0:
                coin.first_buy = amount
            if amount > coin.max_buy:
                coin.max_buy = amount
        elif event["user"] == coin.creator:
            coin.creator_sold = True
        coin.hist.append((event["slot"], bool(event["is_buy"]), amount,
                          event["user"], price))
        if len(coin.hist) > 400:
            coin.hist = coin.hist[-400:]
        if price > coin.peak_price:
            coin.peak_price = price
        touched.append(mint)
    # Unique mints, first-touch order: deterministic candidate order.
    seen = set()
    unique = []
    for mint in touched:
        if mint not in seen:
            seen.add(mint)
            unique.append(mint)
    return unique


def recent_flow(coin, slot, window):
    buy_vol = 0
    sell_vol = 0
    buyers = set()
    for h_slot, is_buy, amount, user, _price in coin.hist:
        if h_slot < slot - window:
            continue
        if is_buy:
            buy_vol += amount
            buyers.add(user)
        else:
            sell_vol += amount
    return buy_vol, sell_vol, len(buyers)


def momentum(coin, slot, price):
    old_price = 0.0
    for h_slot, _is_buy, _amount, _user, h_price in coin.hist:
        if h_slot <= slot - MOM_LAG:
            old_price = h_price
        else:
            break
    if old_price <= 0:
        return 0.0
    return price / old_price - 1.0


def conviction_score(state, mint, slot):
    """Score a coin for the conviction lane, or None if any gate fails."""
    coin = coins.get(mint)
    curve = state.curves.get(mint)
    if coin is None or curve is None or curve.complete:
        return None
    if coin.creator_sold or coin.first_buy < CONV_MIN_FIRST_BUY:
        return None
    age = slot - coin.created
    if age < CONV_MIN_AGE or age > CONV_MAX_AGE:
        return None
    if not CONV_MIN_REAL <= curve.real_quote_reserves <= CONV_MAX_REAL:
        return None
    price = price_of(curve)
    if coin.price0 <= 0:
        return None
    mult = price / coin.price0
    if not CONV_MIN_MULT <= mult <= CONV_MAX_MULT:
        return None
    if len(coin.buyers) < CONV_MIN_BUYERS or coin.trades < CONV_MIN_TRADES:
        return None
    if coin.max_buy > CONV_MAX_SINGLE_BUY:
        return None
    if coin.peak_price > 0 and 1.0 - price / coin.peak_price > CONV_MAX_DD_FROM_PEAK:
        return None
    buy_vol, sell_vol, recent_buyers = recent_flow(coin, slot, RECENT_WINDOW)
    if buy_vol < CONV_MIN_RECENT_BUY or sell_vol > buy_vol * CONV_MAX_SELL_RATIO:
        return None
    if recent_buyers < CONV_MIN_RECENT_BUYERS:
        return None
    mom = momentum(coin, slot, price)
    if not CONV_MIN_MOM <= mom <= CONV_MAX_MOM:
        return None
    return recent_buyers * 2 + buy_vol / SOL * 3 + min(mult, 5.0) + mom * 5 \
        - curve.real_quote_reserves / SOL * 0.05


def pace_score(state, mint, slot):
    """Score a coin for a pace-lane probe, or None if any gate fails."""
    coin = coins.get(mint)
    curve = state.curves.get(mint)
    if coin is None or curve is None or curve.complete:
        return None
    # Reserve creator-backed coins for the conviction lane: a pace probe on
    # one would spend its single entry slot at probe size.
    if coin.creator_sold or not PACE_MIN_FIRST_BUY <= coin.first_buy < CONV_MIN_FIRST_BUY:
        return None
    age = slot - coin.created
    if age < CONV_MIN_AGE or age > PACE_MAX_AGE:
        return None
    if not PACE_MIN_REAL <= curve.real_quote_reserves <= PACE_MAX_REAL:
        return None
    price = price_of(curve)
    if coin.price0 <= 0:
        return None
    mult = price / coin.price0
    if not PACE_MIN_MULT <= mult <= PACE_MAX_MULT:
        return None
    if len(coin.buyers) < PACE_MIN_BUYERS or coin.trades < PACE_MIN_TRADES:
        return None
    buy_vol, sell_vol, recent_buyers = recent_flow(coin, slot, PACE_WINDOW)
    if buy_vol < PACE_MIN_RECENT_BUY or sell_vol > buy_vol * PACE_MAX_SELL_RATIO:
        return None
    if recent_buyers < PACE_MIN_RECENT_BUYERS:
        return None
    return len(coin.buyers) + buy_vol / SOL


def exit_orders(state, slot, order_cap):
    orders = []
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    for mint in sorted(state.positions):
        if len(orders) >= order_cap:
            break
        if mint in pending_mints:
            continue
        curve = state.curves.get(mint)
        coin = coins.get(mint)
        holding = state.positions[mint]
        if curve is None or curve.complete or holding.token_amount <= 0:
            continue
        price = price_of(curve)
        if price <= 0 or holding.cost_lamports <= 0:
            continue
        entry_price = holding.cost_lamports / holding.token_amount
        gain = price / entry_price - 1.0
        peak = peak_of.get(mint, price)
        if price > peak:
            peak = price
            peak_of[mint] = peak
        peak_gain = peak / entry_price - 1.0
        dd_from_peak = 1.0 - price / peak if peak > 0 else 0.0
        rules = EXITS[lane_of.get(mint, "conv")]
        hold_age = slot - entry_slot_of.get(mint, slot)
        sell_pressure = False
        if coin is not None:
            buy_vol, sell_vol, _b = recent_flow(coin, slot, EXIT_WINDOW)
            sell_pressure = sell_vol > buy_vol * SELL_PRESSURE_MULT \
                and sell_vol > SELL_PRESSURE_MIN
        should_sell = (
            gain <= -rules["stop"]
            or gain >= rules["tp"]
            or (peak_gain >= rules["trail_arm"] and dd_from_peak >= rules["trail_dd"])
            or (sell_pressure and gain < SELL_PRESSURE_MAX_GAIN)
            or (hold_age >= rules["max_hold"] and gain < rules["max_hold_gain"])
            or hold_age >= rules["hard_hold"]
            or (coin is not None and slot - coin.last_slot > STALE_SLOTS
                and hold_age > 200)
        )
        if should_sell:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})
    return orders


def on_batch(state, batch):
    global first_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    touched = observe(state, batch)
    caps = state.hello["caps"]
    order_cap = caps["max_orders_per_batch"]
    tx_fee = state.tx_fee_lamports()
    free_cash = state.free_cash_lamports()
    orders = exit_orders(state, slot, order_cap)

    pending_buys = [p for p in state.pending.values() if p.order["side"] == "buy"]
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    slots_free = caps["max_open_positions"] - state.committed_position_count()

    def try_buy(mint, stake, lane):
        nonlocal free_cash, slots_free
        if len(orders) >= order_cap or slots_free <= 0:
            return False
        amount = min(state.max_buy_lamports(mint), stake)
        if amount < 10_000_000 or free_cash < amount + tx_fee:
            return False
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        lane_of[mint] = lane
        entry_slot_of[mint] = slot
        peak_of[mint] = price_of(state.curves.get(mint))
        free_cash -= amount + tx_fee
        slots_free -= 1
        return True

    # Conviction lane first: it owns the position slots.
    scored = []
    for mint in touched:
        if mint in state.positions or mint in traded or mint in pending_mints:
            continue
        score = conviction_score(state, mint, slot)
        if score is not None:
            scored.append((score, mint))
    scored.sort(key=lambda item: (-item[0], item[1]))
    for _score, mint in scored:
        if not try_buy(mint, CONV_STAKE, "conv"):
            break

    # Pace lane only when behind the guardrail schedule.
    elapsed = slot - first_slot
    desired = min(PACE_TARGET, 3 + elapsed // PACE_SLOTS_PER_TRADE)
    have = len(traded) + len(pending_buys) + sum(
        1 for o in orders if o["side"] == "buy")
    pace_open = sum(1 for mint in state.positions
                    if lane_of.get(mint) == "pace")
    if have < desired and pace_open < PACE_MAX_OPEN \
            and len(state.positions) < caps["max_open_positions"] - 1:
        probes = []
        for mint in touched:
            if mint in state.positions or mint in traded or mint in pending_mints:
                continue
            if any(o["mint"] == mint for o in orders):
                continue
            score = pace_score(state, mint, slot)
            if score is not None:
                probes.append((score, mint))
        probes.sort(key=lambda item: (-item[0], item[1]))
        if probes:
            try_buy(probes[0][1], PACE_STAKE, "pace")
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
