"""
scan_token_buyers.py — paginated PURCHASE+SALE event scanner over BSC blocks
for the four.meme PROXY_MANAGER. Populates lumina.token_buyers with per-buy
granular data so we can compute wallet-level ROI and discover new KOLs.

Resumable: writes progress to lumina.scan_progress. Re-running picks up where
left off. Uses both QN endpoints in parallel to maximize throughput.

Usage:
    python3 launchpad-snipe/tools/scan_token_buyers.py
    python3 launchpad-snipe/tools/scan_token_buyers.py --from-block 73314546 --to-block 93489526
    python3 launchpad-snipe/tools/scan_token_buyers.py --reset    # drops progress, restarts
"""
from __future__ import annotations
import argparse
import concurrent.futures
import json
import os
import sys
import time
import urllib.request
import urllib.error
from itertools import count

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

PROXY_MANAGER  = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

CHUNK = 1000
BATCH_INSERT = 5000
WORKERS = 6
SCOPE = "fourmeme_purchases_sales"


def load_env() -> dict:
    env = {}
    with open("/home/kyi/LuminaV2/onchain/launchpad-snipe/.env") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line: continue
            k, v = line.split("=", 1)
            env[k] = v
    return env


_id = count(1)


def rpc_call(url: str, method: str, params: list, timeout=30):
    body = json.dumps({
        "jsonrpc": "2.0", "id": next(_id), "method": method, "params": params
    }).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def get_logs(url: str, from_block: int, to_block: int):
    """Returns list of log dicts. Raises on error."""
    res = rpc_call(url, "eth_getLogs", [{
        "address":   PROXY_MANAGER,
        "topics":    [[TOPIC_PURCHASE, TOPIC_SALE]],
        "fromBlock": hex(from_block),
        "toBlock":   hex(to_block),
    }])
    if "error" in res:
        raise RuntimeError(f"getLogs error: {res['error']}")
    return res.get("result", [])


def parse_event(log: dict) -> tuple | None:
    """Returns (token_addr, buyer, block, log_index, is_buy, quote_in, tokens_out, tx_hash)."""
    data = log.get("data", "").removeprefix("0x")
    if len(data) < 8 * 64: return None
    def w(i): return data[i*64:(i+1)*64]
    is_buy = log["topics"][0].lower() == TOPIC_PURCHASE.lower()
    return (
        "0x" + w(0)[24:].lower(),                  # token
        "0x" + w(1)[24:].lower(),                  # actor
        int(log["blockNumber"], 16),
        int(log.get("logIndex", "0x0"), 16),
        1 if is_buy else 0,
        int(w(4), 16),                              # quote_in (or quote_out for sell)
        int(w(3), 16),                              # tokens_out (or tokens_in for sell)
        log.get("transactionHash", ""),
    )


class Scanner:
    def __init__(self, urls: list[str]):
        self.urls = urls
        self.next_url_idx = 0

    def _pick(self):
        url = self.urls[self.next_url_idx % len(self.urls)]
        self.next_url_idx += 1
        return url

    def fetch_chunk(self, from_block: int, to_block: int) -> list:
        """Fetch PURCHASE+SALE logs for one chunk. Retries on transient errors."""
        url = self._pick()
        last_err = None
        for attempt in range(3):
            try:
                logs = get_logs(url, from_block, to_block)
                events = []
                for lg in logs:
                    e = parse_event(lg)
                    if e: events.append(e)
                return events
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(2 ** attempt)
                    last_err = e
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
                last_err = e
                time.sleep(1 + attempt)
                continue
            except Exception as e:
                last_err = e
                time.sleep(1)
                continue
        raise RuntimeError(f"failed chunk [{from_block}..{to_block}] after 3 retries: {last_err}")


def get_progress(client) -> int | None:
    res = client.query(f"SELECT max(last_block) FROM lumina.scan_progress WHERE scope = '{SCOPE}'").result_rows
    return res[0][0] if res and res[0][0] else None


