"""
scan_launchpad_buyers.py — multi-launchpad event scanner. Supports four.meme,
Flap.sh, and GraFun.

Each launchpad has its own contract address and event signatures. The parser
for each is hand-coded (event ABIs differ).

Output: lumina.token_buyers (shared schema, with `launchpad` column)

Usage:
    python3 launchpad-snipe/tools/scan_launchpad_buyers.py --launchpad flap
    python3 launchpad-snipe/tools/scan_launchpad_buyers.py --launchpad grafun
    python3 launchpad-snipe/tools/scan_launchpad_buyers.py --launchpad fourmeme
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


# ── Launchpad registry ──────────────────────────────────────────────────────
# Each entry: address, list of (topic, parser_name) for buy/sell events.

LAUNCHPADS = {
    "fourmeme": {
        "address": "0x5c952063c7fc8610ffdb798152d69f0b9550762b",
        "topics": [
            "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942",  # PURCHASE
            "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19",  # SALE
        ],
        "parser": "parse_fourmeme",
    },
    "flap": {
        # Flap Portal proxy. Verified live: TokenBought 2070/10kblk, TokenSold 362/10kblk.
        "address": "0xe2cE6ab80874Fa9Fa2aAE65D277Dd6B8e65C9De0",
        "topics": [
            "0xa800a2038683844fac66747f771bfdfae862eb28b16bcfa387afa9fbacce8ff7",  # TokenBought
            "0x03a4693e592f5e75dc7c136acb39b146d2b4966c0e509c34f362dee02b3b861a",  # TokenSold
        ],
        "parser": "parse_flap",
    },
    "grafun": {
        # GraFun Manager proxy. Single Swap event with bool isBuy in data.
        "address": "0x8341b19a2a602eae0f22633b6da12e1b016e6451",
        "topics": [
            "0xf3369c7e0aa652773c7246b5481ca4b1ee0b408d90467d2ce93b165b9938fde5",  # Swap
        ],
        "parser": "parse_grafun",
    },
}


# ── Event parsers (one per launchpad) ───────────────────────────────────────

def _w(data: str, i: int) -> str:
    """Extract 32-byte word i from hex data (no 0x prefix)."""
    return data[i*64:(i+1)*64]


def parse_fourmeme(log: dict) -> tuple | None:
    """four.meme PROXY_MANAGER PURCHASE/SALE event.
    Data words: 0=token, 1=actor, 3=tokens_out, 4=quote_in, 6=token_reserve, 7=total_funds.
    """
    TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
    data = log.get("data", "").removeprefix("0x")
    if len(data) < 8 * 64: return None
    is_buy = log["topics"][0].lower() == TOPIC_PURCHASE.lower()
    return (
        "fourmeme",
        "0x" + _w(data, 0)[24:].lower(),
        "0x" + _w(data, 1)[24:].lower(),
        int(log["blockNumber"], 16),
        int(log.get("logIndex", "0x0"), 16),
        1 if is_buy else 0,
        int(_w(data, 4), 16),
        int(_w(data, 3), 16),
        log.get("transactionHash", ""),
    )


def parse_flap(log: dict) -> tuple | None:
    """Flap.sh TokenBought/TokenSold event.
    event TokenBought(uint256 ts, address token, address buyer,
                      uint256 amount, uint256 eth, uint256 fee, uint256 postPrice)
    All params in data (no indexed). Word 1=token, 2=buyer, 3=amount, 4=eth.
    """
    BOUGHT = "0xa800a2038683844fac66747f771bfdfae862eb28b16bcfa387afa9fbacce8ff7"
    data = log.get("data", "").removeprefix("0x")
    if len(data) < 7 * 64: return None
    is_buy = log["topics"][0].lower() == BOUGHT.lower()
    return (
        "flap",
        "0x" + _w(data, 1)[24:].lower(),     # token
        "0x" + _w(data, 2)[24:].lower(),     # buyer/seller
        int(log["blockNumber"], 16),
        int(log.get("logIndex", "0x0"), 16),
        1 if is_buy else 0,
        int(_w(data, 4), 16),                 # eth (BNB amount)
        int(_w(data, 3), 16),                 # tokens
        log.get("transactionHash", ""),
    )


def parse_grafun(log: dict) -> tuple | None:
    """GraFun Swap event.
    event Swap(address indexed token, address indexed ?, address indexed user,
               bool isBuy, uint256 a, uint256 b, uint256 c, uint256 d)
    topics: [sig, token, ?, user]
    data:   isBuy (bool=word0 0/1), then 4 uints
    """
    topics = log.get("topics", [])
    if len(topics) < 4: return None
    data = log.get("data", "").removeprefix("0x")
    if len(data) < 5 * 64: return None
    is_buy = int(_w(data, 0), 16) == 1
    return (
        "grafun",
        "0x" + topics[1][26:].lower(),       # token
        "0x" + topics[3][26:].lower(),       # user
        int(log["blockNumber"], 16),
        int(log.get("logIndex", "0x0"), 16),
        1 if is_buy else 0,
        int(_w(data, 1), 16),                 # uint a (could be amount or eth)
        int(_w(data, 2), 16),                 # uint b
        log.get("transactionHash", ""),
    )


PARSERS = {
    "parse_fourmeme": parse_fourmeme,
    "parse_flap":     parse_flap,
    "parse_grafun":   parse_grafun,
}


# ── Scanner ─────────────────────────────────────────────────────────────────

CHUNK = 1000
BATCH_INSERT = 5000
WORKERS = 6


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
    body = json.dumps({"jsonrpc":"2.0","id":next(_id),"method":method,"params":params}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


class Scanner:
    def __init__(self, urls: list[str], lp_cfg: dict):
        self.urls = urls
        self.next_url_idx = 0
        self.address = lp_cfg["address"].lower()
        self.topics = [t.lower() for t in lp_cfg["topics"]]
        self.parser = PARSERS[lp_cfg["parser"]]

    def _pick(self):
        url = self.urls[self.next_url_idx % len(self.urls)]
        self.next_url_idx += 1
        return url

    def fetch_chunk(self, from_block: int, to_block: int) -> list:
        url = self._pick()
        for attempt in range(3):
            try:
                res = rpc_call(url, "eth_getLogs", [{
                    "address":   self.address,
                    "topics":    [self.topics],
                    "fromBlock": hex(from_block),
                    "toBlock":   hex(to_block),
                }])
                if "error" in res:
                    raise RuntimeError(f"getLogs error: {res['error']}")
                logs = res.get("result", [])
                events = []
                for lg in logs:
                    e = self.parser(lg)
                    if e: events.append(e)
                return events
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(2 ** attempt); continue
                raise
            except Exception:
                time.sleep(1 + attempt); continue
        raise RuntimeError(f"failed chunk [{from_block}..{to_block}]")


def get_progress(client, scope: str) -> int | None:
    res = client.query(f"SELECT max(last_block) FROM lumina.scan_progress WHERE scope = '{scope}'").result_rows
    return res[0][0] if res and res[0][0] else None


def save_progress(client, scope: str, last_block: int):
    client.insert("scan_progress", [(scope, last_block)],
                  column_names=["scope", "last_block"])


def insert_events(client, events: list[tuple]):
    if not events: return
    client.insert("token_buyers_v2", events, column_names=[
        "launchpad", "token_addr", "buyer", "block", "log_index",
        "is_buy", "quote_in", "tokens_out", "tx_hash",
    ])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--launchpad", required=True, choices=list(LAUNCHPADS.keys()))
    ap.add_argument("--from-block", type=int, required=True)
    ap.add_argument("--to-block",   type=int, required=True)
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--max-workers", type=int, default=WORKERS)
    ap.add_argument("--chunk", type=int, default=CHUNK)
    args = ap.parse_args()

    env = load_env()
    urls = [env.get("QUICKNODE_BSC_RPC_URL")]
    if env.get("QUICKNODE_BSC_RPC_URL_2"):
        urls.append(env["QUICKNODE_BSC_RPC_URL_2"])
    print(f"RPC endpoints: {len(urls)}")

    lp = LAUNCHPADS[args.launchpad]
    scope = f"{args.launchpad}_buyers"
    client = get_client()
    if args.reset:
        client.command(f"ALTER TABLE lumina.scan_progress DELETE WHERE scope = '{scope}'")

    last_done = get_progress(client, scope)
    start_block = max(args.from_block, (last_done or args.from_block - 1) + 1)
    end_block = args.to_block

    if start_block > end_block:
        print(f"already done up to {last_done}; nothing to do")
        return

    chunks = []
    cur = start_block
    while cur <= end_block:
        nxt = min(cur + args.chunk - 1, end_block)
        chunks.append((cur, nxt))
        cur = nxt + 1

    print(f"launchpad: {args.launchpad}")
    print(f"address:   {lp['address']}")
    print(f"scan:      {start_block:,} → {end_block:,}  ({len(chunks):,} chunks)")
    print(f"workers:   {args.max_workers}")

    scanner = Scanner(urls, lp)
    buf: list[tuple] = []
    n_events = 0
    n_chunks_done = 0
    t0 = time.time()

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as pool:
        wave_size = args.max_workers * 4
        for wave_start in range(0, len(chunks), wave_size):
            wave = chunks[wave_start:wave_start + wave_size]
            futs = {pool.submit(scanner.fetch_chunk, lo, hi): (lo, hi) for lo, hi in wave}
            for fut in concurrent.futures.as_completed(futs):
                lo, hi = futs[fut]
                try:
                    events = fut.result()
                except Exception as e:
                    print(f"  [error] chunk {lo}-{hi}: {e}", flush=True); continue
                buf.extend(events); n_events += len(events); n_chunks_done += 1
                if len(buf) >= BATCH_INSERT:
                    insert_events(client, buf); buf = []
                if n_chunks_done % 200 == 0:
                    save_progress(client, scope, hi)
                    elapsed = time.time() - t0; rate = n_chunks_done / elapsed
                    eta = (len(chunks) - n_chunks_done) / max(rate, 0.01)
                    pct = 100 * n_chunks_done / len(chunks)
                    print(f"  [{pct:5.1f}%] {n_chunks_done:>5}/{len(chunks)}  events={n_events:>7,}  "
                          f"rate={rate:>5.1f} c/s  eta={eta/60:>4.1f}min", flush=True)

    if buf: insert_events(client, buf)
    save_progress(client, scope, end_block)
    elapsed = time.time() - t0
    print(f"\n=== {args.launchpad} complete: {elapsed/60:.1f}min, {n_events:,} events ===")


if __name__ == "__main__":
    main()
