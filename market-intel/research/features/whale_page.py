#!/usr/bin/env python3
"""Render the whale / crowd trade-level study."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from _page_style import STYLE                                  # noqa: E402

D = json.loads((OUT_DIR / "whale_experiments.json").read_text())
X = json.loads((OUT_DIR / "whale_classes.json").read_text())
gen = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
TITLE = "Whales or the crowd"
BB, BF, BD = D["base_big"], D["base_first"], D["base_down"]


def pc(v, s=1):
    return "—" if v is None or v != v else f"{v*100:.{s}f}%"


def sg(v, s=2):
    return "—" if v is None or v != v else f"{v*100:+.{s}f}%"


def cls(v):
    return "up" if v and v > 0 else "dn" if v and v < 0 else ""


def verdict(r):
    if not r["sig"]:
        return '<span class="vd vd-none">not significant</span>'
    if not r["robust"]:
        return '<span class="vd vd-none">not robust</span>'
    return {"better": '<span class="vd vd-keep">higher peak, no extra risk</span>',
            "bigger-riskier": '<span class="vd vd-drop">higher peak, deeper dips</span>',
            "volatility": '<span class="vd vd-drop">moves both ways</span>'}.get(
        r["verdict"], '<span class="vd vd-none">no reliable link</span>')


def ftable(rows, limit=None):
    body = ""
    for r in rows[:limit] if limit else rows:
        body += f"""<tr><td class="sym">{r['label']}</td><td class="n">{r['n']:,}</td>
        <td class="n {cls(r['rho'])}"><b>{r['rho']:+.3f}</b></td>
        <td class="n">{r['h1']:+.2f} / {r['h2']:+.2f}</td>
        <td class="n">{pc(r['big_top'])} <span class="q">vs {pc(r['big_bot'])}</span></td>
        <td class="n">{pc(r['first_top'])} <span class="q">vs {pc(r['first_bot'])}</span></td>
        <td class="n {'dn' if r['down_top'] - r['down_bot'] > 0.05 else ''}">{pc(r['down_top'])} <span class="q">vs {pc(r['down_bot'])}</span></td>
        <td class="n">{verdict(r)}</td></tr>"""
    return f"""<div class="tscroll"><table><thead><tr><th>Factor</th><th>n</th><th>ρ with peak</th>
    <th>1st / 2nd half</th><th>+20%: best vs worst fifth</th><th>+5% first</th><th>touched −5%</th>
    <th>verdict</th></tr></thead><tbody>{body}</tbody></table></div>"""


WHALE_KEYS = ("m_max_usd", "m_max_share", "m_top3_share", "m_big10k_share", "m_big50k_share",
              "m_bigrel_share", "m_max_is_buy", "m_big10k_buy", "m_bigrel_buy",
              "m_fills_max", "m_fills_mean", "m_max_at_cum", "m_firstbig_buy", "m_gini")
CROWD_KEYS = ("m_n", "m_small_n", "m_secs", "m_rate_vs_24h", "m_bigrel_n", "abs_s_cl", "s_rng")
PRE_KEYS = tuple(r["key"] for r in D["E1"] if r["key"].startswith("pre"))
E1 = {r["key"]: r for r in D["E1"]}
whale_rows = [E1[k] for k in WHALE_KEYS if k in E1]
crowd_rows = [E1[k] for k in CROWD_KEYS if k in E1]
pre_rows = [E1[k] for k in PRE_KEYS if k in E1]
post_rows = D["E4"]

cls_rows = "".join(f"""<tr{' class="baseline"' if r['label'] == 'all spikes' else ''}>
  <td class="sym">{r['label'].replace('   ', '&nbsp;&nbsp;&nbsp;&nbsp;↳ ')}</td>
  <td class="n">{r['n']:,}</td><td class="n">{r['tokens']}</td>
  <td class="n">{sg(r['med_peak'],1)}</td><td class="n">{pc(r['big'])}</td>
  <td class="n">{pc(r['down'],0)}</td>
  <td class="n {cls(r['mean'])}">{sg(r['mean'])}</td><td class="n">{sg(r['median'])}</td>
  <td class="n {cls(r['h1'])}">{sg(r['h1'])}</td><td class="n {cls(r['h2'])}">{sg(r['h2'])}</td>
  <td class="n">{sg(r['lo'])} – {sg(r['hi'])}</td></tr>""" for r in X["classes"])

E5 = D["E5"]
e5_rows = "".join(f"""<tr{' class="baseline"' if 'current sort' in r['label'] else ''}>
  <td class="sym">{r['label']}</td><td class="n">{r['days']}</td>
  <td class="n {'up' if r['hit']/r['random'] > 1.5 else ''}"><b>{pc(r['hit'])}</b></td>
  <td class="n">{pc(r['random'])}</td><td class="n">{r['hit']/r['random']:.1f}×</td>
  <td class="n">{'&lt; 0.002' if r['perm_p'] == 0 else f"{r['perm_p']:.3f}"}</td></tr>""" for r in E5)

sims = sorted(D["E6"] + D["E6_post15"] + D["E6_post5"],
              key=lambda r: -(r["h2"] if r["h2"] == r["h2"] else -9))
sim_rows = "".join(f"""<tr><td class="sym">{r['label']}</td><td class="n">top {100-int(r['pct']*100)}%</td>
  <td class="n">{r['trades']}</td><td class="n {cls(r['mean'])}">{sg(r['mean'])}</td>
  <td class="n">{sg(r['median'])}</td><td class="n">{pc(r['stopped'],0)}</td>
  <td class="n {cls(r['h1'])}">{sg(r['h1'])}</td><td class="n {cls(r['h2'])}"><b>{sg(r['h2'])}</b></td>
  <td class="n">{r['q_pos']} / {r['q_n']}</td></tr>""" for r in sims[:14])
B = D["base"]
best_h2 = max(r["h2"] for r in sims if r["h2"] == r["h2"])
crv = X["crv"]
cl = {r["label"].strip(): r for r in X["classes"]}
wl, cr = cl["whale-led — top-3 orders 50% or more"], cl["crowd-led — top-3 orders under 20% of the minute"]

HTML = f"""<title>{TITLE}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap">
<style>
STYLE_BLOCK
</style>
<div class="wrap">
<header>
  <p class="eyebrow">market-intel · trade-level study</p>
  <h1>{TITLE}<span class="wk">{datetime.strptime(D['from'],'%Y-%m-%d'):%b %-d, %Y} –
  {datetime.strptime(D['to'],'%Y-%m-%d'):%b %-d, %Y} · {D['n']:,} spikes · every individual order</span></h1>
  <p class="sub">The idea under test: <b>a whale or an institution fires the spike, and
  the crowd follows</b>. One-minute candles cannot see that — a minute of $500K can be
  one order or five thousand. So this reads Binance <b>aggTrades</b>: every order that
  traded in and around every spike, with its size and whether it was the buyer or the
  seller who crossed the spread. Six experiments: who fired the spike, what kind of
  spike runs, whether big money built a position beforehand, whether a crowd arrived
  afterwards, whether any of it picks the day's winner, and whether any of it trades.</p>
  <div class="cond">
    <span>5m ≥ 100×</span><span>1m ≥ 100×</span><span>spike ≥ $300,000</span>
    <span>30 GB of trades · 6,700 token-days</span>
    <span>“big” = ≥ $10K, ≥ $50K, or ≥ the token's own 99th percentile</span>
  </div>
