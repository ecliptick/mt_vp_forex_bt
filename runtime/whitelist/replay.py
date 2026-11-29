"""Exact engine replay of a shadow run: whitelist, per-side cap and contra-close applied to shadow trades in bar order.

The shadow must be run with contra-close off and the cap off (`shadow --set contra_close=false`): then every trade's entry,
exit and per-oz P&L are its own, and the only things the whitelisted engine adds are, per bar, in the engine's order:
  1. order placement: the key must be on that week's list, and fewer than `cap` trades open on the side
  2. fills (trade-id order): the cap again
  3. contra-close, on every bar with a fill and the bar after an exit: if avg short entry - avg long entry >= distance,
     net min(long qty, short qty) at that bar's close, pro-rata across every open trade (spread on the netted qty)
  4. exits: what is left of each trade closes at its shadow exit, P&L scaled by the remaining qty
Output has one row per leg, same columns as the shadow (a contra-split trade = several rows with the same tid).

    python -m runtime.whitelist.replay shadow_nocontra.csv --start 2024-01-01 --end 2026-11-23 --out legs.csv
"""
import argparse
from collections import defaultdict
import numpy as np
import pandas as pd


def replay(T: pd.DataFrame, times: np.ndarray, close: np.ndarray, schedule, cap: int, contra_usd: float, spread: float) -> pd.DataFrame:
    assert 'placed_ns' in T.columns and (T.reason != 'contra_close').all(), 'need a contra-off shadow with placed_ns (runtime.whitelist.shadow)'
    starts = np.asarray(schedule[0], dtype=np.int64)
    sets = [frozenset(k) for k in schedule[1]] + [frozenset()]  # [-1]: before the first week, trade nothing
    bar = lambda ns: np.searchsorted(times, ns.to_numpy(np.int64))
    T = T.assign(pb=bar(T.placed_ns), eb=bar(T.entry_ns), xb=bar(T.exit_ns))
    on_list = [s in sets[k] for s, k in zip(T.sig, np.searchsorted(starts, T.placed_ns.to_numpy(np.int64), 'right') - 1)]
    T = T[on_list]
    rows = {r.tid: r for r in T.itertuples(index=False)}
    by_pb, by_eb, by_xb = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in rows.values():
        by_pb[r.pb].append(r.tid); by_eb[r.eb].append(r.tid); by_xb[r.xb].append(r.tid)
    placed = set()
    open_q: dict[int, float] = {}  # tid -> remaining qty
    legs = []
    n_side = lambda d: sum(rows[t].d == d for t in open_q)
    contra_next = False
    for b in sorted(set(by_pb) | set(by_eb) | set(by_xb) | {x + 1 for x in by_xb}):
        for t in by_pb.get(b, ()):  # placement: open count before this bar's fills; exits of this bar still count
            if n_side(rows[t].d) < cap or cap <= 0:
                placed.add(t)
        filled = False
        for t in sorted(by_eb.get(b, ())):
            if t in placed and (cap <= 0 or n_side(rows[t].d) < cap):
                open_q[t] = rows[t].qty; filled = True
        if (filled or contra_next) and contra_usd > 0 and open_q:
            lq = sum(q for t, q in open_q.items() if rows[t].d > 0); sq = sum(q for t, q in open_q.items() if rows[t].d < 0)
            if lq > 0 and sq > 0:
                ls = sum(q * rows[t].entry for t, q in open_q.items() if rows[t].d > 0)
                ss = sum(q * rows[t].entry for t, q in open_q.items() if rows[t].d < 0)
                if ss / sq - ls / lq >= contra_usd:
                    m, px = min(lq, sq), float(close[b])
                    for t, q in list(open_q.items()):
                        r = rows[t]; net_q = q * m / (lq if r.d > 0 else sq)
                        if net_q <= 1e-12:
                            continue
                        legs.append(r._replace(exit_ns=int(times[b]), exit=px, qty=net_q, net=(px - r.entry) * r.d * net_q - spread * net_q, reason='contra_close'))
                        if q - net_q > 1e-12:
                            open_q[t] = q - net_q
                        else:
                            del open_q[t]
        contra_next = False
        for t in by_xb.get(b, ()):
            if t in open_q:
                q = open_q.pop(t); r = rows[t]
                legs.append(r._replace(qty=q, net=r.net * q / r.qty)); contra_next = True
    out = pd.DataFrame(legs, columns=list(T.columns))
    return out.drop(columns=['pb', 'eb', 'xb']).sort_values(['exit_ns', 'tid']).reset_index(drop=True)
# The engine evaluates contra after a placement too, but a placement does not change the open set, so it cannot fire there.


def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument('shadow'); ap.add_argument('--start', required=True); ap.add_argument('--end', required=True)
    ap.add_argument('--wf-start', default='2024-04-01'); ap.add_argument('--min-n', type=int, default=20)
    ap.add_argument('--keys-from', help='shadow csv the weekly lists are picked from (default: the replayed shadow itself)')
    ap.add_argument('--out')
    a = ap.parse_args()
    from bt import optimal_config as oc
    from runtime.sweeps.cached_sweep import DEFAULT_DATA, load_bars
    from runtime.whitelist.refit import weekly_schedule, stats, merge_legs
    T = pd.read_csv(a.shadow)
    sched = weekly_schedule(pd.read_csv(a.keys_from) if a.keys_from else T, a.wf_start, a.end, min_n=a.min_n)
    bars = load_bars(DEFAULT_DATA, a.start, a.end)
    L = replay(T, bars['time'].values.astype('datetime64[ns]').astype('int64'), bars['close'].to_numpy(float), sched, oc.MAX_SAME_DIR_OPEN,
               oc.CONTRA_CLOSE_DISTANCE_USD if oc.CONTRA_CLOSE else 0.0, oc.SPREAD_USD)
    print('replay', stats(merge_legs(L)), f'legs={len(L)}')
    if a.out:
        L.to_csv(a.out, index=False)


if __name__ == '__main__':
    main()
