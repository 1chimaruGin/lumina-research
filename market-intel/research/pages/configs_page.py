#!/usr/bin/env python3
"""
Render the ten-configuration comparison.

    python configs_page.py configs spikes-configs

Same stylesheet and the same table grammar as the other pages, imported rather
than copied. Ranked on the same measure the experiments page settled on --
reached +5% before falling 5% -- with the +5% and -5% touch rates carried beside
it so a configuration that merely buys volatility cannot masquerade as an edge.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from _page_style import STYLE                                  # noqa: E402

SRC = sys.argv[1] if len(sys.argv) > 1 else "configs"
DEST = sys.argv[2] if len(sys.argv) > 2 else "spikes-configs"
TITLE = sys.argv[3] if len(sys.argv) > 3 else "Ten spike configurations"
D = json.loads((OUT_DIR / f"{SRC}.json").read_text())
T, CF, AX = D["tests"], D["configs"], D["axis"]
BF, BR, BD = D["base_first"], D["base"], D["base_down"]
LAB = D["labels"]
gen = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
FROM = datetime.strptime(D["from"], "%Y-%m-%d")
TO = datetime.strptime(D["to"], "%Y-%m-%d")


def pc(v, s=1):
    return "—" if v is None or v != v else f"{v*100:.{s}f}%"


def sg(v):
    return "—" if v is None or v != v else f"{v*100:+.1f}%"


def bar(v, ref, kind="g"):
    w = min(100, 100*v/(2*ref)) if ref else 0
    return (f'<span class="n">{pc(v)}</span>'
            f'<span class="pb {kind}"><i style="width:{w:.0f}%"></i></span>')


def vd(k):
    return f'<span class="vd vd-{k}">{ {"keep": "keep", "drop": "drop", "none": "—"}[k] }</span>'


def liftc(l):
    c = "up" if l > 1.05 else "dn" if l < 0.95 else ""
    return f'<td class="n {c}">{l:.2f}×</td>'


HEAD = ("<tr><th>Config</th><th>n</th><th>+5% first</th><th>lift</th>"
        "<th>95% CI</th><th>touched +5%</th><th>touched −5%</th>"
        "<th>1st half</th><th>2nd half</th><th>median peak</th>"
        "<th>reached +30%</th><th>verdict</th></tr>")


def crow(r, name=None):
    nm = name or f'<b>{r["id"]}</b> &nbsp;{r["label"]}'
    cl = ' class="baseline"' if r.get("control") else ""
    return f"""<tr{cl}>
      <td class="sym">{nm}</td><td class="n">{r['n']:,}</td>
      <td class="n pcell">{bar(r['first'], BF)}</td>
      {liftc(r['flift'])}
      <td class="n">{pc(r['lo'],0)}–{pc(r['hi'],0)}</td>
      <td class="n">{pc(r['rate'])}</td><td class="n">{pc(r['down'])}</td>
      <td class="n">{pc(r['h1'])}</td><td class="n">{pc(r['h2'])}</td>
      <td class="n">{sg(r['med_peak'])}</td>
      <td class="n">{pc(r['big'],1)}</td>
      <td class="n">{vd(r['verdict'])}</td></tr>"""


fams, seen = [], []
for r in CF:
    if r["family"] not in seen:
        seen.append(r["family"])
for f in seen:
    rows = [r for r in CF if r["family"] == f]
    body = "".join(crow(r) for r in rows)
    notes = "".join(f'<tr><td class="sym">{r["id"]}</td>'
                    f'<td colspan="11" style="text-align:left;white-space:normal;'
                    f'color:var(--ink2);font-size:12.5px">{r["note"]}</td></tr>'
                    for r in rows)
    fams.append(f"""<section>
      <div class="whead"><h2>{f}</h2>
      <span class="qual">{len(rows)} configuration{'s' if len(rows) > 1 else ''}</span></div>
      <div class="tscroll"><table><thead>{HEAD}</thead>
      <tbody>{body}{notes}</tbody></table></div></section>""")

# --- the full grid -----------------------------------------------------------
gh = "".join(f"<th>{l}</th>" for l in LAB)
gb = ""
for i, line in enumerate(D["grid"]):
    cells = ""
    for c in line:
        if c["n"] == 0:
            cells += '<td class="n" style="color:var(--ink3)">—</td>'
        elif c["thin"]:
            cells += (f'<td class="n" style="color:var(--ink3)">'
                      f'{pc(c["first"],0)}<br><span style="font-size:10px">'
                      f'n={c["n"]} · thin</span></td>')
        else:
            d_ = c["first"] - BF
            col = ("var(--up)" if d_ > 0.02 else "var(--dn)" if d_ < -0.02
                   else "var(--ink2)")
            cells += (f'<td class="n" style="color:{col}"><b>{pc(c["first"],0)}</b>'
                      f'<br><span style="font-size:10px;color:var(--ink3)">'
                      f'n={c["n"]:,}</span></td>')
    gb += f'<tr><td class="sym">5m {LAB[i]}</td>{cells}</tr>'

ah = "".join(f"""<tr><td class="sym">{r['rng']}<span class="q"> · {r['label'].split(' · ')[1]}</span></td>
  <td class="n">{r['n']:,}</td><td class="n pcell">{bar(r['first'], BF)}</td>
  {liftc(r['flift'])}<td class="n">{pc(r['rate'])}</td><td class="n">{pc(r['down'])}</td>
  <td class="n">{pc(r['h1'])}</td><td class="n">{pc(r['h2'])}</td>
  <td class="n">{sg(r['med_peak'])}</td><td class="n">{vd(r['verdict'])}</td></tr>""" for r in AX)

best = max(CF, key=lambda r: r["first"])
wrst = min(CF, key=lambda r: r["first"])
spread = best["first"] - wrst["first"]

HTML = f"""<title>{TITLE}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap">
<style>
STYLE_BLOCK
</style>
<div class="wrap">
<header>
  <p class="eyebrow">market-intel · configurations</p>
  <h1>{TITLE}<span class="wk">{FROM:%b %-d, %Y} – {TO:%b %-d, %Y} · {D['days']} days ·
  {D['n']:,} spikes · {D['tokens']} tokens</span></h1>
  <p class="sub">The two volume readings as <b>bands</b> rather than a single
  floor. Four bands on each make a sixteen-cell grid; ten configurations cover
  its populated part — four where both readings match, three where the 5m runs
  ahead of the 1m, two where the 1m runs ahead of the 5m, and the production
  setting as a control. The net was dropped to <b>50×</b> so the bands below the
  usual floor could be measured at all.</p>
  <div class="cond">
    <span>5m = vol ÷ vol[1]</span><span>1m = vol ÷ SMA(10)</span>
    <span>both ≥ 50×</span><span>spike volume ≥ ${D['min_qv']:,.0f}</span>
    <span>no stablecoins</span><span>no top-50 by market cap</span>
    <span>target: peak ≥ +{D['thr']*100:.0f}% before −{D['thr']*100:.0f}%</span>
  </div>
