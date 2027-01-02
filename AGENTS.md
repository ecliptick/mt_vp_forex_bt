# sniper_engine

**Market data lives in `C:\data`, outside every repo** (search there if a path fails): `crypto\binance_um_aggtrades\raw` (BTCUSDT aggTrades), `crypto\aggtrades_daily` (weekly-fetched days), `crypto\cache\ticks`, `crypto\sweep_cache`; `forex\xauusd` (Dukascopy gold, `XAUUSD_S1_1y.parquet`), `forex\sweep_cache`, `forex\sweep_cache_fvg_book`. The old `ict_tier_v2\data\binance_um_aggtrades\raw` and `forex_wash\data` are links to it.

Backtest engine for the SNIPER FVG strategy on XAUUSD (MT4/MT5), 0.01 lots × 100 oz = 1 oz per trade, 100× leverage.


**Canon:** the canonical recipe's full-corpus result is published to the global `C:\coding\canon\<asset>\<strat>` (skill `/canon`, schema in its README). Re-publish after every promote.

## Workflow

**engine change → param sweep → promote to canonical.** Nothing else. Skills: `/engine-change`, `/sweep`, `/promote`.

## Layout

| path | role |
|---|---|
| `bt/_engine/` | the engine: FVG detector, market structure, volume profile, vol state, caps, bar loop |
| `bt/vp_engine.py` | XAUUSD sizing wrapper (`qty_oz = lots × contract_size`) |
| `bt/optimal_config.py` | **the canonical recipe** — the only place a parameter value lives |
| `bt/recipes.py`, `bt/recipes.json` | strategy names -> settings; every named strategy of this repo |
| `runtime/sweeps/cached_sweep.py` | the sweep driver |
| `runtime/sweeps/strategy_map.py` | 334k-run replay grid (entries, stops, targets, trails, whitelist, cap, contra-close, size by stop) and `_results/strategy_map.html` (`strategy-map` skill). `--rebuild` after an engine change (~35 min), `--sizes` replays all cells from the saved trades, `--check N` compares N runs with the engine. Gate and trail settings are read from `bt/optimal_config.py`, but `CANON` is written by hand: update it after a promote |
| `runtime/results/` | results registry (`results/index.json`, `results/runs/`) |

Data: `C:\data\forex\xauusd\XAUUSD_S1_1y.parquet` (Dukascopy 1s bars, 2024-01-01 → 2026-11-16).

## Strategy names

Every strategy on the map has a permanent name (`python ~/.claude/skills/strategy-map/names.py <word>` looks one up). Never rename or reuse one.
Run one: `python -m runtime.sweeps.cached_sweep --recipe <name> --start 2024-01-01 --end <end> --i-know`, or set `RECIPE=<name>` for any script. Unset = the canonical recipe.
The weekly whitelist is built from that strategy's own shadow, as for every cell, so there is no list to fit or commit. Strategies with `Whitelist: None` trade every signature from `--wf-start`.
Rebuilding the map updates `bt/recipes.json`; commit it. The labels and settings in `bt/recipes.py` are what the names stand for: never change them.

**Deploying:** read `C:\coding\sniper_ob_engulf_engine_forex\HANDOFF.md` first; `bt/` alone does not build its inputs.

**Swaps (2 or 4 strategies, one per side and volatility state, 2027-01-02).** `bt/swaps.json` holds them, `RECIPE=<swap>:<1 to 4>` loads one slot, `python -m runtime.sweeps.swap <name>` runs all and adds them up. Each slot is its own book. `vol_regime` (read at the fill) and `size_stop_risk_usd` are engine settings; `Lots` in a slot sets its size. How it works and what is missing live: AGENTS.md of `sniper_ob_engulf_engine_forex`, section Running a swap. Engine against map on `example_best_per_regime`, 2024-01-01 to 2026-12-11: 6,563 trades in both, $25,634.83 / $25,635.25, max DD $1,462; $20,718 of it in 2026, and picked in hindsight.
Backtest only: this repo has no live code. Promoting a name = copying its settings into `bt/optimal_config.py`, the user's call; then update `CANON` in the map and `CANONICAL` in `tests/test_recipes.py`.

## Execution model

* Entries are resting **limit orders** filled on touch, at the limit price.
* Exits book at the **SL/TP level exactly**, including when a bar gaps through it. No slippage, no overshoot.
* A bar touching both SL and TP: the stop wins.
* Cost: `SPREAD_USD = 0.40` round trip per oz, charged on every closed trade and contra-close leg pro rata by size (engine `spread_usd`). Net = gross − cost.
* Timestamps are int64 epoch **nanoseconds** (`bt._engine.timebase.to_ns_arr`).

## Rules

1. **Canonical = `bt/optimal_config.py`.** Every other number in this repo is stale until re-measured on the current code.
2. **Judge on net profit**, over one continuous window. Never split execution by month. Aggregate at most daily.
   **The whitelist is refit weekly (rolling); there is no fixed list.** Every `cached_sweep` cell builds its own shadow (same overrides, whitelist and cap off, 2024-01-01 → window end; cached in `runtime/whitelist/_shadows/`) and each Monday trades the keys picked from shadow trades closed before it. No trades before `--wf-start` (2024-04-01).
