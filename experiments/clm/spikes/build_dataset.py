#!/usr/bin/env python3
"""
Build CLM fine-tuning data from market-intel's Binance spikes.

    cd ~/LuminaV2/market-intel && ./.venv/bin/python ~/LuminaV2/experiments/clm/spikes/build_dataset.py

Runs in market-intel's venv (it needs vss / live / the kline store). Writes, for
each walk-forward fold, the layout train/finetune.py --task choice reads:

    clm/spikes/data/fold_<M>/spike/train.parquet   months <  M
    clm/spikes/data/fold_<M>/spike/test.parquet    month  == M

plus clm/spikes/data/meta.parquet: one row per spike with its outcome, its EV
under the traded rule, and the in-house scorer's causal percentile on the same
row -- the benchmark the fine-tuned head must beat.

The label is the user's trading rule, exactly as research/filters/bracket_eval.py
encodes it:  WIN = the high touches +10% before the low touches -5% (24h window,
entry = mid of the bar after the spike). A stop is final; a same-minute touch of
both counts as the stop; no +10% inside 24h is a loss. Historical verdicts come
from out/bracket.parquet; live rows are raced fresh with the same function.

The STATE is prose (the CLM heads were trained on prose, never JSON) built ONLY
from the 39 inputs the live scorer uses at the spike minute (predict5.FEATS) --
nothing after entry. If the fine-tuned head beats the scorer, it is because it
reads those inputs better, not because it saw more.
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
from bracket_eval import race                                   # noqa: E402
from predict5 import FEATS                                       # noqa: E402
from vss.config import OUT_DIR                                   # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import FOLDS, QID, QUESTION                          # noqa: E402

DOW = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

OUT = Path(__file__).resolve().parent / "data"
TARGET, STOP = 0.10, 0.05
def ok(v) -> bool:
    return v is not None and not (isinstance(v, float) and math.isnan(v))


def pct(v, d=1, signed=True) -> str:
    return f"{v*100:+.{d}f}%" if signed else f"{v*100:.{d}f}%"


def prose(coin: str, ts: int, f: dict) -> str:
    """One paragraph per spike from the scorer's own inputs, in plain sentences."""
    t = pd.Timestamp(ts, unit="ms")
    s = [f"Binance perpetual {coin}, {DOW[t.dayofweek]} {t:%H:%M} UTC."]
    s.append(f"A one-minute volume spike: {f['r5']:,.0f}x the previous five minutes and "
             f"{f['r1']:,.0f}x the ten-minute average, with ${f['qv']/1e3:,.0f}K traded in "
             f"that minute, {f['qv_share']:.1f}x the whole previous hour's volume.")
    s.append(f"The spike candle moved {pct(f['s_cl'])} with a {pct(f['s_rng'], signed=False)} range "
             f"(upper wick {pct(f['s_upw'], signed=False)}, lower wick {pct(f['s_dnw'], signed=False)}), "
             f"closing at {f['s_close_pos']*100:.0f}% of its range. That range is "
             f"{f['z_rng']:.0f} times the coin's normal one-minute volatility.")
    if ok(f.get("trade_usd_spike")) and ok(f.get("buy_share_spike")):
        s.append(f"Buyers took {f['buy_share_spike']*100:.0f}% of the spike-minute volume; the average "
                 f"trade was ${f['trade_usd_spike']:,.0f} and there were {f['trades_ratio']:.0f}x "
                 f"the usual number of trades.")
    s.append(f"Before the spike the price moved {pct(f['m5'])} in five minutes, {pct(f['m60'])} in an "
             f"hour and {pct(f['m240'])} in four hours. It sat at {f['pos24']*100:.0f}% of its "
             f"24-hour range and {pct(f['from_hi7'])} from its 7-day high.")
    if ok(f.get("ret_30d")) and ok(f.get("best_day_30d")):
        s.append(f"Over 30 days it is {pct(f['ret_30d'])}, and its best single day in that time was "
                 f"{pct(f['best_day_30d'])}.")
    sl = f.get("since_last")
    s.append("It is the first spike on this coin we have recorded."
             if not ok(sl) or sl < 0 else
             f"Its previous spike was {sl/60:,.1f} hours ago; this is its spike number "
             f"{int(f['n_today'])} today.")
    s.append(f"Across the market, {int(f['sofar'])} spikes have fired so far today and "
             f"{int(f['mkt60'])} in the last hour.")
    extra = []
    if ok(f.get("age_days")):
        extra.append(f"the contract is {f['age_days']:.0f} days old")
    if ok(f.get("log_price")):
        extra.append(f"the price is ${10**f['log_price']:.4g}")
    extra.append("the coin also has a spot market" if f.get("has_spot") else "it has no spot market")
    s.append(extra[0][0].upper() + "; ".join(extra)[1:] + ".")
    return " ".join(s)


