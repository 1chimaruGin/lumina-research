#!/usr/bin/env python3
"""Render the four-phase fine-tuning study."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from _page_style import STYLE                                  # noqa: E402

DEST = sys.argv[1] if len(sys.argv) > 1 else "spikes-finetune"
TITLE = sys.argv[2] if len(sys.argv) > 2 else "Fine-tuning the entry"
D = json.loads((OUT_DIR / "finetune.json").read_text())
M, WF, QS = D["model"], D["wf"], D["quarters"]
gen = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
FROM = datetime.strptime(D["from"], "%Y-%m-%d")
TO = datetime.strptime(D["to"], "%Y-%m-%d")


def pc(v, s=1):
    return "—" if v is None or v != v else f"{v*100:.{s}f}%"


def sg(v, s=1):
    return "—" if v is None or v != v else f"{v*100:+.{s}f}%"


def usd(v):
    if v is None or v != v:
        return "—"
    return f'{"+" if v >= 0 else "−"}${abs(v):,.0f}'


def money(v):
    c = "up" if v and v > 0 else "dn" if v and v < 0 else ""
    return f'<td class="n {c}">{usd(v)}</td>'


def bar(v, ref, kind="g"):
    w = min(100, 100*abs(v)/ref) if ref else 0
    return (f'<span class="n">{pc(v)}</span>'
            f'<span class="pb {kind}"><i style="width:{w:.0f}%"></i></span>')


QH = "".join(f"<th>{q}</th>" for q in D["quarters"])
dirrows = "".join(
    f'<tr><td class="sym">{r["label"]}</td><td class="n">{r["n"]:,}</td>'
    f'<td class="n {"up" if r["mean"] > 0.06 else ""}">{sg(r["mean"], 2)}</td>'
    f'<td class="n pcell">{bar(r["big"], 0.25)}</td>'
    f'<td class="n">{pc(r["stop"])}</td></tr>' for r in D["direction"])

qrows = "".join(
    f'<tr><td class="sym">{r["q"]}</td><td class="n">{r["s_n"]}</td>'
    f'<td class="n up">{sg(r["s_mean"], 2)}</td><td class="n">{sg(r["r_mean"], 2)}</td>'
    f'<td class="n up">{pc(r["s_big"])}</td><td class="n">{pc(r["r_big"])}</td></tr>'
    for r in D["qtrs"])

srows = "".join(
    f'<tr{" class=\"baseline\"" if s["sl"] == 0.03 else ""}>'
    f'<td class="sym">−{s["sl"]*100:.1f}%</td>{money(s["hand"])}{money(s["all"])}'
    + "".join(money(x) for x in s["per"]) + "</tr>" for s in D["stops"])

mrows = "".join(
    f'<tr><td class="sym">{q["quarter"]}</td><td class="n">{q["train"]:,}</td>'
    f'<td class="n">{q["test"]:,}</td><td class="n">{q["events"]}</td>'
    f'<td class="n up">{q["auc"]:.3f}</td></tr>' for q in M["quarters"])

drows = "".join(
    f'<tr><td class="sym">decile {int(r["dec"])+1}</td><td class="n">{r["n"]:,}</td>'
    f'<td class="n pcell">{bar(r["rate"], 0.15)}</td>'
    f'<td class="n {"up" if r["lift"] > 1.2 else "dn" if r["lift"] < 0.8 else ""}">'
    f'{r["lift"]:.2f}×</td><td class="n">{sg(r["med"])}</td></tr>'
    for r in M["deciles"])

NAMES = {"all": "everything (no filter)", "hand": "hand rule",
         "model": "model, top 20%", "both": "hand <b>and</b> model",
         "either": "hand <b>or</b> model"}
wrows = "".join(
    f'<tr{" class=\"baseline\"" if w["name"] == "all" else ""}>'
    f'<td class="sym">{NAMES[w["name"]]}</td>'
    + "".join(money(x) for x in w["per"])
    + f'{money(w["tot"])}<td class="n">{w["n"]:,}</td>'
    f'<td class="n">{sg(w["tot"]/max(w["n"],1)/100, 2)}</td></tr>' for w in WF)

frows = "".join(
    f'<tr><td class="sym">{w["name"] and NAMES[w["name"]]}</td>'
    + "".join(money(x) for x in w["fix_per"])
    + f'{money(w["fix_tot"])}<td class="n">{w["fix_n"]:,}</td>'
    f'<td class="n {"up" if w["fix_mean"] > 0 else "dn"}">{sg(w["fix_mean"], 2)}</td>'
    f'<td class="n">{sg(w["peak"], 2)}</td></tr>' for w in WF)

xrows = "".join(
    f'<tr><td class="sym">{r["label"]}</td>'
    f'<td class="n {"up" if r["mean"] > 0 else "dn"}">{sg(r["mean"], 2)}</td>'
    f'{money(r["tot"])}<td class="n">{pc(r["win"])}</td>'
    + "".join(money(x) for x in r["per"]) + "</tr>" for r in D["family"])

HAND, BOTH = next(w for w in WF if w["name"] == "hand"), next(w for w in WF if w["name"] == "both")

HTML = f"""<title>{TITLE}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap">
<style>
STYLE_BLOCK
</style>
<div class="wrap">
<header>
  <p class="eyebrow">market-intel · fine-tuning</p>
  <h1>{TITLE}<span class="wk">{FROM:%b %-d, %Y} – {TO:%b %-d, %Y} ·
  {D['n_feat']:,} spikes · {D['n_trade']:,} traded · {D['bars']/1e6:.1f}M minute bars</span></h1>
  <p class="sub">The configuration is fixed — 5m ≥ 100×, 1m ≥ 100×, spike volume
  ≥ $300K, top 5 a day. What is left to tune is the spike bar itself: how far it
  moved and which way. Four phases, in order: build the features, find the rule,
  fit a model, and then spend whatever they find on an exit.</p>
  <div class="cond">
    <span>30 entry-time features</span><span>1,440-minute paths</span>
    <span>walk-forward by quarter</span><span>target: peak ≥ +20%</span>
    <span>cost {D['cost']*1e4:.0f} bp</span>
  </div>
