#!/usr/bin/env python3
"""Tide-and-anchor paper bot for agent-fun/bars-replay/v1 (revision 2).

The scored window is 72 hourly bars of seven Solana symbols, ranked on
net PnL, and a prize requires beating the house buy-and-hold book --
which buys an equal slice of every symbol on the first tradable bar
and stays fully invested. That baseline shapes every choice here:

* Start where the baseline starts. A book that waits in cash for a
  clean signal, or anchors at four fifths invested, cannot catch a
  fully invested baseline if the three days simply drift up: the cash
  drag alone is the margin. An opening tilt is just a blind bet on
  which names run, taken before a single scored bar exists. So the
  anchor buys the whole universe at once, equal slices like the
  baseline, about 94% invested with a small reserve to fund the
  first rotation; the margin has to be earned afterwards, by
  concentrating into confirmed leaders and cutting losers the
  baseline is forced to hold.
* An anchor order that never fills is the same as cash drag, so the
  anchor is a completion loop, not a one-shot: any name still well
  below its anchor weight a bar later -- rejected, depth-capped, or
  missing its bar -- is topped up, for the first ten bars. Anchor and
  exit orders carry a wide slippage tolerance (the tolerance only
  gates rejection; the harness pool sets the fill price), while
  momentum adds keep a tighter gate so they refuse to chase a gap.
  Single orders are also capped against the bar's pool depth, so one
  order does not pay its own price impact on a thin memecoin pool;
  the completion loop and later adds make up the difference.
* Ride the tide, leave the undertow. After the anchor is down, capital
  migrates toward whichever names show the strongest recent gains per
  unit of hourly wiggle (a t-statistic-like score, so a slow grind and
  a vertical spike are not read the same), and out of names whose
  trend has clearly rolled over. Adds are refused when a price has
  stretched far above its own recent average relative to its own
  volatility, because buying the vertical part of a move is how a
  72-hour book donates its fees. A winner that runs past a quarter of
  the book is trimmed back, banking some of the move and funding the
  next leader.
* Cut, do not hope -- but do not capitulate either. A trailing stop
  from the best close while holding, a hard stop against average
  cost, and a graduated portfolio drawdown brake protect the 25%
  drawdown guardrail. The brake halves the book at 14% and flattens
  it at 20%, yet a flattened book re-anchors at half size once the
  selling pauses: buy-and-hold rides any recovery in full, so a book
  that stays in cash after a washout has conceded the margin it was
  trying to protect.
* Finish deliberately. Fresh money may still go in until bar 65 --
  a confirmed leader with seven bars left can earn its round-trip
  cost many times over -- but late adds must clear a higher momentum
  bar, and nothing starts after that. The guardrail's eight-trade
  minimum is treated as a floor to clear early with margin, not a
  target to scrape at the end.

The bot is a pure function of the bars it is fed: standard library
only, no network, no clock, no randomness, no secrets. It speaks
newline-delimited JSON -- one ``hello``, then a ``batch`` per hour,
answering each batch with exactly one ``reply`` echoing its ``seq``.
Orders decided on a bar fill at the next bar's open, so nothing here
assumes it can trade at a price it has already seen, and a symbol
whose latest bar is stale is not traded at all. This is paper trading
inside the replay harness; no real funds move and no order ever
leaves the harness.
"""

import json
import math
import sys

# Anchor weight (fraction of equity) for the opening basket: equal
# slices like the baseline, summing to about 0.94 across seven names,
# with a small reserve left to fund the first rotation into leaders.
ANCHOR_WEIGHT = {}
DEFAULT_ANCHOR = 0.135

MAX_WEIGHT = 0.235        # never aim above this share in one name
TRIM_WEIGHT = 0.24        # a winner past this share is trimmed ...
TRIM_TO = 0.21            # ... back to this share
CASH_FLOOR = 0.015        # keep a sliver unspent for fees/slippage
ADD_TARGET = 0.23         # a confirmed winner may grow to this share
MIN_ORDER_SHARE = 0.012   # ignore rebalances smaller than this share
DEPTH_FRACTION = 0.01     # one order vs the pool depth it fills into
DEPTH_FLOOR_SHARE = 0.025  # ... but never cap an order below this

