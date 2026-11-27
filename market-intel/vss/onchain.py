"""
On-chain features for the window ENDING at a CEX volume spike.

The design question is not "what can I compute from transfers" — it is "what
would look different if a pump were being *organised* rather than happening".
Four mechanisms, each measurable and each falsifiable:

1. ACCUMULATION
   Someone must acquire the float before they can push it. Net balance change
   concentrated in addresses that are adding, not churning, is the footprint.
   Measured as: share of volume ending in net accumulators, and how top-heavy
   that accumulation is.

2. COORDINATION
   An organic move has wallets arriving at their own pace. A campaign has many
   wallets touching the token for the FIRST time inside a tight window, often
   funded from the same place. This is the single most specific manipulation
   signature available on-chain: unrelated people do not discover an asset
   simultaneously.

3. FUNDING TOPOLOGY
   If those first-touch wallets trace back to one funder, that is one actor
   wearing many hats. `common_funder_share` is deliberately computed only over
   first-touch addresses, because established holders share funders for boring
   reasons (they all withdrew from the same exchange years ago).

4. CONCENTRATION
   Whether inflow is going to a few addresses or spread widely. Note the CEX
   study found the opposite of the intuitive answer — broad beat concentrated —
   so this is included to be tested, not because the sign is assumed.

Every window ends at the spike bar, so no feature can see the outcome. All
features are shares, ratios or counts normalised by window length, so they are
comparable across tokens of wildly different size — which is what a
cross-sectional ranking needs.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

BURN = {
    "0x0000000000000000000000000000000000000000",
    "0x000000000000000000000000000000000000dead",
}


def _gini(x: np.ndarray) -> float:
    x = np.sort(np.asarray(x, dtype=float))
    x = x[x > 0]
    n = len(x)
    if n < 2 or x.sum() <= 0:
        return np.nan
    idx = np.arange(1, n + 1)
    return float((2 * (idx * x).sum()) / (n * x.sum()) - (n + 1) / n)


def features(df: pd.DataFrame, window_days: float) -> dict:
    """Compute the on-chain feature set for one pre-spike transfer window."""
    if df is None or df.empty or len(df) < 25:
        return {}

    d = df.copy()
    d = d[~d["from"].isin(BURN) | ~d["to"].isin(BURN)]
    if d.empty:
        return {}
    d = d.sort_values("timeStamp")

    amt = d["amount"].to_numpy(dtype=float)
    total = float(np.nansum(amt))
    if not np.isfinite(total) or total <= 0:
        return {}

    # ── net balance change per address ────────────────────────────────────
    inflow = d.groupby("to")["amount"].sum()
    outflow = d.groupby("from")["amount"].sum()
    net = inflow.subtract(outflow, fill_value=0.0)
    accum = net[net > 0].sort_values(ascending=False)
    accum_total = float(accum.sum())

    # ── first-touch: addresses that RECEIVE before they ever SEND ─────────
    first_recv = d.groupby("to")["timeStamp"].min()
    first_send = d.groupby("from")["timeStamp"].min()
    # a first-touch address is one whose earliest appearance is a receipt
    ft = first_recv[~first_recv.index.isin(first_send.index)
                    | (first_recv < first_send.reindex(first_recv.index)
                       .fillna(np.inf))]
    ft = ft[~ft.index.isin(BURN)]

    hours = max(window_days * 24.0, 1.0)
    burst = burst_z = np.nan
    if len(ft) >= 3:
        buckets = (ft // 3600).astype(np.int64)
        counts = buckets.value_counts()
        burst = float(counts.max())
        mean_rate = len(ft) / hours
        burst_z = float(burst / mean_rate) if mean_rate > 0 else np.nan

    # ── funding topology of the first-touch cohort ────────────────────────
    common_funder = np.nan
    if len(ft) >= 5:
        first_rows = (d[d["to"].isin(ft.index)]
                      .sort_values("timeStamp")
                      .drop_duplicates(subset="to", keep="first"))
        if len(first_rows) >= 5:
            vc = first_rows["from"].value_counts()
            common_funder = float(vc.iloc[0] / len(first_rows))

    # ── hub concentration (DEX pools / CEX wallets dominate degree) ───────
    deg = pd.concat([d["from"], d["to"]]).value_counts()
    hub_share = float(deg.iloc[0] / (2 * len(d))) if len(deg) else np.nan

    recv = d["to"].nunique()
    send = d["from"].nunique()

    return {
        "oc_transfers": int(len(d)),
        "oc_transfers_per_day": len(d) / max(window_days, 1e-9),
        "oc_receivers": int(recv),
        "oc_senders": int(send),
        "oc_volume": total,
        # accumulation
        "oc_accum_share": accum_total / total,
        "oc_accumulators": int(len(accum)),
        "oc_accum_top5_share": (float(accum.head(5).sum() / accum_total)
                                if accum_total > 0 else np.nan),
        "oc_accum_gini": _gini(accum.to_numpy()),
        # coordination
        "oc_first_touch": int(len(ft)),
        "oc_first_touch_rate": len(ft) / max(window_days, 1e-9),
        "oc_first_touch_share": len(ft) / recv if recv else np.nan,
        "oc_burst": burst,
        "oc_burst_z": burst_z,
        "oc_common_funder": common_funder,
        # concentration / structure
        "oc_hub_share": hub_share,
        "oc_recv_per_send": recv / send if send else np.nan,
        "oc_inflow_gini": _gini(inflow.to_numpy()),
    }


FEATURE_NOTES = {
    "oc_accum_share": "share of volume ending in net accumulators",
    "oc_accum_top5_share": "how top-heavy that accumulation is",
    "oc_first_touch_rate": "new wallets acquiring per day",
    "oc_burst_z": "biggest hourly cluster of first-touches vs the window mean",
    "oc_common_funder": "largest share of new wallets funded from one address",
    "oc_hub_share": "share of transfer legs touching the busiest address",
    "oc_inflow_gini": "concentration of inflow across receivers",
}
