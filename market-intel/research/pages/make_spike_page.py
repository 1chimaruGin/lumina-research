#!/usr/bin/env python3
"""
Render the weekly 100x-spike charts into one self-contained HTML page.

    python make_spike_page.py

Reads out/weekly_spikes.json and writes a page with one 5-minute candlestick
chart per token: 24 hours before the spike through 23 hours after, spike bar
marked.

Chart decisions worth stating, since they are not defaults:

  * Up/down is a POLARITY encoding, and the conventional green/red pair collapses
    under deuteranopia. The validated blue<->red diverging pair is used instead —
    red still reads as down — and direction is ALSO carried by fill: up candles
    are hollow, down candles solid, so the chart survives with no color at all.
  * The spike marker is violet, a third hue that passed CVD separation against
    both candle colors (amber failed: dE 3.6 against red under deutan). It must
    never be mistakable for a candle.
  * 565 candles per chart would be ~1,700 SVG nodes; candles are batched into
    four paths per chart instead so ten charts stay responsive.
  * Volume shares the candle's direction color, on its own panel with its own
    scale — never a second y-axis on the price panel.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from vss.config import OUT_DIR                                 # noqa: E402

SRC = sys.argv[1] if len(sys.argv) > 1 else "weekly_spikes"
DEST = sys.argv[2] if len(sys.argv) > 2 else "spike-charts"
D = json.loads((OUT_DIR / f"{SRC}.json").read_text())
gen = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
w0 = datetime.fromtimestamp(D["window_from"]/1000, timezone.utc)
w1 = datetime.fromtimestamp(D["window_to"]/1000, timezone.utc)


def fmt_usd(v):
    if v is None:
        return "—"
    for u, d in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(v) >= u:
            return f"${v/u:,.1f}{d}"
    return f"${v:,.0f}"


def pct(v):
    return "—" if v is None else f"{v*100:+.1f}%"


rows = []
for t in D["tokens"]:
    s = t["stats"]
    rows.append(f"""<tr>
      <td class="rk">{t['rank']}</td>
      <td class="sym">{t['symbol'].replace('USDT','')}<span class="q">USDT</span></td>
      <td class="n">{t['r5']:,.0f}×</td>
      <td class="n">{t['r1']:,.0f}×</td>
      <td class="n">{fmt_usd(t['qv'])}</td>
      <td class="n">{t['n_spikes']}</td>
      <td class="n {'up' if (s.get('max_gain') or 0) > 0 else ''}">{pct(s.get('max_gain'))}</td>
      <td class="n {'dn' if (s.get('min_draw') or 0) < 0 else ''}">{pct(s.get('min_draw'))}</td>
      <td class="n">{pct(s.get('end_ret'))}</td>
      <td class="t">{datetime.fromtimestamp(t['spike_ts']/1000, timezone.utc):%b %d %H:%M}</td>
    </tr>""")

cards = []
for t in D["tokens"]:
    s = t["stats"]
    cards.append(f"""<section class="card" data-sym="{t['symbol']}">
      <div class="chead">
        <div class="cl">
          <span class="crank">{t['rank']}</span>
          <h3>{t['symbol'].replace('USDT','')}<span class="q">USDT</span></h3>
          <span class="when">spike {datetime.fromtimestamp(t['spike_ts']/1000, timezone.utc):%a %b %d, %H:%M} UTC</span>
        </div>
        <div class="cr">
          <span class="kv"><b>{t['r5']:,.0f}×</b><i>5m</i></span>
          <span class="kv"><b>{t['r1']:,.0f}×</b><i>1m</i></span>
          <span class="kv"><b>{fmt_usd(t['qv'])}</b><i>spike vol</i></span>
          <span class="kv"><b class="{'up' if (s.get('max_gain') or 0) > 0 else ''}">{pct(s.get('max_gain'))}</b><i>peak after</i></span>
          <span class="kv"><b class="{'dn' if (s.get('min_draw') or 0) < 0 else ''}">{pct(s.get('min_draw'))}</b><i>worst after</i></span>
        </div>
      </div>
      <figure class="chart"><canvas></canvas><div class="tip" hidden></div></figure>
    </section>""")

DATA = json.dumps({"tokens": [{"symbol": t["symbol"], "spike_ts": t["spike_ts"],
                               "candles": t["candles"]} for t in D["tokens"]]},
                  separators=(",", ":"))

PERIOD = f"{w0:%b %-d} – {w1:%b %-d}"
HTML = f"""<title>100× Volume Spikes · {PERIOD}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap">
<style>
:root{{
  --bg:#f4f4f2; --surface:#fcfcfb; --surface2:#ececeA; --hair:#d9d9d4;
  --ink:#0b0b0b; --ink2:#52514e; --ink3:#83827c;
  --up:#2a78d6; --dn:#d03b3b; --spike:#7a5af5; --spike-sf:#eae5fe;
  --shadow:0 1px 2px rgba(11,11,11,.05),0 8px 24px rgba(11,11,11,.06);
}}
@media (prefers-color-scheme:dark){{:root:not([data-theme="light"]){{
  --bg:#111110; --surface:#1a1a19; --surface2:#232322; --hair:#32322f;
  --ink:#ffffff; --ink2:#c3c2b7; --ink3:#8b8a82;
  --up:#3987e5; --dn:#e8615c; --spike:#8a6ef2; --spike-sf:#241d3f;
  --shadow:0 1px 2px rgba(0,0,0,.5),0 8px 24px rgba(0,0,0,.45);
}}}}
:root[data-theme="dark"]{{
  --bg:#111110; --surface:#1a1a19; --surface2:#232322; --hair:#32322f;
  --ink:#ffffff; --ink2:#c3c2b7; --ink3:#8b8a82;
  --up:#3987e5; --dn:#e8615c; --spike:#8a6ef2; --spike-sf:#241d3f;
  --shadow:0 1px 2px rgba(0,0,0,.5),0 8px 24px rgba(0,0,0,.45);
}}
*{{box-sizing:border-box}}
body{{background:var(--bg);color:var(--ink);margin:0;padding:0 18px 80px;
 font-family:"Inter Tight",ui-sans-serif,system-ui,sans-serif;font-size:15px;
 line-height:1.5;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:1120px;margin:0 auto}}
