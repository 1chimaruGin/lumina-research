#!/usr/bin/env python3
"""
Render the volume-band comparison and its cross with the ten configurations.

    python volume_page.py volume spikes-volume
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from _page_style import STYLE                                  # noqa: E402

SRC = sys.argv[1] if len(sys.argv) > 1 else "volume"
DEST = sys.argv[2] if len(sys.argv) > 2 else "spikes-volume"
TITLE = sys.argv[3] if len(sys.argv) > 3 else "Spike volume, band by band"
D = json.loads((OUT_DIR / f"{SRC}.json").read_text())
T, B, S, X = D["tests"], D["bands"], D["subs"], D["cross"]
BF, BR, BD = D["base_first"], D["base"], D["base_down"]
VL = D["vl"]
gen = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
FROM = datetime.strptime(D["from"], "%Y-%m-%d")
TO = datetime.strptime(D["to"], "%Y-%m-%d")


def pc(v, s=1):
    return "—" if v is None or v != v else f"{v*100:.{s}f}%"


def sg(v, s=1):
    return "—" if v is None or v != v else f"{v*100:+.{s}f}%"


def usd(v):
    for u, x in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(v) >= u:
            return f"${v/u:,.1f}{x}"
    return f"${v:,.0f}"


def bar(v, ref, kind="g"):
    w = min(100, 100*v/(2*ref)) if ref else 0
    return (f'<span class="n">{pc(v)}</span>'
            f'<span class="pb {kind}"><i style="width:{w:.0f}%"></i></span>')


def vd(k):
    return f'<span class="vd vd-{k}">{ {"keep": "keep", "drop": "drop", "none": "—"}[k] }</span>'


def liftc(l):
    c = "up" if l > 1.05 else "dn" if l < 0.95 else ""
    return f'<td class="n {c}">{l:.2f}×</td>'


def pv(p):
    return "&lt;&#8202;0.001" if p < 0.001 else f"{p:.3f}"


HEAD = ("<tr><th>Band</th><th>n</th><th>median bar</th><th>+5% first</th>"
        "<th>lift</th><th>95% CI</th><th>touched +5%</th><th>touched −5%</th>"
        "<th>gap</th><th>1st half</th><th>2nd half</th><th>median peak</th>"
        "<th>verdict</th></tr>")


def brow(r, verdict=True):
    e = r["edge"]
    return f"""<tr>
      <td class="sym">{r['label']}</td><td class="n">{r['n']:,}</td>
      <td class="n">{usd(r['med_qv'])}</td>
      <td class="n pcell">{bar(r['first'], BF)}</td>
      {liftc(r['flift'])}
      <td class="n">{pc(r['lo'],0)}–{pc(r['hi'],0)}</td>
      <td class="n">{pc(r['rate'])}</td><td class="n">{pc(r['down'])}</td>
      <td class="n {'up' if e > 0 else 'dn'}">{sg(e)}</td>
      <td class="n">{pc(r['h1'])}</td><td class="n">{pc(r['h2'])}</td>
      <td class="n">{sg(r['med_peak'])}</td>
      <td class="n">{vd(r['verdict']) if verdict else '—'}</td></tr>"""


bands = "".join(brow(r) for r in B)
subs = "".join(f"""<tr><td class="sym">{r['label']}</td><td class="n">{r['n']:,}</td>
  <td class="n">{usd(r['med_qv'])}</td><td class="n pcell">{bar(r['first'], BF)}</td>
  {liftc(r['flift'])}<td class="n">{pc(r['rate'])}</td><td class="n">{pc(r['down'])}</td>
  <td class="n {'up' if r['edge'] > 0 else 'dn'}">{sg(r['edge'])}</td>
  <td class="n">{sg(r['med_peak'])}</td></tr>""" for r in S)

xh = "".join(f"<th>{v}</th>" for v in VL)
xb = ""
for row in X:
    cells = ""
    for c in row["cells"]:
        if c["n"] == 0:
            cells += '<td class="n" style="color:var(--ink3)">—</td>'
        elif c["thin"]:
            cells += (f'<td class="n" style="color:var(--ink3)">{pc(c["first"],0)}'
                      f'<br><span style="font-size:10px">n={c["n"]} · thin</span></td>')
        else:
            dd = c["first"] - BF
            col = ("var(--up)" if dd > 0.02 else "var(--dn)" if dd < -0.02
                   else "var(--ink2)")
            cells += (f'<td class="n" style="color:{col}"><b>{pc(c["first"],0)}</b>'
                      f'<br><span style="font-size:10px;color:var(--ink3)">'
                      f'n={c["n"]:,}</span></td>')
    xb += (f'<tr><td class="sym"><b>{row["id"]}</b> <span class="q">'
           f'{row["label"]}</span></td>{cells}'
           f'<td class="n">{pc(row["row"]["first"])}</td></tr>')

wit = "".join(
    f'<tr><td class="sym">{v}</td>'
    f'<td class="n">{r["cells"] if r else "—"}</td>'
    f'<td class="n">{r["chi2"]:.2f}</td><td class="n">{r["dof"]}</td>'
    f'<td class="n {"up" if r["p"] < 0.05 else ""}">{pv(r["p"])}</td>'
    f'<td class="n">{pc(r["lo"],0)} – {pc(r["hi"],0)}</td>'
    f'<td class="n">{vd("keep" if r["p"] < 0.05 else "none")}</td></tr>'
    for v, r in T["within"].items() if r)

lo_, hi_ = B[0], B[-1]
SEQ = " → ".join(pc(r["first"], 1) for r in S + B[1:])
subf = S[0]["first"]

HTML = f"""<title>{TITLE}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap">
<style>
STYLE_BLOCK
</style>
<div class="wrap">
<header>
  <p class="eyebrow">market-intel · volume bands</p>
  <h1>{TITLE}<span class="wk">{FROM:%b %-d, %Y} – {TO:%b %-d, %Y} · {D['days']} days ·
  {D['n']:,} spikes · {D['tokens']} tokens</span></h1>
  <p class="sub">The dollar volume of the spike minute, in five bands, and then
  crossed with the ten reading configurations. The volume floor is <b>removed
  entirely</b> — every page before this one cut the sample at $300,000 without
  ever checking what was being discarded, and the first band exists to answer
  that. It takes the sample from eight thousand spikes to <b>eighty-three
  thousand</b>.</p>
  <div class="cond">
    <span>5m = vol ÷ vol[1] ≥ 50×</span><span>1m = vol ÷ SMA(10) ≥ 50×</span>
    <span>no volume floor</span>
    <span>no stablecoins</span><span>no top-50 by market cap</span>
    <span>target: peak ≥ +{D['thr']*100:.0f}% before −{D['thr']*100:.0f}%</span>
  </div>