</header>

<div class="stats">
  <div class="stat"><b>{pc(cr['n']/D['n'],0)}</b><i>spikes led by the crowd</i></div>
  <div class="stat"><b>{pc(wl['n']/D['n'],0)}</b><i>led by 3 orders or fewer</i></div>
  <div class="stat"><b>{pc(cr['big'])}</b><i>crowd-led reached +20%</i></div>
  <div class="stat"><b>{pc(wl['big'])}</b><i>whale-led reached +20%</i></div>
  <div class="stat"><b>{sg(best_h2)}</b><i>best simulated rule, 2nd half</i></div>
  <div class="stat"><b>{crv['n']}</b><i>spikes on one token (CRV)</i></div>
</div>

<p class="note"><b>The short answer: it is mostly the other way round.</b> Only
{pc(wl['n']/D['n'],0)} of spikes are dominated by a few big orders. {pc(cr['n']/D['n'],0)} are
a crowd — no three orders make up even a fifth of the minute. And the crowd-led spikes
are the ones that run: {pc(cr['big'])} reach +20% against {pc(wl['big'])} for whale-led.
The strongest trade-level link to a high peak is simply <b>how many small orders</b>
hit in the spike minute, and how many more keep arriving in the minutes after.
<br><br>What big orders do instead is <b>calm things down</b>. Whale-led spikes touch −5%
only {pc(wl['down'],0)} of the time against {pc(cr['down'],0)} for crowd-led. Whether the big
orders were buying or selling makes no difference. Neither does whether the largest
order came first, as a trigger. Big-order buying in the hour or six hours before shows
no link at all.
<br><br><b>And nothing here trades.</b> Every rule was simulated deciding at the moment of
the spike, with thresholds learned only from the previous 60 days. The best one earned
{sg(best_h2)} a trade in the second half of the year. Most were negative.</p>