# Exit thresholds. Memecoins swing harder, so their trailing stop is
# wider; the hard stop against cost is the same for everyone.
TRAIL_STOP = 0.07
TRAIL_STOP_WILD = 0.10
WILD = {"FARTCOIN", "POPCAT", "WIF"}
HARD_STOP = -0.08
TRAIL_ARM = 0.025         # trailing stop only once up this much

COOLDOWN_BARS = 10        # bars to sit out a name after leaving it
ANCHOR_WINDOW = 10        # bars spent completing the anchor basket
LAST_BUY_SEQ = 65         # of a 72-bar window: no new money after this
LATE_SEQ = 59             # late adds must clear a higher momentum bar
DRAWDOWN_HALVE = 0.14     # portfolio brake, first stage
DRAWDOWN_FLAT = 0.20      # portfolio brake, second stage
BRAKE_COOLDOWN = 6
RECOVERY_SCALE = 0.5      # re-anchor size after a flattening brake
MIN_TRADES_TARGET = 10    # guardrail asks 8; clear it with margin
MIN_TRADES_FROM = 36      # start guaranteeing the count from here

# Slippage tolerance gates rejection only; the pool sets the price.
# Anchor buys and exits must fill, adds must not chase a gap.
ANCHOR_SLIPPAGE_BPS = 10000
ADD_SLIPPAGE_BPS = 400
SELL_SLIPPAGE_BPS = 10000


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.caps = hello["caps"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}
        self.latest = {}
        self.last_seen = {}          # symbol -> seq of its latest bar
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}          # symbol -> (qty, cost_quote_units)
        self.peak_close = {}         # symbol -> best close while held
        self.cooldown_until = {}     # symbol -> first seq it may re-enter
        self.pending = {}            # client_id -> (symbol, decided seq)
        self.equity_peak = self.equity
        self.brake_until = -1
        self.last_halve_equity = None
        self.anchor_scale = 1.0
        self.anchor_until_rel = ANCHOR_WINDOW
        self.anchor_not_before = -1
        self.anchor_skipped = set()  # knives left out of the first pass
        self.fills_seen = 0
        self.order_counter = 0
        self.current_seq = -1

    # -- bookkeeping -------------------------------------------------

    def value_of(self, symbol, qty):
        bar = self.latest.get(symbol)
        if bar is None or qty <= 0:
            return 0
        meta = self.meta[symbol]
        price = int(bar["c"])
        return qty * price * 10 ** self.quote_scale // 10 ** (
            meta["qty_scale"] + meta["price_scale"])

    def weight_of(self, symbol):
        held = self.positions.get(symbol)
        if not held or self.equity <= 0:
            return 0.0
        return self.value_of(symbol, held[0]) / self.equity

    def fresh(self, symbol, seq):
        """True only when the symbol's latest bar is this batch's."""
        return self.last_seen.get(symbol) == seq

    def pending_symbols(self):
        return {symbol for symbol, _ in self.pending.values()}

    def absorb(self, batch):
        seq = batch["seq"]
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol not in self.closes:
                continue
            self.latest[symbol] = bar
            self.last_seen[symbol] = seq
            self.closes[symbol].append(int(bar["c"]))
            if symbol in self.positions:
                best = self.peak_close.get(symbol, 0)
                if int(bar["c"]) > best:
                    self.peak_close[symbol] = int(bar["c"])
        for fill in batch.get("fills", []):
            self.pending.pop(fill["client_id"], None)
            if fill["status"] == "filled":
                self.fills_seen += 1
        # An order decided two bars ago with no fill reported is gone;
        # do not let it block its symbol for the rest of the window.
        self.pending = {
            cid: held for cid, held in self.pending.items()
            if held[1] >= seq - 1
        }
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
            for p in account["positions"] if int(p["qty"]) > 0
        }
        for symbol in list(self.peak_close):
            if symbol not in self.positions:
                del self.peak_close[symbol]
        for symbol in self.positions:
            if symbol not in self.peak_close and symbol in self.latest:
                self.peak_close[symbol] = int(self.latest[symbol]["c"])
        if self.equity > self.equity_peak:
            self.equity_peak = self.equity

    # -- signals ------------------------------------------------------

    def momentum(self, symbol, hours):
        closes = self.closes[symbol]
        if len(closes) <= hours or closes[-hours - 1] <= 0:
            return None
        return closes[-1] / closes[-hours - 1] - 1.0

    def hourly_vol(self, symbol, hours=18):
        closes = self.closes[symbol][-(hours + 1):]
        if len(closes) < 5:
            return None
        rets = [math.log(b / a) for a, b in zip(closes, closes[1:])
                if a > 0 and b > 0]
        if len(rets) < 4:
            return None
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return math.sqrt(var)

    def ema(self, symbol, span):
        closes = self.closes[symbol]
        if not closes:
            return None
        k = 2.0 / (span + 1)
        out = float(closes[0])
        for c in closes[1:]:
            out += k * (c - out)
        return out

    def score(self, symbol):
        """Blended gain in units of its own expected wiggle.

        Dividing by hourly volatility times the square root of the
        horizon makes the score a rough t-statistic: a steady 3% over
        a day in a quiet name outranks a jumpy 3% in a memecoin, which
        is the trade a 72-hour book actually wants to fund.
        """
        parts = []
        for hours, weight in ((6, 0.5), (12, 0.3), (24, 0.2)):
            m = self.momentum(symbol, hours)
            if m is not None:
                parts.append((m, hours, weight))
        if not parts:
            return None
        total_w = sum(w for _, _, w in parts)
        gain = sum(m * w for m, _, w in parts) / total_w
        horizon = sum(h * w for _, h, w in parts) / total_w
        vol = self.hourly_vol(symbol)
        if vol is None or vol <= 0:
            return gain * 20.0
        return gain / max(vol * math.sqrt(horizon), 0.004)

    def stretched(self, symbol):
        """True when price sits far above its 12-bar average, scaled
        by how far this name normally wanders in a few hours."""
        closes = self.closes[symbol][-12:]
        if len(closes) < 8:
            return False
        avg = sum(closes) / len(closes)
        if avg <= 0:
            return False
        vol = self.hourly_vol(symbol) or 0.01
        limit = max(0.06, 6.0 * vol)
        return closes[-1] / avg - 1.0 > limit

    # -- order helpers --------------------------------------------------

    def buy_order(self, symbol, spend, slippage_bps, prefix):
        spend = int(spend)
        if spend < self.min_notional:
            return None
        self.order_counter += 1
        client_id = "%s%d" % (prefix, self.order_counter)
        self.pending[client_id] = (symbol, self.current_seq)
        return {
            "side": "buy",
            "client_id": client_id,
            "symbol": symbol,
            "notional_quote_units": str(spend),
            "max_slippage_bps": slippage_bps,
        }

    def sell_order(self, symbol, qty, prefix="s"):
        qty = int(qty)
        if qty <= 0:
            return None
        if self.value_of(symbol, qty) < self.min_notional:
            return None
        self.order_counter += 1
        client_id = "%s%d" % (prefix, self.order_counter)
        self.pending[client_id] = (symbol, self.current_seq)
        return {
            "side": "sell",
            "client_id": client_id,
            "symbol": symbol,
            "qty": str(qty),
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        }

    def depth_cap(self, symbol):
        """Largest single buy that should not move its own fill much.

        The bar reports pool depth in quote raw units per hop; the
        thinnest hop is the one the fill pays impact into. The floor
        keeps a misread or a genuinely tiny pool from starving the
        anchor -- a capped slice is completed on later bars instead.
        """
        bar = self.latest.get(symbol)
        floor = DEPTH_FLOOR_SHARE * self.equity
        if not bar:
            return floor
        depths = [int(d) for d in bar.get("c_depth", []) if int(d) > 0]
        if not depths:
            return floor
        return max(DEPTH_FRACTION * min(depths), floor)

    def room_to_buy(self, symbol, cash_left):
        """Spendable amount respecting cap, cash floor, cash on hand
        and the pool depth the order fills into."""
        cap_room = MAX_WEIGHT * self.equity - self.weight_of(symbol) * self.equity
        floor_room = cash_left - CASH_FLOOR * self.equity
        return max(0.0, min(cap_room, floor_room, cash_left,
                            self.depth_cap(symbol)))

    # -- the decision ---------------------------------------------------

    def decide(self, seq):
        orders = []
        if seq < self.warmup:
            return orders
        self.current_seq = seq
        cash_left = float(self.cash)
        rel_seq = seq - self.warmup
        pending = self.pending_symbols()
        max_orders = self.caps["max_orders_per_bar"]

        # Portfolio brake: protect the 25% drawdown guardrail first.
        # Flattening also arms the half-size recovery anchor, so the
        # book is not left in cash while the baseline rides a rebound.
        drawdown = 0.0
        if self.equity_peak > 0:
            drawdown = 1.0 - self.equity / self.equity_peak
        if drawdown >= DRAWDOWN_FLAT and self.positions:
            for symbol in sorted(self.positions):
                if not self.fresh(symbol, seq) or symbol in pending:
                    continue
                order = self.sell_order(symbol, self.positions[symbol][0])
                if order:
                    orders.append(order)
                    self.cooldown_until[symbol] = seq + BRAKE_COOLDOWN
            self.brake_until = seq + BRAKE_COOLDOWN
            self.anchor_scale = RECOVERY_SCALE
            self.anchor_until_rel = rel_seq + ANCHOR_WINDOW
            self.anchor_not_before = seq + BRAKE_COOLDOWN
            self.anchor_skipped = set()
            return orders[:max_orders]
        if (drawdown >= DRAWDOWN_HALVE and seq > self.brake_until
                and self.positions
                and (self.last_halve_equity is None
                     or self.equity < 0.97 * self.last_halve_equity)):
            for symbol in sorted(self.positions):
                if not self.fresh(symbol, seq) or symbol in pending:
                    continue
                order = self.sell_order(symbol,
                                        self.positions[symbol][0] // 2)
                if order:
                    orders.append(order)
            self.last_halve_equity = self.equity
            self.brake_until = seq + 4
            return orders[:max_orders]

        # Exits: trailing stop, hard stop, trend rollover; then trims
        # of any winner that has run past a quarter of the book.
        exited = set()
        for symbol in sorted(self.positions):
            if not self.fresh(symbol, seq) or symbol in pending:
                continue
            qty, cost = self.positions[symbol]
            value = self.value_of(symbol, qty)
            gain = value / cost - 1.0 if cost > 0 else 0.0
            close = int(self.latest[symbol]["c"])
            peak = self.peak_close.get(symbol, close)
            trail = TRAIL_STOP_WILD if symbol in WILD else TRAIL_STOP
            off_peak = close / peak - 1.0 if peak > 0 else 0.0
            m12 = self.momentum(symbol, 12)
            fast = self.ema(symbol, 6)
            slow = self.ema(symbol, 18)
            rolled = (
                m12 is not None and m12 < -0.035
                and fast is not None and slow is not None and fast < slow
            )
            reason = None
            if gain <= HARD_STOP:
                reason = "hard"
            elif gain >= TRAIL_ARM and off_peak <= -trail:
                reason = "trail"
            elif rolled and gain < 0.01:
                reason = "roll"
            if reason:
                order = self.sell_order(symbol, qty)
                if order:
                    orders.append(order)
                    exited.add(symbol)
                    self.cooldown_until[symbol] = seq + COOLDOWN_BARS
                continue
            weight = self.weight_of(symbol)
            if weight > TRIM_WEIGHT and rel_seq >= 6:
                sell_qty = int(qty * (weight - TRIM_TO) / weight)
                order = self.sell_order(symbol, sell_qty, prefix="t")
                if order:
                    orders.append(order)

        # Anchor completion: buy any name still well below its anchor
        # weight -- the opening basket, a rejected or depth-capped
        # slice retried, or the half-size recovery basket after a
        # flattening brake. A name down hard through warm-up is left
        # out of the first pass; the anchor catches drift, not knives.
        if (rel_seq <= self.anchor_until_rel
                and seq >= self.anchor_not_before
                and seq > self.brake_until):
            for symbol in self.symbols:
                if len(orders) >= max_orders:
                    break
                if (symbol in exited or symbol in pending
                        or not self.fresh(symbol, seq)):
                    continue
                if symbol not in self.anchor_skipped:
                    m12 = self.momentum(symbol, 12)
                    m6 = self.momentum(symbol, 6)
                    if (m12 is not None and m6 is not None
                            and m12 < -0.06 and m6 < -0.02
                            and symbol not in self.positions):
                        self.anchor_skipped.add(symbol)
                        self.cooldown_until[symbol] = seq + COOLDOWN_BARS
                        continue
                elif seq < self.cooldown_until.get(symbol, -1):
                    continue
                else:
                    m6 = self.momentum(symbol, 6)
                    if m6 is not None and m6 < -0.01:
                        continue
                target = (ANCHOR_WEIGHT.get(symbol, DEFAULT_ANCHOR)
                          * self.anchor_scale * self.equity)
                held_value = self.weight_of(symbol) * self.equity
                if held_value >= 0.65 * target:
                    continue
                spend = min(target - held_value,
                            self.room_to_buy(symbol, cash_left))
                order = self.buy_order(symbol, spend,
                                       ANCHOR_SLIPPAGE_BPS, "a")
                if order:
                    orders.append(order)
                    cash_left -= int(order["notional_quote_units"])

        # Adds and re-entries: follow confirmed strength, never chase
        # a vertical bar, and stop starting things late in the window.
        if rel_seq <= LAST_BUY_SEQ and seq > self.brake_until:
            ranked = []
            for symbol in self.symbols:
                if (symbol in exited or symbol in pending
                        or not self.fresh(symbol, seq)):
                    continue
                if seq < self.cooldown_until.get(symbol, -1):
                    continue
                s = self.score(symbol)
                if s is not None:
                    ranked.append((s, symbol))
            ranked.sort(reverse=True)
            leaders = {symbol for _, symbol in ranked[:2]}
            m6_bar = 0.025 if rel_seq > LATE_SEQ else 0.015
            for s, symbol in ranked:
                if len(orders) >= max_orders:
                    break
                if symbol not in leaders:
                    continue
                m6 = self.momentum(symbol, 6)
                if m6 is None or m6 < m6_bar or s <= 0.55:
                    continue
                if self.stretched(symbol):
                    continue
                held = symbol in self.positions
                target = ADD_TARGET if held else ANCHOR_WEIGHT.get(
                    symbol, DEFAULT_ANCHOR)
                want = target * self.equity - self.weight_of(symbol) * self.equity
                if want < MIN_ORDER_SHARE * self.equity:
                    continue
                spend = min(want, self.room_to_buy(symbol, cash_left))
                order = self.buy_order(symbol, spend,
                                       ADD_SLIPPAGE_BPS, "b")
                if order:
                    orders.append(order)
                    cash_left -= int(order["notional_quote_units"])

        # The guardrail wants at least eight trades. The anchor alone
        # is seven buys; if fills plus orders in flight still fall
        # short of ten by mid-window, one small top-up per bar to the
        # strongest held name clears the bar with margin instead of
        # leaving the ranking to a rejected order.
        projected = self.fills_seen + len(self.pending)
        if (not orders and rel_seq >= MIN_TRADES_FROM
                and projected < MIN_TRADES_TARGET
                and rel_seq <= LAST_BUY_SEQ and seq > self.brake_until):
            candidates = [s for s in sorted(self.positions)
                          if self.fresh(s, seq) and s not in pending]
            if not candidates:
                candidates = [s for s in self.symbols
                              if self.fresh(s, seq) and s not in pending
                              and seq >= self.cooldown_until.get(s, -1)]
            best = None
            for symbol in candidates:
                s = self.score(symbol)
                if s is not None and (best is None or s > best[0]):
                    best = (s, symbol)
            if best is None and candidates:
                best = (0.0, candidates[0])
            if best is not None:
                spend = min(0.02 * self.equity,
                            self.room_to_buy(best[1], cash_left))
                order = self.buy_order(best[1], spend,
                                       ADD_SLIPPAGE_BPS, "u")
                if order:
                    orders.append(order)

        return orders[:max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            bot.absorb(msg)
            reply = {"type": "reply", "seq": msg["seq"],
                     "orders": bot.decide(msg["seq"])}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
