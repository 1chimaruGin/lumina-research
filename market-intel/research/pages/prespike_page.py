#!/usr/bin/env python3
"""Render the pre-spike factor study."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402
from _page_style import STYLE                                  # noqa: E402

D = json.loads((OUT_DIR / "prespike_score.json").read_text())
VC = json.loads((OUT_DIR / "prespike_volctl.json").read_text())
R = D["rows"]
BY = {r["key"]: r for r in R}
gen = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
TITLE = "What comes before a big peak"
BB, BF, BD = D["base_big"], D["base_first"], D["base_down"]


def pc(v, s=1):
    return "—" if v is None or v != v else f"{v*100:.{s}f}%"


def sg(v, s=1):
    return "—" if v is None or v != v else f"{v*100:+.{s}f}%"


def fmt(k, v):
    if v != v:
        return "—"
    if k in ("has_spot",):
        return "yes" if v >= 0.5 else "no"
    if k in ("qv", "trade_usd_spike", "oi_usd", "qv60_prev"):
        return f"${v/1e6:,.1f}M" if v >= 1e6 else f"${v/1e3:,.1f}K" if v >= 1e3 else f"${v:,.0f}"
    if k in ("n_venues", "sofar", "mkt60", "n_today", "hour", "age_days", "since_last"):
        return f"{v:,.0f}"
    if k in ("r1", "r5", "trades_ratio", "trade_usd_ratio", "qv_share", "vol24_vs_7d",
             "range24_vs_7d", "z_rng", "z_cl", "oi_to_vol24", "top_pos_ratio",
             "global_acct_ratio", "taker_ratio_5m"):
        return f"{v:,.2f}"
    if k == "log_price":
        return f"${10**v:,.4g}"
    return f"{v*100:+.1f}%"


VD = {"better": ("keep", "higher peak, no extra risk"),
      "bigger-riskier": ("warn", "higher peak, and deeper dips"),
      "volatility": ("warn", "moves both ways"), "none": ("none", "no reliable link")}


def vchip(r):
    k, t = VD[r["verdict"]]
    cls = {"keep": "vd-keep", "warn": "vd-drop", "none": "vd-none"}[k]
    return f'<span class="vd {cls}">{t}</span>'


def arrow(r):
    return "higher → bigger peak" if r["rho"] > 0 else "lower → bigger peak"


main_rows = "".join(f"""<tr>
  <td class="sym">{r['label']}{' <span class="rep">new</span>' if r['is_new'] else ''}
  <span class="q"> · {r['group']}</span></td>
  <td class="n">{r['n']:,}</td>
  <td class="n {'up' if r['rho'] > 0 else 'dn'}"><b>{r['rho']:+.3f}</b></td>
  <td class="n">{r['h1']:+.2f} / {r['h2']:+.2f}</td>
  <td class="n">{'yes' if r['in_vol'] else 'no'}</td>
  <td class="n">{r['big_lift']:.1f}×</td>
  <td class="n">{sg(r['first_gap'])}</td>
  <td class="n {'dn' if r['down_gap'] > 0.05 else ''}">{sg(r['down_gap'])}</td>
  <td class="n">{vchip(r) if r['sig'] else '<span class="vd vd-none">not significant</span>'}</td></tr>"""
                    for r in R)

FOCUS = ["s_rng", "abs_s_cl", "best_day_30d", "has_spot", "trade_usd_spike",
         "n_venues", "trades_ratio", "log_price", "ret_30d", "sofar"]


def qtable(k):
    r = BY[k]
    body = ""
    for j, q in enumerate(r["q"]):
        if q["n"] == 0:
            continue
        body += (f'<tr><td class="sym">Q{j+1}</td>'
                 f'<td class="n">{fmt(k, q["lo"])} – {fmt(k, q["hi"])}</td>'
                 f'<td class="n">{q["n"]:,}</td><td class="n">{sg(q["med"])}</td>'
                 f'<td class="n {"up" if q["big"] > BB*1.5 else ""}">{pc(q["big"])}</td>'
                 f'<td class="n">{pc(q["first"])}</td>'
                 f'<td class="n {"dn" if q["down"] > BD*1.2 else ""}">{pc(q["down"])}</td></tr>')
    vc = VC.get(k)
    ctl = ("" if not vc else
           f' · with volatility held fixed: {vc["within_vol"][0]:+.2f} / '
           f'{vc["within_vol"][1]:+.2f} / {vc["within_vol"][2]:+.2f} — '
           f'{"<b>still holds</b>" if vc["holds_vol"] else "<b>fades</b>"}')
    return f"""<div class="tscroll" style="margin-top:14px"><div class="corrlab">{r['label']} ·
      ρ {r['rho']:+.3f} · {arrow(r)}{ctl}</div><table><thead><tr><th>Quintile</th>
      <th>range of values</th><th>n</th><th>median peak</th><th>reached +20%</th>
      <th>+5% before −5%</th><th>touched −5%</th></tr></thead><tbody>{body}</tbody></table></div>"""


quint = "".join(qtable(k) for k in FOCUS if k in BY)
nothing = [r for r in R if not r["sig"] or r["verdict"] == "none"]
nothing_txt = ", ".join(r["label"] for r in nothing
                        if r["key"] in ("oi_chg_1h", "oi_chg_24h", "funding",
                                        "top_pos_ratio", "global_acct_ratio",
                                        "taker_ratio_5m", "buy_share_spike",
                                        "buy_share_60m", "btc_ret_1h", "btc_ret_24h",
                                        "vol24_vs_7d", "range24_vs_7d", "r1", "r5",
                                        "m5", "m15", "pos24"))
nk = {k: sum(1 for r in R if r["verdict"] == k and r["sig"]) for k in VD}

HTML = f"""<title>{TITLE}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap">
<style>
STYLE_BLOCK
</style>
<div class="wrap">
<header>
  <p class="eyebrow">market-intel · pre-spike factors</p>
  <h1>{TITLE}<span class="wk">{datetime.strptime(D['from'],'%Y-%m-%d'):%b %-d, %Y} –
  {datetime.strptime(D['to'],'%Y-%m-%d'):%b %-d, %Y} · {D['n']:,} spikes · {len(R)} factors</span></h1>
  <p class="sub">Every qualifying Binance spike for a year, and {len(R)} things that
  were already true <b>before</b> it fired — the spike minute's own shape, the
  token's recent trend and pump history, open interest and positioning, funding,
  whether it has a spot market, and what BTC was doing. The question for each: does
  it go with a <b>higher peak after</b>?</p>
  <div class="cond">
    <span>5m ≥ 100×</span><span>1m ≥ 100×</span><span>spike volume ≥ $300,000</span>
    <span>peak measured over 24 h from the mid of the next candle</span>
    <span>all factors read before the spike</span>
  </div>
