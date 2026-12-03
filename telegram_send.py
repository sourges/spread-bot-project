import asyncio
from telegram.error import BadRequest, NetworkError, RetryAfter


async def send_with_retries(send, message, tries=3, wait=5, log=print):
    """Send one Telegram message, trying again if the connection fails.

    send:  an async function that sends `message` (e.g. bot.send_message with
           the chat id filled in).
    Retries on network problems and time-outs (TimedOut is a NetworkError),
    and when Telegram says "slow down" (RetryAfter). Other errors, like a
    wrong chat id, won't fix themselves, so they are not retried.
    Never raises: returns True if sent, False if it gave up.
    log:   where problem lines go (print by default; the grid also writes
           them to grid_errors.txt).

    Note: if Telegram got the message but the reply timed out, the retry
    sends it again, so once in a while an alert can arrive twice."""
    for attempt in range(1, tries + 1):
        try:
            await send(message)
            return True
        except BadRequest as e:
            # BadRequest is a kind of NetworkError in python-telegram-bot,
            # so catch it first: a bad message or chat id won't fix itself.
            log(f"[TELEGRAM ERROR] {e}")
            return False
        except (NetworkError, RetryAfter) as e:
            if attempt == tries:
                log(f"[TELEGRAM ERROR] gave up after {tries} tries: {e}")
                return False
            log(f"[TELEGRAM] {e} - retrying in {wait}s (try {attempt + 1}/{tries})")
            await asyncio.sleep(wait)
        except Exception as e:
            log(f"[TELEGRAM ERROR] {e}")
            return False


class AlertQueue:
    """Alerts go into a queue; one background sender sends them, in order.

    Why: the bots used to WAIT for each Telegram message before carrying on.
    On Dec 3 Telegram was slow for ~2 hours, and with all grid bots sharing
    one connection, DOGE sat ~16 min mid-cycle waiting to send ("no cycle").
    Now put() returns at once and trading carries on; slow Telegram only
    makes alerts arrive late.

    Use:
        alerts = AlertQueue(send)                    # send: async fn(text)
        sender = asyncio.create_task(alerts.run())   # start the sender
        alerts.put("✅ ...")                         # never waits
        ...
        await alerts.flush(15)                       # on shutdown: send what's left
        sender.cancel()

    on_result(message, ok): optional, called after each message (sent or gave up).
    """

    def __init__(self, send, log=print, tries=3, wait=5, on_result=None):
        self.send = send
        self.log = log
        self.tries = tries
        self.wait = wait
        self.on_result = on_result
        self.queue = asyncio.Queue()
        self.sent = 0
        self.failed = 0

    def put(self, message):
        """Queue a message. Returns immediately."""
        self.queue.put_nowait(message)

    async def run(self):
        """The background sender: forever, take the next message and send it
        (up to `tries` tries, like before). Never raises."""
        while True:
            message = await self.queue.get()
            try:
                ok = await send_with_retries(self.send, message, self.tries, self.wait, self.log)
                if ok:
                    self.sent += 1
                else:
                    self.failed += 1
                if self.on_result is not None:
                    self.on_result(message, ok)
            finally:
                self.queue.task_done()

    async def flush(self, timeout=15):
        """Wait up to `timeout` seconds for the queue to empty (on shutdown, so
        STOPPED alerts still go out). Returns how many were left unsent."""
        try:
            await asyncio.wait_for(self.queue.join(), timeout)
        except asyncio.TimeoutError:
            pass
        return self.queue.qsize()
