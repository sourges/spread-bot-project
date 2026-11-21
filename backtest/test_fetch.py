import contextlib
import io
import os
import unittest
from backtest.fetch_candles import download, resume_from, date_to_ms, MINUTE_MS

CSV = 'test_candles.csv'
START = date_to_ms('2026-01-01')


class FakeOHLCV:
    """Candles every minute from START, except a gap. Like Coinbase, a page only
    covers `limit` minutes from `since`: a stretch with no trades is an EMPTY page."""
    id = 'fakeex'

    def __init__(self, minutes, gap=()):
        self.data = [[START + i * MINUTE_MS, 1, 2, 0.5, 1.5, 10]
                     for i in range(minutes) if i not in gap]
        self.calls = 0

    def fetch_ohlcv(self, pair, timeframe, since, limit):
        self.calls += 1
        return [c for c in self.data if since <= c[0] < since + limit * MINUTE_MS]


def rows():
    with open(CSV) as f:
        return f.read().splitlines()


class DownloadTest(unittest.TestCase):

    def tearDown(self):
        if os.path.exists(CSV):
            os.remove(CSV)

    def fetch(self, ex, minutes_wanted, limit=4):
        with contextlib.redirect_stdout(io.StringIO()):
            return download(ex, 'X/USD', START, START + minutes_wanted * MINUTE_MS, CSV,
                            limit=limit, progress=print)

    def test_pages_until_end(self):
        # 10 minutes wanted, pages of 4 -> 4 + 4 + 2 candles
        written = self.fetch(FakeOHLCV(20), 10)
        self.assertEqual(written, 10)
        self.assertEqual(len(rows()), 11)                       # + header
        self.assertTrue(rows()[0].startswith('ts_ms,time_utc,exchange,pair'))
        self.assertTrue(rows()[1].startswith(f"{START},2026-01-01 00:00,fakeex,X/USD,1,2,0.5,1.5"))

    def test_resume_continues_after_last_candle(self):
        self.fetch(FakeOHLCV(20), 6)
        written = self.fetch(FakeOHLCV(20), 10)                 # same file, later end
        self.assertEqual(written, 4)                            # only minutes 6..9 are new
        self.assertEqual(len(rows()), 11)
        self.assertEqual(resume_from(CSV, START), START + 10 * MINUTE_MS)

    def test_gap_is_skipped(self):
        # 14 minutes wanted, minutes 2..9 have no trades, pages of 4 minutes:
        # [0-3] -> 0,1   [2-5] empty   [6-9] empty   [10-13] -> 10..13   = 6 candles
        self.assertEqual(self.fetch(FakeOHLCV(20, gap=range(2, 10)), 14), 6)

    def test_warns_when_file_starts_later_than_asked(self):
        # file already holds minutes 10..13; asking from minute 0 can't fill 0..9
        ex = FakeOHLCV(20)
        with contextlib.redirect_stdout(io.StringIO()):
            download(ex, 'X/USD', START + 10 * MINUTE_MS, START + 14 * MINUTE_MS, CSV, limit=4)
        notes = []
        download(ex, 'X/USD', START, START + 14 * MINUTE_MS, CSV, limit=4, progress=notes.append)
        self.assertTrue(any("starts at 2026-01-01 00:10, later than the 2026-01-01 00:00" in n
                            and "del " in n for n in notes))

    def test_no_warning_when_file_covers_start(self):
        ex = FakeOHLCV(20)
        with contextlib.redirect_stdout(io.StringIO()):
            download(ex, 'X/USD', START, START + 6 * MINUTE_MS, CSV, limit=4)
        notes = []
        download(ex, 'X/USD', START, START + 10 * MINUTE_MS, CSV, limit=4, progress=notes.append)
        self.assertFalse(any("Warning" in n for n in notes))

    def test_warns_when_history_starts_late(self):
        ex = FakeOHLCV(0)
        ex.data = [[START + 2 * 24 * 60 * MINUTE_MS, 1, 1, 1, 1, 1]]  # first candle 2 days later
        notes = []
        download(ex, 'X/USD', START, START + 3 * 24 * 60 * MINUTE_MS, CSV, limit=1000,
                 progress=notes.append)
        self.assertTrue(any('may not keep that much history' in n for n in notes))


if __name__ == '__main__':
    unittest.main()
