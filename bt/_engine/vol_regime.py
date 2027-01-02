"""Calm or volatile: is gold more volatile than usual, judged from finished minutes only? One definition for the engine and the lab.

Realized volatility (log) of the last 1 hour, 4 hours and 1 day, each minus its own median at that clock time over the 60 days before, averaged.
Volatile from UP above usual, calm again below usual. Before START it is unknown: neither volatile nor calm. A live run needs 180 calendar days of minutes first: 60 gave another state in 5% of moments."""
import numpy as np
import pandas as pd

STATES = ('Volatile (rolling)', 'Calm (rolling)')  # part of strategy names, never reword
MIN, GRID, UP, START = 60 * 10**9, 5, 0.2, '2024-04-01'
WINDOWS = (60, 240, 1380)  # market minutes: 1 hour, 4 hours, 1 day


def minutes(t, h, l, c):
    """Minute number and last close of every minute that traded."""
    m = t // MIN
    a = np.flatnonzero(np.r_[True, m[1:] != m[:-1]])
    return m[a], c[np.r_[a[1:], len(m)] - 1]


def reading(m, c):
    """Per 5 minutes: the minute it is known from, and volatility above usual (log)."""
    r2, j = pd.Series(np.r_[0, np.diff(np.log(c))] ** 2), np.flatnonzero(m[1:] // GRID != m[:-1] // GRID)
    q, z = m[j + 1], 0
    for w in WINDOWS:
        v = pd.Series(.5 * np.log(r2.rolling(w, min_periods=w).sum().to_numpy()[j] / w + 1e-10))
        z = z + (v - v.groupby(q % 1440 // GRID).transform(lambda x: x.shift(1).rolling(60, min_periods=20).median())).to_numpy() / len(WINDOWS)
    return q, z


def hold(z):
    """On above UP, off only below 0."""
    s, on = np.zeros(len(z), bool), False
    for i, v in enumerate(z):
        if v == v:
            on = v >= 0 if on else v > UP
        s[i] = on
    return s


def states(t, h, l, c):
    """Times from which a row is known, volatility above usual (log), and times x STATES."""
    q, z = reading(*minutes(t, h, l, c))
    on, known = hold(z), (np.isfinite(z).cumsum() > 0) & (q * MIN >= pd.Timestamp(START).value)
    return q * MIN, z.astype(np.float32), np.stack([on & known, ~on & known], 1)


def over(at, on, ns):
    """Per entry time: from when the state (one of the columns of `on`) it was made in no longer holds; the largest int64 if it still does or none held."""
    out, i = np.full(len(ns), np.iinfo(np.int64).max), np.searchsorted(at, ns, 'right') - 1
    for s in on.T:
        k = np.flatnonzero((i >= 0) & s[np.maximum(i, 0)])
        off = np.r_[np.flatnonzero(~s), len(at)]
        out[k] = np.r_[at, out.dtype.type(np.iinfo(np.int64).max)][off[np.searchsorted(off, i[k])]]
    return out


def gate(t, h, l, c, state):
    """allowed(time_ns) -> bool: is the market in this state ('calm' or 'volatile') at that moment?"""
    at, _, on = states(t, h, l, c)
    on = on[:, ('volatile', 'calm').index(state)]
    k = np.flatnonzero(np.diff(on, prepend=False))  # where it changes, so that asking on every bar is cheap
    edge, n, lo, hi, now = at[k], len(k), 0, 0, False

    def allowed(ns):
        nonlocal lo, hi, now
        if not lo <= ns < hi:
            i = int(np.searchsorted(edge, ns, 'right'))
            lo, hi, now = int(edge[i - 1]) if i else -2**63, int(edge[i]) if i < n else 2**63, i % 2 == 1
        return now
    allowed.edge = edge  # an engine that skips bars must stop here
    return allowed
