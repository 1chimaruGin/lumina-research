#!/usr/bin/env python3
"""
Zero-shot: does CLM-8B say anything useful about a volume spike?

    .venv/bin/python demo_spike.py            # 40 most recent finished Binance spikes
    .venv/bin/python demo_spike.py --n 200    # bigger read; AUC needs a few hundred

Needs the encoder up (`./run.sh start`). Runs the heads in-process via
`clm.Engine`, so clm-serve is not required for this script.

What it does. Each finished spike from market-intel's live.db is rendered as a
short PROSE state (the README is explicit: the heads are trained on prose,
never JSON -- objects become `key: value` lines). CLM is then asked three typed
questions about it and to rank three candidate actions. The answers are lined
up against what actually happened, and over the batch we read:

  * AUC of P("will it run +10% before -5%") against the real outcome. 0.50 is
    coin-flip. The in-house scorer sits at ~0.65-0.67 on these rows.
  * how often it chooses "enter" on winners vs losers.

The honest prior is that a model post-trained on computer-use, gaming and
tool-calling trajectories has no reason to know anything about crypto
microstructure zero-shot. If it does not, the interesting path is the one the
README documents: fine-tune the 20M-param projection heads on OUR (state,
action, outcome) triples with a frozen encoder -- cheap, and the data exists.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import requests

DB = Path("/home/kyi/LuminaV2/market-intel/live/live.db")
EMB = "http://127.0.0.1:8090/v1/embeddings"


def fnum(x, d=1, pct=False, signed=False):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "unknown"
    v = x*100 if pct else x
    return f"{v:+.{d}f}%" if (pct and signed) else (f"{v:.{d}f}%" if pct else f"{v:,.{d}f}")


def state_text(r: sqlite3.Row, f: dict) -> str:
    """Prose, not JSON. Only what a trader could know at the spike minute."""
    when = f"{r['date']} {datetime.fromtimestamp(r['ts']/1000, timezone.utc):%H:%M} UTC"
    parts = [
        f"Binance perpetual {r['coin']}, {when}.",
        f"A one-minute volume spike: {fnum(r['r5'], 0)}x the previous five minutes and "
        f"{fnum(r['r1'], 0)}x the ten-minute average, with ${r['qv']/1000:,.0f}K traded in that minute.",
        f"The spike candle moved {fnum(f.get('s_cl'), 1, True, True)} and ranged {fnum(f.get('s_rng'), 1, True)}, "
        f"closing at {fnum(f.get('s_close_pos'), 0, True)} of its range.",
        f"Before it: {fnum(f.get('m60'), 1, True, True)} over the last hour, {fnum(f.get('m240'), 1, True, True)} over four hours, "
        f"sitting at {fnum(f.get('pos24'), 0, True)} of the 24-hour range and {fnum(f.get('from_hi7'), 1, True, True)} from the 7-day high.",
    ]
    sm = f.get("same_min"); nt = f.get("n_today")
    if sm is not None and not (isinstance(sm, float) and math.isnan(sm)):
        n_sm, n_t = int(sm), int(nt or 0)
        parts.append(f"{n_sm} other coin{'s' if n_sm != 1 else ''} spiked in the same minute; "
                     f"{n_t} spike{'s' if n_t != 1 else ''} so far today across the market.")
    age = f.get("age_days")
    if age is not None and not (isinstance(age, float) and math.isnan(age)):
        parts.append(f"The contract is {age:.0f} days old" + (" and the coin has a spot market." if f.get("has_spot") else "."))
    return " ".join(parts)


def auc(scores, labels) -> float:
    s, y = np.asarray(scores, float), np.asarray(labels, int)
    pos, neg = s[y == 1], s[y == 0]
    if not len(pos) or not len(neg):
        return float("nan")
    # Mann-Whitney: P(score_pos > score_neg) with ties at half
    gt = (pos[:, None] > neg[None, :]).mean(); eq = (pos[:, None] == neg[None, :]).mean()
    return float(gt + 0.5*eq)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--venue", default="binance")
    a = ap.parse_args()
    try:
        requests.get(EMB.replace("/v1/embeddings", "/v1/models"), timeout=3).raise_for_status()
    except Exception as e:                                      # noqa: BLE001
        print(f"encoder not reachable at {EMB}: {e}\nstart it with ./run.sh start"); return 1
    from clm import Choice, CLMClient, Engine, Noul, Score      # noqa: E402
    # Engine.answer wants wire-format dicts; the typed Noul/Choice/Score objects
    # go through CLMClient.system_one (clm-serve on :8700). rank() is in-process.
    eng = Engine(emb_url=EMB)
    cli = CLMClient()

    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row
    rows = c.execute(
        "select coin, symbol, ts, date, r5, r1, qv, features, max_gain, min_draw, worst_pre, "
        "pct_live from spikes where venue=? and final=1 and max_gain is not null and features "
        "is not null order by ts desc limit ?", (a.venue, a.n)).fetchall()
    print(f"{len(rows)} finished {a.venue} spikes, newest first\n")
    questions = {
        "runs": Noul(instructions="Will this coin gain at least 10% from the next candle within "
                                  "24 hours, before first dropping 5%?"),
        "action": Choice(instructions="What should a trader do at the next candle?",
                         criteria={"enter": "Buy at the next candle, targeting a 10% move with a stop",
                                   "skip": "Do nothing; the spike will fade",
                                   "wait": "Watch for fifteen minutes before deciding"}),
        "conviction": Score(instructions="How strong is this setup for a long?",
                            criteria=["Weak", "Moderate", "Strong"]),
    }
    cands = ["Buy now at the next candle.", "Skip this spike entirely.",
             "Wait fifteen minutes, then decide."]
    P, Y, acts, lines = [], [], [], []
    for r in rows:
        f = json.loads(r["features"])
        st = state_text(r, f)
        ans = cli.system_one(st, questions)
        p = ans.answers["runs"].noul
        choice = ans.answers["action"].choice
        conv = ans.answers["conviction"].score
        top = eng.rank(st, cands)[0]["candidate"]
        win = int(r["max_gain"] >= 0.10 and (r["worst_pre"] is None or r["worst_pre"] > -0.05))
        P.append(p if p is not None else float("nan")); Y.append(win); acts.append((choice, win))
        lines.append(f"  {r['coin']:<8}{r['date'][5:]} {'WIN ' if win else 'lose'}  peak {r['max_gain']*100:+5.1f}%  "
                     f"draw {r['min_draw']*100:5.1f}%  | CLM P(runs)={p:.2f} action={choice} conviction={conv:.2f}  rank#1=\"{top}\""
                     if p is not None else f"  {r['coin']:<8} (no answer) {ans}")
    print("\n".join(lines[:25]) + ("\n  ..." if len(lines) > 25 else ""))
    P, Y = np.array(P, float), np.array(Y)
    ok = ~np.isnan(P)
    print(f"\n=== zero-shot read over {ok.sum()} spikes (base rate {Y.mean()*100:.0f}% win) ===")
    print(f"  AUC of P(runs) vs real outcome: {auc(P[ok], Y[ok]):.3f}   (0.50 = coin flip; in-house scorer ~0.65)")
    if Y.sum() and (1 - Y).sum():
        print(f"  mean P(runs): winners {P[ok & (Y==1)].mean():.3f}  losers {P[ok & (Y==0)].mean():.3f}")
    for lab in (1, 0):
        sub = [c_ for c_, w in acts if w == lab]
        if sub:
            print(f"  chose 'enter' on {'winners' if lab else 'losers '}: {sum(x=='enter' for x in sub)}/{len(sub)}")
    print("\n  First state, as CLM saw it:\n  " + state_text(rows[0], json.loads(rows[0]["features"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
