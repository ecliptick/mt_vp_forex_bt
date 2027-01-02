"""Every strategy name loads as a config; the canonical name changes nothing; the map's settings are the loader's."""
import importlib.util
from pathlib import Path

import pytest

from bt import recipes

CANONICAL = 'destruction_xophsnurture_of_guerillatactics'  # as of 2027-01-01; after a promote, replace it by the new canonical's name


def config(monkeypatch, name):
    monkeypatch.setenv('RECIPE', name)
    spec = importlib.util.spec_from_file_location('config_under_test', Path(recipes.__file__).with_name('optimal_config.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def values(m):
    return {k: v for k, v in vars(m).items() if k.isupper() and not k.startswith('_') and k != 'RECIPE'}


def test_canonical_name_is_the_file(monkeypatch):
    assert values(config(monkeypatch, CANONICAL)) == values(config(monkeypatch, ''))


def test_every_name(monkeypatch):
    base = values(config(monkeypatch, ''))
    for n, s in recipes.names().items():
        if {'Size by stop', 'Decision tree'} & set(s) or s.get('Volatility state', '–') not in recipes.REGIMES:  # a name does not say how many dollars, and a tree is a swap (bt/swaps.json)
            with pytest.raises(ValueError, match='Size by stop|Decision tree|Volatility state'):
                recipes.constants(n)
        else:
            assert set(recipes.constants(n)) <= set(base), n


def test_settings_reach_the_builders(monkeypatch):
    c = config(monkeypatch, 'fawn_shatteredchains_of_quickgetaway')
    k = c.build_engine_kwargs(swing_cap='x', p95_cap='x')
    want = dict(trade_sides='both', orb_minutes=15, sl_max_usd=15.0, tp_mode='fvg_mult', swing_cap=None, p95_cap=None, trail_mode='chandelier', trail_long_mode='', trail_atr_mult=16.0, trail_activation_mult=48.0,
                max_same_dir_open=20, contra_close=False, vol_state_min_range_norm=0.0, vol_state_min_expand_prev_day=0.0)
    assert {x: k[x] for x in want} == want
    assert c.build_detector_kwargs()['fvg_min_zone_usd'] == 0.3 and c.WEEKLY_WHITELIST


def test_each_slot_of_a_swap_is_its_own_recipe(monkeypatch):
    s = recipes.names()['fawn_shatteredchains_of_quickgetaway'] | {'Volatility gate': 'Off'}
    monkeypatch.setattr(recipes, 'swaps', lambda: {'s': {'Longs when calm': s | {'Side': 'Longs only', 'Volatility state': 'Calm (rolling)', 'When state ends': 'Close'}, 'Shorts when volatile': s | {'Side': 'Shorts only', 'Volatility state': 'Volatile (rolling)', 'Size by stop': 'Equal risk', 'Risk per trade': '9.5', 'Lots': '0.03'}}})
    a, b = recipes.constants('s:1'), recipes.constants('s:2')
    assert (a['TRADE_SIDES'], a['VOL_REGIME'], a['SIZE_STOP_RISK_USD']) == ('long', 'calm', 0.0)
    assert (b['TRADE_SIDES'], b['VOL_REGIME'], b['SIZE_STOP_RISK_USD']) == ('short', 'volatile', 9.5)
    assert a['REGIME_CLOSE'] and not b['REGIME_CLOSE']
    assert 'FOREX_LOTS' not in a and b['FOREX_LOTS'] == 0.03
    for bad in ('s', 's:0', 's:3', 's:x'):
        with pytest.raises(ValueError, match='in one go'):
            recipes.constants(bad)
    c = config(monkeypatch, 's:2').build_engine_kwargs(swing_cap=None, p95_cap=None)
    assert (c['vol_regime'], c['size_stop_risk_usd']) == ('volatile', 9.5)


def test_every_saved_swap_runs():
    for name, slots in recipes.swaps().items():
        assert len(slots) in (2, 4)
        for i in range(len(slots)):
            recipes.constants(f'{name}:{i + 1}')


def test_unknown_name(monkeypatch):
    with pytest.raises(KeyError):
        config(monkeypatch, 'no_such_strategy')


@pytest.mark.parametrize('side, want', [('both', {1, -1}), ('long', {1}), ('short', {-1})])
def test_trade_sides(side, want):
    """The engine once ignored 'short' and traded both sides."""
    from bt import optimal_config as oc
    from bt._engine.ict_signals import detect_fvg
    from bt._engine.market_structure import detect_market_structure
    from bt._engine.timebase import to_ns_arr
    from bt._engine.volume_profile import build_volume_profiles
    from bt.vp_engine import run_vp_sniper_backtest_forex
    from runtime.sweeps.cached_sweep import detector_kwargs_from_recipe
    from tests.test_no_lookahead import _bars
    b = _bars()
    o, h, l, c = (b[x].to_numpy() for x in ('open', 'high', 'low', 'close'))
    zones = detect_fvg(open_=o, high=h, low=l, close=c, times_utc_ns=to_ns_arr(b), **detector_kwargs_from_recipe())
    st = detect_market_structure(h, l, c, pivot_len=9, ts_ns=to_ns_arr(b), resample_to_n_secs=60, detect_order_blocks=False, detect_liquidity=False)
    k = oc.build_engine_kwargs(trade_sides=side, structure=st, swing_cap=None, p95_cap=None, vol_state_min_range_norm=0.0, vol_state_min_expand_prev_day=0.0)
    res, _ = run_vp_sniper_backtest_forex(bars=b, zones=zones, vp_set=build_volume_profiles(b, file_stem='x', verbose=False), lots=0.01, contract_size=100.0, engine_kwargs=k, record_equity_curve=False)
    assert {t.direction for t in res.trades} == want


def test_closing_at_the_end_of_a_state_is_not_skipped(monkeypatch):
    """The engine jumps over quiet bars; until 2027-01-03 it jumped over the end of the state too and closed late."""
    import numpy as np
    from bt._engine import vol_regime
    from bt._engine.ict_signals import detect_fvg
    from bt._engine.timebase import to_ns_arr
    from bt._engine.volume_profile import build_volume_profiles
    from bt.vp_engine import run_vp_sniper_backtest_forex
    from tests.test_no_lookahead import _bars
    oc, b = config(monkeypatch, ''), _bars()
    t, (o, h, l, c) = to_ns_arr(b), (b[x].to_numpy() for x in ('open', 'high', 'low', 'close'))
    at = t[::997]
    on = np.arange(len(at)) % 2 == 0
    monkeypatch.setattr(vol_regime, 'states', lambda *_: (at, None, np.stack([on, ~on], 1)))
    zones, vp = detect_fvg(open_=o, high=h, low=l, close=c, times_utc_ns=t, resample_to_n_secs=60), build_volume_profiles(b, file_stem='x', verbose=False)

    def run(skip):
        k = oc.build_engine_kwargs(vol_regime='calm', regime_close=True, contra_close=False, swing_cap=None, p95_cap=None)
        res, _ = run_vp_sniper_backtest_forex(bars=b, zones=zones, vp_set=vp, lots=0.01, contract_size=100.0, engine_kwargs=k | {'skip_ahead': skip}, record_equity_curve=False)
        return [(x.entry_time_ns, x.exit_time_ns, x.exit_price, x.exit_reason) for x in res.trades]
    jumped = run(True)
    ended = [x for x in jumped if x[3] == 'regime_end']
    assert jumped == run(False) and ended and {x[1] for x in ended} <= set(at[on].tolist())
