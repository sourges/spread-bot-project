import contextlib
import io
import os
import unittest
import ccxt
from grid import geometric_levels, extend_below
from grid_state import save_grid_state
import main_grid
from main_grid import build_bot, startup_call


class FakeMarketExchange:
    """Just enough for build_bot(): market precision and a ticker."""
    id = 'testex'                       # own name: never touches your real state files
    precisionMode = ccxt.TICK_SIZE

    def market(self, pair):
        return {'precision': {'price': 0.0001, 'amount': 0.01},
                'limits': {'amount': {'min': 1}}}

    def fetch_ticker(self, pair):
        return {'last': 0.2098, 'bid': 0.2097, 'ask': 0.2099}


class BuildBotExtendTest(unittest.TestCase):
    STATE = 'grid_state_testex_CRV_USDC.json'
    CFG = {'exchange': 'testex', 'pair': 'CRV/USDC', 'lower': 0.2, 'upper': 1.2,
           'levels': 61, 'usd_per_entry': 60, 'count': 2}

    async def no_alert(self, message):
        pass

    def tearDown(self):
        if os.path.exists(self.STATE):
            os.remove(self.STATE)

    def build(self, cfg):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            bot = build_bot(FakeMarketExchange(), cfg, self.no_alert)
        return bot, out.getvalue()

    def save(self, levels):
        save_grid_state({'exchange': 'testex', 'pair': 'CRV/USDC', 'levels': levels,
                         'trades': [], 'total_profit': 0, 'completed': 0}, self.STATE)

    def test_extend_lower_adds_levels_below_saved(self):
        saved = geometric_levels(0.2, 1.2, 61, 4)
        self.save(saved)
        bot, screen = self.build(dict(self.CFG, extend_lower=0.15))
        self.assertEqual(bot.levels[:9], [0.1529, 0.1575, 0.1623, 0.1672, 0.1723,
                                          0.1775, 0.1829, 0.1884, 0.1941])
        self.assertEqual(bot.levels[9:], saved)
        self.assertIn("📉 extending range down: +9 levels below 0.2, new bottom 0.1529", screen)
        self.assertNotIn("settings changed", screen)

    def test_restart_after_extension_is_quiet(self):
        # the extended levels are saved now; same config again: nothing to add or warn
        self.save(extend_below(geometric_levels(0.2, 1.2, 61, 4), 0.15, 4))
        bot, screen = self.build(dict(self.CFG, extend_lower=0.15))
        self.assertEqual(len(bot.levels), 70)
        self.assertNotIn("extending range down", screen)
        self.assertNotIn("settings changed", screen)

    def test_extend_again_later(self):
        # extended to 0.15 earlier (bottom 0.1529), now extend_lower 0.12.
        # Each level is 0.2 / 1.0303 ** k from the ORIGINAL bottom (not from a rounded
        # level): k=10..17 -> 0.1484, 0.1440, 0.1398, 0.1357, 0.1317, 0.1278, 0.1240,
        # 0.1204; k=18 is 0.1169, below 0.12 -> 8 new levels
        first = extend_below(geometric_levels(0.2, 1.2, 61, 4), 0.15, 4)
        self.save(first)
        bot, screen = self.build(dict(self.CFG, extend_lower=0.12))
        self.assertEqual(bot.levels[:8], [0.1204, 0.124, 0.1278, 0.1317, 0.1357,
                                          0.1398, 0.144, 0.1484])
        self.assertEqual(bot.levels[8:], first)
        self.assertIn("📉 extending range down: +8 levels below 0.1529, new bottom 0.1204", screen)

    def test_no_saved_state_builds_extended_grid(self):
        bot, screen = self.build(dict(self.CFG, extend_lower=0.15))
        self.assertEqual(bot.levels, extend_below(geometric_levels(0.2, 1.2, 61, 4), 0.15, 4))
        self.assertNotIn("extending range down", screen)          # nothing saved to extend

    def test_other_change_still_warns(self):
        # top moved from 1.2 to 1.5: not an extension -> the old "settings changed" path
        self.save(geometric_levels(0.2, 1.2, 61, 4))
        bot, screen = self.build(dict(self.CFG, upper=1.5))
        self.assertIn("settings changed: using the SAVED levels", screen)

    def test_unchanged_config_is_quiet(self):
        saved = geometric_levels(0.2, 1.2, 61, 4)
        self.save(saved)
        bot, screen = self.build(self.CFG)
        self.assertEqual(bot.levels, saved)
        self.assertNotIn("extending", screen)
        self.assertNotIn("settings changed", screen)