def save_progress(client, last_block: int):
    client.insert("scan_progress", [(SCOPE, last_block)],
                  column_names=["scope", "last_block"])


def insert_events(client, events: list[tuple]):
    if not events: return
    client.insert("token_buyers", events, column_names=[
        "token_addr", "buyer", "block", "log_index",
        "is_buy", "quote_in", "tokens_out", "tx_hash",
    ])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-block", type=int, default=73314546)
    ap.add_argument("--to-block",   type=int, default=93489526)
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--no-resume", action="store_true",
                    help="Ignore scan_progress; scan exact requested range")
    ap.add_argument("--max-workers", type=int, default=WORKERS)
    ap.add_argument("--chunk", type=int, default=CHUNK)
    args = ap.parse_args()

    env = load_env()
    urls = [env.get("QUICKNODE_BSC_RPC_URL")]
    if env.get("QUICKNODE_BSC_RPC_URL_2"):
        urls.append(env["QUICKNODE_BSC_RPC_URL_2"])
    print(f"RPC endpoints: {len(urls)}")

    client = get_client()
    if args.reset:
        client.command(f"ALTER TABLE lumina.scan_progress DELETE WHERE scope = '{SCOPE}'")
        print("[reset] progress cleared")

    last_done = get_progress(client)
    if args.no_resume:
        start_block = args.from_block
    else:
        start_block = max(args.from_block, (last_done or args.from_block - 1) + 1)
    end_block = args.to_block

    if start_block > end_block:
        print(f"already done up to {last_done}; nothing to do")
        return

    total_chunks = (end_block - start_block + args.chunk) // args.chunk
    print(f"scan range: {start_block:,} → {end_block:,}  ({total_chunks:,} chunks of {args.chunk})")
    print(f"workers: {args.max_workers}")

    scanner = Scanner(urls)
    chunks = []
    cur = start_block
    while cur <= end_block:
        nxt = min(cur + args.chunk - 1, end_block)
        chunks.append((cur, nxt))
        cur = nxt + 1

    buf: list[tuple] = []
    n_events = 0
    n_chunks_done = 0
    t0 = time.time()
    save_every_chunks = 200

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as pool:
        # Submit in waves to limit memory
        wave_size = args.max_workers * 4
        for wave_start in range(0, len(chunks), wave_size):
            wave = chunks[wave_start:wave_start + wave_size]
            futs = {pool.submit(scanner.fetch_chunk, lo, hi): (lo, hi) for lo, hi in wave}
            for fut in concurrent.futures.as_completed(futs):
                lo, hi = futs[fut]
                try:
                    events = fut.result()
                except Exception as e:
                    print(f"  [error] chunk {lo}-{hi}: {e}", flush=True)
                    continue
                buf.extend(events)
                n_events += len(events)
                n_chunks_done += 1

                if len(buf) >= BATCH_INSERT:
                    insert_events(client, buf)
                    buf = []

                if n_chunks_done % save_every_chunks == 0:
                    save_progress(client, hi)
                    elapsed = time.time() - t0
                    rate = n_chunks_done / elapsed
                    eta = (len(chunks) - n_chunks_done) / max(rate, 0.01)
                    pct = 100 * n_chunks_done / len(chunks)
                    print(f"  [{pct:5.1f}%] {n_chunks_done:>5}/{len(chunks)} chunks  "
                          f"events={n_events:>7,}  rate={rate:>5.1f} chunks/s  eta={eta/60:>4.1f}min",
                          flush=True)

    # Final flush
    if buf:
        insert_events(client, buf)
    save_progress(client, end_block)

    elapsed = time.time() - t0
    print(f"\n=== complete ===")
    print(f"  duration: {elapsed/60:.1f} min")
    print(f"  events:   {n_events:,}")
    print(f"  rate:     {n_events/max(elapsed,1):.0f} events/sec, {n_chunks_done/max(elapsed,1):.1f} chunks/sec")


if __name__ == "__main__":
    main()
