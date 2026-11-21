"""Check the backtest against a live grid bot: same settings, same dates.

1. Download candles for the live pair over the dates to check, e.g.
       python -m backtest.fetch_candles coinbase UNI/USDC 2026-10-29 2026-11-21
2. Copy that bot's grid_completed CSV from the 24/7 PC, then run:
       python -m backtest.compare_live backtest/data/coinbase_UNI_USDC_1m.csv grid_completed_coinbase_UNI_USDC.csv ^
           --lower 2.516 --upper 16.816 --levels 65 --usd 85 --count 2 --fee 0.35 ^
           --start "2026-10-29 12:00" --end "2026-11-21 00:00"

--start/--end are in the 24/7 PC's local time (the CSV's 'time' column is too).
Pick dates where the bot's settings didn't change. The backtest starts with
no open trades, the live bot may have had some, so small differences are normal.
"""
import csv
import sys
from datetime import datetime

from grid import geometric_levels
from backtest.sweep import load_candles, load_market, run


def parse_time(text):
    return datetime.strptime(text, '%Y-%m-%d %H:%M')


def live_trades(csv_path, start, end):
    """Rows of a grid_completed CSV between start and end (PC local time)."""
    rows = []
    with open(csv_path, newline='') as f:
        for row in csv.DictReader(f):
            when = datetime.strptime(row['time'], '%Y-%m-%d %H:%M:%S')
            if start <= when < end:
                rows.append({'side': row['side'], 'profit': float(row['profit'])})
    return rows


def summary(trades):
    longs = sum(1 for t in trades if t['side'] == 'long')
    return {'trips': len(trades), 'longs': longs, 'shorts': len(trades) - longs,
            'profit': sum(t['profit'] for t in trades)}


def candles_between(candles, start, end):
    return [c for c in candles if start <= datetime.fromtimestamp(c['ts_ms'] / 1000) < end]


def main(args):
    if len(args) < 2:
        print(__doc__)
        return
    candle_path, live_path = args[0], args[1]
    opts = dict(zip(args[2::2], args[3::2]))
    start, end = parse_time(opts['--start']), parse_time(opts['--end'])
    try:
        market = load_market(candle_path.replace('_1m.csv', '_market.json'))
        candles = candles_between(load_candles(candle_path), start, end)
        live_rows = live_trades(live_path, start, end)
    except FileNotFoundError as e:
        print(f"File not found: {e.filename}\n"
              f"Candles: download with python -m backtest.fetch_candles. "
              f"Live trades: copy the bot's grid_completed CSV from the 24/7 PC.")
        return
    if not candles:
        print("No candles between those times.")
        return
    levels = geometric_levels(float(opts['--lower']), float(opts['--upper']),
                              int(opts['--levels']), market['price_decimals'])
    sim = run(candles, levels, market, float(opts['--usd']), int(opts.get('--count', 2)),
              float(opts['--fee']) / 100, local_times=True)
    back = summary(sim.completed)
    live = summary(live_rows)
    print(f"{market['pair']}  {start} to {end}  ({len(candles)} candles)")
    print(f"{'':>12} {'trips':>6} {'longs':>6} {'shorts':>6} {'profit $':>9}")
    for name, s in (('live', live), ('backtest', back)):
        print(f"{name:>12} {s['trips']:>6} {s['longs']:>6} {s['shorts']:>6} {s['profit']:>9.2f}")
    print(f"backtest volume: ${sim.volume:,.0f} (buys + sells)")
    if live['trips']:
        print(f"backtest / live trips: {back['trips'] / live['trips']:.2f} "
              f"(near 1.0 = realistic; well above 1.0 = backtest too optimistic)")


if __name__ == '__main__':
    main(sys.argv[1:])
