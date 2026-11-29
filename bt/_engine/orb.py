from __future__ import annotations
import numpy as np
import pandas as pd

_MIN = 60_000_000_000


def ny_orb_side(t_ns: np.ndarray, high: np.ndarray, low: np.ndarray, close: np.ndarray, *, or_minutes: int = 15) -> np.ndarray:
    """Per 1s bar: +1 long-only, -1 short-only, 0 no entries.

    The day runs from one 09:30 New York open to the next. Its side is set by the first 1-minute close outside the
    opening range (09:30 + or_minutes), and applies from the bar after that minute closes (no look-ahead).
    """
    t = pd.DatetimeIndex(np.asarray(t_ns, dtype=np.int64).view('datetime64[ns]'), tz='UTC')  # int view: no object round-trip
    m1 = pd.DataFrame({"h": high, "l": low, "c": close}, index=t).resample("1min").agg({"h": "max", "l": "min", "c": "last"}).dropna()
    ny = m1.index.tz_convert("America/New_York")
    mins = (ny.hour * 60 + ny.minute).to_numpy()
    # NY session date: minutes before 09:30 belong to the previous session
    sess = (ny - pd.Timedelta(minutes=570)).normalize().tz_localize(None).to_numpy()
    in_or = (mins >= 570) & (mins < 570 + or_minutes)
    side = np.zeros(len(t_ns), dtype=np.int8)
    m_ns = m1.index.asi8
    h1, l1, c1 = m1.h.to_numpy(), m1.l.to_numpy(), m1.c.to_numpy()
    starts = np.r_[0, np.flatnonzero(sess[1:] != sess[:-1]) + 1, len(m1)]
    for a, b in zip(starts[:-1], starts[1:]):
        o = np.flatnonzero(in_or[a:b]) + a
        if o.size < or_minutes // 2:
            continue  # session without a usable opening range
        hi, lo = h1[o].max(), l1[o].min()
        after = np.arange(o[-1] + 1, b)
        brk = after[(c1[after] > hi) | (c1[after] < lo)]
        if not brk.size:
            continue
        k = brk[0]; d = 1 if c1[k] > hi else -1
        s0 = np.searchsorted(t_ns, m_ns[k] + _MIN)          # first 1s bar after the break minute closed
        s1 = np.searchsorted(t_ns, m_ns[b - 1] + _MIN)      # end of this session
        side[s0:s1] = d
    return side