header{{padding:54px 0 22px;border-bottom:1px solid var(--hair);margin-bottom:26px}}
.eyebrow{{font-family:"JetBrains Mono",monospace;font-size:11px;letter-spacing:.13em;
 text-transform:uppercase;color:var(--spike);margin:0 0 14px}}
h1{{font-size:clamp(1.9rem,4.6vw,2.7rem);font-weight:700;letter-spacing:-.025em;
 margin:0 0 12px;line-height:1.1}}
h1 .wk{{display:block;font-size:.42em;font-weight:500;letter-spacing:0;
 color:var(--ink3);margin-top:8px;font-family:"JetBrains Mono",monospace}}
.sub{{color:var(--ink2);margin:0;max-width:70ch;font-size:15.5px}}
.cond{{display:flex;flex-wrap:wrap;gap:8px;margin-top:16px}}
.cond span{{font-family:"JetBrains Mono",monospace;font-size:11.5px;background:var(--surface2);
 border:1px solid var(--hair);border-radius:3px;padding:4px 9px;color:var(--ink2)}}
h2{{font-size:1.15rem;font-weight:600;letter-spacing:-.01em;margin:36px 0 10px}}
.hint{{color:var(--ink3);font-size:13px;margin:0 0 14px}}
.tscroll{{overflow-x:auto;border:1px solid var(--hair);border-radius:5px;
 background:var(--surface);box-shadow:var(--shadow)}}
table{{border-collapse:collapse;width:100%;font-size:13.5px}}
th,td{{padding:9px 13px;text-align:right;white-space:nowrap}}
th:nth-child(2),td:nth-child(2),th:last-child,td:last-child{{text-align:left}}
thead th{{font-family:"JetBrains Mono",monospace;font-size:10px;letter-spacing:.09em;
 text-transform:uppercase;color:var(--ink3);font-weight:500;
 border-bottom:1px solid var(--hair);background:var(--surface2)}}