<div class="whead"><h2>E1 · Who fired the spike</h2><span class="qual">the spike minute, order by order</span></div>
<p class="lead">Measures of <b>concentration</b>: how big the largest order was, how much
of the minute a few orders made up, whether they were buys, and how deep they swept the
book. <b>ρ</b> is rank correlation with peak after. <b>Robust</b> means significant after
correcting for {len(D['E1'])} tests, same sign in both halves, and still holding within
every spike-volume band <i>and</i> every volatility band.</p>
{ftable(whale_rows)}
<p class="note"><b>Big orders do not predict big peaks.</b> The share of the minute from
orders of $10K or more runs slightly the <i>wrong</i> way. The largest order's size, its
share, and its direction carry nothing.</p>

<div class="whead"><h2>E1 · The crowd</h2><span class="qual">breadth, not size</span></div>
{ftable(crowd_rows)}
<p class="note"><b>The number of orders is the signal.</b> A spike minute with many small
orders goes on to a higher peak about as reliably as a violent spike range does — the
busiest fifth reaches +20% about {pc(E1['m_small_n']['big_top'],0)} of the time, the quietest about
{pc(E1['m_small_n']['big_bot'])}. But it also touches −5% far more often. It finds tokens that
<i>move</i>, not tokens that only go up.</p>

<div class="whead"><h2>E2 · Whale-led vs crowd-led spikes</h2><span class="qual">no fitting — fixed definitions</span></div>
<p class="lead">Every spike classified by how concentrated its minute was, then traded the
same way: −5% stop, otherwise hold 24 hours, 12 bp costs. The last column is a bootstrap
95% interval for the average trade.</p>
<div class="tscroll"><table><thead><tr><th>Spike type</th><th>n</th><th>tokens</th>
<th>median peak</th><th>reached +20%</th><th>touched −5%</th><th>avg trade</th><th>median trade</th>
<th>1st half</th><th>2nd half</th><th>95% interval</th></tr></thead><tbody>{cls_rows}</tbody></table></div>
<p class="note"><b>One result looked like a find, and it is one token.</b> Whale-led spikes
on tokens with a spot market average {sg(cl['whale-led, has spot market']['mean'])} a trade,
positive in both halves, with an interval that clears zero. But
<b>{pc(crv['share_of_class'],0)} of those trades are CRV</b>. CRV had {crv['n']} qualifying spikes this
year; {pc(crv['whale_share'],0)} of them were dominated by three orders or fewer, with a median
largest order of ${crv['max_order']:,.0f}. That is one actor doing the same thing
repeatedly, not a pattern. With CRV removed, the second half turns
{'negative' if cl['same, CRV removed']['h2'] < 0 else 'weak'} ({sg(cl['same, CRV removed']['h2'])}). It is also
the opposite of a pump finder: {pc(cl['whale-led, has spot market']['big'])} of these reach +20%.</p>

<div class="whead"><h2>E3 · Big money before the spike</h2><span class="qual">1 h, 6 h and 10 min before</span></div>
{ftable(pre_rows)}
<p class="note"><b>No sign of positioning.</b> Big-order buy–sell imbalance, the share of
volume in big orders, and the rate of big orders against normal are all flat in the hour
and the six hours before. If someone builds a position before the spike, it does not
show up in the order flow of the same exchange.</p>

