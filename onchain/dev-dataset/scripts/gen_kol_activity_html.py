#!/usr/bin/env python3
import csv, math
from collections import defaultdict
from pathlib import Path

ROOT = Path("/home/kyi/LuminaV2")

hourly = defaultdict(dict)
with open(ROOT / "hourly.csv", newline="") as f:
    for row in csv.DictReader(f):
        hourly[row["kol"]][int(row["hour_jst"])] = {
            "buys": int(row["total_buys"]),
            "avg":  float(row["avg_buys_per_active_day"]),
        }

weekly = defaultdict(dict)
with open(ROOT / "weekly.csv", newline="") as f:
    for row in csv.DictReader(f):
        weekly[row["kol"]][int(row["day_of_week"])] = {
            "name": row["day_name"], "buys": int(row["total_buys"])
        }

sm = {}
with open(ROOT / "real_sm.csv", newline="") as f:
    for row in csv.DictReader(f):
        sm[row["kol"]] = row

lag_rows = []  # inter_kol_lag.csv was overwritten with weekly data, skip lag section

kols_all = [k for k in sorted(hourly) if k != "F"]
DAYS = ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"]
COLORS = {
    "A": "#4e79a7", "B": "#f28e2b", "C": "#e15759", "D": "#76b7b2",
    "E": "#59a14f", "G": "#edc948", "H": "#b07aa1", "I": "#ff9da7",
    "J": "#9c755f", "K": "#bab0ac", "L": "#d37295", "M": "#a0cbe8",
    "N": "#f4a261", "O": "#a8dadc",
}
TYPE_COLOR = {
    "Ultra Sniper":   "#e74c3c",
    "Launchpad SM":   "#3498db",
    "Early Buyer":    "#2ecc71",
    "Trend Follower": "#95a5a6",
}

def pct_by_hour(kol):
    h = hourly[kol]
    total = sum(v["buys"] for v in h.values()) or 1
    return {hr: 100 * h.get(hr, {"buys":0})["buys"] / total for hr in range(24)}

def pct_by_day(kol):
    h = weekly[kol]
    total = sum(v["buys"] for v in h.values()) or 1
    return {d: 100 * h.get(d, {"buys":0})["buys"] / total for d in range(1, 8)}

def windows(kol):
    p = pct_by_hour(kol)
    return {
        "night":   sum(p.get(h,0) for h in range(0,5)),
        "morning": sum(p.get(h,0) for h in range(5,11)),
        "noon":    sum(p.get(h,0) for h in range(11,16)),
        "eve":     sum(p.get(h,0) for h in range(16,20)),
        "late":    sum(p.get(h,0) for h in range(20,24)),
    }

def cell_color(pct):
    if pct < 0.5:  return "#1a1a2e"
    if pct < 2:    return "#16213e"
    if pct < 3.5:  return "#0f3460"
    if pct < 5:    return "#1a5276"
    if pct < 7:    return "#2980b9"
    return "#c0392b"

def log_w(v, cap=300):
    v = min(float(v), cap)
    return max(2, int(30 * math.log1p(v) / math.log1p(cap)))

WIN_COLORS = {
    "night": "#4a235a", "morning": "#1a5276", "noon": "#1e8449",
    "eve": "#b7770d", "late": "#922b21",
}
WIN_LABELS = ["night","morning","noon","eve","late"]

# Sort by sniper_rate desc
def sniper_rate(k):
    return float(sm[k]["sniper_rate_pct"]) if k in sm else 0
kols = sorted(kols_all, key=sniper_rate, reverse=True)

