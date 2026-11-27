"""
scan_token_launch.py — for each KOL-touched meme token, find the earliest
Transfer event block. This proxies "token launch" since liquidity is added
at deployment. Then computes time-from-launch-to-first-KOL-buy per KOL.
"""
import argparse, csv, json, os, sys, time, urllib.request
import concurrent.futures
from collections import defaultdict
from itertools import count
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
RPCS = ["https://eth.drpc.org", "https://ethereum-rpc.publicnode.com"]
_id = count(1)


def rpc(url, method, params, timeout=30):
    body = json.dumps({"jsonrpc":"2.0","id":next(_id),"method":method,"params":params}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type":"application/json","User-Agent":"lumina-research/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def find_earliest_transfer(token: str, max_search_blocks: int = 90 * 7200):
    """Binary-search-ish: find earliest Transfer log for token contract."""
    cur = int(rpc(RPCS[0], "eth_blockNumber", [])["result"], 16)
    fb_min = cur - max_search_blocks
    # Walk backward in 1000-block chunks until we find a chunk WITH activity
    # then walk smaller chunks within
    earliest = None
    for url in RPCS:
        try:
            # Step 1: large coarse search to find approximate window
            tb = cur
            chunk = 50000
            while tb > fb_min:
                fb = max(fb_min, tb - chunk)
                res = rpc(url, "eth_getLogs", [{
                    "address": token,
                    "fromBlock": hex(fb), "toBlock": hex(tb),
                    "topics": [TRANSFER_TOPIC],
                }], timeout=20)
                if "error" in res:
                    chunk = chunk // 2
                    if chunk < 100: break
                    continue
                logs = res.get("result", [])
                if logs:
                    blocks = [int(lg["blockNumber"], 16) for lg in logs]
                    if earliest is None or min(blocks) < earliest:
                        earliest = min(blocks)
                    if min(blocks) > fb:
                        # Earliest is inside this chunk; stop
                        return earliest
                    # Else keep walking back
                tb = fb - 1
            return earliest
        except Exception:
            continue
    return earliest


def main():
    inp = ROOT / "data" / "kol_token_timeline.csv"
    out = ROOT / "data" / "kol_token_launch.csv"
    rows = list(csv.DictReader(open(inp)))
    multi = [r for r in rows if int(r["n_kols"]) >= 2]
    print(f"Looking up launch for {len(multi)} multi-KOL tokens...")

    out_lines = ["token,symbol,name,n_kols,kols,swaps,launch_block,first_kol_buys,blocks_to_first_kol,secs_to_first_kol"]
    t0 = time.time()

    def process(r):
        tok = r["token"]
        launch = find_earliest_transfer(tok)
        return r, launch

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for i, fut in enumerate(pool.map(process, multi)):
            r, launch = fut
            kol_buys_str = r["first_kol_buys"].strip('"')
            first_kol_blk = None
            if kol_buys_str:
                blocks = []
                for pair in kol_buys_str.split(";"):
                    if ":" in pair:
                        kol_, blk_ = pair.split(":", 1)
                        try: blocks.append(int(blk_))
                        except: pass
                if blocks:
                    first_kol_blk = min(blocks)
            delta_b = (first_kol_blk - launch) if (launch and first_kol_blk) else None
            delta_s = delta_b * 12 if delta_b is not None else None
            out_lines.append(
                f'{r["token"]},"{r["symbol"]}","{r["name"]}",{r["n_kols"]},'
                f'"{r["kols"]}",{r["swaps"]},{launch or ""},'
                f'"{kol_buys_str}",{delta_b if delta_b is not None else ""},'
                f'{delta_s if delta_s is not None else ""}'
            )
            if (i+1) % 5 == 0:
                el = time.time() - t0
                print(f"  {i+1}/{len(multi)} ({(i+1)/el:.1f}/s)", flush=True)

    out.write_text("\n".join(out_lines) + "\n")
    print(f"\nWrote {out}")
    print()
    print("=== ≥3 KOL tokens: time from launch to first KOL buy ===")
    print(f"{'symbol':>14}  {'kols':<14}  {'launch':>10}  {'1st_KOL':>10}  {'Δblocks':>8}  {'Δseconds':>10}")
    for line in out_lines[1:]:
        # Parse properly using csv
        import io
        rdr = csv.reader(io.StringIO(line))
        f = next(rdr)
        if int(f[3]) < 3: continue
        sym = f[1]
        kols = f[4]
        launch = f[6]
        delta_b = f[8]
        delta_s = f[9]
        kol_buys = f[7]
        first_kol = kol_buys.split(";")[0] if kol_buys else "?"
        print(f"{sym[:14]:>14}  {kols[:14]:<14}  {launch:>10}  {first_kol[:10]:>10}  {delta_b:>8}  {delta_s:>10}")


if __name__ == "__main__":
    main()
