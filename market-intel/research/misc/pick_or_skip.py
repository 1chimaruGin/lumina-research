#!/usr/bin/env python3
"""
One name a day, or nothing: how accurate is the pick when we are allowed to skip?

    python pick_or_skip.py --pump 0.50 --days 7

Taking the best coin every single day forces a pick on days when nothing looks
good, and those days drag the average down. Being allowed to say "no confident
pick today" should raise precision on the days we do speak. The question is how
much, and at what cost in coverage.

Three ways to decide whether the day's leader is worth naming:

    SCORE    its NB score clears a threshold
    MARGIN   it is far enough ahead of the day's SECOND best — a leader that
             barely edges out the field is a weak leader even if its raw score
             is high, because raw score partly tracks how strong the whole day is
    FIRE     the plain count of conditions firing, kept as a sanity check
             against the weighted score

Every threshold is set on the score distribution of STRICTLY EARLIER quarters,
never on the test quarter, because a cut chosen on the data it is evaluated on
is not a cut at all.

Precision is reported with a Wilson 95% interval, which matters more here than
anywhere else in this repo: high thresholds mean few picks, and a headline like
"40% accurate" on 15 decisions is noise wearing a suit.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ensemble_tune import fire_matrix, fit, kl              # noqa: E402
from vss.config import DATA_DIR, OUT_DIR                    # noqa: E402


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (np.nan, np.nan)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (100 * max(c - h, 0.0), 100 * min(c + h, 1.0))


def touched(ev: pd.DataFrame, pump: float, horizons: list[int]) -> pd.DataFrame:
    maxH = max(horizons) * 1440
    n = len(ev)
    cols = {f"y{h}": np.full(n, np.nan) for h in horizons}
    pos = {ix: k for k, ix in enumerate(ev.index)}
    for sym, grp in ev.groupby("symbol"):
        d = kl(sym)
        TS = d["ts"].to_numpy(); O = d["open"].to_numpy(); HI = d["high"].to_numpy()
        for ix, ts0 in zip(grp.index, grp["ts"].to_numpy()):
            i = int(np.searchsorted(TS, ts0)); e = i + 1
            if e + maxH >= len(d):
                continue
            en = O[e]
            if not np.isfinite(en) or en <= 0:
                continue
            k = pos[ix]
            for h in horizons:
                seg = HI[e:e + h * 1440]
                cols[f"y{h}"][k] = 1.0 if (seg >= en * (1 + pump)).any() else 0.0
    out = ev.copy()
    for c, v in cols.items():
        out[c] = v
    return out.dropna(subset=[f"y{horizons[0]}"])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pump", type=float, default=0.50)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--horizons", default="3,7,14")
    ap.add_argument("--sample", type=int, default=64000)
    ap.add_argument("--out", default="pick_or_skip.csv")
    a = ap.parse_args()

    H = [int(x) for x in a.horizons.split(",")]
    df = pd.read_parquet(DATA_DIR / "ml_dataset_depth_all.parquet")
    if len(df) > a.sample:
        df = df.sample(a.sample, random_state=1)
    df = df.sort_values("ts").reset_index(drop=True)
    print(f"{len(df):,} spike events | pump >= +{a.pump:.0%} | "
          f"primary horizon {a.days}d", flush=True)

    df = touched(df, a.pump, H).reset_index(drop=True)
    df["Y"] = df[f"y{a.days}"]
    print(f"{len(df):,} events resolved | {df['day'].nunique()} distinct days | "
          f"cohort base {df['Y'].mean()*100:.2f}%\n", flush=True)

    df["q"] = df["day"].dt.to_period("Q").astype(str)
    quarters = sorted(df["q"].unique())

    leaders, past_scores = [], []
    for i, q in enumerate(quarters):
        if i < 2:
            continue
        tr, te = df[df["q"] < q], df[df["q"] == q].copy()
        if len(tr) < 3000 or len(te) < 300:
            continue
        cuts, wts, size = fit(tr, tr["Y"].to_numpy(), [0.20], tune=False)
        w = {c: wts.get(c, 0.0) / size.get(c, 1.0) for c in cuts}

        # score the TRAIN set too, so thresholds come from past data only
        Ftr = fire_matrix(tr, cuts)
        wv = np.array([w[c] for c in Ftr.columns])
        tr_s = Ftr.to_numpy().astype(float) @ wv
        tr_lead = (pd.DataFrame({"day": tr["day"].to_numpy(), "s": tr_s})
                   .groupby("day")["s"].max())

        F = fire_matrix(te, cuts)
        te["_s"] = F.to_numpy().astype(float) @ np.array([w[c] for c in F.columns])
        te["_fire"] = F.sum(axis=1).to_numpy()
        srt = te.sort_values("_s", ascending=False)
        top = srt.groupby("day").head(1).copy()
        second = (srt.groupby("day").nth(1)[["day", "_s"]]
                  .rename(columns={"_s": "_s2"}))
        top = top.merge(second, on="day", how="left")
        top["_margin"] = top["_s"] - top["_s2"].fillna(top["_s"])
        # cuts from the train-quarter leader distribution
        for pc in (0, 10, 20, 30, 40, 50, 60, 70, 80, 90):
            top[f"cut_{pc}"] = np.percentile(tr_lead, pc) if len(tr_lead) else -1e9
        leaders.append(top)
        past_scores.append(tr_lead)

    L = pd.concat(leaders).reset_index(drop=True)
    L.to_csv(OUT_DIR / a.out, index=False)
    ndays = len(L)
    print(f"{ndays} decision days in walk-forward test\n")

    print(f"PICK-OR-SKIP, one name per day, +{a.pump:.0%} within {a.days}d")
    print(f"{'rule':<22}{'picks':>7}{'cover%':>8}{'acc%':>8}"
          f"{'95% CI':>16}{'lift':>7}")
    base = df["Y"].mean() * 100
    rows = []

    def report(label, mask):
        n = int(mask.sum())
        if n < 8:
            return
        k = int(L.loc[mask, "Y"].sum())
        acc = 100 * k / n
        lo, hi = wilson(k, n)
        print(f"{label:<22}{n:>7}{100*n/ndays:>7.1f}%{acc:>7.1f}%"
              f"{f'[{lo:.1f}, {hi:.1f}]':>16}{acc/max(base,1e-9):>6.2f}x")
        rows.append({"rule": label, "picks": n, "coverage%": 100 * n / ndays,
                     "acc%": acc, "ci_lo": lo, "ci_hi": hi,
                     "lift": acc / max(base, 1e-9)})

    report("always pick (top-1)", pd.Series(True, index=L.index))
    for pc in (30, 50, 70, 80, 90):
        report(f"SCORE >= p{pc} of past", L["_s"] >= L[f"cut_{pc}"])
    for mq in (0.5, 0.7, 0.85):
        thr = L["_margin"].quantile(mq)
        report(f"MARGIN top {int((1-mq)*100)}%", L["_margin"] >= thr)
    for f in (4, 5, 6, 7):
        report(f"FIRE >= {f}", L["_fire"] >= f)
    # combined: strong score AND clear of the field
    for pc, mq in ((70, 0.5), (80, 0.5), (70, 0.7)):
        report(f"SCORE p{pc} + MARGIN {int((1-mq)*100)}%",
               (L["_s"] >= L[f"cut_{pc}"]) & (L["_margin"] >= L["_margin"].quantile(mq)))

    print(f"\ncohort base rate {base:.2f}%   |   "
          f"a rule is only real if its CI floor clears that")
    R = pd.DataFrame(rows)
    if not R.empty:
        R.to_csv(OUT_DIR / f"skip_rules_{int(a.pump*100)}_{a.days}d.csv", index=False)
        b = R.sort_values("acc%", ascending=False).iloc[0]
        print(f"\nbest rule: {b['rule']}  ->  {b['acc%']:.1f}% "
              f"[{b['ci_lo']:.1f}, {b['ci_hi']:.1f}] on {int(b['picks'])} picks "
              f"({b['coverage%']:.0f}% of days)")
        real = R[R["ci_lo"] > base]
        print(f"{len(real)} of {len(R)} rules have a CI floor above the base rate")
    print(f"-> {OUT_DIR / a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
