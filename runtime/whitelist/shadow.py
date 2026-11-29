"""Shadow trades: the recipe (plus any overrides) with the structure whitelist off AND the per-side cap off
(max_same_dir_open=0), one continuous run from the corpus start. Every trade carries its 5-break signature (side|5 breaks),
so the weekly refit picks keys from trades the whitelisted engine never took. Ported from C:\\coding\\fvg_book.
`cached_sweep` builds one per cell automatically (cached under runtime/whitelist/_shadows/).

    python -m runtime.whitelist.shadow --out shadow.csv [--start 2024-01-01 --end 2026-07-16] [--set knob=value ...]
"""
import argparse
from pathlib import Path

CORPUS_START = '2024-01-01'
SHADOW_DIR = Path(__file__).parent / '_shadows'


def shadow_trades(start: str, end: str, engine_over: dict | None = None, *, vp_over: dict | None = None, det_over: dict | None = None,
                  st_over: dict | None = None, sw_over: dict | None = None):
    import pandas as pd
    from bt import optimal_config as oc
    from bt._engine.vp_multi_target_engine import _sequence_signature
    from bt.vp_engine import run_vp_sniper_backtest_forex
    from runtime.sweeps.cached_sweep import DEFAULT_DATA, ArtifactCache, load_bars
    bars = load_bars(DEFAULT_DATA, start, end)
    art = ArtifactCache(DEFAULT_DATA, f"{DEFAULT_DATA.stem}__{start.replace('-', '')}_{end.replace('-', '')}", start, end,
                        vp_overrides=vp_over or {}, detector_overrides=det_over or {}, structure_overrides=st_over or {}).build_or_load(bars)
    swing = art['swing_cap']
    if sw_over:
        from bt._engine.swing_cap import build_daily_swing
        swing = build_daily_swing(bars, **oc.build_swing_kwargs(**sw_over))
    ek = oc.build_engine_kwargs(swing_cap=swing, p95_cap=art['p95_cap'], structure=art['structure'], vol_state=art['vol_state'],
                                **{**(engine_over or {}), 'max_same_dir_open': 0})
    res, _ = run_vp_sniper_backtest_forex(bars=bars, zones=art['zones'], vp_set=art['vp_set'], lots=oc.FOREX_LOTS, contract_size=oc.FOREX_CONTRACT_SIZE,
                                          engine_kwargs=ek, record_equity_curve=False)
    st = art['structure']
    tns = bars['time'].values.astype('datetime64[ns]').astype('int64')
    return pd.DataFrame([dict(tid=t.trade_id, placed_ns=int(tns[t.signal_bar]), entry_ns=t.entry_time_ns, exit_ns=t.exit_time_ns, d=t.direction, entry=t.entry_price, exit=t.exit_price, qty=t.qty_oz,
                              net=t.pnl_net_usd, reason=t.exit_reason, sig=('long' if t.direction > 0 else 'short') + '|' + _sequence_signature(st, t.signal_bar, 5))
                         for t in res.trades])


def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--start', default=CORPUS_START); ap.add_argument('--end', default='2026-07-16')
    ap.add_argument('--set', nargs='*', default=[], metavar='knob=value', help='engine overrides, e.g. sl_max_usd=10 contra_close=false')
    a = ap.parse_args()
    from runtime.sweeps.cached_sweep import _parse_grid_values
    T = shadow_trades(a.start, a.end, {k: _parse_grid_values(v)[0] for k, v in (x.split('=', 1) for x in a.set)})
    T.to_csv(a.out, index=False)
    print(f'{len(T)} shadow trades, net ${T.net.sum():.2f}, {T.sig.nunique()} signatures -> {a.out}')


if __name__ == '__main__':
    main()
