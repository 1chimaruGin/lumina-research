"""
Fetch creator addresses for D's sniped tokens.

Strategy:
1. For each token, binary-search its creation block (date known from sniper_D.csv)
2. Find Transfer(from=0x0) mint event in ±5000-block window around estimated date
3. Scan ±10 blocks on PROXY_MANAGER for the TokenCreate event
4. Extract creator from data (current ABI) or topic1 (legacy ABI)

BSC in 2026: ~192,000 blocks/day (block time ~0.45s).
"""
from __future__ import annotations
import os
import csv, json, sys, time, logging
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Optional
import urllib.request

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("fetch_creators")

ROOT = Path(__file__).parent.parent.parent
# Use OLD RPC which works for small windows
RPC_URL = os.environ.get("QUICKNODE_BSC_RPC_URL", "https://bsc-dataseed.bnbchain.org")
PROXY_MANAGER = "0x5c952063c7fc8610FFDB798152D69F0B9550762b"
TOPIC_TOKEN_CREATE        = "0x396d5e902b675b032348d3d2e9517ee8f0c4a926603fbc075d3d282ff00cad20"
TOPIC_TOKEN_CREATE_LEGACY = "0x589f95642efe902cf4021543f39840e7f9cecd61430e908f946dda4ffef3a29f"
TOPIC_TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO_TOPIC = "0x" + "0"*64

OUTPUT = Path(__file__).parent / "creators_rpc.json"
WINDOW = 5000      # blocks per scan window (~37 min at 192k/day)
PROXY_HALF = 10    # ±blocks around mint block for PROXY_MANAGER scan


