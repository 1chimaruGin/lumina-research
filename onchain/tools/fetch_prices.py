#!/usr/bin/env python3
"""
fetch_prices.py — Batch-compute correct mcap metrics for CSV of tokens.

Uses mcap_lib.compute_mcaps (matches GMGN within 1-3%). Replaces fetch_prices_moralis.py
which used the wrong formula.

Usage:
  python3 tools/fetch_prices.py --mode kol  --input kol_token_events.csv --output kol_prices.csv
  python3 tools/fetch_prices.py --mode dump --input no_kol_tokens.csv    --output dump_prices.csv
  python3 tools/fetch_prices.py --workers 16 --scan-blocks 500 ...
"""
import argparse
import csv
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcap_lib import RPC, compute_mcaps, TIME_WINDOWS_SEC

FOUR_MEME_FEE  = 0.01
NET_MULTIPLIER = (1 - FOUR_MEME_FEE) ** 2   # 0.9801


def load_env(path=".env"):
    env = {}
    for candidate in ["/home/kyi/LuminaV2/onchain/launchpad-snipe/.env",
                      path, ".env", "../.env", "launchpad-snipe/.env",
                      "../launchpad-snipe/.env"]:
        try:
            with open(candidate) as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
            return env
        except FileNotFoundError:
            continue
    return env


def to_int(v, default=0):
    if v is None or v == "":
        return default
    try:
        return int(v)
    except ValueError:
        try:
            return int(float(v))
        except ValueError:
            return default


def fmt(v, digits=6):
    if v is None:
        return ""
    return f"{v:.{digits}f}"


def process_row_kol(rpc: RPC, row: dict, scan_blocks: int,
                    bnb_price_current: float) -> dict:
    token = row["token_address"].lower()
    create_block = to_int(row.get("create_block"))
    kol_block    = to_int(row.get("kol_buy_block")) or None

    out = dict(row)
    for k in _kol_extra_cols():
        out[k] = ""

    if not create_block:
        out["error"] = "no_create_block"
        return out

    r = compute_mcaps(rpc, token, create_block, scan_blocks=scan_blocks,
                      kol_buy_block=kol_block, bnb_price_current=bnb_price_current)

    out["quote_is_bnb"]        = r["quote_is_bnb"] if r["quote_is_bnb"] is not None else ""
    out["bnb_price_at_create"] = fmt(r["bnb_price_at_create"], 2)
    out["bnb_price_current"]   = fmt(r["bnb_price_current"], 2)
    out["dev_buy_avg_usd"]     = fmt(r["dev_buy_avg_usd"], 2)
    out["dev_buy_avg_bnb"]     = fmt(r["dev_buy_avg_bnb"], 4)
    out["after_dev_buy_usd"]   = fmt(r["after_dev_buy_usd"], 2)
    out["after_dev_buy_bnb"]   = fmt(r["after_dev_buy_bnb"], 4)
    out["entry_mcap_usd"]      = fmt(r["entry_usd"], 2)
    out["entry_mcap_bnb"]      = fmt(r["entry_bnb"], 4)
    out["kol_mcap_usd"]        = fmt(r["kol_mcap_usd"], 2)
    out["kol_mcap_bnb"]        = fmt(r["kol_mcap_bnb"], 4)
    out["peak_mcap_usd"]       = fmt(r["peak_usd"], 2)
    out["peak_mcap_bnb"]       = fmt(r["peak_bnb"], 4)
    out["low_mcap_usd"]        = fmt(r["low_usd"], 2)
    out["low_mcap_bnb"]        = fmt(r["low_bnb"], 4)
    out["migration_usd"]       = fmt(r["migration_usd"], 2)
    out["migration_bnb"]       = fmt(r["migration_bnb"], 4)
    out["migrated"]            = r["migrated"]
    out["events_scanned"]      = r["events_scanned"]
    out["error"]               = r["error"]

    # mcap at each time window
    for t in TIME_WINDOWS_SEC:
        out[f"mcap_t{t}s_usd"] = fmt(r["mcap_at"].get(t), 2)
    # unique non-dev buyer count at each time window
    for t in TIME_WINDOWS_SEC:
        b = r.get("buyers_at", {}).get(t)
        out[f"uniq_buyers_t{t}s"] = b if b is not None else ""

    # multiples (entry = our estimate)
    if r["entry_usd"] and r["entry_usd"] > 0:
        if r["kol_mcap_usd"] is not None:
            out["kol_mult"]  = f"{r['kol_mcap_usd']  / r['entry_usd']:.4f}"
        if r["peak_usd"] is not None:
            pm = r["peak_usd"] / r["entry_usd"]
            pm_capped = min(pm, 50.0)
            out["peak_mult"]     = f"{pm:.4f}"
            out["net_peak_mult"] = f"{pm_capped * NET_MULTIPLIER:.4f}"
    return out


