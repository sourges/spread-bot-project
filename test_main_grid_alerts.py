import asyncio
import contextlib
import io
import unittest
from unittest.mock import patch
import main_grid


class FakeTelegram:
    """Stands in for telegram.Bot: records what would be sent."""
    sent = []

    def __init__(self, token, request=None):
        pass

    async def send_message(self, chat_id, text):
        FakeTelegram.sent.append(text)


class MainGridAlertsTest(unittest.IsolatedAsyncioTestCase):

    async def test_alerts_queued_and_sent_before_exit(self):
        # run_grid queues an alert and returns at once (like DRY_RUN):
        # main() must still deliver it before closing
        FakeTelegram.sent = []

        async def fake_run_grid(alert):
            await alert("🔍 funding check")

        with patch.object(main_grid, 'TELEGRAM_TOKEN', '123:fake'), \
                patch.object(main_grid, 'CHAT_ID', '1'), \
                patch.object(main_grid, 'Bot', FakeTelegram), \
                patch.object(main_grid, 'run_grid', fake_run_grid), \
                contextlib.redirect_stdout(io.StringIO()):
            await asyncio.wait_for(main_grid.main(), timeout=2)
        self.assertEqual(FakeTelegram.sent, ["🔍 funding check"])

    async def test_alert_does_not_wait_for_telegram(self):
        # Telegram hangs; the alert call inside run_grid must still return at once
        never = asyncio.Event()
        returned = []

        class HangingTelegram(FakeTelegram):
            async def send_message(self, chat_id, text):
                await never.wait()

        async def fake_run_grid(alert):
            await asyncio.wait_for(alert("✅ LONG ENTRY FILLED"), timeout=0.1)
            returned.append(True)

        async def no_wait(self, timeout=15):     # don't sit 15 s on the hanging send
            return self.queue.qsize()

        with patch.object(main_grid, 'TELEGRAM_TOKEN', '123:fake'), \
                patch.object(main_grid, 'CHAT_ID', '1'), \
                patch.object(main_grid, 'Bot', HangingTelegram), \
                patch.object(main_grid, 'run_grid', fake_run_grid), \
                patch.object(main_grid.AlertQueue, 'flush', no_wait), \
                contextlib.redirect_stdout(io.StringIO()):
            await asyncio.wait_for(main_grid.main(), timeout=2)
        self.assertEqual(returned, [True])


if __name__ == '__main__':
    unittest.main()