</header>

<div class="stats">
  <div class="stat"><b>{pc(D['strong_big'])}</b><i>big-mover rate, rule</i></div>
  <div class="stat"><b>{pc(D['rest_big'])}</b><i>big-mover rate, rest</i></div>
  <div class="stat"><b>{M['auc']:.3f}</b><i>model AUC, out of sample</i></div>
  <div class="stat"><b>{sg(D['ceil'], 2)}</b><i>ceiling per trade</i></div>
  <div class="stat"><b>{pc(D['best_frac'],0)}</b><i>best exit reaches</i></div>
  <div class="stat"><b>{D['allpos']} / {D['n_cand']}</b><i>exits positive every quarter</i></div>
</div>

<p class="note"><b>The short version.</b> The entry signal is real and it
replicates: a two-term rule on the spike bar separates
<b>{pc(D['strong_big'])}</b> big movers from <b>{pc(D['rest_big'])}</b>, a
{D['strong_big']/D['rest_big']:.1f}× lift that held in every quarter, and a
model trained only on past quarters reaches <b>AUC {M['auc']:.3f}</b> out of
sample with rising accuracy each quarter. None of it converts into money.
Searching {D['n_cand']} exit rules <i>with hindsight</i>, the best reaches
{pc(D['best_frac'],0)} of what selling the exact high would pay, and
<b>{D['allpos']} of {D['n_cand']}</b> are positive in all five quarters. The
problem was never finding the movers. It is that knowing one is coming and
collecting on it are different problems.</p>

<div class="whead"><h2>Phase 1 · the features</h2>
<span class="qual">{D['bars']/1e6:.1f}M bars</span></div>
<p class="lead">The old scan stored two numbers about the spike bar: its high and
its close, each against its own open. Thirty are now recorded, all from bars
strictly before entry — the bar's full shape, momentum at 5/15/60/240 minutes,
position in the 24-hour range, distance from the 7-day high, prior-hour
liquidity, and time since that token's last spike.</p>
<p class="note"><b>The one that mattered most was missing entirely: volatility.</b>
A +5% spike minute on a token that normally moves 0.3% a minute is not the same
event as +5% on one that normally moves 3%, and nothing in this project had ever
told them apart. Every shape feature now also appears divided by the token's own
60-minute realised volatility.<br><br>The second addition is the
<b>{D['bars']/1e6:.1f} million minute bars</b> themselves. Summary statistics —
peak, trough, worst-before, worst-after — cannot be used to simulate a trailing
stop, because a trailing stop depends on the order the bars arrived in. The full
24 hours after every entry is now stored, and it reconstructs the previously
published statistics exactly, to float precision.</p>

