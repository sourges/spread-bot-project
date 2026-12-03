import asyncio
import queue
import threading
import time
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


_STOP = object()      # put in the queue to end the sender thread


class AlertQueue:
    """Alerts go into a queue; a sender in its OWN THREAD sends them, in order.

    Why a thread: the exchange calls (ccxt) freeze the bots' program while
    they wait for an answer. With ~120 order checks a minute that is most of
    the time, and a Telegram send in the same program only got small slices
    of time, so it "timed out" even though Telegram answered in about a
    second (Dec 3, all morning). In its own thread, sending never waits for
    the exchange calls, and the bots never wait for Telegram.

    Use:
        alerts = AlertQueue(make_send)   # make_send() -> async send(text);
        alerts.start()                   # it is called inside the sender thread
        alerts.put("✅ ...")             # never waits
        ...
        await alerts.flush(15)           # on shutdown: send what's left
        alerts.stop()

    on_result(message, ok): optional, called after each message (sent or gave up).
    """

    def __init__(self, make_send, log=print, tries=3, wait=5, on_result=None):
        self.make_send = make_send
        self.log = log
        self.tries = tries
        self.wait = wait
        self.on_result = on_result
        self.queue = queue.Queue()      # thread-safe: bots put, the sender thread takes
        self.sent = 0
        self.failed = 0
        self.thread = None

    def put(self, message):
        """Queue a message. Returns immediately."""
        self.queue.put(message)

    def start(self):
        """Start the sender thread (a daemon: it never keeps the program open)."""
        self.thread = threading.Thread(target=self.worker, name='telegram-sender', daemon=True)
        self.thread.start()

    def stop(self):
        """Tell the sender thread to finish after what is already queued."""
        self.queue.put(_STOP)

    def worker(self):
        """Runs in the sender thread, with its own event loop and connection.
        Takes messages one by one and sends each (up to `tries` tries). Never raises."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            send = self.make_send()
            while True:
                message = self.queue.get()
                try:
                    if message is _STOP:
                        return
                    ok = loop.run_until_complete(
                        send_with_retries(send, message, self.tries, self.wait, self.log))
                    if ok:
                        self.sent += 1
                    else:
                        self.failed += 1
                    if self.on_result is not None:
                        self.on_result(message, ok)
                except Exception as e:          # never let the sender thread die
                    self.log(f"[TELEGRAM ERROR] {e}")
                finally:
                    self.queue.task_done()
        finally:
            loop.close()

    async def flush(self, timeout=15):
        """Wait up to `timeout` seconds for everything queued to be sent (on
        shutdown, so STOPPED alerts still go out). Returns how many were not
        finished (still waiting, or being sent right now)."""
        deadline = time.monotonic() + timeout
        while self.queue.unfinished_tasks and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        return self.queue.unfinished_tasks
