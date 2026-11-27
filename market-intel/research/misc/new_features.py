#!/usr/bin/env python3
"""
Feature families the model has never seen. Do any of them add anything?

    python new_features.py

The spike is a trigger, not a cause. Everything currently fed to the model is
measured AT the spike, from price, volume, open interest and positioning. Five
families are missing that are cheap to compute and plausibly causal:

  PERSISTENCE  does the volume STAY elevated after the spike, or die? A spike
               that decays is a one-off print; one that sustains is somebody
               still working an order. Only visible for candidates whose spike
               is at least a day old — which is precisely the pool we now trade.
  COIN HISTORY has THIS coin pumped after its own previous spikes? Some names
               are serial pumpers with a promoter who does it repeatedly, and
               nothing in the current feature set carries coin identity at all.
  BREADTH      how many OTHER coins are pumping right now. A pump in a dead tape
               is a different event from one during an altcoin melt-up, and
               regime is currently represented only by two BTC columns.
  CLOCK        hour of day and day of week. The entry currently fires at
               midnight UTC for no reason other than the loop being daily, and
               these coins trade on Asian hours.
  ANATOMY      the shape of the spike: how many bars it lasted, how far price
               moved DURING it, and where it closed within its own range. A
               spike with no price move is accumulation; one that closes on its
               low is distribution.

Breadth is the one that can leak, so it is built only from events whose outcome
was already known on the decision day — pumps from 14 to 7 days ago, never the
ones still in flight.

Each family is added to the existing feature set and scored by the change in
walk-forward AUC. Families are tested separately and then together, because
several may be re-expressing the same thing.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sklearn.ensemble import HistGradientBoostingClassifier   # noqa: E402
from sklearn.metrics import roc_auc_score                     # noqa: E402

from vss import klines                                      # noqa: E402
from profit_eval import kl                                    # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                      # noqa: E402

PUMP, DAYS = 0.50, 7
df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
df = df.sort_values("ts").reset_index(drop=True)
print(f"{len(df):,} spike events", flush=True)

# ── outcome + the price-path features ───────────────────────────────────
H = DAYS * 1440
Y = np.full(len(df), np.nan)
persist = {k: np.full(len(df), np.nan) for k in
           ("vol_persist_1d", "vol_persist_3d", "vol_decay")}
anat = {k: np.full(len(df), np.nan) for k in
        ("spike_bars", "spike_px_move", "spike_close_pos", "spike_hour",
         "spike_dow")}
for sym, grp in df.groupby("symbol"):
    d = kl(sym)
    TS = d["ts"].to_numpy(); O = d["open"].to_numpy(); HI = d["high"].to_numpy()
    LO = d["low"].to_numpy(); CL = d["close"].to_numpy()
    dd = klines.load("um", sym) if False else d
    QV = klines.load("um", sym)["quote_volume"].to_numpy(dtype=float) \
        if "quote_volume" not in d else d["quote_volume"].to_numpy(dtype=float)
    n = len(d)
    for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
        i = int(np.searchsorted(TS, ts0))
        if i + 1 + H >= n or i < 1500:
            continue
        en = O[i + 1]
        if not np.isfinite(en) or en <= 0:
            continue
        Y[ix] = 1.0 if (HI[i + 1:i + 1 + H] >= en * (1 + PUMP)).any() else 0.0
        base = np.nanmean(QV[i - 1440:i])
        if base > 0:
            persist["vol_persist_1d"][ix] = np.nansum(QV[i + 1:i + 1441]) / (base * 1440)
            persist["vol_persist_3d"][ix] = np.nansum(QV[i + 1:i + 4321]) / (base * 4320)
            d1 = np.nansum(QV[i + 1:i + 1441])
            d3 = np.nansum(QV[i + 2881:i + 4321])
            persist["vol_decay"][ix] = d3 / d1 if d1 > 0 else np.nan
        # anatomy of the spike itself
        w = QV[max(i - 30, 0):i + 1]
        thr = np.nanmedian(QV[i - 1440:i]) * 5 if i >= 1440 else np.nan
        anat["spike_bars"][ix] = float(np.nansum(w >= thr)) if np.isfinite(thr) else np.nan
        anat["spike_px_move"][ix] = CL[i] / O[i] - 1.0 if O[i] > 0 else np.nan
        rng = HI[i] - LO[i]
        anat["spike_close_pos"][ix] = ((CL[i] - LO[i]) / rng) if rng > 0 else 0.5
        t = pd.Timestamp(ts0, unit="ms", tz="UTC")
        anat["spike_hour"][ix] = t.hour
        anat["spike_dow"][ix] = t.dayofweek

for k, v in {**persist, **anat}.items():
    df[k] = v
df["Y"] = Y
df = df[np.isfinite(df["Y"])].reset_index(drop=True)
print(f"{len(df):,} with outcome | base {df['Y'].mean()*100:.2f}%", flush=True)

# ── coin history: this coin's own past pump rate, strictly prior ────────
df["coin_prior_spikes"] = df.groupby("symbol").cumcount()
df["coin_prior_pumps"] = (df.groupby("symbol")["Y"]
                          .apply(lambda s: s.shift(1).expanding().sum())
                          .reset_index(level=0, drop=True))
df["coin_pump_rate"] = df["coin_prior_pumps"] / df["coin_prior_spikes"].replace(0, np.nan)

# ── breadth: only pumps already RESOLVED by the decision day ───────────
df["dayi"] = (df["ts"] // 86_400_000).astype(int)
res = df[["dayi", "Y"]].copy()
res["known_on"] = res["dayi"] + DAYS
agg = res.groupby("known_on")["Y"].agg(["sum", "count"])
roll = agg.reindex(range(int(df.dayi.min()), int(df.dayi.max()) + 2),
                   fill_value=0).rolling(7, min_periods=1).sum()
df["breadth_pumps_7d"] = df["dayi"].map(roll["sum"]).astype(float)
df["breadth_rate_7d"] = (df["dayi"].map(roll["sum"])
                         / df["dayi"].map(roll["count"]).replace(0, np.nan))
df["breadth_spikes_7d"] = df["dayi"].map(roll["count"]).astype(float)

FAMILIES = {
    "PERSISTENCE": ["vol_persist_1d", "vol_persist_3d", "vol_decay"],
    "COIN HISTORY": ["coin_prior_spikes", "coin_prior_pumps", "coin_pump_rate"],
    "BREADTH": ["breadth_pumps_7d", "breadth_rate_7d", "breadth_spikes_7d"],
    "CLOCK": ["spike_hour", "spike_dow"],
    "ANATOMY": ["spike_bars", "spike_px_move", "spike_close_pos"],
}
DROP = {"symbol", "day", "ts", "up_first", "pumped", "peak", "trough", "mult",
        "entry", "win", "q", "chain", "base", "excess_peak", "pumped_excess",
        "btc_fwd", "Y", "dayi"}
NEW = [c for f in FAMILIES.values() for c in f]
BASE = [c for c in df.columns if c not in DROP and c not in NEW
        and pd.api.types.is_numeric_dtype(df[c])]
print(f"{len(BASE)} baseline features | {len(NEW)} new across "
      f"{len(FAMILIES)} families\n", flush=True)

df["q"] = df["day"].dt.to_period("Q").astype(str)
quarters = sorted(df["q"].unique())


def wf_auc(cols):
    ps, ys = [], []
    for i, q in enumerate(quarters):
        if i < 2:
            continue
        tr, te = df[df["q"] < q], df[df["q"] == q]
        if len(tr) < 3000 or len(te) < 300:
            continue
        g = HistGradientBoostingClassifier(
            max_iter=250, learning_rate=0.06, max_leaf_nodes=31,
            min_samples_leaf=60, l2_regularization=1.0,
            early_stopping=True, validation_fraction=0.15, random_state=0)
        g.fit(tr[cols].to_numpy(float), tr["Y"].to_numpy())
        ps.append(g.predict_proba(te[cols].to_numpy(float))[:, 1])
        ys.append(te["Y"].to_numpy())
    return roc_auc_score(np.concatenate(ys), np.concatenate(ps))


b = wf_auc(BASE)
print(f"{'family':<16}{'AUC':>9}{'delta':>9}")
print(f"{'baseline':<16}{b:>9.4f}{'':>9}")
rows = [{"family": "baseline", "auc": b, "delta": 0.0}]
for name, cols in FAMILIES.items():
    v = wf_auc(BASE + cols)
    print(f"{name:<16}{v:>9.4f}{v-b:>+9.4f}", flush=True)
    rows.append({"family": name, "auc": v, "delta": v - b})
allf = wf_auc(BASE + NEW)
print(f"{'ALL NEW':<16}{allf:>9.4f}{allf-b:>+9.4f}")
rows.append({"family": "ALL NEW", "auc": allf, "delta": allf - b})
pd.DataFrame(rows).to_csv(OUT_DIR / "new_features.csv", index=False)
print(f"\n-> {OUT_DIR / 'new_features.csv'}")
