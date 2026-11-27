"""
identify_tokens.py — for each token address from kol_token_flow.csv,
fetch name/symbol/decimals via eth_call. Helps see if these are real memes
vs stablecoins / wrapped assets / scam contracts.
"""
import argparse, csv, json, os, sys, time, urllib.request
from itertools import count
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

RPCS = ["https://eth.drpc.org", "https://ethereum-rpc.publicnode.com"]
_id = count(1)

# ABI selectors
SEL_NAME     = "0x06fdde03"  # name()
SEL_SYMBOL   = "0x95d89b41"  # symbol()
SEL_DECIMALS = "0x313ce567"  # decimals()
SEL_TOTSUP   = "0x18160ddd"  # totalSupply()


def rpc(url, method, params, timeout=15):
    body = json.dumps({"jsonrpc":"2.0","id":next(_id),"method":method,"params":params}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type":"application/json","User-Agent":"lumina-research/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def call_string(url, addr, sel):
    """Call view function returning string."""
    res = rpc(url, "eth_call", [{"to": addr, "data": sel}, "latest"])
    if "error" in res or not res.get("result") or res["result"] == "0x":
        return ""
    h = res["result"][2:]
    if not h: return ""
    try:
        # ABI string: offset(32) + length(32) + data
        if len(h) >= 128:
            length = int(h[64:128], 16)
            raw = bytes.fromhex(h[128:128 + length*2])
            return raw.decode("utf-8", errors="replace").rstrip("\x00")
        # Sometimes returns bytes32 (fixed)
        return bytes.fromhex(h[:64]).decode("utf-8", errors="replace").rstrip("\x00")
    except Exception:
        return ""


def call_uint(url, addr, sel):
    res = rpc(url, "eth_call", [{"to": addr, "data": sel}, "latest"])
    if "error" in res or not res.get("result") or res["result"] == "0x":
        return None
    try:
        return int(res["result"], 16)
    except Exception:
        return None


def identify(addr: str):
    for url in RPCS:
        try:
            name   = call_string(url, addr, SEL_NAME)
            symbol = call_string(url, addr, SEL_SYMBOL)
            dec    = call_uint(url, addr, SEL_DECIMALS)
            sup    = call_uint(url, addr, SEL_TOTSUP)
            return name, symbol, dec, sup
        except Exception:
            continue
    return "", "", None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in",  dest="inp", default="data/kol_token_flow.csv")
    ap.add_argument("--out", default="data/kol_tokens_identified.csv")
    ap.add_argument("--min-swaps", type=int, default=3)
    args = ap.parse_args()

    inp = ROOT / args.inp
    out = ROOT / args.out
    if not inp.exists():
        print(f"ERROR: {inp} not found. Run scan_kol_token_flow.py first.")
        sys.exit(1)

    # Read summary, get unique tokens with min swaps
    tokens = {}
    with open(inp) as f:
        rd = csv.DictReader(f)
        for row in rd:
            tok = row["token"]
            swaps = int(row["total_swaps"])
            if swaps < args.min_swaps: continue
            if tok in tokens:
                tokens[tok]["swaps"] += swaps
                tokens[tok]["kols"].add(row["kol"])
            else:
                tokens[tok] = {"swaps": swaps, "kols": {row["kol"]}}

    print(f"Identifying {len(tokens)} tokens (min {args.min_swaps} swaps)...")

    out_rows = ["token,name,symbol,decimals,total_supply,swaps,kol_count,kols"]
    t0 = time.time()
    for i, (tok, meta) in enumerate(sorted(tokens.items(), key=lambda x: -x[1]["swaps"])):
        name, symbol, dec, sup = identify(tok)
        # Sanitize for CSV
        name_s = (name or "").replace(",", " ").replace('"', "'").strip()
        sym_s  = (symbol or "").replace(",", " ").replace('"', "'").strip()
        kols   = ",".join(sorted(meta["kols"]))
        out_rows.append(f'{tok},"{name_s}","{sym_s}",{dec or ""},{sup or ""},{meta["swaps"]},{len(meta["kols"])},"{kols}"')
        if (i+1) % 25 == 0:
            print(f"  {i+1}/{len(tokens)} ({(i+1)/(time.time()-t0):.1f}/s)", flush=True)
        time.sleep(0.05)  # gentle on public RPC

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(out_rows) + "\n")
    print(f"\nWrote {out}")
    print()
    # Preview top 20
    print("=== Top 20 by swap count ===")
    for line in out_rows[1:21]:
        print(f"  {line}")


if __name__ == "__main__":
    main()
