import asyncio
import os
import time
import ccxt
from dotenv import load_dotenv
from telegram import Bot
from telegram.request import HTTPXRequest
from grid import (geometric_levels, tick_to_decimals, check_config, preview_lines, market_price,
                  extend_below, is_extension)
from grid_state import load_grid_state
from telegram_send import AlertQueue
from grid_bot import (GridBot, run_bots, print_status, daily_summary, check_funding,
                      write_error, ERRORS_FILE, is_temporary)
from bots_config import BOTS, CHECK_INTERVAL, DRY_RUN, SUMMARY_HOUR

load_dotenv()
TELEGRAM_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
CHAT_ID = os.getenv('TELEGRAM_CHAT_ID')


def to_decimals(exchange, precision):
    """ccxt gives precision as a tick size (0.001) or as decimals (3),
    depending on the exchange. Always return decimals."""
    if exchange.precisionMode == ccxt.TICK_SIZE:
        return tick_to_decimals(precision)
    return int(precision)


# Startup asks the exchange for markets and prices BEFORE the bots run, so the
# bots' own retries don't cover it. Coinbase's "INTERNAL / Something went wrong"
# on Dec 17 crashed the whole program right there. Retry a few times first;
# if the exchange is still failing after that, stop as before.
STARTUP_TRIES = 5
STARTUP_WAIT = 10       # seconds between tries (5 tries = ~40 s at most)


def startup_call(what, call, tries=None, wait=None, sleep=time.sleep):
    """call() with retries for glitches: network problems, known temporary
    exchange errors and a sign-in check that fails for a moment.
    Anything else, or still failing after `tries`, is raised."""
    tries = STARTUP_TRIES if tries is None else tries
    wait = STARTUP_WAIT if wait is None else wait
    for attempt in range(1, tries + 1):
        try:
            return call()
        except (ccxt.NetworkError, ccxt.AuthenticationError) as e:
            error = e
        except ccxt.ExchangeError as e:
            if not is_temporary(e):
                raise
            error = e
        if attempt == tries:
            raise error
        print(f"⚠️ {what} failed (try {attempt}/{tries}), retrying in {wait}s: {error}")
        sleep(wait)


def make_exchange(name):
    """One connection per exchange, shared by all its bots, so ccxt can
    pace requests across them and stay under the account's rate limit.
    Keys come from .env as KRAKEN_API_KEY / KRAKEN_API_SECRET, etc."""
    key = os.getenv(f'{name.upper()}_API_KEY')
    secret = os.getenv(f'{name.upper()}_API_SECRET')
    if not key or not secret:
        raise ValueError(f"Missing {name.upper()}_API_KEY or {name.upper()}_API_SECRET in .env")
    exchange = getattr(ccxt, name)({'apiKey': key, 'secret': secret})
    startup_call(f"{name} markets", exchange.load_markets)
    return exchange


def build_bot(exchange, cfg, alert):
    """Work out the grid for one bot, print what it would do, return the GridBot."""
    pair = cfg['pair']
    market = exchange.market(pair)
    price_decimals = to_decimals(exchange, market['precision']['price'])
    amount_decimals = to_decimals(exchange, market['precision']['amount'])
    min_amount = market['limits']['amount']['min']

    levels = geometric_levels(cfg['lower'], cfg['upper'], cfg['levels'], price_decimals)
    if len(set(levels)) != len(levels):
        raise ValueError(f"{pair}: some levels are identical after rounding. Use fewer levels.")

    # Optional 'extend_lower': more levels BELOW 'lower', same % step. 'lower',
    # 'upper' and 'levels' still describe the original grid, so it's the same
    # grid on every restart. With saved trades, recover() keeps the new levels
    # only if they are the saved ones plus levels below them.
    if cfg.get('extend_lower') is not None:
        levels = extend_below(levels, cfg['extend_lower'], price_decimals)
    saved = load_grid_state(GridBot.default_state_file(exchange, pair))
    extended_from = None
    if saved and is_extension(levels, saved['levels']):
        extended_from = saved['levels'][0]

    bot = GridBot(exchange, pair, levels, cfg['usd_per_entry'], amount_decimals,
                  min_amount, alert, count=cfg['count'], check_interval=CHECK_INTERVAL)

    # Preview from the SAVED trades and levels (what recover() will use),
    # so after a restart it shows what's really open, not a fresh grid.
    state = load_grid_state(bot.state_file)
    trades = state['trades'] if state else []
    price = market_price(startup_call(f"{exchange.id} {pair} price",
                                      lambda: exchange.fetch_ticker(pair)))
    print(f"\n=== {exchange.id} {pair} ===")
    if extended_from is not None:
        added = len(levels) - len(state['levels'])
        print(f"  📉 extending range down: +{added} levels below {extended_from}, "
              f"new bottom {levels[0]}")
    elif state and state['levels'] != levels:
        print("  (settings changed: using the SAVED levels so open trades still match)")
        levels = state['levels']
    print(f"Price {price} | {len(levels)} levels {levels[0]}–{levels[-1]} | "
          f"min amount {min_amount} | saved trades: {len(trades)}")
    lines = preview_lines(levels, price, trades, cfg['count'], cfg['usd_per_entry'],
                          amount_decimals, min_amount)
    for line in lines:
        print(line)
    if any('below min amount' in line for line in lines):
        # same as before: a size the exchange won't accept stops startup, it doesn't fail quietly
        raise ValueError(f"{pair}: usd_per_entry ${cfg['usd_per_entry']} is below the "
                         f"exchange's minimum order ({min_amount}). Raise it in bots_config.py.")

    return bot


