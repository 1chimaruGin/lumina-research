#!/usr/bin/env python3
"""
Build the POST-SCORER GATE dataset: the scorer has flagged a spike; take it or leave it?

    cd ~/LuminaV2/market-intel && ./.venv/bin/python ~/LuminaV2/experiments/clm/spikes/build_gate.py

Runs in market-intel's venv. Starts from the same 7.4k Binance spikes, prose and
first-touch labels as build_dataset.py, then appends information the scorer has
NEVER had. Every added fact is causal -- known at the spike minute:

  * the scorer's own verdict, as text (its causal percentile)
  * burst size: other coins spiking in the same minute / last five minutes
  * market regime: trailing-7-day DECIDED win rate (all spikes, and high-band
    spikes), and how many spikes fired that week
  * Bitcoin's 1h and 24h return into the spike minute
  * the coin's own track record: its last <=5 spikes whose outcome was already
    decided before this minute (win / stop / neither, peak, age), plus any
    earlier spike still open

Outputs (clm/spikes/data_gate/):
  fold_<M>/spike/{train,test}.parquet   CLM choice rows (train = months < M, test = month M)
  meta.parquet                          id, band, bench, win, ev, month, day
  numeric.parquet                       FEATS + the same new facts as numbers,
                                        for a gradient-boosted gate. That arm
                                        separates "the information helps" from
                                        "CLM helps" -- see gate_eval.py.
"""
from __future__ import annotations

import json
import math
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