3. **No placebos, no market-drift / passive-hold comparisons.**
4. **A new knob lands in this order:** engine parameter → config constant → `build_engine_kwargs` (or the right builder) → its `_*_OVERRIDES_ALLOWED` set. A knob not on an allowlist raises `KeyError`.
5. **No look-ahead.** Detector verdicts (`inverted_bar`, `superseded_bar`, `played_out_bar`, `expired_bar`) cover the whole file; only read one at bar `i` as `0 <= verdict_bar <= i`.
6. **Windows over 31 days** need `--i-know`. State window, cells and cost before launching one. Never run two long runs at once (memory).
7. **Imports must be cheap.** Work goes under `if __name__ == "__main__":`.
8. **Every sweep is recorded** in `results/` by the driver. Check `python -m runtime.results.cli list` before re-measuring.

## Canonical recipe (summary — the file is the truth)

| area | values |
|---|---|
| entry | `entry_mode=dual`, `entry_fill_model=touch`, `fill_model=pessimistic` |
| stop | `sl_mode=hvn_lvn`, `sl_nth_hvn_n=1`, `sl_min_usd=0.94`, `sl_max_usd=15.0`, `sl_zone_mult=40` |
| target | `tp_mode=hvn_single`, `nth_hvn_n=3`, `tp_zone_mult_fallback=200`, `swing_cap_pct=3.0`, rolling p95 cap on, `max_hold_secs=0` (lifespan off; contra-close keeps open trades low) |
| trail | shorts: `trail_mode=combined`, k=2, activation=1×ATR1m, giveback=0.5 · longs: `trail_long_mode=giveback`, on at $10 profit, gives back 25% · `trail_sides=both` |
| gates | `vol_state_min_range_norm=1.0`, `vol_state_min_expand_prev_day=1.0`, weekly walk-forward `structure_seq_whitelist_schedule` (each Monday: every `side|5 breaks` key with EV > 0 and ≥ 20 trades among shadow trades closed before it), `structure_gate` off |
| cost | `spread_usd=0.40` per oz round trip |
| book | `trade_sides=both`, `conflict_policy=stack`, `max_same_dir_open=20`, `contra_close=True`, `contra_close_distance_usd=5.0` |
| detector | `fvg_min_zone_usd=0.30`, 60s resample, `structure_pivot_len=9`, `vp_rows=200` |

Old fixed-list baseline (in-sample, removed 2026-11-16): 11,770 trades, net $10,748.68. Not comparable to anything measured now.
**Honest number, engine weekly walk-forward** (`cached_sweep`, the default now: each Monday the engine trades the keys picked from shadow trades closed before it; scored 2024-04 → 2026-07, $0.40 spread, contra/cap live, 2026-11-16): 12,503 trades, EV $0.301, net $3,760, max DD $2,480, Sharpe 0.76.
Contra under the weekly refit (engine, own shadow per value): off $3,163 · **$5 $3,760** · $7.5 $3,342 · $10 $3,489 · $12.5 $3,566 · $15 $3,222. Roughly neutral; $5 kept.
Rejected after cost: ATR-scaled SL ceiling (`sl_max_atr_mult` 6–20; 15× +$365 net but DD +43%, Sharpe 1.36 vs 1.61), structure gate without whitelist (−$2,421).

## Metrics and ranking

* Each sweep cell records `sharpe_mtm` (daily mark-to-market equity changes, open positions marked at each UTC day's last close), `sharpe_daily` (realised P&L by exit day) and both daily series. Both are annualised ×√252.
* `python -m runtime.sweeps.rank [--since TS] [--sort mtm|daily|dsr]` ranks full-corpus cells and adds the deflated Sharpe (a probability, computed on the MTM series, with trials = cells ranked).
* Report every cell with trades, EV, net, Δ net, max DD and Sharpe.

## Contra-close

Fires when the size-weighted average short entry minus the size-weighted average long entry is at least `contra_close_distance_usd`. It closes min(long size, short size) at the bar close, pro-rata across EVERY open trade: the smaller side fully, each trade on the larger side by the same fraction (the rest stays open). Individual trade P&L is not checked; losers are netted too.

## Known book effect

With a wide swing cap the target is rarely hit and contra-close netting dominates (cap 3.0, trail off: contra-close legs made $18,146 of $15,839 net). Treat net gains that come mostly from `contra_close` as book composition, not entry skill.

## Removed SL/TP knobs

`sl_buffer_usd`, `poc_buffer_usd`, `tp_hvn_proxy_frac`, `tp_p95_mult`, `sl_scale_min/max`, `tp_scale_min/max`, and the config constants `PARTIAL_CLOSE_PCT`, `TP2_*`. They had no effect on the canonical recipe; the canonical result is unchanged without them.

Mostly inactive, still live: `tp_zone_mult_fallback` (only bites well below 200), `sl_min_usd` (only above ~$1).

## Whitelist refit (ported from `C:\coding\fvg_book`)

Automatic in `cached_sweep` (own shadow per cell). By hand: `python -m runtime.whitelist.shadow --out shadow.csv [--set knob=value]`, then
`python -m runtime.whitelist.refit shadow.csv` (`--min-n 20`): prints walk-forward, no whitelist, and the trades the walk-forward rejected (negative net = the filter removes losers).
`cached_sweep --wf-shadow shadow.csv` reuses one shadow for every cell (only valid if the knob does not change the shadow). Contra-close couples trades, so the refit walk-forward is approximate. Exact, without the engine: `python -m runtime.whitelist.replay nocontra.csv --keys-from shadow.csv --start 2024-01-01 --end <day>` replays a `--set contra_close=false` shadow through the weekly lists (at order placement), the per-side cap (placement and fill) and pro-rata contra-close, bar by bar in the engine's order. Equals the engine leg for leg (2026-11-23: Jun 2026 534 legs -$831.1116, Oct 2025 591 legs -$27.8902, 0 mismatches). The Monday retrain writes it to `weekly/<date>_replay.txt`.
