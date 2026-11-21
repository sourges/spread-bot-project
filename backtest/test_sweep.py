import unittest
from backtest.sweep import levels_for_step, levels_between, halves, run
import contextlib
import io
from backtest.run_backtest import pick, parse, row_text, sweep, main as backtest_main
from backtest.compare_live import main as compare_main

MARKET = {'price_decimals': 2, 'tick': 0.01, 'amount_decimals': 2, 'min_amount': 0.01}


class LevelsForStepTest(unittest.TestCase):

    def test_by_hand(self):
        # 100 / 1.21 = 82.64 up to 121; ln(1.4641) / ln(1.1) = 4 steps -> 5 levels
        self.assertEqual(levels_for_step(100, 10, 21, 2), [82.64, 90.91, 100.0, 110.0, 121.0])

    def test_between_fixed_bounds(self):
        # 1.0 to 1.21 at 10%: ln(1.21) / ln(1.1) = 2 steps -> 3 levels
        self.assertEqual(levels_between(1.0, 1.21, 10, 2), [1.0, 1.1, 1.21])

    def test_uni_live_range_at_3_percent(self):
        # your live UNI grid: 2.516-16.816, 65 levels (3.01%). At 3%:
        # ln(16.816 / 2.516) / ln(1.03) = 64.27 -> 64 steps -> 65 levels, same ends
        levels = levels_between(2.516, 16.816, 3, 4)
        self.assertEqual(len(levels), 65)
        self.assertEqual((levels[0], levels[-1]), (2.516, 16.816))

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
                                'fees': [0.0], 'volume_target': None, 'lower': None,
                                'upper': None})

    def test_parse_fixed_range(self):
        _, opts = parse(['data.csv', '--lower', '2.516', '--upper', '16.816'])
        self.assertEqual((opts['lower'], opts['upper']), (2.516, 16.816))

    def test_fixed_range_same_levels_in_both_halves(self):
        # the two halves start at different prices (1.05 and 1.15); with --lower/--upper
        # both use 1.0 / 1.1 / 1.21, not a range around their own start
        def c(p):
            return {'ts_ms': 0, 'open': p, 'high': p, 'low': p, 'close': p}
        opts = {'steps': [10.0], 'range': 30.0, 'usd': 10, 'count': 1, 'fees': [0.0],
                'lower': 1.0, 'upper': 1.21}
        for candles in ([c(1.05)], [c(1.15)]):
            levels, _ = sweep(candles, MARKET, opts)[(10.0, 0.0)]
            self.assertEqual(levels, [1.0, 1.1, 1.21])

    def test_parse_volume_target(self):
        _, opts = parse(['data.csv', '--volume-target', '50000'])
        self.assertEqual(opts['volume_target'], 50000.0)

    def test_row_shows_30d_volume_and_tier(self):
        r = {'round_trips': 3, 'grid_profit': 1.0, 'inventory_pnl': 0.0, 'return_pct': 1.0,
             'hold_return_pct': 0.0, 'vs_hold_pct': 1.0, 'max_drawdown_pct': 0.0,
             'out_of_range_pct': 0.0, 'skipped_entries': 0, 'volume_30d': 60000.4}
        self.assertTrue(row_text(1.0, 0.0, 5, r).endswith(' 60000'))     # no target: no column
        self.assertTrue(row_text(1.0, 0.0, 5, r, volume_target=50000).endswith(' 60000  yes'))
        self.assertTrue(row_text(1.0, 0.0, 5, r, volume_target=70000).endswith(' 60000  no'))


class MissingFileTest(unittest.TestCase):

    def run_quiet(self, func, args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            func(args)                          # must not crash
        return out.getvalue()

    def test_backtest_missing_candles(self):
        out = self.run_quiet(backtest_main, ['nope_X_USD_1m.csv'])
        self.assertIn("File not found: nope_X_USD_market.json", out)

    def test_only_lower_given(self):
        out = self.run_quiet(backtest_main, ['x_1m.csv', '--lower', '2.5'])
        self.assertIn("Give both --lower and --upper", out)

    def test_lower_above_upper(self):
        out = self.run_quiet(backtest_main, ['x_1m.csv', '--lower', '3', '--upper', '2'])
        self.assertIn("--lower must be above 0 and below --upper", out)

    def test_compare_missing_live_csv(self):
        out = self.run_quiet(compare_main, ['nope_X_USD_1m.csv', 'nope_live.csv', '--start',
                                            '2026-01-01 00:00', '--end', '2026-01-02 00:00'])
        self.assertIn("File not found:", out)


if __name__ == '__main__':
    unittest.main()
