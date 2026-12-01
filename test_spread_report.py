import contextlib
import io
import unittest
from datetime import datetime
from spread_report import parse_line, pair_trades, apr_apy, monthly, report, main


def t(when, side, price, amount):
    return {'time': datetime.strptime(when, '%Y-%m-%d %H:%M'), 'side': side,
            'price': price, 'amount': amount}


class ParseTest(unittest.TestCase):

    def test_real_line(self):
        # first line of your trades.txt
        line = "2026-09-30 21:31:31.923537 - buy, 0.9999, 10.0, OJWQUQ-K5QOQ-FOEMHQ\n"
        self.assertEqual(parse_line(line), {'time': datetime(2026, 9, 30, 21, 31, 31, 923537),
                                            'side': 'buy', 'price': 0.9999, 'amount': 10.0})

    def test_line_without_microseconds(self):
        self.assertEqual(parse_line("2026-10-01 08:00:00 - sell, 1.0, 5.0, X")['time'],
                         datetime(2026, 10, 1, 8, 0, 0))

    def test_junk_line(self):
        self.assertIsNone(parse_line("\n"))
        self.assertIsNone(parse_line("hello"))


class PairTest(unittest.TestCase):

    def test_your_first_trades(self):
        # from your log: 10 @ 0.9999 -> 1.0001: 10 x 0.0002 = 0.002
        #                100 @ 0.9999 -> 1.0:    100 x 0.0001 = 0.01
        lines = [t('2026-09-30 21:31', 'buy', 0.9999, 10.0),
                 t('2026-10-01 08:09', 'sell', 1.0001, 10.0),
                 t('2026-10-21 23:35', 'buy', 0.9999, 100.0),
                 t('2026-10-22 22:36', 'sell', 1.0, 100.0)]
        trips, skipped = pair_trades(lines)
        self.assertEqual(skipped, 0)
        self.assertEqual([round(x['profit'], 8) for x in trips], [0.002, 0.01])
        self.assertAlmostEqual(trips[1]['size'], 99.99)        # 100 x 0.9999

    def test_unmatched_lines_are_skipped(self):
        lines = [t('2026-10-01 00:00', 'sell', 1.0, 5.0),        # no buy before it
                 t('2026-10-02 00:00', 'buy', 0.9999, 10.0),     # never sold (restart)
                 t('2026-10-03 00:00', 'buy', 0.9999, 100.0),
                 t('2026-10-04 00:00', 'sell', 1.0, 100.0)]
        trips, skipped = pair_trades(lines)
        self.assertEqual(skipped, 2)
        self.assertEqual(len(trips), 1)
        self.assertAlmostEqual(trips[0]['profit'], 0.01)

    def test_fix_old_buys(self):
        # Oct 30: 5000 logged @ 0.9998 (cut-off), sold @ 1.0
        #   as logged: 5000 x 0.0002 = 1.0    fixed: 5000 x 0.0001 = 0.5
        # Nov 15: a real stepped buy @ 0.9998 is NOT changed: 5000 x 0.0002 = 1.0
        lines = [t('2026-10-30 10:00', 'buy', 0.9998, 5000.0),
                 t('2026-10-30 18:00', 'sell', 1.0, 5000.0),
                 t('2026-11-15 10:00', 'buy', 0.9998, 5000.0),
                 t('2026-11-15 18:00', 'sell', 1.0, 5000.0)]
        as_logged, _ = pair_trades(lines)
        fixed, _ = pair_trades(lines, fix_old_buys=True)
        self.assertEqual([round(x['profit'], 6) for x in as_logged], [1.0, 1.0])
        self.assertEqual([round(x['profit'], 6) for x in fixed], [0.5, 1.0])


class RateTest(unittest.TestCase):

    def test_apr_apy_by_hand(self):
        # $7.49 on $5,000 in 7 days: 7.49 / 5000 x 365 / 7 = 7.81% APR
        # daily compounding: (1 + 0.0781 / 365) ** 365 - 1 = 8.12% APY
        apr, apy = apr_apy(7.49, 5000, 7)
        self.assertAlmostEqual(apr, 7.81, places=2)
        self.assertAlmostEqual(apy, 8.12, places=2)

    def test_nothing_to_divide_by(self):
        self.assertEqual(apr_apy(1.0, 0, 7), (0.0, 0.0))
        self.assertEqual(apr_apy(1.0, 100, 0), (0.0, 0.0))


class MonthlyTest(unittest.TestCase):

    def test_days_and_partial_months(self):
        # start Oct 15 00:00, now Nov 10 12:00 -> Oct counts 17 days, Nov 9.5 (not finished)
        trips = [{'time': datetime(2026, 10, 20), 'profit': 1.0, 'size': 100.0},
                 {'time': datetime(2026, 11, 5), 'profit': 2.0, 'size': 200.0},
                 {'time': datetime(2026, 11, 6), 'profit': 3.0, 'size': 400.0}]
        rows = monthly(trips, datetime(2026, 10, 15), datetime(2026, 11, 10, 12))
        self.assertEqual([r['month'] for r in rows], ['2026-10', '2026-11'])
        self.assertEqual([r['trades'] for r in rows], [1, 2])
        self.assertAlmostEqual(rows[0]['days'], 17.0)
        self.assertAlmostEqual(rows[1]['days'], 9.5)
        self.assertAlmostEqual(rows[1]['profit'], 5.0)
        self.assertAlmostEqual(rows[1]['size'], 300.0)          # (200 + 400) / 2
        self.assertEqual([r['partial'] for r in rows], [False, True])

    def test_since_leaves_out_earlier_trades(self):
        trips = [{'time': datetime(2026, 11, 2), 'profit': 9.0, 'size': 100.0},
                 {'time': datetime(2026, 11, 20), 'profit': 1.0, 'size': 100.0}]
        rows = monthly(trips, datetime(2026, 11, 15), datetime(2026, 11, 25))
        self.assertEqual((rows[0]['trades'], rows[0]['profit']), (1, 1.0))
        self.assertAlmostEqual(rows[0]['days'], 10.0)


class ReportTest(unittest.TestCase):

    def test_note_about_old_cutoff_buys(self):
        lines = [t('2026-10-30 10:00', 'buy', 0.9998, 5000.0),
                 t('2026-10-30 18:00', 'sell', 1.0, 5000.0)]
        text = report(lines, now=datetime(2026, 11, 1))
        self.assertIn("1 buy(s) before Nov 1 are logged below 0.9999", text)
        fixed = report(lines, fix_old_buys=True, now=datetime(2026, 11, 1))
        self.assertNotIn("logged below 0.9999", fixed)
        self.assertIn("old cut-off buys counted at 0.9999", fixed)

    def test_missing_file(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(['no_such_trades.txt'])
        self.assertIn("File not found: no_such_trades.txt", out.getvalue())


if __name__ == '__main__':
    unittest.main()