</header>

<div class="stats">
  <div class="stat"><b>{len(R)}</b><i>factors tested</i></div>
  <div class="stat"><b>{nk['better']}</b><i>higher peak, no extra risk</i></div>
  <div class="stat"><b>{nk['bigger-riskier']}</b><i>higher peak, deeper dips</i></div>
  <div class="stat"><b>{len(nothing)}</b><i>no reliable link</i></div>
  <div class="stat"><b>{pc(BB)}</b><i>base: reached +20%</i></div>
  <div class="stat"><b>{pc(BD)}</b><i>base: touched −5%</i></div>
</div>

<p class="note"><b>The short answer.</b> What goes before a high peak is not
positioning or momentum. It is <b>what kind of token it is</b> and <b>how violent the
spike minute itself was</b>. The biggest peaks come from spike minutes with a wide
range or a large move in either direction, on tokens that pumped hard in the last
30 days, have <b>no Binance spot market</b>, are listed on few exchanges, trade in
<b>small average sizes</b> and sit at a low price. Every one of those holds in both
halves of the year, within every spike-volume band, and with the token's normal
volatility held fixed.
<br><br><b>The catch is the same one as always:</b> nearly all of them raise the
chance of touching −5% as well, often by more than they raise the upside. They
find the tokens that <i>move</i>. Only three factors lift the peak without
deepening the dips, and all are weak (ρ ≈ +0.05): a <b>positive 30-day trend</b>,
which still holds with volatility held fixed, and a positive 7-day trend and a
<b>busy market that day</b>, which both fade once it is.</p>

