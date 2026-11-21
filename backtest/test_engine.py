import unittest
from backtest.engine import GridSim, buy_fills, sell_fills

# Small grid for hand-checking: levels 1.0 / 1.1 / 1.21, tick 0.01, $10 per entry,
# amounts to 2 decimals. $10 at 1.0 = 10.00 coins; $10 at 1.1 = 9.0909 -> 9.09.
LEVELS = [1.0, 1.1, 1.21]


def candle(o, h, l, c):
    return {'open': o, 'high': h, 'low': l, 'close': c}


def sim(cash, coins, fee=0.0, count=1, levels=LEVELS, min_amount=0.01):
    return GridSim(levels, 10, count, 2, min_amount, 0.01, fee, cash, coins)


class FillRuleTest(unittest.TestCase):

    def test_buy_needs_price_one_tick_below(self):
        self.assertFalse(buy_fills(1.0, 1.0, 0.01))      # touch only
        self.assertTrue(buy_fills(1.0, 0.99, 0.01))      # traded through

    def test_sell_needs_price_one_tick_above(self):
        self.assertFalse(sell_fills(1.1, 1.1, 0.01))
        self.assertTrue(sell_fills(1.1, 1.11, 0.01))


class RoundTripTest(unittest.TestCase):

    def test_long_round_trip_no_fee(self):
        s = sim(cash=100, coins=0)
        s.step(candle(1.05, 1.06, 1.04, 1.05))    # places long @1.0; short @1.1 has no coins
        self.assertEqual([(t['side'], t['entry_price'], t['amount']) for t in s.trades],
                         [('long', 1.0, 10.0)])
        s.step(candle(1.02, 1.03, 0.99, 1.0))     # 0.99 trades through 1.0: bought 10 @ 1.0
        self.assertAlmostEqual(s.cash, 90.0)
        self.assertAlmostEqual(s.coins, 10.0)
        s.step(candle(1.05, 1.11, 1.04, 1.1))     # 1.11 trades through 1.1: sold 10 @ 1.1
        self.assertEqual(len(s.completed), 1)
        self.assertAlmostEqual(s.completed[0]['profit'], 1.0)   # 10 x (1.1 - 1.0)
        self.assertAlmostEqual(s.cash, 101.0)
        r = s.report()
        self.assertEqual(r['round_trips'], 1)
        self.assertAlmostEqual(r['grid_profit'], 1.0)
        self.assertAlmostEqual(r['return_pct'], 1.0)     # 100 -> 101
        self.assertAlmostEqual(r['vs_hold_pct'], 1.0)    # holding cash only stays 100
        self.assertAlmostEqual(r['inventory_pnl'], 0.0)
        # volume: bought $10 + sold $11 = $21 over 3 minutes;
        # per 30 days = 21 x 43,200 minutes / 3 minutes = 302,400
        self.assertAlmostEqual(r['volume'], 21.0)
        self.assertAlmostEqual(r['volume_30d'], 302400.0)

    def test_touch_does_not_fill(self):
        s = sim(cash=100, coins=0)
        s.step(candle(1.05, 1.06, 1.04, 1.05))
        s.step(candle(1.02, 1.03, 1.0, 1.01))     # low exactly 1.0: not through
        self.assertEqual(s.trades[0]['status'], 'entry_open')
        self.assertAlmostEqual(s.cash, 100.0)

    def test_exit_not_in_same_minute_as_entry(self):
        s = sim(cash=100, coins=0)
        s.step(candle(1.05, 1.06, 1.04, 1.05))
        s.step(candle(1.05, 1.12, 0.99, 1.05))    # entry fills; exit only goes live after
        self.assertEqual(len(s.completed), 0)
        s.step(candle(1.05, 1.11, 1.04, 1.1))
        self.assertEqual(len(s.completed), 1)

    def test_fees(self):
        # entry fee 10 x 1.0 x 0.4% = 0.04; exit fee 11 x 0.4% = 0.044 -> profit 0.916
        s = sim(cash=100, coins=0, fee=0.004)
        s.step(candle(1.05, 1.06, 1.04, 1.05))
        s.step(candle(1.02, 1.03, 0.99, 1.0))
        s.step(candle(1.05, 1.11, 1.04, 1.1))
        self.assertAlmostEqual(s.completed[0]['profit'], 0.916)
        self.assertAlmostEqual(s.cash, 100.916)
        self.assertAlmostEqual(s.fees_paid, 0.084)

    def test_short_round_trip(self):
        # sell 9.09 @ 1.1 = 9.999, buy back @ 1.0 = 9.09 -> profit 0.909
        s = sim(cash=0, coins=20)
        s.step(candle(1.05, 1.06, 1.04, 1.05))    # long needs cash: skipped; short @1.1
        self.assertEqual([(t['side'], t['amount']) for t in s.trades], [('short', 9.09)])
        s.step(candle(1.05, 1.11, 1.04, 1.08))
        s.step(candle(1.05, 1.06, 0.99, 1.02))
        self.assertAlmostEqual(s.completed[0]['profit'], 0.909)
        self.assertAlmostEqual(s.coins, 20.0)
        self.assertAlmostEqual(s.cash, 0.909)


class MoneyTest(unittest.TestCase):

    def test_skips_entry_without_money(self):
        # levels 0.9 / 1.0 / 1.1, price 1.05, count 2 -> longs at 1.0 then 0.9.
        # $15 cash: 1.0 costs $10 (ok), 0.9 costs 11.11 x 0.9 = $10 -> only $5 left: skipped
        s = GridSim([0.9, 1.0, 1.1], 10, 2, 2, 0.01, 0.01, 0.0, 15, 0)
        s.step(candle(1.05, 1.06, 1.04, 1.05))
        longs = [t['entry_price'] for t in s.trades if t['side'] == 'long']
        self.assertEqual(longs, [1.0])
        self.assertEqual(s.skipped, 2)            # the 0.9 long and the 1.1 short (no coins)

    def test_coins_locked_in_exit_not_used_again(self):
        s = sim(cash=100, coins=0)
        s.step(candle(1.05, 1.06, 1.04, 1.05))
        s.step(candle(1.02, 1.03, 0.99, 1.0))     # now 10 coins, all for the exit sell
        self.assertAlmostEqual(s.free_coins(), 0.0)
        self.assertFalse(any(t['side'] == 'short' for t in s.trades))


class ReportTest(unittest.TestCase):

    def test_drawdown_and_out_of_range(self):
        # levels far above, nothing can be placed (min amount huge): just holds 10 coins.
        # equity 10, 20, 15, 18 -> worst drop from the 20 peak = 5/20 = 25%
        s = GridSim([5.0, 6.0, 7.0], 10, 1, 2, 1e9, 0.01, 0.0, 0, 10)
        for price in (1.0, 2.0, 1.5, 1.8):
            s.step(candle(price, price, price, price))
        r = s.report()
        self.assertAlmostEqual(r['max_drawdown_pct'], 25.0)
        self.assertAlmostEqual(r['out_of_range_pct'], 100.0)
        self.assertAlmostEqual(r['return_pct'], 80.0)        # 10 -> 18
        self.assertAlmostEqual(r['hold_return_pct'], 80.0)
        self.assertAlmostEqual(r['vs_hold_pct'], 0.0)
        self.assertEqual(r['round_trips'], 0)


if __name__ == '__main__':
    unittest.main()