</header>

<div class="stats">
  <div class="stat"><b>{D['n']:,}</b><i>spikes examined</i></div>
  <div class="stat"><b>{pc(BF)}</b><i>base: +5% before −5%</i></div>
  <div class="stat"><b>{pc(S[0]['first'])} → {pc(B[-1]['first'])}</b><i>lowest to highest band</i></div>
  <div class="stat"><b>{T['volume']['chi2']:.0f}</b><i>χ² on volume · 4 df</i></div>
  <div class="stat"><b>{pc(BD)}</b><i>base: touched −5%</i></div>
  <div class="stat"><b>{sg(B[0]['edge'])} → {sg(B[-1]['edge'])}</b><i>gap, low to high band</i></div>
</div>

<p class="note"><b>Volume is the first thing in this project that actually
does something.</b> Across nine bands the target climbs from
<b>{pc(S[0]['first'])}</b> at under $10,000 to <b>{pc(B[-1]['first'])}</b> above
$1.5&nbsp;million — {SEQ} — near enough monotone, with one 0.1-point dip at the
$300K boundary and a tie between the two middle bands, and no real reversal
anywhere.
χ²&nbsp;=&nbsp;{T['volume']['chi2']:.0f} on {T['volume']['dof']} degrees of
freedom, p&nbsp;=&nbsp;{T['volume']['p']:.0e} — against the reading
magnitudes, which on the same data could not be separated from a single rate at
all. Regressed on the log of spike volume the target gains
<b>{T['trend_first']['slope']*100:+.1f} points per tenfold increase</b>
(p&nbsp;{'&lt;&#8202;0.001' if T['trend_first']['p'] < 0.001 else f"= {T['trend_first']['p']:.3f}"}).</p>

<p class="note"><b>And now the control, which takes most of it back.</b> The
−5% rate climbs faster than the +5% rate does. At the bottom band a spike
touches +5% {pc(lo_['rate'])} of the time and −5% {pc(lo_['down'])} — a gap of
<b>{sg(lo_['edge'])}</b> in your favour. At the top band it is
{pc(hi_['rate'])} against {pc(hi_['down'])}, a gap of
<b>{sg(hi_['edge'])}</b>, against you. So bigger spike volume does make the
+5% more likely to arrive <i>first</i>, but it makes the whole thing move more
in both directions, and past about $800K the symmetry tips the wrong way. Which
of the two numbers matters depends entirely on whether you are holding through
the drawdown or stopping out in it.</p>

