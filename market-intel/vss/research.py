"""
Edge measurement — the part that answers "is a volume spike actually tradeable?"

A conditional mean return means nothing on its own. Every number here is
reported against the unconditional baseline drawn from the same universe and
the same period, with a t-stat, so a 0.3% "edge" that is just what these coins
do every 15 minutes shows up as zero lift.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .label import DEFAULT_HORIZONS


def _stats(x: np.ndarray) -> dict:
    x = x[np.isfinite(x)]
    n = len(x)
    if n == 0:
        return {"n": 0, "mean": np.nan, "median": np.nan, "p_up": np.nan, "std": np.nan}
    return {
        "n": n,
        "mean": float(x.mean()),
        "median": float(np.median(x)),
        "p_up": float((x > 0).mean()),
        "std": float(x.std(ddof=1)) if n > 1 else np.nan,
    }


def edge_table(
    labeled: pd.DataFrame,
    baseline: pd.DataFrame | None = None,
    horizons=DEFAULT_HORIZONS,
) -> pd.DataFrame:
    """Per-horizon conditional vs unconditional forward returns."""
    rows = []
    for h in horizons:
        col = f"fwd_ret_{h}"
        if col not in labeled.columns:
            continue
        s = _stats(labeled[col].to_numpy(dtype=float))
        row = {
            "horizon_min": h,
            "n": s["n"],
            "mean_ret": s["mean"],
            "median_ret": s["median"],
            "p_up": s["p_up"],
            "mean_mfe": float(np.nanmean(labeled[f"mfe_{h}"])) if f"mfe_{h}" in labeled else np.nan,
            "mean_mae": float(np.nanmean(labeled[f"mae_{h}"])) if f"mae_{h}" in labeled else np.nan,
        }
        if baseline is not None and not baseline.empty and col in baseline.columns:
            b = _stats(baseline[col].to_numpy(dtype=float))
            row["base_mean"] = b["mean"]
            row["base_p_up"] = b["p_up"]
            row["lift"] = s["mean"] - b["mean"] if np.isfinite(s["mean"]) else np.nan
            # Welch t-stat, conditional vs baseline
            if s["n"] > 1 and b["n"] > 1 and np.isfinite(s["std"]) and np.isfinite(b["std"]):
                se = np.sqrt(s["std"] ** 2 / s["n"] + b["std"] ** 2 / b["n"])
                row["t_stat"] = (s["mean"] - b["mean"]) / se if se > 0 else np.nan
            else:
                row["t_stat"] = np.nan
        rows.append(row)
    return pd.DataFrame(rows)


def bucket_report(
    labeled: pd.DataFrame,
    col: str,
    horizon: int = 15,
    q: int = 5,
) -> pd.DataFrame:
    """Forward return by quintile of a feature — finds which spikes are the good ones."""
    y = f"fwd_ret_{horizon}"
    if col not in labeled.columns or y not in labeled.columns:
        return pd.DataFrame()
    d = labeled[[col, y]].replace([np.inf, -np.inf], np.nan).dropna()
    if len(d) < q * 5:
        return pd.DataFrame()
    try:
        d["bucket"] = pd.qcut(d[col], q, duplicates="drop")
    except ValueError:
        return pd.DataFrame()
    g = d.groupby("bucket", observed=True)[y].agg(
        n="size", mean_ret="mean", median_ret="median",
        p_up=lambda s: float((s > 0).mean()),
    ).reset_index()
    g["feature"] = col
    return g


def hour_report(labeled: pd.DataFrame, horizon: int = 15) -> pd.DataFrame:
    y = f"fwd_ret_{horizon}"
    if "hour" not in labeled.columns or y not in labeled.columns:
        return pd.DataFrame()
    return (labeled.groupby("hour")[y]
            .agg(n="size", mean_ret="mean", p_up=lambda s: float((s > 0).mean()))
            .reset_index())


def symbol_report(labeled: pd.DataFrame, horizon: int = 15, top: int = 25) -> pd.DataFrame:
    """Concentration check — an 'edge' carried by two tickers is not an edge."""
    y = f"fwd_ret_{horizon}"
    if y not in labeled.columns:
        return pd.DataFrame()
    g = (labeled.groupby("symbol")[y]
         .agg(n="size", mean_ret="mean", total_ret="sum",
              p_up=lambda s: float((s > 0).mean()))
         .reset_index()
         .sort_values("total_ret", ascending=False))
    return pd.concat([g.head(top), g.tail(top)]).drop_duplicates()


def directional_split(labeled: pd.DataFrame, horizon: int = 15) -> pd.DataFrame:
    """Does the taker-buy share on the spike bar predict the direction?"""
    y = f"fwd_ret_{horizon}"
    if "taker_buy_share" not in labeled.columns or y not in labeled.columns:
        return pd.DataFrame()
    d = labeled[["taker_buy_share", y]].dropna()
    if d.empty:
        return pd.DataFrame()
    d["aggressor"] = np.where(d["taker_buy_share"] >= 0.5, "buy", "sell")
    return (d.groupby("aggressor")[y]
            .agg(n="size", mean_ret="mean", p_up=lambda s: float((s > 0).mean()))
            .reset_index())


def format_table(df: pd.DataFrame, floatfmt: str = "{: .5f}") -> str:
    """Plain-text table (no tabulate dependency)."""
    if df is None or df.empty:
        return "  (no rows)"
    d = df.copy()
    for c in d.columns:
        if pd.api.types.is_float_dtype(d[c]):
            d[c] = d[c].map(lambda v: floatfmt.format(v) if pd.notna(v) else "     -")
        else:
            d[c] = d[c].astype(str)
    widths = {c: max(len(str(c)), d[c].str.len().max()) for c in d.columns}
    head = "  ".join(str(c).rjust(widths[c]) for c in d.columns)
    sep = "  ".join("-" * widths[c] for c in d.columns)
    body = "\n".join(
        "  ".join(row[c].rjust(widths[c]) for c in d.columns)
        for _, row in d.iterrows()
    )
    return f"{head}\n{sep}\n{body}"