tbody tr+tr td{{border-top:1px solid var(--hair)}}
td.n,td.t{{font-family:"JetBrains Mono",monospace;font-variant-numeric:tabular-nums}}
td.rk{{font-family:"JetBrains Mono",monospace;color:var(--ink3);width:34px}}
td.sym{{font-weight:600}}
.q{{color:var(--ink3);font-weight:400;font-size:.82em}}
.up{{color:var(--up)}} .dn{{color:var(--dn)}}
.legend{{display:flex;flex-wrap:wrap;gap:16px;align-items:center;margin:26px 0 16px;
 font-size:12.5px;color:var(--ink2)}}
.lg{{display:inline-flex;align-items:center;gap:7px}}
.sw{{width:11px;height:16px;border-radius:2px;display:inline-block}}
.sw.u{{border:2px solid var(--up);background:transparent}}
.sw.d{{background:var(--dn)}}
.sw.s{{width:3px;background:var(--spike)}}
.card{{background:var(--surface);border:1px solid var(--hair);border-radius:6px;
 box-shadow:var(--shadow);padding:16px 16px 8px;margin-bottom:18px}}
.chead{{display:flex;flex-wrap:wrap;gap:14px;justify-content:space-between;
 align-items:flex-start;margin-bottom:8px}}
.cl{{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}}
.crank{{font-family:"JetBrains Mono",monospace;font-size:12px;color:var(--ink3);
 border:1px solid var(--hair);border-radius:3px;padding:1px 7px}}
.cl h3{{margin:0;font-size:1.2rem;font-weight:700;letter-spacing:-.02em}}
.when{{font-family:"JetBrains Mono",monospace;font-size:11.5px;color:var(--spike);
 background:var(--spike-sf);border-radius:3px;padding:2px 8px}}
.cr{{display:flex;flex-wrap:wrap;gap:18px}}
.kv{{display:flex;flex-direction:column;align-items:flex-end}}
.kv b{{font-family:"JetBrains Mono",monospace;font-size:14.5px;font-weight:700;
 font-variant-numeric:tabular-nums}}
.kv i{{font-style:normal;font-size:10px;letter-spacing:.07em;text-transform:uppercase;
 color:var(--ink3);margin-top:1px}}
figure.chart{{margin:0;position:relative}}
canvas{{width:100%;display:block;cursor:crosshair}}
.tip{{position:absolute;pointer-events:none;background:var(--surface);
 border:1px solid var(--hair);border-radius:4px;padding:7px 10px;font-size:11.5px;
 font-family:"JetBrains Mono",monospace;box-shadow:var(--shadow);z-index:4;
 line-height:1.45;white-space:nowrap}}
footer{{margin-top:34px;padding-top:18px;border-top:1px solid var(--hair);
 color:var(--ink3);font-size:12.5px}}
@media (prefers-reduced-motion:reduce){{*{{transition:none!important;animation:none!important}}}}
</style>

<div class="wrap">
<header>
  <p class="eyebrow">market-intel · weekly spike scan</p>
  <h1>100× volume spikes<span class="wk">{PERIOD} {w1:%Y}</span></h1>
  <p class="sub">Every USDT perpetual whose 1-minute volume cleared <b>100×</b> on
  both readings in the seven days to {w1:%B %-d}. <b>{D['n_qualified']}</b> tokens qualified;
  the ten with the largest 1m reading are charted below, each from its most recent
  qualifying spike.</p>
  <div class="cond">
    <span>5m reading = vol ÷ vol[1] ≥ {D['threshold']:.0f}×</span>
    <span>1m reading = vol ÷ SMA(10) ≥ {D['threshold']:.0f}×</span>
    <span>bar volume ≥ ${D['min_qv']:,.0f}</span>
    <span>{w0:%b %d} – {w1:%b %d %Y} UTC</span>
  </div>
</header>

