"""
Dev analysis for KOL D's sniped tokens.

Steps:
1. Load all D's trades from sniper_D.csv
2. Fetch creator for each token (cached JSONL first, then RPC)
3. Analyze dev behavior and D's patterns
"""
from __future__ import annotations
import os
import csv, json, sys, time, logging
from collections import defaultdict
from pathlib import Path
from typing import Optional

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("dev_analysis")

ROOT = Path(__file__).parent.parent.parent
RPC_URL = os.environ.get("QUICKNODE_BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")
PROXY_MANAGER = "0x5c952063c7fc8610FFDB798152D69F0B9550762b"

TOPIC_TOKEN_CREATE = "0x396d5e902b675b032348d3d2e9517ee8f0c4a926603fbc075d3d282ff00cad20"
TOPIC_TOKEN_CREATE_LEGACY = "0x589f95642efe902cf4021543f39840e7f9cecd61430e908f946dda4ffef3a29f"
SELECTOR_GET_TOKEN_INFO = "0x1f69565f"

# ── Load D's trades ───────────────────────────────────────────────────────────

def load_d_trades() -> list[dict]:
    path = ROOT / "kol-dataset/data/analysis/sniper_D.csv"
    trades = []
    with open(path) as f:
        for row in csv.DictReader(f):
            row['token'] = row['token'].lower()
            row['peak_x']  = float(row['peak_x'])
            row['low_x']   = float(row['low_x'])
            row['entry_mcap'] = float(row['entry_mcap'])
            row['peak_mcap']  = float(row['peak_mcap'])
            row['multi_kol']  = row['multi_kol'] == '1'
            for k in ('2x','3x','5x','10x','20x'):
                row[k] = row[k] == '1'
            trades.append(row)
    log.info(f"Loaded {len(trades)} D trades")
    return trades


# ── Load cached creator info from JSONL ──────────────────────────────────────

def load_cached_creators() -> dict[str, dict]:
    token_info: dict[str, dict] = {}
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
        if not p.exists():
            continue
        try:
            with open(p) as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    ta = d.get('token_address', '').lower()
                    if ta and ta not in token_info and d.get('creator'):
                        token_info[ta] = d
        except Exception as e:
            log.warning(f"Error reading {p}: {e}")
    log.info(f"Cached creator info for {len(token_info)} tokens")
    return token_info


# ── Fetch creator from on-chain ───────────────────────────────────────────────

