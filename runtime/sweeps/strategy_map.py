"""Draw a full grid of entries, exits, whitelists, caps and contra-close in grey and the canonical recipe in colour (strategy-map skill).

    python -m runtime.sweeps.strategy_map [--rebuild] [--sizes] [--vol] [--check N]

Entries come from the engine itself (whitelist, cap and contra-close off), one run per gap size and volatility gate; ORB only removes orders. Which
orders fill does not depend on the exits, so every stop, target and trail is walked once per trade on the 1 s bars and then combined, in
the engine's order: stop, trail, target, each filled at its level. Each cell picks its weekly whitelist from its own uncapped trades, contra-close included,
as cached_sweep does, and then goes through placement, cap and contra-close bar by bar (the rules of runtime.whitelist.replay).
The dates are those of the FVG book map. The grid is cached in _results/strategy_map/; --rebuild recomputes it after an engine change
or new data; --sizes only replays the saved trades again, at fixed size and with each trade sized to its stop, --vol only those per volatility state. --check N runs the canonical and N random cells in the engine and compares every trade count and net.
"""
import argparse
import itertools
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock

import numpy as np
import pandas as pd
from numba import njit, prange

from bt._engine.skip_kernel import MODE_CODE, _trail_level
from bt.recipes import CONTRA, LISTS, ORBS, SIDES as SIDE_OF, STOPS, TARGETS, TRAILS, VOLS, engine

ROOT = Path(__file__).resolve().parents[2]
RES = ROOT / 'runtime' / 'sweeps' / '_results'
STORE = RES / 'strategy_map'
START, END, WF, DAY, WEEK = '2024-01-01', '2026-12-11', '2024-04-01', 86400 * 10**9, 7 * 86400 * 10**9
SIDES, LISTS = tuple(SIDE_OF), tuple(LISTS)
GAPS = (0.3, 0.6, 1.2)
SETS = list(itertools.product(GAPS, VOLS, ORBS))
EXITS = [(s, g, *t) for s in STOPS for g in TARGETS for t in TRAILS if (g, t[0]) != ('None', 'Off')]
CAPS = (3, 5, 10, 20)
CELLS = list(itertools.product(range(len(EXITS)), CONTRA, LISTS, CAPS))  # the row order inside one entry set
VOL = 'Volatility state'  # made and explained by runtime/sweeps/vol_gate.py of the OB repo; read at the fill. 'Volatility gate' is the engine's old one
VOL_ORDER = ('–', 'Volatile (rolling)', 'Calm (rolling)')  # labels are part of strategy names, never reword
VOL_FILE = ROOT.parent / 'sniper_ob_engulf_engine_forex' / 'runtime' / 'sweeps' / '_results' / 'lab' / 'gates' / 'vol_state.npz'
VOL_CAPS = (5, 20)
VOL_SETS = [(g, 'Off', o, v) for g, o, v in itertools.product(GAPS, ORBS, VOL_ORDER[1:])]  # the states replace the old gate
PARAMS = ('Side', 'Gap', 'Volatility gate', 'ORB', 'Stop', 'Target', 'Trail', 'Arming', 'Whitelist', 'Cap', 'Contra-close', 'Size by stop', VOL)
ORDER = {'Side': SIDES, 'Gap': tuple(f'${g:.2f}' for g in GAPS), 'Volatility gate': tuple(VOLS), 'ORB': tuple(ORBS), 'Stop': tuple(STOPS), 'Target': tuple(TARGETS),
         'Trail': tuple(dict.fromkeys(t for t, _ in TRAILS)), 'Arming': tuple(dict.fromkeys(a for _, a in TRAILS)), 'Whitelist': LISTS, 'Cap': tuple(map(str, CAPS)), 'Contra-close': tuple(CONTRA), 'Size by stop': ('–', 'Equal risk'), VOL: VOL_ORDER}
CANON = {'Side': SIDES[0], 'Gap': '$0.30', 'Volatility gate': 'On', 'ORB': '–', 'Stop': 'HVN (max $15)', 'Target': '3rd HVN', 'Trail': 'Canonical', 'Arming': '–', 'Whitelist': 'Weekly', 'Cap': '20', 'Contra-close': '$5', 'Size by stop': '–', VOL: '–'}
SIZES = ('', False), ('_scaled', True)  # file ending, is each trade sized to its stop
SIZE_STOP_MIN = 2.0  # USD: a tighter stop is sized as if it were this wide, or a few trades with a tiny stop would rule the result
WHY = ('Stop', 'Trail', 'Target', 'Still open', 'Contra-close', 'State over')


