"""Grid backtest: replays 1-minute candles through the SAME grid logic the
live bot uses (geometric levels, plan_entries, count, neutral mode).

Each candle is one bot cycle (the live bot checks every 60 s):
  1. Fills: orders that were live during this minute fill only if the price
     traded THROUGH them by at least one tick (a touch is not enough: a candle
     can't show whether we were first in line at that price).
     A buy at p fills if the low  <= p - tick.
     A sell at p fills if the high >= p + tick.
     An entry that fills gets its exit now; that exit can fill from the NEXT
     minute on (the live bot places it after it sees the fill). Each trade is
     looked at once per minute, so an entry and its exit never fill together.
  2. Entries: at the close, plan_entries() decides which entries to place or
     cancel, exactly like the live bot. No money for one -> it's skipped
     (counted), like the live bot's "not enough funds".

Money: `cash` (USD/USDC) and `coins`. Maker fee on every fill, taken in cash.
"""
from grid import plan_entries, order_amount

MINUTES_30D = 30 * 24 * 60


def buy_fills(price, low, tick):
    return low <= price - tick + 1e-12


def sell_fills(price, high, tick):
    return high >= price + tick - 1e-12


class GridSim:
    def __init__(self, levels, usd_per_entry, count, amount_decimals, min_amount,
                 tick, maker_fee, cash, coins):
        self.levels = levels
        self.usd = usd_per_entry
        self.count = count
        self.amount_decimals = amount_decimals
        self.min_amount = min_amount
        self.tick = tick
        self.fee = maker_fee
        self.cash = float(cash)
        self.coins = float(coins)
        self.start_cash, self.start_coins = self.cash, self.coins
        self.trades = []            # same dicts as the live bot
        self.completed = []         # one dict per finished round trip
        self.fees_paid = 0.0
        self.volume = 0.0           # USD value of every fill (entries + exits): counts for fee tiers
        self.skipped = 0            # entries not placed for lack of money
        self.candles = 0
        self.out_of_range = 0
        self.start_price = None
        self.last_price = None
        self.peak = None
        self.max_drawdown = 0.0     # worst drop from a peak, as a fraction (0.12 = 12%)

    # ---------- money ----------

    def free_cash(self):
        """Cash not promised to an open buy (long entries and short exits)."""
        locked = sum(t['amount'] * t['entry_price'] for t in self.trades
                     if t['side'] == 'long' and t['status'] == 'entry_open')
        locked += sum(t['amount'] * t['exit_price'] for t in self.trades
                      if t['side'] == 'short' and t['status'] == 'exit_open')
        return self.cash - locked

    def free_coins(self):
        """Coins not promised to an open sell (short entries and long exits)."""
        locked = sum(t['amount'] for t in self.trades
                     if (t['side'] == 'short' and t['status'] == 'entry_open')
                     or (t['side'] == 'long' and t['status'] == 'exit_open'))
        return self.coins - locked

    def buy(self, amount, price):
        cost = amount * price
        self.volume += cost
        self.cash -= cost + cost * self.fee
        self.coins += amount
        self.fees_paid += cost * self.fee
        return cost * self.fee

    def sell(self, amount, price):
        value = amount * price
        self.volume += value
        self.cash += value - value * self.fee
        self.coins -= amount
        self.fees_paid += value * self.fee
        return value * self.fee

    def equity(self, price):
        return self.cash + self.coins * price

    def hold_equity(self, price):
        """Same starting money, never traded."""
        return self.start_cash + self.start_coins * price

    # ---------- one minute ----------

    def step(self, candle, time=None):
        """candle: dict with open/high/low/close (numbers)."""
        high, low, close = candle['high'], candle['low'], candle['close']
        if self.start_price is None:
            self.start_price = candle['open']
        self.candles += 1
        self.fill_orders(high, low, time)
        self.place_entries(close)
        if close < self.levels[0] or close > self.levels[-1]:
            self.out_of_range += 1
        self.last_price = close
        value = self.equity(close)
        if self.peak is None or value > self.peak:
            self.peak = value
        elif self.peak > 0:
            self.max_drawdown = max(self.max_drawdown, (self.peak - value) / self.peak)

    def fill_orders(self, high, low, time):
        for t in list(self.trades):
            if t['status'] == 'entry_open':
                if t['side'] == 'long' and buy_fills(t['entry_price'], low, self.tick):
                    t['entry_fee'] = self.buy(t['amount'], t['entry_price'])
                    t['status'] = 'exit_open'           # its exit can fill from next minute
                elif t['side'] == 'short' and sell_fills(t['entry_price'], high, self.tick):
                    t['entry_fee'] = self.sell(t['amount'], t['entry_price'])
                    t['status'] = 'exit_open'
            elif t['status'] == 'exit_open':
                if t['side'] == 'long' and sell_fills(t['exit_price'], high, self.tick):
                    exit_fee = self.sell(t['amount'], t['exit_price'])
                    self.finish(t, exit_fee, time)
                elif t['side'] == 'short' and buy_fills(t['exit_price'], low, self.tick):
                    exit_fee = self.buy(t['amount'], t['exit_price'])
                    self.finish(t, exit_fee, time)

    def finish(self, t, exit_fee, time):
        """Same profit formula as the live bot's TRADE DONE."""
        entry_value = t['amount'] * t['entry_price']
        exit_value = t['amount'] * t['exit_price']
        fees = t['entry_fee'] + exit_fee
        if t['side'] == 'long':
            profit = exit_value - entry_value - fees
        else:
            profit = entry_value - exit_value - fees
        self.completed.append({'time': time, 'side': t['side'], 'entry_price': t['entry_price'],
                               'exit_price': t['exit_price'], 'amount': t['amount'],
                               'fees': fees, 'profit': profit})
        self.trades.remove(t)

    def place_entries(self, price):
        plan = plan_entries(self.levels, price, self.trades, self.count)
        for t in plan['cancel']:
            self.trades.remove(t)
        for t in plan['place']:
            try:
                t['amount'] = order_amount(self.usd, t['entry_price'], self.amount_decimals,
                                           self.min_amount)
            except ValueError:
                self.skipped += 1
                continue
            if t['side'] == 'long':
                enough = self.free_cash() >= t['amount'] * t['entry_price'] * (1 + self.fee)
            else:
                enough = self.free_coins() >= t['amount']
            if not enough:
                self.skipped += 1
                continue
            self.trades.append(t)

    # ---------- results ----------

    def report(self):
        price = self.last_price
        start_value = self.start_cash + self.start_coins * self.start_price
        end_value = self.equity(price)
        hold_value = self.hold_equity(price)
        grid_profit = sum(c['profit'] for c in self.completed)
        return {
            'candles': self.candles,
            'round_trips': len(self.completed),
            'grid_profit': grid_profit,                     # from finished round trips
            'inventory_pnl': end_value - start_value - grid_profit,   # everything else
            'fees': self.fees_paid,
            'volume': self.volume,
            # average per 30 days (exchanges rank fee tiers on the last 30 days)
            'volume_30d': self.volume / (self.candles / MINUTES_30D) if self.candles else 0.0,
            'start_value': start_value,
            'end_value': end_value,
            'hold_value': hold_value,
            'return_pct': (end_value / start_value - 1) * 100 if start_value else 0.0,
            'hold_return_pct': (hold_value / start_value - 1) * 100 if start_value else 0.0,
            'vs_hold_pct': (end_value - hold_value) / start_value * 100 if start_value else 0.0,
            'max_drawdown_pct': self.max_drawdown * 100,
            'out_of_range_pct': self.out_of_range / self.candles * 100 if self.candles else 0.0,
            'skipped_entries': self.skipped,
            'open_trades': len(self.trades),
        }
