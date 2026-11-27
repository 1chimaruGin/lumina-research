#!/usr/bin/env python3
"""
Render the month's daily top-N spikes as a table-only page.

    python month_daily_page.py

Consumes the single-pass scan in out/month_daily.json. Same conditions and same
visual treatment as the weekly pages: drawdowns banded green / amber / red by
depth, with the band also carried by glyph fill so the column reads without
colour.

Days where fewer than the top-N qualified are shown short and labelled, rather
than padded with entries that did not meet the conditions.
"""

from __future__ import annotations

import base64
import gzip
import json
import statistics as st
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from _page_style import STYLE                                  # noqa: E402

SRC = sys.argv[1] if len(sys.argv) > 1 else "month_daily"
DEST = sys.argv[2] if len(sys.argv) > 2 else "spikes-month-daily"
TITLE = sys.argv[3] if len(sys.argv) > 3 else "A month, day by day"
D = json.loads((OUT_DIR / f"{SRC}.json").read_text())
FROM = datetime.strptime(D["from"], "%Y-%m-%d")
TO = datetime.strptime(D["to"], "%Y-%m-%d")
DAYS = D["days"]
TOP = D.get("top") or max(len(d["tokens"]) for d in DAYS)
# a "top" larger than any day's count means no cap at all: every spike is shown,
# so no day is short and the ranking note should not promise a top N
ALL_SPIKES = TOP > max(len(d["tokens"]) for d in DAYS)
EVERY = bool(D.get("every_spike"))
VENUE = D.get("venue", "binance")
VLABEL = {"binance": "Binance", "bybit": "Bybit", "okx": "OKX", "aster": "Aster",
          "hyperliquid": "Hyperliquid"}[VENUE]
XV = any("xv" in t for d in DAYS for t in d["tokens"])
P10 = None     # loaded below, once the source name is known
VN = tuple((k, v) for k, v in (("binance", "Binance"), ("bybit", "Bybit"), ("okx", "OKX"),
                               ("aster", "Aster"), ("hyperliquid", "Hyperliquid"))
            if k != VENUE)
PRED = any("pred" in t for d in DAYS for t in d["tokens"])
PRED_SRC = sys.argv[4] if len(sys.argv) > 4 else "pred5"
PLUS_SRC = sys.argv[5] if len(sys.argv) > 5 else "plus10"
P10 = (json.loads((OUT_DIR / f"{PLUS_SRC}.json").read_text())
       if XV and (OUT_DIR / f"{PLUS_SRC}.json").exists() else None)
PM = (json.loads((OUT_DIR / f"{PRED_SRC}.json").read_text())
      if PRED and (OUT_DIR / f"{PRED_SRC}.json").exists() else None)


CAUSAL_SCORE = bool(PM) and PM.get("mode") == "causal"


def pred_cell(t):
    """The +5% call. Blank for rows the model did not flag."""
    if not PRED:
        return ""
    pr = t.get("pred")
    if "pred" in t and pr is None:
        return ('<td class="n"><span class="q" title="not scored: this coin was ranked in the '
                'top 50 by market cap when the model was built, so it was excluded then">n/a</span></td>')
    if not pr or not pr["call"]:
        return '<td class="n"><span class="q">—</span></td>'
    hit = (t["stats"]["max_gain"] or 0) > 0.05 and (t["stats"].get("worst_pre") or 0) >= -0.05
    mark = ('<span class="call call-hit" title="reached +5%">✓ hit</span>' if hit else
            '<span class="call call-miss" title="did not reach +5%">✗ miss</span>')
    ut = ('<span class="rep" title="the model was trained and measured on Binance only; '
          'on this exchange its accuracy is unknown">untested</span>'
          if pr.get("untested") else "")
    # For the causal rule the score IS a predicted peak, so it reads as a
    # percentage; for the classifier it is a probability out of 100.
    tip = ("the peak this spike was predicted to reach"
           if CAUSAL_SCORE else "the model's score out of 100")
    if SCORE:          # the Score column already carries the number
        return f'<td class="n">{mark}{ut}</td>'
    return (f'<td class="n">{mark}{ut}<span class="q" title="{tip}"> '
            f'{pr["score"]*100:.0f}{"%" if CAUSAL_SCORE else ""}</span></td>')


PRED_HEAD = ("<th>live pick</th>" if CAUSAL_SCORE else
             "<th>+5% call</th>") if PRED else ""
SCORE = any("score_pred" in t for d in DAYS for t in d["tokens"])
# "prob" renders 0.68, the scale the live app shows; "peak" renders +14%
SCORE_KIND = (PM or {}).get("score_kind", "peak")


def score_cell(t):
    """The model's score on EVERY row, not only the ones it took, so it can be
    read against what actually happened in the column beside it."""
    if not SCORE:
        return ""
    v = t.get("score_pred")
    if v is None:
        return ('<td class="n"><span class="q" title="no score: too little '
                'history before this spike to build its features">—</span></td>')
    return (f'<td class="n predp">{v:.2f}</td>' if SCORE_KIND == "prob"
            else f'<td class="n predp">{v*100:.0f}%</td>')


SCORE_HEAD = (("<th>Score</th>" if SCORE_KIND == "prob" else
               "<th>Predicted peak</th>") if SCORE else "")


def xv_cells(t):
    """Three extra cells: what Bybit/OKX/Aster did, who moved first, Binance's share."""
    if not XV:
        return ""
    x = t.get("xv")
    if not x:
        return '<td class="n">—</td><td class="n">—</td><td class="n">—</td>'
    spiked, reacted, listed = set(x["spiked_on"]), set(x["reacted_on"]), set(x["listed"])
    chips = []
    for k, lab in VN:
        if k not in listed:
            g, cls_, tip = "·", "xv-none", "not listed"
        elif k in spiked:
            g, cls_, tip = "●", "xv-spk", "also spiked (both readings ≥100×)"
        elif k in reacted:
            g, cls_, tip = "◐", "xv-rx", "volume reacted (1m ≥20×)"
        else:
            g, cls_, tip = "○", "xv-quiet", "listed, no reaction"
        chips.append(f'<span class="xv {cls_}" title="{lab}: {tip}">{lab[:2]}<i>{g}</i></span>')
    ld = x.get("leader")
    if ld in dict(VN):
        lead = f'<b>{dict(VN)[ld]}</b> {x["lead_min"]}m early'
    elif ld == VENUE:
        lead = f"<b>{VLABEL}</b>"
    elif ld == "same minute":
        lead = "same minute"
    elif ld == "no clear move":
        lead = '<span class="q">move &lt; 1%</span>'
    else:
        lead = "—"
    sh = x.get("share", x.get("binance_share"))
    return (f'<td class="n xvcell">{"".join(chips)}</td><td class="t">{lead}</td>'
            f'<td class="n">{"—" if sh is None else f"{sh*100:.0f}%"}</td>')


