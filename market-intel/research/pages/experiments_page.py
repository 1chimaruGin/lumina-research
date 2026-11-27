#!/usr/bin/env python3
"""
Render the +5% experiments as a page.

    python experiments_page.py experiments spikes-experiments

Same stylesheet as the daily pages -- imported, not copied, so the two cannot
drift apart. Every table has the same shape: the bucket, how many spikes fell in
it, the three outcome measures, the lift on the one that matters, and the two
halves of the year side by side so a reader can see for themselves whether a
row held up or was a one-off.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from _page_style import STYLE                                  # noqa: E402

SRC = sys.argv[1] if len(sys.argv) > 1 else "experiments"
DEST = sys.argv[2] if len(sys.argv) > 2 else "spikes-experiments"
TITLE = sys.argv[3] if len(sys.argv) > 3 else "Which spikes clear +5%"
D = json.loads((OUT_DIR / f"{SRC}.json").read_text())
G, THR = D["groups"], D["thr"]
BASE, BASEF, BASED = D["base"], D["base_first"], D["base_dn"]
gen = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
FROM = datetime.strptime(D["from"], "%Y-%m-%d")
TO = datetime.strptime(D["to"], "%Y-%m-%d")


def pc(v, s=1):
    return "—" if v is None or v != v else f"{v*100:.{s}f}%"


def sg(v):
    return "—" if v is None or v != v else f"{v*100:+.1f}%"


def bar(v, ref, kind=""):
    """A rate, with a bar scaled against twice the base rate.

    Twice the base is the full width rather than 100%, because every rate on
    this page sits between a fifth and two thirds and a 0–100 scale would render
    every row as the same short stub."""
    w = min(100, 100*v/(2*ref)) if ref else 0
    return (f'<span class="n">{pc(v)}</span>'
            f'<span class="pb {kind}"><i style="width:{w:.0f}%"></i></span>')


def vd(k):
    t = {"keep": "keep", "drop": "drop", "none": "—"}[k]
    return f'<span class="vd vd-{k}">{t}</span>'


def lift_cell(r):
    l = r["flift"]
    c = "up" if l > 1.05 else "dn" if l < 0.95 else ""
    return f'<td class="n {c}">{l:.2f}×</td>'


HEAD = ("<tr><th>Bucket</th><th>n</th><th>share</th>"
        "<th>+5% first</th><th>lift</th><th>95% CI</th>"
        "<th>touched +5%</th><th>touched −5%</th>"
        "<th>1st half</th><th>2nd half</th><th>median peak</th>"
        "<th>verdict</th></tr>")


def row(r):
    if not r:
        return ""
    return f"""<tr>
      <td class="sym">{r['label']}</td>
      <td class="n">{r['n']:,}</td>
      <td class="n">{r['share']*100:.0f}%</td>
      <td class="n pcell">{bar(r['first'], BASEF, 'g')}</td>
      {lift_cell(r)}
      <td class="n">{pc(r['flo'],0)}–{pc(r['fhi'],0)}</td>
      <td class="n">{pc(r['rate'])}</td>
      <td class="n">{pc(r['down'])}</td>
      <td class="n">{pc(r['h1f'])}</td>
      <td class="n">{pc(r['h2f'])}</td>
      <td class="n">{sg(r['med_peak'])}</td>
      <td class="n">{vd(r['verdict'])}</td></tr>"""


BASEROW = (f'<tr class="baseline"><td class="sym">all {D["n"]:,} spikes</td>'
           f'<td class="n">{D["n"]:,}</td><td class="n">100%</td>'
           f'<td class="n pcell">{bar(BASEF, BASEF)}</td><td class="n">1.00×</td>'
           f'<td class="n">—</td><td class="n">{pc(BASE)}</td>'
           f'<td class="n">{pc(BASED)}</td>'
           f'<td class="n">{pc(D["base_h1"])}</td><td class="n">{pc(D["base_h2"])}</td>'
           f'<td class="n">{sg(D["med_peak"])}</td><td class="n">{vd("none")}</td></tr>')

DHEAD = ("<tr><th>Period</th><th>n</th><th>+5% first</th><th>touched +5%</th>"
         "<th>touched −5%</th><th>median peak</th></tr>")


def drow(r):
    if not r:
        return ""
    return (f'<tr><td class="sym">{r["label"]}</td><td class="n">{r["n"]:,}</td>'
            f'<td class="n pcell">{bar(r["first"], BASEF, "g")}</td>'
            f'<td class="n">{pc(r["rate"])}</td><td class="n">{pc(r["down"])}</td>'
            f'<td class="n">{sg(r["med_peak"])}</td></tr>')


secs = []
for g in G:
    desc = g.get("desc")
    head, mk = (DHEAD, drow) if desc else (HEAD, row)
    body = "".join(mk(r) for r in g["rows"])
    if not desc:
        body = BASEROW + body
    n_k = sum(1 for r in g["rows"] if r and r.get("verdict") == "keep")
    n_d = sum(1 for r in g["rows"] if r and r.get("verdict") == "drop")
    tag = (f"{n_k} keep · {n_d} drop" if (n_k or n_d) else
           "descriptive" if desc else "nothing survives")
    secs.append(f"""<section>
      <div class="whead"><h2>{g['title']}</h2><span class="qual">{tag}</span></div>
      <p class="lead">{g['lead']}</p>
      <div class="tscroll"><table><thead>{head}</thead>
      <tbody>{body}</tbody></table></div></section>""")


def verdict_list(rows, kind):
    if not rows:
        return "<li>nothing survived</li>"
    return "".join(
        f'<tr><td class="sym">{r["label"]}</td>'
        f'<td class="n">{r["n"]:,}</td>'
        f'<td class="n pcell">{bar(r["first"], BASEF, "g" if kind == "keep" else "r")}</td>'
        f'<td class="n {"up" if kind == "keep" else "dn"}">{r["flift"]:.2f}×</td>'
        f'<td class="n">{pc(r["h1f"])}</td><td class="n">{pc(r["h2f"])}</td>'
        f'<td class="n">{pc(r["down"])}</td>'
        f'<td class="n">{sg(r["med_peak"])}</td></tr>' for r in rows)


VHEAD = ("<tr><th>Slice</th><th>n</th><th>+5% first</th><th>lift</th>"
         "<th>1st half</th><th>2nd half</th><th>touched −5%</th>"
         "<th>median peak</th></tr>")

combos = []
for c in D["combos"]:
    steps = "".join(
        f'<tr><td class="sym">{i}. drop {s["rule"]}</td>'
        f'<td class="n">{s["kept"]*100:.0f}%</td>'
        f'<td class="n">{pc(s["h1_first"])}</td>'
        f'<td class="n">{pc(s["h2_first"])}</td>'
        f'<td class="n">{pc(s["h1_rate"])}</td><td class="n">{pc(s["h2_rate"])}</td>'
        f'<td class="n">{pc(s["h1_down"])}</td><td class="n">{pc(s["h2_down"])}</td></tr>'
        for i, s in enumerate(c["steps"], 1))
    ok = c["h2p"] < 0.05 and c["h2first"] > D["base_first"]
    combos.append(f"""<section>
      <div class="whead"><h2>{c['name']}</h2>
      <span class="qual">keeps {c['kept']*100:.0f}% · {c['n']:,} spikes</span></div>
      <p class="lead">{c['blurb']}</p>
      <div class="tscroll"><table><thead>
      <tr><th>Step</th><th>kept</th><th>+5% first · 1st</th><th>2nd</th>
      <th>+5% · 1st</th><th>2nd</th><th>−5% · 1st</th><th>2nd</th></tr>
      </thead><tbody>{steps}</tbody></table></div>
      <p class="note"><b>Out of sample</b> — the second half only, which the
      search never saw: <b>{pc(c['h2first'])}</b> reached +5% before −5%
      (95% CI {pc(c['h2lo'],0)}–{pc(c['h2hi'],0)}, p&nbsp;=&nbsp;{c['h2p']:.2f})
      against a base of <b>{pc(BASEF)}</b>.
      {'<b>This clears the bar.</b>' if ok else
       'The interval covers the base rate, so <b>this is not a result</b>.'}
      It keeps {c['first_recall']*100:.0f}% of all the +5%-first spikes in the
      year and {c['big_recall']*100:.0f}% of the ones that went on to +30%.</p>
      </section>""")

def pick(frag, pool):
    m = [r for r in pool if frag in r["label"]]
    return m[0] if m else {k: float("nan") for k in
                           ("first", "down", "h1f", "h2f", "n", "share")}


LATE = pick("13th", D["good"])
BIG = pick("+8%", D["good"])
ranked = D["ranked"]
best, worst = ranked[:6], ranked[-6:]

HTML = f"""<title>{TITLE}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap">
<style>
STYLE_BLOCK
</style>
<div class="wrap">
<header>
  <p class="eyebrow">market-intel · experiment</p>
  <h1>{TITLE}<span class="wk">{FROM:%b %-d, %Y} – {TO:%b %-d, %Y} · {D['days']} days ·
  {D['n']:,} spikes · {D['tokens']} tokens</span></h1>
  <p class="sub">Every qualifying volume spike for a year, cut twenty different
  ways, asking one question of each cut: <b>does it throw away the spikes that
  never reach +5%?</b> A slice is only reported as a finding if it survives a
  multiple-testing correction <i>and</i> points the same way in both halves of
  the year.</p>
  <div class="cond">
    <span>5m = vol ÷ vol[1] ≥ 100×</span>
    <span>1m = vol ÷ SMA(10) ≥ 100×</span>
    <span>spike volume ≥ $300,000</span>
    <span>no stablecoins</span><span>no top-50 by market cap</span>
    <span>target: peak after ≥ +{THR*100:.0f}%</span>
  </div>
