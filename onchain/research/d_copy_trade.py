"""
d_copy_trade.py — copy-trade KOL D with realistic latency, simple exit.

Final honest test before closing the project.

Strategy:
  - Watch D's wallet (single wallet, simple to subscribe to)
  - When D buys a token: at D's first_buy_block + LATENCY_BLOCKS, we observe
  - We buy at the FIRST event mcap at our observation block (this is our fill)
  - Exit using one of:
      Variant A: mechanical SL=30%/TP=2x/hold=200blk
      Variant B: copy D's exits (sell when D sells, else SL/TP/hold)
      Variant C: tighter SL=20%/TP=2x for slip-protected trades only

Costs: 0.03 BNB position, 1 gwei gas (0.00056 BNB), 1% fee/side, size-aware slip.

The realistic latency for retail with WSS is 1-2 blocks (~0.5-1s). We test 1 and 2.

If this doesn't show meaningful edge after our extensive prior work, mempool is
the only path forward and the project should close at retail constraints.
"""
import csv, sys
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

ROOT = Path("/home/kyi/LuminaV2/onchain/research")
KOL_D = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"
BNB_USD = 640.0
SIZE_BNB = 0.03
FEE = 0.01
GAS = 0.00056


def slip(s, m): return min(0.5, s/(m/BNB_USD)) if m > 0 else 0.5


def realized_pnl(em, ex):
    if em <= 0 or ex <= 0: return 0
    si = slip(SIZE_BNB, em); so = slip(SIZE_BNB, ex)
    g = ex/em
    return (SIZE_BNB * g * (1-FEE-si) * (1-FEE-so) - SIZE_BNB - GAS) * BNB_USD


def mcap_from(qi, to):
    if not to or to == 0: return 0
    return (qi/to) * 1e9 * BNB_USD