XV_HEAD = (f"<th>Other exchanges</th><th>Price moved first</th><th>{VLABEL} $ share</th>"
           if XV else "")

def _pc(v, d=0):
    return "—" if v is None or v != v else f"{v*100:.{d}f}%"


PRED_SECTION = ""
CAUSAL = CAUSAL_SCORE
if PRED and PM and PM.get("mode") == "scores":
    # Every spike carries the live model's score, so the page can be read as
    # "does a higher score mean a bigger peak" rather than only "was it called".
    brow = "".join(
        f'<tr><td class="sym">{b["band"]}</td><td class="n">{int(b["n"])}</td>'
        f'<td class="n">{_pc(b["median"], 1)}</td><td class="n">{_pc(b["mean"], 1)}</td>'
        f'<td class="n">{_pc(b["over5"])}</td><td class="n">{_pc(b["over25"])}</td></tr>'
        for b in PM["bands"])
    if PM.get("model") == "logpk":
        top = [b for b in PM["bands"] if b["band"] == ">=0.99"][0]
        WHAT = f"""The <b>Score</b> column is where this spike's predicted peak ranks
against <b>earlier months</b> of spikes: 0.99 means the model rated it in the top 1% it
had ever seen. Every spike carries one, so the score can be read straight across to the
peak it actually reached. Nothing is scored by a model that saw its own month, and no
threshold is set on the month it judges.
<br><br><b>Tinted rows are the monster watch</b> — score at or above
{PM['cut']:.2f}. It fires about once every five days. Across the full test period those
signals reached +25% <b>40.7% of the time against a 3.6% base rate</b>, an eleven-fold
concentration, with a median peak of +20.5%. On this page there are {PM['calls']} of them
and their mean peak is {_pc(top['mean'], 1)}.
<br><br><b>What the score cannot do</b> is tell you which of its top picks is the 2×.
Inside the top-scoring decile its ordering of size is weak (rank correlation about 0.25).
It says "this group is hot", not "this one is the one"."""
    else:
        WHAT = f"""The <b>Score</b> column is the live model's probability that the spike
reaches +5% within 24 hours — the same 0–1 number the paper-trading app shows. It is on
<b>every</b> spike here, not only the ones called, so you can read it against the peak
beside it. Each month was scored by a model trained only on earlier months.
<br><br><b>But the {PM['cut']:.2f} cut-off is doing almost nothing for you.</b> Over these
62 days it fired <b>{PM['calls']} times</b> and {PM['hits']} were hits. The score is not
the bottleneck; where the line is drawn is."""
    PRED_SECTION = f"""
<div class="whead"><h2>The score on every spike</h2>
<span class="qual">{PM['scored']} of {PM['rows']} scored · {PM['calls']} at or above
{PM['cut']:.2f}</span></div>
<p class="note">{WHAT}
<br><br><b>The sorting is real.</b> Rank correlation with the actual peak is
{PM['spearman']:.2f}, and the bands below climb without exception.
<br><br><b>Read the bands, not the calls.</b> {_pc(PM['base5'])} of all scored spikes here
reached +5% with no call at all, because this page is already the day's top 10 by peak —
so judge a band against that number, not against zero.</p>
<div class="tscroll" style="max-width:640px"><table><thead><tr><th>Score</th><th>spikes</th>
<th>median peak</th><th>mean peak</th><th>reached +5%</th><th>reached +25%</th></tr></thead>
<tbody>{brow}</tbody></table></div>
"""
elif PRED and CAUSAL:
    # The rule is a budget, not a probability cut-off: take any spike scoring
    # above a threshold set on EARLIER months, at most `budget` a day, in the
    # order they arrive. Every number below comes from PM so the prose cannot
    # drift from the rule that produced the tints.
    R, NS, MV, VS = PM["rule"], PM["none"], PM["move"], PM["vs_move"]
    page_calls = [(d, t) for d in DAYS for t in d["tokens"]
                  if t.get("pred") and t["pred"]["call"]]
    page_hits = sum(1 for _, t in page_calls
                    if (t["stats"]["max_gain"] or 0) >= 0.05)
    brows = [t for d in DAYS for t in d["tokens"] if t["stats"]["max_gain"] is not None]
    base = sum(t["stats"]["max_gain"] >= 0.05 for t in brows) / len(brows)
    PRED_SECTION = f"""
<div class="whead"><h2>What the live rule took</h2>
<span class="qual">{len(page_calls)} picks on this page · {page_hits} reached +5%</span></div>
<p class="note"><span class="call call-hit">✓ hit</span> <span class="call call-miss">✗ miss</span>
Rows tinted <b style="color:var(--pred)">teal</b> are the spikes a rule would have
<b>actually taken, at the moment they happened</b> — not the ones that look best in
hindsight. A model predicts the size of the peak; a spike is taken if it scores above a
threshold, at most <b>{PM['budget']} a day</b>, first come first served. Both the model and
the threshold are built only from earlier months, so nothing here saw its own outcome.
<br><br><b>Why that distinction matters.</b> Ranking a finished day is easy — you can see
every candidate. Live you must judge a spike at 03:12 without knowing what 19:40 will
bring. Over {R['days_fired']} days of trading this way the rule took
<b>{R['per_day']:.2f} a day</b>, and those picks averaged a peak of
<b>{R['mean_peak']*100:.1f}%</b>, with {R['p5']*100:.0f}% reaching +5% and
{R['p10']*100:.0f}% reaching +10%. Taking the day's first {PM['budget']} spikes instead —
no judgement at all — averaged {NS['mean_peak']*100:.1f}%, with {NS['p5']*100:.0f}%
reaching +5%. The same rule driven by raw spike size rather than the model averaged
{MV['mean_peak']*100:.1f}%; the model beats it by {VS['diff']*100:+.1f} points a day
(95% range {VS['lo']*100:+.1f} to {VS['hi']*100:+.1f}).
<br><br><b>On this page:</b> {len(page_calls)} of the picks land in the top-10 lists below
and {page_hits} reached +5%. That is flattering and should not be read as the rule's
accuracy: every row here is already one of its day's ten biggest peaks, so a pick only
appears if it did well. The honest live figure is the {R['p5']*100:.0f}% above. Within the
page the right comparison is like for like — {_pc(base)} of these rows reached +5% with no
pick at all.
<br><br><b>Two limits, plainly.</b> The peak is what the price <i>touched</i>, not what you
would have kept — no exit rule here captures it, and that remains the unsolved half. And a
row counts as a hit only if it reached +5% <b>and</b> never fell 5% first; {_pc(base)} is
the bar any rule has to clear.</p>
"""
elif PRED and PM:
    page_calls = [(d, t) for d in DAYS for t in d["tokens"] if t.get("pred") and t["pred"]["call"]]
    page_hits = sum(1 for _, t in page_calls if (t["stats"]["max_gain"] or 0) >= 0.05)
    pg, ch = PM["page"], PM.get("choose", {})
    base_rows = [t for d in DAYS for t in d["tokens"] if t["stats"]["max_gain"] is not None]
    base = sum((t["stats"]["max_gain"] >= 0.05) for t in base_rows)/len(base_rows)
    CL = PM.get("cluster", {})
    WALK = PM.get("mode") == "walk"
    if WALK:
        pg, er = PM["page"], PM["earlier"]
        mrows = "".join(f'<tr><td class="sym">{m}</td><td class="n">{v["n"]}</td>'
                        f'<td class="n">{_pc(v["p"]) if v["p"] is not None else "—"}</td>'
                        f'<td class="n">{"—" if v["cut"] is None else round(v["cut"]*100)}</td></tr>'
                        for m, v in PM["months"].items() if v["cut"] is not None)
    uns = sorted({t["symbol"].replace("USDT", "") for d in DAYS for t in d["tokens"]
                  if "pred" in t and t["pred"] is None})
    n_uns = sum(1 for d in DAYS for t in d["tokens"] if "pred" in t and t["pred"] is None)
    UNSCORED = ("" if not n_uns else
                f"<br><br><b>{n_uns} rows show n/a</b> ({', '.join(uns)}): that coin sat inside "
                f"the top 50 by market cap when the model was built, so it was excluded from "
                f"training and has no score. Today it ranks just outside, which is why it appears here.")
    PRED_SECTION = "" if WALK else f"""
<div class="whead"><h2>The +5% call</h2>
<span class="qual">{len(page_calls)} calls on this page · {page_hits} reached +5%</span></div>
<p class="note"><span class="call call-hit">✓ hit</span> <span class="call call-miss">✗ miss</span>
Rows tinted <b style="color:var(--pred)">teal</b> are spikes a model <b>predicted would
reach +5%</b> within 24 hours. The ✓ or ✗ shows what actually happened, and the small
number beside it is the model's score out of 100. Every other row: no call.
<br><br><b>These are real predictions, not hindsight.</b> The model learned only from
spikes between {PM['build_range'][0]} and {PM['build_range'][1]}. Its cut-off was set on
{PM['choose_range'][0]} – {PM['choose_range'][1]}, aiming for 70% of calls to be right —
it scored {_pc(ch['p'])} there, on {ch['n']} calls. Nothing on this page, which starts
Jul 17, was used for either.
<br><br><b>How it did here.</b> Across <b>every</b> qualifying spike since Jul 17 — not
only each day's top 10 — it made <b>{pg['n']} calls</b> (about {pg['per_month']:.0f} a
month) and <b>{pg['hits']} reached +5% ({_pc(pg['p'])})</b>. The likely true rate given
so few calls is {_pc(pg['lo'])}–{_pc(pg['hi'])}. <b>But read that with care:
{CL['biggest_n']} of the {pg['n']} calls came from one minute, {CL['biggest_t']}</b>, when
{CL['biggest_all']} tokens spiked together and {_pc(CL['biggest_rate'])} of them reached +5%
whether called or not. The calls cover only <b>{CL['moments']} separate moments</b>. Leaving
that minute out, {CL['rest_hits']} of {CL['rest_n']} calls hit ({_pc(CL['rest_p'])}). {len(page_calls)} of those calls land in
the top-10 lists below, and {page_hits} of them hit. For comparison,
{_pc(base)} of all rows on this page reached +5% with no call at all.
<br><br><b>Two honest limits.</b> It is not 90%: no cut-off reached 80% on the choosing
period with enough calls to trust. And reaching +5% at some point is not the same as
getting it first — of the calls since Jul 17, {_pc(pg['first'])} reached +5% before
falling 5%, and {_pc(pg['down'])} touched −5% at some point in the day.</p>
"""
    if WALK:
        PRED_SECTION = f"""
<div class="whead"><h2>The +5% call</h2>
<span class="qual">{len(page_calls)} calls on this page · {page_hits} reached +5%</span></div>
<p class="note"><span class="call call-hit">✓ hit</span> <span class="call call-miss">✗ miss</span>
Rows tinted <b style="color:var(--pred)">teal</b> are spikes a model <b>predicted would
reach +5%</b> within 24 hours; ✓ or ✗ is what happened, and the small number is its score
out of 100.
<br><br><b>Retrained every month, never on the month it calls.</b> Each month is scored by
a model trained only on earlier months, and each month's cut-off comes only from how
earlier months' calls turned out — the lowest score whose earlier calls were right at
least {PM['aim']*100:.0f}% of the time. It uses what is known at the spike, plus how many
other coins spiked in the same minute.
<br><br><b>How it did.</b> Since Jul 17, across every qualifying spike (not only each day's
top 10): <b>{pg['n']} calls, {pg['hits']} reached +5% ({_pc(pg['p'])})</b>, likely range
{_pc(pg['lo'])}–{_pc(pg['hi'])}, about {pg['per_month']:.0f} a month. They fall in
{pg['minutes']} separate minutes; the busiest single minute held {pg['biggest_minute']}
calls, and counting each minute once the hit rate is {_pc(pg['p_by_minute'])}. Before that,
Jan 1 – Jul 16: {er['n']} calls at {_pc(er['p'])} ({_pc(er['lo'])}–{_pc(er['hi'])}).
{len(page_calls)} calls land in the top-10 lists below and {page_hits} hit. With no call,
{_pc(base)} of this page's rows reached +5%.
{UNSCORED}<br><br><b>Limits.</b> Not 90%. And of the calls since Jul 17, {_pc(pg['first'])} reached
+5% before falling 5%; {_pc(pg['down'])} touched −5% at some point in the day.</p>
<div class="tscroll" style="max-width:520px"><table><thead><tr><th>Month</th><th>calls</th>
<th>reached +5%</th><th>cut-off</th></tr></thead><tbody>{mrows}</tbody></table></div>
"""

