"""
Full dev-pattern report for KOL D:
1. Per-token: token → dev address
2. Per-dev: profile + all tokens D bought from them + outcomes
3. D's sniping patterns vs dev attributes
4. D vs other KOLs by dev
"""
from __future__ import annotations
import csv, json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
ANALYSIS_DIR = Path(__file__).parent

def load():
    # D trades
    trades = []
    with open(ROOT / "kol-dataset/data/analysis/sniper_D.csv") as f:
        for row in csv.DictReader(f):
            row['token'] = row['token'].lower()
            row['peak_x']  = float(row['peak_x'])
            row['low_x']   = float(row['low_x'])
            row['entry_mcap'] = float(row['entry_mcap'])
            row['peak_mcap']  = float(row['peak_mcap'])
            row['blocks_after'] = int(row['blocks_after'])
            row['multi_kol']  = row['multi_kol'] == '1'
            for k in ('2x','3x','5x','10x','20x'):
                row[k] = row[k] == '1'
            trades.append(row)

    # Creator cache (rpc)
    rpc_cache = {}
    rpc_path = ANALYSIS_DIR / "creators_rpc.json"
    if rpc_path.exists():
        with open(rpc_path) as f:
            rpc_cache = json.load(f)

    # JSONL enrichment data (deployer stats, dev buy/sell)
    token_info = {}
    jsonl_paths = [
        ROOT / "bsc-analyzer/backtest_results/kol_dataset_enriched.jsonl",
        ROOT / "bsc-analyzer/backtest_results/kol_dataset_90d_enriched.jsonl",
        ROOT / "bsc-analyzer/backtest_results/Gold/kol_backtest_90d.jsonl",
        ROOT / "bsc-analyzer/backtest_results/Gold/kol_backtest_merged.jsonl",
        ROOT / "bsc-analyzer/backtest_results/Gold/kol_backtest_60d.jsonl",
        ROOT / "bsc-analyzer/backtest_results/Gold/kol_backtest_45d_20260328.jsonl",
        ROOT / "bsc-analyzer/backtest_results/kol_dataset_live.jsonl",
        ROOT / "bsc-analyzer/backtest_results/Gold/kol_dataset_live.jsonl",
    ]
    for p in jsonl_paths:
        if not p.exists(): continue
        try:
            with open(p) as f:
                for line in f:
                    line = line.strip()
                    if not line: continue
                    try:
                        d = json.loads(line)
                    except: continue
                    ta = d.get('token_address','').lower()
                    if ta and ta not in token_info:
                        token_info[ta] = d
        except: pass

    # Merge creator into trades
    for t in trades:
        tok = t['token']
        if tok in token_info:
            info = token_info[tok]
            t['dev'] = (info.get('creator') or rpc_cache.get(tok) or '').lower()
            t['deployer_prior_launches'] = info.get('deployer_prior_launches')
            t['deployer_prior_grads']    = info.get('deployer_prior_grads')
            t['deployer_grad_rate']      = info.get('deployer_grad_rate')
            t['dev_buy_usd']             = info.get('dev_buy_usd')
            t['dev_sell_usd']            = info.get('dev_sell_usd')
            t['create_hour_utc']         = info.get('create_hour_utc')
            t['bonding_curve_pct']       = info.get('bonding_curve_pct')
        else:
            t['dev'] = rpc_cache.get(tok, '')
            t['deployer_prior_launches'] = None
            t['deployer_prior_grads'] = None
            t['deployer_grad_rate'] = None
            t['dev_buy_usd'] = None
            t['dev_sell_usd'] = None
            t['create_hour_utc'] = None
            t['bonding_curve_pct'] = None

    return trades