<h2>The ten</h2>
<p class="hint">Ranked by the 1m reading. “Peak after” and “worst after” are measured
from the open of the bar following the spike, over the 23 hours charted.</p>
<div class="tscroll"><table>
<thead><tr><th>#</th><th>Token</th><th>5m ×</th><th>1m ×</th><th>Spike vol</th>
<th>Spikes</th><th>Peak after</th><th>Worst after</th><th>At +23h</th>
<th>Spike time</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>

<div class="legend">
  <span class="lg"><span class="sw u"></span>up bar (hollow)</span>
  <span class="lg"><span class="sw d"></span>down bar (solid)</span>
  <span class="lg"><span class="sw s"></span>the qualifying spike</span>
  <span class="lg" style="color:var(--ink3)">5-minute candles · 24h before → 23h after · hover for detail</span>
</div>

{''.join(cards)}

<footer>Generated {gen} from Binance USDT-M 1-minute klines. Spike definition follows
the Pine “God of Scalper” convention: both readings taken on 1-minute bars, where the
“5m” figure is volume ÷ previous bar and the “1m” figure is volume ÷ its 10-bar average.
Where a token spiked more than once this week, the most recent qualifying spike is shown.
Up/down is carried by fill as well as hue, so the charts read without colour.</footer>
</div>

<script>
const DATA = {DATA};
const CSS = getComputedStyle(document.documentElement);
function v(n){{ return getComputedStyle(document.body).getPropertyValue(n).trim(); }}