def fetch_creators_rpc(tokens: list[str]) -> dict[str, Optional[str]]:
    """
    Use getTokenInfo(address) → returns struct with creator as first field.
    Falls back to scanning TokenCreate logs if call fails.
    """
    import urllib.request, urllib.parse

    def rpc_call(method: str, params: list) -> dict:
        payload = json.dumps({"jsonrpc":"2.0","id":1,"method":method,"params":params}).encode()
        req = urllib.request.Request(
            RPC_URL,
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())

    def batch_rpc(calls: list[dict]) -> list[dict]:
        """Send batch JSON-RPC."""
        for i, c in enumerate(calls):
            c["id"] = i
            c["jsonrpc"] = "2.0"
        payload = json.dumps(calls).encode()
        req = urllib.request.Request(
            RPC_URL,
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            results = json.loads(resp.read())
        if isinstance(results, dict):
            results = [results]
        return sorted(results, key=lambda r: r.get("id", 0))

    creators: dict[str, Optional[str]] = {}
    BATCH = 20
    log.info(f"Fetching creator for {len(tokens)} tokens via RPC...")

    for i in range(0, len(tokens), BATCH):
        batch_tokens = tokens[i:i+BATCH]
        # eth_call getTokenInfo(token) on PROXY_MANAGER
        calls = []
        for tok in batch_tokens:
            # ABI-encode: selector + padded address
            calldata = SELECTOR_GET_TOKEN_INFO + tok[2:].lower().zfill(64)
            calls.append({
                "method": "eth_call",
                "params": [{"to": PROXY_MANAGER, "data": calldata}, "latest"],
            })
        try:
            results = batch_rpc(calls)
            for j, res in enumerate(results):
                tok = batch_tokens[j]
                result_hex = res.get("result", "0x")
                if result_hex and result_hex != "0x" and len(result_hex) >= 66:
                    # First 32 bytes (64 hex chars) after 0x = first field
                    # getTokenInfo returns struct — creator is typically first address field
                    # Address = last 20 bytes of the first word
                    raw = result_hex[2:]  # strip 0x
                    # Try first word as address
                    word0 = raw[0:64]
                    addr = "0x" + word0[-40:]
                    if addr != "0x" + "0"*40:
                        creators[tok] = addr.lower()
                    else:
                        # Try second word
                        word1 = raw[64:128] if len(raw) >= 128 else ""
                        addr2 = "0x" + word1[-40:] if word1 else None
                        creators[tok] = addr2.lower() if addr2 else None
                else:
                    creators[tok] = None
        except Exception as e:
            log.warning(f"Batch RPC error at offset {i}: {e}")
            for tok in batch_tokens:
                creators[tok] = None
        time.sleep(0.05)
        if (i // BATCH) % 10 == 9:
            log.info(f"  Progress: {i+BATCH}/{len(tokens)}")

    found = sum(1 for v in creators.values() if v)
    log.info(f"RPC creator fetch: {found}/{len(tokens)} found")
    return creators


# ── Fetch deployer history per dev ───────────────────────────────────────────

def fetch_deployer_history_rpc(devs: list[str]) -> dict[str, dict]:
    """
    For each dev, count how many four.meme tokens they created
    by scanning TokenCreate logs filtered by creator.
    This is expensive — we use the cached data first.
    """
    # Use cached deployer_prior_launches if available
    return {}


# ── Main analysis ─────────────────────────────────────────────────────────────

def analyze(trades: list[dict], token_info: dict, creator_map: dict) -> dict:
    """
    Build per-dev stats and per-trade dev context.
    Returns analysis dict.
    """
    # Merge creator info
    for t in trades:
        tok = t['token']
        if tok in token_info:
            info = token_info[tok]
            t['creator'] = info.get('creator', '').lower()
            t['deployer_prior_launches'] = info.get('deployer_prior_launches')
            t['deployer_prior_grads']    = info.get('deployer_prior_grads')
            t['deployer_grad_rate']      = info.get('deployer_grad_rate')
            t['dev_buy_usd']             = info.get('dev_buy_usd', 0)
            t['dev_sell_usd']            = info.get('dev_sell_usd', 0)
            t['dev_net_usd']             = info.get('dev_net_usd', 0)
            t['create_hour_utc']         = info.get('create_hour_utc')
            t['bonding_curve_pct']       = info.get('bonding_curve_pct')
        elif tok in creator_map and creator_map[tok]:
            t['creator'] = creator_map[tok].lower()
            t['deployer_prior_launches'] = None
            t['deployer_prior_grads']    = None
            t['deployer_grad_rate']      = None
            t['dev_buy_usd']             = None
            t['dev_sell_usd']            = None
            t['dev_net_usd']             = None
            t['create_hour_utc']         = None
            t['bonding_curve_pct']       = None
        else:
            t['creator'] = None

    # Per-dev aggregation
    dev_stats: dict[str, dict] = defaultdict(lambda: {
        'tokens_launched_for_d': [],  # (token, peak_x, hit_2x) tuples
        'deployer_prior_launches': None,
        'deployer_prior_grads': None,
        'deployer_grad_rate': None,
        'dev_buy_usd_list': [],
        'dev_sell_usd_list': [],
        'create_hours': [],
        'multi_kol_tokens': [],
        'also_bought_by_set': set(),
    })

    for t in trades:
        dev = t.get('creator')
        if not dev:
            continue
        ds = dev_stats[dev]
        ds['tokens_launched_for_d'].append({
            'token': t['token'],
            'name':  t['token_name'],
            'date':  t['date'],
            'peak_x': t['peak_x'],
            'low_x':  t['low_x'],
            'hit_2x': t['2x'],
            'hit_5x': t['5x'],
            'hit_10x': t['10x'],
            'multi_kol': t['multi_kol'],
            'also_bought_by': t['also_bought_by'],
        })
        if t.get('deployer_prior_launches') is not None:
            ds['deployer_prior_launches'] = t['deployer_prior_launches']
        if t.get('deployer_prior_grads') is not None:
            ds['deployer_prior_grads'] = t['deployer_prior_grads']
        if t.get('deployer_grad_rate') is not None:
            ds['deployer_grad_rate'] = t['deployer_grad_rate']
        if t.get('dev_buy_usd') is not None:
            ds['dev_buy_usd_list'].append(t['dev_buy_usd'])
        if t.get('dev_sell_usd') is not None:
            ds['dev_sell_usd_list'].append(t['dev_sell_usd'])
        if t.get('create_hour_utc') is not None:
            ds['create_hours'].append(t['create_hour_utc'])
        if t['multi_kol']:
            ds['multi_kol_tokens'].append(t['token'])
        if t['also_bought_by']:
            for kol in t['also_bought_by'].split('|'):
                ds['also_bought_by_set'].add(kol.strip())

    # Compute summary per dev
    dev_summary = []
    for dev, ds in dev_stats.items():
        launches = ds['tokens_launched_for_d']
        n = len(launches)
        hit2x  = sum(1 for l in launches if l['hit_2x'])
        hit5x  = sum(1 for l in launches if l['hit_5x'])
        hit10x = sum(1 for l in launches if l['hit_10x'])
        peak_xs = [l['peak_x'] for l in launches]
        avg_peak_x = sum(peak_xs) / n if n else 0
        median_peak_x = sorted(peak_xs)[n//2] if n else 0
        dev_summary.append({
            'dev': dev,
            'times_d_bought': n,
            'hit_2x_rate': hit2x / n if n else 0,
            'hit_5x_rate': hit5x / n if n else 0,
            'hit_10x_rate': hit10x / n if n else 0,
            'avg_peak_x': avg_peak_x,
            'median_peak_x': median_peak_x,
            'deployer_prior_launches': ds['deployer_prior_launches'],
            'deployer_prior_grads': ds['deployer_prior_grads'],
            'deployer_grad_rate': ds['deployer_grad_rate'],
            'avg_dev_buy_usd': sum(ds['dev_buy_usd_list']) / len(ds['dev_buy_usd_list']) if ds['dev_buy_usd_list'] else None,
            'avg_dev_sell_usd': sum(ds['dev_sell_usd_list']) / len(ds['dev_sell_usd_list']) if ds['dev_sell_usd_list'] else None,
            'multi_kol_count': len(ds['multi_kol_tokens']),
            'also_bought_by': sorted(ds['also_bought_by_set']),
            'tokens': launches,
        })

    dev_summary.sort(key=lambda d: d['times_d_bought'], reverse=True)
    return {
        'trades': trades,
        'dev_summary': dev_summary,
    }


def print_report(result: dict):
    trades    = result['trades']
    dev_sum   = result['dev_summary']

    total = len(trades)
    with_creator = sum(1 for t in trades if t.get('creator'))

    print(f"\n{'='*70}")
    print(f"KOL D DEV ANALYSIS  ({total} trades, {with_creator} with creator)")
    print(f"{'='*70}\n")

    # ── Overall D stats ───────────────────────────────────────────────────────
    hit2x  = sum(1 for t in trades if t['2x'])
    hit5x  = sum(1 for t in trades if t['5x'])
    hit10x = sum(1 for t in trades if t['10x'])
    multi  = sum(1 for t in trades if t['multi_kol'])
    print(f"Overall D hit rates: 2x={hit2x/total:.1%}  5x={hit5x/total:.1%}  10x={hit10x/total:.1%}")
    print(f"Multi-KOL: {multi}/{total} ({multi/total:.1%})")
    print()

    # ── Repeat dev analysis ───────────────────────────────────────────────────
    repeat_devs = [d for d in dev_sum if d['times_d_bought'] >= 2]
    one_shot    = [d for d in dev_sum if d['times_d_bought'] == 1]
    print(f"Unique devs: {len(dev_sum)}")
    print(f"  Repeat devs (≥2 tokens D bought): {len(repeat_devs)}")
    print(f"  One-shot devs:                    {len(one_shot)}")
    print()

    # ── Top repeat devs ───────────────────────────────────────────────────────
    print(f"{'─'*70}")
    print(f"TOP REPEAT DEVS (devs whose tokens D buys most often)")
    print(f"{'─'*70}")
    print(f"{'Dev':44} {'Times':>5} {'2x%':>5} {'5x%':>5} {'Med_X':>6} {'PriorL':>7}")
    for d in dev_sum[:30]:
        if d['times_d_bought'] < 2:
            break
        pl = d['deployer_prior_launches']
        pl_str = str(pl) if pl is not None else "?"
        print(f"{d['dev']:44} {d['times_d_bought']:>5} {d['hit_2x_rate']:>5.0%} "
              f"{d['hit_5x_rate']:>5.0%} {d['median_peak_x']:>6.1f}x {pl_str:>7}")
    print()

    # ── Outcome by dev repeat count ───────────────────────────────────────────
    print(f"{'─'*70}")
    print("OUTCOME BY DEV REPEAT COUNT")
    print(f"{'─'*70}")
    buckets: dict[str, list] = {'1st time': [], '2-4 times': [], '5+ times': []}
    for d in dev_sum:
        n = d['times_d_bought']
        bucket = '1st time' if n == 1 else ('2-4 times' if n < 5 else '5+ times')
        for tok in d['tokens']:
            buckets[bucket].append(tok)

    for bucket, toks in buckets.items():
        n = len(toks)
        if n == 0: continue
        h2 = sum(1 for t in toks if t['hit_2x'])
        h5 = sum(1 for t in toks if t['hit_5x'])
        med = sorted([t['peak_x'] for t in toks])[n//2]
        print(f"  {bucket:12}: n={n:3}  2x={h2/n:.1%}  5x={h5/n:.1%}  median_peak={med:.1f}x")
    print()

    # ── Dev behavior categories ───────────────────────────────────────────────
    print(f"{'─'*70}")
    print("DEV BEHAVIOR vs OUTCOME (for tokens with cached deployer data)")
    print(f"{'─'*70}")
    has_data = [t for t in trades if t.get('dev_buy_usd') is not None and t['dev_buy_usd'] is not None]
    if has_data:
        dev_bought = [t for t in has_data if t['dev_buy_usd'] > 0]
        dev_not    = [t for t in has_data if t['dev_buy_usd'] == 0]
        for label, group in [("Dev bought own token", dev_bought), ("Dev didn't buy", dev_not)]:
            n = len(group)
            if n == 0: continue
            h2 = sum(1 for t in group if t['2x'])
            h5 = sum(1 for t in group if t['5x'])
            med = sorted([t['peak_x'] for t in group])[n//2]
            print(f"  {label:25}: n={n:3}  2x={h2/n:.1%}  5x={h5/n:.1%}  median_peak={med:.1f}x")
    else:
        print("  (No dev_buy data available in cached JSONL)")
    print()

    # ── Prior launches distribution ───────────────────────────────────────────
    has_pl = [t for t in trades if t.get('deployer_prior_launches') is not None]
    if has_pl:
        print(f"{'─'*70}")
        print("PRIOR LAUNCHES vs D's OUTCOME")
        print(f"{'─'*70}")
        buckets_pl: dict[str, list] = {'0 (new dev)': [], '1-5': [], '6-20': [], '21+': []}
        for t in has_pl:
            pl = t['deployer_prior_launches']
            if pl == 0: b = '0 (new dev)'
            elif pl <= 5: b = '1-5'
            elif pl <= 20: b = '6-20'
            else: b = '21+'
            buckets_pl[b].append(t)
        for bucket, toks in buckets_pl.items():
            n = len(toks)
            if n == 0: continue
            h2 = sum(1 for t in toks if t['2x'])
            h5 = sum(1 for t in toks if t['5x'])
            med = sorted([t['peak_x'] for t in toks])[n//2]
            print(f"  {bucket:12}: n={n:3}  2x={h2/n:.1%}  5x={h5/n:.1%}  median_peak={med:.1f}x")
        print()

    # ── D's entry timing vs dev ───────────────────────────────────────────────
    print(f"{'─'*70}")
    print("D's ENTRY TIMING (blocks_after_creation)")
    print(f"{'─'*70}")
    ba_buckets: dict[str, list] = {'0-3': [], '4-10': [], '11-30': [], '31+': []}
    for t in trades:
        ba = int(t.get('blocks_after', 0))
        if ba <= 3: b = '0-3'
        elif ba <= 10: b = '4-10'
        elif ba <= 30: b = '11-30'
        else: b = '31+'
        ba_buckets[b].append(t)
    for bucket, toks in ba_buckets.items():
        n = len(toks)
        if n == 0: continue
        h2 = sum(1 for t in toks if t['2x'])
        h5 = sum(1 for t in toks if t['5x'])
        med = sorted([t['peak_x'] for t in toks])[n//2] if n else 0
        print(f"  {bucket:8}: n={n:3}  2x={h2/n:.1%}  5x={h5/n:.1%}  median_peak={med:.1f}x")
    print()

    # ── Most interesting devs: repeat + good outcomes ─────────────────────────
    print(f"{'─'*70}")
    print("HIGH-VALUE DEVS (≥3 tokens D bought, hit_2x_rate ≥ 70%)")
    print(f"{'─'*70}")
    top = [d for d in dev_sum if d['times_d_bought'] >= 3 and d['hit_2x_rate'] >= 0.70]
    if top:
        for d in top:
            print(f"\n  Dev: {d['dev']}")
            print(f"    Tokens D bought: {d['times_d_bought']}  2x={d['hit_2x_rate']:.0%}  5x={d['hit_5x_rate']:.0%}  med={d['median_peak_x']:.1f}x")
            if d['deployer_prior_launches'] is not None:
                print(f"    Prior launches: {d['deployer_prior_launches']}  grads: {d['deployer_prior_grads']}  grad_rate: {d['deployer_grad_rate']:.1%}" if d['deployer_grad_rate'] else "")
            if d['also_bought_by']:
                print(f"    Also bought by: {', '.join(d['also_bought_by'])}")
            for tok in d['tokens']:
                print(f"      {tok['date']} {tok['name']:15} peak={tok['peak_x']:.1f}x {'✓2x' if tok['hit_2x'] else '✗'} "
                      f"{'✓5x' if tok['hit_5x'] else '  '} {'MULTI' if tok['multi_kol'] else ''}")
    else:
        print("  None found with these criteria")
    print()

    # ── Devs with worst outcomes ───────────────────────────────────────────────
    print(f"{'─'*70}")
    print("WEAK DEVS (≥3 tokens D bought, hit_2x_rate < 50%)")
    print(f"{'─'*70}")
    weak = [d for d in dev_sum if d['times_d_bought'] >= 3 and d['hit_2x_rate'] < 0.50]
    if weak:
        for d in weak:
            print(f"  Dev: {d['dev']}  n={d['times_d_bought']}  2x={d['hit_2x_rate']:.0%}  med={d['median_peak_x']:.1f}x")
    else:
        print("  None found")
    print()

    # ── Save full results ─────────────────────────────────────────────────────
    out_path = Path(__file__).parent / "dev_analysis_result.json"
    # Make serializable
    for d in dev_sum:
        d['also_bought_by'] = list(d['also_bought_by'])
    with open(out_path, 'w') as f:
        json.dump({
            'trades': [{k: v for k,v in t.items()} for t in trades],
            'dev_summary': dev_sum,
        }, f, indent=2, default=str)
    log.info(f"Full results saved to {out_path}")


if __name__ == "__main__":
    trades     = load_d_trades()
    token_info = load_cached_creators()

    # Load rpc-fetched creator cache (creators_rpc.json)
    rpc_cache_path = Path(__file__).parent / "creators_rpc.json"
    creator_map: dict[str, Optional[str]] = {}
    if rpc_cache_path.exists():
        with open(rpc_cache_path) as f:
            creator_map = json.load(f)
        log.info(f"Loaded {len(creator_map)} entries from creators_rpc.json")

    result = analyze(trades, token_info, creator_map)
    print_report(result)
