"""
multi_kol_copy_trade.py — extend D-copy strategy to D + A + B + C.

Builds on the finding: copying D's EXITS at +1 block latency = +$22/day backtest.

Test:
  - Copy each of {D, A, B, C} independently with their own exits
  - Combined PnL (deduped on token — first KOL to buy wins)
  - Entry: +1 block latency from KOL's first buy
  - Exit: copy that KOL's first sell, with safety SL=30%
"""
import csv, sys
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

ROOT = Path("/home/kyi/LuminaV2/onchain/research")
KOLS = {
    "D": "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373",
    "A": "0xbf004bff64725914ee36d03b87d6965b0ced4903",
    "B": "0xfe631cd3c9f7e879f936515265302677805f87b9",
    "C": "0x7a2363a401b2340c7941dd2eeff0196a5078d2e6",
}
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


def simulate_copy(events, kol_buy_block, kol_sell_block, latency=1,
                  sl_pct=0.30, hold_blocks=10000):
    """Copy KOL: enter +latency block, exit at KOL's sell or SL."""
    if kol_buy_block is None: return None
    our_entry_block = kol_buy_block + latency
    entry = next((e for e in events if e["block"] >= our_entry_block), None)
    if entry is None: return None
    em = mcap_from(entry["qi"], entry["to"])
    if em <= 500 or em > 50_000: return None
    sl_thresh = em * (1 - sl_pct)
    last = em
    for e in events:
        if e["block"] <= entry["block"]: continue
        if e["block"] > entry["block"] + hold_blocks: break
        m = mcap_from(e["qi"], e["to"])
        if m <= 0: continue
        if m > em*50 and e["qi"] < 1e15: continue
        last = m
        if m <= sl_thresh:
            return ("sl", em, m, realized_pnl(em, m))
        if kol_sell_block is not None and e["block"] >= kol_sell_block:
            return ("copy_exit", em, m, realized_pnl(em, m))
    return ("end", em, last, realized_pnl(em, last))


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")

    # Pull each KOL's first buys + sells
    print("Loading per-KOL first-buy + first-sell per token…")
    kol_buys = {}
    kol_sells = {}
    for name, addr in KOLS.items():
        rows_b = c.query(f"""
          SELECT token_addr, min(block) FROM lumina.token_buyers
          WHERE buyer = '{addr}' AND is_buy = 1 GROUP BY token_addr
        """).result_rows
        kol_buys[name] = {r[0]: int(r[1]) for r in rows_b}
        rows_s = c.query(f"""
          SELECT token_addr, min(block) FROM lumina.token_buyers
          WHERE buyer = '{addr}' AND is_buy = 0 GROUP BY token_addr
        """).result_rows
        kol_sells[name] = {r[0]: int(r[1]) for r in rows_s}
        print(f"  {name}: {len(kol_buys[name]):>6,} tokens bought, {len(kol_sells[name]):>6,} have sells")

    # Aggregate union of all tokens any of D/A/B/C bought
    all_tokens = set()
    for name in KOLS:
        all_tokens.update(kol_buys[name].keys())
    print(f"\n  Union: {len(all_tokens):,} unique tokens any KOL bought")

    # Pull events for these tokens — narrow window to keep memory bounded
    # We need events from KOL_buy_block - 5 to + 5000 blocks (post-buy window).
    # But we don't know each token's KOL_buy_block here — use a heuristic:
    # only pull events within first 5000 blocks of token launch (covers most KOL-trades).
    tokens_meta = defaultdict(list)
    BATCH = 1500   # smaller to stay under CH memory ceiling
    tok_list = list(all_tokens)
    print(f"\nPulling events in {len(tok_list)//BATCH + 1} batches (limited to first 5000 blocks of each token)…")
    import time
    t0 = time.time()
    for i in range(0, len(tok_list), BATCH):
        batch = tok_list[i:i+BATCH]
        sql = f"""
          SELECT b.token_addr, b.block, b.is_buy, b.buyer, b.quote_in, b.tokens_out, b.log_index
          FROM lumina.token_buyers b
          INNER JOIN lumina.token_summary ts ON b.token_addr = ts.token_addr
          WHERE b.token_addr IN ('{"','".join(batch)}')
            AND b.tokens_out > 0
            AND b.block - ts.first_block BETWEEN 0 AND 5000
          ORDER BY b.token_addr, b.block, b.log_index
        """
        rows = c.query(sql).result_rows
        for r in rows:
            tokens_meta[r[0]].append({
                "block": int(r[1]), "is_buy": bool(r[2]),
                "buyer": (r[3] or "").lower(),
                "qi": int(r[4] or 0), "to": int(r[5] or 0),
                "li": int(r[6]),
            })
        if (i // BATCH) % 3 == 0:
            print(f"  batch {i//BATCH+1}/{len(tok_list)//BATCH+1}  rows-so-far: "
                  f"{sum(len(v) for v in tokens_meta.values()):,}  in {time.time()-t0:.0f}s",
                  flush=True)

    print(f"\n=== Per-KOL copy results (latency=1, copy-exit + SL=30%) ===")
    print(f"{'KOL':<3} {'n':>6} {'total':>11} {'/trd':>7} {'win%':>6} {'mig%':>6} {'$/day':>8}")
    per_kol = {}
    for name in KOLS:
        pnls = []
        wins = 0
        for tok in kol_buys[name]:
            evs = tokens_meta.get(tok)
            if not evs: continue
            r = simulate_copy(evs, kol_buys[name].get(tok), kol_sells[name].get(tok))
            if r:
                pnls.append(r[3])
                if r[3] > 0: wins += 1
        n = len(pnls); tot = sum(pnls)
        per_kol[name] = pnls
        print(f"{name:<3} {n:>6,} {tot:>+11,.0f} {tot/max(1,n):>+7.2f} "
              f"{100*wins/max(1,n):>5.1f}%   --   {tot/487:>+7.2f}")

    # === Combined: dedupe by token (first-KOL-to-buy wins) ===
    print(f"\n=== Combined (dedup, first KOL to buy each token wins) ===")
    token_first_kol = {}
    for tok in all_tokens:
        candidates = []
        for name in KOLS:
            if tok in kol_buys[name]:
                candidates.append((name, kol_buys[name][tok]))
        if not candidates: continue
        # First by block
        first_kol = min(candidates, key=lambda x: x[1])[0]
        token_first_kol[tok] = first_kol

    pnls_combined = []
    by_kol_n = defaultdict(int)
    for tok, kol_name in token_first_kol.items():
        evs = tokens_meta.get(tok)
        if not evs: continue
        r = simulate_copy(evs, kol_buys[kol_name].get(tok), kol_sells[kol_name].get(tok))
        if r:
            pnls_combined.append(r[3])
            by_kol_n[kol_name] += 1
    n = len(pnls_combined); tot = sum(pnls_combined)
    wins = sum(1 for p in pnls_combined if p > 0)
    print(f"  n={n:,}  total=${tot:+,.0f}  /trd=${tot/max(1,n):+.2f}  "
          f"win%={100*wins/max(1,n):.1f}%  $/day=${tot/487:+.2f}")
    print(f"  trades-per-KOL: {dict(by_kol_n)}")

    # === Filter: only copy if KOL's typical pump on this dev's tokens is high ===
    # Approximate by: filter to tokens where KOL is in our profile data
    # (This is the same set basically)

    # === Latency sensitivity ===
    print(f"\n=== Latency sensitivity (D-only) ===")
    for lat in (0, 1, 2, 3, 5):
        pnls = []
        for tok in kol_buys["D"]:
            evs = tokens_meta.get(tok)
            if not evs: continue
            r = simulate_copy(evs, kol_buys["D"].get(tok), kol_sells["D"].get(tok), latency=lat)
            if r:
                pnls.append(r[3])
        n = len(pnls); tot = sum(pnls); w = sum(1 for p in pnls if p>0)
        print(f"  latency={lat}blk: n={n:,}  $/day={tot/487:+7.2f}  win%={100*w/max(1,n):>5.1f}%")

    # Save
    out = ROOT / "2026-05-01_multi_kol_copy.csv"
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["kol", "n_trades", "total_pnl", "per_trade", "per_day", "win_pct"])
        for name in KOLS:
            pp = per_kol[name]
            wins = sum(1 for p in pp if p > 0)
            w.writerow([name, len(pp), sum(pp), sum(pp)/max(1,len(pp)),
                        sum(pp)/487, 100*wins/max(1,len(pp))])
        w.writerow(["COMBINED", len(pnls_combined), sum(pnls_combined),
                    sum(pnls_combined)/max(1,len(pnls_combined)),
                    sum(pnls_combined)/487,
                    100*sum(1 for p in pnls_combined if p>0)/max(1,len(pnls_combined))])
    print(f"\nSaved {out}")


if __name__ == "__main__":
    main()