def quant(xs, q):
    s = sorted(xs)
    return s[int(q*(len(s)-1))] if s else 0


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    print("Pulling D's tokens + all events…")
    rows = c.query(f"""
      WITH d_buys AS (
        SELECT b.token_addr, min(b.block) AS d_first_buy
        FROM lumina.token_buyers b
        WHERE b.buyer = '{KOL_D}' AND b.is_buy = 1
        GROUP BY b.token_addr
      ),
      d_sells AS (
        SELECT b.token_addr, min(b.block) AS d_first_sell
        FROM lumina.token_buyers b
        WHERE b.buyer = '{KOL_D}' AND b.is_buy = 0
        GROUP BY b.token_addr
      )
      SELECT b.token_addr, b.block, b.is_buy, b.buyer, b.quote_in, b.tokens_out,
             b.log_index, db.d_first_buy, ds.d_first_sell, ts.first_block
      FROM lumina.token_buyers b
      INNER JOIN d_buys db ON b.token_addr = db.token_addr
      LEFT JOIN d_sells ds ON b.token_addr = ds.token_addr
      INNER JOIN lumina.token_summary ts ON b.token_addr = ts.token_addr
      WHERE b.tokens_out > 0
        AND b.block - db.d_first_buy BETWEEN -200 AND 1000
      ORDER BY b.token_addr, b.block, b.log_index
    """).result_rows
    print(f"  {len(rows):,} events")

    # Group per token
    tokens = defaultdict(lambda: {"events": [], "d_buy_block": None,
                                  "d_sell_block": None, "launch": None})
    for r in rows:
        tok = r[0]
        tokens[tok]["d_buy_block"] = int(r[7]) if r[7] else None
        tokens[tok]["d_sell_block"] = int(r[8]) if r[8] else None
        tokens[tok]["launch"] = int(r[9]) if r[9] else None
        tokens[tok]["events"].append({
            "block": int(r[1]),
            "is_buy": bool(r[2]),
            "buyer": (r[3] or "").lower(),
            "qi": int(r[4] or 0),
            "to": int(r[5] or 0),
            "li": int(r[6]),
        })
    print(f"  {len(tokens):,} D-tokens")

    def simulate(token_data, latency_blocks, sl_pct, tp_x, hold_blocks, copy_d_exit=False):
        """Simulate a copy-trade. Returns (reason, em, exit_mcap, pnl_usd) or None."""
        d_buy = token_data["d_buy_block"]
        d_sell = token_data["d_sell_block"]
        events = token_data["events"]
        if d_buy is None: return None
        # Our observation/entry block:
        our_entry_block = d_buy + latency_blocks
        # Find first event at our_entry_block or later (this is our fill)
        entry_event = next((e for e in events if e["block"] >= our_entry_block), None)
        if entry_event is None: return None
        em = mcap_from(entry_event["qi"], entry_event["to"])
        if em <= 500 or em > 50_000: return None
        sl_thresh = em * (1 - sl_pct)
        tp_thresh = em * tp_x
        last = em
        for e in events:
            if e["block"] <= entry_event["block"]: continue
            if e["block"] > entry_event["block"] + hold_blocks: break
            m = mcap_from(e["qi"], e["to"])
            if m <= 0: continue
            if m > em*50 and e["qi"] < 1e15: continue  # noise
            last = m
            if m <= sl_thresh:
                return ("sl", em, m, realized_pnl(em, m))
            if m >= tp_thresh:
                return ("tp", em, tp_thresh, realized_pnl(em, tp_thresh))
            # Copy D exit?
            if copy_d_exit and d_sell is not None and e["block"] >= d_sell:
                return ("copy_d", em, m, realized_pnl(em, m))
        return ("end", em, last, realized_pnl(em, last))

    # Test variants
    print("\n=== Variant A: latency=1, SL=30%, TP=2x, hold=200blk, mechanical ===")
    pnls_a = []
    em_a = []
    reasons_a = defaultdict(int)
    for tok, td in tokens.items():
        r = simulate(td, latency_blocks=1, sl_pct=0.30, tp_x=2.0, hold_blocks=200)
        if r:
            reason, em, exit_mcap, pnl = r
            pnls_a.append(pnl)
            em_a.append(em)
            reasons_a[reason] += 1
    n = len(pnls_a)
    tot = sum(pnls_a)
    wins = sum(1 for p in pnls_a if p > 0)
    print(f"  n={n:,}  total=${tot:+,.2f}  /trd=${tot/max(1,n):+.2f}  win%={100*wins/max(1,n):.1f}%")
    print(f"  $/day (487d) = ${tot/487:+.2f}")
    print(f"  reasons: {dict(reasons_a)}")
    print(f"  entry mcap: p25=${quant(em_a,0.25):,.0f}  p50=${quant(em_a,0.50):,.0f}  p75=${quant(em_a,0.75):,.0f}")

    print("\n=== Variant B: latency=1, copy D's exits + safety SL=30% ===")
    pnls_b = []
    em_b = []
    reasons_b = defaultdict(int)
    for tok, td in tokens.items():
        r = simulate(td, latency_blocks=1, sl_pct=0.30, tp_x=10.0,  # high TP so D-exit dominates
                     hold_blocks=10000, copy_d_exit=True)
        if r:
            reason, em, exit_mcap, pnl = r
            pnls_b.append(pnl)
            em_b.append(em)
            reasons_b[reason] += 1
    n = len(pnls_b)
    tot = sum(pnls_b)
    wins = sum(1 for p in pnls_b if p > 0)
    print(f"  n={n:,}  total=${tot:+,.2f}  /trd=${tot/max(1,n):+.2f}  win%={100*wins/max(1,n):.1f}%")
    print(f"  $/day (487d) = ${tot/487:+.2f}")
    print(f"  reasons: {dict(reasons_b)}")
    print(f"  entry mcap: p25=${quant(em_b,0.25):,.0f}  p50=${quant(em_b,0.50):,.0f}  p75=${quant(em_b,0.75):,.0f}")

    print("\n=== Variant C: latency=2 (more realistic), tighter SL=20%, TP=1.8x, hold=200 ===")
    pnls_c = []
    reasons_c = defaultdict(int)
    for tok, td in tokens.items():
        r = simulate(td, latency_blocks=2, sl_pct=0.20, tp_x=1.8, hold_blocks=200)
        if r:
            pnls_c.append(r[3])
            reasons_c[r[0]] += 1
    n = len(pnls_c); tot = sum(pnls_c); wins = sum(1 for p in pnls_c if p > 0)
    print(f"  n={n:,}  total=${tot:+,.2f}  /trd=${tot/max(1,n):+.2f}  win%={100*wins/max(1,n):.1f}%  "
          f"$/day=${tot/487:+.2f}")

    # === Compare D's ENTRY mcap to OUR entry mcap ===
    print("\n=== Slippage gap: D's entry mcap vs OUR entry mcap (latency=1) ===")
    d_em = []
    our_em = []
    for tok, td in tokens.items():
        d_buy = td["d_buy_block"]
        if d_buy is None: continue
        # D's entry event
        d_event = next((e for e in td["events"]
                        if e["block"] == d_buy and e["buyer"] == KOL_D and e["is_buy"]), None)
        if not d_event: continue
        d_mcap = mcap_from(d_event["qi"], d_event["to"])
        if d_mcap <= 500 or d_mcap > 50_000: continue
        # Our entry: first event after D + 1 block
        our_event = next((e for e in td["events"] if e["block"] >= d_buy + 1), None)
        if not our_event: continue
        our_mcap = mcap_from(our_event["qi"], our_event["to"])
        if our_mcap <= 0 or our_mcap > 50_000: continue
        d_em.append(d_mcap)
        our_em.append(our_mcap)
    if d_em:
        ratios = [our_em[i]/d_em[i] for i in range(len(d_em)) if d_em[i] > 0]
        print(f"  n_pairs={len(ratios):,}")
        print(f"  D's median entry: ${quant(d_em, 0.5):,.0f}")
        print(f"  Our median entry: ${quant(our_em, 0.5):,.0f}")
        print(f"  ratio (our/D):    p25={quant(ratios,0.25):.2f}  p50={quant(ratios,0.50):.2f}  p75={quant(ratios,0.75):.2f}  p90={quant(ratios,0.90):.2f}")

    # Save sample
    out = ROOT / "2026-05-01_d_copy_trade.csv"
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["pnl_a","pnl_b","pnl_c"])
        # Collect aligned samples
        n_min = min(len(pnls_a), len(pnls_b), len(pnls_c))
        for i in range(n_min):
            w.writerow([pnls_a[i], pnls_b[i], pnls_c[i]])
    print(f"\nSaved sample to {out}")


if __name__ == "__main__":
    main()