def ev_of(res: str, end_ret: float) -> float:
    """What the rule actually pays: +10% on a win, -5% on a stop, the 24h close otherwise."""
    if res == "win":
        return TARGET
    if res == "stop":
        return -STOP
    return float(end_ret) if ok(end_ret) else 0.0


def historical() -> pd.DataFrame:
    T = pd.read_parquet(OUT_DIR / "tpeak_bands.parquet")
    B = pd.read_parquet(OUT_DIR / "bracket.parquet")[["symbol", "ts", "res"]]
    d = T.merge(B, on=["symbol", "ts"], how="inner")
    d["bench"] = d["pct"]
    d["src"] = "research"
    return d


def live(after_ts: int) -> pd.DataFrame:
    c = sqlite3.connect(MI / "live" / "live.db")
    d = pd.read_sql("select symbol, ts, features, pct_live as bench, end_ret from spikes "
                    "where venue='binance' and final=1 and features is not null and ts > ? "
                    "and pct_live is not null", c, params=(after_ts,))
    F = pd.DataFrame([json.loads(x) for x in d.features])
    d = pd.concat([d.drop(columns=["features"]).reset_index(drop=True), F.reset_index(drop=True)], axis=1)
    d = d.loc[:, ~d.columns.duplicated()]
    verdicts = []
    for sym, g in d.groupby("symbol"):
        verdicts += race(sym, g)
    R = pd.DataFrame(verdicts)[["symbol", "ts", "res"]] if verdicts else pd.DataFrame(columns=["symbol", "ts", "res"])
    d = d.merge(R, on=["symbol", "ts"], how="inner")
    d["src"] = "live"
    return d


def main() -> int:
    H = historical()
    L = live(int(H.ts.max()))
    cols = ["symbol", "ts", "res", "end_ret", "bench", "src"] + FEATS
    D = pd.concat([H[cols], L[cols]], ignore_index=True).sort_values("ts").reset_index(drop=True)
    D = D[D[["r5", "r1", "qv", "s_cl", "s_rng", "pos24", "m60"]].notna().all(axis=1)]
    D["month"] = pd.to_datetime(D.ts, unit="ms").dt.strftime("%Y-%m")
    D["win"] = (D.res == "win").astype(int)
    D["ev"] = [ev_of(r, e) for r, e in zip(D.res, D.end_ret)]
    D["id"] = [f"{s}:{t}" for s, t in zip(D.symbol, D.ts)]
    assert not D.id.duplicated().any()
    D["state"] = [prose(s[:-4] if s.endswith("USDT") else s, int(t), r)
                  for s, t, r in zip(D.symbol, D.ts, D[FEATS].to_dict("records"))]

    OUT.mkdir(parents=True, exist_ok=True)
    D[["id", "symbol", "ts", "month", "src", "res", "win", "ev", "end_ret", "bench"]].to_parquet(OUT / "meta.parquet")
    q, g = json.dumps(QUESTION), {"win": json.dumps({QID: {"label": "win"}}),
                                  "lose": json.dumps({QID: {"label": "lose"}})}
    rows = pd.DataFrame({"id": D.id, "state": D.state, "questions": q,
                         "gold": [g["win"] if w else g["lose"] for w in D.win], "month": D.month})

    print(f"{len(D):,} spikes  ({(D.src=='research').sum():,} research through "
          f"{pd.Timestamp(H.ts.max(), unit='ms'):%Y-%m-%d}, {(D.src=='live').sum():,} live)  "
          f"win rate {D.win.mean()*100:.1f}%  mean EV {D.ev.mean()*100:+.2f}%")
    print(D.groupby("month").agg(n=("win", "size"), win=("win", "mean"), ev=("ev", "mean")).assign(
        win=lambda x: (x.win*100).round(1), ev=lambda x: (x.ev*100).round(2)).to_string())
    for M in FOLDS:
        tr, te = rows[rows.month < M], rows[rows.month == M]
        p = OUT / f"fold_{M}" / "spike"
        p.mkdir(parents=True, exist_ok=True)
        tr.drop(columns=["month"]).to_parquet(p / "train.parquet")
        te.drop(columns=["month"]).to_parquet(p / "test.parquet")
        print(f"fold {M}: train {len(tr):,} (win {D.loc[tr.index,'win'].mean()*100:.1f}%)  "
              f"test {len(te):,} (win {D.loc[te.index,'win'].mean()*100:.1f}%)")
    i = int(D.index[D.win == 1][-1])
    print("\nexample state (a recent WIN):\n" + D.at[i, "state"])
    lens = D.state.str.len()
    print(f"\nstate length: median {lens.median():.0f} chars, max {lens.max()}  (~4 chars/token; limit 2048 tokens)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
