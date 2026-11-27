"""Generate complete D dev analysis markdown."""
import json, csv
from collections import defaultdict
from pathlib import Path

ROOT     = Path("/home/kyi/LuminaV2")
ANALYSIS = ROOT / "kol-dataset/analysis"

# ── Load ──────────────────────────────────────────────────────────────────────
trades = []
with open(ROOT / "kol-dataset/data/analysis/sniper_D.csv") as f:
    for row in csv.DictReader(f):
        row["token"]       = row["token"].lower()
        row["peak_x"]      = float(row["peak_x"])
        row["low_x"]       = float(row["low_x"])
        row["entry_mcap"]  = float(row["entry_mcap"])
        row["peak_mcap"]   = float(row["peak_mcap"])
        row["blocks_after"]= int(row["blocks_after"])
        row["multi_kol"]   = row["multi_kol"] == "1"
        for k in ("2x","3x","5x","10x","20x"):
            row[k] = row[k] == "1"
        trades.append(row)

with open(ANALYSIS / "creators_rpc.json") as f:
    rpc_cache = json.load(f)

token_info = {}
for p in [
    "bsc-analyzer/backtest_results/kol_dataset_enriched.jsonl",
    "bsc-analyzer/backtest_results/kol_dataset_90d_enriched.jsonl",
    "bsc-analyzer/backtest_results/Gold/kol_backtest_90d.jsonl",
    "bsc-analyzer/backtest_results/Gold/kol_backtest_merged.jsonl",
    "bsc-analyzer/backtest_results/Gold/kol_backtest_60d.jsonl",
]:
    fp = ROOT / p
    if not fp.exists(): continue
    with open(fp) as f:
        for line in f:
            try:
                d = json.loads(line.strip())
                ta = d.get("token_address","").lower()
                if ta and ta not in token_info:
                    token_info[ta] = d
            except: pass

for t in trades:
    tok = t["token"]
    if tok in token_info:
        info = token_info[tok]
        t["dev"] = (info.get("creator") or rpc_cache.get(tok) or "").lower()
        t["deployer_prior_launches"] = info.get("deployer_prior_launches")
        t["deployer_prior_grads"]    = info.get("deployer_prior_grads")
        t["deployer_grad_rate"]      = info.get("deployer_grad_rate")
        t["dev_buy_usd"]             = info.get("dev_buy_usd")
        t["dev_sell_usd"]            = info.get("dev_sell_usd")
    else:
        t["dev"] = rpc_cache.get(tok, "")
        t["deployer_prior_launches"] = None
        t["deployer_prior_grads"]    = None
        t["deployer_grad_rate"]      = None
        t["dev_buy_usd"]             = None
        t["dev_sell_usd"]            = None

# ── Build profiles ────────────────────────────────────────────────────────────
devs_map = defaultdict(list)
for t in trades:
    dev = t.get("dev", "")
    if dev:
        devs_map[dev].append(t)

