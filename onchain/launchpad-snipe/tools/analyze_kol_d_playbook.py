"""
analyze_kol_d_playbook.py — extract KOL D's actual decision rules.

Compares D's WINNING vs LOSING trades to find the discriminating features.
What state at entry predicts D's wins?

Output: launchpad-snipe/data/kol_d_playbook.md
"""
import sys, os, csv, statistics
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

KOL_D = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"
ROOT = Path("/home/kyi/LuminaV2/onchain/launchpad-snipe")
OUT_DIR = ROOT / "data"


def quantile(xs, q):
    if not xs: return 0
    s = sorted(xs)
    return s[int(q * (len(s) - 1))]


def percentile_table(label, xs):
    if not xs: return f"{label}: (no data)"
    parts = [f"  {label}:"]
    for q in (0.10, 0.25, 0.50, 0.75, 0.90):
        v = quantile(xs, q)
        parts.append(f"    p{int(q*100):>2}={v:>10.4f}")
    return "\n".join(parts) + f"\n    n={len(xs)}  mean={sum(xs)/len(xs):.4f}"


def main():
    c = get_client()
    c.command("SET max_memory_usage = 15000000000")

    print("Pulling D's per-token state at first buy…")
    rows = c.query(f"""
        WITH d_first AS (
            SELECT b.token_addr,
                   min(if(b.is_buy=1, b.block, NULL)) AS first_buy_block,
                   sum(if(b.is_buy=1, b.quote_in, 0))/1e18 AS bnb_in,
                   sum(if(b.is_buy=0, b.quote_in, 0))/1e18 AS bnb_out,
                   sum(b.is_buy)                          AS n_buys,
                   sum(if(b.is_buy=0, 1, 0))              AS n_sells
            FROM lumina.token_buyers b
            WHERE b.buyer = '{KOL_D}'
            GROUP BY b.token_addr
            HAVING first_buy_block IS NOT NULL
        ),
        first_buy_event AS (
            -- The actual event row at D's first buy: get mcap-relevant fields
            SELECT b.token_addr, b.quote_in, b.tokens_out, b.block AS event_block
            FROM lumina.token_buyers b
            INNER JOIN d_first d
                    ON b.token_addr = d.token_addr AND b.block = d.first_buy_block
            WHERE b.buyer = '{KOL_D}' AND b.is_buy = 1
        )
        SELECT
            d.token_addr,
            d.first_buy_block,
            d.bnb_in, d.bnb_out, d.n_buys, d.n_sells,
            ts.first_block AS launch_block,
            ts.migrated, ts.bnb_in_total AS token_total_bnb,
            ts.n_unique_buyers,
            f.tier, f.curated_kols_b10, f.buyers_b3, f.has_kol_b3, f.holders_b30,
            -- Mcap at D's first buy = quote_in/tokens_out * supply * BNB_USD (we use 1B/$640 default)
            fbe.quote_in, fbe.tokens_out
        FROM d_first d
        LEFT JOIN lumina.token_summary ts ON d.token_addr = ts.token_addr
        LEFT JOIN lumina.features_mig  f  ON d.token_addr = f.token_addr
        LEFT JOIN first_buy_event fbe ON d.token_addr = fbe.token_addr
    """).result_rows
    print(f"  {len(rows):,} tokens")

    BNB_USD = 640.0
    SUPPLY  = 1_000_000_000

    tokens = []
    for r in rows:
        try:
            qi = int(r[14] or 0); to = int(r[15] or 0)
            entry_mcap_usd = (qi/to) * SUPPLY * BNB_USD if to > 0 else 0
        except Exception:
            entry_mcap_usd = 0
        tokens.append({
            "token": r[0],
            "first_buy": int(r[1]) if r[1] else 0,
            "bnb_in":  float(r[2] or 0),
            "bnb_out": float(r[3] or 0),
            "n_buys":  int(r[4] or 0),
            "n_sells": int(r[5] or 0),
            "launch":  int(r[6]) if r[6] else 0,
            "migrated": int(r[7] or 0),
            "tot_bnb": float(r[8] or 0),
            "n_buyers": int(r[9] or 0),
            "tier":    r[10] or "?",
            "kols_b10": int(r[11] or 0),
            "buyers_b3": int(r[12] or 0),
            "has_kol_b3": int(r[13] or 0),
            "holders_b30": int(r[14] or 0) if r[14] else 0,
            "entry_mcap_usd": entry_mcap_usd,
        })

    # Compute outcome features
    for t in tokens:
        t["pnl_bnb"]  = t["bnb_out"] - t["bnb_in"]
        t["pnl_pct"]  = (t["bnb_out"]/t["bnb_in"] - 1) if t["bnb_in"] > 0 else 0
        t["age_blocks"] = (t["first_buy"] - t["launch"]) if t["launch"] else 9999999
        t["is_winner"] = t["pnl_bnb"] > 0
        t["is_loser"]  = t["pnl_bnb"] < 0
        t["is_bag"]    = t["bnb_out"] == 0  # never sold

    # Filter: only tokens where D actually closed (bnb_in > 0 and bnb_out > 0 OR pure loss)
    closed = [t for t in tokens if t["bnb_in"] > 0]
    win = [t for t in closed if t["pnl_bnb"] > 0]
    los = [t for t in closed if t["pnl_bnb"] < 0]
    bag = [t for t in closed if t["is_bag"]]

    print()
    print("=" * 70)
    print(f"D'S PLAYBOOK — features at entry that distinguish winners")
    print("=" * 70)
    print()
    print(f"  Closed buys:    {len(closed):,}")
    print(f"  Winners:        {len(win):,}  ({100*len(win)/len(closed):.1f}%)")
    print(f"  Losers:         {len(los):,}  ({100*len(los)/len(closed):.1f}%)")
    print(f"  Of losers, bags (never sold): {len(bag):,}  ({100*len(bag)/len(los):.1f}% of losers)")
    print()

    # Compare win vs lose vs bag distributions
    def dist(getfn, name, fmt="{:.2f}"):
        wv = [getfn(t) for t in win if getfn(t) is not None]
        lv = [getfn(t) for t in los if getfn(t) is not None]
        bv = [getfn(t) for t in bag if getfn(t) is not None]
        print(f"--- {name} ---")
        for label, xs in [("WIN", wv), ("LOSE", lv), ("BAG", bv)]:
            if not xs: continue
            print(f"  {label:>4}  n={len(xs):>5}  "
                  f"p25={fmt.format(quantile(xs,0.25))}  "
                  f"p50={fmt.format(quantile(xs,0.50))}  "
                  f"p75={fmt.format(quantile(xs,0.75))}  "
                  f"mean={fmt.format(sum(xs)/len(xs))}")

    dist(lambda t: t["age_blocks"] if t["age_blocks"] < 7200 else None,
         "TOKEN AGE AT ENTRY (blocks, capped 1hr)", "{:.0f}")
    dist(lambda t: t["entry_mcap_usd"] if 100 < t["entry_mcap_usd"] < 100_000 else None,
         "MCAP AT ENTRY (USD, capped sane)", "${:,.0f}")
    dist(lambda t: t["bnb_in"], "POSITION SIZE (BNB invested)", "{:.3f}")
    dist(lambda t: t["kols_b10"], "OTHER KOLs IN FIRST 10 BLOCKS", "{:.1f}")
    dist(lambda t: t["buyers_b3"], "BUYERS IN FIRST 3 BLOCKS", "{:.1f}")
    dist(lambda t: t["has_kol_b3"], "ANY KOL IN FIRST 3 BLOCKS (0/1)", "{:.2f}")
    dist(lambda t: t["holders_b30"], "HOLDERS BY BLOCK 30", "{:.1f}")

    print()
    print("--- DEV TIER (preference + outcome) ---")
    tier_summary = defaultdict(lambda: {"n":0, "win":0, "los":0, "bag":0, "pnl":0.0})
    for t in closed:
        s = tier_summary[t["tier"]]
        s["n"] += 1
        s["pnl"] += t["pnl_bnb"]
        if t["is_winner"]: s["win"] += 1
        elif t["is_bag"]:  s["bag"] += 1
        elif t["is_loser"]: s["los"] += 1
    print(f"  {'tier':<12} {'n':>6} {'win%':>6} {'bag%':>6} {'net_BNB':>10} {'BNB/trade':>10}")
    for tier in sorted(tier_summary, key=lambda x: -tier_summary[x]["n"]):
        s = tier_summary[tier]
        print(f"  {tier:<12} {s['n']:>6,} {100*s['win']/s['n']:>5.1f}% "
              f"{100*s['bag']/s['n']:>5.1f}% {s['pnl']:>+10.2f} {s['pnl']/s['n']:>+10.4f}")
    print()

    # Migration rate among D's tokens
    print("--- MIGRATION OUTCOME ---")
    mig_y = [t for t in closed if t["migrated"] == 1]
    mig_n = [t for t in closed if t["migrated"] == 0]
    print(f"  Migrated to PCS:    n={len(mig_y):>5,}  net_PnL={sum(t['pnl_bnb'] for t in mig_y):>+8.2f} BNB  win%={100*sum(1 for t in mig_y if t['is_winner'])/max(1,len(mig_y)):.1f}")
    print(f"  Did NOT migrate:    n={len(mig_n):>5,}  net_PnL={sum(t['pnl_bnb'] for t in mig_n):>+8.2f} BNB  win%={100*sum(1 for t in mig_n if t['is_winner'])/max(1,len(mig_n)):.1f}")
    print()

    # Hold-time bins for winners vs losers
    print("--- HOLD TIME (first buy → last sell, in seconds) ---")
    print("Winners hold longer or shorter than losers?")
    win_hold = []
    los_hold = []
    rows2 = c.query(f"""
        SELECT b.token_addr,
               min(if(b.is_buy=1, b.block, NULL)) AS fb,
               max(if(b.is_buy=0, b.block, NULL)) AS ls
        FROM lumina.token_buyers b
        WHERE b.buyer = '{KOL_D}'
        GROUP BY b.token_addr
    """).result_rows
    holds = {r[0]: ((r[2] - r[1]) if (r[1] and r[2] and r[2] > r[1]) else None) for r in rows2}
    for t in closed:
        h = holds.get(t["token"])
        if h is None: continue
        if t["is_winner"]: win_hold.append(h * 0.45)  # secs
        elif t["is_loser"]: los_hold.append(h * 0.45)
    print(f"  WIN  n={len(win_hold):>5}  p25={quantile(win_hold,0.25):>6.1f}s  p50={quantile(win_hold,0.50):>6.1f}s  p75={quantile(win_hold,0.75):>6.1f}s  p90={quantile(win_hold,0.90):>7.0f}s")
    print(f"  LOSE n={len(los_hold):>5}  p25={quantile(los_hold,0.25):>6.1f}s  p50={quantile(los_hold,0.50):>6.1f}s  p75={quantile(los_hold,0.75):>6.1f}s  p90={quantile(los_hold,0.90):>7.0f}s")
    print()

    # Per-token return distribution
    print("--- PER-TRADE RETURN (pnl_pct = bnb_out/bnb_in - 1) ---")
    pcts = [t["pnl_pct"] for t in closed if t["pnl_pct"] != 0 and abs(t["pnl_pct"]) < 50]
    for q, label in [(0.05,"p5"),(0.10,"p10"),(0.25,"p25"),(0.50,"p50"),(0.75,"p75"),(0.90,"p90"),(0.95,"p95")]:
        v = quantile(pcts, q)
        print(f"  {label:>4}: {v:+.2%}")
    pos = [p for p in pcts if p > 0]
    neg = [p for p in pcts if p < 0]
    if pos and neg:
        avg_win = sum(pos)/len(pos)
        avg_los = sum(neg)/len(neg)
        ev = 0.647 * avg_win + 0.353 * avg_los
        print(f"  Avg win:  {avg_win:+.2%}    Avg lose: {avg_los:+.2%}")
        print(f"  Implied edge per trade (using 64.7% win rate): {ev:+.2%}")
        print(f"  Win/loss avg ratio: {abs(avg_win/avg_los):.2f} (>1 = favorable asymmetry)")


if __name__ == "__main__":
    main()