function draw(card, tok){{
  const fig = card.querySelector('figure');
  const cv = card.querySelector('canvas');
  const tip = card.querySelector('.tip');
  const W = fig.clientWidth || 900;
  const H = 300, PH = 210, VH = 62, PADL = 62, PADR = 10, PADT = 10;
  const dpr = window.devicePixelRatio || 1;
  cv.width = W * dpr; cv.height = H * dpr;
  cv.style.height = H + 'px';
  const g = cv.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, W, H);

  const C = tok.candles, n = C.length;
  const iw = (W - PADL - PADR) / n;
  const bw = Math.max(1, Math.min(6, iw * 0.72));
  let lo = Infinity, hi = -Infinity, vmax = 0;
  for (const c of C) {{ if (c[3] < lo) lo = c[3]; if (c[2] > hi) hi = c[2]; if (c[5] > vmax) vmax = c[5]; }}
  const pad = (hi - lo) * 0.06 || hi * 0.01;
  lo -= pad; hi += pad;
  const Y = p => PADT + (hi - p) / (hi - lo) * PH;
  const X = i => PADL + i * iw + iw / 2;
  const VY = q => PADT + PH + 26 + VH - (q / (vmax || 1)) * VH;

  const up = v('--up'), dn = v('--dn'), sp = v('--spike'),
        ink3 = v('--ink3'), hair = v('--hair'), surf = v('--surface');

  // price gridlines + labels
  g.strokeStyle = hair; g.fillStyle = ink3; g.lineWidth = 1;
  g.font = '10px JetBrains Mono, monospace'; g.textAlign = 'right';
  for (let k = 0; k <= 4; k++) {{
    const p = lo + (hi - lo) * k / 4, y = Math.round(Y(p)) + .5;
    g.beginPath(); g.moveTo(PADL, y); g.lineTo(W - PADR, y); g.stroke();
    g.fillText(p < 1 ? p.toPrecision(4) : p.toFixed(4), PADL - 7, y + 3);
  }}

  // spike band + marker
  const si = C.findIndex(c => c[6] === 1);
  if (si >= 0) {{
    const sx = X(si);
    g.fillStyle = v('--spike-sf');
    g.fillRect(sx, PADT, W - PADR - sx, PH);
    g.strokeStyle = sp; g.lineWidth = 2;
    g.beginPath(); g.moveTo(sx, PADT); g.lineTo(sx, PADT + PH + 26 + VH); g.stroke();
    g.fillStyle = sp; g.font = '600 10px JetBrains Mono, monospace';
    g.textAlign = 'left';
    g.fillText('SPIKE', sx + 5, PADT + 11);
  }}

  // candles, batched by direction
  for (const dir of [0, 1]) {{
    const col = dir ? up : dn;
    g.strokeStyle = col; g.fillStyle = dir ? surf : col; g.lineWidth = 1;
    g.beginPath();
    for (let i = 0; i < n; i++) {{
      const c = C[i], isUp = c[4] >= c[1];
      if ((isUp ? 1 : 0) !== dir) continue;
      const x = X(i);
      g.moveTo(x, Y(c[2])); g.lineTo(x, Y(c[3]));
    }}
    g.stroke();
    for (let i = 0; i < n; i++) {{
      const c = C[i], isUp = c[4] >= c[1];
      if ((isUp ? 1 : 0) !== dir) continue;
      const x = X(i) - bw / 2;
      const yo = Y(c[1]), yc = Y(c[4]);
      const y = Math.min(yo, yc), h = Math.max(1, Math.abs(yc - yo));
      if (dir) {{ g.fillRect(x, y, bw, h); g.strokeRect(x + .5, y + .5, bw - 1, h - 1); }}
      else g.fillRect(x, y, bw, h);
    }}
  }}

  // volume panel
  for (let i = 0; i < n; i++) {{
    const c = C[i], isUp = c[4] >= c[1];
    g.fillStyle = isUp ? up : dn; g.globalAlpha = c[6] ? 1 : .55;
    const y = VY(c[5]);
    g.fillRect(X(i) - bw / 2, y, bw, PADT + PH + 26 + VH - y);
  }}
  g.globalAlpha = 1;
  g.fillStyle = ink3; g.font = '10px JetBrains Mono, monospace';
  g.textAlign = 'right'; g.fillText('vol', PADL - 7, PADT + PH + 26 + 10);

  // time axis
  g.textAlign = 'center';
  for (let k = 0; k <= 6; k++) {{
    const i = Math.min(n - 1, Math.round(k * (n - 1) / 6));
    const d = new Date(C[i][0]);
    const lab = String(d.getUTCDate()).padStart(2, '0') + ' ' +
                String(d.getUTCHours()).padStart(2, '0') + ':00';
    g.fillText(lab, X(i), H - 6);
  }}

  cv.onpointermove = e => {{
    const r = cv.getBoundingClientRect();
    const i = Math.max(0, Math.min(n - 1, Math.floor((e.clientX - r.left - PADL) / iw)));
    const c = C[i]; if (!c) return;
    const d = new Date(c[0]);
    const ch = ((c[4] / c[1] - 1) * 100).toFixed(2);
    tip.innerHTML = `<b>${{d.toUTCString().slice(5, 22)}}</b><br>` +
      `O ${{c[1]}} H ${{c[2]}}<br>L ${{c[3]}} C ${{c[4]}}<br>` +
      `chg ${{ch}}% · vol $${{Math.round(c[5]).toLocaleString()}}`;
    tip.hidden = false;
    const tw = tip.offsetWidth;
    tip.style.left = Math.min(Math.max(6, e.clientX - r.left + 12), W - tw - 6) + 'px';
    tip.style.top = Math.min(H - 80, Math.max(6, e.clientY - r.top - 60)) + 'px';
  }};
  cv.onpointerleave = () => {{ tip.hidden = true; }};
}}

function renderAll() {{
  document.querySelectorAll('.card').forEach((card, k) => {{
    const tok = DATA.tokens.find(t => t.symbol === card.dataset.sym) || DATA.tokens[k];
    if (tok) draw(card, tok);
  }});
}}
renderAll();
let rt; addEventListener('resize', () => {{ clearTimeout(rt); rt = setTimeout(renderAll, 160); }});
const mq = matchMedia('(prefers-color-scheme: dark)');
mq.addEventListener?.('change', renderAll);
new MutationObserver(renderAll).observe(document.documentElement,
  {{attributes: true, attributeFilter: ['data-theme']}});
</script>
"""
p = Path("/tmp/claude-1000/-home-kyi-LuminaV2/babf28a0-8baa-4a52-bd5e-8493b01a23b5/scratchpad") / f"{DEST}.html"
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text(HTML)
print(f"wrote {p}  ({p.stat().st_size/1e6:.2f} MB)")