def _kol_extra_cols():
    cols = [
        "quote_is_bnb", "bnb_price_at_create", "bnb_price_current",
        "dev_buy_avg_usd", "dev_buy_avg_bnb",
        "after_dev_buy_usd", "after_dev_buy_bnb",
        "entry_mcap_usd", "entry_mcap_bnb",
        "kol_mcap_usd", "kol_mcap_bnb",
        "peak_mcap_usd", "peak_mcap_bnb",
        "low_mcap_usd", "low_mcap_bnb",
        "migration_usd", "migration_bnb",
        "migrated", "kol_mult", "peak_mult", "net_peak_mult",
    ]
    for t in TIME_WINDOWS_SEC:
        cols.append(f"mcap_t{t}s_usd")
    for t in TIME_WINDOWS_SEC:
        cols.append(f"uniq_buyers_t{t}s")
    cols += ["events_scanned", "error"]
    return cols


def process_row_dump(rpc: RPC, row: dict, scan_blocks: int,
                     bnb_price_current: float) -> dict:
    token = row["token_address"].lower()
    create_block = to_int(row.get("create_block"))

    out = dict(row)
    for k in _dump_extra_cols():
        out[k] = ""

    if row.get("had_any_trade_120s", "0") != "1":
        out["min_drop_pct"]   = "100.0"
        out["final_drop_pct"] = "100.0"
        out["events_scanned"] = 0
        out["error"]          = "no_trades_at_all"
        return out

    if not create_block:
        out["error"] = "no_create_block"
        return out

    r = compute_mcaps(rpc, token, create_block, scan_blocks=scan_blocks,
                      bnb_price_current=bnb_price_current)

    out["quote_is_bnb"]        = r["quote_is_bnb"] if r["quote_is_bnb"] is not None else ""
    out["bnb_price_at_create"] = fmt(r["bnb_price_at_create"], 2)
    out["bnb_price_current"]   = fmt(r["bnb_price_current"], 2)
    out["dev_buy_avg_usd"]     = fmt(r["dev_buy_avg_usd"], 2)
    out["dev_buy_avg_bnb"]     = fmt(r["dev_buy_avg_bnb"], 4)
    out["entry_mcap_usd"]      = fmt(r["entry_usd"], 2)
    out["entry_mcap_bnb"]      = fmt(r["entry_bnb"], 4)
    out["peak_mcap_usd"]       = fmt(r["peak_usd"], 2)
    out["peak_mcap_bnb"]       = fmt(r["peak_bnb"], 4)
    out["low_mcap_usd"]        = fmt(r["low_usd"], 2)
    out["low_mcap_bnb"]        = fmt(r["low_bnb"], 4)
    out["final_mcap_usd"]      = fmt(r["final_usd"], 2)
    out["final_mcap_bnb"]      = fmt(r["final_bnb"], 4)
    out["migration_usd"]       = fmt(r["migration_usd"], 2)
    out["migration_bnb"]       = fmt(r["migration_bnb"], 4)
    out["migrated"]            = r["migrated"]
    out["events_scanned"]      = r["events_scanned"]
    out["error"]               = r["error"]

    # mcap at each time window
    for t in TIME_WINDOWS_SEC:
        out[f"mcap_t{t}s_usd"] = fmt(r["mcap_at"].get(t), 2)
    # unique non-dev buyer count at each time window
    for t in TIME_WINDOWS_SEC:
        b = r.get("buyers_at", {}).get(t)
        out[f"uniq_buyers_t{t}s"] = b if b is not None else ""

    # drops from entry (our estimate)
    if r["entry_usd"] and r["entry_usd"] > 0:
        e = r["entry_usd"]
        if r["low_usd"] is not None:
            out["min_drop_pct"]   = f"{(e - r['low_usd']) / e * 100:.2f}"
        if r["final_usd"] is not None:
            fd = (e - r["final_usd"]) / e * 100
            out["final_drop_pct"] = f"{fd:.2f}"
            out["net_final_pnl_pct"] = f"{(1 - fd/100) * NET_MULTIPLIER * 100 - 100:.2f}"
    return out


def _dump_extra_cols():
    cols = [
        "quote_is_bnb", "bnb_price_at_create", "bnb_price_current",
        "dev_buy_avg_usd", "dev_buy_avg_bnb",
        "entry_mcap_usd", "entry_mcap_bnb",
        "peak_mcap_usd", "peak_mcap_bnb",
        "low_mcap_usd", "low_mcap_bnb",
        "final_mcap_usd", "final_mcap_bnb",
        "migration_usd", "migration_bnb",
        "migrated", "min_drop_pct", "final_drop_pct", "net_final_pnl_pct",
    ]
    for t in TIME_WINDOWS_SEC:
        cols.append(f"mcap_t{t}s_usd")
    for t in TIME_WINDOWS_SEC:
        cols.append(f"uniq_buyers_t{t}s")
    cols += ["events_scanned", "error"]
    return cols


