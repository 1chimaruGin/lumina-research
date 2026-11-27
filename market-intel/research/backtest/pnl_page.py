#!/usr/bin/env python3
"""
Render the P&L simulation.

    python pnl_page.py pnl spikes-pnl
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from _page_style import STYLE                                  # noqa: E402

SRC = sys.argv[1] if len(sys.argv) > 1 else "pnl"
DEST = sys.argv[2] if len(sys.argv) > 2 else "spikes-pnl"
TITLE = sys.argv[3] if len(sys.argv) > 3 else "What each configuration pays"
D = json.loads((OUT_DIR / f"{SRC}.json").read_text())
CF, VO, AN, R = D["configs"], D["vols"], D["anchors"], D["rules"]
STAKE, SL, TOP = D["stake"], D["sl"], D["top"]
gen = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
FROM = datetime.strptime(D["from"], "%Y-%m-%d")
TO = datetime.strptime(D["to"], "%Y-%m-%d")
PROD = next(r for r in CF if r["id"] == "D")
IMPL = [k for k in R if k != "PEAK"]


def pc(v, s=1):
    return "—" if v is None or v != v else f"{v*100:.{s}f}%"


def sg(v, s=1):
    return "—" if v is None or v != v else f"{v*100:+.{s}f}%"


def usd(v, sign=True):
    if v is None or v != v:
        return "—"
    s = "+" if v >= 0 and sign else "−" if v < 0 else ""
    return f'{s}${abs(v):,.0f}'


def money(v):
    c = "up" if v > 0 else "dn" if v < 0 else ""
    return f'<td class="n {c}">{usd(v)}</td>'


def bar(v, ref):
    w = min(100, 100*abs(v)/ref) if ref else 0
    k = "g" if v >= 0 else "r"
    return (f'<span class="n">{usd(v)}</span>'
            f'<span class="pb {k}"><i style="width:{w:.0f}%"></i></span>')


MX = max(abs(r["rules"]["PEAK"]["total"]) for r in CF)
HEAD = ("<tr><th>Configuration</th><th>trades</th><th>per day</th>"
        + "".join(f"<th>{'sell the peak' if k == 'PEAK' else k.replace('TP', 'TP +')+'%' if k.startswith('TP') else 'hold to +24h'}</th>"
                  for k in R) + "</tr>")


def prow(r, nm=None):
    cl = ' class="baseline"' if r.get("control") else ""
    name = nm or (f'<b>{r["id"]}</b> <span class="q">{r["label"]}</span>'
                  if r.get("id") else r["label"])
    cells = ""
    for k in R:
        t = r["rules"][k]["total"]
        cells += (f'<td class="n pcell">{bar(t, MX)}</td>' if k == "PEAK"
                  else money(t))
    return (f'<tr{cl}><td class="sym">{name}</td><td class="n">{r["n"]:,}</td>'
            f'<td class="n">{r["per_day"]:.1f}</td>{cells}</tr>')


cfg_rows = "".join(prow(r) for r in CF)
vol_rows = "".join(prow(r, nm=r["label"]) for r in VO)
anc_rows = "".join(prow(r, nm=r["label"]) for r in AN)

PHEAD = ("<tr><th>Configuration</th><th>trades</th><th>stopped first</th>"
         "<th>≥+10%</th><th>≥+20%</th><th>≥+30%</th><th>≥+40%</th>"
         "<th>best trade</th><th>peak · mean</th><th>peak · win</th>"
         "<th>worst drawdown</th><th>2nd half</th></tr>")
prof = "".join(f"""<tr>
  <td class="sym"><b>{r['id']}</b> <span class="q">{r['label']}</span></td>
  <td class="n">{r['n']:,}</td><td class="n">{pc(r['stopped'])}</td>
  <td class="n">{pc(r['big']['p10'])}</td><td class="n">{pc(r['big']['p20'])}</td>
  <td class="n">{pc(r['big']['p30'])}</td><td class="n">{pc(r['big']['p40'])}</td>
  <td class="n up">{sg(r['rules']['PEAK']['best'],0)}</td>
  <td class="n">{sg(r['rules']['PEAK']['mean'],2)}</td>
  <td class="n">{pc(r['rules']['PEAK']['win'])}</td>
  <td class="n dn">{usd(r['rules']['PEAK']['mdd'])}</td>
  <td class="n">{usd(r['rules']['PEAK']['tot_h2'])}</td></tr>""" for r in CF)

sens = "".join(
    f'<tr{" class=\"baseline\"" if s["cost"] == D["cost"] else ""}>'
    f'<td class="sym">{s["cost"]*1e4:.0f} bp{" · assumed here" if s["cost"] == D["cost"] else ""}</td>'
    + "".join(money(s["tot"][k]) for k in R) + "</tr>" for s in D["sens"])

be = "".join(f'<tr><td class="sym">{k}</td>'
             f'<td class="n">{sg(PROD["rules"][k]["mean"], 3)}</td>'
             f'<td class="n {"up" if PROD["rules"][k]["be"]*1e4 > 20 else "dn"}">'
             f'{PROD["rules"][k]["be"]*1e4:,.0f} bp</td>'
             f'<td class="n">{usd(PROD["rules"][k]["total"])}</td></tr>' for k in R)

bestimpl = max(CF, key=lambda r: max(r["rules"][k]["total"] for k in IMPL))
bi_k = max(IMPL, key=lambda k: bestimpl["rules"][k]["total"])
ratio = PROD["rules"]["PEAK"]["total"] / max(bestimpl["rules"][bi_k]["total"], 1)

HTML = f"""<title>{TITLE}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap">
<style>
STYLE_BLOCK
</style>
<div class="wrap">
<header>
  <p class="eyebrow">market-intel · simulation</p>
  <h1>{TITLE}<span class="wk">{FROM:%b %-d, %Y} – {TO:%b %-d, %Y} · {D['days']} days ·
  top {TOP}/day · stop −{SL*100:.0f}% · ${STAKE:,.0f} a trade</span></h1>
  <p class="sub">Hit rates hide the thing that pays. A configuration that reaches
  +5% only a third of the time can still win outright if its winners run to +40%
  while its losers are all cut at −5%, and no table of percentages will show
  that. So this one trades them: every day, each configuration takes its top
  {TOP} spikes by the 1m reading, enters at the reference price, and stops out
  at −{SL*100:.0f}%.</p>
  <div class="cond">
    <span>top {TOP} per day</span><span>stop −{SL*100:.0f}%</span>
    <span>${STAKE:,.0f} flat per trade</span>
    <span>round-trip cost {D['cost']*1e4:.0f} bp</span>
    <span>{D['days']} days</span>
  </div>