</header>

<div class="stats">
  <div class="stat"><b>{D['n']:,}</b><i>spikes examined</i></div>
  <div class="stat"><b>{pc(BASE)}</b><i>touched +5%</i></div>
  <div class="stat"><b>{pc(BASED)}</b><i>touched −5%</i></div>
  <div class="stat"><b>{pc(BASEF)}</b><i>+5% before −5%</i></div>
  <div class="stat"><b>{sg(D['med_peak'])}</b><i>median peak after</i></div>
  <div class="stat"><b>{pc(D['big'],0)}</b><i>reached +30%</i></div>
</div>

<p class="note"><b>Three numbers, not one.</b> <b>Touched +5%</b> is the question
as asked: did the peak in the 24 hours after entry reach +5%. On its own it is
misleading, because a spike that swings wildly touches +5% and −5% both, so
<b>touched −5%</b> is carried beside it as the control — any filter that raises
one while raising the other has found <i>volatility</i>, not direction, and is
worth nothing to anyone who has to pick a side. <b>+5% first</b> is the strict
version and the one everything here is ranked by: reached +5% <i>without</i>
first giving up 5%. It is exact, not an estimate — the scan records the lowest
low before the peak, so whether the drawdown came first is known rather than
assumed. Across the whole year that happens {pc(BASEF)} of the time.</p>

