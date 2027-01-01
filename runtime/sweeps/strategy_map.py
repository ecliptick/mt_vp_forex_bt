"""Draw a full grid of entries, exits, whitelists, caps and contra-close in grey and the canonical recipe in colour (strategy-map skill).

    python -m runtime.sweeps.strategy_map [--rebuild] [--check N]

Entries come from the engine itself (whitelist, cap and contra-close off), one run per gap size and volatility gate; ORB only removes orders. Which
orders fill does not depend on the exits, so every stop, target and trail is walked once per trade on the 1 s bars and then combined, in
the engine's order: stop, trail, target, each filled at its level. Each cell picks its weekly whitelist from its own uncapped trades, contra-close included,
as cached_sweep does, and then goes through placement, cap and contra-close bar by bar (the rules of runtime.whitelist.replay).
The dates are those of the FVG book map. The grid is cached in _results/strategy_map/; --rebuild recomputes it after an engine change
or new data. --check N runs the canonical and N random cells in the engine and compares every trade count and net.
"""
import argparse
import itertools
import os
import sys
from pathlib import Path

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
PARAMS = ('Side', 'Gap', 'Volatility gate', 'ORB', 'Stop', 'Target', 'Trail', 'Arming', 'Whitelist', 'Cap', 'Contra-close')
ORDER = {'Side': SIDES, 'Gap': tuple(f'${g:.2f}' for g in GAPS), 'Volatility gate': tuple(VOLS), 'ORB': tuple(ORBS), 'Stop': tuple(STOPS), 'Target': tuple(TARGETS),
         'Trail': tuple(dict.fromkeys(t for t, _ in TRAILS)), 'Arming': tuple(dict.fromkeys(a for _, a in TRAILS)), 'Whitelist': LISTS, 'Cap': tuple(map(str, CAPS)), 'Contra-close': tuple(CONTRA)}
CANON = {'Side': SIDES[0], 'Gap': '$0.30', 'Volatility gate': 'On', 'ORB': '–', 'Stop': 'HVN (max $15)', 'Target': '3rd HVN', 'Trail': 'Canonical', 'Arming': '–', 'Whitelist': 'Weekly', 'Cap': '20', 'Contra-close': '$5'}
WHY = ('Stop', 'Trail', 'Target', 'Still open', 'Contra-close')


@njit(parallel=True)
def legs(H, L, i0, e, d, sl, tp, atr, act, gb, mode, k, sb, gb_, tb, px):
    """First bar at which each stop, target and trail of every trade is hit; len(H) = never. px = the trail's level on that bar."""
    N = len(H)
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
        for j in range(i0[i], N):
            up = d[i] > 0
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


@njit
def exits(sb, gb, tb, px, sl, tp, e, d, s, g, r, last_px, N):
    n = len(e)
    b, out, why = np.empty(n, np.int64), np.empty(n), np.empty(n, np.int64)
    for i in range(n):
        x, y, z = sb[i, s], tb[i, r], gb[i, g]
        m = min(x, y, z)
        if m == N:
            b[i], out[i], why[i] = N - 1, last_px, 3
        elif x == m:
            b[i], out[i], why[i] = m, e[i] - d[i] * sl[i, s], 0
        elif y == m:
            b[i], out[i], why[i] = m, px[i, r], 1
        else:
            b[i], out[i], why[i] = m, e[i] + d[i] * tp[i, g], 2
    return b, out, why


@njit
def sim(t, C, w0, dclose, pb, po, eb, e, d, xb, xo, xpx, xwhy, ok, cap, contra, cost, P, net, end, why):
    """One book: placement, cap, fills, contra-close, exits, in the engine's bar order. Fills net, last exit bar and reason per trade (end -1 = not taken); adds daily marked-to-market P&L to P (side x day) if it has any days."""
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
                qty[i], at[i], book[m] = 1.0, m, i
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


@njit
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


