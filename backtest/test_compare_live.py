import os
import unittest
from datetime import datetime
from backtest.compare_live import live_trades, summary

CSV = 'test_live_completed.csv'


class CompareLiveTest(unittest.TestCase):

    def setUp(self):
        with open(CSV, 'w') as f:
            f.write("time,exchange,pair,side,entry_price,exit_price,amount,entry_cost,"
                    "exit_cost,fees,profit\n"
                    "2026-10-28 23:00:00,coinbase,UNI/USDC,long,1,2,1,1,2,0,1.0\n"   # before
                    "2026-10-29 12:00:00,coinbase,UNI/USDC,long,1,2,1,1,2,0,1.5\n"
                    "2026-11-02 08:30:00,coinbase,UNI/USDC,short,2,1,1,2,1,0,1.25\n"
                    "2026-11-21 00:00:00,coinbase,UNI/USDC,long,1,2,1,1,2,0,9.0\n")   # end: excluded

    def tearDown(self):
        os.remove(CSV)

    def test_window_and_summary(self):
        rows = live_trades(CSV, datetime(2026, 10, 29, 12, 0), datetime(2026, 11, 21, 0, 0))
        # by hand: the 2 middle rows -> 1 long + 1 short, 1.5 + 1.25 = 2.75
        self.assertEqual(summary(rows), {'trips': 2, 'longs': 1, 'shorts': 1, 'profit': 2.75})


if __name__ == '__main__':
    unittest.main()
