import pandas as pd

from runtime.whitelist.refit import pick, walk_forward


def test_pick_rule():
    T = pd.DataFrame({'sig': ['a'] * 10 + ['b'] * 9 + ['c'] * 12 + ['d'] * 10, 'net': [1.0] * 10 + [2.0] * 9 + [-1.0] * 12 + [3.0] * 10})
    assert pick(T, 30, 10) == ['a', 'd'] and pick(T, 1, 10) == ['d']


def test_walk_forward_uses_only_closed_trades():
    wk = pd.Timestamp('2025-01-06', tz='UTC').value
    T = pd.DataFrame({'sig': ['a', 'a'], 'entry_ns': [wk - 10, wk + 10], 'exit_ns': [wk + 5, wk + 20], 'net': [1.0, 1.0]})
    seen = []
    walk_forward(T, '2025-01-06', lambda w: seen.append(T[T.exit_ns < w]) or {'sig': {'a'}})
    assert all(len(x) == 0 for x in seen)  # the first trade closed after the Monday, so it is not visible