@njit
def book_of(t, C, w0, dclose, a, xb, xpx, xwhy, contra, lst, cap, cost, P, memo, fresh):
    """The whole chain for one cell; memo keeps the whitelist of an exit and contra pair between caps."""
    pb, po, eb, e, d, sig, nsig = a
    n = len(e)
    xo, net, end, why = np.argsort(xb), np.empty(n), np.empty(n, np.int64), np.empty(n, np.int64)
    if lst == 0:
        if fresh:
            sim(t, C, w0, dclose, pb, po, eb, e, d, xb, xo, xpx, xwhy, np.ones(n, np.bool_), 0, contra, cost, np.zeros((2, 0)), net, end, why)
            memo[:] = weekly(t, w0, pb, po, end, net, sig, nsig)
        ok = memo
    else:
        ok = t[pb] >= w0
    peak = sim(t, C, w0, dclose, pb, po, eb, e, d, xb, xo, xpx, xwhy, ok, cap, contra, cost, P, net, end, why)
    return net, end, why, peak


@njit(parallel=True)
def grid(t, C, w0, dclose, a, sb, gb, tb, px, sl, tp, ex, contras, caps, cost, P, M):
    n, N, per = len(a[3]), len(C), len(contras) * 2 * len(caps)
    for c in prange(len(ex)):
        b, out, why = exits(sb, gb, tb, px, sl, tp, a[3], a[4], ex[c, 0], ex[c, 1], ex[c, 2], C[-1], N)
        memo = np.empty(n, np.bool_)
        for x in range(len(contras)):
            for l in range(2):
                for k in range(len(caps)):
                    r = c * per + (x * 2 + l) * len(caps) + k
                    net, end, _, peak = book_of(t, C, w0, dclose, a, b, out, why, contras[x], l, caps[k], cost, P[r], memo, k == 0)
                    for i in range(n):
                        if end[i] >= 0:
                            z = 0 if a[4][i] > 0 else 1
                            M[r, z] += 1
                            M[r, 2 + z] += net[i] > 0
                    M[r, 4:] = np.ceil(peak - 1e-9)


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


def set_id(gap, vol, orb):
    return f"{gap:.2f}_{vol}_{ORBS[orb]}"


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
            P, M = np.zeros((len(CELLS), 2, nd)), np.zeros((len(CELLS), 7), np.int64)
            grid(t, C, w0, dclose, entry_part(g), *(g[x] for x in ('sb', 'gb', 'tb', 'px', 'sl', 'tp')), exit_codes(), np.array(list(CONTRA.values())), np.array(CAPS), oc.SPREAD_USD, P, M)
            assert np.abs(P[:, :, ~traded]).max(initial=0) < 1e-6
            np.save(STORE / f'{set_id(gap, vol, o)}.npy', P[:, :, traded].astype(np.float32)); np.save(STORE / f'{set_id(gap, vol, o)}_m.npy', M)
            print(set_id(gap, vol, o), int(m.sum()), 'trades,', len(P), 'cells', flush=True)
    return E


def entry_part(g):
    return tuple(g[x] for x in ('pb', 'po', 'eb', 'e', 'd', 'sig')) + (int(g['nsig']),)


def trades(r, G={}):
    """Entry bar, last exit bar, net, exit reason and side of every trade that one run takes."""
    name = set_id(float(r['Gap'][1:]), r['Volatility gate'], r['ORB'])
    if 't' not in G:
        G['t'], G['C'], G['z'] = np.load(STORE / 't.npy'), np.load(STORE / 'close.npy'), dict(np.load(STORE / 'days.npz'))
    if name not in G:
        G[name] = dict(np.load(STORE / f'{name}_trades.npz'))
    g, t, C, z = G[name], G['t'], G['C'], G['z']
    c = exit_codes()[EXITS.index((r['Stop'], r['Target'], r['Trail'], r['Arming']))]
    b, out, why = exits(*(g[x] for x in ('sb', 'gb', 'tb', 'px', 'sl', 'tp', 'e', 'd')), *c, C[-1], len(C))
    net, end, why, _ = book_of(t, C, int(z['w0']), z['dclose'], entry_part(g), b, out, why, CONTRA[r['Contra-close']], LISTS.index(r['Whitelist']), int(r['Cap']), float(z['cost']), np.zeros((2, 0)), np.empty(len(b), bool), True)
    k = (end >= 0) & {SIDES[0]: np.ones(len(b), bool), SIDES[1]: g['d'] > 0, SIDES[2]: g['d'] < 0}[r['Side']]
    return t[g['eb'][k]], t[end[k]], net[k], why[k], g['d'][k]


