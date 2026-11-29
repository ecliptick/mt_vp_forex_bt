"""Refit the structure whitelist from shadow trades, and check the rule with a weekly walk-forward.

Rule: signatures with >= MIN_N trades and EV > 0 (top TOP by EV if TOP > 0; gold c6: no cap, min 20). The walk-forward refits every Monday 00:00 UTC from
trades that CLOSED before it and scores that week's entries, so it never sees the trades it is scored on.
The shadow file must be uncapped (runtime.whitelist.shadow); the selected trades are then replayed through the per-side
cap (--cap, default the recipe's MAX_SAME_DIR_OPEN) so the walk-forward matches what the capped engine would take.

    python -m runtime.whitelist.refit runtime/whitelist/shadow.csv [--top 0 --min-n 20 --wf-start 2024-04-01 --out keys.json]
"""
import argparse, json
import numpy as np
import pandas as pd


def pick(T: pd.DataFrame, top: int, min_n: int, col: str = 'sig') -> list[str]:
    T = T[T[col].notna() & (T[col] != '')]  # no signature yet (MACD warm-up): no key
    p = T.groupby(col).net.agg(['size', 'mean'])
    p = p[(p['size'] >= min_n) & (p['mean'] > 0)]
    return sorted((p.nlargest(top, 'mean') if top > 0 else p).index)


def stats(x: pd.DataFrame) -> str:
    if x.empty:
        return 'n=0'
    d = x.groupby(pd.to_datetime(x.entry_ns, utc=True).dt.date).net.sum(); eq = d.cumsum()
    q = x.groupby(pd.to_datetime(x.entry_ns, utc=True).dt.tz_localize(None).dt.to_period('Q').astype(str)).net.sum().round(0).astype(int).to_dict()
    return (f'n={len(x)} net=${x.net.sum():.0f} EV=${x.net.mean():.2f} maxDD=${(eq.cummax().clip(lower=0) - eq).max():.0f} '
            f'sharpe={d.mean() / d.std() * np.sqrt(365):.2f} quarters={q}')


def merge_legs(T: pd.DataFrame) -> pd.DataFrame:
    """One row per entry: contra-close splits a trade into partial-close legs, which must not count as separate trades."""
    T = T.fillna({'msig': ''}) if 'msig' in T.columns else T
    return T.groupby(['entry_ns', 'd', 'entry', 'sig'] + (['msig'] if 'msig' in T.columns else []), as_index=False).agg(exit_ns=('exit_ns', 'max'), net=('net', 'sum')).sort_values('entry_ns')


def weekly_schedule(T: pd.DataFrame, start: str, end: str, min_n: int = 20, top: int = 0) -> tuple[list[int], list[list[str]]]:
    """Engine whitelist schedule: for each Monday 00:00 UTC in [start, end), the keys picked from trades that CLOSED before it."""
    T = merge_legs(T)
    weeks = pd.date_range(pd.Timestamp(start, tz='UTC').to_period('W-SUN').start_time.tz_localize('UTC'), pd.Timestamp(end, tz='UTC'), freq='W-MON')
    weeks = [w.value for w in weeks if w >= pd.Timestamp(start, tz='UTC')]
    return weeks, [pick(T[T.exit_ns < w], top, min_n) for w in weeks]


def walk_forward(T: pd.DataFrame, start: str, choose) -> pd.DataFrame:
    """choose(cutoff_ns) -> {column: keys}: a trade passes if it is on any of the lists in the week starting at cutoff_ns."""
    def keep(g, c):
        m = pd.Series(False, index=g.index)
        for col, keys in c.items():
            m |= g[col].isin(keys)
        return g[m]
    wk = pd.to_datetime(T.entry_ns, utc=True).dt.tz_localize(None).dt.to_period('W-SUN').dt.start_time.dt.tz_localize('UTC').astype('int64')
    s = pd.Timestamp(start, tz='UTC').value
    return pd.concat([keep(g, choose(w)) for w, g in T.groupby(wk) if w >= s] or [T.iloc[:0]])


def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument('shadow')
    ap.add_argument('--top', type=int, default=0); ap.add_argument('--min-n', type=int, default=20)
    ap.add_argument('--wf-start', default='2024-04-01'); ap.add_argument('--out', help='json: the list the engine would trade from now on (keys picked on every trade that closed)')
    ap.add_argument('--cap', type=int, default=None, help='per-side open cap replayed on selected trades; default recipe MAX_SAME_DIR_OPEN, 0 = none')
    a = ap.parse_args()
    from bt import optimal_config as oc
    from runtime.whitelist.cap import apply_cap
    cap = oc.MAX_SAME_DIR_OPEN if a.cap is None else a.cap
    C = (lambda X: apply_cap(X, cap)) if cap > 0 else (lambda X: X)
    T = pd.read_csv(a.shadow)
    T = merge_legs(T)
    cols = {'structure': 'sig', **({'macd': 'msig'} if 'msig' in T.columns else {})}  # list name -> signature column
    one = lambda X, col: set(pick(X, a.top, a.min_n, col))
    s = pd.Timestamp(a.wf_start, tz='UTC').value
    print(f'cap {cap or "off"} per side')
    for name, col in cols.items():
        print(f'walk-forward {name:9s}', stats(C(walk_forward(T, a.wf_start, lambda w: {col: one(T[T.exit_ns < w], col)}))))
    if len(cols) > 1:
        print('walk-forward either   ', stats(C(walk_forward(T, a.wf_start, lambda w: {c: one(T[T.exit_ns < w], c) for c in cols.values()}))))
    print('no whitelist          ', stats(C(T[T.entry_ns >= s])))
    wf = walk_forward(T, a.wf_start, lambda w: {'sig': one(T[T.exit_ns < w], 'sig')})
    if a.out:  # same rule as weekly_schedule's next week; same {"structure", "macd"} format as the other repos
        json.dump({name: sorted(one(T, col)) for name, col in {'structure': 'sig', 'macd': 'msig'}.items() if col in T.columns} | ({} if 'msig' in T.columns else {'macd': []}),
                  open(a.out, 'w'), indent=1); print('->', a.out)
    print('rejected by walk-fwd  ', stats(T[(T.entry_ns >= s) & ~T.index.isin(wf.index)]), '(uncapped; negative net = the filter removes losers, not just trades)')


if __name__ == '__main__':
    main()