</header>

<div class="stats">
  <div class="stat"><b>{usd(PROD['rules']['PEAK']['total'])}</b><i>if you sell the peak</i></div>
  <div class="stat"><b>{usd(max(PROD['rules'][k]['total'] for k in IMPL))}</b><i>best rule you could follow</i></div>
  <div class="stat"><b>{ratio:.0f}×</b><i>the gap between them</i></div>
  <div class="stat"><b>{pc(PROD['stopped'])}</b><i>stopped before the peak</i></div>
  <div class="stat"><b>{PROD['peak_med']:.0f} min</b><i>median time to the peak</i></div>
  <div class="stat"><b>{PROD['rules']['TP20']['be']*1e4:.0f} bp</b><i>where TP+20% breaks even</i></div>
</div>

<p class="note"><b>What makes this exact rather than a guess.</b> The scan stores
<b>worst&nbsp;before&nbsp;peak</b> — the lowest low reached <i>before</i> the
high. So whether the stop was hit on the way up is a fact in the data, not an
assumption about ordering. A trade whose drawdown came <i>after</i> its high was
never stopped on the way there, and is not scored as if it were. That single
column is the difference between this and the usual backtest, which quietly lets
you sell a high you would have been stopped out well before reaching.</p>

<div class="whead"><h2>Total profit, by exit rule</h2>
<span class="qual">${STAKE:,.0f} flat stakes · {D['days']} days</span></div>
<p class="lead"><b>Sell the peak</b> means the stop at −{SL*100:.0f}%, and
otherwise the exact high of the next 24 hours. It is unknowable in advance — it
is the ceiling, not a strategy. <b>TP</b> means the stop, else the first touch of
that level, else the +24h close. <b>Hold to +24h</b> is the stop, else the close.
Every figure is after {D['cost']*1e4:.0f} basis points of round-trip cost.</p>
<div class="tscroll"><table><thead>{HEAD}</thead><tbody>{cfg_rows}</tbody></table></div>

<p class="note"><b>You were right about the shape, and it does not survive the
exit.</b> Selling the peak, every configuration makes money — from
{usd(min(r['rules']['PEAK']['total'] for r in CF))} to
{usd(max(r['rules']['PEAK']['total'] for r in CF))} on ${STAKE:,.0f} stakes over
a year, because the asymmetry you described is real: the stop caps the left tail
at −{SL*100:.0f}% and only <b>{pc(PROD['stopped'])}</b> of trades are stopped
before their high, so the +10s, +20s and +40s are collected almost undisturbed.
The best single trade in the production universe returned
<b>{sg(PROD['rules']['PEAK']['best'], 0)}</b>.
<br><br>Then apply any rule you could actually follow, and all of it goes.
Across every configuration and every implementable exit the totals sit between
{usd(min(r['rules'][k]['total'] for r in CF for k in IMPL))} and
{usd(max(r['rules'][k]['total'] for r in CF for k in IMPL))} — on roughly
{PROD['n']*STAKE/1000:,.0f}&nbsp;thousand dollars of turnover. That is not a
small edge; it is nothing, with a sign that changes depending on which
configuration you happened to pick.</p>

<div class="whead"><h2>What the trades look like</h2></div>
<p class="lead">The same configurations, described rather than totalled. “Stopped
first” is the share whose −{SL*100:.0f}% came before their high. “Worst drawdown”
is the deepest peak-to-trough of the flat-stake equity curve under the
sell-the-peak rule.</p>
<div class="tscroll"><table><thead>{PHEAD}</thead><tbody>{prof}</tbody></table></div>

