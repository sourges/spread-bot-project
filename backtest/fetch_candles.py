"""Download 1-minute candles from any exchange ccxt supports, into a CSV.

Run from the spread-bot-project folder (no API key needed, public data):
    python -m backtest.fetch_candles binanceus BTC/USD 2026-05-21 2026-11-21
    python -m backtest.fetch_candles coinbase UNI/USDC 2026-10-29 2026-11-21

Writes backtest/data/<exchange>_<BASE>_<QUOTE>_1m.csv and a small
<...>_market.json with the pair's price tick, amount decimals and minimum
order size (the backtest needs them). Run it again with a later end date and
it continues where it stopped instead of downloading everything again.

Note: Kraken's API only gives the most recent ~720 one-minute candles, so it
can't fill months of history. Binance.US and Coinbase page back fine.
"""
import csv
import json
import os
import sys
from datetime import datetime, timezone

import ccxt

MINUTE_MS = 60_000
COLUMNS = ['ts_ms', 'time_utc', 'exchange', 'pair', 'open', 'high', 'low', 'close', 'volume']
DATA_DIR = os.path.join(os.path.dirname(__file__), 'data')


def date_to_ms(text):
    """'2026-05-21' -> milliseconds since 1970 (UTC midnight)."""
    day = datetime.strptime(text, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    return int(day.timestamp() * 1000)


def ms_to_text(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime('%Y-%m-%d %H:%M')


def file_names(exchange_id, pair, folder=DATA_DIR):
    base = f"{exchange_id}_{pair.replace('/', '_')}_1m"
    return os.path.join(folder, base + '.csv'), os.path.join(folder, base.replace('_1m', '') + '_market.json')


def decimals_of(exchange, precision):
    """Price/amount precision -> number of decimals (ccxt gives a tick like 0.01
    on most exchanges, or a digit count on some)."""
    if exchange.precisionMode == ccxt.TICK_SIZE:
        text = f"{precision:.12f}".rstrip('0')
        return len(text.split('.')[1]) if '.' in text else 0
    return int(precision)


def market_info(exchange, pair):
    """What the backtest needs to place orders like the live bot."""
    market = exchange.market(pair)
    price_decimals = decimals_of(exchange, market['precision']['price'])
    return {'exchange': exchange.id, 'pair': pair,
            'price_decimals': price_decimals,
            'tick': round(10 ** -price_decimals, price_decimals),
            'amount_decimals': decimals_of(exchange, market['precision']['amount']),
            'min_amount': (market.get('limits', {}).get('amount', {}) or {}).get('min') or 0}


def first_saved(csv_path):
    """Time of the first candle in an existing file, or None."""
    if not os.path.exists(csv_path):
        return None
    with open(csv_path, newline='') as f:
        for row in csv.DictReader(f):
            return int(row['ts_ms'])
    return None


def resume_from(csv_path, start_ms):
    """Where to start: after the last saved candle, or start_ms for a new file."""
    if not os.path.exists(csv_path):
        return start_ms
    last = None
    with open(csv_path, newline='') as f:
        for row in csv.DictReader(f):
            last = int(row['ts_ms'])
    return start_ms if last is None else max(start_ms, last + MINUTE_MS)


def download(exchange, pair, start_ms, end_ms, csv_path, limit=1000, progress=print):
    """Page through fetch_ohlcv from start_ms up to (not including) end_ms,
    appending rows to csv_path. Returns how many candles were written."""
    first = first_saved(csv_path)
    if first is not None and first > start_ms + MINUTE_MS:
        # this tool only ADDS newer candles; it can't fill in before the file's start
        progress(f"Warning: {csv_path} starts at {ms_to_text(first)}, later than the "
                 f"{ms_to_text(start_ms)} you asked for. Only newer candles get added. "
                 f"For the earlier ones, delete the file (del {csv_path}) and run this again.")
    since = resume_from(csv_path, start_ms)
    new_file = not os.path.exists(csv_path)
    written = 0
    first_seen = None
    with open(csv_path, 'a', newline='') as f:
        writer = csv.writer(f)
        if new_file:
            writer.writerow(COLUMNS)
        while since < end_ms:
            candles = exchange.fetch_ohlcv(pair, '1m', since=since, limit=limit)
            candles = [c for c in candles if since <= c[0] < end_ms]
            if not candles:
                since += limit * MINUTE_MS          # gap with no trading: skip ahead
                continue
            if first_seen is None:
                first_seen = candles[0][0]
                if first_seen - start_ms > 24 * 60 * MINUTE_MS and written == 0 and new_file:
                    progress(f"Note: first candle is {ms_to_text(first_seen)}, later than asked "
                             f"({ms_to_text(start_ms)}). This exchange may not keep that much history.")
            for ts, o, h, l, c, v in candles:
                writer.writerow([ts, ms_to_text(ts), exchange.id, pair, o, h, l, c, v])
            written += len(candles)
            since = candles[-1][0] + MINUTE_MS
            progress(f"{pair}: up to {ms_to_text(candles[-1][0])} ({written} new candles)")
    return written


def main(args):
    if len(args) != 4:
        print(__doc__)
        return
    exchange_id, pair, start, end = args
    exchange = getattr(ccxt, exchange_id)({'enableRateLimit': True})
    exchange.load_markets()
    os.makedirs(DATA_DIR, exist_ok=True)
    csv_path, info_path = file_names(exchange_id, pair)
    with open(info_path, 'w') as f:
        json.dump(market_info(exchange, pair), f, indent=2)
    count = download(exchange, pair, date_to_ms(start), date_to_ms(end), csv_path)
    print(f"Done: {count} new candles in {csv_path}")


if __name__ == '__main__':
    main(sys.argv[1:])