INTERNAL = 'coinbase {"error":"INTERNAL","error_details":"Something went wrong","message":"Something went wrong"}'


def failing(errors, result='ok'):
    """A call that raises these errors one after another, then returns result."""
    calls = []

    def call():
        calls.append(1)
        if len(calls) <= len(errors):
            raise errors[len(calls) - 1]
        return result
    call.calls = calls
    return call


class StartupCallTest(unittest.TestCase):
    """Dec 17: Coinbase INTERNAL on the startup price check crashed main_grid."""

    def run_call(self, call, tries=5):
        waits = []
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = startup_call('coinbase DOGE/USDC price', call, tries=tries, wait=10,
                                  sleep=waits.append)
        return result, waits, out.getvalue()

    def test_works_first_time_no_wait(self):
        result, waits, screen = self.run_call(failing([]))
        self.assertEqual(result, 'ok')
        self.assertEqual(waits, [])
        self.assertEqual(screen, '')

    def test_coinbase_internal_retried(self):
        call = failing([ccxt.ExchangeError(INTERNAL)] * 2)
        result, waits, screen = self.run_call(call)
        self.assertEqual(result, 'ok')
        self.assertEqual(len(call.calls), 3)
        self.assertEqual(waits, [10, 10])
        self.assertIn("coinbase DOGE/USDC price failed (try 1/5), retrying in 10s", screen)

    def test_network_and_login_glitch_retried(self):
        call = failing([ccxt.RequestTimeout('timeout'), ccxt.PermissionDenied('DeadlineExceeded')])
        result, waits, _ = self.run_call(call)
        self.assertEqual(result, 'ok')

    def test_gives_up_after_tries(self):
        call = failing([ccxt.ExchangeError(INTERNAL)] * 5)
        with self.assertRaises(ccxt.ExchangeError):
            self.run_call(call, tries=5)
        self.assertEqual(len(call.calls), 5)

    def test_other_error_not_retried(self):
        call = failing([ccxt.BadSymbol('no such pair')])
        with self.assertRaises(ccxt.BadSymbol):
            self.run_call(call)
        self.assertEqual(len(call.calls), 1)


class GlitchyTicker(FakeMarketExchange):
    def __init__(self, glitches):
        self.glitches = glitches

    def fetch_ticker(self, pair):
        if self.glitches:
            self.glitches -= 1
            raise ccxt.ExchangeError(INTERNAL)
        return super().fetch_ticker(pair)


class BuildBotGlitchTest(unittest.TestCase):
    CFG = BuildBotExtendTest.CFG

    async def no_alert(self, message):
        pass

    def setUp(self):
        self.old_wait = main_grid.STARTUP_WAIT
        main_grid.STARTUP_WAIT = 0              # no real waiting in tests

    def tearDown(self):
        main_grid.STARTUP_WAIT = self.old_wait

    def test_startup_price_glitch_does_not_crash(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            bot = build_bot(GlitchyTicker(2), self.CFG, self.no_alert)
        self.assertEqual(len(bot.levels), 61)
        self.assertIn("price failed (try 2/5)", out.getvalue())
        self.assertIn("Price 0.2098", out.getvalue())       # mid of 0.2097 / 0.2099


if __name__ == '__main__':
    unittest.main()