</header>

<div class="stats">
  <div class="stat"><b>{D['n']:,}</b><i>spikes examined</i></div>
  <div class="stat"><b>{pc(BF)}</b><i>base: +5% before −5%</i></div>
  <div class="stat"><b>{pc(spread,1)}</b><i>best-to-worst spread</i></div>
  <div class="stat"><b>p&nbsp;=&nbsp;{T['first']['p']:.2f}</b><i>that spread is chance</i></div>
  <div class="stat"><b>{pc(BD)}</b><i>base: touched −5%</i></div>
  <div class="stat"><b>p&nbsp;=&nbsp;{T['down']['p']:.3f}</b><i>downside differs</i></div>
</div>

<p class="note"><b>The finding is that there is no finding — on the upside.</b>
All {T['first']['cells']} cells with enough rows to measure are consistent with a
single underlying rate: χ²&nbsp;=&nbsp;{T['first']['chi2']:.1f} on
{T['first']['dof']} degrees of freedom, <b>p&nbsp;=&nbsp;{T['first']['p']:.2f}</b>.
The best configuration reaches +5% first {pc(best['first'])} of the time and the
worst {pc(wrst['first'])}, a spread of {pc(spread,1)} — which is about what
{len(CF)} draws from the same {pc(BF)} coin would produce anyway. Not one of the
nine genuine tests survives a multiple-testing correction, and the two readings'
magnitudes carry no usable information about whether the move goes your way.</p>

<p class="note"><b>The same grid IS significant on the downside.</b> Run the
identical test against “touched −5%” and it comes back
χ²&nbsp;=&nbsp;{T['down']['chi2']:.1f}, <b>p&nbsp;=&nbsp;{T['down']['p']:.3f}</b>.
So the configuration you choose does change something — it changes <i>how much
the thing moves against you</i>, not how often it moves for you. That is the
same shape as everything else in this project: the readings select volatility,
and volatility is symmetric.</p>