def _is_retryable_error(err: str) -> bool:
    """Errors we should retry (network/rate-limit); skip permanent ones like no_trades_at_all."""
    if not err:
        return False
    permanent = ("no_trades_at_all", "no_create_block", "getTokenInfo_short")
    return not any(p in err for p in permanent)


def run(mode: str, input_csv: str, output_csv: str, rpc_url: str,
        workers: int = 8, scan_blocks: int = 500, retry_errors: bool = False):
    with open(input_csv, newline="") as f:
        rows = list(csv.DictReader(f))

    # --retry-errors: only reprocess rows in output CSV that had transient errors
    existing_by_tok: dict = {}
    rows_to_process = rows
    if retry_errors and os.path.exists(output_csv):
        with open(output_csv, newline="") as f:
            for r in csv.DictReader(f):
                existing_by_tok[r["token_address"].lower()] = r
        rows_to_process = [r for r in rows
                           if _is_retryable_error(existing_by_tok.get(r["token_address"].lower(), {}).get("error", ""))
                           or r["token_address"].lower() not in existing_by_tok]
        print(f"[{mode}] retry mode: {len(rows_to_process)}/{len(rows)} rows need reprocessing")

    print(f"[{mode}] {len(rows_to_process)} tokens to process   rpc={rpc_url[:50]}...   workers={workers}")

    rpc = RPC(rpc_url)
    bnb_current = rpc.bnb_price_usd("latest")
    if not bnb_current:
        print("ERROR: cannot fetch current BNB/USD price")
        return
    print(f"  BNB/USD @ current: ${bnb_current:.2f}")

    process = process_row_kol if mode == "kol" else process_row_dump
    extra_cols = _kol_extra_cols() if mode == "kol" else _dump_extra_cols()

    # Process the rows in order (by their position in rows_to_process)
    processed = [None] * len(rows_to_process)
    done = 0
    t0 = time.time()

    with ThreadPoolExecutor(max_workers=workers) as ex:
        future_to_idx = {ex.submit(process, rpc, row, scan_blocks, bnb_current): i
                         for i, row in enumerate(rows_to_process)}
        for fut in as_completed(future_to_idx):
            i = future_to_idx[fut]
            try:
                processed[i] = fut.result()
            except Exception as e:
                r = dict(rows_to_process[i])
                for k in extra_cols:
                    r[k] = ""
                r["error"] = f"exception: {e}"[:120]
                processed[i] = r
            done += 1
            if done % 50 == 0 or done == len(rows_to_process):
                rate = done / (time.time() - t0 + 0.01)
                eta = (len(rows_to_process) - done) / rate if rate > 0 else 0
                print(f"  [{done:>5}/{len(rows_to_process)}]  {rate:>5.1f} tok/s  ETA {eta:>5.0f}s", flush=True)

    # Merge processed with existing (if any)
    processed_by_tok = {r["token_address"].lower(): r for r in processed if r}
    out_rows = []
    for orig in rows:
        tok = orig["token_address"].lower()
        if tok in processed_by_tok:
            out_rows.append(processed_by_tok[tok])
        elif tok in existing_by_tok:
            out_rows.append(existing_by_tok[tok])
        else:
            r = dict(orig)
            for k in extra_cols:
                r[k] = ""
            r["error"] = "not_processed"
            out_rows.append(r)

    # Write CSV
    fieldnames = list(rows[0].keys())
    for k in extra_cols:
        if k not in fieldnames:
            fieldnames.append(k)
    with open(output_csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        w.writerows(out_rows)

    valid = sum(1 for r in out_rows if r and not r.get("error"))
    print(f"  done: {valid}/{len(rows)} valid, {len(rows) - valid} errors/empty")
    print(f"  wrote {output_csv} in {time.time()-t0:.1f}s")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode",   required=True, choices=["kol", "dump"])
    p.add_argument("--input",  required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--rpc",    help="QuickNode RPC URL (or QUICKNODE_BSC_RPC_URL in .env)")
    p.add_argument("--workers",     type=int, default=8)
    p.add_argument("--scan-blocks", type=int, default=500,
                   help="Bonding-curve event scan window in blocks (default 500 = 6.25min)")
    p.add_argument("--retry-errors", action="store_true",
                   help="Only re-process rows with transient errors from existing output CSV")
    args = p.parse_args()

    rpc_url = args.rpc
    if not rpc_url:
        env = load_env()
        rpc_url = (env.get("QUICKNODE_RPC_URL") or env.get("QUICKNODE_BSC_RPC_URL")
                   or env.get("QUICK_NODE_BSC_RPC") or "")
    if not rpc_url:
        print("ERROR: RPC URL required (--rpc or QUICKNODE_*_RPC in .env)")
        sys.exit(1)
    if not os.path.exists(args.input):
        print(f"ERROR: input not found: {args.input}")
        sys.exit(1)

    run(args.mode, args.input, args.output, rpc_url,
        workers=args.workers, scan_blocks=args.scan_blocks,
        retry_errors=args.retry_errors)


if __name__ == "__main__":
    main()
