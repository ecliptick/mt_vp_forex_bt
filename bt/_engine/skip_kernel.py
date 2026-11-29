"""Numba skip-ahead for the bar loop: replays the bars where nothing happens and returns the first bar where something does.

The Python loop in vp_multi_target_engine stays the only place events are handled. This kernel only advances the open trades'
peak / trail state across quiet bars, using the same arithmetic in the same order as the loop, and stops at the first bar k
where any of these holds: an open trade hits its stop, target, trail or max hold; a pending order touches (k > placed bar)
or its zone dies; k is a signal bar. State is committed only for bars < k, so the loop then processes bar k from exactly
the state it would have reached bar by bar.
"""
import numpy as np
from numba import njit

MODE_CODE = {'chandelier': 1, 'giveback': 2, 'combined': 3}  # anything else: no trail level (matches _trail_level_usd)


@njit(cache=True)
def _trail_level(entry, peak, d, atr, k, gb, mode):
    chand = 0.0
    give = 0.0
    if mode == 1 or mode == 3:
        chand = peak - d * k * atr
    if mode == 2 or mode == 3:
        give = entry + (peak - entry) * (1.0 - gb)
    if mode == 1:
        return chand
    if mode == 2:
        return give
    if chand == 0.0:
        return give
    if give == 0.0:
        return chand
    if d > 0:
        return chand if chand > give else give
    return chand if chand < give else give


@njit(cache=True)
def next_event_bar(i0, end, high, low, times,
                   o_dir, o_entry, o_stop, o_tgt, o_peak, o_tact, o_tstop, o_tatr, o_act, o_gb, o_mode, o_on, o_t0, max_hold_ns, trail_k,
                   p_dir, p_entry, p_death, p_placed):
    """First bar in [i0, end) with an event, else `end`. Mutates o_peak / o_tact / o_tstop to their state before that bar."""
    m = o_dir.shape[0]
    if m == 0 and p_dir.shape[0] == 0:
        return end
    peak = np.empty(m)
    tact = np.empty(m, dtype=np.int8)
    tstop = np.empty(m)
    for k in range(i0, end):
        h = high[k]
        lo = low[k]
        for q in range(p_dir.shape[0]):
            if p_death[q] > 0 and p_death[q] <= k:
                return k
            if k > p_placed[q] and ((p_dir[q] > 0 and lo <= p_entry[q]) or (p_dir[q] < 0 and h >= p_entry[q])):
                return k
        for t in range(m):
            d = o_dir[t]
            pk = o_peak[t]
            ta = o_tact[t]
            ts = o_tstop[t]
            hit = False
            if o_on[t] and o_tatr[t] > 0.0:
                if d > 0:
                    if h > pk:
                        pk = h
                    mfe = pk - o_entry[t]
                else:
                    if pk == 0.0 or lo < pk:
                        pk = lo
                    mfe = o_entry[t] - pk
                if ta == 0 and mfe >= o_act[t]:
                    ta = 1
                if ta == 1:
                    lvl = _trail_level(o_entry[t], pk, d, o_tatr[t], trail_k, o_gb[t], o_mode[t])
                    if lvl != 0.0:
                        if d > 0:
                            if ts == 0.0 or lvl > ts:
                                ts = lvl
                            hit = lo <= ts
                        else:
                            if ts == 0.0 or lvl < ts:
                                ts = lvl
                            hit = h >= ts
            if d > 0:
                hit = hit or h >= o_tgt[t] or lo <= o_stop[t]
            else:
                hit = hit or lo <= o_tgt[t] or h >= o_stop[t]
            if hit or (max_hold_ns > 0.0 and times[k] - o_t0[t] >= max_hold_ns):
                return k
            peak[t] = pk
            tact[t] = ta
            tstop[t] = ts
        for t in range(m):  # quiet bar: commit
            o_peak[t] = peak[t]
            o_tact[t] = tact[t]
            o_tstop[t] = tstop[t]
    return end