def build_dev_profiles(trades):
    devs = defaultdict(lambda: {
        'tokens': [],
        'deployer_prior_launches': None,
        'deployer_prior_grads': None,
        'deployer_grad_rate': None,
    })
    for t in trades:
        dev = t.get('dev', '')
        if not dev: continue
        ds = devs[dev]
        ds['tokens'].append(t)
        if t['deployer_prior_launches'] is not None:
            ds['deployer_prior_launches'] = t['deployer_prior_launches']
            ds['deployer_prior_grads']    = t['deployer_prior_grads']
            ds['deployer_grad_rate']      = t['deployer_grad_rate']

    profiles = []
    for dev, ds in devs.items():
        toks = ds['tokens']
        n = len(toks)
        px = [t['peak_x'] for t in toks]
        profiles.append({
            'dev': dev,
            'n': n,
            'hit_2x': sum(1 for t in toks if t['2x']),
            'hit_5x': sum(1 for t in toks if t['5x']),
            'hit_10x': sum(1 for t in toks if t['10x']),
            'hit_2x_rate': sum(1 for t in toks if t['2x']) / n,
            'hit_5x_rate': sum(1 for t in toks if t['5x']) / n,
            'avg_peak_x': sum(px)/n,
            'median_peak_x': sorted(px)[n//2],
            'multi_kol_n': sum(1 for t in toks if t['multi_kol']),
            'also_bought_by': sorted({kol for t in toks for kol in (t['also_bought_by'].split('|') if t['also_bought_by'] else []) if kol}),
            'deployer_prior_launches': ds['deployer_prior_launches'],
            'deployer_prior_grads': ds['deployer_prior_grads'],
            'deployer_grad_rate': ds['deployer_grad_rate'],
            'avg_entry_mcap': sum(t['entry_mcap'] for t in toks) / n,
            'avg_blocks_after': sum(t['blocks_after'] for t in toks) / n,
            'tokens': toks,
        })
    profiles.sort(key=lambda d: (-d['n'], -d['hit_2x_rate']))
    return profiles


def print_report(trades, profiles):
    total = len(trades)
    with_dev = sum(1 for t in trades if t.get('dev'))
    no_dev = total - with_dev

    sep = '=' * 72
    thin = '─' * 72

    print(f"\n{sep}")
    print("KOL D — COMPLETE DEV & SNIPING PATTERN ANALYSIS")
    print(f"{sep}\n")

    # ── SECTION 1: OVERVIEW ──────────────────────────────────────────────────
    print("OVERVIEW")
    print(thin)
    hit2x  = sum(1 for t in trades if t['2x'])
    hit5x  = sum(1 for t in trades if t['5x'])
    hit10x = sum(1 for t in trades if t['10x'])
    multi  = sum(1 for t in trades if t['multi_kol'])
    avg_px = sum(t['peak_x'] for t in trades) / total
    med_px = sorted(t['peak_x'] for t in trades)[total//2]

    print(f"Total trades:     {total}  ({with_dev} with dev, {no_dev} unknown dev)")
    print(f"Hit rates:        2x={hit2x/total:.1%}  5x={hit5x/total:.1%}  10x={hit10x/total:.1%}")
    print(f"Peak X:           avg={avg_px:.1f}x  median={med_px:.1f}x")
    print(f"Multi-KOL trades: {multi}/{total} ({multi/total:.1%})")
    print(f"Unique devs:      {len(profiles)}")
    repeat = sum(1 for p in profiles if p['n'] >= 2)
    whale  = sum(1 for p in profiles if p['n'] >= 5)
    print(f"  Repeat devs (≥2 tokens): {repeat}")
    print(f"  Whale devs  (≥5 tokens): {whale}")
    print()

    # ── SECTION 2: D's SNIPING PATTERNS ──────────────────────────────────────
    print("D'S SNIPING PATTERNS")
    print(thin)

    # Entry timing
    print("  Entry timing (blocks after creation):")
    ba_bins = {'0-3': [], '4-10': [], '11-30': []}
    for t in trades:
        ba = t['blocks_after']
        k = '0-3' if ba <= 3 else ('4-10' if ba <= 10 else '11-30')
        ba_bins[k].append(t)
    for k, toks in ba_bins.items():
        n = len(toks)
        h2 = sum(1 for t in toks if t['2x'])
        h5 = sum(1 for t in toks if t['5x'])
        med = sorted([t['peak_x'] for t in toks])[n//2] if n else 0
        print(f"    blocks {k:6}: n={n:3} ({n/total:.0%})  2x={h2/n:.1%}  5x={h5/n:.1%}  med_peak={med:.1f}x")
    print()

    # Entry mcap
    print("  Entry market cap:")
    mc_bins = {'<5k': [], '5k-15k': [], '15k-50k': [], '>50k': []}
    for t in trades:
        mc = t['entry_mcap']
        k = '<5k' if mc < 5000 else ('5k-15k' if mc < 15000 else ('15k-50k' if mc < 50000 else '>50k'))
        mc_bins[k].append(t)
    for k, toks in mc_bins.items():
        n = len(toks)
        if n == 0: continue
        h2 = sum(1 for t in toks if t['2x'])
        med = sorted([t['peak_x'] for t in toks])[n//2]
        print(f"    {k:9}: n={n:3} ({n/total:.0%})  2x={h2/n:.1%}  med_peak={med:.1f}x")
    print()

    # Multi-KOL vs solo
    print("  Multi-KOL vs solo D:")
    for label, subset in [("Multi-KOL (D+others)", [t for t in trades if t['multi_kol']]),
                          ("Solo D only",           [t for t in trades if not t['multi_kol']])]:
        n = len(subset)
        if n == 0: continue
        h2 = sum(1 for t in subset if t['2x'])
        h5 = sum(1 for t in subset if t['5x'])
        med = sorted([t['peak_x'] for t in subset])[n//2]
        print(f"    {label:25}: n={n:3}  2x={h2/n:.1%}  5x={h5/n:.1%}  med_peak={med:.1f}x")
    print()

    # D's daily volume over time
    from collections import Counter
    date_counts = Counter(t['date'] for t in trades)
    print(f"  Activity: {len(date_counts)} active days, avg {total/len(date_counts):.1f} trades/day")
    # Monthly breakdown
    monthly: dict[str, list] = defaultdict(list)
    for t in trades:
        m = t['date'][:7]
        monthly[m].append(t)
    print("  Monthly breakdown:")
    for m, toks in sorted(monthly.items()):
        n = len(toks)
        h2 = sum(1 for t in toks if t['2x'])
        med = sorted([t['peak_x'] for t in toks])[n//2]
        print(f"    {m}: {n:3} trades  2x={h2/n:.1%}  med_peak={med:.1f}x")
    print()

    # ── SECTION 3: DEV BEHAVIOR vs OUTCOME ───────────────────────────────────
    print("DEV BEHAVIOR vs OUTCOME")
    print(thin)
    has_pl = [t for t in trades if t.get('deployer_prior_launches') is not None]
    if has_pl:
        print("  Prior launches vs outcome:")
        pl_bins: dict[str, list] = {'0 (new)': [], '1-5': [], '6-20': [], '21-99': [], '100+': []}
        for t in has_pl:
            pl = t['deployer_prior_launches']
            k = '0 (new)' if pl == 0 else ('1-5' if pl <= 5 else ('6-20' if pl <= 20 else ('21-99' if pl <= 99 else '100+')))
            pl_bins[k].append(t)
        for k, toks in pl_bins.items():
            n = len(toks)
            if n == 0: continue
            h2 = sum(1 for t in toks if t['2x'])
            h5 = sum(1 for t in toks if t['5x'])
            med = sorted([t['peak_x'] for t in toks])[n//2]
            print(f"    {k:9}: n={n:3}  2x={h2/n:.1%}  5x={h5/n:.1%}  med_peak={med:.1f}x")
        print()

        print("  Grad rate vs outcome:")
        gr_bins: dict[str, list] = {'0%': [], '1-5%': [], '6-15%': [], '>15%': []}
        for t in has_pl:
            gr = t.get('deployer_grad_rate') or 0
            k = '0%' if gr == 0 else ('1-5%' if gr <= 0.05 else ('6-15%' if gr <= 0.15 else '>15%'))
            gr_bins[k].append(t)
        for k, toks in gr_bins.items():
            n = len(toks)
            if n == 0: continue
            h2 = sum(1 for t in toks if t['2x'])
            h5 = sum(1 for t in toks if t['5x'])
            med = sorted([t['peak_x'] for t in toks])[n//2]
            print(f"    {k:7}: n={n:3}  2x={h2/n:.1%}  5x={h5/n:.1%}  med_peak={med:.1f}x")
        print()
    else:
        print("  (No deployer prior-launch data available)\n")

    # ── SECTION 4: TOP DEVS ───────────────────────────────────────────────────
    print("TOP DEV PROFILES (sorted by times D bought)")
    print(thin)
    print(f"{'Dev Address':44} {'N':>3} {'2x%':>5} {'5x%':>5} {'Med':>5} {'Also':>15}  PriorL")
    for p in profiles[:40]:
        also = ','.join(p['also_bought_by']) if p['also_bought_by'] else '-'
        pl = p['deployer_prior_launches']
        pl_str = str(pl) if pl is not None else '?'
        print(f"{p['dev']:44} {p['n']:>3} {p['hit_2x_rate']:>5.0%} {p['hit_5x_rate']:>5.0%} "
              f"{p['median_peak_x']:>5.1f} {also:>15}  {pl_str}")
    print()

    # ── SECTION 5: HIGH-VALUE DEVS — D's best performers ─────────────────────
    print("HIGH-VALUE DEVS (≥3 trades, 2x ≥ 70% OR 5x ≥ 30%)")
    print(thin)
    hv = [p for p in profiles if p['n'] >= 3 and (p['hit_2x_rate'] >= 0.70 or p['hit_5x_rate'] >= 0.30)]
    for p in hv:
        pl_info = ""
        if p['deployer_prior_launches'] is not None:
            gr = p['deployer_grad_rate']
            pl_info = f"  prior_launches={p['deployer_prior_launches']}  grads={p['deployer_prior_grads']}  grad_rate={gr:.1%}"
        also = f"  also_bought_by={', '.join(p['also_bought_by'])}" if p['also_bought_by'] else ""
        print(f"\n  {p['dev']}")
        print(f"    n={p['n']}  2x={p['hit_2x_rate']:.0%}  5x={p['hit_5x_rate']:.0%}  med={p['median_peak_x']:.1f}x{pl_info}{also}")
        for t in sorted(p['tokens'], key=lambda x: x['date']):
            others = t['also_bought_by'] if t['also_bought_by'] else ''
            flag = f"[MULTI:{others}]" if t['multi_kol'] else ''
            print(f"      {t['date']} | {t['token_name'][:18]:18} | "
                  f"entry=${t['entry_mcap']:.0f}  blk+{t['blocks_after']:2} | "
                  f"peak={t['peak_x']:5.1f}x  "
                  f"{'✓2x' if t['2x'] else '  '}{'✓5x' if t['5x'] else '   '} "
                  f"{'✓10x' if t['10x'] else ''} {flag}")
    print()

    # ── SECTION 6: WEAK DEVS — D keeps buying but they underperform ──────────
    print("WEAK DEVS (≥4 trades, 2x < 40%)")
    print(thin)
    weak = [p for p in profiles if p['n'] >= 4 and p['hit_2x_rate'] < 0.40]
    for p in weak:
        print(f"  {p['dev']}  n={p['n']}  2x={p['hit_2x_rate']:.0%}  med={p['median_peak_x']:.1f}x")
        for t in sorted(p['tokens'], key=lambda x: x['date']):
            print(f"    {t['date']} {t['token_name'][:20]:20} peak={t['peak_x']:.1f}x {'✓2x' if t['2x'] else '✗  '}")
    print()

    # ── SECTION 7: PER-TOKEN LOOKUP TABLE ────────────────────────────────────
    print("PER-TOKEN DEV TABLE (all 481 trades)")
    print(thin)
    print(f"{'#':>3} {'Date':>10} {'Token':44} {'Name':20} {'Dev':44} {'Peak':>5} {'Blk+':>4} {'2x':>3} {'5x':>3}")
    for i, t in enumerate(trades, 1):
        dev = t.get('dev') or 'UNKNOWN'
        print(f"{i:>3} {t['date']:>10} {t['token']:44} {t['token_name'][:20]:20} "
              f"{dev:44} {t['peak_x']:>5.1f} {t['blocks_after']:>4} "
              f"{'Y' if t['2x'] else ' ':>3} {'Y' if t['5x'] else ' ':>3}")
    print()

    # ── SECTION 8: DEV × KOL OVERLAP ─────────────────────────────────────────
    print("DEV × KOL OVERLAP (devs also targeted by other KOLs)")
    print(thin)
    multi_dev = [p for p in profiles if p['multi_kol_n'] > 0]
    multi_dev.sort(key=lambda p: -p['multi_kol_n'])
    for p in multi_dev[:20]:
        also = ', '.join(p['also_bought_by']) if p['also_bought_by'] else ''
        print(f"  {p['dev']}  D_trades={p['n']}  multi_kol={p['multi_kol_n']}  others={also}")
    print()

    # Save full CSV
    out_csv = ANALYSIS_DIR / "dev_analysis_full.csv"
    fields = ['date','token','token_name','dev','blocks_after','entry_mcap','peak_mcap',
              'peak_x','low_x','2x','3x','5x','10x','20x','multi_kol','also_bought_by',
              'deployer_prior_launches','deployer_prior_grads','deployer_grad_rate']
    with open(out_csv, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        w.writeheader()
        for t in trades:
            row = {k: t.get(k,'') for k in fields}
            w.writerow(row)
    print(f"Full CSV saved → {out_csv}")


if __name__ == "__main__":
    trades   = load()
    profiles = build_dev_profiles(trades)
    print_report(trades, profiles)
