"""Shadow trades: the canonical recipe with the structure whitelist off AND the per-side cap off (max_same_dir_open=0), one
continuous run. Every trade carries its 5-break signature (side|5 breaks), so `runtime.whitelist.refit` can refit the
whitelist weekly on trades the whitelisted engine never took. Ported from C:\coding\fvg_book.

    python -m runtime.whitelist.shadow --out runtime/whitelist/shadow.csv [--start 2024-01-01 --end 2026-07-16] [--set knob=value ...]
"""
import argparse
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--start', default='2024-01-01'); ap.add_argument('--end', default='2026-07-16')
    ap.add_argument('--set', nargs='*', default=[], metavar='knob=value', help='engine overrides, e.g. sl_max_usd=10 contra_close=false')
    a = ap.parse_args()
    import pandas as pd
    from bt import optimal_config as oc
    from bt._engine.vp_multi_target_engine import _sequence_signature
    from bt.vp_engine import run_vp_sniper_backtest_forex
    from runtime.sweeps.cached_sweep import DEFAULT_DATA, ArtifactCache, _parse_grid_values, load_bars
    over = {k: _parse_grid_values(v)[0] for k, v in (x.split('=', 1) for x in a.set)}
    bars = load_bars(DEFAULT_DATA, a.start, a.end)
    art = ArtifactCache(DEFAULT_DATA, f"{DEFAULT_DATA.stem}__{a.start.replace('-', '')}_{a.end.replace('-', '')}", a.start, a.end).build_or_load(bars)
    ek = oc.build_engine_kwargs(swing_cap=art['swing_cap'], p95_cap=art['p95_cap'], structure=art['structure'], vol_state=art['vol_state'],
                                **{'structure_seq_whitelist': None, 'max_same_dir_open': 0, **over})
    res, _ = run_vp_sniper_backtest_forex(bars=bars, zones=art['zones'], vp_set=art['vp_set'], lots=oc.FOREX_LOTS, contract_size=oc.FOREX_CONTRACT_SIZE,
                                          engine_kwargs=ek, record_equity_curve=False)
    st = art['structure']
    T = pd.DataFrame([dict(entry_ns=t.entry_time_ns, exit_ns=t.exit_time_ns, d=t.direction, entry=t.entry_price, exit=t.exit_price, qty=t.qty_oz,
                           net=t.pnl_net_usd, reason=t.exit_reason, sig=('long' if t.direction > 0 else 'short') + '|' + _sequence_signature(st, t.signal_bar, 5))
                      for t in res.trades])
    T.to_csv(a.out, index=False)
    print(f'{len(T)} shadow trades, net ${T.net.sum():.2f}, {T.sig.nunique()} signatures -> {a.out}')


if __name__ == '__main__':
    main()