<div class="whead"><h2>By spike volume</h2></div>
<p class="lead">The same simulation over the five volume bands, since volume was
the one variable that moved the target.</p>
<div class="tscroll"><table><thead>{HEAD}</thead><tbody>{vol_rows}{anc_rows}</tbody></table></div>

<div class="whead"><h2>Why the gap is so large</h2></div>
<p class="note"><b>The peak is real, late, and concentrated.</b> Three numbers
between them explain the whole thing.
<br><br><b>It arrives at a median of {PROD['peak_med']:.0f} minutes</b> — eight
hours after entry — but {pc(PROD['peak_fast'],0)} of trades peak within
<i>five</i> minutes and only {pc(PROD['peak_hour'],0)} within the hour. There is
no holding period that fits both, which is exactly why every fixed rule
underperforms the ceiling by so much.
<br><br><b>It is concentrated.</b> The top 5% of trades supply
{pc(PROD['rules']['PEAK']['conc'],0)} of the sell-the-peak profit. Take out the
best {max(1, int(0.01*PROD['n']))} trades of {PROD['n']:,} and most of the year
is gone — so the result is not a broad edge but a handful of outliers you must
be holding, and still holding at the right minute.
<br><br><b>And the big moves are rarer than the headline suggests.</b> In the
production universe {pc(PROD['big']['p10'])} of trades reach +10%,
{pc(PROD['big']['p20'])} reach +20%, {pc(PROD['big']['p30'])} reach +30% and
{pc(PROD['big']['p40'])} reach +40%. A take-profit at +40% collects on fewer than
one trade in fifty, which is not enough to carry the other forty-nine at
−{SL*100:.0f}%.</p>

<div class="whead"><h2>Costs decide it</h2>
<span class="qual">production universe · {D['n_anchor']:,} trades</span></div>
<p class="lead">Every figure above assumes {D['cost']*1e4:.0f} basis points round
trip. Two taker fills on Binance are 10&nbsp;bp before any slippage at all, and
these are tokens whose busiest minute of the day traded a few hundred thousand
dollars. This table is the same trades at five different assumptions.</p>
<div class="tscroll"><table><thead>{HEAD.replace('<th>Configuration</th><th>trades</th><th>per day</th>', '<th>Round-trip cost</th>')}</thead>
<tbody>{sens}</tbody></table></div>
<div class="tscroll"><table><thead>
<tr><th>Exit rule</th><th>mean per trade</th><th>breaks even at</th>
<th>net at {D['cost']*1e4:.0f} bp</th></tr></thead><tbody>{be}</tbody></table></div>
<p class="note"><b>This is the sentence that matters.</b> Selling the peak
survives a round-trip cost of
<b>{PROD['rules']['PEAK']['be']*1e4:,.0f} basis points</b> — more than five
percent — and would still be worth running at almost any realistic friction.
Every rule you could actually execute breaks even between
<b>{min(PROD['rules'][k]['be'] for k in IMPL)*1e4:.0f} and
{max(PROD['rules'][k]['be'] for k in IMPL)*1e4:.0f} basis points</b>. Two taker
fills alone are ten. There is no room left for slippage, funding, or a single
bad fill on an illiquid name — and on the evidence of the volume page, these are
frequently very illiquid names.</p>

<p class="note"><b>So: how much does each configuration obtain?</b> Between
{usd(min(r['rules']['PEAK']['total'] for r in CF))} and
{usd(max(r['rules']['PEAK']['total'] for r in CF))} a year on ${STAKE:,.0f}
stakes if you can sell the high, and approximately zero otherwise — and the
spread <i>between</i> configurations under the realistic rules
({usd(min(r['rules'][k]['total'] for r in CF for k in IMPL))} to
{usd(max(r['rules'][k]['total'] for r in CF for k in IMPL))}) is smaller than the
cost assumption used to produce it. Which means the configuration is not the
lever. The selection already works — it puts you in front of a
{sg(PROD['rules']['PEAK']['best'], 0)} move and caps your loss at
−{SL*100:.0f}% while doing it. <b>The exit is the unsolved part</b>, and it is
where the next work belongs: not another cut of the entry, but a rule that gets
a real share of a peak arriving anywhere between minute one and minute
1,440.</p>

<footer>Generated {gen} from Binance USDT-M 1-minute klines. Entry is the mid of the
1-minute candle after the spike; the measurement window starts at the bar after that and
runs 24 hours, matching the other pages. Stops are assumed to fill exactly at
−{SL*100:.0f}%, which flatters every result — real fills gap through. Take-profit rules
are scored conservatively: where both the stop and the target lie before the peak their
order is not recorded in the data, so the trade is counted as stopped; those cases are
under 2% of trades in every configuration. Halves split at {D['cut']}.</footer>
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
print(f"{len(CF)} configs, {len(VO)} volume bands, {len(R)} exit rules")