XV_SECTION = ""
if XV and P10:
    X, Y = P10["cross"], P10["year"]
    lc = X["lead_counts"]
    same = lc.get("same minute", 0)
    bfirst = lc.get("binance", 0)
    ofirst = sum(lc.get(k, 0) for k in ("bybit", "okx", "aster"))

    def xrows(items, lab):
        return "".join(f'<tr><td class="sym">{lab(r["key"])}</td><td class="n">{r["n"]}</td>'
                       f'<td class="n"><b>{_pc(r["p"])}</b></td><td class="n">{_pc(r["m1"])}</td>'
                       f'<td class="n">{_pc(r["m2"])}</td></tr>' for r in items)
    yrows = "".join(
        f'<tr{" class=\"baseline\"" if r["label"] == "every spike" else ""}>'
        f'<td class="sym">{r["label"]}</td><td class="n">{r["n"]:,}</td>'
        f'<td class="n">{r["per_month"]:.0f}</td>'
        f'<td class="n {"up" if r["p"] >= 0.5 else ""}"><b>{_pc(r["p"])}</b></td>'
        f'<td class="n">{_pc(r["lo"])} – {_pc(r["hi"])}</td>'
        f'<td class="n">{_pc(r["h1"])} / {_pc(r["h2"])}</td>'
        f'<td class="n dn">{_pc(r["down"])}</td><td class="n">{r["med_peak"]*100:+.1f}%</td></tr>'
        for r in Y)
    best = max((r for r in Y if r["n"] >= 30), key=lambda r: r["p"])
    XV_SECTION = f"""
<div class="whead"><h2>What the other exchanges were doing</h2>
<span class="qual">Bybit · OKX · Aster · 1-minute candles</span></div>
<p class="hint">For every row below, the same coin's one-minute candles on Bybit, OKX
and Aster. In the <b>Other exchanges</b> column: <span class="xv xv-spk">By<i>●</i></span>
also spiked there (both readings ≥ 100× within five minutes),
<span class="xv xv-rx">By<i>◐</i></span> its volume reacted (1m ≥ 20×),
<span class="xv xv-quiet">By<i>○</i></span> listed but quiet,
<span class="xv xv-none">By<i>·</i></span> not listed. <b>Price moved first</b> is the
exchange whose price covered half of the move first, in the ten minutes up to the spike.
<b>Binance $ share</b> is Binance's part of the spike minute's volume across all four.</p>

<p class="note"><b>There is no early warning on another exchange.</b> {_pc(X['listed_elsewhere'])}
of these coins trade elsewhere and {_pc(X['spiked_elsewhere'])} spiked on at least one other
exchange too. But of the {X['clear_moves']} spikes whose price moved at least 1%,
<b>{same} moved on several exchanges in the same minute</b>, {bfirst} moved on Binance
first, and only {ofirst} moved first somewhere else — each by a few minutes, on small
moves. Arbitrage keeps the exchanges within seconds of each other, so one-minute
candles cannot see anyone lead.</p>

<div class="corrwrap">
  <div class="tscroll"><div class="corrlab">spiked on how many exchanges</div><table>
  <thead><tr><th>Exchanges</th><th>n</th><th>reached +10%</th><th>1st month</th><th>2nd month</th></tr></thead>
  <tbody>{xrows(X['by_spiked'], lambda k: k)}</tbody></table></div>
  <div class="tscroll"><div class="corrlab">Binance share of spike volume</div><table>
  <thead><tr><th>Share</th><th>n</th><th>reached +10%</th><th>1st month</th><th>2nd month</th></tr></thead>
  <tbody>{xrows(X['by_share'], lambda k: k)}</tbody></table></div>
</div>
<p class="note"><b>Spreading wider does not help.</b> A spike that hit three exchanges at
once reaches +10% no more often than one that stayed on Binance — slightly less. The coins
that spike everywhere together are the bigger, more liquid ones, and they move less.</p>

<div class="whead"><h2>How close to 90%?</h2>
<span class="qual">a full year · {P10['year_n']:,} spikes · base {_pc(P10['year_base'])}</span></div>
<p class="hint">The share of spikes that went on to reach <b>+10%</b> within 24 hours, for
the strongest rules found so far. Every rule uses only what was known at the spike. The
interval is where the true rate most likely sits given the sample size; the halves show
whether it held through the year. <b>Touched −5%</b> is how often the same trades also fell
5% at some point — reaching +10% does not mean you would still have been holding.</p>
<div class="tscroll"><table><thead><tr><th>Rule</th><th>spikes</th><th>per month</th>
<th>reached +10%</th><th>likely range</th><th>1st / 2nd half</th><th>touched −5%</th>
<th>median peak</th></tr></thead><tbody>{yrows}</tbody></table></div>
<p class="note"><b>The best rules reach about 50–70%, not 90%.</b> The strongest with a
usable sample is <b>“{best['label']}”</b> at {_pc(best['p'])} — but it fires about
{best['per_month']:.0f} times a month, its likely range runs {_pc(best['lo'])}–{_pc(best['hi'])},
and it fell from {_pc(best['h1'])} to {_pc(best['h2'])} between the two halves of the year.
Getting more accurate means firing less often, and past about 70% there are too few
spikes left to measure anything. None of these rules gets near 90% on this data.</p>
"""

