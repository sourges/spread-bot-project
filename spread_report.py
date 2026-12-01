"""Monthly earnings of the spread bot, from trades.txt.

Run in the spread-bot-project folder (it only READS trades.txt, safe any time):
    python spread_report.py
    python spread_report.py --fix-old-buys
    python spread_report.py --since 2026-11-01
    python spread_report.py some_other_trades.txt

Each buy is paired with the sell after it. Profit of a pair =
    coins sold x (sell price - buy price)
(USDG has no maker fee, so there are no fees to take off.)

APR for a month = profit / average trade size in $ x 365 / days counted.
APY = the same rate compounded daily: (1 + APR/365) ** 365 - 1.
If AMOUNT changed during a month, its average size is a blend and its APR is
rough; use --since to look only at the period after a change.

--fix-old-buys: before Nov 1, 2026 the bot logged Kraken's CUT-OFF average
price, so a buy really filled at 0.9999 could be logged as 0.9998 (that also
doubled the profit the bot reported). This counts those old buys at 0.9999.
"""
import sys
from datetime import datetime, timedelta

FIX_DATE = datetime(2026, 11, 1)        # buys logged before this may show the cut-off price
REAL_BUY_PRICE = 0.9999


def parse_line(line):
    """'2026-09-30 21:31:31.923537 - buy, 0.9999, 10.0, OJWQUQ-...'
    -> {'time': datetime, 'side': 'buy', 'price': 0.9999, 'amount': 10.0}
    Blank or unreadable lines -> None."""
    try:
        when, rest = line.strip().split(' - ', 1)
        side, price, amount = [part.strip() for part in rest.split(',')[:3]]
        stamp = datetime.strptime(when, '%Y-%m-%d %H:%M:%S.%f' if '.' in when
                                  else '%Y-%m-%d %H:%M:%S')
        return {'time': stamp, 'side': side, 'price': float(price), 'amount': float(amount)}
    except ValueError:
        return None


def read_log(path):
    with open(path, encoding='utf-8') as f:
        return [t for t in (parse_line(line) for line in f) if t is not None]


def pair_trades(lines, fix_old_buys=False):
    """Buy -> following sell = one round trip.
    A buy followed by another buy: the first never sold (e.g. a fresh restart), skipped.
    A sell with no buy before it: skipped.
    Returns (round_trips, skipped_count)."""
    trips, skipped, buy = [], 0, None
    for t in lines:
        if t['side'] == 'buy':
            if buy is not None:
                skipped += 1
            buy = dict(t)
            if fix_old_buys and buy['time'] < FIX_DATE and buy['price'] < REAL_BUY_PRICE:
                buy['price'] = REAL_BUY_PRICE
        elif t['side'] == 'sell':
            if buy is None:
                skipped += 1
                continue
            profit = t['amount'] * (t['price'] - buy['price'])
            trips.append({'time': t['time'], 'profit': profit,
                          'size': t['amount'] * buy['price']})
            buy = None
    return trips, skipped


def month_key(when):
    return when.strftime('%Y-%m')


def month_bounds(key):
    start = datetime.strptime(key, '%Y-%m')
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end


def apr_apy(profit, size, days):
    """e.g. $7.49 profit on $5,000 over 7 days -> APR 7.81%, APY 8.12%."""
    if size <= 0 or days <= 0:
        return 0.0, 0.0
    apr = profit / size * 365 / days
    apy = (1 + apr / 365) ** 365 - 1
    return apr * 100, apy * 100


def monthly(trips, start, now):
    """One row per calendar month from `start` to `now`. Days counted run from
    the later of month start / `start` to the earlier of month end / `now`."""
    rows = []
    key = month_key(start)
    while True:
        m_start, m_end = month_bounds(key)
        if m_start > now:
            break
        in_month = [t for t in trips if month_key(t['time']) == key and t['time'] >= start]
        from_, to = max(m_start, start), min(m_end, now)
        days = (to - from_).total_seconds() / 86400
        profit = sum(t['profit'] for t in in_month)
        size = sum(t['size'] for t in in_month) / len(in_month) if in_month else 0.0
        apr, apy = apr_apy(profit, size, days)
        rows.append({'month': key, 'trades': len(in_month), 'profit': profit, 'size': size,
                     'days': days, 'apr': apr, 'apy': apy, 'partial': to < m_end})
        key = month_key(m_end)
    return rows


def total_row(trips, start, now):
    use = [t for t in trips if t['time'] >= start]
    days = (now - start).total_seconds() / 86400
    profit = sum(t['profit'] for t in use)
    size = sum(t['size'] for t in use) / len(use) if use else 0.0
    apr, apy = apr_apy(profit, size, days)
    return {'month': 'total', 'trades': len(use), 'profit': profit, 'size': size,
            'days': days, 'apr': apr, 'apy': apy, 'partial': False}


def report(lines, fix_old_buys=False, since=None, now=None):
    """The whole report as text."""
    now = now or datetime.now()
    trips, skipped = pair_trades(lines, fix_old_buys)
    if not trips:
        return "No finished round trips in the log yet."
    start = since or lines[0]['time']
    rows = monthly(trips, start, now) + [total_row(trips, start, now)]
    old_cutoff = sum(1 for t in lines if t['side'] == 'buy' and t['time'] < FIX_DATE
                     and t['price'] < REAL_BUY_PRICE)
    out = [f"Spread bot report from {start:%Y-%m-%d} to {now:%Y-%m-%d %H:%M}"
           f"{'  (old cut-off buys counted at 0.9999)' if fix_old_buys else ''}",
           f"{'month':<10}{'trades':>7}{'profit $':>10}{'avg size $':>12}{'days':>7}"
           f"{'APR %':>8}{'APY %':>8}"]
    for r in rows:
        label = r['month'] + ('*' if r['partial'] else '')
        out.append(f"{label:<10}{r['trades']:>7}{r['profit']:>10.4f}{r['size']:>12.2f}"
                   f"{r['days']:>7.1f}{r['apr']:>8.2f}{r['apy']:>8.2f}")
    out.append("* = month not finished (counted up to now)")
    if skipped:
        out.append(f"{skipped} log line(s) had no matching buy/sell (e.g. a fresh restart) "
                   f"and were left out.")
    if old_cutoff and not fix_old_buys:
        out.append(f"Note: {old_cutoff} buy(s) before Nov 1 are logged below 0.9999, probably "
                   f"Kraken's cut-off price. Run with --fix-old-buys to count them at 0.9999.")
    return '\n'.join(out)


def main(args):
    path, fix, since = 'trades.txt', False, None
    i = 0
    while i < len(args):
        if args[i] == '--fix-old-buys':
            fix = True
            i += 1
        elif args[i] == '--since':
            since = datetime.strptime(args[i + 1], '%Y-%m-%d')
            i += 2
        elif args[i] in ('-h', '--help'):
            print(__doc__)
            return
        else:
            path = args[i]
            i += 1
    try:
        lines = read_log(path)
    except FileNotFoundError:
        print(f"File not found: {path} (run this in the spread bot's folder on the 24/7 PC, "
              f"or give the path)")
        return
    if not lines:
        print(f"{path} has no trades yet.")
        return
    print(report(lines, fix, since))


if __name__ == '__main__':
    main(sys.argv[1:])
