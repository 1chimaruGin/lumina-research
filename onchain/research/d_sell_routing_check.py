"""
d_sell_routing_check.py — verify whether D uses GMGN/MEV-protect ONLY on sells.

User's earlier claim: "front running is not possible due to MEV-protected GMGN swap proxy."
Buy-routing audit showed 100% direct fourmeme. Now check sells.
"""
import os, sys
from collections import Counter
sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client
from mcap_lib import RPC

D = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"

KNOWN = {
    "0x5c952063c7fc8610ffdb798152d69f0b9550762b": "FOURMEME_PROXY",
    "0x1de460f363af910f51726def188f9004276bf4bc": "FOURMEME_HELPER3",
    "0x10ed43c718714eb63d5aa57b78b54704e256024e": "PCS_V2_ROUTER",
    "0x13f4ea83d0bd40e75c8222255bc855a974568dd4": "PCS_V3_ROUTER",
    "0x1b81d678ffb9c0263b24a97847620c99d213eb14": "PCS_SMART_ROUTER",
    "0x111111125421ca6dc452d289314280a0f8842a65": "1INCH_V6",
    "0x1111111254eeb25477b68fb85ed929f73a960582": "1INCH_V5",
    "0xdef1c0ded9bec7f1a1670819833240f027b25eff": "0X_PROTOCOL",
    "0xb300000b72deaeb607a12d5f54773d1c19c7028d": "GMGN_SWAP_PROXY",
    "0x9be4ce5da39c8a8e02d2acdef41ad1c92dee2e9d": "GMGN_PROXY_ALT",
}


def main():
    c = get_client()
    rows = c.query(f"""
        SELECT tx_hash
        FROM token_buyers
        WHERE buyer='{D}' AND is_buy=0 AND tx_hash != ''
        ORDER BY block DESC
        LIMIT 200
    """).result_rows
    tx_hashes = [r[0] for r in rows]

    rpc_url = os.environ.get("QUICKNODE_BSC_RPC_URL")
    if not rpc_url:
        for line in open("/home/kyi/LuminaV2/onchain/launchpad-snipe/.env"):
            if line.startswith("QUICKNODE_BSC_RPC_URL="):
                rpc_url = line.split("=",1)[1].strip()
                break
    if not rpc_url:
        rpc_url = "https://bsc-dataseed.binance.org/"

    rpc = RPC(rpc_url)
    counts = Counter()
    samples = []
    for i, txh in enumerate(tx_hashes):
        try:
            r = rpc.call("eth_getTransactionByHash", [txh], timeout=10, max_retries=2)
            tx = r.get("result")
            if not tx: continue
            to_addr = (tx.get("to") or "").lower()
            label = KNOWN.get(to_addr, f"UNKNOWN:{to_addr}")
            counts[label] += 1
            if len(samples) < 8:
                samples.append((txh, to_addr, label))
        except Exception:
            pass
        if (i+1) % 50 == 0:
            print(f"  {i+1}/{len(tx_hashes)}", flush=True)

    print("\n=== D's SELL routing (200 most recent) ===")
    for label, n in counts.most_common(15):
        print(f"  {label:<30}  {n:>3}  ({100*n/sum(counts.values()):.1f}%)")
    print("\n=== Samples ===")
    for txh, to, label in samples:
        print(f"  {txh[:18]}…  to={to}  {label}")


if __name__ == "__main__":
    main()
