"""
scan_kol_token_flow.py — for each priority KOL wallet, pull all ERC-20 Transfer
events (in/out) over a configurable block window and aggregate per-token activity.

Output:
  data/kol_token_flow.csv   — one row per (kol, token) with in/out counts + volumes
  data/kol_token_flow.jsonl — full raw events (one JSON per line)

Read-only. No keys required (uses public RPCs).
"""
import argparse, concurrent.futures, json, os, sys, time, urllib.request
from collections import defaultdict
from itertools import count
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KOL_FILE = ROOT / "kol_wallets" / "eth_kols.json"
OUT_DIR  = ROOT / "data"

TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
WETH = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
USDC = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
USDT = "0xdac17f958d2ee523a2206206994597c13d831ec7"
DAI  = "0x6b175474e39094c44da98b954eedeac495271d0f"
STABLES = {WETH, USDC, USDT, DAI}

# RPCs that ACCEPT topic-only filters (no address constraint)
RPCS = [
    "https://eth.drpc.org",
    "https://ethereum-rpc.publicnode.com",  # falls back if drpc errors
]

_id = count(1)


def load_env():
    env = {}
    p = ROOT / ".env"
    if p.exists():
        for line in open(p):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k] = v
    return env


def rpc_call(url: str, method: str, params: list, timeout: int = 30):
    body = json.dumps({"jsonrpc": "2.0", "id": next(_id), "method": method, "params": params}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json",
        "User-Agent": "lumina-research/0.1",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def get_logs(url: str, fb: int, tb: int, topic1=None, topic2=None):
    """Pull ERC-20 Transfer logs in [fb, tb] with optional topic filters."""
    topics = [TRANSFER_TOPIC, topic1, topic2]
    while topics and topics[-1] is None:
        topics.pop()
    res = rpc_call(url, "eth_getLogs", [{
        "fromBlock": hex(fb),
        "toBlock":   hex(tb),
        "topics":    topics,
    }])
    if "error" in res:
        raise RuntimeError(f"eth_getLogs failed [{fb}-{tb}]: {res['error']}")
    return res.get("result", [])


def fetch_chunk_with_retry(fb: int, tb: int, topic1=None, topic2=None, max_attempts=3):
    """Try each RPC with retry until one succeeds."""
    for attempt in range(max_attempts):
        for url in RPCS:
            try:
                return get_logs(url, fb, tb, topic1, topic2)
            except Exception as e:
                err = str(e)[:80]
                continue
        time.sleep(1 + attempt)
    raise RuntimeError(f"all RPCs failed for [{fb}-{tb}]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30,
                    help="How many days back to scan. ETH ~7200 blocks/day.")
    ap.add_argument("--chunk", type=int, default=5000, help="blocks per eth_getLogs call")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    env = load_env()  # noqa
    cur = rpc_call(RPCS[0], "eth_blockNumber", [])
    cur_blk = int(cur["result"], 16)
    fb_start = cur_blk - args.days * 7200
    print(f"Block range: {fb_start:,} → {cur_blk:,} ({args.days}d, ~{cur_blk-fb_start:,} blocks)")

    with open(KOL_FILE) as f:
        priority = json.load(f)["priority"]

    # Build chunk list
    chunks = []
    cb = fb_start
    while cb <= cur_blk:
        nxt = min(cb + args.chunk - 1, cur_blk)
        chunks.append((cb, nxt))
        cb = nxt + 1
    print(f"Chunks: {len(chunks)} per direction × 2 (in/out) × {len(priority)} KOLs = "
          f"{len(chunks)*2*len(priority)} eth_getLogs calls")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    raw_path = OUT_DIR / "kol_token_flow.jsonl"
    f_raw = open(raw_path, "w")

    # per (kol, token, direction) → counts + volumes (in token units)
    flow = defaultdict(lambda: {"n": 0, "vol": 0.0})

    def task(kol_name, kol_addr, fb, tb, direction):
        padded = "0x000000000000000000000000" + kol_addr[2:].lower()
        if direction == "in":
            logs = fetch_chunk_with_retry(fb, tb, topic1=None, topic2=padded)
        else:
            logs = fetch_chunk_with_retry(fb, tb, topic1=padded, topic2=None)
        return kol_name, kol_addr, direction, logs

    t0 = time.time()
    n_done = 0
    n_total = len(chunks) * 2 * len(priority)
    n_logs = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = []
        for kol_name, kol_addr in priority.items():
            for fb, tb in chunks:
                for direction in ("in", "out"):
                    futs.append(pool.submit(task, kol_name, kol_addr, fb, tb, direction))
        for fut in concurrent.futures.as_completed(futs):
            try:
                kol_name, kol_addr, direction, logs = fut.result()
            except Exception as e:
                print(f"  [error] {e}")
                continue
            for lg in logs:
                token = lg.get("address", "").lower()
                # Decode value (last topic in legacy Transfer is in data, not topics)
                try:
                    val = int(lg.get("data", "0x0"), 16)
                except Exception:
                    val = 0
                key = (kol_name, token, direction)
                flow[key]["n"] += 1
                flow[key]["vol"] += val
                n_logs += 1
                f_raw.write(json.dumps({
                    "kol": kol_name, "kol_addr": kol_addr, "dir": direction,
                    "token": token, "block": int(lg.get("blockNumber", "0x0"), 16),
                    "tx_hash": lg.get("transactionHash"),
                    "raw_value": val,
                }) + "\n")
            n_done += 1
            if n_done % 50 == 0:
                el = time.time() - t0
                rate = n_done/el
                eta = (n_total - n_done) / max(rate, 0.01)
                print(f"  [{100*n_done/n_total:5.1f}%] {n_done}/{n_total}  logs={n_logs:,}  rate={rate:.1f}/s  eta={eta/60:.1f}min", flush=True)

    f_raw.close()
    el = time.time() - t0
    print(f"\nScan complete in {el/60:.1f}min. Total log events: {n_logs:,}")

    # Aggregate to per-(kol, token) summary
    agg = defaultdict(lambda: {"in_n": 0, "in_vol": 0.0, "out_n": 0, "out_vol": 0.0})
    for (kol_name, token, direction), v in flow.items():
        col_n   = "in_n"   if direction == "in" else "out_n"
        col_vol = "in_vol" if direction == "in" else "out_vol"
        agg[(kol_name, token)][col_n]   += v["n"]
        agg[(kol_name, token)][col_vol] += v["vol"]

    summary_path = OUT_DIR / "kol_token_flow.csv"
    with open(summary_path, "w") as f:
        f.write("kol,token,is_stable,n_in,n_out,total_swaps,raw_vol_in,raw_vol_out\n")
        for (kol_name, token), v in sorted(agg.items(), key=lambda x: -(x[1]["in_n"] + x[1]["out_n"])):
            is_stable = 1 if token in STABLES else 0
            f.write(f"{kol_name},{token},{is_stable},{v['in_n']},{v['out_n']},"
                    f"{v['in_n']+v['out_n']},{v['raw_vol_in'] if 'raw_vol_in' in v else v['in_vol']},"
                    f"{v['raw_vol_out'] if 'raw_vol_out' in v else v['out_vol']}\n")
    print(f"Summary: {summary_path}")
    print(f"Raw events: {raw_path} ({raw_path.stat().st_size/1024:.0f} KB)")

    # Quick top-tokens-by-activity preview
    print()
    print("=== Top 20 (kol, token) by total swaps (excluding stables) ===")
    rows = []
    for (kol_name, token), v in agg.items():
        if token in STABLES: continue
        total = v["in_n"] + v["out_n"]
        if total < 2: continue
        rows.append((kol_name, token, v["in_n"], v["out_n"], total))
    rows.sort(key=lambda r: -r[4])
    for kol, tok, ni, no, total in rows[:20]:
        print(f"  {kol}  {tok}  in={ni:>3} out={no:>3} total={total:>4}")


if __name__ == "__main__":
    main()