<div class="whead"><h2>Phase 2 · the rule</h2></div>
<p class="lead">Direction is <b>U-shaped</b>. Both tails pay and the middle is
dead — which is why direction looked useless every time it was tested as a
straight line.</p>
<div class="tscroll"><table><thead>
<tr><th>Spike closed</th><th>n</th><th>mean at the ceiling</th>
<th>reached +20%</th><th>stopped first</th></tr></thead>
<tbody>{dirrows}</tbody></table></div>
<p class="lead">Taking both tails — <b>|close| ≥ 5% or bar range ≥ 15%</b> —
selects {pc(D['strong_share'],0)} of trades. Against the rest, by quarter:</p>
<div class="tscroll"><table><thead>
<tr><th>Quarter</th><th>n</th><th>rule · mean</th><th>rest · mean</th>
<th>rule · ≥+20%</th><th>rest · ≥+20%</th></tr></thead>
<tbody>{qrows}</tbody></table></div>
<p class="note"><b>Five quarters out of five</b>, on both measures. This is the
most robust entry signal found anywhere in this project — and note it is a
<i>magnitude</i> signal, not a direction one. That distinction stopped being
academic the moment a hard stop entered the picture: with the loss capped,
knowing something will move violently is worth money even when you cannot say
which way.</p>

<div class="whead"><h2>Phase 2b · the stop</h2></div>
<p class="lead">If the spike bar tells you volatility is coming, the stop has to
be sized for it. Sweeping the width, on the rule's trades and on everything:</p>
<div class="tscroll"><table><thead><tr><th>Stop</th><th>rule · total</th>
<th>everything · total</th>{QH}</tr></thead><tbody>{srows}</tbody></table></div>
<p class="note"><b>Tighter, not wider — and that should worry you.</b> A −3%
stop beats −5% and −8% on the rule's trades. The reason is mechanical: most
spikes fade immediately, so cutting fast and letting the survivors run fits the
distribution. But at −3% the stop <b>fires on {pc(D['fires'],0)} of trades</b>,
and every figure here assumes it fills exactly at −3%. On tokens whose busiest
minute trades a few hundred thousand dollars it will not. One point of average
slippage on {pc(D['fires'],0)} of trades costs
{D['fires']*0.01*100:.1f}% per trade — which is roughly the entire edge this
column is reporting. Treat the tight-stop result as an upper bound that a live
fill will erode, not as a parameter to adopt.</p>

<div class="whead"><h2>Phase 3 · the model</h2>
<span class="qual">P(peak ≥ +20%) · base {pc(M['base'])}</span></div>
<p class="lead">Gradient boosting on all 30 features, trained only on quarters
that had already finished, predicting the next one. Features enter by an
explicit allow-list — an exclusion list once let a row index through this
project and fabricated an accuracy that was pure time ordinal.</p>
<div class="two">
<div class="tscroll"><table><thead>
<tr><th>Test quarter</th><th>trained on</th><th>tested</th><th>big movers</th>
<th>AUC</th></tr></thead><tbody>{mrows}</tbody></table></div>
<div class="tscroll"><table><thead>
<tr><th>Score decile</th><th>n</th><th>P(≥+20%)</th><th>lift</th>
<th>median peak</th></tr></thead><tbody>{drows}</tbody></table></div>
</div>
<p class="note"><b>It works, it improves, and the hand rule still beats it.</b>
AUC climbs {M['quarters'][0]['auc']:.3f} → {M['quarters'][-1]['auc']:.3f} as the
training set grows, and the deciles are monotone with the top at
{M['deciles'][-1]['lift']:.2f}×. But held to the same selectivity, the two-term
rule finds <b>{pc(M['hand']['rate'])}</b> big movers against the model's
<b>{pc(M['model']['rate'])}</b>, and captures {pc(M['hand']['recall'],0)} of them
against {pc(M['model']['recall'],0)}. Thirty features and a boosted ensemble did
not beat “the bar moved more than 5%, or its range exceeded 15%”. With only
{sum(q['events'] for q in M['quarters'])} big movers in the out-of-sample period
that is the expected outcome, and it is the honest one to report.</p>

