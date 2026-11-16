"""Apply the engine's per-side open-trade cap to an uncapped shadow trade list.

Trades are independent once opened (fixed stop + trail on their own path, contra-close off), so replaying entries in time
order and skipping any that would exceed `cap` open on that side reproduces a capped engine run without rerunning it.
"""
import heapq
import pandas as pd


def apply_cap(T: pd.DataFrame, cap: int = 20) -> pd.DataFrame:
    keep = []
    for _, g in T.sort_values('entry_ns').groupby('d', sort=False):
        open_exits: list = []
        for i, en, ex in zip(g.index, g.entry_ns.values, g.exit_ns.values):
            while open_exits and open_exits[0] < en:  # exited before this entry: slot is free (same-second exits still hold it, matching the engine)
                heapq.heappop(open_exits)
            if len(open_exits) < cap:
                heapq.heappush(open_exits, ex); keep.append(i)
    return T.loc[sorted(keep, key=lambda i: T.at[i, 'entry_ns'])]
# shortcut: check against the capped engine no-whitelist run is 23,749 vs 23,724 trades, net -2.5%, 91% same trades;
# the engine checks the cap at order fill inside its bar loop. Rerun the engine if an exact number is needed.