async def main():
    if not TELEGRAM_TOKEN or not CHAT_ID:
        print("❌ Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID in .env")
        return

    # v2 renamed the files to grid_state_kraken_CRV_USD.json etc. If the old
    # file is still here, starting would forget the open trades, so stop.
    if os.path.exists('grid_state.json'):
        print("❌ Found the old grid_state.json. Rename it before starting:\n"
              "   grid_state.json  -> grid_state_kraken_CRV_USD.json\n"
              "   grid_trades.txt  -> grid_trades_kraken_CRV_USD.txt")
        return

    try:
        check_config(BOTS)
    except ValueError as e:
        print(f"❌ bots_config.py: {e}")
        return

    def make_send():
        """Called inside the alert sender's own thread: its own Telegram connection."""
        telegram = Bot(token=TELEGRAM_TOKEN,
                       request=HTTPXRequest(connect_timeout=30, read_timeout=30,
                                            write_timeout=30, pool_timeout=30))

        async def send(message):
            await telegram.send_message(chat_id=CHAT_ID, text=message)
        return send

    def telegram_log(line):
        print(line)
        try:
            write_error(ERRORS_FILE, 'telegram', 'sending alert', line)
        except OSError:
            pass

    # Alerts are queued and sent by their own thread: a slow Telegram never holds
    # up trading (Dec 3: DOGE waited ~16 min), and the exchange calls, which
    # freeze this program while they wait, never starve the sending.
    alerts = AlertQueue(make_send, log=telegram_log)
    alerts.start()

    async def alert(message):
        print(message)
        alerts.put(message)                 # returns at once; sent in order, up to 3 tries

    try:
        await run_grid(alert)
    finally:
        # also on Ctrl+C: give the queue a moment so the STOPPED alerts go out
        unsent = await alerts.flush(15)
        if unsent:
            print(f"[TELEGRAM] {unsent} alert(s) not sent before closing.")
        alerts.stop()


async def run_grid(alert):
    """Build the bots and run them (until Ctrl+C or they all stop)."""
    exchanges = {}
    bots = []
    for cfg in BOTS:
        name = cfg['exchange']
        if name not in exchanges:
            exchanges[name] = make_exchange(name)
        bots.append(build_bot(exchanges[name], cfg, alert))

    await check_funding(bots, alert)

    if DRY_RUN:
        print("\nDRY_RUN is on. Nothing was placed. Set DRY_RUN = False in bots_config.py to trade.")
        return

    print(f"\n🚀 Running {len(bots)} grid bot(s). Ctrl+C to stop all.")
    print(f"   Daily summary at {SUMMARY_HOUR}:00 (this PC's clock).")
    await run_bots(bots, helpers=[print_status(bots, CHECK_INTERVAL),
                                  daily_summary(bots, alert, SUMMARY_HOUR)])


if __name__ == '__main__':
    asyncio.run(main())
