import unittest
from backtest.sweep import levels_for_step, halves, run
from backtest.run_backtest import pick, parse

MARKET = {'price_decimals': 2, 'tick': 0.01, 'amount_decimals': 2, 'min_amount': 0.01}


class LevelsForStepTest(unittest.TestCase):

    def test_by_hand(self):
        # 100 / 1.21 = 82.64 up to 121; ln(1.4641) / ln(1.1) = 4 steps -> 5 levels
        self.assertEqual(levels_for_step(100, 10, 21, 2), [82.64, 90.91, 100.0, 110.0, 121.0])

    def test_tick_too_coarse_returns_none(self):
        # 0.2% steps around 1.0 at 2 decimals: 0.99, 0.99, 0.99, 1.0 ... merge
        self.assertIsNone(levels_for_step(1.0, 0.2, 1, 2))


class HelpersTest(unittest.TestCase):

    def test_halves(self):
        first, second = halves([1, 2, 3, 4, 5])
        self.assertEqual((first, second), ([1, 2], [3, 4, 5]))

    def test_run_funds_whole_range(self):
        # levels 1.0 / 1.1 / 1.21, start 1.05, $10: one long level below -> $10;
        # sells at 1.1 and 1.21 -> 10/1.1 + 10/1.21 = 17.3554 coins.
        # cash = 10 + 10 spare = 20; coins x 1.01
        candles = [{'ts_ms': 0, 'open': 1.05, 'high': 1.05, 'low': 1.05, 'close': 1.05}]
        s = run(candles, [1.0, 1.1, 1.21], MARKET, 10, 1, 0.0)
        self.assertAlmostEqual(s.start_cash, 20.0)
        self.assertAlmostEqual(s.start_coins, (10 / 1.1 + 10 / 1.21) * 1.01)

    def test_pick_best_vs_hold_at_fee(self):
        results = {(0.5, 0.0): ([], {'vs_hold_pct': 1.0}),
                   (1.0, 0.0): ([], {'vs_hold_pct': 3.0}),
                   (2.0, 0.0): ([], {'vs_hold_pct': 2.0}),
                   (2.0, 0.4): ([], {'vs_hold_pct': 9.0}),     # other fee: must be ignored
                   (0.2, None): None}                           # skipped step
        self.assertEqual(pick(results, 0.0), 1.0)

    def test_parse_options(self):
        path, opts = parse(['data.csv', '--steps', '0.5,1', '--range', '20', '--usd', '25',
                            '--count', '3', '--fees', '0'])
        self.assertEqual(path, 'data.csv')
        self.assertEqual(opts, {'steps': [0.5, 1.0], 'range': 20.0, 'usd': 25.0, 'count': 3,
                                'fees': [0.0]})


if __name__ == '__main__':
    unittest.main()
