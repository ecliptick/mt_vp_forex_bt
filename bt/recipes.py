"""Strategy names -> engine settings. bt/optimal_config.py calls this with the RECIPE environment variable; the strategy map replays the same settings.

recipes.json holds {name: settings} for every named strategy of this repo. The strategy map writes it (names.py: export) and refuses to
change a name that is already there. What a strategy does not name comes from the constants in bt/optimal_config.py, for all of them alike.

swaps.json holds {name: {slot: settings}}: a swap of 2 or 4 strategies, each trading only its side and its calm or volatile hours, with its own cap.
One engine run is one slot, RECIPE=<name>:<1, 2, 3 or 4>; the slots share nothing, so the swap is their sum (python -m runtime.sweeps.swap <name>).
"""
import json
from functools import cache
from pathlib import Path

LIST = Path(__file__).with_name('recipes.json')
SWAPS = Path(__file__).with_name('swaps.json')
# Labels are part of the permanent strategy names: never reword them, and never change what one stands for.
SIDES = {'Longs and shorts': 'both', 'Longs only': 'long', 'Shorts only': 'short'}
VOLS = {'On': 1.0, 'Off': 0.0}
ORBS = {'–': 0, '15 min': 15}
STOPS = {f'HVN (max ${v})': float(v) for v in (5, 10, 15, 30)}
TARGETS = {'1st HVN': 1, '2nd HVN': 2, '3rd HVN': 3, 'None': 0}
CONTRA = {'Off': 0.0, '$5': 5.0, '$20': 20.0}
LISTS = {'Weekly': True, 'None': False}
TRAILS = {('Canonical', '–'): dict(trail_mode='combined', trail_atr_mult=2.0, trail_activation_mult=1.0, trail_giveback_frac=0.5, trail_long_mode='giveback', trail_long_activation_usd=10.0, trail_long_giveback_frac=0.25),
          ('Off', '–'): dict(trail_mode='off', trail_long_mode='')}
for _a in (8, 16, 32, 48):
    _on = dict(trail_long_mode='', trail_long_activation_usd=0.0, trail_long_giveback_frac=0.0, trail_activation_mult=float(_a))
    TRAILS |= {(f'{k} ATR', f'{_a} ATR'): dict(trail_mode='chandelier', trail_atr_mult=float(k), **_on) for k in (4, 8, 16)}
    TRAILS |= {(f'Gives back {g}%', f'{_a} ATR'): dict(trail_mode='giveback', trail_giveback_frac=g / 100, **_on) for g in (25, 50)}
KEYS = {'Side', 'Gap', 'Volatility gate', 'ORB', 'Stop', 'Target', 'Trail', 'Arming', 'Whitelist', 'Cap', 'Contra-close'}
REGIMES = {'–': '', 'Calm (rolling)': 'calm', 'Volatile (rolling)': 'volatile'}


def engine(s):
    """Engine settings (build_engine_kwargs names) of one strategy, without its gap size, target caps and whitelist."""
    o = dict(TRAILS[s['Trail'], s['Arming']], trade_sides=SIDES[s['Side']], sl_max_usd=STOPS[s['Stop']], orb_minutes=ORBS[s['ORB']], max_same_dir_open=int(s['Cap']),
             contra_close=s['Contra-close'] != 'Off', contra_close_distance_usd=CONTRA[s['Contra-close']],
             vol_state_min_range_norm=VOLS[s['Volatility gate']], vol_state_min_expand_prev_day=VOLS[s['Volatility gate']])
    return o | (dict(tp_mode='fvg_mult', tp_zone_mult_fallback=1e6) if s['Target'] == 'None' else dict(tp_mode='hvn_single', tp_zone_mult_fallback=200.0, nth_hvn_n=TARGETS[s['Target']]))


@cache
def names():
    return json.loads(LIST.read_text(encoding='utf-8'))


def swaps():
    return json.loads(SWAPS.read_text(encoding='utf-8')) if SWAPS.exists() else {}


def settings(name):
    """The settings behind RECIPE: a named strategy, or <swap>:<number of the slot>."""
    swap, _, slot = name.partition(':')
    if swap in swaps():
        slots = list(swaps()[swap].values())
        if slot not in map(str, range(1, len(slots) + 1)):
            raise ValueError(f'the engine cannot run the swap {swap} in one go: RECIPE={swap}:1 to :{len(slots)}, or python -m runtime.sweeps.swap {swap}')
        return slots[int(slot) - 1]
    if name not in names():
        raise KeyError(f'{name} is not in {LIST}')
    return names()[name]


def constants(name):
    """The bt/optimal_config.py constants of a named strategy. Raises for an unknown name or setting."""
    s = dict.fromkeys(('ORB', 'Arming'), '–') | settings(name)
    regime, close, sized, risk = (s.pop(k, '–') for k in ('Volatility state', 'When state ends', 'Size by stop', 'Risk per trade'))
    lots = {'FOREX_LOTS': float(s.pop('Lots'))} if 'Lots' in s else {}
    if regime not in REGIMES:  # names from the few hours the map used a fitted forecast
        raise ValueError(f'the engine cannot run Volatility state = {regime}, only {", ".join(list(REGIMES)[1:])}')
    if sized != '–' and risk == '–':
        raise ValueError(f'{name}: Size by stop needs Risk per trade, the dollars lost at the stop')
    if set(s) != KEYS:
        raise ValueError(f'{name}: the engine does not know {sorted(set(s) ^ KEYS)}')
    return lots | {k.upper(): v for k, v in engine(s).items()} | dict(DETECTOR_FVG_MIN_ZONE_USD=float(s['Gap'][1:]), TP_CAPS=s['Target'] != 'None', WEEKLY_WHITELIST=LISTS[s['Whitelist']],
                                                                VOL_REGIME=REGIMES[regime], REGIME_CLOSE=close == 'Close', SIZE_STOP_RISK_USD=float(risk) if sized != '–' else 0.0)