<div class="whead"><h2>E4 · The crowd arriving after</h2><span class="qual">entry moved after the wait</span></div>
<p class="lead">Measured over the 5 or 15 minutes after the spike, and scored only against
an entry placed <i>after</i> that wait — so nothing seen during it is counted.</p>
{ftable(post_rows)}
<p class="note"><b>The crowd does arrive, and it predicts movement, not direction.</b>
More small orders per minute after the spike, and more of the minutes filled with
trading, both go with a higher peak from the later entry — and with a much higher chance
of −5%. Whether those followers were buying or selling carries nothing.</p>

<div class="whead"><h2>E5 · Picking the day's winner out of its top 10</h2>
<span class="qual">shuffle test, 500 permutations</span></div>
<p class="lead">For each day, the factor ranks that day's top 10 and picks its first. The
shuffle test scrambles the factor within each day 500 times to see how often chance
alone does as well. Note the caveat from the last page: picking the day's best needs the
whole day's list, so this ranks — it does not yet trade.</p>
<div class="tscroll"><table><thead><tr><th>Rank the day by</th><th>days</th><th>picks the winner</th>
<th>random</th><th>lift</th><th>shuffle p</th></tr></thead><tbody>{e5_rows}</tbody></table></div>
<p class="note"><b>Trade data does not beat the candle.</b> The number of small orders in
the spike minute picks the day's winner about twice as often as chance, and it is not luck
(shuffle p &lt; 0.002). But the plain size of the spike minute's move, which needs no trade
data at all, still does better. Concentration of big orders picks the winner <i>less</i>
often than a random pick.</p>

<div class="whead"><h2>E6 · Does any of it trade?</h2><span class="qual">decided at the spike · past-60-day thresholds</span></div>
<p class="lead">Each factor's direction was fixed on the <b>first half</b> only. A spike is
taken when the factor clears the top 10% or 20% of the previous 60 days. −5% stop,
otherwise hold 24 hours, 12 bp costs. The <b>2nd half</b> column is the one that matters:
nothing about the rule was chosen with it. Baseline, every spike: {sg(B['ret_0']['h2'])} in
the 2nd half.</p>
<div class="tscroll"><table><thead><tr><th>Take the spike when</th><th>cut-off</th><th>trades</th>
<th>avg trade</th><th>median</th><th>stopped</th><th>1st half</th><th>2nd half</th><th>quarters positive</th>
</tr></thead><tbody>{sim_rows}</tbody></table></div>
<p class="note"><b>The same shape as every earlier simulation.</b> Rules that look strong in
the first half fall to around zero or below in the second. Medians sit near −5% because
most trades hit the stop; the averages are carried by a few large winners.</p>

<div class="whead"><h2>What this changes</h2></div>
<p class="note"><b>The picture is now fairly clear.</b> The spikes that run are not a
whale's signature. They are <b>crowds</b> — thousands of small orders at once, on small,
thinly listed tokens without a spot market, in a violent minute — and the crowd keeps
coming for several minutes after. Big orders mark calmer, more contained moves. Every
signal that finds the runners also finds more −5% dips, because what it is finding is
retail attention, and retail attention moves price both ways.
<br><br><b>What trade data cannot see.</b> A whale could still start it somewhere else.
Buying on another exchange, on a spot market, or through many small orders on purpose
would all look like a crowd here. Two things could test that. The Bybit, OKX and Aster
one-minute candles just downloaded can show <b>which exchange moved first</b>. And
Binance spot trades would show whether the spot market led the perp.</p>

<footer>Generated {gen} from Binance USDT-M aggTrades (data.binance.vision), one-minute klines,
and the stored 24-hour price paths. An aggTrade is one taker order, possibly filled at several
prices; “fills” counts how many. A “big” order is one of at least $10K, $50K, or the token's own
99th percentile over the 24 hours before the spike. Pre-spike windows end at the spike minute;
post-spike windows start after it, and their outcomes are measured from an entry placed after the
window. Trades use a −5% stop filled exactly, otherwise the 24-hour close, less 12 bp.</footer>
</div>
"""
out = HTML.replace("STYLE_BLOCK", STYLE)
if out.count("{{") or out.count("{") != out.count("}"):
    sys.exit("REFUSING TO WRITE: brace problem")
p = Path("/tmp/claude-1000/-home-kyi-LuminaV2/babf28a0-8baa-4a52-bd5e-8493b01a23b5/scratchpad/spikes-whales.html")
p.write_text(out)
print(f"wrote {p} ({p.stat().st_size/1e3:.0f} KB)")