def load():
    from strategy_map import side_betas  # the skill's, on the path since main()
    days, P, R = pd.to_datetime(np.load(STORE / 'days.npz')['days'] * DAY), [], []
    A = pd.DataFrame([(*EXITS[c], x, l, str(k)) for c, x, l, k in CELLS], columns=['Stop', 'Target', 'Trail', 'Arming', 'Contra-close', 'Whitelist', 'Cap'])
    alone = (A['Contra-close'] == 'Off').to_numpy()  # without contra-close the two sides never touch each other
    for gap, vol, orb in SETS:
        f = set_id(gap, vol, orb)
        p, m = np.load(STORE / f'{f}.npy'), np.load(STORE / f'{f}_m.npy')
        beta = side_betas(p[:, 0], p[:, 1], days)
        for z, side in enumerate(SIDES):
            q, n, w, peak = (p.sum(1), m[:, :2].sum(1), m[:, 2:4].sum(1), m[:, 6]) if z == 0 else (p[:, z - 1], m[:, z - 1], m[:, z + 1], m[:, z + 3])
            B = A.assign(**{'Side': side, 'Gap': f'${gap:.2f}', 'Volatility gate': vol, 'ORB': orb}, n=n, wr=w / np.maximum(n, 1), peak=peak, long_net=p[:, 0].sum(1) if z == 0 else np.nan,
                         **{c: np.nan if z == (2 if c[0] == 'l' else 1) else v for c, v in beta.items()})
            keep = (n >= 150) & (alone | (z == 0))
            P.append(q[keep]); R.append(B[keep])
    R = pd.concat(R, ignore_index=True)
    R['name'] = [f"{r['Side']}: gap {r['Gap']}, volatility gate {r['Volatility gate'].lower()}{'' if r['ORB'] == '–' else ', ORB ' + r['ORB']}, stop {r['Stop']}, target {r['Target']}, trail {r['Trail']}{'' if r['Arming'] == '–' else ' from ' + r['Arming']}, "
                 f"{'weekly' if r['Whitelist'] == 'Weekly' else 'no'} whitelist, cap {r['Cap']}{'' if r['Contra-close'] == 'Off' else ', contra-close ' + r['Contra-close']}" for r in R[list(PARAMS)].to_dict('records')]
    return np.concatenate(P), R.assign(group=R.Side)


