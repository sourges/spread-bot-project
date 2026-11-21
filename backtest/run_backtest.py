"""Sweep grid step sizes on a candle file: pick on the first half, check on the second.

Run from the spread-bot-project folder:
    python -m backtest.run_backtest backtest/data/binanceus_BTC_USD_1m.csv
    python -m backtest.run_backtest backtest/data/binanceus_LINK_USD_1m.csv --range 30 --usd 50
    python -m backtest.run_backtest backtest/data/coinbase_UNI_USDC_1m.csv --lower 2.516 --upper 16.816

Options (defaults in brackets):
    --steps 0.2,0.5,1,2   grid step sizes in % to try
    --range 30            grid from price/1.30 to price*1.30, centred on each half's start
    --lower / --upper     a FIXED range instead (e.g. your live grid's), same for both halves;
                          give both. Overrides --range.
    --usd 50              USD per entry (like usd_per_entry)
    --count 2             entries per side (like count)
    --fees 0,0.4          maker fee in % to compare (0 = Binance.US, 0.4 = Kraken)
    --volume-target 50000 show whether each row reaches this much volume per 30 days
                          (e.g. Coinbase Advanced 2). Leave it out to skip that column.

Prints one table per half. The step marked * is the one picked on the FIRST
half (best result vs simply holding, at the first fee). If it isn't also good
on the second half, it was probably luck.
"""
import sys
from datetime import datetime, timezone

from backtest.sweep import (load_candles, load_market, levels_for_step, levels_between,
                            halves, run)

HEADER = (f"{'step':>6} {'fee':>5} {'levels':>6} {'trips':>6} {'grid $':>9} {'coins $':>9} "
          f"{'total %':>8} {'hold %':>7} {'vs hold %':>9} {'max dd %':>8} {'out %':>6} {'skip':>5} "
          f"{'30d vol $':>10}")


def parse(args):
    opts = {'steps': [0.2, 0.5, 1.0, 2.0], 'range': 30.0, 'usd': 50.0, 'count': 2,
            'fees': [0.0, 0.4], 'volume_target': None, 'lower': None, 'upper': None}
    path = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ('--steps', '--fees'):
            opts[a[2:]] = [float(x) for x in args[i + 1].split(',')]
            i += 2
        elif a in ('--range', '--usd', '--lower', '--upper'):
            opts[a[2:]] = float(args[i + 1])
            i += 2
        elif a == '--volume-target':
            opts['volume_target'] = float(args[i + 1])
            i += 2
        elif a == '--count':
            opts['count'] = int(args[i + 1])
            i += 2
        else:
            path = a
            i += 1
    return path, opts


def day(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime('%Y-%m-%d')


def row_text(step, fee, n_levels, r, mark='', volume_target=None):
    text = (f"{step:>5}%{mark} {fee:>4}% {n_levels:>6} {r['round_trips']:>6} "
            f"{r['grid_profit']:>9.2f} {r['inventory_pnl']:>9.2f} {r['return_pct']:>8.2f} "
            f"{r['hold_return_pct']:>7.2f} {r['vs_hold_pct']:>9.2f} {r['max_drawdown_pct']:>8.2f} "
            f"{r['out_of_range_pct']:>6.1f} {r['skipped_entries']:>5} {r['volume_30d']:>10.0f}")
    if volume_target is not None:
        text += '  yes' if r['volume_30d'] >= volume_target else '  no'
    return text


def sweep(candles, market, opts):
    """All step/fee combinations on one stretch of candles: {(step, fee): (levels, report)}."""
    results = {}
    center = candles[0]['open']
    for step in opts['steps']:
        if opts.get('lower') is not None:
            levels = levels_between(opts['lower'], opts['upper'], step, market['price_decimals'])
        else:
            levels = levels_for_step(center, step, opts['range'], market['price_decimals'])
        if levels is None:
            results[(step, None)] = None
            continue
        for fee in opts['fees']:
            sim = run(candles, levels, market, opts['usd'], opts['count'], fee / 100)
            results[(step, fee)] = (levels, sim.report())
    return results


def pick(results, fee):
    """Step with the best result vs holding at this fee."""
    best, best_value = None, None
    for (step, f), value in results.items():
        if value is None or f != fee:
            continue
        if best_value is None or value[1]['vs_hold_pct'] > best_value:
            best, best_value = step, value[1]['vs_hold_pct']
    return best


def print_table(title, results, opts, chosen):
    print(f"\n{title}")
    print(HEADER + (f"  {'tier?':>4}" if opts.get('volume_target') is not None else ''))
    for step in opts['steps']:
        if results.get((step, None), 0) is None:
            print(f"{step:>5}%  skipped: price tick too coarse for this step (levels merge)")
            continue
        for fee in opts['fees']:
            levels, r = results[(step, fee)]
            mark = '*' if step == chosen else ' '
            print(row_text(step, fee, len(levels), r, mark, opts.get('volume_target')))


def main(args):
    path, opts = parse(args)
    if not path:
        print(__doc__)
        return
    if (opts['lower'] is None) != (opts['upper'] is None):
        print("Give both --lower and --upper (or neither, to use --range).")
        return
    if opts['lower'] is not None and not 0 < opts['lower'] < opts['upper']:
        print("--lower must be above 0 and below --upper.")
        return
    try:
        market = load_market(path.replace('_1m.csv', '_market.json'))
        candles = load_candles(path)
    except FileNotFoundError as e:
        print(f"File not found: {e.filename}\n"
              f"Download it first with: python -m backtest.fetch_candles <exchange> <PAIR> <start> <end>")
        return
    first, second = halves(candles)
    print(f"{market['exchange']} {market['pair']}: {len(candles)} candles, "
          f"{day(candles[0]['ts_ms'])} to {day(candles[-1]['ts_ms'])}")
    if opts['lower'] is not None:
        where = f"fixed range {opts['lower']} to {opts['upper']} (both halves)"
    else:
        where = f"range ±{opts['range']}% around each half's start"
    print(f"{where}, ${opts['usd']}/entry, count {opts['count']}")
    print("grid $ = profit from finished round trips; coins $ = gain/loss on everything else "
          "(held coins, open trades)")
    print("skip = entry attempts blocked for lack of money (counted every minute it was blocked)")
    print("30d vol $ = average buy + sell volume per 30 days (what fee tiers count)")
    if opts['volume_target'] is not None:
        print(f"tier? = reaches ${opts['volume_target']:,.0f} per 30 days with THIS grid alone "
              f"(your other bots on the same exchange add to it)")

    first_results = sweep(first, market, opts)
    chosen = pick(first_results, opts['fees'][0])
    print_table(f"FIRST HALF {day(first[0]['ts_ms'])} to {day(first[-1]['ts_ms'])} "
                f"(pick step here)", first_results, opts, chosen)
    second_results = sweep(second, market, opts)
    print_table(f"SECOND HALF {day(second[0]['ts_ms'])} to {day(second[-1]['ts_ms'])} "
                f"(check: untouched data)", second_results, opts, chosen)
    print(f"\n* = step picked on the first half (best 'vs hold %' at {opts['fees'][0]}% fee): {chosen}%")


if __name__ == '__main__':
    main(sys.argv[1:])
