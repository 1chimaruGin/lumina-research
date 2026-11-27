"""
analyze_kol_profile.py — generalized KOL profiler for BSC fourmeme.
Compares any KOL's behavior with the same metrics as D's analysis.

Usage:
  python3 analyze_kol_profile.py --kol A
  python3 analyze_kol_profile.py --kol all   # batch all priority KOLs
  python3 analyze_kol_profile.py --addr 0x...
"""
import argparse, json, os, sys, csv
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

ROOT = Path("/home/kyi/LuminaV2/onchain/launchpad-snipe")
OUT = ROOT / "data" / "kol_profiles"
OUT.mkdir(parents=True, exist_ok=True)
BNB_USD = 640.0


def quantile(xs, q):
    if not xs: return 0
    s = sorted(xs)
    return s[int(q*(len(s)-1))]


def secs_str(blocks):
    s = blocks * 0.45
    if s < 60: return f"{s:.0f}s"
    if s < 3600: return f"{s/60:.1f}m"
    if s < 86400: return f"{s/3600:.1f}h"
    return f"{s/86400:.1f}d"


def profile(name, addr, c):
    print(f"\n{'='*70}")
    print(f"KOL {name}  ({addr})")
    print('='*70)

    # Per-token aggregates
    rows = c.query(f"""
        WITH d AS (
            SELECT b.token_addr,
                   sum(if(b.is_buy=1, b.quote_in, 0))/1e18 AS bnb_in,
                   sum(if(b.is_buy=0, b.quote_in, 0))/1e18 AS bnb_out,
                   sum(b.is_buy) AS n_buys,
                   sum(if(b.is_buy=0, 1, 0)) AS n_sells,
                   min(if(b.is_buy=1, b.block, NULL)) AS first_buy,
                   max(if(b.is_buy=0, b.block, NULL)) AS last_sell
            FROM lumina.token_buyers b
            WHERE b.buyer = '{addr}'
            GROUP BY b.token_addr
        )
        SELECT d.token_addr, d.bnb_in, d.bnb_out, d.n_buys, d.n_sells,
               d.first_buy, d.last_sell,
               ts.first_block, ts.migrated, f.tier, f.curated_kols_b10
        FROM d
        LEFT JOIN lumina.token_summary ts ON d.token_addr = ts.token_addr
        LEFT JOIN lumina.features_mig  f  ON d.token_addr = f.token_addr
    """).result_rows
    if not rows:
        print("  no data"); return None

    n_tokens   = len(rows)
    n_buys     = sum(r[3] or 0 for r in rows)
    n_sells    = sum(r[4] or 0 for r in rows)
    bnb_in     = sum(float(r[1] or 0) for r in rows)
    bnb_out    = sum(float(r[2] or 0) for r in rows)
    net_pnl    = bnb_out - bnb_in
    n_migrated = sum(int(r[8] or 0) for r in rows)

    closed = [r for r in rows if (r[1] or 0) > 0]
    win = [r for r in closed if (float(r[2] or 0) - float(r[1] or 0)) > 0]
    los = [r for r in closed if (float(r[2] or 0) - float(r[1] or 0)) < 0]
    bag = [r for r in closed if float(r[2] or 0) == 0]
    win_rate = 100 * len(win) / max(1, len(closed))

    holds = []
    ages = []
    sizes = []
    for r in rows:
        if r[5] and r[6] and r[6] > r[5]: holds.append(int(r[6]) - int(r[5]))
        if r[5] and r[7]: ages.append(int(r[5]) - int(r[7]))
        if (r[1] or 0) > 0: sizes.append(float(r[1]))

    # Tier preference + outcome
    tier_stats = defaultdict(lambda: {"n":0, "win":0, "pnl":0.0})
    for r in rows:
        tier = r[9] or "?"
        ts = tier_stats[tier]
        ts["n"] += 1
        pnl = float(r[2] or 0) - float(r[1] or 0)
        ts["pnl"] += pnl
        if pnl > 0: ts["win"] += 1

    print(f"\nACTIVITY (487-day window)")
    print(f"  Distinct tokens:    {n_tokens:,}")
    print(f"  Buys / Sells:       {n_buys:,} / {n_sells:,}  (ratio {n_buys/max(1,n_sells):.2f})")
    print(f"  Daily token rate:   {n_tokens/487:.1f}/day")
    print(f"  Total BNB in:       {bnb_in:.0f}  (~${bnb_in*BNB_USD:,.0f})")
    print(f"  Total BNB out:      {bnb_out:.0f}")
    print(f"  Net PnL:            {net_pnl:+.0f} BNB  (~${net_pnl*BNB_USD:+,.0f})")
    print(f"  PnL/day:            {net_pnl/487:+.1f} BNB  (~${net_pnl/487*BNB_USD:+,.0f}/day)")

    print(f"\nWIN RATE")
    print(f"  Closed positions:   {len(closed):,}")
    print(f"  Wins:               {len(win):,} ({win_rate:.1f}%)")
    print(f"  Losses:             {len(los):,}")
    print(f"  Bags (never sold):  {len(bag):,} ({100*len(bag)/max(1,len(closed)):.1f}%)")
    print(f"  Migrated to PCS:    {n_migrated:,} ({100*n_migrated/n_tokens:.1f}%)")

    print(f"\nPOSITION SIZE (BNB invested per token)")
    if sizes:
        print(f"  p25:  {quantile(sizes,0.25):.4f}")
        print(f"  p50:  {quantile(sizes,0.50):.4f}")
        print(f"  p75:  {quantile(sizes,0.75):.4f}")
        print(f"  p90:  {quantile(sizes,0.90):.4f}")
        print(f"  p99:  {quantile(sizes,0.99):.4f}")

    print(f"\nHOLD TIME (first buy → last sell)")
    if holds:
        for q,l in [(0.25,"p25"),(0.50,"p50"),(0.75,"p75"),(0.90,"p90")]:
            v = quantile(holds,q)
            print(f"  {l}: {v:>7,} blocks  ({secs_str(v)})")

    print(f"\nTOKEN AGE AT FIRST BUY (blocks since launch)")
    if ages:
        for q,l in [(0.10,"p10"),(0.25,"p25"),(0.50,"p50"),(0.75,"p75"),(0.90,"p90")]:
            v = quantile(ages,q)
            print(f"  {l}: {v:>7,} blocks  ({secs_str(v)})")

    print(f"\nDEV TIER PREFERENCE")
    print(f"  {'tier':<12} {'n':>6} {'win%':>6} {'net_BNB':>10} {'BNB/trade':>10}")
    for tier, ts in sorted(tier_stats.items(), key=lambda x:-x[1]['n']):
        if ts['n']==0: continue
        print(f"  {tier:<12} {ts['n']:>6,} {100*ts['win']/ts['n']:>5.1f}% "
              f"{ts['pnl']:>+10.1f} {ts['pnl']/ts['n']:>+10.4f}")

    # Save per-token CSV
    csv_path = OUT / f"kol_{name}_per_token.csv"
    with open(csv_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["token","bnb_in","bnb_out","pnl_bnb","n_buys","n_sells",
                    "first_buy","last_sell","launch","migrated","tier","kols_b10"])
        for r in rows:
            w.writerow([r[0], float(r[1] or 0), float(r[2] or 0),
                        float(r[2] or 0)-float(r[1] or 0),
                        r[3] or 0, r[4] or 0, r[5] or "", r[6] or "",
                        r[7] or "", r[8] or 0, r[9] or "?", r[10] or 0])

    return {"name": name, "addr": addr, "n_tokens": n_tokens, "n_buys": n_buys,
            "n_sells": n_sells, "bnb_in": bnb_in, "bnb_out": bnb_out,
            "net_pnl": net_pnl, "win_rate": win_rate,
            "n_migrated": n_migrated, "p50_age": quantile(ages,0.5) if ages else 0,
            "p50_hold": quantile(holds,0.5) if holds else 0,
            "p50_size": quantile(sizes,0.5) if sizes else 0,
            "tier_stats": dict(tier_stats)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kol", default="all")
    ap.add_argument("--addr", default=None)
    args = ap.parse_args()

    with open(ROOT / "tools" / "kol_wallets.json") as f:
        wallets = json.load(f)["wallets"]
    name_to_addr = {n: a.lower() for a, n in wallets.items()}

    if args.addr:
        targets = [(args.kol, args.addr.lower())]
    elif args.kol == "all":
        targets = [(n, name_to_addr[n]) for n in ["A","B","C","D","I","M","O"]
                   if n in name_to_addr]
    else:
        targets = [(args.kol, name_to_addr[args.kol])]

    c = get_client()
    summary = []
    for name, addr in targets:
        s = profile(name, addr, c)
        if s: summary.append(s)

    # Comparison table
    print(f"\n\n{'='*100}")
    print("SUMMARY COMPARISON")
    print('='*100)
    print(f"{'KOL':<4} {'tokens':>7} {'buys':>6} {'sells':>6} "
          f"{'in BNB':>8} {'out BNB':>8} {'net BNB':>9} "
          f"{'win%':>6} {'mig%':>5} {'p50age':>10} {'p50hold':>10} {'p50size':>10}")
    for s in summary:
        print(f"{s['name']:<4} {s['n_tokens']:>7,} {s['n_buys']:>6,} {s['n_sells']:>6,} "
              f"{s['bnb_in']:>8.0f} {s['bnb_out']:>8.0f} {s['net_pnl']:>+9.0f} "
              f"{s['win_rate']:>5.1f}% {100*s['n_migrated']/max(1,s['n_tokens']):>4.1f}% "
              f"{secs_str(s['p50_age']):>10} {secs_str(s['p50_hold']):>10} {s['p50_size']:>10.3f}")


if __name__ == "__main__":
    main()