def detail(rows):
    from strategy_map import late_cut, late_trades
    cut = late_cut(pd.to_datetime(np.load(STORE / 'days.npz')['days'] * DAY))
    out, usd = [], lambda v: f"{'−' if v < 0 else ''}${abs(v):,.2f}"
    span = lambda h: f'{h * 60:.0f} minutes' if h < 1 else f'{h:.1f} hours' if h < 48 else f'{h / 24:.1f} days'
    for r in rows:
        en, xt, net, why, d = trades({p: str(r[p]) for p in PARAMS})
        assert len(net) == r.n and abs(net.sum() - r.net) < 2, (r['name'], len(net), r.n, net.sum(), r.net)
        run = worst = 0
        for v in net[np.argsort(xt, kind='stable')]:
            run = run + 1 if v <= 0 else 0
            worst = max(worst, run)
        hour, hold = en // (3600 * 10**9) % 24, (xt - en) / 3.6e12
        part = lambda names, masks: [[a, int(m.sum()), float((net[m] > 0).mean()), float(net[m].sum())] for a, m in zip(names, masks) if m.any()]
        top = np.sort(net)[::-1][:max(1, len(net) // 100)].sum()
        avg = lambda v: usd(v.mean()) if len(v) else '–'
        out.append(dict(late=late_trades(en, net, d, cut), stats=[['Average win', avg(net[net > 0])], ['Average loss', avg(net[net <= 0])], ['Average per trade', avg(net)], ['Typical time in trade', span(float(np.median(hold)))],
                                                                 ['Longest losing streak', f'{worst} trades'], ['Net without the best 1% of trades', usd(net.sum() - top)]],
                        exits=[[a, float((why == k).mean())] for k, a in enumerate(WHY) if (why == k).any()],
                        tables=[['By side', part(('Longs', 'Shorts'), (d > 0, d < 0))],
                                ['By entry time (UTC)', part(('Asia, 22-07', 'London, 07-13', 'New York, 13-22'), ((hour >= 22) | (hour < 7), (hour >= 7) & (hour < 13), (hour >= 13) & (hour < 22)))]]))
    return out


def check(n, E=None):
    """The canonical and n random runs, traded by the engine with the weekly list from their own engine shadow."""
    from runtime.whitelist.refit import merge_legs, weekly_schedule
    E, rng, w0 = E or Engine(), np.random.default_rng(1), pd.Timestamp(WF, tz='UTC').value
    pick = lambda: {p: str(rng.choice(ORDER[p])) for p in ('Gap', 'Volatility gate', 'ORB', 'Cap', 'Contra-close')} | dict(zip(('Stop', 'Target', 'Trail', 'Arming'), EXITS[rng.integers(len(EXITS))])) | {'Side': SIDES[0], 'Whitelist': 'Weekly'}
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
    ap = argparse.ArgumentParser(); ap.add_argument('--rebuild', action='store_true'); ap.add_argument('--check', type=int, metavar='N')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    assert not os.environ.get('RECIPE'), 'the map starts from the canonical recipe: unset RECIPE'
    sys.path.insert(0, str(Path.home() / '.claude' / 'skills' / 'strategy-map'))
    E = compute() if a.rebuild or not (STORE / f'{set_id(*SETS[-1])}_m.npy').exists() else None
    if a.check is not None:
        return check(a.check, E)
    del E
    from names import export
    from strategy_map import build, ruin_columns
    z = np.load(STORE / 'days.npz')
    days = pd.to_datetime(z['days'] * DAY)
    P, R = load()
    i = R.index[(R[list(PARAMS)] == pd.Series(CANON)).all(axis=1)]
    assert len(i) == 1
    for p in PARAMS:
        R[p] = pd.Categorical(R[p], ORDER[p], ordered=True)
    T = build(P, days, R, fixed=[(i[0], 'Canonical', 'bt/optimal_config.py', 'The canonical recipe, refit every Monday')], out=RES / 'strategy_map.html', title='FVG sniper gold strategy map', auto=5, repo='sniper_engine',
              params=PARAMS, split='Side', extra=ruin_columns(days, float(z['top'])), detail=detail, benchmark='gold',
              note="Tested at 0.01 lots (1 oz) per trade, $0.40 spread, on 1-second bars; stops and trails fill at their level, without slippage. The whitelist is refit every week on earlier trades only, but the settings were chosen on this whole period. Same dates as the FVG book map. Canonical trail: shorts trail 2 ATR or half of the open profit, whichever is closer, from 1 ATR; longs give back 25% of the open profit from $10. HVN: a high-volume price area; targets sit at the 1st to 3rd one ahead, stops behind the nearest one behind the entry. Contra-close: once open shorts were entered on average this far above open longs, the matching sizes are closed against each other. Ruin is the chance within one year, counting losses on open trades.")
    export('sniper_engine', ROOT / 'bt' / 'recipes.json')
    for r in T.itertuples():
        print(f'{r.label}: {r.title}\n   {r.n} trades, {r.wr:.0%} wins, net {r.net:,.0f}, DD {r.dd:,.0f}, net/DD {r.net_dd:.1f}, ruin {r.ruin1000:.1%}/{r.ruin2000:.1%}/{r.ruin3000:.1%}\n   why: {r.why}\n   watch: {r.watch}')
    print(RES / 'strategy_map.html')


if __name__ == '__main__':
    main()