<p class="hint"><b>How to read the table.</b> <b>ρ</b> is the rank correlation with
peak after: positive means higher values of the factor go with higher peaks.
<b>1st / 2nd half</b> is ρ in each half of the year separately. <b>Within volume</b>
asks whether it keeps the same sign inside each spike-volume band — the
configuration pages looked significant until volume was held fixed and then
vanished. <b>+20% lift</b> compares how often the best fifth of values reaches +20%
with the worst fifth. The last two columns are the ones that matter for trading:
how much the best fifth improves <b>+5% before −5%</b>, and how much more often it
<b>touches −5%</b>. Significance is Benjamini–Hochberg at 5% across all
{len(R)} factors. <span class="rep">new</span> marks factors not in any earlier page.</p>

<div class="whead"><h2>Every factor, strongest first</h2>
<span class="qual">{D['n']:,} spikes</span></div>
<div class="tscroll"><table><thead><tr><th>Factor</th><th>n</th><th>ρ with peak</th>
<th>1st / 2nd half</th><th>within volume</th><th>+20% lift</th><th>+5% first Δ</th>
<th>touched −5% Δ</th><th>verdict</th></tr></thead><tbody>{main_rows}</tbody></table></div>

<div class="whead"><h2>The strongest, in detail</h2></div>
<p class="lead">Each factor cut into five equal groups. Watch the last two columns
move together — that is the volatility the note above describes.</p>
{quint}

<div class="whead"><h2>Three things worth knowing</h2></div>
<p class="note"><b>Many of these are one factor.</b> Spike range and the size of the
spike's move correlate 0.85; both correlate about −0.6 with average trade size.
A wide, violent spike minute made of many small trades, on a token with no spot
market and few listings, is one profile seen from several angles — the small,
retail-driven, thinly-listed token. Stacking them does not add five signals.</p>

<p class="note"><b>Positioning and momentum carry nothing.</b> {nothing_txt} — none
of these has a reliable link to how high the spike ran. Open interest building up
before the spike, funding, long/short crowding, taker aggression, BTC, and a
“heating up” volume trend were all reasonable hypotheses, and all come back flat
on {D['n']:,} spikes.</p>

<p class="note"><b>Direction was hiding a U.</b> The spike minute's close against its
open correlates {BY['s_cl']['rho']:+.3f} with peak after — nothing — but its
<i>absolute</i> size correlates {BY['abs_s_cl']['rho']:+.3f}, among the strongest
here. A spike that closed sharply down goes on to peak as high as one that closed
sharply up. Anything measured as a straight line would have missed it, which is
why the move-size versions of every return are included.</p>

<footer>Generated {gen} from Binance USDT-M 1-minute klines, 5-minute open-interest and
positioning metrics, funding history and Binance spot klines. Kline factors are read at
the bar before the spike; metrics from the last 5-minute snapshot closed at least five
minutes before it, and dropped if older than an hour; funding only where the rate in
force is under nine hours old, which limits it to January–July 2026. Spot-market
existence is as of the spike, not today. Venue count is today's snapshot and so carries a
small look-ahead. “Days of history” is capped by when this dataset begins (August 2024).
Peak after, +5% before −5%, and touched −5% are measured over 24 hours from the mid of the
1-minute candle after the spike, starting at the bar after that.</footer>
</div>
"""
out = HTML.replace("STYLE_BLOCK", STYLE)
if out.count("{{") or out.count("{") != out.count("}"):
    sys.exit("REFUSING TO WRITE: brace problem")
p = Path("/tmp/claude-1000/-home-kyi-LuminaV2/babf28a0-8baa-4a52-bd5e-8493b01a23b5/scratchpad/spikes-prespike.html")
p.write_text(out)
print(f"wrote {p} ({p.stat().st_size/1e3:.0f} KB)")
