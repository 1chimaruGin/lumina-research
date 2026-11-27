#!/usr/bin/env python3
"""
Nine weeks of qualified spikes, week by week, as tables only.

    python two_months_page.py

Same scan and same conditions as the charted pages — 100x on both 1-minute
readings, at least $500,000 in the spike bar, no stablecoins, no top-50 by market
cap — across the nine weeks to the latest data.

No charts, by request. That changes what the page should carry: with the price
action gone, the numbers have to do all the work, so each week's table is joined
by a cross-week overview and an aggregate of what the 90 picks actually did
afterwards. A table-only page that is only tables answers fewer questions than
the charts did, not more.

Tokens repeating across weeks are counted and flagged — over two months a name
that qualifies repeatedly is a different observation from a one-off.
"""

from __future__ import annotations

import glob
import json
import statistics as st
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402

files = sorted(glob.glob(str(OUT_DIR / "d_2026-*.json")), reverse=True)
WEEKS = []
for i, f in enumerate(files, 1):
    d = json.loads(Path(f).read_text())
    w1 = datetime.fromtimestamp(d["window_to"]/1000, timezone.utc)
    WEEKS.append({"n": i, "d": d,
                  "w0": datetime.fromtimestamp(d["window_from"]/1000, timezone.utc),
                  "w1": w1})
for w in WEEKS:
    # a one-day window: the day is what the window ENDS on
    w["period"] = f"{w['w1']:%A %b %-d}"
    w["short"] = f"{w['w1']:%a %-d}"

allrows = [(w, t) for w in WEEKS for t in w["d"]["tokens"]]
counts = Counter(t["symbol"] for _, t in allrows)
repeats = {s: n for s, n in counts.items() if n > 1}
gains = [t["stats"].get("max_gain") for _, t in allrows
         if t["stats"].get("max_gain") is not None]
draws = [t["stats"].get("min_draw") for _, t in allrows
         if t["stats"].get("min_draw") is not None]
ends = [t["stats"].get("end_ret") for _, t in allrows
        if t["stats"].get("end_ret") is not None]
gen = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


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


ov = []
for w in WEEKS:
    ts = w["d"]["tokens"]
    best = max((t["stats"].get("max_gain") or -9, t) for t in ts)[1]
    g = [t["stats"].get("max_gain") for t in ts
         if t["stats"].get("max_gain") is not None]
    ov.append(f"""<tr>
      <td class="rk">{w['w1']:%a}</td>
      <td class="t">{w['w1']:%b %-d}</td>
      <td class="n">{w['d']['n_qualified']}</td>
      <td class="sym">{ts[0]['symbol'].replace('USDT','')}<span class="q">USDT</span></td>
      <td class="n">{ts[0]['r1']:,.0f}×</td>
      <td class="sym">{best['symbol'].replace('USDT','')}<span class="q">USDT</span></td>
      <td class="n up">{pc(best['stats'].get('max_gain'))}</td>
      <td class="n">{pc(st.median(g)) if g else '—'}</td>
    </tr>""")

secs = []
for w in WEEKS:
    rows = []
    for t in w["d"]["tokens"]:
        s = t["stats"]
        rep = (f'<span class="rep" title="in the top 10 of {counts[t["symbol"]]} weeks">'
               f'×{counts[t["symbol"]]}</span>' if counts[t["symbol"]] > 1 else "")
        rows.append(f"""<tr>
          <td class="rk">{t['rank']}</td>
          <td class="sym">{t['symbol'].replace('USDT','')}<span class="q">USDT</span>{rep}</td>
          <td class="n">{t['r5']:,.0f}×</td><td class="n">{t['r1']:,.0f}×</td>
          <td class="n">{usd(t['qv'])}</td>
          <td class="n {cls(s.get('max_gain'))}">{pc(s.get('max_gain'))}</td>
          <td class="n sevcell">{severity(s.get('min_draw'))}</td>
          <td class="n {cls(s.get('end_ret'))}">{pc(s.get('end_ret'))}</td>
          <td class="t">{datetime.fromtimestamp(t['spike_ts']/1000, timezone.utc):%a %b %d %H:%M}</td>
        </tr>""")
    short = (f' · only {w["d"]["n_qualified"]} met the conditions'
             if w["d"]["n_qualified"] < 5 else "")
    secs.append(f"""<section class="week">
      <div class="whead"><h2>{w['w1']:%A}<span class="per">{w['w1']:%b %-d, %Y}</span></h2>
      <span class="qual">{w['d']['n_qualified']} qualified{short}</span></div>
      <div class="tscroll"><table>
      <thead><tr><th>#</th><th>Token</th><th>5m ×</th><th>1m ×</th><th>Spike vol</th>
      <th>Peak after</th><th>Worst after</th><th>At +23h</th><th>Spike time</th>
      </tr></thead><tbody>{''.join(rows)}</tbody></table></div></section>""")