def rpc(method: str, params: list) -> dict:
    payload = json.dumps({"jsonrpc":"2.0","id":1,"method":method,"params":params}).encode()
    req = urllib.request.Request(RPC_URL, data=payload, headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def get_logs(from_block: int, to_block: int, address: str, topics: list) -> list[dict]:
    res = rpc("eth_getLogs", [{
        "fromBlock": hex(from_block),
        "toBlock":   hex(to_block),
        "address":   address,
        "topics":    topics,
    }])
    return res.get("result", [])


# ── Block timestamp calibration ───────────────────────────────────────────────

def calibrate(cur_block: int) -> dict[date, int]:
    """
    Estimate BSC block numbers for each date in D's range.
    Returns {date: approximate_start_block}.
    """
    # Get current block timestamp
    b = rpc("eth_getBlockByNumber", [hex(cur_block), False])["result"]
    cur_ts = int(b["timestamp"], 16)

    # Sample a block 8 days back to estimate blocks/day
    blk_8d = cur_block - 8 * 192_000  # rough initial guess
    b8 = rpc("eth_getBlockByNumber", [hex(blk_8d), False])["result"]
    ts_8d = int(b8["timestamp"], 16)

    actual_bpd = (cur_block - blk_8d) / ((cur_ts - ts_8d) / 86400)
    log.info(f"Blocks/day estimate: {actual_bpd:.0f}")

    # Build date→block map for all dates in D's range
    date_map: dict[date, int] = {}
    d = date(2026, 2, 16)  # D's earliest trade date
    today_d = date(2026, 4, 8)
    while d <= today_d:
        days_ago = (today_d - d).days
        # Use current timestamp to estimate block at midnight UTC for this date
        midnight_ts = cur_ts - days_ago * 86400
        # Block at midnight ≈ cur_block - (cur_ts - midnight_ts) * blocks/sec
        bps = actual_bpd / 86400
        date_map[d] = int(cur_block - (cur_ts - midnight_ts) * bps)
        d += timedelta(days=1)

    return date_map, actual_bpd


def find_mint_block(token: str, center: int, bpd: float) -> Optional[int]:
    """
    Scan windows of size WINDOW around 'center' to find Transfer(from=0x0) on token.
    Tries center ± 0, 1, 2, ... windows.
    Returns the block number of the mint or None.
    """
    # Try up to ±1 full day (in WINDOW-sized steps)
    steps = int(bpd / WINDOW) + 1  # steps to cover 1 full day in each direction
    offsets = [0]
    for i in range(1, steps + 1):
        offsets.append(i * WINDOW)
        offsets.append(-i * WINDOW)

    for offset in offsets:
        fb = center + offset - WINDOW // 2
        tb = center + offset + WINDOW // 2
        try:
            logs = get_logs(fb, tb, token, [TOPIC_TRANSFER, ZERO_TOPIC])
            if logs:
                return int(logs[0]["blockNumber"], 16)
        except Exception as e:
            if "413" not in str(e):
                log.warning(f"  mint scan error at {fb}: {e}")
        time.sleep(0.02)
    return None


def find_creator(token: str, mint_block: int) -> Optional[str]:
    """
    Scan PROXY_MANAGER for TokenCreate events near the mint block.
    Decode data (current ABI) or topics (legacy ABI) to extract creator.
    """
    fb = mint_block - PROXY_HALF
    tb = mint_block + PROXY_HALF

    # Current ABI
    try:
        logs = get_logs(fb, tb, PROXY_MANAGER, [TOPIC_TOKEN_CREATE])
        for l in logs:
            raw = l.get("data", "")[2:]
            if len(raw) >= 128:
                creator   = "0x" + raw[24:64]
                token_in  = "0x" + raw[88:128]
                if token_in.lower() == token.lower():
                    return creator.lower()
    except Exception as e:
        log.warning(f"  v2 creator scan error at {mint_block}: {e}")

    # Legacy ABI (creator=topic1, token=topic2 — both indexed)
    tok_topic = "0x" + "0"*24 + token[2:].lower()
    try:
        logs = get_logs(fb, tb, PROXY_MANAGER, [TOPIC_TOKEN_CREATE_LEGACY, None, tok_topic])
        for l in logs:
            topics = l.get("topics", [])
            if len(topics) >= 3:
                return "0x" + topics[1][-40:]
    except Exception as e:
        log.warning(f"  legacy creator scan error at {mint_block}: {e}")

    # Expand search if not found in ±PROXY_HALF
    for expand in [50, 200]:
        try:
            logs = get_logs(mint_block - expand, mint_block + expand, PROXY_MANAGER, [TOPIC_TOKEN_CREATE])
            for l in logs:
                raw = l.get("data", "")[2:]
                if len(raw) >= 128:
                    creator  = "0x" + raw[24:64]
                    token_in = "0x" + raw[88:128]
                    if token_in.lower() == token.lower():
                        return creator.lower()
        except:
            pass

    return None


def load_jsonl_creators() -> dict[str, str]:
    """Load creator info from all cached JSONL datasets."""
    creators: dict[str, str] = {}
    paths = [
        ROOT / "bsc-analyzer/backtest_results/kol_dataset_enriched.jsonl",
        ROOT / "bsc-analyzer/backtest_results/kol_dataset_90d_enriched.jsonl",
        ROOT / "bsc-analyzer/backtest_results/Gold/kol_backtest_90d.jsonl",
        ROOT / "bsc-analyzer/backtest_results/Gold/kol_backtest_merged.jsonl",
        ROOT / "bsc-analyzer/backtest_results/Gold/kol_backtest_60d.jsonl",
        ROOT / "bsc-analyzer/backtest_results/Gold/kol_backtest_45d_20260328.jsonl",
        ROOT / "bsc-analyzer/backtest_results/kol_dataset_live.jsonl",
        ROOT / "bsc-analyzer/backtest_results/Gold/kol_dataset_live.jsonl",
    ]
    for p in paths:
        if not p.exists():
            continue
        try:
            with open(p) as f:
                for line in f:
                    line = line.strip()
                    if not line: continue
                    try:
                        d = json.loads(line)
                    except: continue
                    ta = d.get("token_address","").lower()
                    cr = (d.get("creator") or "").lower()
                    if ta and cr and ta not in creators:
                        creators[ta] = cr
        except Exception as e:
            log.warning(f"Error reading {p}: {e}")
    log.info(f"JSONL creators: {len(creators)}")
    return creators


def main():
    # Load D tokens
    rows = []
    with open(ROOT / "kol-dataset/data/analysis/sniper_D.csv") as f:
        for r in csv.DictReader(f):
            rows.append({"token": r["token"].lower(), "date": r["date"]})
    log.info(f"D tokens: {len(rows)}")

    # Load existing cache
    cache: dict[str, str] = {}
    if OUTPUT.exists():
        with open(OUTPUT) as f:
            cache = json.load(f)

    # Load from JSONL
    jsonl = load_jsonl_creators()
    for tok, cr in jsonl.items():
        if tok not in cache:
            cache[tok] = cr

    # Determine missing
    missing_rows = [r for r in rows if not cache.get(r["token"])]
    log.info(f"Missing creators: {len(missing_rows)}")
    if not missing_rows:
        log.info("All done!")
        _save(cache)
        return

    # Calibrate
    cur_block = int(rpc("eth_blockNumber", [])["result"], 16)
    date_map, bpd = calibrate(cur_block)
    log.info(f"Using {bpd:.0f} blocks/day")
    log.info(f"Feb 16 block estimate: {date_map.get(date(2026,2,16),0):,}")

    # Process missing tokens
    found_total = 0
    for i, row in enumerate(missing_rows):
        tok = row["token"]
        d   = date.fromisoformat(row["date"])
        center = date_map.get(d, cur_block - int((date(2026,4,8)-d).days * bpd))

        mint_blk = find_mint_block(tok, center, bpd)
        if mint_blk is None:
            if i % 50 == 0:
                log.info(f"[{i}/{len(missing_rows)}] {tok[:10]}... no mint found near {center:,}")
            continue

        creator = find_creator(tok, mint_blk)
        if creator:
            cache[tok] = creator
            found_total += 1
            if found_total % 10 == 0:
                _save(cache)
                log.info(f"[{i}/{len(missing_rows)}] found {found_total} creators so far (latest: {creator[:12]}...)")
        time.sleep(0.05)

    log.info(f"Done. Found {found_total} new creators. Total: {len([v for v in cache.values() if v])}")
    _save(cache)


def _save(data: dict):
    with open(OUTPUT, "w") as f:
        json.dump(data, f, indent=2)


if __name__ == "__main__":
    main()