<p class="hint"><b>How a finding is judged.</b> Twenty-odd slices tested against
one sample will produce apparent winners by chance, so two hurdles are applied.
First a <b>Benjamini–Hochberg</b> correction at a 10% false-discovery rate, which
asks whether a slice is still significant once you count how many were tried.
Second, the year is <b>split in half at {D['cut']}</b> — {D['h1n']:,} spikes
before, {D['h2n']:,} after — and the slice must point the same way in both. Only
rows clearing both are marked <span class="vd vd-keep">keep</span> or
<span class="vd vd-drop">drop</span>; everything else is <span class="vd
vd-none">—</span>, which means <i>no evidence</i>, not <i>no effect</i>. Bars are
scaled so the full width is twice the base rate.</p>

<div class="whead"><h2>What survives</h2>
<span class="qual">{len(D['good'])} keep · {len(D['bad'])} drop</span></div>
<p class="lead">Out of {sum(1 for g in G if not g.get('desc') for r in g['rows'] if r)}
slices tested, these are the only ones that cleared both hurdles.</p>
<div class="tscroll"><table><thead>{VHEAD}</thead><tbody>
{verdict_list(D['good'], 'keep')}
{verdict_list(D['bad'], 'drop')}
</tbody></table></div>
<p class="note"><b>Read the −5% column before believing the first one.</b> The
strongest-looking slice, a spike bar that reached <b>+8% or more</b>, does raise
the +5%-first rate to {pc(BIG['first'])} — but {pc(BIG['down'])} of those also
touch −5% at some point in the day. It is the loudest spikes doing what loud
spikes do, and a filter that buys you more upside and even more downside has
sold you volatility. The one slice that lifts the upside while <i>lowering</i>
the downside is <b>“13th or later”</b> — a spike arriving late on a day that has
already been busy. It reaches +5% first {pc(LATE['first'])} of the time against
{pc(BASEF)} overall, and its −5% rate <i>falls</i> to {pc(LATE['down'])} from
{pc(BASED)}. It is the only row on this page better on both sides at once, and
it holds in both halves of the year ({pc(LATE['h1f'])} then {pc(LATE['h2f'])}).</p>