MI = Path("/home/kyi/LuminaV2/market-intel")
sys.path.insert(0, str(MI))
sys.path.insert(0, str(MI / "research" / "filters"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bracket_eval import race                                   # noqa: E402
from predict5 import FEATS                                       # noqa: E402
from vss import klines                                           # noqa: E402
from vss.config import OUT_DIR                                   # noqa: E402
from build_dataset import ev_of, ok, pct, prose                  # noqa: E402
from common import FOLDS, GATE_QID, GATE_QUESTION, NEWNUM        # noqa: E402

OUT = Path(__file__).resolve().parent / "data_gate"
MIN, DAY = 60_000, 86_400_000
WEEK = 7*DAY
TRACK_N = 5


def historical() -> pd.DataFrame:
    T = pd.read_parquet(OUT_DIR / "tpeak_bands.parquet")
    B = pd.read_parquet(OUT_DIR / "bracket.parquet")[["symbol", "ts", "res", "when", "peak"]]
    d = T.drop(columns=[c for c in ("peak",) if c in T.columns]).merge(B, on=["symbol", "ts"], how="inner")
    d["bench"] = d["pct"]; d["src"] = "research"
    return d


def live(after_ts: int) -> pd.DataFrame:
    c = sqlite3.connect(MI / "live" / "live.db")
    d = pd.read_sql("select symbol, ts, features, pct_live as bench, end_ret from spikes "
                    "where venue='binance' and final=1 and features is not null and ts > ? "
                    "and pct_live is not null", c, params=(after_ts,))
    F = pd.DataFrame([json.loads(x) for x in d.features])
    d = pd.concat([d.drop(columns=["features"]).reset_index(drop=True), F.reset_index(drop=True)], axis=1)
    d = d.loc[:, ~d.columns.duplicated()]
    v = []
    for sym, g in d.groupby("symbol"):
        v += race(sym, g)
    R = pd.DataFrame(v)[["symbol", "ts", "res", "when", "peak"]]
    d = d.merge(R, on=["symbol", "ts"], how="inner"); d["src"] = "live"
    return d


def pool_ts() -> np.ndarray:
    """Every Binance 50x spike minute we know of -- for burst and activity counts."""
    # dedup on (symbol, minute), NOT on minute: np.unique on timestamps collapsed
    # every burst to one entry and made same_min zero for all 7,403 rows
    a = pd.read_parquet(OUT_DIR / "bracket.parquet", columns=["symbol", "ts"])
    c = sqlite3.connect(MI / "live" / "live.db")
    b = pd.read_sql("select symbol, ts from spikes where venue='binance'", c)
    p = pd.concat([a, b], ignore_index=True).drop_duplicates(["symbol", "ts"])
    return np.sort(p.ts.to_numpy(np.int64))


def btc_returns(ts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    d = klines.load("um", "BTCUSDT")
    t, c = d.ts.to_numpy(np.int64), d.close.to_numpy(float)
    def close_before(x):            # last close strictly before minute x
        i = np.searchsorted(t, x, side="left") - 1
        out = np.full(len(x), np.nan); okm = i >= 0
        out[okm] = c[i[okm]]; return out
    c0, c1, c24 = close_before(ts), close_before(ts - 60*MIN), close_before(ts - 1440*MIN)
    return c0/c1 - 1, c0/c24 - 1


def gate_prose(base: str, r: dict) -> str:
    s = [base]
    s.append(f"Our scoring model places this spike at the {r['bench']*100:.0f}th percentile of all "
             f"spikes it has scored.")
    sm, s5 = int(r["same_min"]), int(r["same_5min"])
    s.append(f"{sm} other coin{'s' if sm != 1 else ''} spiked in this exact minute and {s5} in the "
             f"last five minutes.")
    if r["reg7_n"] > 0:
        hi = (f"; high-scoring spikes won {r['reg7_hi_win']*100:.0f}% of {int(r['reg7_hi_n'])}"
              if r["reg7_hi_n"] > 0 else "")
        s.append(f"Market regime: over the past seven days {int(r['reg7_n'])} spikes were decided and "
                 f"{r['reg7_win']*100:.0f}% won{hi}. {int(r['act7'])} spikes fired across the market "
                 f"in that week.")
    else:
        s.append("Market regime: no spike has been decided in the past seven days.")
    if ok(r["btc_1h"]) and ok(r["btc_24h"]):
        s.append(f"Bitcoin is {pct(r['btc_1h'])} over the last hour and {pct(r['btc_24h'])} over 24 hours.")
    tr = r["track"]
    if tr:
        parts = []
        for age_h, res, peak in tr:
            age = f"{age_h/24:.1f} days ago" if age_h >= 48 else f"{age_h:.0f} hours ago"
            what = {"win": "won (+10% before -5%)", "stop": "stopped out (-5% first)",
                    "timeout": "neither target nor stop"}[res]
            parts.append(f"{age} {what}, peak {pct(peak)}")
        s.append(f"This coin's last {len(tr)} spike{'s' if len(tr) != 1 else ''} with a known outcome: "
                 + "; ".join(parts) + ".")
    else:
        s.append("No earlier spike on this coin has a known outcome.")
    if r["n_open"] > 0:
        s.append(f"{int(r['n_open'])} earlier spike{'s' if r['n_open'] != 1 else ''} on this coin "
                 f"{'are' if r['n_open'] != 1 else 'is'} still open.")
    return " ".join(s)


def main() -> int:
    H = historical(); L = live(int(H.ts.max()))
    cols = ["symbol", "ts", "res", "when", "peak", "end_ret", "bench", "src"] + FEATS
    D = pd.concat([H[cols], L[cols]], ignore_index=True).sort_values("ts").reset_index(drop=True)
    D = D[D[["r5", "r1", "qv", "s_cl", "s_rng", "pos24", "m60"]].notna().all(axis=1)].reset_index(drop=True)
    D["ts"] = D.ts.astype(np.int64)
    D["month"] = pd.to_datetime(D.ts, unit="ms").dt.strftime("%Y-%m")
    D["win"] = (D.res == "win").astype(int)
    D["ev"] = [ev_of(r, e) for r, e in zip(D.res, D.end_ret)]
    D["id"] = [f"{s}:{t}" for s, t in zip(D.symbol, D.ts)]
    assert not D.id.duplicated().any()
    # when a spike's outcome became KNOWN: win/stop at the touch, timeout at the window end
    D["decided"] = np.where(D.res.isin(["win", "stop"]), D.ts + (D.when.fillna(0) + 2)*MIN, D.ts + 1443*MIN).astype(np.int64)

    # burst + activity from the full spike pool
    P = pool_ts(); ts = D.ts.to_numpy()
    D["same_min"] = np.searchsorted(P, ts, "right") - np.searchsorted(P, ts, "left") - 1
    D["same_5min"] = np.searchsorted(P, ts, "right") - np.searchsorted(P, ts - 5*MIN, "right") - 1
    D["act7"] = np.searchsorted(P, ts, "left") - np.searchsorted(P, ts - WEEK, "left")

    # regime: decided strictly before this minute, within 7 days
    def regime(mask):
        o = np.argsort(D.decided.to_numpy()[mask]); dec = D.decided.to_numpy()[mask][o]
        cw = np.concatenate([[0], np.cumsum(D.win.to_numpy()[mask][o])])
        hi = np.searchsorted(dec, ts, "left"); lo = np.searchsorted(dec, ts - WEEK, "left")
        n = hi - lo; w = cw[hi] - cw[lo]
        return n, np.where(n > 0, w/np.maximum(n, 1), np.nan)
    D["reg7_n"], D["reg7_win"] = regime(np.ones(len(D), bool))
    D["reg7_hi_n"], D["reg7_hi_win"] = regime((D.bench >= 0.85).to_numpy())

    D["btc_1h"], D["btc_24h"] = btc_returns(ts)

    # coin track record: earlier spikes of the same coin, decided before this minute
    track, tr_num = [None]*len(D), np.full((len(D), 8), np.nan)
    for _, g in D.groupby("symbol"):
        idx = g.index.to_numpy(); gts = g.ts.to_numpy(); gdec = g.decided.to_numpy()
        gres = g.res.to_numpy(); gpk = g.peak.to_numpy(float)
        for j, i in enumerate(idx):
            prior = np.arange(j)
            known = prior[gdec[prior] < gts[j]]
            opened = prior[gdec[prior] >= gts[j]]
            last = known[-TRACK_N:][::-1]
            track[i] = [((gts[j] - gts[k])/3.6e6, gres[k], gpk[k]) for k in last]
            wins = (gres[known] == "win").sum(); stops = (gres[known] == "stop").sum()
            tr_num[i] = [len(known), wins, stops, wins/len(known) if len(known) else np.nan,
                         {"win": 1, "stop": -1, "timeout": 0}[gres[known[-1]]] if len(known) else np.nan,
                         (gts[j] - gts[known[-1]])/3.6e6 if len(known) else np.nan,
                         gpk[known[-1]] if len(known) else np.nan, len(opened)]
    D["track"] = track
    D[["tr_n", "tr_wins", "tr_stops", "tr_win_rate", "tr_last_res", "tr_last_age_h", "tr_last_peak", "n_open"]] = tr_num

    D["state"] = [gate_prose(prose(s[:-4] if s.endswith("USDT") else s, int(t), f), r)
                  for s, t, f, r in zip(D.symbol, D.ts, D[FEATS].to_dict("records"),
                                        D[NEWNUM + ["track"]].to_dict("records"))]
    D["band"] = pd.cut(D.bench, [-1, .85, .90, .95, 1.01], labels=["<0.85", "0.85-0.89", "0.90-0.94", "0.95+"]).astype(str)
    D["day"] = D.ts // DAY

    OUT.mkdir(parents=True, exist_ok=True)
    D[["id", "symbol", "ts", "day", "month", "src", "band", "bench", "res", "win", "ev"]].to_parquet(OUT / "meta.parquet")
    D[["id", "month", "win"] + FEATS + NEWNUM].to_parquet(OUT / "numeric.parquet")
    q = json.dumps(GATE_QUESTION)
    gold = {1: json.dumps({GATE_QID: {"label": "take"}}), 0: json.dumps({GATE_QID: {"label": "leave"}})}
    rows = pd.DataFrame({"id": D.id, "state": D.state, "questions": q, "gold": [gold[w] for w in D.win], "month": D.month})
    for M in FOLDS:
        p = OUT / f"fold_{M}" / "spike"; p.mkdir(parents=True, exist_ok=True)
        rows[rows.month < M].drop(columns=["month"]).to_parquet(p / "train.parquet")
        rows[rows.month == M].drop(columns=["month"]).to_parquet(p / "test.parquet")

    print(f"{len(D):,} spikes, win {D.win.mean()*100:.1f}%")
    print(D.groupby("band").agg(n=("win", "size"), win=("win", "mean"), ev=("ev", "mean")).assign(
        win=lambda x: (x.win*100).round(1), ev=lambda x: (x.ev*100).round(2)).to_string())
    print("\nnew-information coverage:")
    for c in ("same_min", "btc_1h", "reg7_n", "tr_n", "n_open"):
        v = D[c]; print(f"  {c:<10} non-null {v.notna().mean()*100:5.1f}%   median {v.median():.2f}   p90 {v.quantile(.9):.2f}")
    print(f"  track record present on {sum(1 for t in track if t)/len(D)*100:.0f}% of spikes")
    print("\nunivariate sanity (win rate by bucket, all spikes):")
    for c, bins in (("same_min", [-1, 0, 1, 4, 99]), ("tr_win_rate", [-0.01, 0, 0.2, 0.5, 1.01]), ("reg7_win", [-0.01, .1, .15, .2, 1.01])):
        b = pd.cut(D[c], bins); t = D.groupby(b, observed=True).win.agg(["size", "mean"])
        print(f"  {c}: " + "  ".join(f"{str(i)}: {m*100:.1f}% (n={n})" for i, (n, m) in t.iterrows()))
    i = int(D.index[(D.win == 1) & (D.bench >= .9)][-1])
    print("\nexample gate state (recent high-band WIN):\n" + D.at[i, "state"])
    lens = D.state.str.len(); print(f"\nstate length median {lens.median():.0f} max {lens.max()} chars")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