rep_html = ("Every entry is a distinct token." if not repeats else
            " · ".join(f'<b>{s.replace("USDT","")}</b> ×{n}'
                       for s, n in sorted(repeats.items(), key=lambda x: -x[1])))
pos = sum(1 for g in gains if g and g > 0.30)

HTML = f"""<title>Daily Spikes This Week</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap">
<style>
:root{{--bg:#f4f4f2;--surface:#fcfcfb;--surface2:#ececea;--hair:#d9d9d4;
 --ink:#0b0b0b;--ink2:#52514e;--ink3:#83827c;--up:#2a78d6;--dn:#d03b3b;
 --spike:#7a5af5;--spike-sf:#eae5fe;
 --ok:#0a6b0a;--ok-sf:#e2f3e2;--warn:#7a5200;--warn-sf:#fdf0d5;
 --bad:#a82f2f;--bad-sf:#f9e3e1;
 --shadow:0 1px 2px rgba(11,11,11,.05),0 8px 24px rgba(11,11,11,.06);}}
@media (prefers-color-scheme:dark){{:root:not([data-theme="light"]){{
 --bg:#111110;--surface:#1a1a19;--surface2:#232322;--hair:#32322f;
 --ink:#fff;--ink2:#c3c2b7;--ink3:#8b8a82;--up:#3987e5;--dn:#e8615c;
 --spike:#8a6ef2;--spike-sf:#241d3f;
 --ok:#6fd39a;--ok-sf:#12301f;--warn:#fab219;--warn-sf:#33250a;
 --bad:#f08b85;--bad-sf:#3a1c18;
 --shadow:0 1px 2px rgba(0,0,0,.5),0 8px 24px rgba(0,0,0,.45);}}}}
:root[data-theme="dark"]{{--bg:#111110;--surface:#1a1a19;--surface2:#232322;
 --hair:#32322f;--ink:#fff;--ink2:#c3c2b7;--ink3:#8b8a82;--up:#3987e5;
 --dn:#e8615c;--spike:#8a6ef2;--spike-sf:#241d3f;
 --ok:#6fd39a;--ok-sf:#12301f;--warn:#fab219;--warn-sf:#33250a;
 --bad:#f08b85;--bad-sf:#3a1c18;
 --shadow:0 1px 2px rgba(0,0,0,.5),0 8px 24px rgba(0,0,0,.45);}}
*{{box-sizing:border-box}}
body{{background:var(--bg);color:var(--ink);margin:0;padding:0 18px 80px;
 font-family:"Inter Tight",ui-sans-serif,system-ui,sans-serif;font-size:15px;
 line-height:1.5;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:1060px;margin:0 auto}}
header{{padding:54px 0 22px;border-bottom:1px solid var(--hair);margin-bottom:8px}}
.eyebrow{{font-family:"JetBrains Mono",monospace;font-size:11px;letter-spacing:.13em;
 text-transform:uppercase;color:var(--spike);margin:0 0 14px}}
h1{{font-size:clamp(1.9rem,4.6vw,2.7rem);font-weight:700;letter-spacing:-.025em;
 margin:0 0 12px;line-height:1.1}}
h1 .wk{{display:block;font-size:.4em;font-weight:500;letter-spacing:0;
 color:var(--ink3);margin-top:8px;font-family:"JetBrains Mono",monospace}}
.sub{{color:var(--ink2);margin:0;max-width:72ch}}
.cond{{display:flex;flex-wrap:wrap;gap:8px;margin-top:16px}}
.cond span{{font-family:"JetBrains Mono",monospace;font-size:11.5px;
 background:var(--surface2);border:1px solid var(--hair);border-radius:3px;
 padding:4px 9px;color:var(--ink2)}}
.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(146px,1fr));
 gap:1px;background:var(--hair);border:1px solid var(--hair);border-radius:5px;
 overflow:hidden;margin:26px 0 6px;box-shadow:var(--shadow)}}
.stat{{background:var(--surface);padding:14px 16px}}
.stat b{{display:block;font-family:"JetBrains Mono",monospace;font-size:1.5rem;
 font-weight:700;letter-spacing:-.02em;font-variant-numeric:tabular-nums}}
.stat i{{font-style:normal;font-size:10.5px;letter-spacing:.07em;
 text-transform:uppercase;color:var(--ink3);display:block;margin-top:3px}}
h2{{font-size:1.3rem;font-weight:700;letter-spacing:-.02em;margin:0}}
.whead{{display:flex;align-items:baseline;justify-content:space-between;gap:14px;
 flex-wrap:wrap;border-bottom:2px solid var(--ink);padding-bottom:7px;
 margin:34px 0 12px}}
.per{{font-family:"JetBrains Mono",monospace;font-size:.62em;font-weight:400;
 color:var(--ink3);margin-left:10px}}
.qual{{font-family:"JetBrains Mono",monospace;font-size:11.5px;color:var(--ink2);
 background:var(--surface2);border-radius:3px;padding:3px 9px}}
.tscroll{{overflow-x:auto;border:1px solid var(--hair);border-radius:5px;
 background:var(--surface);box-shadow:var(--shadow)}}
table{{border-collapse:collapse;width:100%;font-size:13.5px}}
th,td{{padding:8px 13px;text-align:right;white-space:nowrap}}
th:nth-child(2),td:nth-child(2),th:last-child,td:last-child{{text-align:left}}
thead th{{font-family:"JetBrains Mono",monospace;font-size:10px;letter-spacing:.09em;
 text-transform:uppercase;color:var(--ink3);font-weight:500;
 border-bottom:1px solid var(--hair);background:var(--surface2)}}
tbody tr+tr td{{border-top:1px solid var(--hair)}}
tbody tr:hover td{{background:var(--surface2)}}
td.n,td.t{{font-family:"JetBrains Mono",monospace;font-variant-numeric:tabular-nums}}
td.rk{{font-family:"JetBrains Mono",monospace;color:var(--ink3);width:38px;
 text-align:left}}
td.sym{{font-weight:600;text-align:left}}
.q{{color:var(--ink3);font-weight:400;font-size:.82em}}
.up{{color:var(--up)}} .dn{{color:var(--dn)}}
td.sevcell{{padding-top:5px;padding-bottom:5px}}
.sev{{display:inline-flex;align-items:center;gap:5px;padding:2px 8px;
 border-radius:3px;font-weight:600;font-variant-numeric:tabular-nums;
 color:var(--ink3)}}
.sev i{{font-style:normal;font-size:9px;line-height:1}}
.sev-ok{{color:var(--ok);background:var(--ok-sf)}}
.sev-warn{{color:var(--warn);background:var(--warn-sf)}}
.sev-bad{{color:var(--bad);background:var(--bad-sf)}}
.bands{{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:12px 0 0;
 font-size:12.5px;color:var(--ink3)}}
.stat .sev{{font-size:1.15rem;padding:1px 8px}}
.rep{{font-family:"JetBrains Mono",monospace;font-size:10px;color:var(--spike);
 background:var(--spike-sf);border-radius:3px;padding:1px 5px;margin-left:6px}}
.note{{background:var(--surface);border-left:3px solid var(--spike);
 border-radius:0 4px 4px 0;padding:13px 16px;margin:20px 0 0;font-size:13.5px;
 color:var(--ink2)}}
.hint{{color:var(--ink3);font-size:13px;margin:10px 0 0}}
footer{{margin-top:36px;padding-top:18px;border-top:1px solid var(--hair);
 color:var(--ink3);font-size:12.5px}}
</style>
<div class="wrap">
<header>
  <p class="eyebrow">market-intel · daily scan</p>
  <h1>This week, day by day<span class="wk">{WEEKS[-1]['w1']:%b %-d} – {WEEKS[0]['w1']:%b %-d %Y} · 7 days · {sum(len(w['d']['tokens']) for w in WEEKS)} entries</span></h1>
  <p class="sub">USDT perpetuals whose 1-minute volume cleared <b>100×</b> on both
  readings and printed at least <b>$500,000</b> in the spike bar. Stablecoins and
  the fifty largest coins by market cap excluded. <b>Top five per day</b> by the 1m
  reading — two days had fewer than five that qualified at all, and are shown short
  rather than padded.</p>
  <div class="cond">
    <span>5m = vol ÷ vol[1] ≥ 100×</span><span>1m = vol ÷ SMA(10) ≥ 100×</span>
    <span>spike volume ≥ $500,000</span><span>no stablecoins</span>
    <span>no top-50 by market cap</span>
  </div>
</header>

<div class="stats">
  <div class="stat"><b>{sum(w['d']['n_qualified'] for w in WEEKS)}</b><i>qualifying spikes</i></div>
  <div class="stat"><b>{len(set(counts))}</b><i>distinct tokens</i></div>
  <div class="stat"><b>{pc(st.median(gains))}</b><i>median peak after</i></div>
  <div class="stat"><b>{severity(st.median(draws))}</b><i>median worst after</i></div>
  <div class="stat"><b>{pc(st.median(ends))}</b><i>median at +23h</i></div>
  <div class="stat"><b>{100*pos/len(gains):.0f}%</b><i>reached +30% after</i></div>
</div>
<p class="bands"><b style="color:var(--ink2);font-weight:600">Worst after —</b>
  <span class="sev sev-ok"><i>○</i>better than −3%</span>
  <span class="sev sev-warn"><i>◐</i>−3% to −5%</span>
  <span class="sev sev-bad"><i>●</i>worse than −5%</span>
  <span>fill carries the band, so it reads without colour</span></p>
<p class="hint">“After” is measured from the open of the bar following the spike,
across the next 23 hours. A negative median at +23h with a positive median peak is
the usual shape: the move happens, then most of it comes back.</p>

<div class="whead"><h2>Day by day</h2></div>
<div class="tscroll"><table>
<thead><tr><th>Day</th><th>Date</th><th>Qualified</th><th>Biggest 1m ×</th>
<th>reading</th><th>Best mover</th><th>peak</th><th>Median peak</th></tr></thead>
<tbody>{''.join(ov)}</tbody></table></div>
<p class="note"><b>Repeats across the nine weeks:</b> {rep_html}</p>

{''.join(secs)}

<footer>Generated {gen} from Binance USDT-M 1-minute klines. Spike definition follows the
Pine “God of Scalper” convention — both readings on 1-minute bars, the “5m” figure being
volume ÷ previous bar and the “1m” figure volume ÷ its 10-bar average. Majors are defined by
live CoinGecko market-cap rank and stablecoins by CoinGecko’s own category, so neither list
goes stale. Where a token qualified more than once in a day, its most recent qualifying spike
is the one shown. Windows are UTC calendar days.</footer>
</div>
"""
p = Path("/tmp/claude-1000/-home-kyi-LuminaV2/babf28a0-8baa-4a52-bd5e-8493b01a23b5/scratchpad/spikes-daily-week.html")
p.write_text(HTML)
print(f"wrote {p}  ({p.stat().st_size/1e3:.0f} KB)")
print(f"{len(WEEKS)} days, {len(allrows)} rows, {len(set(counts))} distinct tokens")
print(f"repeats: {repeats or 'none'}")
print(f"median peak after {pc(st.median(gains))} | median at +23h {pc(st.median(ends))}"
      f" | reached +30%: {100*pos/len(gains):.0f}%")
