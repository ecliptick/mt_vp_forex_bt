"""Backtest a swap of bt/swaps.json in the engine: every slot is one normal run with its own book, the swap is their sum.

python -m runtime.sweeps.swap <name> [--start 2024-01-01 --end 2026-11-17]     one slot after the other (memory); each is recorded in results/ as any run
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from bt.recipes import constants, swaps

RUNS = Path(__file__).resolve().parents[2] / 'results' / 'runs'


def total(days):
    """Trades aside, what the daily marked-to-market P&L of all slots adds up to."""
    p = pd.DataFrame(days).fillna(0.0).sort_index().sum(1)
    q = p.cumsum()
    return p, float(q.iloc[-1]), float((q.cummax().clip(lower=0) - q).max())


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('name')
    ap.add_argument('--start', default='2024-01-01')
    ap.add_argument('--end', default='2026-11-17')
    a = ap.parse_args()
    slots = swaps()[a.name]
    for i in range(len(slots)):
        constants(f'{a.name}:{i + 1}')  # stops here, before any run, if the engine cannot trade one of them
    days, n = {}, 0
    for i, slot in enumerate(slots, 1):
        t0, began, recipe = time.time(), time.time() - 1, f'{a.name}:{i}'
        r = subprocess.run([sys.executable, '-u', '-m', 'runtime.sweeps.cached_sweep', '--start', a.start, '--end', a.end, '--i-know'], env=os.environ | {'RECIPE': recipe, 'FVG_PROFILE': recipe}, capture_output=True, text=True, encoding='utf-8', errors='replace')
        if r.returncode:
            sys.exit(f'{slot} failed:\n{r.stdout[-1500:]}\n{r.stderr[-3000:]}')
        new = [json.loads(f.read_text(encoding='utf-8')) for f in RUNS.glob('*.json') if f.stat().st_mtime > began]
        m = next(x for x in new if x['params'].get('recipe') == recipe)['payload']['metrics']
        days[slot], n = pd.Series(m['daily_mtm_pnl'], dtype=float), n + m['n_trades']
        print(f"{slot}: {m['n_trades']} trades, net ${m['total_pnl_net_usd']:,.2f}, {time.time() - t0:.0f} s", flush=True)
    p, net, dd = total(days)
    print(f'{a.name}: {n} trades, net ${net:,.2f}, max DD ${dd:,.0f} (daily, marked to market), net/DD {f"{net / dd:.1f}" if dd else "–"}')
    by = p.groupby(p.index.str[:4]).sum()
    print('by year', ', '.join(f'{y} ${v:,.0f}' for y, v in by.items()))


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