profiles = []
for dev, toks in devs_map.items():
    n  = len(toks)
    px = [t["peak_x"] for t in toks]
    pl = next((t["deployer_prior_launches"] for t in toks if t["deployer_prior_launches"] is not None), None)
    pg = next((t["deployer_prior_grads"]    for t in toks if t["deployer_prior_grads"]    is not None), None)
    gr = next((t["deployer_grad_rate"]      for t in toks if t["deployer_grad_rate"]      is not None), None)
    also = sorted({kol for t in toks
                   for kol in (t["also_bought_by"].split("|") if t["also_bought_by"] else [])
                   if kol})
    profiles.append({
        "dev":      dev,
        "n":        n,
        "h2":       sum(1 for t in toks if t["2x"]),
        "h5":       sum(1 for t in toks if t["5x"]),
        "h10":      sum(1 for t in toks if t["10x"]),
        "r2":       sum(1 for t in toks if t["2x"]) / n,
        "r5":       sum(1 for t in toks if t["5x"]) / n,
        "avg_px":   sum(px) / n,
        "med_px":   sorted(px)[n // 2],
        "multi_n":  sum(1 for t in toks if t["multi_kol"]),
        "also":     also,
        "pl": pl, "pg": pg, "gr": gr,
        "tokens":   sorted(toks, key=lambda x: x["date"]),
    })
profiles.sort(key=lambda p: (-p["n"], -p["r2"]))

total  = len(trades)
multi  = [t for t in trades if t["multi_kol"]]
solo   = [t for t in trades if not t["multi_kol"]]

def bs(addr):      return f"https://bscscan.com/address/{addr}"
def pct(v):        return f"{v:.0%}"
def xf(v):         return f"{v:.1f}x"
def med(lst):      return sorted(lst)[len(lst)//2]
def r2(lst):       return sum(1 for t in lst if t["2x"]) / len(lst) if lst else 0
def r5(lst):       return sum(1 for t in lst if t["5x"]) / len(lst) if lst else 0

# ── Generate MD ───────────────────────────────────────────────────────────────
L = []
def A(s=""): L.append(s)

A("# KOL D — Complete Dev Wallet & Sniping Pattern Analysis")
A()
A("> **481 trades** | Feb 16 – Apr 4 2026 | **461/481 (95.8%)** with identified dev wallet")
A("> ")
A("> **159 unique dev wallets** | 66 repeat devs | 23 whale devs (≥5 tokens)")
A()

# ─── KEY INSIGHTS ─────────────────────────────────────────────────────────────
A("---")
A()
A("## Key Insights")
A()
A("### D Is a High-Frequency Sniper, Not a Curator")
A()
A(f"- **10 trades/day** across 48 active days")
A(f"- Overall: 2x={pct(sum(1 for t in trades if t['2x'])/total)} · 5x={pct(sum(1 for t in trades if t['5x'])/total)} · 10x={pct(sum(1 for t in trades if t['10x'])/total)}")
A(f"- Median peak: **{xf(med([t['peak_x'] for t in trades]))}** · Average: **{xf(sum(t['peak_x'] for t in trades)/total)}**")
A(f"- D alone is weak — his edge **only appears when other KOLs also buy**")
A()

A("### Multi-KOL vs Solo D")
A()
A("| | Trades | 2x% | 5x% | Median Peak |")
A("|---|---|---|---|---|")
A(f"| **Multi-KOL (D + others)** | **{len(multi)}** | **{pct(r2(multi))}** | **{pct(r5(multi))}** | **{xf(med([t['peak_x'] for t in multi]))}** |")
A(f"| Solo D only | {len(solo)} | {pct(r2(solo))} | {pct(r5(solo))} | {xf(med([t['peak_x'] for t in solo]))} |")
A()

A("### Entry Timing")
A()
A("| Blocks After Creation | Trades | 2x% | 5x% | Median Peak |")
A("|---|---|---|---|---|")
for label, subset in [
    ("0–3 (ultra-early)", [t for t in trades if t["blocks_after"] <= 3]),
    ("4–10",              [t for t in trades if 4 <= t["blocks_after"] <= 10]),
    ("11–30",             [t for t in trades if t["blocks_after"] > 10]),
]:
    n = len(subset)
    A(f"| {label} | {n} ({pct(n/total)}) | {pct(r2(subset))} | {pct(r5(subset))} | {xf(med([t['peak_x'] for t in subset]))} |")
A()

A("### Entry Market Cap")
A()
A("| Entry Mcap | Trades | 2x% | 5x% | Median Peak |")
A("|---|---|---|---|---|")
for label, lo, hi in [("<$5k", 0, 5000), ("$5k–$15k", 5000, 15000), (">$15k", 15000, 1e9)]:
    subset = [t for t in trades if lo <= t["entry_mcap"] < hi]
    n = len(subset)
    if not n: continue
    A(f"| {label} | {n} ({pct(n/total)}) | {pct(r2(subset))} | {pct(r5(subset))} | {xf(med([t['peak_x'] for t in subset]))} |")
A()

A("### Monthly Breakdown")
A()
A("| Month | Trades | 2x% | 5x% | Median Peak |")
A("|---|---|---|---|---|")
monthly = defaultdict(list)
for t in trades: monthly[t["date"][:7]].append(t)
for m in sorted(monthly):
    g = monthly[m]
    n = len(g)
    A(f"| {m} | {n} | {pct(r2(g))} | {pct(r5(g))} | {xf(med([t['peak_x'] for t in g]))} |")
A()

A("### Dev Prior-Launch History vs Outcome")
A("*(only for tokens with cached JSONL data, n=57)*")
A()
A("| Prior Launches | Trades | 2x% | 5x% | Median Peak |")
A("|---|---|---|---|---|")
has_pl = [t for t in trades if t["deployer_prior_launches"] is not None]
for label, lo, hi in [("0 (first ever)", 0, 1), ("1–5", 1, 6), ("6–20", 6, 21), ("21–99", 21, 100), ("100+", 100, 9999)]:
    subset = [t for t in has_pl if lo <= t["deployer_prior_launches"] < hi]
    n = len(subset)
    if not n: continue
    A(f"| {label} | {n} | {pct(r2(subset))} | {pct(r5(subset))} | {xf(med([t['peak_x'] for t in subset]))} |")
A()

# ─── DEV TIER TABLES ──────────────────────────────────────────────────────────
A("---")
A()
A("## Dev Wallet Tiers")
A()
A("### 🏆 Tier 1 — High Value (≥3 trades, 2x ≥ 65% or 5x ≥ 40%)")
A()
A("| Dev Wallet | Trades | 2x% | 5x% | 10x | Median | Avg | Prior L | Also Bought By |")
A("|---|---|---|---|---|---|---|---|---|")
t1 = [p for p in profiles if p["n"] >= 3 and (p["r2"] >= 0.65 or p["r5"] >= 0.40)]
for p in t1:
    also = ", ".join(p["also"]) or "—"
    pl   = str(p["pl"]) if p["pl"] is not None else "?"
    A(f"| [{p['dev']}]({bs(p['dev'])}) | {p['n']} | **{pct(p['r2'])}** | **{pct(p['r5'])}** | {p['h10']} | {xf(p['med_px'])} | {xf(p['avg_px'])} | {pl} | {also} |")
A()

A("### 🟡 Tier 2 — Moderate (≥3 trades, 2x 40–65%)")
A()
A("| Dev Wallet | Trades | 2x% | 5x% | 10x | Median | Avg | Prior L | Also Bought By |")
A("|---|---|---|---|---|---|---|---|---|")
t2 = [p for p in profiles if p["n"] >= 3 and 0.40 <= p["r2"] < 0.65 and p["r5"] < 0.40]
for p in t2:
    also = ", ".join(p["also"]) or "—"
    pl   = str(p["pl"]) if p["pl"] is not None else "?"
    A(f"| [{p['dev']}]({bs(p['dev'])}) | {p['n']} | {pct(p['r2'])} | {pct(p['r5'])} | {p['h10']} | {xf(p['med_px'])} | {xf(p['avg_px'])} | {pl} | {also} |")
A()

A("### 🔴 Tier 3 — Weak / Fade (≥3 trades, 2x < 40%)")
A()
A("| Dev Wallet | Trades | 2x% | 5x% | Median | Prior L | Also Bought By |")
A("|---|---|---|---|---|---|---|")
t3 = [p for p in profiles if p["n"] >= 3 and p["r2"] < 0.40]
for p in t3:
    also = ", ".join(p["also"]) or "—"
    pl   = str(p["pl"]) if p["pl"] is not None else "?"
    A(f"| [{p['dev']}]({bs(p['dev'])}) | {p['n']} | {pct(p['r2'])} | {pct(p['r5'])} | {xf(p['med_px'])} | {pl} | {also} |")
A()

A("### ⚪ One/Two-Shot Devs (1–2 trades)")
A()
A("| Dev Wallet | Trades | 2x% | Median | Also Bought By |")
A("|---|---|---|---|---|")
oneshot = sorted([p for p in profiles if p["n"] <= 2], key=lambda p: (-p["r2"], -p["med_px"]))
for p in oneshot:
    also = ", ".join(p["also"]) or "—"
    A(f"| [{p['dev']}]({bs(p['dev'])}) | {p['n']} | {pct(p['r2'])} | {xf(p['med_px'])} | {also} |")
A()

# ─── FULL DEV PROFILES ────────────────────────────────────────────────────────
A("---")
A()
A("## Full Dev Profiles")
A()
A("*All 159 devs, sorted by number of tokens D bought. Each entry includes every token D traded from that dev.*")
A()

for p in profiles:
    n    = p["n"]
    tier = "🏆" if (p["r2"] >= 0.65 or p["r5"] >= 0.40) and n >= 3 else \
           "🔴" if p["r2"] < 0.40 and n >= 3 else \
           "🟡" if n >= 3 else "⚪"
    pl_str = (f"{p['pl']} launches · {p['pg']} grads · {p['gr']:.1%} grad rate"
              if p["pl"] is not None else "no prior-launch data")
    also_str = ", ".join(p["also"]) if p["also"] else "D only"

    A(f"### {tier} [{p['dev']}]({bs(p['dev'])})")
    A()
    A(f"| Metric | Value |")
    A(f"|---|---|")
    A(f"| Trades by D | **{n}** |")
    A(f"| Hit rates | 2x: **{pct(p['r2'])}** ({p['h2']}/{n}) · 5x: **{pct(p['r5'])}** ({p['h5']}/{n}) · 10x: {p['h10']}/{n} |")
    A(f"| Peak (med / avg) | {xf(p['med_px'])} / {xf(p['avg_px'])} |")
    A(f"| Prior launches | {pl_str} |")
    A(f"| Multi-KOL overlap | {p['multi_n']}/{n} trades · {also_str} |")
    A()
    A("| Date | Token | Name | Entry $ | Blk+ | Peak | 2x | 5x | 10x | Multi-KOL |")
    A("|---|---|---|---|---|---|---|---|---|---|")
    for t in p["tokens"]:
        others     = t["also_bought_by"].replace("|", ", ") if t["also_bought_by"] else ""
        multi_cell = f"✓ ({others})" if t["multi_kol"] else ""
        A(f"| {t['date']} | `{t['token'][:10]}…` | {t['token_name'][:24]} | ${t['entry_mcap']:.0f} | +{t['blocks_after']} | **{xf(t['peak_x'])}** | {'✓' if t['2x'] else ''} | {'✓' if t['5x'] else ''} | {'✓' if t['10x'] else ''} | {multi_cell} |")
    A()

# ─── MASTER TOKEN TABLE ───────────────────────────────────────────────────────
A("---")
A()
A("## Master Token Table — All 481 Trades")
A()
A("| # | Date | Token | Name | Dev Wallet | Entry $ | Blk+ | Peak | 2x | 5x | 10x | Multi-KOL |")
A("|---|---|---|---|---|---|---|---|---|---|---|---|")
for i, t in enumerate(trades, 1):
    dev = t.get("dev") or "UNKNOWN"
    if dev and dev != "UNKNOWN":
        dev_cell = f"[`{dev[:10]}…`]({bs(dev)})"
    else:
        dev_cell = "UNKNOWN"
    others     = t["also_bought_by"].replace("|", ",") if t["also_bought_by"] else ""
    multi_cell = f"✓ {others}" if t["multi_kol"] else ""
    A(f"| {i} | {t['date']} | `{t['token'][:10]}…` | {t['token_name'][:22]} | {dev_cell} | ${t['entry_mcap']:.0f} | +{t['blocks_after']} | **{xf(t['peak_x'])}** | {'✓' if t['2x'] else ''} | {'✓' if t['5x'] else ''} | {'✓' if t['10x'] else ''} | {multi_cell} |")
A()

A("---")
A("*Sources: `sniper_D.csv` · four.meme on-chain TokenCreate logs · JSONL backtest records*")

md = "\n".join(L)
out = ANALYSIS / "D_dev_analysis.md"
with open(out, "w") as f:
    f.write(md)
print(f"Written {out.name}: {len(L)} lines, {len(md):,} chars")