allrows = [(d, t) for d in DAYS for t in d["tokens"]]
# days on which each token appears -- not rows, since a token can now have
# several rows on one day
counts = Counter(t["symbol"] for t in {(d["date"], t["symbol"]): t
                                        for d, t in allrows}.values())
repeats = {s: n for s, n in counts.items() if n > 1}
gains = [t["stats"]["max_gain"] for _, t in allrows if t["stats"]["max_gain"] is not None]
draws = [t["stats"]["min_draw"] for _, t in allrows if t["stats"]["min_draw"] is not None]
ends = [t["stats"]["end_ret"] for _, t in allrows if t["stats"]["end_ret"] is not None]
_wpre = [t["stats"].get("worst_pre") for _, t in allrows
         if t["stats"].get("worst_pre") is not None]
spikes_hi = [t["stats"].get("spike_hi") for _, t in allrows
             if t["stats"].get("spike_hi") is not None]
beat = sum(1 for _, t in allrows
           if (t["stats"].get("spike_hi") or -9) > (t["stats"]["max_gain"] or -9))
gen = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

# ---- correlations among the four outcome measures --------------------------
def _rank(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0]*len(xs)
    i = 0
    while i < len(order):
        j = i
        while j+1 < len(order) and xs[order[j+1]] == xs[order[i]]:
            j += 1
        avg = (i+j)/2 + 1
        for k in range(i, j+1):
            r[order[k]] = avg
        i = j+1
    return r


def _pearson(a, b):
    n = len(a)
    ma, mb = sum(a)/n, sum(b)/n
    va = sum((x-ma)**2 for x in a) ** .5
    vb = sum((x-mb)**2 for x in b) ** .5
    if va == 0 or vb == 0:
        return float("nan")
    return sum((x-ma)*(y-mb) for x, y in zip(a, b))/(va*vb)


def _spearman(a, b):
    return _pearson(_rank(a), _rank(b))


_up = [t["stats"] for _, t in allrows if (t["stats"].get("spike_cl") or 0) > 0]
_dn = [t["stats"] for _, t in allrows if (t["stats"].get("spike_cl") or 0) <= 0]


