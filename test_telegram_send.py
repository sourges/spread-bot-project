import asyncio
import contextlib
import io
import threading
import time
import unittest
from unittest.mock import patch
from telegram.error import TimedOut, NetworkError, BadRequest
from telegram_send import send_with_retries, AlertQueue


class FakeTelegram:
    """Fails with the given errors first, then works. Remembers every try."""

    def __init__(self, errors):
        self.errors = list(errors)
        self.tries = []
        self.sent = []

    async def send(self, message):
        self.tries.append(message)
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append(message)


class SendWithRetriesTest(unittest.IsolatedAsyncioTestCase):

    async def run_send(self, fake):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ok = await send_with_retries(fake.send, "hi", tries=3, wait=0)
        return ok, out.getvalue()

    async def test_works_first_time(self):
        fake = FakeTelegram([])
        ok, out = await self.run_send(fake)
        self.assertTrue(ok)
        self.assertEqual(fake.tries, ["hi"])
        self.assertEqual(fake.sent, ["hi"])
        self.assertEqual(out, "")

    async def test_timeout_then_works(self):
        fake = FakeTelegram([TimedOut()])
        ok, out = await self.run_send(fake)
        self.assertTrue(ok)
        self.assertEqual(len(fake.tries), 2)
        self.assertEqual(fake.sent, ["hi"])
        self.assertIn("retrying in 0s (try 2/3)", out)

    async def test_gives_up_after_3_tries(self):
        fake = FakeTelegram([TimedOut(), NetworkError("down"), TimedOut()])
        ok, out = await self.run_send(fake)
        self.assertFalse(ok)
        self.assertEqual(len(fake.tries), 3)
        self.assertEqual(fake.sent, [])
        self.assertIn("[TELEGRAM ERROR] gave up after 3 tries", out)

    async def test_bad_request_is_not_retried(self):
        # e.g. wrong chat id: trying again won't help
        fake = FakeTelegram([BadRequest("Chat not found")])
        ok, out = await self.run_send(fake)
        self.assertFalse(ok)
        self.assertEqual(len(fake.tries), 1)
        self.assertIn("[TELEGRAM ERROR] Chat not found", out)

    async def test_problems_go_to_log_function(self):
        fake = FakeTelegram([TimedOut()])
        lines = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            await send_with_retries(fake.send, "hi", tries=3, wait=0, log=lines.append)
        self.assertEqual(len(lines), 1)
        self.assertIn("retrying in 0s (try 2/3)", lines[0])
        self.assertEqual(out.getvalue(), "")        # nothing printed directly



class AlertQueueTest(unittest.IsolatedAsyncioTestCase):
    """The sender runs in its own thread, so these tests wait with a time limit
    (wait_sent) instead of awaiting the sender directly."""

    def setUp(self):
        self.lines = []
        self.release = threading.Event()        # lets a "stuck" Telegram finish at the end
        self.alerts = None

    async def asyncTearDown(self):
        self.release.set()
        if self.alerts:
            self.alerts.stop()

    def start(self, send, **kw):
        self.alerts = AlertQueue(lambda: send, log=self.lines.append, wait=0, **kw)
        self.alerts.start()
        return self.alerts

    async def stuck(self, message):
        """A Telegram that doesn't answer (until the test ends)."""
        while not self.release.is_set():
            await asyncio.sleep(0.01)

    async def test_put_never_waits_for_telegram(self):
        alerts = self.start(self.stuck)

        def put_three():
            for m in ('a', 'b', 'c'):
                alerts.put(m)
        # in a helper thread with a time limit: a put() that waits would hang forever
        helper = threading.Thread(target=put_three, daemon=True)
        began = time.monotonic()
        helper.start()
        helper.join(timeout=1)
        self.assertFalse(helper.is_alive(), "put() waited for Telegram")
        self.assertLess(time.monotonic() - began, 0.1)

    async def test_sends_while_main_program_is_frozen(self):
        # Dec 3: the exchange calls freeze the bots' program. The sender has its
        # own thread, so the message still goes out DURING the freeze.
        sent = []

        async def send(message):
            sent.append(message)
        alerts = self.start(send)
        alerts.put('✅ FILLED')
        time.sleep(0.5)                     # freeze this program, like a slow ccxt call
        self.assertEqual(sent, ['✅ FILLED'])

    async def test_sends_in_order(self):
        sent = []

        async def send(message):
            await asyncio.sleep(0)
            sent.append(message)
        alerts = self.start(send)
        for m in ('1', '2', '3'):
            alerts.put(m)
        self.assertEqual(await alerts.flush(2), 0)
        self.assertEqual(sent, ['1', '2', '3'])

    async def test_retries_and_keeps_going_after_a_failure(self):
        # 'a' times out once then works; 'b' fails 3 times (gives up); 'c' works
        failures = {'a': 1, 'b': 3}
        sent, results = [], []

        async def send(message):
            if failures.get(message, 0) > 0:
                failures[message] -= 1
                raise TimedOut()
            sent.append(message)
        alerts = self.start(send, on_result=lambda m, ok: results.append((m, ok)))
        for m in ('a', 'b', 'c'):
            alerts.put(m)
        await alerts.flush(2)
        self.assertEqual(sent, ['a', 'c'])
        self.assertEqual(results, [('a', True), ('b', False), ('c', True)])
        self.assertEqual((alerts.sent, alerts.failed), (2, 1))
        self.assertTrue(any('gave up after 3 tries' in line for line in self.lines))

    async def test_unexpected_error_does_not_kill_sender(self):
        # on_result itself crashes on 'a': the sender logs it and still sends 'b'
        sent = []

        async def send(message):
            sent.append(message)

        def result(message, ok):
            if message == 'a':
                raise ValueError("boom")
        alerts = self.start(send, on_result=result)
        alerts.put('a')
        alerts.put('b')
        await alerts.flush(2)
        self.assertEqual(sent, ['a', 'b'])
        self.assertTrue(any('boom' in line for line in self.lines))

    async def test_flush_gives_up_after_timeout(self):
        alerts = self.start(self.stuck)
        alerts.put('a')
        alerts.put('b')
        began = time.monotonic()
        # time limit: a flush that ignores its timeout would hang here forever
        left = await asyncio.wait_for(alerts.flush(0.1), timeout=2)
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual(left, 2)          # 'a' is being sent (stuck), 'b' still waiting

    async def test_stop_ends_the_thread(self):
        async def send(message):
            pass
        alerts = self.start(send)
        alerts.stop()
        alerts.thread.join(timeout=2)
        self.assertFalse(alerts.thread.is_alive())
        self.alerts = None

if __name__ == '__main__':
    unittest.main()
