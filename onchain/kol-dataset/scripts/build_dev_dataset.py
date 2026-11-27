#!/usr/bin/env python3
"""
Build dev dataset: unique tokens from KOL trades → contract creator → aggregates + top 100 devs.

Primary: Etherscan API v2 (chainid=56) + getcontractcreation — same as 01_fetch_trades; V1 api.bscscan.com is deprecated.

Fallback (free tier / BSC not enabled on key): JSON-RPC + four.meme PROXY_MANAGER TokenCreate logs
(needs QUICK_NODE_BSC_RPC or QUICKNODE_RPC_URL).

Usage:
  python3 scripts/build_dev_dataset.py [--trades PATH] [--kols PATH] [--out-dir PATH] [--sleep 0.22]
      [--max-tokens N] [--no-kol-filter] [--source auto|bscscan|rpc] [--refresh-missing]
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path
from typing import Any, Optional

import requests

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
sys.path.insert(0, str(CONFIG))

START_BLOCK = 81_552_547
# Unified multichain API (BscScan keys work with chainid=56)
BSCSCAN_V2_API = "https://api.etherscan.io/v2/api"

# four.meme proxy (same as analysis/fetch_creators.py)
PROXY_MANAGER = "0x5c952063c7fc8610FFDB798152D69F0B9550762b"
TOPIC_TOKEN_CREATE = "0x396d5e902b675b032348d3d2e9517ee8f0c4a926603fbc075d3d282ff00cad20"
TOPIC_TOKEN_CREATE_LEGACY = "0x589f95642efe902cf4021543f39840e7f9cecd61430e908f946dda4ffef3a29f"
TOPIC_TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO_TOPIC = "0x" + "0" * 64

# Restrictive RPCs may cap eth_getLogs block span; chunk to stay under limits.
LOG_CHUNK_BLOCKS = 5


def _load_env() -> None:
    import env as _env  # type: ignore

    _env.load_env()


def _rpc_url() -> str:
    _load_env()
    import env as _env  # type: ignore

    return (_env.get("QUICK_NODE_BSC_RPC") or _env.get("QUICKNODE_RPC_URL", "")).strip()


def norm_addr(a: str) -> str:
    a = (a or "").strip().lower()
    if a.startswith("0x") and len(a) == 42:
        return a
    return a


def load_kol_set(path: Path) -> set[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out: set[str] = set()
    for row in data:
        addr = norm_addr(row.get("address", ""))
        if addr:
            out.add(addr)
    return out


def iter_trades(path: Path, kol_allow: Optional[set[str]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            ka = norm_addr(obj.get("kol_address", ""))
            if kol_allow is not None and ka not in kol_allow:
                continue
            ta = norm_addr(obj.get("token_address", ""))
            if not ta or len(ta) != 42:
                continue
            rows.append(obj)
    return rows


def load_cache(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_cache(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def etherscan_v2_get_contract_creation(
    contract: str,
    api_key: str,
    session: requests.Session,
) -> tuple[Optional[str], Optional[str], str, Optional[str]]:
    """
    Returns (creator, creation_tx_hash, source_tag, api_error_message).
    source_tag is 'bscscan_v2' or 'missing'.
    """
    params = {
        "chainid": "56",
        "module": "contract",
        "action": "getcontractcreation",
        "contractaddresses": contract,
        "apikey": api_key,
    }
    r = session.get(BSCSCAN_V2_API, params=params, timeout=60)
    if r.status_code == 429:
        raise RuntimeError("HTTP 429 rate limit")
    r.raise_for_status()
    data = r.json()
    status = str(data.get("status", ""))
    result = data.get("result")
    if status != "1" or not result:
        err_msg: Optional[str] = None
        if isinstance(result, str):
            err_msg = result
        return None, None, "missing", err_msg
    if isinstance(result, str):
        return None, None, "missing", result
    if isinstance(result, list) and result:
        row = result[0]
        cr = norm_addr(row.get("contractCreator", ""))
        tx = row.get("txHash") or row.get("txhash") or ""
        if isinstance(tx, str):
            tx = tx.strip()
        else:
            tx = ""
        if cr and len(cr) == 42:
            return cr, tx or None, "bscscan_v2", None
    return None, None, "missing", None


def _api_error_disables_chain(msg: str) -> bool:
    m = msg.lower()
    return (
        "free api access" in m
        or "not supported for this chain" in m
        or "deprecated" in m
        or "invalid api key" in m
    )


def rpc_post(
    session: requests.Session,
    rpc_url: str,
    method: str,
    params: list[Any],
    *,
    max_attempts: int = 8,
) -> Any:
    backoff = 0.35
    last_err: Optional[str] = None
    for _ in range(max_attempts):
        try:
            r = session.post(
                rpc_url,
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                timeout=90,
            )
            if r.status_code == 429:
                last_err = "HTTP 429"
                time.sleep(backoff)
                backoff = min(backoff * 1.8, 45.0)
                continue
            r.raise_for_status()
            j = r.json()
            if j.get("error"):
                err = j["error"]
                msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                if "rate" in msg.lower() or "limit" in msg.lower():
                    last_err = msg
                    time.sleep(backoff)
                    backoff = min(backoff * 1.8, 45.0)
                    continue
                raise RuntimeError(str(err))
            return j.get("result")
        except requests.RequestException as e:
            last_err = str(e)
            time.sleep(backoff)
            backoff = min(backoff * 1.8, 45.0)
    raise RuntimeError(last_err or "rpc_post: max_attempts exceeded")


def rpc_get_logs_chunked(
    session: requests.Session,
    rpc_url: str,
    from_block: int,
    to_block: int,
    address: str,
    topics: list[Any],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cur = from_block
    while cur <= to_block:
        chunk_end = min(cur + LOG_CHUNK_BLOCKS - 1, to_block)
        filt: dict[str, Any] = {
            "fromBlock": hex(cur),
            "toBlock": hex(chunk_end),
            "address": address,
            "topics": topics,
        }
        part = rpc_post(session, rpc_url, "eth_getLogs", [filt])
        if part:
            out.extend(part)
        cur = chunk_end + 1
        time.sleep(0.08)
    return out


def rpc_find_deploy_block(
    session: requests.Session,
    rpc_url: str,
    token: str,
    low: int,
    high: int,
) -> Optional[int]:
    """First block in [low, high] where token has non-empty code. Assumes code exists at high."""
    t = token.lower()

    def has_code(bn: int) -> bool:
        c = rpc_post(session, rpc_url, "eth_getCode", [t, hex(bn)])
        return isinstance(c, str) and c not in ("0x", "", "0X")

    if not has_code(high):
        return None
    lo, hi = low, high
    while lo < hi:
        mid = (lo + hi) // 2
        if has_code(mid):
            hi = mid
        else:
            lo = mid + 1
        time.sleep(0.08)
    return lo


def rpc_find_fourmeme_creator(
    session: requests.Session,
    rpc_url: str,
    token: str,
    deploy_block: int,
) -> tuple[Optional[str], Optional[str]]:
    """
    Decode TokenCreate on PROXY_MANAGER near deploy_block.
    Returns (creator, tx_hash).
    """
    tok = token.lower()
    tok_topic = "0x" + "0" * 24 + tok[2:]

    def scan_v2(fb: int, tb: int) -> tuple[Optional[str], Optional[str]]:
        for l in rpc_get_logs_chunked(
            session, rpc_url, fb, tb, PROXY_MANAGER, [TOPIC_TOKEN_CREATE]
        ):
            raw = (l.get("data") or "")[2:]
            if len(raw) >= 128:
                creator = norm_addr("0x" + raw[24:64])
                token_in = norm_addr("0x" + raw[88:128])
                if token_in == tok and creator and len(creator) == 42:
                    txh = (l.get("transactionHash") or "").lower()
                    return creator, txh or None
        return None, None

    def scan_legacy(fb: int, tb: int) -> tuple[Optional[str], Optional[str]]:
        for l in rpc_get_logs_chunked(
            session,
            rpc_url,
            fb,
            tb,
            PROXY_MANAGER,
            [TOPIC_TOKEN_CREATE_LEGACY, None, tok_topic],
        ):
            topics = l.get("topics") or []
            if len(topics) >= 3:
                cr = norm_addr("0x" + topics[1][-40:])
                if cr and len(cr) == 42:
                    txh = (l.get("transactionHash") or "").lower()
                    return cr, txh or None
        return None, None

    for half in (10, 50, 200):
        fb = max(0, deploy_block - half)
        tb = deploy_block + half
        c, txh = scan_v2(fb, tb)
        if c:
            return c, txh
        c, txh = scan_legacy(fb, tb)
        if c:
            return c, txh
    return None, None


def rpc_resolve_creator(
    session: requests.Session,
    rpc_url: str,
    token: str,
    first_trade_block: int,
    chain_head: int,
) -> tuple[Optional[str], Optional[str], str, Optional[str]]:
    """
    Returns (creator, tx_hash, source, error).
    """
    tok = token.lower()
    high = min(max(first_trade_block, START_BLOCK), chain_head)
    if high < START_BLOCK:
        return None, None, "missing", "no_block_bounds"
    code_at_high = rpc_post(session, rpc_url, "eth_getCode", [tok, hex(high)])
    if not isinstance(code_at_high, str) or code_at_high in ("0x", "", "0X"):
        return None, None, "missing", "no_contract_code_at_trade_block"

    db = rpc_find_deploy_block(session, rpc_url, token, START_BLOCK, high)
    if db is None:
        return None, None, "missing", "deploy_block_not_found"

    cr, txh = rpc_find_fourmeme_creator(session, rpc_url, token, db)
    if cr:
        return cr, txh or None, "fourmeme_rpc", None

    # Receipt scan: direct contract creation in deploy block
    try:
        block = rpc_post(session, rpc_url, "eth_getBlockByNumber", [hex(db), True])
        if not isinstance(block, dict):
            return None, None, "missing", "empty_block"
        txs = block.get("transactions") or []
        for tx in txs:
            to_val = tx.get("to")
            if to_val not in (None, ""):
                continue
            th = tx.get("hash")
            if not th:
                continue
            rcpt = rpc_post(session, rpc_url, "eth_getTransactionReceipt", [th])
            ca = norm_addr(rcpt.get("contractAddress") or "")
            if ca == tok:
                f = norm_addr(tx.get("from") or "")
                if f and len(f) == 42:
                    return f, th.lower() if isinstance(th, str) else None, "rpc_receipt", None
            time.sleep(0.08)
    except Exception as e:
        return None, None, "missing", str(e)

    return None, None, "missing", "proxy_and_receipt_miss"


def fetch_creators(
    tokens: list[str],
    cache: dict[str, Any],
    cache_path: Path,
    api_key: str,
    sleep_s: float,
    max_tokens: Optional[int],
    source: str,
    rpc_url: str,
    token_min_block: dict[str, int],
) -> dict[str, dict[str, Any]]:
    """
    token -> { creator_address, creation_tx_hash, source, fetched_at }
    """
    api_session = requests.Session()
    api_session.headers.update({"Accept": "application/json"})
    rpc_session = requests.Session()

    chain_head = 90_630_000
    if rpc_url:
        try:
            chain_head = int(rpc_post(rpc_session, rpc_url, "eth_blockNumber", []), 16)
        except Exception as e:
            print(f"WARN: eth_blockNumber failed ({e}); using fallback head {chain_head}", flush=True)

    to_fetch = tokens[: max_tokens if max_tokens is not None else len(tokens)]
    now = int(time.time())
    out: dict[str, dict[str, Any]] = {}
    api_skip = source == "rpc" or not api_key
    api_global_off = False
    warned_api_off = False

    def cache_hit_usable(cached: Any) -> bool:
        if not isinstance(cached, dict):
            return False
        cr = norm_addr(cached.get("creator_address") or "")
        return cr.startswith("0x") and len(cr) == 42

    for i, token in enumerate(to_fetch):
        cached = cache.get(token)
        if cache_hit_usable(cached):
            assert isinstance(cached, dict)
            out[token] = {
                "creator_address": norm_addr(cached["creator_address"]),
                "creation_tx_hash": cached.get("creation_tx_hash") or "",
                "source": cached.get("source", "bscscan_v2"),
                "fetched_at": cached.get("fetched_at", now),
            }
            continue

        creator: Optional[str] = None
        txh: Optional[str] = None
        src = "bscscan_v2"
        err_note: Optional[str] = None

        # --- Etherscan v2 ---
        if not api_skip and not api_global_off:
            backoff = sleep_s
            for attempt in range(6):
                try:
                    time.sleep(sleep_s)
                    c, th, _, em = etherscan_v2_get_contract_creation(
                        token, api_key, api_session
                    )
                    err_note = em
                    if em and _api_error_disables_chain(em):
                        api_global_off = True
                        if not warned_api_off:
                            print(
                                f"NOTE: Etherscan v2 not usable ({(em or '')[:200]}). "
                                "Using RPC fallback if QUICK_NODE_BSC_RPC / QUICKNODE_RPC_URL is set.",
                                flush=True,
                            )
                            warned_api_off = True
                        break
                    if c and c.startswith("0x") and len(c) == 42:
                        creator, txh, src = c, th or "", "bscscan_v2"
                        err_note = None
                        break
                    break
                except Exception as e:
                    msg = str(e).lower()
                    if "429" in msg or "rate" in msg or "max rate" in msg:
                        time.sleep(backoff)
                        backoff = min(backoff * 2, 60.0)
                        continue
                    err_note = str(e)
                    break

        # --- RPC fallback (four.meme PROXY_MANAGER + deploy block) ---
        need_rpc = creator is None or not (creator.startswith("0x") and len(creator) == 42)
        if (source in ("auto", "rpc")) and rpc_url and need_rpc:
            fb = token_min_block.get(token) or chain_head
            cr_r, tx_r, src_r, err_r = rpc_resolve_creator(
                rpc_session, rpc_url, token, fb, chain_head
            )
            if cr_r and cr_r.startswith("0x") and len(cr_r) == 42:
                creator, txh, src = cr_r, tx_r or "", src_r
                err_note = None
            elif err_r:
                err_note = err_r

        entry: dict[str, Any] = {
            "creator_address": (creator or ""),
            "creation_tx_hash": (txh or "") if isinstance(txh, str) else "",
            "fetched_at": now,
        }
        if creator and creator.startswith("0x") and len(creator) == 42:
            entry["source"] = src
        else:
            entry["source"] = "missing"
            if err_note:
                entry["error"] = err_note

        cache[token] = entry
        out[token] = entry
        save_cache(cache_path, cache)

        if (i + 1) % 25 == 0:
            print(f"  resolved {i + 1}/{len(to_fetch)} tokens", flush=True)

    # Tokens beyond max_tokens or never fetched: use cache or mark missing
    for t in tokens:
        if t in out:
            continue
        c = cache.get(t)
        if isinstance(c, dict):
            out[t] = {
                "creator_address": norm_addr(c.get("creator_address", ""))
                if c.get("creator_address")
                else "",
                "creation_tx_hash": (c.get("creation_tx_hash") or ""),
                "source": c.get("source", "missing"),
                "fetched_at": c.get("fetched_at", now),
            }
        else:
            out[t] = {
                "creator_address": "",
                "creation_tx_hash": "",
                "source": "missing",
                "fetched_at": now,
            }

    return out


def token_first_trade_block(rows: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        t = norm_addr(r.get("token_address") or "")
        if len(t) != 42:
            continue
        try:
            bn = int(r.get("block_number") or 0)
        except (TypeError, ValueError):
            bn = 0
        if bn <= 0:
            continue
        prev = out.get(t)
        if prev is None or bn < prev:
            out[t] = bn
    return out


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Build KOL dev dataset: Etherscan v2 getcontractcreation + optional RPC fallback"
    )
    ap.add_argument("--trades", type=Path, default=ROOT / "data" / "raw" / "kol_trades.jsonl")
    ap.add_argument("--kols", type=Path, default=ROOT / "config" / "kols.json")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "data" / "dev_dataset")
    ap.add_argument("--sleep", type=float, default=0.22, help="Seconds between Etherscan v2 calls")
    ap.add_argument("--max-tokens", type=int, default=None, help="Only fetch first N unique tokens")
    ap.add_argument("--no-kol-filter", action="store_true", help="Do not filter by kols.json")
    ap.add_argument(
        "--source",
        choices=("auto", "bscscan", "rpc"),
        default="auto",
        help="auto: v2 API then RPC fallback; bscscan: API only; rpc: skip API",
    )
    ap.add_argument(
        "--refresh-missing",
        action="store_true",
        help="Drop cache entries without a resolved creator before fetching (clean stale V1/missing rows)",
    )
    args = ap.parse_args()

    _load_env()
    import env as _env  # type: ignore

    api_key = (_env.get("BSCSCAN_API_KEY") or _env.get("ETHERSCAN_API_KEY", "")).strip()
    rpc_url = _rpc_url()

    if args.source == "bscscan" and not api_key:
        print(
            "ERROR: --source bscscan requires BSCSCAN_API_KEY or ETHERSCAN_API_KEY in .env",
            file=sys.stderr,
        )
        sys.exit(1)
    if args.source == "rpc" and not rpc_url:
        print(
            "ERROR: --source rpc requires QUICK_NODE_BSC_RPC or QUICKNODE_RPC_URL in .env",
            file=sys.stderr,
        )
        sys.exit(1)
    if args.source == "auto" and not api_key and not rpc_url:
        print(
            "ERROR: Set BSCSCAN_API_KEY or ETHERSCAN_API_KEY, and/or QuickNode RPC URL in .env",
            file=sys.stderr,
        )
        sys.exit(1)

    kol_allow = None if args.no_kol_filter else load_kol_set(args.kols)
    if kol_allow is not None:
        print(f"KOL filter: {len(kol_allow)} addresses from {args.kols}")

    rows = iter_trades(args.trades, kol_allow)
    print(f"Trade rows (after filter): {len(rows)}")

    tokens_sorted = sorted({norm_addr(r["token_address"]) for r in rows if len(norm_addr(r.get("token_address") or "")) == 42})
    print(f"Unique tokens: {len(tokens_sorted)}")

    min_block = token_first_trade_block(rows)
    print(f"Tokens with block_number hint: {len(min_block)}")

    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_path = out_dir / "cache" / "bscscan_contract_creation.json"

    (out_dir / "tokens_unique.json").write_text(
        json.dumps(tokens_sorted, indent=2), encoding="utf-8"
    )

    cache = load_cache(cache_path)
    if args.refresh_missing:
        cache = {
            k: v
            for k, v in cache.items()
            if isinstance(v, dict)
            and norm_addr(v.get("creator_address") or "").startswith("0x")
            and len(norm_addr(v.get("creator_address") or "")) == 42
        }
        save_cache(cache_path, cache)
        print("Pruned cache entries without a resolved creator (--refresh-missing).")

    v2_on = bool(api_key) and args.source != "rpc"
    print(
        f"Fetching creators (source={args.source}, v2={'on' if v2_on else 'off'}, "
        f"rpc={'on' if rpc_url else 'off'})..."
    )
    token_meta = fetch_creators(
        tokens_sorted,
        cache,
        cache_path,
        api_key,
        args.sleep,
        args.max_tokens,
        args.source,
        rpc_url,
        min_block,
    )

    jsonl_path = out_dir / "tokens_with_creator.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as jf:
        for t in tokens_sorted:
            m = token_meta.get(t, {})
            rec = {
                "token_address": t,
                "creator_address": m.get("creator_address", ""),
                "creation_tx_hash": m.get("creation_tx_hash", ""),
                "source": m.get("source", "missing"),
            }
            jf.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # Aggregate by creator (only rows with known creator)
    per_creator: dict[str, dict[str, Any]] = {}
    for r in rows:
        t = norm_addr(r["token_address"])
        m = token_meta.get(t, {})
        cr = m.get("creator_address", "")
        if not cr or len(cr) != 42:
            continue
        if cr not in per_creator:
            per_creator[cr] = {
                "tokens": set(),
                "kols": set(),
                "txs": set(),
                "buy_events": 0,
            }
        b = per_creator[cr]
        b["tokens"].add(t)
        b["kols"].add(norm_addr(r.get("kol_address", "")))
        th = r.get("tx_hash", "")
        if isinstance(th, str) and th:
            b["txs"].add(th.strip().lower())
        b["buy_events"] += 1

    agg_rows: list[dict[str, Any]] = []
    for creator, b in per_creator.items():
        agg_rows.append(
            {
                "creator": creator,
                "unique_tokens": len(b["tokens"]),
                "unique_kols": len(b["kols"]),
                "buy_events": b["buy_events"],
                "unique_tx": len(b["txs"]),
            }
        )
    agg_rows.sort(key=lambda x: (-x["buy_events"], -x["unique_kols"], x["creator"]))

    agg_path = out_dir / "dev_aggregates.csv"
    top_path = out_dir / "top100_devs.csv"
    fieldnames = ["creator", "unique_tokens", "unique_kols", "buy_events", "unique_tx"]
    with agg_path.open("w", newline="", encoding="utf-8") as cf:
        w = csv.DictWriter(cf, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(agg_rows)
    with top_path.open("w", newline="", encoding="utf-8") as cf:
        w = csv.DictWriter(cf, fieldnames=fieldnames)
        w.writeheader()
        for row in agg_rows[:100]:
            w.writerow(row)

    print(f"Wrote {jsonl_path}")
    print(f"Wrote {agg_path} ({len(agg_rows)} creators)")
    print(f"Wrote {top_path}")


if __name__ == "__main__":
    main()
