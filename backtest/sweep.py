"""Helpers for running the grid backtest over a candle file."""
import csv
import json
import math
from datetime import datetime

from grid import geometric_levels, funding_needs
from backtest.engine import GridSim


def load_candles(csv_path):
    """Rows from fetch_candles.py, as dicts with numbers."""
    candles = []
    with open(csv_path, newline='') as f:
        for row in csv.DictReader(f):
            candles.append({'ts_ms': int(row['ts_ms']), 'open': float(row['open']),
                            'high': float(row['high']), 'low': float(row['low']),
                            'close': float(row['close'])})
    return candles


def load_market(json_path):
    with open(json_path) as f:
        return json.load(f)


def levels_between(lower, upper, step_pct, decimals):
    """Grid from lower to upper, one level about every step_pct %.
    e.g. 1.0 to 1.21 at 10%: ln(1.21) / ln(1.1) = 2 steps -> 1.0, 1.1, 1.21.
    Returns None if rounding merges levels (price tick too coarse)."""
    steps = max(1, round(math.log(upper / lower) / math.log(1 + step_pct / 100)))
    levels = geometric_levels(lower, upper, steps + 1, decimals)
    if len(set(levels)) != len(levels):
        return None
    return levels


def levels_for_step(center, step_pct, range_pct, decimals):
    """Grid around `center`: from center / (1 + range) up to center * (1 + range),
    one level every step_pct %.
    e.g. center 100, range 21%, step 10% -> 82.64 ... 121 in 5 levels
    (ln(1.4641) / ln(1.1) = 4 steps). Returns None if rounding merges levels."""
    return levels_between(center / (1 + range_pct / 100), center * (1 + range_pct / 100),
                          step_pct, decimals)


def halves(candles):
    """First half to pick settings on, second half to check them on."""
    middle = len(candles) // 2
    return candles[:middle], candles[middle:]


def run(candles, levels, market, usd, count, fee, cash=None, coins=None, local_times=False):
    """One backtest. Without cash/coins: fund the whole range at the first
    candle's price (your live rule: every level funded top to bottom)."""
    start = candles[0]['open']
    if cash is None or coins is None:
        needs = funding_needs(levels, start, [], usd)
        cash = needs['quote'] * (1 + fee) + usd       # a little spare for fees/rounding
        coins = needs['coin'] * 1.01
    sim = GridSim(levels, usd, count, market['amount_decimals'], market['min_amount'],
                  market['tick'], fee, cash, coins)
    for c in candles:
        when = datetime.fromtimestamp(c['ts_ms'] / 1000) if local_times else c['ts_ms']
        sim.step(c, when)
    return sim