<div class="whead"><h2>Phase 4 · what it earns</h2>
<span class="qual">$100 a trade · stop chosen on prior quarters only</span></div>
<p class="lead">Every filter, traded. The stop width is re-chosen each quarter
using only quarters that finished before it, so nothing here is fitted on what
it is scored against.</p>
<div class="tscroll"><table><thead><tr><th>Filter</th>
{"".join(f"<th>{q}</th>" for q in D["quarters"][2:])}
<th>total</th><th>trades</th><th>per trade</th></tr></thead>
<tbody>{wrows}</tbody></table></div>
<p class="lead">And the same rows with the stop simply fixed at −3% — which is
<i>more</i> favourable, since that width was chosen by looking at the whole
year:</p>
<div class="tscroll"><table><thead><tr><th>Filter</th>
{"".join(f"<th>{q}</th>" for q in D["quarters"][2:])}
<th>total</th><th>trades</th><th>per trade</th><th>ceiling</th></tr></thead>
<tbody>{frows}</tbody></table></div>
<p class="note"><b>Zero, whichever way it is cut.</b> Properly walked forward,
the hand rule earns {usd(HAND['tot'])} across three test quarters and the model
loses money. Handed the benefit of a hindsight-chosen stop, the best combination
reaches {usd(BOTH['fix_tot'])} on {BOTH['fix_n']} trades — while the ceiling on
those same trades is {sg(BOTH['peak'], 2)} <i>per trade</i>. The selection is
not the problem. Every one of these filters is standing in front of the right
trades and failing to collect.</p>

<div class="whead"><h2>Phase 4b · is it the exit, or is there nothing there?</h2>
<span class="qual">{D['n_cand']} rules, all fitted with hindsight</span></div>
<p class="lead">The decisive test. Take the rule's trades and search the entire
exit family — trailing stops at four stop widths, four arming levels and five
trail widths; fixed targets; timed exits — scoring every rule on the same data
it was chosen from. If even <i>that</i> cannot find a durable winner, the exit
family is empty rather than unexplored.</p>
<div class="tscroll"><table><thead><tr><th>Best rules in sample</th>
<th>per trade</th><th>total</th><th>win</th>{QH}</tr></thead>
<tbody>{xrows}</tbody></table></div>
<p class="note"><b>{D['allpos']} of {D['n_cand']} rules are positive in all five
quarters.</b> The best, chosen with full hindsight from {D['n_cand']} candidates,
returns {sg(D['family'][0]['mean'], 2)} a trade — <b>{pc(D['best_frac'],0)}</b>
of the {sg(D['ceil'], 2)} the ceiling pays — and still has a losing quarter. Note
what the winners degenerate into: a 50% trailing stop never binds above a 3%
hard stop, so the best rule found is simply <i>“cut at −3%, otherwise hold the
full 24 hours”</i>. The search did not discover an exit. It discovered that no
exit in this family harvests the peak, and defaulted to not trying.</p>

<p class="note"><b>Where that leaves it.</b> Four phases in, the entry side is
solved about as well as this data allows — a rule that replicates across every
quarter, a model that is genuinely learning, and a
{D['strong_big']/D['rest_big']:.1f}× lift on the outcome that pays. The
{sg(D['ceil'], 2)} per trade sitting in those selections is real and is not being
collected, and the reason is now precisely located: the peak arrives at a median
of eight hours but a fifth of trades peak within five minutes, and no rule keyed
only on price can be in both places. The remaining candidates are not more entry
features. They are an exit conditioned on something that updates <i>during</i>
the trade — order-flow imbalance, the volume profile of the run itself, whether
the move is still being fed — none of which is in one-minute klines. That is the
next dataset, not the next model.</p>

<footer>Generated {gen}. {D['n_feat']:,} qualifying spikes across {D['tokens']} tokens;
{D['n_trade']:,} of them traded under the published configuration (top 5 a day, one entry
per token per day). Entry is the mid of the 1-minute candle after the spike, and the path
begins at the bar after that. Within any minute the order of its high and its low is
unknown, so wherever a stop and a target could both have triggered, the stop is taken;
trailing stops measure against the running high of strictly earlier bars. All figures are
net of {D['cost']*1e4:.0f} basis points round trip and assume stops fill exactly at their
level, which they will not.</footer>
</div>
"""

out = HTML.replace("STYLE_BLOCK", STYLE)
if out.count("{{"):
    sys.exit("REFUSING TO WRITE: doubled braces left in the CSS")
if out.count("{") != out.count("}"):
    sys.exit("REFUSING TO WRITE: unbalanced braces in the stylesheet")
p = Path("/tmp/claude-1000/-home-kyi-LuminaV2/babf28a0-8baa-4a52-bd5e-8493b01a23b5/scratchpad") / f"{DEST}.html"
p.write_text(out)
print(f"wrote {p}  ({p.stat().st_size/1e3:.0f} KB)")