<div class="whead"><h2>The whole grid</h2>
<span class="qual">+5% before −5% · base {pc(BF)}</span></div>
<p class="lead">Every cell, thin ones included and marked as such. Blue is more
than two points above the base rate, red more than two points below. Read it as a
field of noise rather than a map — that is what the χ² above says it is.</p>
<div class="tscroll"><table><thead><tr><th></th>{gh}</tr></thead>
<tbody>{gb}</tbody></table></div>
<p class="note"><b>Why the top-right corner is empty.</b> Divide the two
readings and almost everything cancels:
<b>5m ÷ 1m = mean(v[1..10]) ÷ v[1]</b>. The gap between them is a statement about
the single minute <i>before</i> the spike and nothing else. And since that minute
is itself one of the ten in the average, <b>1m ÷ 5m can never exceed 10</b> — so
“a modest 5m reading with an enormous 1m reading” is not rare, it is close to
arithmetically impossible. That is a property of the two formulas, not of the
market, and it is worth knowing before designing any condition that leans on the
difference between them.</p>

{''.join(fams)}

<div class="whead"><h2>Cold start or warm start</h2>
<span class="qual">the same axis, measured directly</span></div>
<p class="lead">If the only thing separating the two readings is the previous
bar, then the ratio between them measures that directly — and it is a more
sensitive test than the band cells, because it uses every spike instead of
splitting them into corners. Below 1× the preceding minute was busier than the
ten before it; above 1× it was quieter.</p>
<div class="tscroll"><table><thead>
<tr><th>5m ÷ 1m</th><th>n</th><th>+5% first</th><th>lift</th><th>touched +5%</th>
<th>touched −5%</th><th>1st half</th><th>2nd half</th><th>median peak</th>
<th>verdict</th></tr></thead><tbody>{ah}</tbody></table></div>
<p class="note"><b>This was the one I expected to show something, and it does
not.</b> The reasoning was sound — a spike out of a dead minute is a different
event from the second leg of something already building — but across
{D['n']:,} spikes the range is {pc(min(r['first'] for r in AX))} to
{pc(max(r['first'] for r in AX))}, and nothing survives correction. If anything
the sign runs the wrong way: the <i>colder</i> the start, the slightly worse the
outcome, which is the opposite of the isolated-breakout story.</p>

<div class="whead"><h2>What this says about the 100× floor</h2></div>
<p class="note"><b>The threshold has never been the thing that mattered.</b>
Spikes with both readings between <b>50× and 100×</b> — a band no page in this
project has ever scanned — reach +5% first <b>{pc(T['floor']['lo'])}</b> of the
time across {T['floor']['lo_n']:,} of them. Spikes with both readings at
<b>100× or more</b> reach it <b>{pc(T['floor']['hi'])}</b> of the time across
{T['floor']['hi_n']:,}. The difference is
{abs(T['floor']['hi']-T['floor']['lo'])*100:.1f} points,
<b>p&nbsp;=&nbsp;{T['floor']['p']:.2f}</b>. There is no threshold effect at 100×,
and there is no trend either: regressed against the log of the 1m reading the
target moves {T['r1_first']['slope']*100:+.1f} points per tenfold increase
(p&nbsp;=&nbsp;{T['r1_first']['p']:.2f}), and against the 5m reading
{T['r5_first']['slope']*100:+.1f} points (p&nbsp;=&nbsp;{T['r5_first']['p']:.2f}).
Practically: <b>lowering the floor to 50× would roughly double the number of
candidates at no measurable cost in quality</b> — which is worth having for
frequency, even though it is not an edge.</p>

<p class="note"><b>Where this leaves the search.</b> Three pages now agree from
different directions. The daily pages showed the spike bar's own behaviour barely
correlates with what follows; the year of slices found only three conditions that
survive correction, and none of them combinable; this one finds that the spike
<i>magnitude</i> — the number the whole system is built on — does not separate
winners from losers at all. What has moved the target so far is <i>when</i> and
<i>in what company</i> a spike arrives (late on a busy day, outside 00:00–01:59,
not a Saturday), never <i>how big</i> it is. The next thing worth testing is
therefore not another cut of the spike itself but the state of the token going
in — where price sits against its own recent range, whether it has a spot
listing, how long since its last spike.</p>

<footer>Generated {gen} from Binance USDT-M 1-minute klines — {D['n']:,} spikes at 50×
or more with at least ${D['min_qv']:,.0f} in the spike bar, across {D['days']} UTC days and
{D['tokens']} tokens. Outcomes measured from the mid of the 1-minute candle after the
spike, starting at the bar after that, over the following 24 hours — the same convention
as the daily pages. Halves split at {D['cut']}: {D['h1n']:,} spikes before,
{D['h2n']:,} after. Corrections are Benjamini–Hochberg at a 10% false-discovery rate over
the nine genuine tests; the production setting is a reference line, not a tenth
hypothesis.</footer>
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
print(f"{len(CF)} configs, {len(AX)} ratio bands, "
      f"{sum(1 for r in CF if r['verdict'] != 'none')} verdicts")
