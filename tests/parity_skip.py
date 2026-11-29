"""Skip-ahead parity: the engine with skip_ahead on must produce the identical trade list as the plain per-bar loop.
    python -m tests.parity_skip [--start 2025-01-01 --end 2025-02-01]
"""
import argparse, time
from dataclasses import astuple


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--start', default='2025-01-01'); ap.add_argument('--end', default='2025-02-01'); a = ap.parse_args()
    from bt import optimal_config as oc
    from bt.vp_engine import run_vp_sniper_backtest_forex
    from runtime.sweeps.cached_sweep import DEFAULT_DATA, ArtifactCache, load_bars
    bars = load_bars(DEFAULT_DATA, a.start, a.end)
    art = ArtifactCache(DEFAULT_DATA, f'parity_{a.start}_{a.end}', a.start, a.end).build_or_load(bars)
    cells = {'canonical': {}, 'shadow+1s chandelier': dict(max_same_dir_open=0, trail_atr_src='1s', trail_mode='chandelier', trail_long_mode='chandelier',
                                                          trail_long_activation_usd=0.0, trail_atr_mult=16.0, trail_activation_mult=24.0),
             'long combined 1m arm 3': dict(trail_long_mode='combined', trail_long_activation_usd=0.0, trail_long_giveback_frac=0.0, trail_long_activation_mult=3.0)}
    ok = True
    for name, over in cells.items():
        out = {}
        for skip in (False, True):
            ek = oc.build_engine_kwargs(swing_cap=art['swing_cap'], p95_cap=art['p95_cap'], structure=art['structure'], vol_state=art['vol_state'], **over)
            t0 = time.perf_counter()
            res, _ = run_vp_sniper_backtest_forex(bars=bars, zones=art['zones'], vp_set=art['vp_set'], lots=oc.FOREX_LOTS, contract_size=oc.FOREX_CONTRACT_SIZE,
                                                  engine_kwargs={**ek, 'skip_ahead': skip}, record_equity_curve=False)
            out[skip] = ([astuple(t) for t in res.trades], time.perf_counter() - t0)
        same = out[False][0] == out[True][0]
        ok &= same
        net = sum(t[13] for t in out[True][0]) if out[True][0] else 0
        print(f'{name:22s} trades {len(out[False][0])} vs {len(out[True][0])}  identical={same}  plain {out[False][1]:.1f}s  skip {out[True][1]:.1f}s  ({out[False][1] / out[True][1]:.1f}x)')
    assert ok, 'PARITY FAILED'


if __name__ == '__main__':
    main()