@njit(parallel=True)
def legs(H, L, i0, e, d, sl, tp, atr, act, gb, mode, k, sb, gb_, tb, px):
    """First bar at which each stop, target and trail of every trade is hit; len(H) = never. px = the trail's level on that bar.
    Blocks of bars whose range reaches no level that is still open are skipped whole."""
    N, B = len(H), 512
    top, low = np.empty(N // B), np.empty(N // B)
    for x in prange(N // B):
        top[x], low[x] = H[x * B:x * B + B].max(), L[x * B:x * B + B].min()
    for i in prange(len(i0)):
        S, G, R = sl.shape[1], tp.shape[1], act.shape[1]
        sb[i], gb_[i], tb[i] = N, N, N
        far, z, pk = sl[i].max(), 0 if d[i] > 0 else 1, e[i]
        g_left = 0
        for g in range(G):
            g_left += tp[i, g] < 1e8
        t_left = 0
        for r in range(R):
            t_left += mode[z, r] > 0
        if atr[i] <= 0:
            t_left = R + 1  # the trail never starts: only the stop can end the walk
        j, up = i0[i] - 1, d[i] > 0
        while j + 1 < N:
            j += 1
            while j % B == 0 and j // B < len(top):
                x = j // B
                bad, good = (low[x], top[x]) if up else (top[x], low[x])
                p2 = max(pk, good) if up else min(pk, good)
                hit = (bad - (e[i] - d[i] * far)) * d[i] <= 0
                for s in range(S):
                    hit |= sb[i, s] == N and (bad - (e[i] - d[i] * sl[i, s])) * d[i] <= 0
                for g in range(G):
                    hit |= gb_[i, g] == N and tp[i, g] < 1e8 and (good - (e[i] + d[i] * tp[i, g])) * d[i] >= 0
                if atr[i] > 0:
                    for r in range(R):
                        hit |= tb[i, r] == N and mode[z, r] > 0 and (p2 - e[i]) * d[i] >= act[i, r] and (bad - _trail_level(e[i], p2, d[i], atr[i], k[r], gb[z, r], mode[z, r])) * d[i] <= 0
                if hit:
                    break
                pk = p2
                j += B
            if j >= N:
                break
            pk = max(pk, H[j]) if up else min(pk, L[j])
            bad, good = (L[j], H[j]) if up else (H[j], L[j])
            for s in range(S):
                if sb[i, s] == N and (bad - (e[i] - d[i] * sl[i, s])) * d[i] <= 0:
                    sb[i, s] = j
            for g in range(G):
                if gb_[i, g] == N and tp[i, g] < 1e8 and (good - (e[i] + d[i] * tp[i, g])) * d[i] >= 0:
                    gb_[i, g] = j
                    g_left -= 1
            if atr[i] > 0:
                mfe = (pk - e[i]) * d[i]
                for r in range(R):
                    if tb[i, r] == N and mode[z, r] > 0 and mfe >= act[i, r]:
                        lv = _trail_level(e[i], pk, d[i], atr[i], k[r], gb[z, r], mode[z, r])
                        if (bad - lv) * d[i] <= 0:
                            tb[i, r], px[i, r] = j, lv
                            t_left -= 1
            if (bad - (e[i] - d[i] * far)) * d[i] <= 0 or (g_left == 0 and t_left == 0):
                break


@njit(nogil=True)
def exits(sb, gb, tb, px, sl, tp, e, d, s, g, r, last_px, N, cb, cp):
    """cb, cp = bar and price at which a trade closes because its volatility state is over (N = never); exits of the same second come first."""
    n = len(e)
    b, out, why = np.empty(n, np.int64), np.empty(n), np.empty(n, np.int64)
    for i in range(n):
        x, y, z = sb[i, s], tb[i, r], gb[i, g]
        m = min(x, y, z)
        if cb[i] < m:
            b[i], out[i], why[i] = cb[i], cp[i], 5
        elif m == N:
            b[i], out[i], why[i] = N - 1, last_px, 3
        elif x == m:
            b[i], out[i], why[i] = m, e[i] - d[i] * sl[i, s], 0
        elif y == m:
            b[i], out[i], why[i] = m, px[i, r], 1
        else:
            b[i], out[i], why[i] = m, e[i] + d[i] * tp[i, g], 2
    return b, out, why


@njit(nogil=True)
def sim(t, C, w0, dclose, pb, po, eb, e, d, xb, xo, xpx, xwhy, ok, cap, contra, cost, size, P, H, net, end, why):
    """One book with size[i] ounces per trade: placement, cap, fills, contra-close, exits, in the engine's bar order. Fills net, last exit bar and reason per trade (end -1 = not taken); adds daily marked-to-market P&L to P (side x day) if it has any days, and to H (side x 2 x day) the ounces held at the start of each day and on average during it, as net_position() of the skill."""
    n, N = len(e), len(C)
    qty, placed, at = np.zeros(n), np.zeros(n, np.bool_), np.empty(n, np.int64)
    book, m = np.empty(n, np.int64), 0  # open trades
    side, tot = np.zeros(2, np.int64), np.zeros(2)  # how many are open, and their size
    net[:], end[:], why[:] = 0.0, -1, -1
    ip = ie = ix = 0
    again, peak = N + 1, np.zeros(3)

    def leg(i, q, b, pnl):
        z = 0 if d[i] > 0 else 1
        net[i] += pnl
        if P.shape[1]:
            a, x, prev = (t[eb[i]] - w0) // DAY, (t[b] - w0) // DAY, 0.0
            for h in range(a, x):
                v = (dclose[h] - e[i]) * d[i] * q
                P[z, h] += v - prev
                prev = v
            P[z, x] += pnl - prev
        if H.shape[2]:
            for h in range((t[eb[i]] - w0) // DAY, (t[b] - w0) // DAY + 1):
                lo = w0 + h * DAY
                H[z, 0, h] += d[i] * q * (t[eb[i]] < lo)
                H[z, 1, h] += d[i] * q * (min(t[b], lo + DAY) - max(t[eb[i]], lo)) / DAY

    while ip < n or ie < n or ix < n:
        b = again
        if ip < n: b = min(b, pb[po[ip]])
        if ie < n: b = min(b, eb[ie])
        if ix < n: b = min(b, xb[xo[ix]])
        while ip < n and pb[po[ip]] == b:
            i = po[ip]
            ip += 1
            placed[i] = ok[i] and (cap == 0 or side[0 if d[i] > 0 else 1] < cap)
        look = b == again
        again = N + 1
        while ie < n and eb[ie] == b:
            i, z = ie, 0 if d[ie] > 0 else 1
            ie += 1
            if placed[i] and (cap == 0 or side[z] < cap):
                qty[i], at[i], book[m] = size[i], m, i
                m += 1
                side[z] += 1
                look = True
        if look:
            tot[:] = 0.0
            ls = ss = 0.0
            for q in range(m):
                i = book[q]
                if d[i] > 0:
                    tot[0] += qty[i]; ls += qty[i] * e[i]
                else:
                    tot[1] += qty[i]; ss += qty[i] * e[i]
            peak[0], peak[1], peak[2] = max(peak[0], tot[0]), max(peak[1], tot[1]), max(peak[2], tot[0] + tot[1])
            if contra > 0 and tot[0] > 0 and tot[1] > 0 and ss / tot[1] - ls / tot[0] >= contra:
                hit, k = min(tot[0], tot[1]), 0
                for q in range(m):
                    i = book[q]
                    z = 0 if d[i] > 0 else 1
                    c = qty[i] * hit / tot[z]
                    if c > 1e-12:
                        leg(i, c, b, ((C[b] - e[i]) * d[i] - cost) * c)
                        end[i], why[i] = b, 4
                        qty[i] -= c
                    if qty[i] > 1e-12:
                        book[k], at[i] = i, k
                        k += 1
                    else:
                        qty[i] = 0.0
                        side[z] -= 1
                m = k
        while ix < n and xb[xo[ix]] == b:
            i = xo[ix]
            ix += 1
            if qty[i] > 0:
                leg(i, qty[i], b, ((xpx[i] - e[i]) * d[i] - cost) * qty[i])
                end[i], why[i], qty[i] = b, xwhy[i], 0.0
                side[0 if d[i] > 0 else 1] -= 1
                m -= 1
                book[at[i]] = book[m]
                at[book[m]] = at[i]
                again = b + 1 if b + 1 < N else N + 1
        if again == b + 1 and m == 0:
            again = N + 1
    return peak


@njit(nogil=True)
def weekly(t, w0, pb, po, end, net, sig, nsig):
    """Trades placed in a week whose signature had EV > 0 over 20+ uncapped trades closed before that week."""
    n = len(net)
    order, k, n_, s_, ok, good, week = np.argsort(end), 0, np.zeros(nsig), np.zeros(nsig), np.zeros(n, np.bool_), np.zeros(nsig, np.bool_), -1
    for i in po:
        if t[pb[i]] < w0:
            continue
        w = (t[pb[i]] - w0) // WEEK
        if w != week:
            week = w
            while k < n and t[max(end[order[k]], 0)] < w0 + w * WEEK:
                q = order[k]
                k += 1
                if end[q] >= 0:
                    n_[sig[q]] += 1; s_[sig[q]] += net[q]
            good = (n_ >= 20) & (s_ > 0)
        ok[i] = good[sig[i]]
    return ok


@njit(nogil=True)
def book_of(t, C, w0, dclose, a, xb, xpx, xwhy, contra, lst, cap, cost, size, P, H, memo, fresh):
    """The whole chain for one cell. The whitelist is judged at 1 oz per trade whatever the size. Each side is rescaled so that its trades average 1 oz, by the factor given last; memo keeps the whitelist of an exit and contra pair between caps."""
    pb, po, eb, e, d, sig, nsig = a
    n = len(e)
    xo, net, end, why = np.argsort(xb), np.empty(n), np.empty(n, np.int64), np.empty(n, np.int64)
    if lst == 0:
        if fresh:
            sim(t, C, w0, dclose, pb, po, eb, e, d, xb, xo, xpx, xwhy, np.ones(n, np.bool_), 0, contra, cost, np.ones(n), np.zeros((2, 0)), np.zeros((2, 2, 0)), net, end, why)
            memo[:] = weekly(t, w0, pb, po, end, net, sig, nsig)
        ok = memo
    else:
        ok = t[pb] >= w0
    peak = sim(t, C, w0, dclose, pb, po, eb, e, d, xb, xo, xpx, xwhy, ok, cap, contra, cost, size, P, H, net, end, why)
    count, total, unit = np.zeros(2), np.zeros(2), np.ones(2)
    for i in range(n):
        if end[i] >= 0:
            count[0 if d[i] > 0 else 1] += 1
            total[0 if d[i] > 0 else 1] += size[i]
    for z in range(2):
        if count[z]:
            unit[z] = count[z] / total[z]
        P[z] *= unit[z]
    both = count.sum() / total.sum() if count.any() else 1.0
    return net, end, why, peak * np.array([unit[0], unit[1], both]), unit, both


@njit(parallel=True)
def grid(t, C, w0, dclose, a, sb, gb, tb, px, sl, tp, ex, contras, caps, cost, scaled, P, M, cb, cp):
    n, N, per = len(a[3]), len(C), len(contras) * 2 * len(caps)
    for c in prange(len(ex)):
        b, out, why = exits(sb, gb, tb, px, sl, tp, a[3], a[4], ex[c, 0], ex[c, 1], ex[c, 2], C[-1], N, cb, cp)
        memo, size = np.empty(n, np.bool_), 1 / np.maximum(sl[:, ex[c, 0]], SIZE_STOP_MIN) if scaled else np.ones(n)
        for x in range(len(contras)):
            for l in range(2):
                for k in range(len(caps)):
                    r = c * per + (x * 2 + l) * len(caps) + k
                    net, end, _, peak, unit, _ = book_of(t, C, w0, dclose, a, b, out, why, contras[x], l, caps[k], cost, size, P[r], np.zeros((2, 2, 0)), memo, k == 0)
                    for i in range(n):
                        if end[i] >= 0:
                            z = 0 if a[4][i] > 0 else 1
                            M[r, z] += 1
                            M[r, 2 + z] += net[i] > 0
                    M[r, 4:7], M[r, 7:] = peak if scaled else np.ceil(peak - 1e-9), unit


def overrides(r):
    """Engine settings and gap size of one run of the map."""
    return engine(r) | (dict(swing_cap=None, p95_cap=None) if r['Target'] == 'None' else {}), float(r['Gap'][1:])


class Engine:
    """The bars and the detector, profile and gate artifacts; zones are rebuilt per gap size."""
    def __init__(self):
        from bt._engine.timebase import to_ns_arr
        from runtime.sweeps.cached_sweep import DEFAULT_DATA, ArtifactCache, load_bars
        self.bars = load_bars(DEFAULT_DATA, START, END)
        self.t = to_ns_arr(self.bars)
        self.O, self.H, self.L, self.C = (self.bars[c].to_numpy(np.float64) for c in ('open', 'high', 'low', 'close'))
        self.art = ArtifactCache(DEFAULT_DATA, f"{DEFAULT_DATA.stem}__{START.replace('-', '')}_{END.replace('-', '')}", START, END).build_or_load(self.bars)
        self.zones = (None, None)

    def run(self, gap, **over):
        from bt import optimal_config as oc
        from bt._engine.ict_signals import detect_fvg
        from bt.vp_engine import run_vp_sniper_backtest_forex
        from runtime.sweeps.cached_sweep import detector_kwargs_from_recipe
        if self.zones[0] != gap:
            k = detector_kwargs_from_recipe(fvg_min_zone_usd=gap)
            assert not k.get('_strict_wick_use_floor_array')
            self.zones = gap, detect_fvg(open_=self.O, high=self.H, low=self.L, close=self.C, times_utc_ns=self.t, **k)
        a = self.art
        ek = oc.build_engine_kwargs(**dict(swing_cap=a['swing_cap'], p95_cap=a['p95_cap'], structure=a['structure'], vol_state=a['vol_state']) | over)
        return run_vp_sniper_backtest_forex(bars=self.bars, zones=self.zones[1], vp_set=a['vp_set'], lots=oc.FOREX_LOTS, contract_size=oc.FOREX_CONTRACT_SIZE, engine_kwargs=ek, record_equity_curve=False)[0].trades

    def frame(self, trades):
        from bt._engine.vp_multi_target_engine import _sequence_signature
        return pd.DataFrame([dict(tid=x.trade_id, pb=x.signal_bar, eb=x.entry_bar, entry_ns=x.entry_time_ns, exit_ns=x.exit_time_ns, d=x.direction, entry=x.entry_price, lo=x.zone_low, hi=x.zone_high, net=x.pnl_net_usd, reason=x.exit_reason,
                                  sig=('long' if x.direction > 0 else 'short') + '|' + _sequence_signature(self.art['structure'], x.signal_bar, 5)) for x in trades])


def levels(E, T):
    """Stop distances (columns: STOPS with the target caps on, then with them off, as the engine searches for both within the caps) and target distances."""
    from bt import optimal_config as oc
    from bt._engine.vp_multi_target_engine import _apply_p95_cap, _apply_swing_cap, _reachable_tp_band_usd, compute_structural_sl, compute_structural_tp
    sw, p95, vp = E.art['swing_cap'], E.art['p95_cap'], E.art['vp_set']
    sl, tp = np.empty((len(T), 2)), np.full((len(T), len(TARGETS)), 1e9)
    for i, r in enumerate(T.itertuples()):
        t = int(r.entry_ns)
        z = dict(entry_price=r.entry, direction=r.d, zone_low=r.lo, zone_high=r.hi, zone_width=r.hi - r.lo, vp_set=vp, t_ns=t)
        band = _reachable_tp_band_usd(p95_cap=p95, swing_cap=sw, t_ns=t)
        for j, radius in enumerate((band, float('inf'))):
            p, _ = compute_structural_sl(**z, sl_mode=oc.SL_MODE, hvn_buffer_usd=oc.HVN_BUFFER_USD, sl_zone_mult=oc.SL_ZONE_MULT, sl_nth_hvn_n=oc.SL_NTH_HVN_N, sl_min_usd=oc.SL_MIN_USD, sl_max_usd=0.0, sl_hvn_max_distance_usd=oc.SL_HVN_MAX_DISTANCE_USD, sl_search_radius_usd=radius)
            sl[i, j] = (r.entry - p) * r.d
        for j, k in enumerate(TARGETS.values()):
            if k:
                p, ref, *_ = compute_structural_tp(**z, tp_mode=oc.TP_MODE, tp_max_distance_usd=oc.TP_MAX_DISTANCE_USD, tp_zone_mult_fallback=oc.TP_ZONE_MULT_FALLBACK, lvn_mode=oc.LVN_MODE, lvn_skip_usd=oc.LVN_SKIP_USD, nth_hvn_n=k, tp_search_radius_usd=band)
                p, ref = _apply_swing_cap(tp_price=p, tp_ref=ref, entry_price=r.entry, direction=r.d, swing_cap=sw, t_ns=t)
                p, ref = _apply_p95_cap(tp_price=p, tp_ref=ref, entry_price=r.entry, direction=r.d, p95_cap=p95, t_ns=t)
                tp[i, j] = (p - r.entry) * r.d
    return np.concatenate([np.minimum(sl[:, [j]], list(STOPS.values())) for j in (0, 1)], 1), tp


def trail_table(atr, d):
    """Arming distance per trade, and mode, give-back (long, short) and ATR multiple per trail, read from the settings the engine would get."""
    from bt import optimal_config as oc
    act, gb, mode, k = np.empty((len(d), len(TRAILS))), np.zeros((2, len(TRAILS))), np.zeros((2, len(TRAILS)), np.int64), np.zeros(len(TRAILS))
    for r, o in enumerate(TRAILS.values()):
        x = oc.build_engine_kwargs(**o)
        assert x['trail_sides'] == 'both' and not x['trail_long_activation_mult'] and x['trail_atr_src'] == '1m'
        k[r], on = x['trail_atr_mult'], x['trail_mode'] != 'off'
        mode[:, r] = [on * MODE_CODE.get(x['trail_long_mode'] or x['trail_mode'], 0), on * MODE_CODE.get(x['trail_mode'], 0)]
        gb[:, r] = x['trail_long_giveback_frac'] or x['trail_giveback_frac'], x['trail_giveback_frac']
        act[:, r] = np.where((d > 0) & (x['trail_long_activation_usd'] > 0), x['trail_long_activation_usd'], x['trail_activation_mult'] * atr)
    return act, gb, mode, k


def exit_codes():
    s, g, t = list(STOPS), list(TARGETS), list(TRAILS)
    return np.array([(s.index(a) + len(s) * (b == 'None'), g.index(b), t.index((c, x))) for a, b, c, x in EXITS])


def set_id(gap, vol, orb, state='–'):
    return f"{gap:.2f}_{vol}_{ORBS[orb]}" + (f'_state{VOL_ORDER.index(state)}' if state != '–' else '')


def vol_at(ns):
    """times x the states of VOL_ORDER[1:], all False before April 2024."""
    f = np.load(VOL_FILE)
    i = np.searchsorted(f['t'], ns, 'right') - 1
    assert ns.max() < f['t'][-1] + 3 * DAY
    return f['on'][np.maximum(i, 0)] & (i >= 0)[:, None]


def late(t, C, ns):
    """cb and cp of exits() for trades filled at ns, from the saved states."""
    from bt._engine.vol_regime import over
    f = np.load(VOL_FILE)
    b = np.searchsorted(t, over(f['t'], f['on'], ns))
    return dict(cb=b, cp=C[np.minimum(b, len(t) - 1)])


def ends(g, N):
    """cb and cp of exits(); never, unless late() gave them."""
    return (g['cb'], g['cp']) if 'cb' in g else (np.full(len(g['e']), N), np.zeros(len(g['e'])))


def in_state(g, V, state):
    """The trades of one entry set that filled in one volatility state. V = the saved <set>_vol.npy."""
    m = V[:, VOL_ORDER.index(state) - 1]
    g = {k: v[m] if k not in ('po', 'nsig') else v for k, v in g.items()}
    return g | dict(po=np.argsort(g['pb'], kind='stable'))


def compute():
    from bt import optimal_config as oc
    from bt._engine.orb import ny_orb_side
    from bt._engine.vp_multi_target_engine import _build_atr_1m_forward_filled
    E = Engine()
    t, H, L, C = E.t, E.H, E.L, E.C
    N, w0 = len(C), pd.Timestamp(WF, tz='UTC').value
    nd = int((t[-1] - w0) // DAY) + 1
    last = np.searchsorted(t, w0 + (np.arange(nd) + 1) * DAY) - 1
    dclose, traded = C[last], np.diff(np.r_[np.searchsorted(t, w0) - 1, last]) > 0
    STORE.mkdir(parents=True, exist_ok=True)
    np.save(STORE / 't.npy', t); np.save(STORE / 'close.npy', C)
    np.savez(STORE / 'days.npz', days=(w0 // DAY + np.arange(nd))[traded], top=H.max(), w0=w0, dclose=dclose, cost=oc.SPREAD_USD)
    atr1, orb = _build_atr_1m_forward_filled(H, L, C, t), {o: ny_orb_side(t, H, L, C, or_minutes=m) for o, m in ORBS.items() if m}
    for gap, vol in itertools.product(GAPS, VOLS):
        gate = {} if vol == 'On' else dict(vol_state_min_range_norm=0.0, vol_state_min_expand_prev_day=0.0)
        T = E.frame(E.run(gap, sl_max_usd=0.01, max_same_dir_open=0, contra_close=False, **gate)).sort_values('tid', kind='stable').reset_index(drop=True)
        assert (np.diff(T.eb) >= 0).all() and T.tid.is_unique
        sl, tp = levels(E, T)
        eb, e, d = T.eb.to_numpy(np.int64), T.entry.to_numpy(float), T.d.to_numpy(np.int64)
        atr = atr1[eb]
        act, gb, mode, k = trail_table(atr, d)
        sb, xg, tb = (np.empty(v.shape, np.int32) for v in (sl, tp, act))
        px = np.zeros(act.shape)
        legs(H, L, eb, e, d, sl, tp, atr, act, gb, mode, k, sb, xg, tb, px)
        for o in ORBS:
            m = np.ones(len(T), bool) if o == '–' else orb[o][T.pb.to_numpy()] == d
            sig, names = pd.factorize(T.sig[m])
            pb = T.pb.to_numpy(np.int64)[m]
            g = dict(pb=pb, po=np.argsort(pb, kind='stable'), eb=eb[m], e=e[m], d=d[m], sig=sig.astype(np.int64), nsig=len(names), sb=sb[m], gb=xg[m], tb=tb[m], px=px[m], sl=sl[m], tp=tp[m])
            np.savez(STORE / f'{set_id(gap, vol, o)}_trades.npz', **g)
            print(set_id(gap, vol, o), int(m.sum()), 'trades', flush=True)
    return E


def replay(states_only=False):
    """Every cell of the map from the saved trades, at fixed size and with each trade sized to its stop: daily P&L per side, and trades, wins (longs, shorts), peak (longs, shorts, all) and unit (side_units() of the skill)."""
    t, C, z = np.load(STORE / 't.npy'), np.load(STORE / 'close.npy'), np.load(STORE / 'days.npz')
    w0, dclose = int(z['w0']), z['dclose']
    traded = np.isin(w0 // DAY + np.arange(len(dclose)), z['days'])
    for s, close in [(s, '') for s in SETS * (not states_only) + VOL_SETS] + [(s, '_close') for s in VOL_SETS]:
        g, caps = dict(np.load(STORE / f'{set_id(*s[:3])}_trades.npz')), CAPS
        if s in VOL_SETS:
            V, caps = vol_at(t[g['eb']]), VOL_CAPS
            np.save(STORE / f'{set_id(*s[:3])}_vol.npy', V)
            g = in_state(g | (late(t, C, t[g['eb']]) if close else {}), V, s[3])
        for end, scaled in SIZES:
            k = len(CELLS) // len(CAPS) * len(caps)
            P, M = np.zeros((k, 2, len(dclose))), np.zeros((k, 9))
            grid(t, C, w0, dclose, entry_part(g), *(g[x] for x in ('sb', 'gb', 'tb', 'px', 'sl', 'tp')), exit_codes(), np.array(list(CONTRA.values())), np.array(caps), float(z['cost']), scaled, P, M, *ends(g, len(C)))
            assert np.abs(P[:, :, ~traded]).max(initial=0) < 1e-6
            np.save(STORE / f'{set_id(*s)}{close}{end}.npy', P[:, :, traded].astype(np.float32)); np.save(STORE / f'{set_id(*s)}{close}{end}_m.npy', M)
        print(set_id(*s), len(P), 'cells at both sizes', flush=True)


def entry_part(g):
    return tuple(g[x] for x in ('pb', 'po', 'eb', 'e', 'd', 'sig')) + (int(g['nsig']),)


def loaded(r, G={}):
    """The saved trades of a run's entry set, and G with the prices; read from disk once."""
    name = set_id(float(r['Gap'][1:]), r['Volatility gate'], r['ORB'])
    if 't' not in G:
        G['t'], G['C'], G['z'] = np.load(STORE / 't.npy'), np.load(STORE / 'close.npy'), dict(np.load(STORE / 'days.npz'))
    if name not in G:
        G[name] = dict(np.load(STORE / f'{name}_trades.npz'))
    return name, G[name], G


def trades(r, close=False):
    """Entry and last exit time, net, exit reason and side of every trade that one run takes, and its result without contra-close in units of the risk at the stop; then the ounces held per day (net_position() of the skill)."""
    name, g, G = loaded(r)
    t, C, z = G['t'], G['C'], G['z']
    if r.get(VOL, '–') != '–':
        g = in_state(g | (late(t, C, t[g['eb']]) if close else {}), np.load(STORE / f'{name}_vol.npy'), r[VOL])
    c = exit_codes()[EXITS.index((r['Stop'], r['Target'], r['Trail'], r['Arming']))]
    b, out, why = exits(*(g[x] for x in ('sb', 'gb', 'tb', 'px', 'sl', 'tp', 'e', 'd')), *c, C[-1], len(C), *ends(g, len(C)))
    sl = np.maximum(g['sl'][:, c[0]], SIZE_STOP_MIN)
    size = np.ones(len(b)) if r['Size by stop'] == '–' else 1 / sl
    alone = ((out - g['e']) * g['d'] - float(z['cost'])) / sl
    H = np.zeros((2, 2, len(z['dclose'])))
    net, end, why, _, unit, both = book_of(t, C, int(z['w0']), z['dclose'], entry_part(g), b, out, why, CONTRA[r['Contra-close']], LISTS.index(r['Whitelist']), int(r['Cap']), float(z['cost']), size, np.zeros((2, 0)), H, np.empty(len(b), bool), True)
    H = (H * both).sum(0) if r['Side'] == SIDES[0] else H[SIDES.index(r['Side']) - 1] * unit[SIDES.index(r['Side']) - 1]
    day = z['w0'] // DAY + np.arange(H.shape[1])
    net = net * (both if r['Side'] == SIDES[0] else np.where(g['d'] > 0, *unit))
    k = (end >= 0) & {SIDES[0]: np.ones(len(b), bool), SIDES[1]: g['d'] > 0, SIDES[2]: g['d'] < 0}[r['Side']]
    opened = np.bincount(t[g['eb'][k]] // DAY - z['w0'] // DAY, (size * (both if r['Side'] == SIDES[0] else np.where(g['d'] > 0, *unit)))[k], H.shape[1])
    return t[g['eb'][k]], t[end[k]], net[k], why[k], g['d'][k], alone[k], np.vstack([H, opened])[:, np.isin(day, z['days'])]


def load(trees=False, close=False):
    """trees: also add the decision trees and return what they earned on later days and the pools of the swap builder. close: only the state runs, with open trades closed when the state is over."""
    from strategy_map import side_betas, side_units  # the skill's, on the path since main()
    days, P, R = pd.to_datetime(np.load(STORE / 'days.npz')['days'] * DAY), [], []
    A = pd.DataFrame([(*EXITS[c], x, l, str(k)) for c, x, l, k in CELLS], columns=['Stop', 'Target', 'Trail', 'Arming', 'Contra-close', 'Whitelist', 'Cap'])
    grids = A, A[A.Cap.isin(map(str, VOL_CAPS))]
    for (gap, vol, orb, state), (end, scaled) in itertools.product([(*s, '–') for s in SETS] * (not close) + VOL_SETS, SIZES):
        A = grids[state != '–']
        alone = (A['Contra-close'] == 'Off').to_numpy()  # without contra-close the two sides never touch each other
        f = set_id(gap, vol, orb, state) + '_close' * close + end
        p, m = np.load(STORE / f'{f}.npy'), np.load(STORE / f'{f}_m.npy')
        u = side_units(m[:, :2], m[:, 7:])
        two = p * u.astype(np.float32)[:, :, None]  # both sides on one scale
        beta = side_betas(two[:, 0], two[:, 1], days)
        for z, side in enumerate(SIDES):
            q, n, w, peak = (two.sum(1), m[:, :2].sum(1), m[:, 2:4].sum(1), m[:, 6]) if z == 0 else (p[:, z - 1], m[:, z - 1], m[:, z + 1], m[:, z + 3])
            B = A.assign(**{'Side': side, 'Gap': f'${gap:.2f}', 'Volatility gate': vol, 'ORB': orb, 'Size by stop': ORDER['Size by stop'][scaled], VOL: state}, unit=1.0 if not scaled else m[:, 6 + z] if z else np.where(m[:, 0] > 0, m[:, 7] * u[:, 0], m[:, 8] * u[:, 1]), n=n.astype(int), wr=w / np.maximum(n, 1), peak=peak, long_net=two[:, 0].sum(1) if z == 0 else np.nan,
                         **{c: np.nan if z == (2 if c[0] == 'l' else 1) else v for c, v in beta.items()})
            keep = ((n >= 150) | close) & (alone | (z == 0))
            P.append(q[keep]); R.append(B[keep])
    R = pd.concat(R, ignore_index=True)
    R['name'] = [f"{r['Side']}: gap {r['Gap']}, volatility gate {r['Volatility gate'].lower()}{'' if r['ORB'] == '–' else ', ORB ' + r['ORB']}, stop {r['Stop']}, target {r['Target']}, trail {r['Trail']}{'' if r['Arming'] == '–' else ' from ' + r['Arming']}, "
                 f"{'weekly' if r['Whitelist'] == 'Weekly' else 'no'} whitelist, cap {r['Cap']}{'' if r['Contra-close'] == 'Off' else ', contra-close ' + r['Contra-close']}{'' if r['Size by stop'] == '–' else ', size by stop'}{'' if r[VOL] == '–' else ', ' + r[VOL].lower()}" for r in R[list(PARAMS)].to_dict('records')]
    R = R.assign(group=R.Side)
    if not trees:
        return np.concatenate(P), R
    from swaps import closing, pools
    from trees import grow, later
    p, r = grow(P, R, PARAMS, VOL, SIDES, detail)
    L, S = later(P, R, PARAMS, VOL, SIDES, days), closing(pools(P, R, PARAMS, VOL, SIDES, days), R, *load(close=True), PARAMS, VOL, SIDES, days)
    return np.concatenate(P + [p]), pd.concat([R, r], ignore_index=True), L, S


def controls():
    """A long and a short every 15 minutes with the exits of each run. Returns f(run) -> the last five arguments of regime_edge().
    Stops and targets need a zone, so the nearest real trade of that gap size (no volatility gate or ORB) lends its distances."""
    from bt._engine.timebase import to_ns_arr
    from bt._engine.vp_multi_target_engine import _build_atr_1m_forward_filled
    from runtime.sweeps.cached_sweep import DEFAULT_DATA, load_bars
    bars, cost = load_bars(DEFAULT_DATA, START, END), float(np.load(STORE / 'days.npz')['cost'])
    t = to_ns_arr(bars)
    O, H, L, C = (bars[c].to_numpy(np.float64) for c in ('open', 'high', 'low', 'close'))
    del bars
    last, quarter = np.r_[np.flatnonzero(np.diff(t // DAY)), len(C) - 1], t // (900 * 10**9)
    at = np.flatnonzero(np.r_[False, quarter[1:] != quarter[:-1]])
    at = np.repeat(at[(t[at] >= pd.Timestamp(WF, tz='UTC').value) & (at < len(C) - 2)], 2)
    e, d, atr = O[at], np.tile(np.array([1, -1]), len(at) // 2), _build_atr_1m_forward_filled(H, L, C, t)[at]
    act, gb, mode, k = trail_table(atr, d)
    walked, done, lock = {}, {}, Lock()

    def f(r):
        gap, code = float(r['Gap'][1:]), tuple(exit_codes()[EXITS.index((r['Stop'], r['Target'], r['Trail'], r['Arming']))])
        with lock:  # slow and large: once per gap size
            if gap not in walked:
                g = np.load(STORE / f'{set_id(gap, "Off", "–")}_trades.npz')
                eb, gd, gs, gt = (g[x] for x in ('eb', 'd', 'sl', 'tp'))
                sl, tp = np.empty((len(at), gs.shape[1])), np.empty((len(at), gt.shape[1]))
                for s in (1, -1):
                    q, i = np.flatnonzero(gd == s), d == s
                    n = np.clip(np.searchsorted(eb[q], at[i]), 1, len(q) - 1)
                    n = q[n - (at[i] - eb[q][n - 1] < eb[q][n] - at[i])]
                    sl[i], tp[i] = gs[n], gt[n]
                sb, xg, tb = (np.empty(v.shape, np.int32) for v in (sl, tp, act))
                px = np.zeros(act.shape)
                legs(H, L, at, e, d, sl, tp, atr, act, gb, mode, k, sb, xg, tb, px)
                walked[gap] = sb, xg, tb, px, sl, tp
        if (gap, code) not in done:
            _, out, _ = exits(*walked[gap], e, d, *code, C[-1], len(C), *ends(dict(e=e), len(C)))
            done[gap, code] = ((out - e) * d - cost) / np.maximum(walked[gap][4][:, code[0]], SIZE_STOP_MIN)
        return t[at], d, done[gap, code], t[last] // DAY, C[last]
    f.states = vol_at(t[at])
    return f


def detail(rows):
    from strategy_map import Kept, late_cut, late_trades, regime_edge
    keep = Kept(STORE / 'trade_detail.pkl', rows, [VOL_FILE, *STORE.glob('*.np[yz]')], [detail])
    if not keep.todo:
        return keep.result()
    control = controls()
    cut = late_cut(pd.to_datetime(np.load(STORE / 'days.npz')['days'] * DAY))
    usd = lambda v: f"{'−' if v < 0 else ''}${abs(v):,.2f}"
    span = lambda h: f'{h * 60:.0f} minutes' if h < 1 else f'{h:.1f} hours' if h < 48 else f'{h / 24:.1f} days'
    lock = Lock()

    def one(r):
        parts, fixed, hold = [], [], 0
        for x, (b, lots) in enumerate(r.tree if isinstance(r.get('tree'), list) else [(r, 1.0)]):
            s = {p: str(b[p]) for p in PARAMS}
            with lock:
                loaded(s)
            en, xt, net, why, d, risked, held = trades(s, b.get('When state ends') == 'Close')
            parts.append((en, xt, net * lots, why, d, risked, np.full(len(net), x)))
            hold = hold + held * lots
            at, way, pay, days, close = control(s)
            k = np.ones(len(at), bool) if s[VOL] == '–' else control.states[:, VOL_ORDER.index(s[VOL]) - 1]
            fixed.append((at[k], way[k], pay[k], np.full(k.sum(), x)))
        en, xt, net, why, d, risked, leg = map(np.concatenate, zip(*parts))
        at, way, pay, cleg = map(np.concatenate, zip(*fixed))
        assert len(net) == r.n and abs(net.sum() - r.net) < 2, (r['name'], len(net), r.n, net.sum(), r.net)
        edges = np.flatnonzero(np.diff(np.r_[False, net[np.argsort(xt, kind='stable')] <= 0, False]))
        worst = (edges[1::2] - edges[::2]).max(initial=0)
        hour, hours = en // (3600 * 10**9) % 24, (xt - en) / 3.6e12
        part = lambda names, masks: [[a, int(m.sum()), float((net[m] > 0).mean()), float(net[m].sum())] for a, m in zip(names, masks) if m.any()]
        top = np.sort(net)[::-1][:max(1, len(net) // 100)].sum()
        avg = lambda v: usd(v.mean()) if len(v) else '–'
        return dict(hold=hold, edge=regime_edge(en, d, risked, at, way, pay, days, close, leg, cleg), late=late_trades(en, net, d, cut), stats=[['Average win', avg(net[net > 0])], ['Average loss', avg(net[net <= 0])], ['Average per trade', avg(net)], ['Typical time in trade', span(float(np.median(hours)))],
                                                                 ['Longest losing streak', f'{worst} trades'], ['Net without the best 1% of trades', usd(net.sum() - top)]],
                        exits=[[a, float((why == k).mean())] for k, a in enumerate(WHY) if (why == k).any()],
                        tables=[['By side', part(('Longs', 'Shorts'), (d > 0, d < 0))],
                                ['By entry time (UTC)', part(('Asia, 22-07', 'London, 07-13', 'New York, 13-22'), ((hour >= 22) | (hour < 7), (hour >= 7) & (hour < 13), (hour >= 13) & (hour < 22)))]])

    with ThreadPoolExecutor(6) as pool:  # threads share the price data; more would mostly wait for each other
        keep.fill(pool.map(one, [r for _, r in keep.todo]))
    return keep.result()


def check(n, E=None):
    """The canonical and n random runs, traded by the engine with the weekly list from their own engine shadow."""
    from runtime.whitelist.refit import merge_legs, weekly_schedule
    E, rng, w0 = E or Engine(), np.random.default_rng(1), pd.Timestamp(WF, tz='UTC').value
    pick = lambda: {p: str(rng.choice(ORDER[p])) for p in ('Gap', 'Volatility gate', 'ORB', 'Cap', 'Contra-close')} | dict(zip(('Stop', 'Target', 'Trail', 'Arming'), EXITS[rng.integers(len(EXITS))])) | {'Side': SIDES[0], 'Whitelist': 'Weekly', 'Size by stop': '–', VOL: '–'}
    for r in [CANON] + [pick() for _ in range(n)]:
        o, gap = overrides(r)
        S = E.frame(E.run(gap, **o | dict(max_same_dir_open=0)))
        X = E.frame(E.run(gap, **o, structure_seq_whitelist_schedule=weekly_schedule(S, WF, END)))
        assert X.entry_ns.min() >= w0
        X = X.groupby('tid').agg(entry_ns=('entry_ns', 'first'), exit_ns=('exit_ns', 'max'), net=('net', 'sum')).sort_index()
        en, xt, net, *_ = trades(r)
        same = len(X) == len(en) and (X.entry_ns.to_numpy() == en).all() and (X.exit_ns.to_numpy() == xt).all()
        print(f"{'same trades' if same else 'DIFFERENT'}: {len(en):,} vs engine {len(X):,}, net {net.sum():,.2f} vs {X.net.sum():,.2f} | {r}", flush=True)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--rebuild', action='store_true'); ap.add_argument('--sizes', action='store_true'); ap.add_argument('--vol', action='store_true'); ap.add_argument('--check', type=int, metavar='N')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    assert not os.environ.get('RECIPE'), 'the map starts from the canonical recipe: unset RECIPE'
    sys.path.insert(0, str(Path.home() / '.claude' / 'skills' / 'strategy-map'))
    E = compute() if a.rebuild or not (STORE / f'{set_id(*SETS[-1])}_trades.npz').exists() else None
    if E or a.sizes or not (STORE / f'{set_id(*SETS[-1])}_scaled_m.npy').exists():
        replay()
    elif a.vol or not (STORE / f'{set_id(*VOL_SETS[-1])}_scaled_m.npy').exists():
        replay(states_only=True)
    if a.check is not None:
        return check(a.check, E)
    del E
    from names import export
    from strategy_map import build, ruin_columns
    z = np.load(STORE / 'days.npz')
    days = pd.to_datetime(z['days'] * DAY)
    P, R, later, swaps = load(trees=True)
    i = R.index[(R[list(PARAMS)] == pd.Series(CANON)).all(axis=1)]
    assert len(i) == 1
    for p in PARAMS:
        R[p] = pd.Categorical(R[p], ORDER[p], ordered=True)
    R['Risk per trade'] = np.where(R['Size by stop'] != '–', 'Equal risk per trade', 'Risk varies with the stop')
    tree = R.tree.notna()
    R.loc[tree, 'Risk per trade'] = None
    R['Family'] = np.where(tree, 'Decision trees', R.Side.astype(str))
    R['ready'] = ~tree & (R['Size by stop'] == '–') & (R[VOL] == '–')
    R['swap_ready'] = ~tree  # the same as a slot of bt/swaps.json
    T = build(P, days, R, trees=later, swaps=swaps, fixed=[(i[0], 'Canonical', 'bt/optimal_config.py', 'The canonical recipe, refit every Monday')], out=RES / 'strategy_map.html', title='FVG sniper gold strategy map', auto=5, repo='sniper_engine',
              params=PARAMS, facets=('Risk per trade', 'Decision tree'), split='Family', extra=ruin_columns(days, float(z['top'])), detail=detail, benchmark='gold',
              note="Tested at 0.01 lots (1 oz) per trade, $0.40 spread, on 1-second bars; stops and trails fill at their level, without slippage. The whitelist is refit every week on earlier trades only, but the settings were chosen on this whole period. Same dates as the FVG book map. Canonical trail: shorts trail 2 ATR or half of the open profit, whichever is closer, from 1 ATR; longs give back 25% of the open profit from $10. HVN: a high-volume price area; targets sit at the 1st to 3rd one ahead, stops behind the nearest one behind the entry. Contra-close: once open shorts were entered on average this far above open longs, the matching sizes are closed against each other. Size by stop: each trade is sized so that its stop loses the same amount (a stop under $2 counts as $2); lots are then the average size. Contra-close matches sizes, so there it can end trades at other moments than at fixed size; otherwise the trades are the same. Volatility state: the volatility of the last hour, 4 hours and day, each against its own usual level at that time of day, averaged; it turns volatile at 22% above usual and calm again below usual, and a trade is taken only if the state fits when its order fills. Nothing is fitted or forecast. It starts in April 2024. Tested without the old volatility gate, with every exit and caps 5 and 20; the whitelist is relearned on the trades of that state. Decision trees (filter Runs or Decision tree): own settings per branch, each branch a run that is also on the map; up to 12 settings per branch of a two-branch tree and 4 of a four-branch one, ranked on Sharpe there, Sharpe over all trades and skill inside the branch. They are judged among themselves, because picking per branch fits the past better by luck alone. Edge against the regime looks at each trade's own stop, target and trail, without contra-close. Ruin is the chance within one year, counting losses on open trades.")
    export('sniper_engine', ROOT / 'bt' / 'recipes.json')
    for r in T.itertuples():
        print(f'{r.label}: {r.title}\n   {r.n} trades, {r.wr:.0%} wins, net {r.net:,.0f}, DD {r.dd:,.0f}, net/DD {r.net_dd:.1f}, ruin {r.ruin1000:.1%}/{r.ruin2000:.1%}/{r.ruin3000:.1%}\n   why: {r.why}\n   watch: {r.watch}')
    print(RES / 'strategy_map.html')


if __name__ == '__main__':
    main()