{''.join(secs)}

<div class="whead"><h2>Stacking the filters</h2>
<span class="qual">3 searches · selected on the 1st half only</span></div>
<p class="lead">One slice at a time is a description; the useful question is what
happens when several are combined. So the same greedy search is run three times,
each told to want something different, and each restricted to the <b>first half
of the year</b> — the rules are never chosen on the data they are then scored
on. Candidates are not hand-picked either: every bucket of every slice above is
offered as a “drop this bucket” rule, the search takes the best five, and it may
never cut below 12% of the sample.</p>
{''.join(combos)}

<p class="note"><b>The honest summary.</b> You can raise the share of spikes that
touch +5% from {pc(BASE)} to nearly {pc(D['combos'][0]['h2rate'],0)} out of
sample — but only by selecting the most violent spikes, whose −5% rate rises
further still, to {pc(D['combos'][0]['h2down'],0)}. Aim the same search at the
gap instead and it does something revealing: it <i>throws the loud spikes away</i>,
keeping moderate ones outside the Asian session, and gets the downside down to
{pc(D['combos'][1]['h2down'],0)} — a genuinely positive asymmetry, and the
clearest single lesson on this page. But measured on the strict target, none of
the three combinations beats {pc(BASEF)} by more than the interval around it.
<b>Three single slices survive; no combination of them does.</b> The reason is
visible in the step tables: the filters overlap, so the second and third cut buy
almost nothing the first did not already buy, while the sample they are measured
on keeps shrinking.</p>

<p class="note"><b>One practical note on the $300K floor.</b> The
<b>$300K–$500K</b> band is a <span class="vd vd-drop">drop</span> — it is the
largest single bucket on the page at {[r for r in D['bad'] if '$300K' in r['label']][0]['n']:,}
spikes, {[r for r in D['bad'] if '$300K' in r['label']][0]['share']*100:.0f}% of
everything, and it reaches +5% first
{pc([r for r in D['bad'] if '$300K' in r['label']][0]['first'])} of the time
against {pc(BASEF)} overall. Lowering the threshold from $500K to $300K roughly
doubled the number of qualifying spikes; this is what the extra ones are worth.</p>

<footer>Generated {gen} from Binance USDT-M 1-minute klines — {D['n']:,} qualifying
spikes across {D['days']} UTC days and {D['tokens']} tokens. Spike definition follows the
Pine “God of Scalper” convention, both readings on 1-minute bars. Outcomes are measured
from the <b>mid of the 1-minute candle after the spike</b>, starting at the bar after
that, over the following 24 hours — the same convention as the daily pages. Every slice
used as a filter is knowable at the moment of entry; the day’s spike count is therefore
counted only up to the spike in question, never across the whole day.</footer>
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
print(f"{len(G)} groups, {sum(1 for g in G for r in g['rows'] if r)} buckets, "
      f"{len(D['good'])} keep, {len(D['bad'])} drop")
