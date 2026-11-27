"""fetch_token_metadata.py — fetch name, symbol, decimals for tokens
via eth_call. Useful for analyst-readable analysis.

Default: only fetches metadata for migrated tokens (the winners).
"""
import argparse, concurrent.futures, json, os, sys, time, urllib.request
from itertools import count
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db import get_client

# ERC20 selectors (keccak256 of name(), symbol(), decimals())
SEL_NAME     = "0x06fdde03"
SEL_SYMBOL   = "0x95d89b41"
SEL_DECIMALS = "0x313ce567"


def load_env():
    env = {}
    with open("/home/kyi/LuminaV2/onchain/launchpad-snipe/.env") as f:
        for l in f:
            l = l.strip()
            if not l or l.startswith("#") or "=" not in l: continue
            k, v = l.split("=", 1); env[k] = v
    return env


_id = count(1)


def call(url, method, params, timeout=30):
    body = json.dumps({"jsonrpc":"2.0","id":next(_id),"method":method,"params":params}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def decode_string(hex_data: str) -> str:
    """ABI-decode a string return value (offset + length + content)."""
    if not hex_data or hex_data == "0x": return ""
    h = hex_data.removeprefix("0x")
    if len(h) < 128: return ""
    try:
        # First word: offset (usually 0x20). Second: length. Then content.
        length = int(h[64:128], 16)
        content = h[128:128 + length*2]
        return bytes.fromhex(content).decode("utf-8", errors="ignore").rstrip("\x00")
    except Exception:
        return ""


def fetch_token(url, addr):
    """Returns (name, symbol, decimals) — best-effort, missing fields return defaults."""
    name = symbol = ""
    decimals = 18
    for sel, key in [(SEL_NAME, "name"), (SEL_SYMBOL, "symbol"), (SEL_DECIMALS, "dec")]:
        try:
            res = call(url, "eth_call", [{"to": addr, "data": sel}, "latest"], timeout=10)
            r = res.get("result", "")
            if not r or r == "0x": continue
            if key == "dec":
                decimals = int(r, 16)
            elif key == "name":
                name = decode_string(r)
            else:
                symbol = decode_string(r)
        except Exception:
            pass
    return (name, symbol, decimals)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--migrated-only", action="store_true", default=True)
    ap.add_argument("--max-tokens", type=int, default=20000)
    ap.add_argument("--max-workers", type=int, default=8)
    args = ap.parse_args()

    env = load_env()
    urls = [env["QUICKNODE_BSC_RPC_URL"]]
    if env.get("QUICKNODE_BSC_RPC_URL_2"): urls.append(env["QUICKNODE_BSC_RPC_URL_2"])
    client = get_client()

    client.command("""
        CREATE TABLE IF NOT EXISTS lumina.token_metadata (
            token_addr String,
            name       String,
            symbol     String,
            decimals   UInt8,
            updated_at DateTime DEFAULT now()
        ) ENGINE = ReplacingMergeTree(updated_at) ORDER BY token_addr
    """)

    # Pick tokens to fetch
    if args.migrated_only:
        rows = client.query(f"""
            SELECT DISTINCT token_addr FROM lumina.token_pcs_pair
            ORDER BY created_block DESC LIMIT {args.max_tokens}
        """).result_rows
    else:
        rows = client.query(f"""
            SELECT token_addr FROM lumina.token_summary
            ORDER BY n_unique_buyers DESC LIMIT {args.max_tokens}
        """).result_rows
    tokens = [r[0] for r in rows]
    print(f"Fetching metadata for {len(tokens):,} tokens (max_workers={args.max_workers})")

    n_url = 0; buf = []
    n_done = 0
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as pool:
        futs = {}
        for tok in tokens:
            url = urls[n_url % len(urls)]; n_url += 1
            futs[pool.submit(fetch_token, url, tok)] = tok
        for fut in concurrent.futures.as_completed(futs):
            tok = futs[fut]
            try:
                name, sym, dec = fut.result()
            except Exception:
                name, sym, dec = "", "", 18
            buf.append((tok, name, sym, dec))
            n_done += 1
            if len(buf) >= 1000:
                client.insert("token_metadata", buf,
                              column_names=["token_addr","name","symbol","decimals"])
                buf = []
            if n_done % 500 == 0:
                el = time.time() - t0; rate = n_done / el
                eta = (len(tokens) - n_done) / max(rate, 0.01)
                print(f"  done={n_done}/{len(tokens)}  rate={rate:.0f}/s  eta={eta/60:.1f}min")
    if buf:
        client.insert("token_metadata", buf, column_names=["token_addr","name","symbol","decimals"])
    el = time.time() - t0
    print(f"\n=== complete: {el/60:.1f}min, {n_done} tokens ===")


if __name__ == "__main__":
    main()