<div class="whead"><h2>The five bands</h2>
<span class="qual">{sum(1 for r in B if r['verdict'] == 'keep')} keep ·
{sum(1 for r in B if r['verdict'] == 'drop')} drop</span></div>
<p class="lead">Ranked, as everywhere else, on reaching +5% before falling 5%.
“Gap” is the touch rate up minus the touch rate down — the volatility control.
Both halves of the year are shown; every band here holds its sign in both.</p>
<div class="tscroll"><table><thead>{HEAD}</thead><tbody>{bands}</tbody></table></div>

<div class="whead"><h2>Inside the bottom band</h2>
<span class="qual">{B[0]['n']:,} spikes · {B[0]['share']*100:.0f}% of everything</span></div>
<p class="lead">$0–300K is not one population. It holds nine spikes in ten, and
its median spike bar is <b>{usd(B[0]['med_qv'])}</b> — so it is split again
here. The climb is already fully visible inside it, which is the strongest
evidence that this is a real gradient and not a band boundary artefact.</p>
<div class="tscroll"><table><thead>
<tr><th>Band</th><th>n</th><th>median bar</th><th>+5% first</th><th>lift</th>
<th>touched +5%</th><th>touched −5%</th><th>gap</th><th>median peak</th></tr>
</thead><tbody>{subs}</tbody></table></div>
<p class="note"><b>Read the median bar column before getting excited about
frequency.</b> Sixteen thousand of these spikes happen in a minute that traded
under $10,000 in total. A 100× volume reading on a $4,000 minute is a real
arithmetic fact about a market nobody is in — you cannot put meaningful size
into it, and the {pc(S[0]['first'])} it delivers is the worst on the page
anyway. The usable part of the gradient starts around <b>$50–100K</b>, which is
still well below the $300K floor every previous page used.</p>

<div class="whead"><h2>Volume × configuration</h2>
<span class="qual">9 configurations × 5 bands</span></div>
<p class="lead">The cross you asked for. Cells under 80 spikes are greyed and
labelled thin. The right-hand column is the configuration's overall rate,
ignoring volume — and the gap between that column and the row beside it is the
whole point of the section below.</p>
<div class="tscroll"><table><thead><tr><th>Configuration</th>{xh}
<th>all volumes</th></tr></thead><tbody>{xb}</tbody></table></div>

<p class="note"><b>The configuration effect is volume wearing a disguise.</b>
Test the nine configurations against each other and it looks real:
χ²&nbsp;=&nbsp;{T['config']['chi2']:.1f} on {T['config']['dof']} df,
p&nbsp;=&nbsp;{T['config']['p']:.0e}. Then test them <i>within</i> each volume
band and it is gone in all five. The configurations do not hold equal volume
mixes — “both 1,000×+” is far more likely to be a million-dollar minute than
“both 50–100×” is — so comparing them without holding volume fixed compares
their volume mixes. This is worth stating plainly because it is the kind of
result that would have shipped as a finding: the marginal test is significant at
p&nbsp;=&nbsp;{T['config']['p']:.0e} and it means nothing.</p>

<div class="tscroll"><table><thead>
<tr><th>Within band</th><th>configs</th><th>χ²</th><th>df</th><th>p</th>
<th>range across configs</th><th>signal</th></tr></thead>
<tbody>{wit}</tbody></table></div>
<p class="hint">The one row near the line is $1.5M+ at p&nbsp;=&nbsp;0.05 on five
configurations — which, after five tests, is what you expect to see once by
chance. It is not carried forward as a finding.</p>

<p class="note"><b>Where this leaves things.</b> Spike volume is the first
variable measured in this project with a large, monotone, out-of-sample-stable
effect on the target — and it is the one nobody was testing, because it had been
fixed as a filter from the start. But it buys its lift by selecting bigger
moves in both directions, so it raises the odds of reaching +5% first while
raising the odds of a 5% hole even faster. Combined with the previous page, the
picture is consistent: <b>the readings choose nothing, volume chooses
volatility, and the only conditions that have improved the ordered target
without also worsening the downside are contextual</b> — a spike arriving late
on an already-busy day, outside the 00:00–01:59 dead zone, not on a Saturday.</p>

<footer>Generated {gen} from Binance USDT-M 1-minute klines — {D['n']:,} spikes with both
readings at 50× or more and <b>no volume floor</b>, across {D['days']} UTC days and
{D['tokens']} tokens. Outcomes measured from the mid of the 1-minute candle after the
spike, starting at the bar after that, over the following 24 hours. Halves split at
{D['cut']}: {D['h1n']:,} spikes before, {D['h2n']:,} after. Band corrections are
Benjamini–Hochberg at a 10% false-discovery rate; χ² tests use cells of 80 spikes or
more.</footer>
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
print(f"{len(B)} bands, {len(S)} sub-bands, {len(X)}x{len(VL)} cross")