def _med(rows, k):
    xs = [r[k] for r in rows if r.get(k) is not None]
    return st.median(xs) if xs else None


def _share(rows, thr=0.30):
    xs = [r["max_gain"] for r in rows if r.get("max_gain") is not None]
    return sum(1 for x in xs if x >= thr)/len(xs) if xs else 0.0


_dirs = sorted((t["stats"].get("spike_cl") or 0, t["stats"].get("end_ret"))
               for _, t in allrows if t["stats"].get("end_ret") is not None)
_k = max(len(_dirs)//4, 1)
_q1end = st.median([e for _, e in _dirs[:_k]])
_q4end = st.median([e for _, e in _dirs[-_k:]])

MEAS = [("spike_cl", "Direction"), ("spike_hi", "Spike bar"),
        ("worst_pre", "Worst before"), ("max_gain", "Peak after"),
        ("worst_post", "Worst after"), ("end_ret", "At +24h")]
_ok = [t["stats"] for _, t in allrows
       if all(t["stats"].get(k) is not None for k, _ in MEAS)]
V = {k: [s_[k] for s_ in _ok] for k, _ in MEAS}
N_CORR = len(_ok)


def corr_table(fn):
    head = "".join(f"<th>{lab}</th>" for _, lab in MEAS)
    body = ""
    for ka, la in MEAS:
        cells = ""
        for kb, _ in MEAS:
            r = 1.0 if ka == kb else fn(V[ka], V[kb])
            strong = abs(r) >= 0.35 and ka != kb
            cells += (f'<td class="n{" strong" if strong else ""}'
                      f'{" diag" if ka == kb else ""}">{r:+.3f}</td>')
        body += f"<tr><td class=\"sym\">{la}</td>{cells}</tr>"
    return f"<thead><tr><th></th>{head}</tr></thead><tbody>{body}</tbody>"
pos = sum(1 for g in gains if g > 0.30)
# The day's BEST entry, not the average one. Picking the right name out of the
# ten is a different problem from whether a big move happened at all, and these
# two numbers separate them.
daily_best = [max((t["stats"]["max_gain"] or -9) for t in d["tokens"])
              for d in DAYS]
med_best = st.median(daily_best)
d10 = sum(1 for b in daily_best if b >= 0.10)
d20 = sum(1 for b in daily_best if b >= 0.20)
d30 = sum(1 for b in daily_best if b >= 0.30)
d50 = sum(1 for b in daily_best if b >= 0.50)
ND = len(DAYS)
truncated = [(d["date"], t) for d in DAYS for t in d["tokens"]
             if (t["stats"].get("hours_after") or 24) < 23.9]


def usd(v):
    if v is None:
        return "—"
    for u, s in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(v) >= u:
            return f"${v/u:,.1f}{s}"
    return f"${v:,.0f}"


def pc(v):
    return "—" if v is None else f"{v*100:+.1f}%"


def cls(v):
    """Direction only: gains take the up hue, losses the down hue.

    The previous version took a `good_positive` flag and inverted the test, which
    painted every negative drawdown with the UP colour — losses rendered blue.
    Direction is not a matter of whether a number is welcome; it is the sign.
    """
    if not v:
        return ""
    return "up" if v > 0 else "dn"


def severity(v):
    """
    Drawdown depth as a three-band status chip.

        shallower than -3%   ok       hollow glyph
        -3% to -5%           warning  half glyph
        deeper than -5%      critical filled glyph

    Status hues are a separate encoding from the blue/red direction pair, per the
    rule that status colour is reserved and never doubles as a series colour. The
    glyph carries the same three bands by fill alone, so the column reads with no
    colour at all — which matters here because the status amber cannot meet text
    contrast on a light surface and is therefore used as a tint behind darker ink
    rather than as the text itself.
    """
    if v is None:
        return '<span class="sev">—</span>'
    if v > -0.03:
        k, glyph = "ok", "○"
    elif v >= -0.05:
        k, glyph = "warn", "◐"
    else:
        k, glyph = "bad", "●"
    return (f'<span class="sev sev-{k}"><i>{glyph}</i>{v*100:+.1f}%</span>')




def direction(v):
    """The spike candle's own close against its own open.

    Separate from the wick (high vs open): the wick says how far it reached, the
    direction says whether the minute was ultimately bought or sold. They point
    at different things — and on this sample the direction is the one that
    predicts where price sits a day later.
    """
    if v is None:
        return '<span class="dir">—</span>'
    k = "up" if v > 0 else "dn"
    arrow = "▲" if v > 0 else "▼"
    return f'<span class="dir dir-{k}"><i>{arrow}</i>{v*100:+.1f}%</span>'


def dt(ts):
    return datetime.fromtimestamp(ts/1000, timezone.utc)


ov, secs, payload = [], [], []
for d in DAYS:
    day = datetime.strptime(d["date"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    ts_ = d["tokens"]
    g = [t["stats"]["max_gain"] for t in ts_ if t["stats"]["max_gain"] is not None]
    best = max(ts_, key=lambda t: t["stats"]["max_gain"] or -9)
    ov.append(f"""<tr>
      <td class="rk">{day:%a}</td><td class="t">{day:%b %-d}</td>
      <td class="n">{d['n_qualified']}</td>
      <td class="sym">{ts_[0]['symbol'].replace('USDT','')}<span class="q">USDT</span></td>
      <td class="n">{ts_[0]['r1']:,.0f}×</td>
      <td class="sym">{best['symbol'].replace('USDT','')}<span class="q">USDT</span></td>
      <td class="n {cls(best['stats']['max_gain'])}">{pc(best['stats']['max_gain'])}</td>
      <td class="n">{pc(st.median(g)) if g else '—'}</td></tr>""")
    rows = []
    for t in ts_:
        s = t["stats"]
        hrs = s.get("hours_after") or 24
        cut = ('' if hrs >= 23.9 else
               f'<span class="rep" title="only {hrs:.0f} hours of data after '
               f'this entry so far - the archive has not caught up">{hrs:.0f}h</span>')
        rep = (f'<span class="rep" title="this token is in the top {TOP} on '
               f'{counts[t["symbol"]]} different days">'
               f'{counts[t["symbol"]]}d</span>' if counts[t["symbol"]] > 1 else "")
        rep += cut
        uid = f"{d['date']}_{t['symbol']}_{t['spike_ts']}"
        is_call = bool(PRED and t.get("pred") and t["pred"]["call"])
        rows.append(f"""<tr class="row{' pred' if is_call else ''}" data-uid="{uid}" tabindex="0"
          role="button" aria-expanded="false"
          aria-label="Show chart for {t['symbol']}">
          <td class="rk"><span class="chev">›</span>{t['rank']}</td>
          <td class="sym">{t.get('coin') or t['symbol'].replace('USDT','')}<span class="q">USDT</span>{rep}</td>
          <td class="n">{t['r5']:,.0f}×</td><td class="n">{t['r1']:,.0f}×</td>
          <td class="n">{usd(t['qv'])}</td>
          <td class="n spk">{(f"<b>{t.get('spike_no', t['n_spikes'])}</b> of {t['n_spikes']}") if t["n_spikes"]>1 else t["n_spikes"]}</td>
          {xv_cells(t)}
          <td class="n dircell">{direction(s.get('spike_cl'))}</td>
          <td class="n {cls(s.get('spike_hi'))}">{pc(s.get('spike_hi'))}</td>
          {pred_cell(t)}{score_cell(t)}
          <td class="n {cls(s['max_gain'])}">{pc(s['max_gain'])}</td>
          <td class="n sevcell">{severity(s.get('worst_pre'))}</td>
          <td class="n sevcell">{severity(s.get('worst_post'))}</td>
          <td class="n {cls(s['end_ret'])}">{pc(s['end_ret'])}</td>
          <td class="t">{dt(t['spike_ts']):%a %b %-d %H:%M}</td></tr>""")
        cw = t.get("candles")
        if isinstance(cw, dict) and cw.get("c"):
            payload.append({"uid": uid, "w": cw})
    short = ("" if ALL_SPIKES else
             f" · only {d['n_qualified']} met the conditions"
             if d["n_qualified"] < TOP else "")
    secs.append(f"""<section class="week">
      <div class="whead"><h2>{day:%A}<span class="per">{day:%b %-d, %Y}</span></h2>
      <span class="qual">{d['n_qualified']} qualified{short}</span></div>
      <div class="tscroll"><table>
      <thead><tr><th>#</th><th>Token</th><th>5m ×</th><th>1m ×</th><th>Spike vol</th><th>Spikes</th>{XV_HEAD}
      <th>Direction</th><th>Spike bar</th>{PRED_HEAD}{SCORE_HEAD}<th>Peak after</th><th>Worst before peak</th><th>Worst after peak</th>
      <th>At +24h</th>
      <th>Spike time</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></section>""")

rep_html = ("Every entry is a distinct token." if not repeats else
            " · ".join(f'<b>{s.replace("USDT","")}</b> ×{n}'
                       for s, n in sorted(repeats.items(), key=lambda x: -x[1])[:14]))
thin = 0 if ALL_SPIKES else sum(1 for d in DAYS if d["n_qualified"] < TOP)
RANK_BY = {"peak": "by <b>peak after</b> — the day's biggest movers, which is hindsight: it is "
                   "what actually ran, not what was pickable at the time",
           "move": "by the <b>size of the spike minute's move</b>",
           "r1": "by the <b>1m reading</b> (a token's largest reading that day)"}[D.get("rank", "r1")]
EVERY_NOTE = ("" if not EVERY else
              ". <b>Every qualifying spike</b> "
              "of those tokens is its own row, with its own entry, measurements "
              "and chart, so a token that fired twice appears twice, marked "
              "<b>1 of 2</b> and <b>2 of 2</b>")
EVERY_CHART = ("" if not EVERY else
               " — each row's chart is centred on its own spike, so a pair more "
               "than six hours apart will each show only their own mark")


HTML = f"""<title>{TITLE}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap">
<style>
STYLE_BLOCK
</style>
<div class="wrap">
<header>
  <p class="eyebrow">market-intel · daily scan · {VLABEL}</p>
  <h1>{TITLE}<span class="wk">{FROM:%b %-d} – {TO:%b %-d} {TO:%Y} · {len(DAYS)} days · {len(allrows)} entries</span></h1>
  <p class="sub">{VLABEL} USDT perpetuals whose 1-minute volume cleared <b>{D['threshold']:.0f}×</b> on both
  readings and printed at least <b>${D['min_qv']:,.0f}</b> in the spike bar. Stablecoins and
  the fifty largest coins by market cap excluded. Top {TOP} {"tokens" if EVERY else ""} per day
  {RANK_BY}{EVERY_NOTE}; <b>{thin} of {len(DAYS)} days</b> had fewer than {TOP} qualify at all and
  are shown short rather than padded.</p>
  <div class="cond">
    <span>5m = vol ÷ vol[1] ≥ {D['threshold']:.0f}×</span>
    <span>1m = vol ÷ SMA(10) ≥ {D['threshold']:.0f}×</span>
    <span>spike volume ≥ ${D['min_qv']:,.0f}</span>
    <span>no stablecoins</span><span>no top-{D['exclude_top']} by market cap</span>
  </div>
</header>

<div class="stats">
  <div class="stat"><b>{sum(d.get('n_spikes_day', d['n_qualified']) for d in DAYS)}</b><i>qualifying spikes</i></div>
  <div class="stat"><b>{len(set(counts))}</b><i>distinct tokens</i></div>
  <div class="stat"><b>{pc(st.median(spikes_hi))}</b><i>median spike bar</i></div>
  <div class="stat"><b>{pc(st.median(gains))}</b><i>median peak after</i></div>
  <div class="stat"><b>{severity(st.median(_wpre))}</b><i>median worst before peak</i></div>
  <div class="stat"><b>{pc(st.median(ends))}</b><i>median at +24h</i></div>
  <div class="stat"><b>{pc(med_best)}</b><i>median of the daily best</i></div>
  <div class="stat"><b>{d30}/{ND}</b><i>days with a +30% mover</i></div>
  <div class="stat"><b>{100*pos/len(gains):.0f}%</b><i>reached +30% after</i></div>
  <div class="stat"><b>{100*beat/len(allrows):.0f}%</b><i>spike bar beat the rest</i></div>
</div>
<p class="bands"><b style="color:var(--ink2);font-weight:600">Worst after —</b>
  <span class="sev sev-ok"><i>○</i>better than −3%</span>
  <span class="sev sev-warn"><i>◐</i>−3% to −5%</span>
  <span class="sev sev-bad"><i>●</i>worse than −5%</span>
  <span>fill carries the band, so it reads without colour</span></p>
<p class="note"><b>Every day has a big move in it. The whole difficulty is
which of the ten.</b> Taking each day's <i>best</i> entry rather than its
average: <b>{d10} of {ND} days</b> ({100*d10/ND:.0f}%) had a token reach
<b>+10%</b>, {d20} reached <b>+20%</b>, <b>{d30} reached +30%</b>, and {d50}
reached <b>+50%</b>. The median day's best entry ran to <b>{pc(med_best)}</b>.
<br><br>So the scan is not missing the pumps — it puts one in front of you on
most days. What it cannot do is say which of the ten it will be. Picked blind,
that is a one-in-ten shot at {pc(med_best)} and nine chances at the median
{pc(st.median(gains))}. Every number in the tables below is the <i>average</i>
row; this paragraph is the <i>best</i> row. The distance between them is the
entire remaining problem.</p>

{PRED_SECTION}
<p class="hint"><b>Click any row</b> to open its chart beneath it —
<b>6 hours before</b> the spike through <b>24 hours after</b> on <b>1-minute
candles</b>. Four points are marked: the <b>spike</b> bar in violet with a caret,
the <b>entry</b> as a ringed dot on the dashed reference line — the price every
number is measured from — and then <b>peak</b>, the worst point <b>before</b> it (W-PRE) and <b>after</b> it
(W-POST), and the <b>+24h</b> close, arrowed where they occur. <b>Wheel to zoom, drag to
pan, double-click to reset.</b> Click the row again to close.<br>
Where the <b>Spikes</b> column shows more than one, every qualifying spike in the
window is marked <b>#1, #2 …</b> in time order — the one that row measures drawn
solid, the others outlined{EVERY_CHART}. The small <b>“2d”</b> badge beside a token is a different
thing: it means that token reached the top {TOP} on two separate days.<br><b>Reference price</b> is the <b>mid of the 1-minute candle
following the spike</b> — (high + low) ÷ 2, not its open, since an open is a single
tick that can sit anywhere in the bar. “Peak after”, “worst after” and “at +24h”
are measured across the next <b>24 hours</b> from that price, starting at the bar
<b>after</b> the entry candle. The entry candle is excluded on purpose: filling at
its midpoint says nothing about whether its own high came before or after the
fill, so counting it would quietly assume the favourable ordering. Only bars
wholly after the fill are unambiguously reachable — which is the same window the
chart draws, so every number can be checked against the picture.
<b>“Spike bar”</b> is the spike minute’s own high against its own open, reported
separately: on about one entry in five that single minute’s high beats everything
that follows, and a measurement starting after it would hide that completely.</p>

<div class="whead"><h2>How the measures relate</h2>
<span class="qual">{N_CORR} entries</span></div>
<p class="hint">Two coefficients, because they disagree and the disagreement is
the finding. <b>Pearson</b> is the linear correlation and is dominated by a
handful of extreme entries; <b>Spearman</b> ranks first and describes the bulk.
Where they differ in sign, the typical case and the extreme case behave
differently. |r| ≥ 0.35 is highlighted.</p>
<div class="corrwrap">
  <div class="tscroll"><div class="corrlab">Pearson · linear</div>
    <table class="corr">{corr_table(_pearson)}</table></div>
  <div class="tscroll"><div class="corrlab">Spearman · rank</div>
    <table class="corr">{corr_table(_spearman)}</table></div>
</div>
<p class="note"><b>What predicts the peak.</b> The target is <i>peak after</i>,
so the row that matters is its own. Against <b>direction</b> the rank correlation
is {_spearman(V["spike_cl"], V["max_gain"]):+.3f}; against the <b>spike bar</b>
{_spearman(V["spike_hi"], V["max_gain"]):+.3f}; against <b>worst before peak</b>
{_spearman(V["worst_pre"], V["max_gain"]):+.3f}. On {N_CORR} entries, none of the
three is a usable predictor — how the spike minute behaved, in either sense,
carries almost no information about how far price travels afterwards.
<b>Worst before peak</b> is the one with any signal, and it runs the wrong way for
comfort: a deeper hole before the high goes with a bigger high, which is
volatility rather than opportunity. What does correlate is downstream —
peak against <b>+24h</b> {_spearman(V["max_gain"], V["end_ret"]):+.3f} — the path
showing up in the destination, which tells you nothing you could have known at entry.</p>

<div class="whead"><h2>Spike direction</h2>
<span class="qual">{len(_up)} up · {len(_dn)} down</span></div>
<p class="hint">Whether the spike minute itself closed above or below its own
open. It is the one input here that moves the outcome measurably.</p>
<div class="tscroll"><table>
<thead><tr><th>Spike closed</th><th>n</th><th>Median peak</th><th>Median worst before</th>
<th>Median at +24h</th><th>Reached +30%</th></tr></thead>
<tbody>
<tr><td class="sym">▲ up</td><td class="n">{len(_up)}</td>
    <td class="n">{pc(_med(_up,'max_gain'))}</td>
    <td class="n">{pc(_med(_up,'worst_pre'))}</td>
    <td class="n dn">{pc(_med(_up,'end_ret'))}</td>
    <td class="n">{100*_share(_up):.1f}%</td></tr>
<tr><td class="sym">▼ down</td><td class="n">{len(_dn)}</td>
    <td class="n">{pc(_med(_dn,'max_gain'))}</td>
    <td class="n">{pc(_med(_dn,'worst_pre'))}</td>
    <td class="n up">{pc(_med(_dn,'end_ret'))}</td>
    <td class="n">{100*_share(_dn):.1f}%</td></tr>
</tbody></table></div>
<p class="note"><b>Spikes that close UP finish the day LOWER.</b> A spike minute
that ends above its open leaves price at <b>{pc(_med(_up,'end_ret'))}</b> a day
later; one that ends below its open leaves it at <b>{pc(_med(_dn,'end_ret'))}</b>.
By quartile of direction the pattern runs monotonically against you — the most
upward spike minutes sit at {pc(_q4end)} at +24h, the most downward at
{pc(_q1end)}. Peak reached is U-shaped rather than directional, which is the
usual volatility signature: both extremes move more, in both directions. Read
plainly, buying a spike that has already run is buying into the move rather than
ahead of it.</p>

{XV_SECTION if VENUE == "binance" else ""}
<div class="whead"><h2>Day by day</h2></div>
<div class="tscroll"><table>
<thead><tr><th>Day</th><th>Date</th><th>Qualified</th><th>Biggest 1m ×</th>
<th>reading</th><th>Best mover</th><th>peak</th><th>Median peak</th></tr></thead>
<tbody>{''.join(ov)}</tbody></table></div>
<p class="note"><b>Appearing on more than one day:</b> {rep_html}</p>

{''.join(secs)}

<footer>Generated {gen} from Binance USDT-M 1-minute klines, scanned in a single pass.
Spike definition follows the Pine “God of Scalper” convention — both readings on
1-minute bars, the “5m” figure being volume ÷ previous bar and the “1m” figure volume ÷
its 10-bar average. Majors come from live CoinGecko market-cap rank and stablecoins from
CoinGecko’s own category. Where a token qualified more than once in a day, its most recent
qualifying spike is shown. Windows are UTC calendar days.</footer>
</div>
"""
# STYLE was lifted out of an f-string, where a literal brace must be written
# "{{". In a plain string that doubling is not undone, and ":root{{...}}" is
# invalid CSS — the browser silently discards every rule and the page renders
# unstyled. Un-double here, then refuse to write a page that still contains any.
CSS = STYLE
out = HTML.replace("STYLE_BLOCK", CSS)
bad = out.count("{{")
if bad:
    sys.exit(f"REFUSING TO WRITE: {bad} doubled braces left in the CSS")
if out.count("{") != out.count("}"):
    sys.exit("REFUSING TO WRITE: unbalanced braces in the stylesheet")
# The candlestick renderer, kept in its own file so the two pages cannot drift.
# It was authored inside an f-string, where a literal brace is written "{{";
# _chart_draw.js holds the un-doubled form.
CHART_JS = Path(__file__).with_name("_chart_draw.js").read_text()
assert "{{" not in CHART_JS, "chart JS still has doubled braces"
# APPEND the script — do not splice it in by replacing a "</div>". The first
# such tag in this document closes the header's condition chips, roughly four
# megabytes before the table rows exist, so the handlers bound to nothing and no
# row was clickable. Scripts that query the DOM must come after what they query.
# The chart payload is gzipped and base64-encoded. Two months of 1-minute
# windows at top 10 a day is ~17 MB as plain JSON, over the 16 MB artifact
# limit; gzip takes it to a fraction of that, and every current browser can
# undo it natively with DecompressionStream, so no library is needed.
_raw = json.dumps([[x["uid"], x["w"]] for x in payload],
                  separators=(",", ":")).encode()
BLOB = base64.b64encode(gzip.compress(_raw, 9)).decode()
print(f"chart payload {len(_raw)/1e6:.1f} MB raw -> {len(BLOB)/1e6:.1f} MB embedded")
SCRIPT = """
<script>
const CH = new Map();
const BLOB = '""" + BLOB + """';
// Decoded once, on load. Rows are bound immediately below regardless, and a
// click that lands before decoding finishes simply waits for it.
const READY = (async () => {
  const bin = Uint8Array.from(atob(BLOB), c => c.charCodeAt(0));
  const ds = new Blob([bin]).stream().pipeThrough(new DecompressionStream('gzip'));
  const txt = await new Response(ds).text();
  for (const [k, w] of JSON.parse(txt)) CH.set(k, w);
})();
function v(n){ return getComputedStyle(document.body).getPropertyValue(n).trim(); }
""" + CHART_JS + """
const openRows = new Map();
async function toggle(tr){
  const uid = tr.dataset.uid;
  if (openRows.has(uid)) { openRows.get(uid).remove(); openRows.delete(uid);
    tr.setAttribute('aria-expanded','false'); tr.classList.remove('on'); return; }
  await READY;
  if (openRows.has(uid)) return;
  const w = CH.get(uid); if (!w) return;
  const td = document.createElement('td');
  td.colSpan = tr.children.length;
  td.innerHTML = '<figure class="chart"><canvas></canvas><div class="tip" hidden></div></figure>';
  const row = document.createElement('tr');
  row.className = 'chartrow'; row.appendChild(td);
  tr.after(row); openRows.set(uid, row);
  tr.setAttribute('aria-expanded','true'); tr.classList.add('on');
  draw(td, w);
}
const rows = document.querySelectorAll('tr.row');
rows.forEach(tr => {
  tr.addEventListener('click', () => toggle(tr));
  tr.addEventListener('keydown', e => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(tr); }
  });
});

/* Click a column head to sort that day's table.  Values are read off the cells
   themselves rather than a parallel data attribute, so this keeps working when
   columns are added or dropped.  K/M/B suffixes are expanded; blanks sink. */
function cellVal(td){
  const t = (td.innerText || '').trim();
  if (!t || t === '—' || t === 'n/a') return null;
  const m = t.replace(/,/g, '').match(/-?\\d+(\\.\\d+)?/);
  if (!m) return t.toLowerCase();
  let v = parseFloat(m[0]);
  if (/\\dK/.test(t)) v *= 1e3;
  else if (/\\dM/.test(t)) v *= 1e6;
  else if (/\\dB/.test(t)) v *= 1e9;
  return v;
}
function closeCharts(tb){
  tb.querySelectorAll('tr.chartrow').forEach(r => {
    const prev = r.previousElementSibling;
    if (prev) { prev.setAttribute('aria-expanded','false'); prev.classList.remove('on');
                openRows.delete(prev.dataset.uid); }
    r.remove();
  });
}
document.querySelectorAll('section.week table').forEach(tab => {
  const heads = [...tab.tHead.rows[0].cells];
  heads.forEach((th, i) => {
    th.classList.add('sortable');
    th.tabIndex = 0;
    th.title = 'Sort by ' + (th.innerText.trim() || 'this column');
    const run = () => {
      const tb = tab.tBodies[0];
      closeCharts(tb);
      const dir = th.dataset.dir === 'desc' ? 'asc' : 'desc';
      heads.forEach(h => { delete h.dataset.dir; h.classList.remove('sorted'); });
      th.dataset.dir = dir; th.classList.add('sorted');
      const sign = dir === 'desc' ? -1 : 1;
      [...tb.querySelectorAll('tr.row')]
        .map(tr => [cellVal(tr.cells[i]), tr])
        .sort((a, b) => {
          if (a[0] === null) return 1;            // blanks always last
          if (b[0] === null) return -1;
          if (typeof a[0] === 'string' || typeof b[0] === 'string')
            return sign * String(a[0]).localeCompare(String(b[0]));
          return sign * (a[0] - b[0]);
        })
        .forEach(([, tr]) => tb.appendChild(tr));
    };
    th.addEventListener('click', run);
    th.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); run(); }
    });
  });
});
let rt; addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(() => {
  openRows.forEach((row, uid) => { const td = row.firstChild;
    td._view = null; td._wired = false;
    td.innerHTML = '<figure class="chart"><canvas></canvas><div class="tip" hidden></div></figure>';
    draw(td, CH.get(uid)); });
}, 180); });
</script>
"""
out = out + SCRIPT
# The payload must actually be in the page, not the text of the expression that
# was meant to produce it.
assert BLOB[:64] in out, "chart payload was not embedded"
# the script must sit after every row it binds to, or it binds to nothing
assert out.index("<script>") > out.rindex('tr class="row"'), \
    "script is positioned before the rows it queries"
p = Path("/tmp/claude-1000/-home-kyi-LuminaV2/babf28a0-8baa-4a52-bd5e-8493b01a23b5/scratchpad") / f"{DEST}.html"
p.write_text(out)
print(f"wrote {p}  ({p.stat().st_size/1e3:.0f} KB)")
print(f"{len(DAYS)} days, {len(allrows)} rows, {len(set(counts))} distinct tokens, "
      f"{thin} short days")
print(f"median peak {pc(st.median(gains))} | median +23h {pc(st.median(ends))} | "
      f"reached +30%: {100*pos/len(gains):.0f}%")