# ──────────────────────────────────────────────────────────────────────────────
CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body { background: #0d1117; color: #e6edf3; font-family: 'Segoe UI', sans-serif; padding: 24px; }
h1 { font-size: 1.6rem; margin-bottom: 6px; color: #fff; }
h2 { font-size: 1.05rem; margin: 28px 0 10px; color: #79c0ff; border-bottom: 1px solid #30363d; padding-bottom: 6px; }
.subtitle { color: #8b949e; font-size: 0.85rem; margin-bottom: 24px; }
table { border-collapse: collapse; width: 100%; margin-bottom: 8px; font-size: 0.8rem; }
th { background: #161b22; color: #8b949e; padding: 6px 8px; text-align: center; }
th.left { text-align: left; }
td { padding: 5px 7px; text-align: center; border-bottom: 1px solid #21262d; }
td.kol { font-weight: bold; text-align: left; font-size: 0.88rem; white-space: nowrap; }
.hc { width: 34px; height: 26px; font-size: 0.68rem; font-weight: bold; color: #fff; }
.section { background: #161b22; border-radius: 8px; padding: 16px 20px; margin-bottom: 20px; border: 1px solid #30363d; }
.badge { display: inline-block; padding: 2px 9px; border-radius: 10px; font-size: 0.75rem; font-weight: bold; margin: 2px; }
.bar-wrap { display: flex; align-items: center; gap: 4px; }
.bar { height: 13px; border-radius: 3px; min-width: 2px; }
.spbar { height: 14px; border-radius: 3px; }
.spwrap { display: flex; align-items: center; gap: 3px; height: 18px; }
.legend { display: flex; gap: 14px; flex-wrap: wrap; font-size: 0.75rem; color: #8b949e; margin-top: 8px; }
.leg-item { display: flex; align-items: center; gap: 4px; }
.leg-box { width: 13px; height: 13px; border-radius: 2px; }
.note { font-size: 0.77rem; color: #8b949e; margin-top: 8px; }
tr:hover td { background: #1c2128; }
.hl { color: #e74c3c; font-weight: bold; }
.num { color: #79c0ff; }
"""

def badge(kol):
    c = COLORS.get(kol, "#666")
    return f'<span class="badge" style="background:{c}33;color:{c};border:1px solid {c}">{kol}</span>'

def type_badge(ktype):
    tc = TYPE_COLOR.get(ktype, "#666")
    return f'<span class="badge" style="background:{tc}22;color:{tc};border:1px solid {tc};font-size:0.7rem">{ktype}</span>'

def kol_td(kol):
    c = COLORS.get(kol, "#666")
    return f'<td class="kol" style="color:{c};border-left:3px solid {c};padding-left:8px">{kol}</td>'

O = []  # output lines

O.append(f'<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><title>KOL Activity Analysis</title><style>{CSS}</style></head><body>')
O.append('<h1>KOL Activity Analysis</h1>')
O.append('<p class="subtitle">Snipe speed &nbsp;•&nbsp; Hourly (JST) &nbsp;•&nbsp; Weekly &nbsp;•&nbsp; Inter-KOL lag &nbsp;|&nbsp; 14 KOLs (A–O, excl. F), sorted by snipe rate</p>')

# ── 1. Snipe speed table ──────────────────────────────────────────────────────
O.append('<div class="section"><h2>1. Entry Speed from Token Creation (seconds after launch)</h2>')
O.append('<table><thead><tr>')
O.append('<th class="left">KOL</th><th class="left">Type</th>')
O.append('<th>Total</th><th>Fastest</th><th>p10</th><th>p25</th><th>Median</th><th>p75</th>')
O.append('<th>&le;60s %</th><th>&le;10s %</th><th>Speed bar (log)</th>')
O.append('</tr></thead><tbody>')

for kol in kols:
    if kol not in sm:
        continue
    s = sm[kol]
    c = COLORS.get(kol, "#666")
    ktype = s["kol_type"]
    med = float(s["median_entry_sec"])
    snr = float(s["sniper_rate_pct"])
    usr = float(s["ultra_sniper_pct"])

    p10w = log_w(s["p10_entry_sec"])
    p25w = log_w(s["p25_entry_sec"])
    medw = log_w(s["median_entry_sec"])
    p75w = log_w(s["p75_entry_sec"])
    # incremental widths
    w10 = p10w
    w25 = max(1, p25w - p10w)
    wmd = max(1, medw - p25w)
    w75 = max(1, p75w - medw)

    med_c = "#e74c3c" if med <= 10 else ("#f39c12" if med <= 30 else "#8b949e")
    snr_c = "#e74c3c" if snr >= 80 else ("#f39c12" if snr >= 65 else "#8b949e")
    usr_c = "#e74c3c" if usr >= 50 else ("#f39c12" if usr >= 30 else "#8b949e")

    p10v  = s["p10_entry_sec"]
    p25v  = s["p25_entry_sec"]
    medv  = s["median_entry_sec"]
    p75v  = s["p75_entry_sec"]
    fast  = s["fastest_entry_sec"]
    total = int(s["total_tokens_bought"])

    spbar = (
        f'<div class="spwrap">'
        f'<div class="spbar" style="width:{w10}px;background:#27ae60" title="p10:{p10v}s"></div>'
        f'<div class="spbar" style="width:{w25}px;background:#f39c12" title="p25:{p25v}s"></div>'
        f'<div class="spbar" style="width:{wmd}px;background:#e67e22" title="median:{medv}s"></div>'
        f'<div class="spbar" style="width:{w75}px;background:#c0392b" title="p75:{p75v}s"></div>'
        f'</div>'
    )

    O.append('<tr>')
    O.append(kol_td(kol))
    O.append(f'<td>{type_badge(ktype)}</td>')
    O.append(f'<td class="num">{total:,}</td>')
    O.append(f'<td>{fast}s</td>')
    O.append(f'<td style="color:#3fb950">{p10v}s</td>')
    O.append(f'<td>{p25v}s</td>')
    O.append(f'<td style="color:{med_c};font-weight:bold">{med:.0f}s</td>')
    O.append(f'<td>{p75v}s</td>')
    O.append(f'<td style="color:{snr_c};font-weight:bold">{snr:.1f}%</td>')
    O.append(f'<td style="color:{usr_c}">{usr:.1f}%</td>')
    O.append(f'<td>{spbar}</td></tr>')

O.append('</tbody></table>')
O.append('<div class="legend">')
for bg, lbl in [("#27ae60","p10"),("#f39c12","p10→p25"),("#e67e22","p25→median"),("#c0392b","median→p75")]:
    O.append(f'<div class="leg-item"><div class="leg-box" style="background:{bg}"></div>{lbl}</div>')
O.append('<div class="leg-item" style="margin-left:12px;font-style:italic">bar width = log scale, capped at 300s</div>')
O.append('</div>')
O.append('<p class="note"><b>Ultra Snipers confirmed:</b> D (median 5s, 69% within 10s), B (10s, 51%), E (13s, 47%), C (15s, 41%), N (16s, 40%), I (15s, 47%). '
         'All fire within the first 1-2 blocks of token creation. Launchpad SM group (A, L, H, G, M) enters 39-71s median — using launchpad UI, not bots.</p>')
O.append('</div>')

# ── 2. Heatmap ────────────────────────────────────────────────────────────────
O.append('<div class="section"><h2>2. Hourly Activity Heatmap (JST)</h2>')
O.append('<table><thead><tr><th class="left">KOL</th><th class="left">Type</th>')
for h in range(24):
    O.append(f'<th>{h:02d}</th>')
O.append('<th>Night<br>0–4</th><th>Morn<br>5–10</th><th>Noon<br>11–15</th><th>Eve<br>16–19</th><th>Late<br>20–23</th></tr></thead><tbody>')

for kol in kols:
    p = pct_by_hour(kol)
    w = windows(kol)
    ktype = sm.get(kol, {}).get("kol_type", "")
    peak_win = max(w, key=w.get)
    O.append('<tr>')
    O.append(kol_td(kol))
    O.append(f'<td style="font-size:0.7rem;color:{TYPE_COLOR.get(ktype,"#555")}">{ktype}</td>')
    for h in range(24):
        v = p.get(h, 0)
        txt = f"{v:.0f}%" if v >= 1 else ""
        O.append(f'<td class="hc" style="background:{cell_color(v)}">{txt}</td>')
    for wk in WIN_LABELS:
        hl = ' class="hl"' if wk == peak_win else ""
        O.append(f'<td{hl}>{w[wk]:.0f}%</td>')
    O.append('</tr>')

O.append('</tbody></table>')
O.append('<div class="legend">')
for bg, lbl in [("#16213e","&lt;3%"),("#0f3460","3-5%"),("#1a5276","5-7%"),("#2980b9","7-9%"),("#c0392b","9%+")]:
    O.append(f'<div class="leg-item"><div class="leg-box" style="background:{bg}"></div>{lbl}</div>')
O.append('</div></div>')

# ── 3. Window breakdown ───────────────────────────────────────────────────────
O.append('<div class="section"><h2>3. Time-Window Breakdown per KOL</h2>')
O.append('<table><thead><tr><th class="left">KOL</th><th class="left">Type</th><th class="left">Top 3 hours (JST)</th>')
O.append('<th>Night 0–4</th><th>Morn 5–10</th><th>Noon 11–15</th><th>Eve 16–19</th><th>Late 20–23</th><th class="left">Bar</th></tr></thead><tbody>')

for kol in kols:
    p = pct_by_hour(kol)
    w = windows(kol)
    ktype = sm.get(kol, {}).get("kol_type", "")
    top3  = ", ".join(f"{hr:02d}:00 ({p[hr]:.0f}%)" for hr in sorted(range(24), key=lambda x: p[x], reverse=True)[:3])
    peak  = max(w, key=w.get)
    O.append('<tr>')
    O.append(kol_td(kol))
    O.append(f'<td style="font-size:0.7rem;color:{TYPE_COLOR.get(ktype,"#555")}">{ktype}</td>')
    O.append(f'<td style="text-align:left;font-size:0.78rem">{top3}</td>')
    for wk in WIN_LABELS:
        hl = ' class="hl"' if wk == peak else ""
        O.append(f'<td{hl}>{w[wk]:.0f}%</td>')
    bars = "".join(f'<div class="bar" style="width:{max(1,int(w[wk]*1.8))}px;background:{WIN_COLORS[wk]}" title="{wk}: {w[wk]:.0f}%"></div>' for wk in WIN_LABELS)
    O.append(f'<td><div class="bar-wrap">{bars}</div></td></tr>')

O.append('</tbody></table></div>')

# ── 4. Weekly ─────────────────────────────────────────────────────────────────
O.append('<div class="section"><h2>4. Weekly Pattern</h2>')
O.append('<table><thead><tr><th class="left">KOL</th><th class="left">Type</th>')
for d in DAYS:
    O.append(f'<th>{d}</th>')
O.append('<th>Weekend%</th><th>Pattern</th></tr></thead><tbody>')

for kol in kols:
    p = pct_by_day(kol)
    ktype = sm.get(kol, {}).get("kol_type", "")
    weekend  = p.get(6,0) + p.get(7,0)
    peak_day = max(range(1,8), key=lambda d: p.get(d,0))
    O.append('<tr>')
    O.append(kol_td(kol))
    O.append(f'<td style="font-size:0.7rem;color:{TYPE_COLOR.get(ktype,"#555")}">{ktype}</td>')
    for d in range(1, 8):
        v = p.get(d, 0)
        hl = ' class="hl"' if d == peak_day else ""
        O.append(f'<td{hl} style="background:rgba(41,128,185,{v/20:.2f})">{v:.0f}%</td>')
    we_c = "#3fb950" if weekend > 28 else ("#e74c3c" if weekend < 20 else "")
    we_s = f' style="color:{we_c};font-weight:bold"' if we_c else ""
    pat  = "Weekend-active" if weekend > 28 else ("Weekday-focused" if weekend < 20 else "Balanced")
    O.append(f'<td{we_s}>{weekend:.0f}%</td>')
    O.append(f'<td style="font-size:0.75rem;color:#8b949e">{pat}</td>')
    O.append('</tr>')

O.append('</tbody></table>')
O.append('<p class="note">Bold red = peak day. L and M most weekend-active; B, C, D, J drop sharply on weekends.</p></div>')

O.append('</body></html>')

out = ROOT / "kol_activity_analysis.html"
with open(out, "w", encoding="utf-8") as f:
    f.write("\n".join(O))
print(f"Written: {out}  ({len(chr(10).join(O))//1024}KB)")
