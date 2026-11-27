#!/usr/bin/env python3
"""
Which volume spikes go on to clear +5%, and which can be thrown away first.

    python experiments.py --src year_spikes --thr 0.05

The pages so far describe what happened after a spike. This asks a narrower
question: the target is "peak after >= +5%", and roughly three spikes in five
miss it. Cutting those is worth more than ranking the survivors, so every slice
below is scored on how much of the dud population it removes and how much of the
+5% population it keeps.

Two rules the whole file obeys.

FIRST, a slice is only a FILTER if it is knowable at the moment of entry. Day of
week, hour, the two spike readings, the spike bar's own shape, the dollar volume
and how many spikes that token has already printed today all qualify. The day's
total spike count does NOT -- at 03:00 you cannot know what 21:00 will bring --
so it is recomputed as "how many have fired SO FAR today", which you can know.
Everything measured after entry (worst before peak, at +24h) is reported as
description and never as a filter.

SECOND, a slice that only works once is noise. Twenty-odd slices tested against
one sample will throw up apparent winners by chance alone, so the year is split
in half and every slice is scored separately in each. Only agreement across both
halves is treated as a finding.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vss.config import OUT_DIR                                 # noqa: E402

SESSIONS = [(0, 8, "Asia", "00:00–07:59 UTC · Tokyo, Hong Kong, Singapore"),
            (8, 16, "Europe", "08:00–15:59 UTC · London, Frankfurt"),
            (16, 24, "Americas", "16:00–23:59 UTC · New York")]
DOW = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def wilson(k: int, n: int, z: float = 1.96):
    """95% interval for a proportion, Wilson rather than normal.

    With n as low as thirty in some buckets the textbook +-1.96*sqrt(p(1-p)/n)
    runs off the end of [0,1] and understates the uncertainty exactly where it
    matters most. Wilson stays inside the interval and stays honest on small n.
    """
    if n == 0:
        return (0.0, 0.0)
    p = k/n
    d = 1 + z*z/n
    c = (p + z*z/(2*n))/d
    h = z*math.sqrt(p*(1-p)/n + z*z/(4*n*n))/d
    return (max(0.0, c-h), min(1.0, c+h))


def ztest(k1, n1, k2, n2):
    """Two-proportion z, this bucket against everything outside it."""
    if min(n1, n2) == 0:
        return 0.0, 1.0
    p = (k1+k2)/(n1+n2)
    se = math.sqrt(p*(1-p)*(1/n1 + 1/n2))
    if se == 0:
        return 0.0, 1.0
    z = (k1/n1 - k2/n2)/se
    return z, math.erfc(abs(z)/math.sqrt(2))


def bh(pvals, q=0.10):
    """Benjamini-Hochberg. Twenty-five slices at p<0.05 buys one false winner
    per page on average; controlling the false-discovery rate names which of the
    significant ones survive being counted together."""
    order = sorted(range(len(pvals)), key=lambda i: pvals[i])
    m, keep, thresh = len(pvals), [False]*len(pvals), 0
    for rank, i in enumerate(order, 1):
        if pvals[i] <= q*rank/m:
            thresh = rank
    for rank, i in enumerate(order, 1):
        if rank <= thresh:
            keep[i] = True
    return keep


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="year_spikes")
    ap.add_argument("--thr", type=float, default=0.05)
    ap.add_argument("--out", default="experiments")
    a = ap.parse_args()

    d = pd.read_csv(OUT_DIR / f"{a.src}.csv")
    d = d[d.max_gain.notna()].copy()
    t = pd.to_datetime(d.ts, unit="ms", utc=True)
    d["hour"] = t.dt.hour
    d["dow"] = t.dt.dayofweek
    d["date"] = t.dt.strftime("%Y-%m-%d")
    d["month"] = t.dt.strftime("%Y-%m")
    d["week"] = t.dt.strftime("%G-W%V")
    d["hit"] = (d.max_gain >= a.thr).astype(int)
    # The ordered version, and the only one a position can actually collect:
    # reached +5% WITHOUT first falling 5%. worst_pre is the lowest low before
    # the peak, and the peak is at or above the +5% level whenever hit is 1, so
    # "the trough before the peak never broke -5%" is exactly "+5% came first".
    d["first"] = ((d.max_gain >= a.thr) & (d.worst_pre > -a.thr)).astype(int)

    # Breadth WITHOUT look-ahead: the count of qualifying spikes that had
    # already fired that day BEFORE this one. Summing the whole day would be the
    # same mistake that once inflated a day-volume feature -- it reads the
    # future off the clock.
    d = d.sort_values("ts").reset_index(drop=True)
    d["sofar"] = d.groupby("date").cumcount()

    half = d.ts.quantile(0.5)
    d["half"] = np.where(d.ts <= half, "H1", "H2")
    cut = datetime.fromtimestamp(half/1000, timezone.utc).strftime("%b %-d, %Y")

    # The control. A filter that raises the chance of touching +5% by also
    # raising the chance of touching -5% has selected VOLATILITY, not direction,
    # and is worth nothing to anyone who has to pick a side. Every slice is
    # therefore scored on the down-side touch as well, and on the gap between
    # them.
    thr_ = a.thr
    base = float(d.hit.mean())
    base_dn = float((d.min_draw <= -thr_).mean())
    base_first = float(d["first"].mean())
    N = len(d)

    def score(mask, label, note=""):
        g = d[mask]
        n, k = len(g), int(g.hit.sum())
        if n == 0:
            return None
        lo, hi = wilson(k, n)
        o = d[~mask]
        z, p = ztest(k, n, int(o.hit.sum()), len(o))
        fz, fp = ztest(int(g["first"].sum()), n,
                       int(o["first"].sum()), len(o))
        h, hf = {}, {}
        for hh in ("H1", "H2"):
            gg = g[g.half == hh]
            h[hh] = (len(gg), float(gg.hit.mean()) if len(gg) else float("nan"))
            hf[hh] = float(gg["first"].mean()) if len(gg) else float("nan")
        return {"_m": mask, "label": label, "note": note, "n": n, "k": k, "rate": k/n,
                "lift": (k/n)/base, "lo": lo, "hi": hi, "z": z, "p": p,
                "share": n/N,
                "down": float((g.min_draw <= -thr_).mean()),
                "first": float(g["first"].mean()),
                "flift": float(g["first"].mean())/base_first,
                "edge": k/n - float((g.min_draw <= -thr_).mean()),
                "med_peak": float(g.max_gain.median()),
                "med_end": float(g.end_ret.median()),
                "big": float((g.max_gain >= 0.30).mean()),
                "fp": fp, "fz": fz, "flo": wilson(int(g["first"].sum()), n)[0],
                "fhi": wilson(int(g["first"].sum()), n)[1],
                "h1f": hf["H1"], "h2f": hf["H2"],
                "h1n": h["H1"][0], "h1": h["H1"][1],
                "h2n": h["H2"][0], "h2": h["H2"][1]}

    groups = []

    # --- time ---------------------------------------------------------------
    rows = [score(d.dow == i, DOW[i]) for i in range(7)]
    groups.append({"key": "dow", "title": "Day of week",
                   "lead": "UTC calendar day the spike printed on.",
                   "rows": rows})

    rows = [score((d.hour >= lo) & (d.hour < hi), nm, sub)
            for lo, hi, nm, sub in SESSIONS]
    groups.append({"key": "session", "title": "Trading session",
                   "lead": "Three eight-hour UTC blocks, split at the handovers.",
                   "rows": rows})

    rows = [score((d.hour >= h) & (d.hour < h+2), f"{h:02d}:00–{h+1:02d}:59")
            for h in range(0, 24, 2)]
    groups.append({"key": "hour", "title": "Hour of day",
                   "lead": "The same clock at two-hour resolution, which is where "
                           "the session table's averages come apart.",
                   "rows": rows})

    rows = [score(d.month == m, pd.Timestamp(m+"-01").strftime("%B %Y"))
            for m in sorted(d.month.unique())]
    groups.append({"key": "month", "title": "Month",
                   "lead": "Not a filter — you cannot select the month you are "
                           "trading in. It is here to show how much of the "
                           "overall rate is regime rather than structure.",
                   "rows": rows, "desc": True})

    wk = sorted(d.week.unique())
    rows = [score(d.week == w, w) for w in wk]
    groups.append({"key": "week", "title": "Week by week",
                   "lead": f"All {len(wk)} weeks. Also not a filter — the point "
                           "is the spread: if the weekly rate swings this far, a "
                           "slice measured on a few weeks means nothing.",
                   "rows": rows, "desc": True, "compact": True})

    # --- the spike itself ---------------------------------------------------
    def buckets(col, edges, fmt, label):
        out = []
        for i, (a_, b_) in enumerate(zip(edges[:-1], edges[1:])):
            m = (d[col] >= a_) & (d[col] < b_) if b_ is not None else d[col] >= a_
            nm = (f"{fmt(a_)} – {fmt(b_)}" if b_ is not None else f"{fmt(a_)} +")
            out.append(score(m, nm))
        return out

    ix = lambda v: f"{v:,.0f}×"                                  # noqa: E731
    groups.append({"key": "r1", "title": "1m reading",
                   "lead": "volume ÷ its own 10-bar average — the stricter of the "
                           "two conditions, and the one the pages rank by.",
                   "rows": buckets("r1", [100, 150, 250, 500, 1000, None], ix, "1m")})
    groups.append({"key": "r5", "title": "5m reading",
                   "lead": "volume ÷ the previous bar. Noisier, because a quiet "
                           "previous minute inflates it without meaning anything.",
                   "rows": buckets("r5", [100, 200, 500, 2000, None], ix, "5m")})

    usd = lambda v: (f"${v/1e6:g}M" if v >= 1e6 else f"${v/1e3:g}K")  # noqa: E731
    groups.append({"key": "qv", "title": "Spike volume",
                   "lead": "Dollars traded in the spike minute itself.",
                   "rows": buckets("qv", [3e5, 5e5, 1e6, 3e6, None], usd, "vol")})

    pcf = lambda v: f"{v*100:+.0f}%"                             # noqa: E731
    groups.append({"key": "dir", "title": "Spike direction",
                   "lead": "The spike minute's close against its own open.",
                   "rows": buckets("spike_cl", [-10, -0.02, 0, 0.02, None], pcf, "dir")})
    groups.append({"key": "bar", "title": "Spike bar range",
                   "lead": "Its high against its own open — how far the minute "
                           "reached, regardless of where it settled.",
                   "rows": buckets("spike_hi", [0, 0.01, 0.03, 0.08, None], pcf, "bar")})

    rows = [score(d.n_spikes == 1, "1 spike"),
            score(d.n_spikes == 2, "2 spikes"),
            score(d.n_spikes >= 3, "3 or more")]
    groups.append({"key": "rep", "title": "Spikes that day, same token",
                   "lead": "How many qualifying spikes this token had already "
                           "printed. The measured one is always the last.",
                   "rows": rows})

    rows = [score(d.sofar == 0, "first of the day"),
            score((d.sofar >= 1) & (d.sofar <= 4), "2nd – 5th"),
            score((d.sofar >= 5) & (d.sofar <= 11), "6th – 12th"),
            score(d.sofar >= 12, "13th or later")]
    groups.append({"key": "breadth", "title": "Spikes already fired today",
                   "lead": "Market-wide, counted across every token, and counted "
                           "only up to this spike — never the whole day, which "
                           "would be reading the clock forward.",
                   "rows": rows})

    # --- multiplicity correction across the filterable slices ---------------
    filt = [g for g in groups if not g.get("desc")]
    flat = [r for g in filt for r in g["rows"] if r]
    keep = bh([r["p"] for r in flat], q=0.10)
    fkeep = bh([r["fp"] for r in flat], q=0.10)
    for r, k, fk in zip(flat, keep, fkeep):
        r["bh"] = bool(k)
        r["fbh"] = bool(fk)
        r["agree"] = (r["h1"] > base) == (r["h2"] > base)
        r["fagree"] = (r["h1f"] > base_first) == (r["h2f"] > base_first)
        r["verdict"] = ("keep" if (fk and r["fagree"] and r["flift"] > 1) else
                        "drop" if (fk and r["fagree"] and r["flift"] < 1) else
                        "none")

    # --- what survives both halves ------------------------------------------
    good = [r for r in flat if r["verdict"] == "keep"]
    bad = [r for r in flat if r["verdict"] == "drop"]

    # --- a combined cut, built on H1 only and then TESTED on H2 -------------
    # Choosing the cut on the whole year and reporting its whole-year rate is
    # circular; the number that means anything is the one from the half the cut
    # never saw.
    h1m = d.half == "H1"
    # The candidate rules are not hand-picked. Every bucket of every filterable
    # slice above becomes one rule -- "drop this bucket" -- and the search runs
    # on the FIRST half only. Picking rules after looking at the whole year and
    # then quoting the whole year's rate is circular; the number that means
    # anything is the second half's, which the search never saw.
    cand = {}
    for g in filt:
        for r in g["rows"]:
            if r:
                cand[f"{g['title']}: {r['label']}"] = ~r["_m"]

    def search(obj):
        """Greedy, five steps, on H1 alone.

        `obj` is what the search is allowed to want. Run it twice with two
        different answers to that question and the two runs disagree completely
        -- which is the point of running it twice.
        """
        steps, used = [], pd.Series(True, index=d.index)
        cur = obj(d[h1m])
        for _ in range(5):
            best = None
            for nm, m in cand.items():
                if nm in [s_["rule"] for s_ in steps]:
                    continue
                sel = used & m
                if int((sel & h1m).sum()) < 0.12*int(h1m.sum()):
                    continue                      # never cut below 12% retained
                r = obj(d[sel & h1m])
                if best is None or r > best[1]:
                    best = (nm, r, sel)
            if best is None or best[1] < cur + 0.005:   # must buy 0.5pp
                break
            nm, cur, used = best
            g2 = d[used & (d.half == "H2")]
            steps.append({"rule": nm, "h1_n": int((used & h1m).sum()),
                          "h1": cur,
                          "h1_rate": float(d[used & h1m].hit.mean()),
                          "h1_down": float((d[used & h1m].min_draw <= -thr_).mean()),
                          "h1_first": float(d[used & h1m]["first"].mean()),
                          "h2_first": float(g2["first"].mean()) if len(g2) else None,
                          "h2_n": len(g2),
                          "h2_rate": float(g2.hit.mean()) if len(g2) else None,
                          "h2_down": float((g2.min_draw <= -thr_).mean()) if len(g2) else None,
                          "kept": float(used.mean())})
        return steps, used

    def summarise(used, steps, name, blurb):
        fin, f2 = d[used], d[used & (d.half == "H2")]
        return {"name": name, "blurb": blurb, "steps": steps,
                "n": len(fin), "kept": len(fin)/N,
                "rate": float(fin.hit.mean()),
                "down": float((fin.min_draw <= -thr_).mean()),
                "first": float(fin["first"].mean()),
                "h2first": float(f2["first"].mean()) if len(f2) else None,
                "first_recall": float(fin["first"].sum()/d["first"].sum()),
                "h2lo": wilson(int(f2["first"].sum()), len(f2))[0] if len(f2) else 0,
                "h2hi": wilson(int(f2["first"].sum()), len(f2))[1] if len(f2) else 0,
                "h2p": ztest(int(f2["first"].sum()), len(f2),
                             int(d[(d.half == "H2") & ~used]["first"].sum()),
                             int(((d.half == "H2") & ~used).sum()))[1],
                "h2n": len(f2),
                "h2rate": float(f2.hit.mean()) if len(f2) else None,
                "h2down": float((f2.min_draw <= -thr_).mean()) if len(f2) else None,
                "recall": float(fin.hit.sum()/d.hit.sum()),
                "med_peak": float(fin.max_gain.median()),
                "med_end": float(fin.end_ret.median()),
                "big": float((fin.max_gain >= 0.30).mean()),
                "big_recall": float((fin.max_gain >= 0.30).sum()
                                    / max((d.max_gain >= 0.30).sum(), 1))}

    up_obj = lambda g: float(g.hit.mean())                          # noqa: E731
    ed_obj = lambda g: float(g.hit.mean()                            # noqa: E731
                             - (g.min_draw <= -thr_).mean())
    fs_obj = lambda g: float(g["first"].mean())                      # noqa: E731
    st_up, us_up = search(up_obj)
    st_ed, us_ed = search(ed_obj)
    st_fs, us_fs = search(fs_obj)
    combos = [
        summarise(us_up, st_up, "Chase the +5% rate",
                  "The search is told to maximise the share that touches +5% "
                  "and nothing else — which is the question as usually asked."),
        summarise(us_ed, st_ed, "Chase the gap",
                  "The same search, told instead to maximise the share touching "
                  "+5% MINUS the share touching −5%: it must find setups that "
                  "move up more than they move down, not simply move."),
        summarise(us_fs, st_fs, "Chase +5% before −5%",
                  "The strict version, and the only one a position collects: "
                  "the share that reached +5% without first giving up 5%."),
    ]
    used = us_ed

    for g in groups:
        for r in g["rows"]:
            if r:
                r.pop("_m", None)

    payload = {
        "generated": pd.Timestamp.now(tz="UTC").isoformat(),
        "src": a.src, "thr": a.thr, "n": N, "base": base,
        "from": d.date.min(), "to": d.date.max(),
        "days": int(d.date.nunique()), "tokens": int(d.symbol.nunique()),
        "cut": cut, "h1n": int((d.half == "H1").sum()),
        "h2n": int((d.half == "H2").sum()),
        "base_h1": float(d[d.half == "H1"].hit.mean()),
        "base_h2": float(d[d.half == "H2"].hit.mean()),
        "med_peak": float(d.max_gain.median()),
        "big": float((d.max_gain >= 0.30).mean()),
        "groups": groups,
        "good": sorted(good, key=lambda r: -r["flift"]),
        "bad": sorted(bad, key=lambda r: r["flift"]),
        "ranked": sorted(flat, key=lambda r: -r["first"]),
        "base_dn": base_dn, "base_first": base_first, "combos": combos,
    }
    (OUT_DIR / f"{a.out}.json").write_text(
        json.dumps(payload, default=lambda o: o.item()
                   if hasattr(o, "item") else str(o)))
    print(f"base +5% first: {base_first:.1%} | base -5% touch: {base_dn:.1%}")
    print(f"{N:,} spikes | base {base:.1%} clear +{a.thr:.0%} | "
          f"half split at {cut}")
    print(f"survived BH + both halves on +5%-FIRST: {len(good)} keep, {len(bad)} drop")
    for r in good:
        print(f"   KEEP {r['label']:<24} {r['first']:.1%} (x{r['flift']:.2f}) "
              f"n={r['n']:<5} -5% {r['down']:.1%}")
    for r in bad:
        print(f"   DROP {r['label']:<24} {r['first']:.1%} (x{r['flift']:.2f}) n={r['n']}")
    for c in combos:
        print(f"\n-- {c['name']}")
        for s_ in c["steps"]:
            print(f"   drop {s_['rule']:<34} H1 {s_['h1_rate']:.1%}/{s_['h1_down']:.1%}"
                  f"  H2 {s_['h2_rate']:.1%}/{s_['h2_down']:.1%}"
                  f"  first {s_['h2_first']:.1%}  keeps {s_['kept']:.0%}")
        print(f"   => keeps {c['kept']:.0%}  +5% {c['rate']:.1%}  -5% {c['down']:.1%}"
              f"  | H2 only  +5% {c['h2rate']:.1%}  -5% {c['h2down']:.1%}"
              f"  gap {c['h2rate']-c['h2down']:+.1%}"
              f"  | +5% FIRST {c['h2first']:.1%} (base {base_first:.1%})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
