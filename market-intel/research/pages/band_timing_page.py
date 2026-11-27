#!/usr/bin/env python3
"""
Three pages -- one per score band -- answering "do weekends and some hours
perform worse?" from the 24-month Binance spike set.

    python research/pages/band_timing_page.py        # writes timing-<band>.html to the scratchpad

Reads out/band_timing.json (per band: weekday/weekend, day of week, hour (UTC),
session, day x hour, week). Outcomes are the shipped +15/-15 bracket inside 24h
with the fee charged; EV = mean payoff per trade; every figure carries its
standard error and sample size, and the three pages share one scale so the
bands can be compared by eye.

Charts are inline SVG built here (no library): bars grow from a zero baseline,
colored by sign with the validated blue/red diverging pair, with +-1 SE
whiskers; the day x hour grid is a diverging heatmap with a gray midpoint and
cells under five spikes left blank; weeks are a bar strip over the two years.
Hover tooltips come from data attributes and a few lines of script.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import html
import json

import numpy as np

from vss.config import OUT_DIR

SCRATCH = _pl.Path("/tmp/claude-1000/-home-kyi-LuminaV2/babf28a0-8baa-4a52-bd5e-8493b01a23b5/scratchpad")
DOW = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MIN_N = 5


def esc(s) -> str:
    return html.escape(str(s), quote=True)


def fmt_pct(v, d=1, signed=True):
    return f"{v*100:+.{d}f}%" if signed else f"{v*100:.{d}f}%"


# ----------------------------------------------------------------- charts --
def bars(rows, key_label, width=900, height=260, yr=0.06, sublabels=None, note=""):
    """Bars by sign with SE whiskers. rows: dicts with ev15, se15, n, win15, label."""
    L, R, T, B = 44, 12, 14, 48 if sublabels else 34
    n = len(rows); pw = width - L - R; ph = height - T - B
    slot = pw/n; bw = min(24, slot*0.62)
    y = lambda v: T + (1 - (v + yr)/(2*yr))*ph           # noqa: E731
    s = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{esc(key_label)}">']
    for v in (-yr, -yr/2, 0, yr/2, yr):
        s.append(f'<line x1="{L}" y1="{y(v):.1f}" x2="{width-R}" y2="{y(v):.1f}" class="{"base" if v == 0 else "grid"}"/>'
                 f'<text x="{L-6}" y="{y(v)+4:.1f}" class="tick" text-anchor="end">{v*100:+.0f}%</text>')
    for i, r in enumerate(rows):
        cx = L + slot*(i + 0.5); v = r["ev15"]; se = r["se15"]; thin = r["n"] < MIN_N
        top, bot = (y(v), y(0)) if v >= 0 else (y(0), y(v))
        cls = "pos" if v >= 0 else "neg"
        tip = (f'{r["label"]}: EV {fmt_pct(v,2)} ±{se*100:.2f}, win {r["win15"]*100:.0f}%, W/D/L {r["user_win"]*100:.0f}/{r["user_draw"]*100:.0f}/{r["user_loss"]*100:.0f}%, n={int(r["n"])}')
        rx = 4
        s.append(f'<g class="bar{" thin" if thin else ""}" data-tip="{esc(tip)}" tabindex="0">'
                 f'<rect x="{cx-slot/2:.1f}" y="{T}" width="{slot:.1f}" height="{ph}" class="hit"/>'
                 f'<rect x="{cx-bw/2:.1f}" y="{top:.1f}" width="{bw:.1f}" height="{max(bot-top,1):.1f}" rx="{rx}" class="{cls}"/>'
                 f'<line x1="{cx:.1f}" y1="{y(v+se):.1f}" x2="{cx:.1f}" y2="{y(v-se):.1f}" class="se"/>'
                 f'<line x1="{cx-4:.1f}" y1="{y(v+se):.1f}" x2="{cx+4:.1f}" y2="{y(v+se):.1f}" class="se"/>'
                 f'<line x1="{cx-4:.1f}" y1="{y(v-se):.1f}" x2="{cx+4:.1f}" y2="{y(v-se):.1f}" class="se"/>'
                 f'<text x="{cx:.1f}" y="{height-B+14}" class="lab" text-anchor="middle">{esc(r["label"])}</text>'
                 + (f'<text x="{cx:.1f}" y="{height-B+27}" class="sub" text-anchor="middle">{esc(sublabels[i])}</text>' if sublabels else '')
                 + f'<text x="{cx:.1f}" y="{height-6}" class="n" text-anchor="middle">{int(r["n"])}</text></g>')
    if note:
        s.append(f'<text x="{width-R}" y="{T+10}" class="note" text-anchor="end">{esc(note)}</text>')
    s.append("</svg>")
    return "".join(s)


def heat(cells, width=900, cell_h=22):
    L, T = 44, 26; cw = (width - L - 8)/24; height = T + 7*cell_h + 30
    s = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="EV by weekday and hour">']
    for h in range(24):
        s.append(f'<text x="{L+cw*(h+0.5):.1f}" y="{T-8}" class="tick" text-anchor="middle">{h:02d}</text>')
    for d in range(7):
        s.append(f'<text x="{L-6}" y="{T+cell_h*(d+0.5)+4:.1f}" class="tick" text-anchor="end">{DOW[d]}</text>')
    look = {(int(c["dow"]), int(c["hour"])): c for c in cells}
    for d in range(7):
        for h in range(24):
            c = look.get((d, h)); x = L + cw*h + 1; yy = T + cell_h*d + 1
            if c is None or c["n"] < MIN_N:
                s.append(f'<rect x="{x:.1f}" y="{yy}" width="{cw-2:.1f}" height="{cell_h-2}" class="cell none" data-tip="{DOW[d]} {h:02d}:00 UTC: {int(c["n"]) if c else 0} spikes (too few)"/>')
                continue
            v = c["ev15"]; a = abs(v)
            step = 0 if a < 0.01 else 1 if a < 0.03 else 2 if a < 0.06 else 3
            cls = "d0" if step == 0 else f'{"b" if v > 0 else "r"}{step}'
            tip = f'{DOW[d]} {h:02d}:00 UTC ({(h+8)%24:02d}:00 SGT): EV {fmt_pct(v,2)} ±{c["se15"]*100:.2f}, win {c["win15"]*100:.0f}%, W/D/L {c["user_win"]*100:.0f}/{c["user_draw"]*100:.0f}/{c["user_loss"]*100:.0f}%, n={int(c["n"])}'
            s.append(f'<rect x="{x:.1f}" y="{yy}" width="{cw-2:.1f}" height="{cell_h-2}" rx="3" class="cell {cls}" data-tip="{esc(tip)}" tabindex="0"/>')
    # legend
    ly = T + 7*cell_h + 12; lx = L
    for cls, lab in (("r3", "≤ −6%"), ("r2", "−6…−3"), ("r1", "−3…−1"), ("d0", "±1%"), ("b1", "+1…+3"), ("b2", "+3…+6"), ("b3", "≥ +6%"), ("none", "< 5 spikes")):
        s.append(f'<rect x="{lx}" y="{ly}" width="14" height="10" rx="2" class="cell {cls}"/><text x="{lx+18}" y="{ly+9}" class="sub">{lab}</text>')
        lx += 18 + 7*len(lab) + 14
    s.append("</svg>")
    return "".join(s)


def weeks(rows, width=900, height=220, yr=0.08):
    L, R, T, B = 44, 12, 14, 30
    n = len(rows); pw = width - L - R; ph = height - T - B; slot = pw/n; bw = max(2, slot*0.7)
    y = lambda v: T + (1 - (v + yr)/(2*yr))*ph           # noqa: E731
    s = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="EV by week">']
    for v in (-yr, -yr/2, 0, yr/2, yr):
        s.append(f'<line x1="{L}" y1="{y(v):.1f}" x2="{width-R}" y2="{y(v):.1f}" class="{"base" if v == 0 else "grid"}"/>'
                 f'<text x="{L-6}" y="{y(v)+4:.1f}" class="tick" text-anchor="end">{v*100:+.0f}%</text>')
    last_m = None
    for i, r in enumerate(rows):
        cx = L + slot*(i + 0.5); v = max(-yr, min(yr, r["ev15"])); cls = "pos" if r["ev15"] >= 0 else "neg"
        top, bot = (y(v), y(0)) if v >= 0 else (y(0), y(v))
        tip = f'week of {r["week"]}: EV {fmt_pct(r["ev15"],2)} ±{r["se15"]*100:.2f}, win {r["win15"]*100:.0f}%, W/D/L {r["user_win"]*100:.0f}/{r["user_draw"]*100:.0f}/{r["user_loss"]*100:.0f}%, n={int(r["n"])}'
        s.append(f'<g class="bar{" thin" if r["n"] < MIN_N else ""}" data-tip="{esc(tip)}" tabindex="0">'
                 f'<rect x="{cx-slot/2:.1f}" y="{T}" width="{slot:.1f}" height="{ph}" class="hit"/>'
                 f'<rect x="{cx-bw/2:.1f}" y="{top:.1f}" width="{bw:.1f}" height="{max(bot-top,1):.1f}" rx="1.5" class="{cls}"/></g>')
        m = r["week"][:7]
        if m != last_m and r["week"][8:] <= "07":
            s.append(f'<text x="{cx:.1f}" y="{height-10}" class="sub" text-anchor="middle">{m[2:]}</text>'); last_m = m
    s.append("</svg>")
    return "".join(s)


def wdl_strip(rows, width=900) -> str:
    """One horizontal stacked bar per row: win | draw | loss shares of the +10/-5 race
    (the user's reading). Shares are labeled inside the segment when it is wide enough."""
    L, R, rh, gap = 92, 12, 22, 8
    H = len(rows) * (rh + gap) + 6
    pw = width - L - R
    s = [f'<svg viewBox="0 0 {width} {H}" width="100%" role="img" aria-label="win draw loss by bucket">']
    for i, r in enumerate(rows):
        y0 = 3 + i * (rh + gap); x = L
        tip = f'{r["label"]}: win {r["user_win"]*100:.0f}% · draw {r["user_draw"]*100:.0f}% · loss {r["user_loss"]*100:.0f}% · n={int(r["n"])}'
        s.append(f'<g class="bar" data-tip="{esc(tip)}" tabindex="0"><text x="{L-8}" y="{y0+rh/2+4}" text-anchor="end" class="lbl">{esc(r["label"])}</text>')
        for key, cls in (("user_win", "pos"), ("user_draw", "mid"), ("user_loss", "neg")):
            w = pw * r[key]
            s.append(f'<rect x="{x:.1f}" y="{y0}" width="{max(w-2,0):.1f}" height="{rh}" rx="3" class="seg {cls}"/>')
            if w > 44:
                s.append(f'<text x="{x+w/2:.1f}" y="{y0+rh/2+4}" text-anchor="middle" class="seglbl">{r[key]*100:.0f}%</text>')
            x += w
        s.append(f'<text x="{width-R}" y="{y0+rh/2+4}" text-anchor="end" class="lbl">n={int(r["n"])}</text></g>')
    s.append('</svg>')
    return "".join(s)


# ------------------------------------------------------------------- page --
def page(band: str, d: dict, scale: dict) -> str:
    wk, we = d["weekend"]["weekday"], d["weekend"]["weekend"]
    diff = we["ev15"] - wk["ev15"]; se = (we["se15"]**2 + wk["se15"]**2) ** 0.5; z = diff/se if se else 0
    verdict = ("indistinguishable from weekdays at this sample size" if abs(z) < 1 else
               f"{'worse' if diff < 0 else 'better'} than weekdays, suggestive but not established ({abs(z):.1f} SE)" if abs(z) < 2 else
               f"clearly {'worse' if diff < 0 else 'better'} than weekdays ({abs(z):.1f} SE)")
    dow_rows = [{**r, "label": DOW[int(r["dow"])]} for r in sorted(d["dow"], key=lambda r: r["dow"])]
    hour_rows = [{**r, "label": f'{int(r["hour"]):02d}'} for r in sorted(d["hour"], key=lambda r: r["hour"])]
    sgt = [f'{(int(r["hour"])+8)%24:02d}' for r in hour_rows]
    hs = [r for r in hour_rows if r["n"] >= 25]; best = max(hs, key=lambda r: r["ev15"]); worst = min(hs, key=lambda r: r["ev15"])
    sess = d["session"]
    sess_rows = "".join(f'<tr><td>{esc(r["session"])} UTC</td><td class="num">{int(r["n"])}</td><td class="num">{r["win15"]*100:.0f}%</td>'
                        f'<td class="num {"pos" if r["ev15"]>=0 else "neg"}">{fmt_pct(r["ev15"],2)}</td><td class="num">±{r["se15"]*100:.2f}</td><td class="num">{r["big"]*100:.0f}%</td><td class="num">{r["user_win"]*100:.0f} / {r["user_draw"]*100:.0f} / {r["user_loss"]*100:.0f}</td></tr>' for r in sess)
    tbl = "".join(f'<tr><td>{DOW[int(r["dow"])]}</td><td class="num">{int(r["n"])}</td><td class="num">{r["win15"]*100:.0f}%</td><td class="num">{fmt_pct(r["ev15"],2)}</td><td class="num">±{r["se15"]*100:.2f}</td><td class="num">{fmt_pct(r["ev10"],2)}</td><td class="num">{r["user_win"]*100:.0f} / {r["user_draw"]*100:.0f} / {r["user_loss"]*100:.0f}</td></tr>' for r in dow_rows)
    tbl += "".join(f'<tr><td>{int(r["hour"]):02d}:00 UTC</td><td class="num">{int(r["n"])}</td><td class="num">{r["win15"]*100:.0f}%</td><td class="num">{fmt_pct(r["ev15"],2)}</td><td class="num">±{r["se15"]*100:.2f}</td><td class="num">{fmt_pct(r["ev10"],2)}</td><td class="num">{r["user_win"]*100:.0f} / {r["user_draw"]*100:.0f} / {r["user_loss"]*100:.0f}</td></tr>' for r in hour_rows)
    return f"""<title>Spike Timing {band}</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500&display=swap">
<style>
/* Layout: one column of charts, summary first; same scale on all three band pages. */
:root{{
  --bg:#f9f9f7; --surface:#fcfcfb; --ink:#0b0b0b; --ink2:#52514e; --ink3:#898781;
  --grid:#e1e0d9; --base:#c3c2b7; --rule:rgba(11,11,11,.10);
  --pos:#2a78d6; --neg:#e34948; --d0:#f0efec;
  --b1:#9ec5f4; --b2:#5598e7; --b3:#1c5cab; --r1:#f4b8b7; --r2:#ee7f7e; --r3:#c93838;
  --sans:"IBM Plex Sans",ui-sans-serif,system-ui,sans-serif; --mono:"IBM Plex Mono",ui-monospace,SFMono-Regular,monospace;
}}
@media (prefers-color-scheme:dark){{:root:not([data-theme="light"]){{
  --bg:#0d0d0d; --surface:#1a1a19; --ink:#f0efec; --ink2:#c3c2b7; --ink3:#898781;
  --grid:#2c2c2a; --base:#383835; --rule:rgba(255,255,255,.10);
  --pos:#3987e5; --neg:#e66767; --d0:#383835;
  --b1:#5598e7; --b2:#86b6ef; --b3:#b7d3f6; --r1:#e66767; --r2:#ef9a9a; --r3:#f6c4c4; color-scheme:dark}}}}
:root[data-theme="dark"]{{
  --bg:#0d0d0d; --surface:#1a1a19; --ink:#f0efec; --ink2:#c3c2b7; --ink3:#898781;
  --grid:#2c2c2a; --base:#383835; --rule:rgba(255,255,255,.10);
  --pos:#3987e5; --neg:#e66767; --d0:#383835;
  --b1:#5598e7; --b2:#86b6ef; --b3:#b7d3f6; --r1:#e66767; --r2:#ef9a9a; --r3:#f6c4c4; color-scheme:dark}}
body{{background:var(--bg);color:var(--ink);font-family:var(--sans);margin:0;line-height:1.5}}
.wrap{{max-width:60rem;margin:0 auto;padding-block:28px 56px;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}}
h1{{font-size:clamp(1.35rem,3vw,1.85rem);margin:0 0 6px;letter-spacing:-.02em;text-wrap:balance}}
h2{{font-size:1.02rem;margin:30px 0 8px;font-weight:600}}
.sub{{color:var(--ink2);margin:0 0 4px;max-width:65ch}}
.meta{{color:var(--ink3);font-family:var(--mono);font-size:11.5px;margin:0 0 18px}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;margin:12px 0 8px}}
.tile{{background:var(--surface);border:1px solid var(--rule);border-radius:10px;padding:12px 14px}}
.tile .k{{font-size:10.5px;letter-spacing:.07em;text-transform:uppercase;color:var(--ink3);font-weight:600}}
.tile .v{{font-size:1.7rem;font-weight:600;line-height:1.15;margin:4px 0 2px}}
.tile .d{{font-family:var(--mono);font-size:11.5px;color:var(--ink2)}}
.seg.pos{{fill:var(--pos)}} .seg.neg{{fill:var(--neg)}} .seg.mid{{fill:var(--ink3);opacity:.45}}
.seglbl{{font-family:var(--mono);font-size:10.5px;fill:#fff;font-weight:600}} .lbl{{font-family:var(--mono);font-size:11px;fill:var(--ink2)}}
.legend{{display:flex;gap:16px;font-size:12px;color:var(--ink2);margin:6px 2px 0}} .legend .sw{{display:inline-block;width:12px;height:12px;border-radius:3px;vertical-align:-2px;margin-right:5px}}
.legend .sw.pos{{background:var(--pos)}} .legend .sw.neg{{background:var(--neg)}} .legend .sw.mid{{background:var(--ink3);opacity:.45}}
.verdict{{margin:6px 0 0;color:var(--ink2)}}
.card{{background:var(--surface);border:1px solid var(--rule);border-radius:10px;padding:10px 12px 6px}}
svg{{display:block;width:100%;height:auto;overflow:visible}}
.grid{{stroke:var(--grid);stroke-width:1}} .base{{stroke:var(--base);stroke-width:1}}
.tick,.lab,.sub,.n,.note{{font-family:var(--mono);fill:var(--ink3);font-size:11px}} .lab{{fill:var(--ink2)}} .n{{font-size:10px}}
.pos{{fill:var(--pos)}} .neg{{fill:var(--neg)}} .se{{stroke:var(--ink2);stroke-width:1.2}}
.bar .hit{{fill:transparent}} .bar:hover rect:not(.hit),.bar:focus rect:not(.hit){{filter:brightness(1.12)}} .bar.thin rect:not(.hit){{opacity:.45}}
.bar:focus{{outline:none}} .bar:focus-visible rect:not(.hit){{stroke:var(--ink);stroke-width:1.5}}
.cell.none{{fill:var(--surface);stroke:var(--grid)}} .cell.d0{{fill:var(--d0)}}
.cell.b1{{fill:var(--b1)}} .cell.b2{{fill:var(--b2)}} .cell.b3{{fill:var(--b3)}} .cell.r1{{fill:var(--r1)}} .cell.r2{{fill:var(--r2)}} .cell.r3{{fill:var(--r3)}}
.cell:hover,.cell:focus-visible{{stroke:var(--ink);stroke-width:1.5;outline:none}}
table{{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}} th,td{{padding:6px 8px;border-bottom:1px solid var(--grid);text-align:left}} th{{color:var(--ink3);font-weight:600;font-size:11px;letter-spacing:.05em;text-transform:uppercase}}
td.num,th.num{{text-align:right}} td.pos{{color:var(--pos);font-weight:600}} td.neg{{color:var(--neg);font-weight:600}}
.scroll{{overflow-x:auto}} details{{margin-top:14px}} summary{{cursor:pointer;color:var(--ink2)}}
#tip{{position:fixed;pointer-events:none;background:var(--ink);color:var(--bg);font-family:var(--mono);font-size:11.5px;padding:6px 8px;border-radius:6px;display:none;max-width:280px;z-index:9}}
.note-p{{color:var(--ink2);font-size:13.5px;max-width:65ch}}
@media (prefers-reduced-motion:reduce){{*{{transition:none!important}}}}
</style>
<div class="wrap">
  <h1>Spike timing &middot; score {band}</h1>
  <p class="sub">When do spikes in this band pay and when do they not? Every Binance spike the scorer placed in the {band} band over the last two years, by weekday, hour and week.</p>
  <p class="meta">{d["n"]:,} spikes &middot; Nov 2024 &rarr; Sep 2026 &middot; {d["weeks"]} weeks &middot; outcome = the +15/&minus;15 bracket within 24h, fee charged &middot; EV = mean payoff per trade &middot; whiskers = &plusmn;1 standard error &middot; W/D/L = win / draw / loss of the +10/&minus;5 race (defined below)</p>

  <h2>Weekend vs weekday</h2>
  <div class="tiles">
    <div class="tile"><div class="k">Weekdays</div><div class="v {"pos" if wk["ev15"]>=0 else "neg"}" style="color:var(--{"pos" if wk["ev15"]>=0 else "neg"})">{fmt_pct(wk["ev15"],2)}</div><div class="d">&plusmn;{wk["se15"]*100:.2f} &middot; win {wk["win15"]*100:.0f}% &middot; n={int(wk["n"])}</div></div>
    <div class="tile"><div class="k">Weekends</div><div class="v" style="color:var(--{"pos" if we["ev15"]>=0 else "neg"})">{fmt_pct(we["ev15"],2)}</div><div class="d">&plusmn;{we["se15"]*100:.2f} &middot; win {we["win15"]*100:.0f}% &middot; n={int(we["n"])}</div></div>
    <div class="tile"><div class="k">Weekend &minus; weekday</div><div class="v">{diff*100:+.2f}pp</div><div class="d">{abs(z):.1f} standard errors apart</div></div>
  </div>
  <p class="verdict">In this band weekends are <b>{verdict}</b> on the bracket&rsquo;s payoff.</p>

  <h2>Win / draw / loss (your reading)</h2>
  <p class="sub"><b>Win</b> = reached +10% before dipping 5% below entry &middot; <b>Draw</b> = touched neither +10% nor &minus;5% in 24h &middot; <b>Loss</b> = everything else. Same-bar touches of both count as a loss.</p>
  <div class="card">{wdl_strip([{**wk, "label": "Weekdays"}, {**we, "label": "Weekends"}] + [{**r, "label": DOW[int(r["dow"])]} for r in dow_rows])}</div>
  <p class="sub" style="margin-top:8px">By session (UTC):</p>
  <div class="card">{wdl_strip([{**r, "label": r["session"]} for r in sess])}</div>
  <div class="legend"><span><i class="sw pos"></i>win</span><span><i class="sw mid"></i>draw</span><span><i class="sw neg"></i>loss</span></div>

  <h2>By day of week (UTC)</h2>
  <div class="card">{bars(dow_rows, "EV by weekday", yr=scale["dow"])}</div>

  <h2>By hour of day</h2>
  <p class="sub">Top row is UTC, second row the same hour in Singapore / Hong Kong (UTC+8). Bars with fewer than {MIN_N} spikes are faded. Best hour with 25+ spikes: <b>{int(best["hour"]):02d}:00 UTC</b> ({fmt_pct(best["ev15"],1)}, n={int(best["n"])}); worst: <b>{int(worst["hour"]):02d}:00 UTC</b> ({fmt_pct(worst["ev15"],1)}, n={int(worst["n"])}).</p>
  <div class="card">{bars(hour_rows, "EV by hour", yr=scale["hour"], sublabels=sgt, note="second row: SGT / HKT")}</div>

  <h2>By session</h2>
  <div class="card scroll"><table><thead><tr><th>Session</th><th class="num">Spikes</th><th class="num">Win</th><th class="num">EV / trade</th><th class="num">&plusmn;SE</th><th class="num">Reached +20%</th><th class="num">W / D / L</th></tr></thead><tbody>{sess_rows}</tbody></table></div>

  <h2>Day &times; hour</h2>
  <p class="sub">Each cell is one weekday-hour over two years. Cells with fewer than {MIN_N} spikes are left blank; with 168 cells, a few extreme ones are expected by chance even if nothing is going on.</p>
  <div class="card">{heat(d["heat"])}</div>

  <h2>By week</h2>
  <p class="sub">Mean payoff per trade in each week; bars are clipped at &plusmn;{int(scale["week"]*100)}%. Hover for the week&rsquo;s numbers.</p>
  <div class="card">{weeks(sorted(d["week"], key=lambda r: r["week"]), yr=scale["week"])}</div>

  <h2>How to read this</h2>
  <p class="note-p">The whiskers are the honest part. A bar whose whisker crosses zero is not distinguishable from zero at this sample size, and two bars whose whiskers overlap are not distinguishable from each other. Hours with 25&ndash;60 spikes carry standard errors of 1&ndash;2 points, so only differences of several points mean anything, and with 24 hours &times; 7 days on the page the largest cells will look dramatic by chance alone. The same scale is used on all three band pages so the bands compare directly.</p>
  <details><summary>All numbers (table view)</summary><div class="scroll"><table><thead><tr><th>Bucket</th><th class="num">Spikes</th><th class="num">Win (+15/&minus;15)</th><th class="num">EV +15/&minus;15</th><th class="num">&plusmn;SE</th><th class="num">EV +10/&minus;5</th><th class="num">W / D / L</th></tr></thead><tbody>{tbl}</tbody></table></div></details>
</div>
<div id="tip" role="tooltip"></div>
<script>
const tip=document.getElementById('tip');
function show(e,t){{tip.textContent=t;tip.style.display='block';move(e);}}
function move(e){{const x=(e.clientX||0)+12,y=(e.clientY||0)+14;tip.style.left=Math.min(x,innerWidth-tip.offsetWidth-8)+'px';tip.style.top=Math.min(y,innerHeight-tip.offsetHeight-8)+'px';}}
document.querySelectorAll('[data-tip]').forEach(el=>{{
  el.addEventListener('mouseenter',e=>show(e,el.dataset.tip));el.addEventListener('mousemove',move);
  el.addEventListener('mouseleave',()=>tip.style.display='none');
  el.addEventListener('focus',e=>{{const r=el.getBoundingClientRect();show({{clientX:r.left+r.width/2,clientY:r.top}},el.dataset.tip);}});
  el.addEventListener('blur',()=>tip.style.display='none');
}});
</script>
"""


def main() -> int:
    D = json.load(open(OUT_DIR / "band_timing.json"))
    # one scale per chart type across the three bands, rounded up to a clean step
    def top(key, pad=True):
        m = max(abs(r["ev15"]) + (r["se15"] if pad else 0) for b in D.values() for r in b[key] if r["n"] >= MIN_N)
        return float(np.ceil(m*100/2)*2/100)
    scale = {"dow": top("dow"), "hour": top("hour"), "week": 0.08}
    print(f"scales: {scale}")
    for band, d in D.items():
        slug = band.replace(".", "").replace("-", "-")
        p = SCRATCH / f"timing-{slug}.html"
        p.write_text(page(band, d, scale), encoding="utf8")
        print(f"wrote {p.name}: {p.stat().st_size/1024:.0f} KB  n={d['n']:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
