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


def test_weekly_schedule_only_sees_closed_trades():
    from runtime.whitelist.refit import weekly_schedule
    mon = pd.Timestamp('2025-01-06', tz='UTC').value
    T = pd.DataFrame({'sig': ['long|a'] * 2, 'entry_ns': [mon - 100, mon - 50], 'exit_ns': [mon - 10, mon + 10], 'd': 1, 'entry': [1.0, 2.0], 'net': [1.0, 1.0]})
    weeks, keys = weekly_schedule(T, '2025-01-06', '2025-01-14', min_n=1)
    assert weeks[0] == mon and keys[0] == ['long|a']  # one trade closed before Monday
    weeks, keys = weekly_schedule(T, '2025-01-06', '2025-01-14', min_n=2)
    assert keys[0] == [] and keys[1] == ['long|a']  # the second closes after Monday 6th, visible from Monday 13th
