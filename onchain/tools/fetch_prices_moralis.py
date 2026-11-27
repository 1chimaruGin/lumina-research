#!/usr/bin/env python3
"""
fetch_prices_moralis.py — Enrich Dune CSV exports with on-chain price data.

Uses QuickNode eth_getLogs (standard JSON-RPC) to fetch historical PROXY_MANAGER
trade events and reconstruct the four.meme bonding curve price.

NOTE: Moralis was blocked by Cloudflare (ASN block on this IP). QuickNode is used instead.

Four.meme bonding curve formula (from kol_monitor.cpp):
  VIRTUAL_BNB = 4.34  (constant virtual reserve, empirically calibrated)
  mcap_bnb = (VIRTUAL_BNB + funds_bnb)^2 / VIRTUAL_BNB

  funds_bnb:
    - BNB-quoted token: totalFunds_wei / 1e18
    - USD1-quoted token: (totalFunds_wei / 1e18) / BNB_PRICE_USD

Quote detection via getTokenInfo (TOKEN_MANAGER_HELPER3):
  Calldata: SELECTOR_GET_TOKEN_INFO + zero-padded token address
  Response word[2]: all zeros = BNB quote; non-zero = BEP20 (USD1) quote

TokenPurchase / TokenSale data layout (non-indexed params in log data):
  word[0] = token address
  word[1] = actor address
  word[2] = requestId
  word[3] = tokensOut / tokensIn
  word[4] = bnbIn / bnbOut
  word[5] = fee
  word[6] = tokenReserve
  word[7] = totalFunds

Topics:
  TokenPurchase: 0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942
  TokenSale:     0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19

Usage:
  python3 tools/fetch_prices_moralis.py --mode kol  --input kol_token_events.csv  --output kol_prices.csv
  python3 tools/fetch_prices_moralis.py --mode dump --input no_kol_tokens.csv     --output dump_prices.csv
"""

import argparse
import csv
import json
import os
import sys
import time
import statistics
import urllib.request
import urllib.error
from typing import Optional

# ── Constants ─────────────────────────────────────────────────────────────────

PROXY_MANAGER         = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOKEN_MANAGER_HELPER3 = "0xF251F83e40a78868FcfA3FA4599Dad6494E46034"
SELECTOR_GET_TOKEN_INFO = "0x1f69565f"

TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

RATE_LIMIT_DELAY = 0.12     # ~8 req/s — conservative for QuickNode
MAX_RETRIES      = 3

# Four.meme bonding curve constant (from kol_monitor.cpp, empirically calibrated)
VIRTUAL_BNB = 4.34

# BNB/USD price for converting USD1 stablecoin totalFunds to BNB
# TODO: replace with historical price lookup for better accuracy
BNB_PRICE_USD = 600.0

# four.meme fee: 1% buy + 1% sell = 2% round-trip
FOUR_MEME_FEE  = 0.01
NET_MULTIPLIER = (1 - FOUR_MEME_FEE) ** 2   # 0.9801


# ── .env loader ───────────────────────────────────────────────────────────────

def load_env(path=".env"):
    env = {}
    for candidate in [path, ".env", "../.env", "launchpad-snipe/.env"]:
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


# ── RPC helpers ───────────────────────────────────────────────────────────────

def rpc_call(rpc_url: str, method: str, params: list, timeout: int = 30) -> dict:
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(rpc_url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


# ── Quote detection ───────────────────────────────────────────────────────────

_quote_cache: dict[str, bool] = {}  # token_lower -> is_bnb_quote

def detect_quote_type(rpc_url: str, token_addr: str) -> bool:
    """
    Returns True if token uses BNB as quote currency, False if USD1 (stablecoin).
    Calls TOKEN_MANAGER_HELPER3.getTokenInfo(token) and reads word[2] of response.
    word[2] == all-zeros -> BNB quote; non-zero -> BEP20 (USD1) quote.
    Result is cached to avoid repeated RPC calls.
    """
    key = token_addr.lower()
    if key in _quote_cache:
        return _quote_cache[key]

    padded = key.removeprefix("0x").zfill(64)
    calldata = SELECTOR_GET_TOKEN_INFO + padded

    for attempt in range(3):
        try:
            r = rpc_call(rpc_url, "eth_call", [{"to": TOKEN_MANAGER_HELPER3, "data": calldata}, "latest"])
            if "error" in r:
                break
            result_hex = r.get("result", "0x").removeprefix("0x")
            if len(result_hex) < 3 * 64:
                break
            quote_word = result_hex[2*64 : 3*64]
            is_bnb = all(c == '0' for c in quote_word)
            _quote_cache[key] = is_bnb
            return is_bnb
        except Exception:
            if attempt < 2:
                time.sleep(1)
    # Default to BNB on failure (conservative: don't incorrectly divide by BNB price)
    print(f"  [warn] getTokenInfo failed for {token_addr[:12]}... — assuming BNB quote")
    _quote_cache[key] = True
    return True


# ── eth_getLogs ───────────────────────────────────────────────────────────────

def eth_get_logs(rpc_url: str, from_block: int, to_block: int, topics: list) -> list:
    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "eth_getLogs",
        "params": [{
            "address":   PROXY_MANAGER,
            "topics":    topics,
            "fromBlock": hex(from_block),
            "toBlock":   hex(to_block),
        }]
    }
    body = json.dumps(payload).encode()
    for attempt in range(MAX_RETRIES):
        time.sleep(RATE_LIMIT_DELAY)
        req = urllib.request.Request(rpc_url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                result = json.loads(resp.read())
                if "error" in result:
                    code = result["error"].get("code", 0)
                    msg  = result["error"].get("message", "")
                    if code == -32005:
                        raise OverflowError(f"Too many logs: {msg}")
                    raise RuntimeError(f"RPC error: {msg}")
                return result.get("result", [])
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < MAX_RETRIES - 1:
                time.sleep(2 ** (attempt + 1))
                continue
            raise
    raise RuntimeError(f"eth_getLogs failed after {MAX_RETRIES} retries")


def fetch_logs_chunked(rpc_url: str, from_block: int, to_block: int,
                       topics: list, max_chunk: int = 200) -> list:
    all_logs = []
    start = from_block
    while start <= to_block:
        end = min(start + max_chunk - 1, to_block)
        try:
            chunk = eth_get_logs(rpc_url, start, end, topics)
            all_logs.extend(chunk)
        except OverflowError:
            if max_chunk > 5:
                all_logs.extend(fetch_logs_chunked(rpc_url, start, end, topics, max_chunk // 2))
        start = end + 1
    return all_logs


# ── Event parser ──────────────────────────────────────────────────────────────

def parse_log(log: dict, is_bnb_quote: bool) -> Optional[dict]:
    """
    Parse a raw eth_getLogs entry into a price data point.
    Handles both BNB-quoted and USD1-quoted tokens correctly.
    """
    topics = log.get("topics", [])
    if not topics:
        return None
    topic0 = topics[0].lower()
    if topic0 not in (TOPIC_PURCHASE.lower(), TOPIC_SALE.lower()):
        return None

    data = log.get("data", "")
    raw  = data[2:] if data.startswith("0x") else data
    if len(raw) < 8 * 64:
        return None

    def word(i):
        return raw[i*64 : (i+1)*64]

    token = "0x" + word(0)[24:].lower()
    actor = "0x" + word(1)[24:].lower()

    try:
        token_reserve = int(word(6), 16)
        total_funds   = int(word(7), 16)
    except ValueError:
        return None

    if token_reserve == 0:
        return None

    # Convert totalFunds to BNB, handling quote currency
    if is_bnb_quote:
        funds_bnb = total_funds / 1e18
    else:
        # totalFunds is in USD1 stablecoin (18 decimals) → convert to BNB
        funds_usd = total_funds / 1e18
        funds_bnb = funds_usd / BNB_PRICE_USD

    # Bonding curve FDV formula (kol_monitor.cpp: VIRTUAL_BNB = 4.34)
    mcap_bnb = (VIRTUAL_BNB + funds_bnb) ** 2 / VIRTUAL_BNB

    return {
        "token":        token,
        "actor":        actor,
        "is_sell":      topic0 == TOPIC_SALE.lower(),
        "mcap_bnb":     mcap_bnb,
        "funds_bnb":    funds_bnb,
        "block_number": int(log.get("blockNumber", "0x0"), 16),
        "tx_hash":      log.get("transactionHash", ""),
        "quote_is_bnb": is_bnb_quote,
    }


def to_int(val) -> int:
    if val is None or val == "":
        return 0
    try:
        return int(val)
    except ValueError:
        return int(float(val))


def events_for_token(logs: list, token: str, is_bnb_quote: bool) -> list:
    t = token.lower()
    result = []
    for lg in logs:
        e = parse_log(lg, is_bnb_quote)
        if e and e["token"] == t:
            result.append(e)
    result.sort(key=lambda x: x["block_number"])
    return result


# ── Mode: KOL price analysis ──────────────────────────────────────────────────

def process_kol_mode(rpc_url: str, input_csv: str, output_csv: str):
    """
    For each token with KOL join, compute BNB-denominated mcaps and multiples.
      entry_mcap_bnb — bonding curve mcap at first_trade_block (our proxy entry)
      kol_mcap_bnb   — mcap at/just-before first_kol_block
      peak_mcap_bnb  — max mcap from kol_block → peak_scan_to_block
      kol_mult       — kol_mcap / entry_mcap
      peak_mult      — peak_mcap / entry_mcap (capped at 50x to exclude graduations)
      net_peak_mult  — peak_mult × (1 - fee)^2

    Formula: mcap_bnb = (VIRTUAL_BNB + funds_bnb)^2 / VIRTUAL_BNB
    where VIRTUAL_BNB=4.34, funds_bnb adjusted for BNB vs USD1 quote.
    """
    with open(input_csv, newline="") as f:
        rows = list(csv.DictReader(f))

    print(f"Processing {len(rows)} KOL tokens...")
    print(f"VIRTUAL_BNB={VIRTUAL_BNB}, BNB_PRICE_USD={BNB_PRICE_USD}")

    extra = ["entry_mcap_bnb", "kol_mcap_bnb", "peak_mcap_bnb",
             "kol_mult", "peak_mult", "net_peak_mult",
             "quote_is_bnb", "events_scanned", "error"]
    out_fields = list(rows[0].keys()) + extra

    results = []
    for i, row in enumerate(rows):
        token         = row["token_address"].lower()
        first_block   = to_int(row.get("first_trade_block") or row["create_block"])
        kol_block     = to_int(row["kol_buy_block"])
        peak_to_block = to_int(row["peak_scan_to_block"])
        dev_name      = row["dev_name"]

        print(f"  [{i+1}/{len(rows)}] dev={dev_name} token={token[:10]}... "
              f"blocks {first_block}–{peak_to_block}", end=" ", flush=True)

        out = dict(row)
        for k in extra:
            out[k] = ""

        try:
            # Detect quote currency (BNB vs USD1)
            is_bnb = detect_quote_type(rpc_url, token)
            out["quote_is_bnb"] = "1" if is_bnb else "0"

            raw_logs = fetch_logs_chunked(
                rpc_url, first_block, peak_to_block,
                topics=[[TOPIC_PURCHASE, TOPIC_SALE]]
            )
            token_events = events_for_token(raw_logs, token, is_bnb)
            out["events_scanned"] = len(token_events)

            if not token_events:
                out["error"] = "no_events"
                print(f"→ no events (quote={'BNB' if is_bnb else 'USD1'})")
                results.append(out)
                continue

            entry_mcap_b = token_events[0]["mcap_bnb"]

            pre_kol   = [e for e in token_events if e["block_number"] <= kol_block]
            kol_event = pre_kol[-1] if pre_kol else token_events[0]
            kol_mcap_b = kol_event["mcap_bnb"]

            post_kol_buys = [e for e in token_events
                             if e["block_number"] >= kol_block and not e["is_sell"]]
            peak_mcap_b   = (max(e["mcap_bnb"] for e in post_kol_buys)
                             if post_kol_buys else kol_mcap_b)

            kol_mult  = kol_mcap_b  / entry_mcap_b if entry_mcap_b > 0 else 0.0
            peak_mult = peak_mcap_b / entry_mcap_b if entry_mcap_b > 0 else 0.0
            # Cap at 50x to exclude bonding curve graduation outliers
            peak_mult = min(peak_mult, 50.0)
            net_peak_mult = peak_mult * NET_MULTIPLIER

            out["entry_mcap_bnb"]  = f"{entry_mcap_b:.6f}"
            out["kol_mcap_bnb"]    = f"{kol_mcap_b:.6f}"
            out["peak_mcap_bnb"]   = f"{peak_mcap_b:.6f}"
            out["kol_mult"]        = f"{kol_mult:.4f}"
            out["peak_mult"]       = f"{peak_mult:.4f}"
            out["net_peak_mult"]   = f"{net_peak_mult:.4f}"

            quote_str = "BNB" if is_bnb else "USD1"
            print(f"→ [{quote_str}] entry={entry_mcap_b:.3f}BNB kol_x{kol_mult:.2f} "
                  f"peak_x{peak_mult:.2f} net_x{net_peak_mult:.2f} "
                  f"({len(token_events)} events)")

        except Exception as e:
            out["error"] = str(e)[:120]
            print(f"→ ERROR: {e}")

        results.append(out)

    _write_csv(output_csv, out_fields, results)
    _summarize_kol(results)


# ── Mode: Dump rate analysis ──────────────────────────────────────────────────

def process_dump_mode(rpc_url: str, input_csv: str, output_csv: str):
    """
    For each no-KOL token, compute BNB mcap movement in the 120s dump window.
      entry_mcap_bnb   — bonding curve mcap at first_trade_block
      min_mcap_bnb     — lowest mcap in dump_scan window
      final_mcap_bnb   — mcap at last event in window
      min_drop_pct     — (entry - min) / entry × 100
      final_drop_pct   — (entry - final) / entry × 100
      net_final_pnl_pct — true P&L after fees
    """
    with open(input_csv, newline="") as f:
        rows = list(csv.DictReader(f))

    tradeable  = [r for r in rows if r.get("had_any_trade_120s", "0") == "1"]
    dead_count = len(rows) - len(tradeable)
    print(f"Total: {len(rows)} | With trades: {len(tradeable)} | Completely dead: {dead_count}")
    print(f"VIRTUAL_BNB={VIRTUAL_BNB}, BNB_PRICE_USD={BNB_PRICE_USD}")

    extra = ["entry_mcap_bnb", "min_mcap_bnb", "final_mcap_bnb",
             "min_drop_pct", "final_drop_pct", "net_final_pnl_pct",
             "quote_is_bnb", "events_scanned", "error"]
    out_fields = list(rows[0].keys()) + extra

    results = []

    for row in rows:
        if row.get("had_any_trade_120s", "0") != "1":
            out = dict(row)
            for k in extra:
                out[k] = ""
            out["min_drop_pct"]   = "100.0"
            out["final_drop_pct"] = "100.0"
            out["events_scanned"] = 0
            out["error"]          = "no_trades_at_all"
            results.append(out)

    for i, row in enumerate(tradeable):
        token         = row["token_address"].lower()
        first_block   = to_int(row.get("first_trade_block") or row["create_block"])
        scan_to_block = to_int(row["dump_scan_to_block"])
        dev_name      = row["dev_name"]

        print(f"  [{i+1}/{len(tradeable)}] dev={dev_name} token={token[:10]}... "
              f"blocks {first_block}–{scan_to_block}", end=" ", flush=True)

        out = dict(row)
        for k in extra:
            out[k] = ""

        try:
            is_bnb = detect_quote_type(rpc_url, token)
            out["quote_is_bnb"] = "1" if is_bnb else "0"

            raw_logs = fetch_logs_chunked(
                rpc_url, first_block, scan_to_block,
                topics=[[TOPIC_PURCHASE, TOPIC_SALE]]
            )
            token_events = events_for_token(raw_logs, token, is_bnb)
            out["events_scanned"] = len(token_events)

            if not token_events:
                out["error"]          = "no_events"
                out["min_drop_pct"]   = "100.0"
                out["final_drop_pct"] = "100.0"
                print("→ no events (dead)")
                results.append(out)
                continue

            entry_mcap_b = token_events[0]["mcap_bnb"]
            min_mcap_b   = min(e["mcap_bnb"] for e in token_events)
            final_mcap_b = token_events[-1]["mcap_bnb"]

            def drop_pct(m):
                return (entry_mcap_b - m) / entry_mcap_b * 100 if entry_mcap_b > 0 else 0.0

            min_drop   = drop_pct(min_mcap_b)
            final_drop = drop_pct(final_mcap_b)
            net_final_pnl = (1 - final_drop / 100) * NET_MULTIPLIER * 100 - 100

            out["entry_mcap_bnb"]    = f"{entry_mcap_b:.6f}"
            out["min_mcap_bnb"]      = f"{min_mcap_b:.6f}"
            out["final_mcap_bnb"]    = f"{final_mcap_b:.6f}"
            out["min_drop_pct"]      = f"{min_drop:.2f}"
            out["final_drop_pct"]    = f"{final_drop:.2f}"
            out["net_final_pnl_pct"] = f"{net_final_pnl:.2f}"

            flag = "↓DUMP" if min_drop > 15 else ("↑pump" if final_drop < -5 else "~flat")
            quote_str = "BNB" if is_bnb else "USD1"
            print(f"→ [{quote_str}] min={min_drop:.1f}% final={final_drop:.1f}% {flag} "
                  f"({len(token_events)} events)")

        except Exception as e:
            out["error"] = str(e)[:120]
            print(f"→ ERROR: {e}")

        results.append(out)

    _write_csv(output_csv, out_fields, results)
    _summarize_dump(results, dead_count, len(rows))


# ── Output helpers ────────────────────────────────────────────────────────────

def _write_csv(path: str, fields: list, rows: list):
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nWrote {len(rows)} rows → {path}")


def _summarize_kol(results: list):
    valid = [r for r in results
             if r.get("peak_mult") and r["peak_mult"] not in ("", "0.0000")]
    if not valid:
        return

    def pct_reaching(rows, threshold, field="peak_mult"):
        n = len(rows)
        return f"{100*sum(1 for r in rows if float(r[field]) >= threshold)/n:.1f}%" if n else "n/a"

    usd1_count = sum(1 for r in valid if r.get("quote_is_bnb") == "0")
    bnb_count  = len(valid) - usd1_count

    mults     = sorted(float(r["peak_mult"])     for r in valid)
    net_mults = sorted(float(r["net_peak_mult"]) for r in valid if r.get("net_peak_mult"))
    kols      = sorted(float(r["kol_mult"])      for r in valid if r.get("kol_mult"))
    n = len(mults)

    print(f"\n{'='*60}")
    print(f"KOL PRICE ANALYSIS — {n} tokens "
          f"({bnb_count} BNB-quoted, {usd1_count} USD1-quoted)")
    print(f"Formula: (VIRTUAL_BNB={VIRTUAL_BNB} + funds_bnb)^2 / VIRTUAL_BNB")
    print(f"four.meme fee: {FOUR_MEME_FEE*100:.0f}%+{FOUR_MEME_FEE*100:.0f}% "
          f"(net multiplier = gross × {NET_MULTIPLIER:.4f})")
    print(f"\nPeak mcap-mult from our entry (gross / net after fees):")
    print(f"  p25:  {mults[int(n*0.25)]:.2f}x  /  "
          f"{net_mults[int(n*0.25)]:.2f}x" if net_mults else "  p25:  n/a")
    print(f"  p50:  {mults[n//2]:.2f}x  /  "
          f"{net_mults[n//2]:.2f}x" if net_mults else "  p50:  n/a")
    print(f"  p75:  {mults[int(n*0.75)]:.2f}x  /  "
          f"{net_mults[int(n*0.75)]:.2f}x" if net_mults else "  p75:  n/a")
    print(f"  p90:  {mults[int(n*0.90)]:.2f}x  /  "
          f"{net_mults[int(n*0.90)]:.2f}x" if net_mults else "  p90:  n/a")
    print(f"  ≥ 1.5x: {pct_reaching(valid, 1.5):>6}")
    print(f"  ≥ 2.0x: {pct_reaching(valid, 2.0):>6}")
    print(f"  ≥ 3.0x: {pct_reaching(valid, 3.0):>6}")
    print(f"  ≥ 5.0x: {pct_reaching(valid, 5.0):>6}")

    if kols:
        kn = len(kols)
        print(f"\nKOL entry vs our entry (pump before KOL arrived, median): {kols[kn//2]:.2f}x")

    bands = [
        (f"< {VIRTUAL_BNB:.1f} BNB",   lambda m: m < VIRTUAL_BNB),
        (f"{VIRTUAL_BNB:.1f}-8 BNB",   lambda m: VIRTUAL_BNB <= m < 8),
        ("8-15 BNB",                    lambda m: 8  <= m < 15),
        ("15-30 BNB",                   lambda m: 15 <= m < 30),
        ("> 30 BNB",                    lambda m: m >= 30),
    ]
    print(f"\nPeak mult by ENTRY MCAP band (BNB):")
    print(f"  {'Band':<14} {'N':>5}  {'Median':>8}  {'≥1.5x':>7}  {'≥2x':>7}  {'≥3x':>7}")
    print(f"  {'-'*57}")
    for label, pred in bands:
        band = [r for r in valid
                if r.get("entry_mcap_bnb") and r["entry_mcap_bnb"] != ""
                and pred(float(r["entry_mcap_bnb"]))]
        if not band:
            continue
        bm = sorted(float(r["peak_mult"]) for r in band)
        bn = len(bm)
        print(f"  {label:<14} {bn:>5}  "
              f"{bm[bn//2]:>7.2f}x  "
              f"{pct_reaching(band, 1.5):>7}  "
              f"{pct_reaching(band, 2.0):>7}  "
              f"{pct_reaching(band, 3.0):>7}")


def _summarize_dump(results: list, dead_count: int, total: int):
    tradeable = [r for r in results
                 if r.get("min_drop_pct") not in ("", None)
                 and r.get("error") != "no_trades_at_all"]
    if not tradeable:
        return
    min_drops   = [float(r["min_drop_pct"])     for r in tradeable]
    final_drops = [float(r["final_drop_pct"])    for r in tradeable]
    net_pnls    = [float(r["net_final_pnl_pct"]) for r in tradeable
                   if r.get("net_final_pnl_pct") not in ("", None)]
    n = len(min_drops)
    print(f"\n{'='*55}")
    print(f"DUMP RATE ANALYSIS — {total} tokens (no KOL in 120s)")
    print(f"Formula: (VIRTUAL_BNB={VIRTUAL_BNB} + funds_bnb)^2 / VIRTUAL_BNB")
    print(f"{'='*55}")
    print(f"Completely dead (zero trades):  {dead_count} ({100*dead_count/total:.1f}%)")
    print(f"\nWorst intra-window drawdown (min_drop_pct):")
    print(f"  Drop > 5%:  {100*sum(1 for d in min_drops if d >  5)/n:.1f}%")
    print(f"  Drop >10%:  {100*sum(1 for d in min_drops if d > 10)/n:.1f}%")
    print(f"  Drop >15%:  {100*sum(1 for d in min_drops if d > 15)/n:.1f}%")
    print(f"  Drop >30%:  {100*sum(1 for d in min_drops if d > 30)/n:.1f}%")
    print(f"  Drop >50%:  {100*sum(1 for d in min_drops if d > 50)/n:.1f}%")
    print(f"\nFinal mcap at end of window (120s exit):")
    print(f"  Median final drop:       {statistics.median(final_drops):.1f}%")
    print(f"  Pumped above entry:      {100*sum(1 for d in final_drops if d < 0)/n:.1f}%")
    if net_pnls:
        print(f"\nNet P&L after round-trip fee:")
        print(f"  Median net P&L:          {statistics.median(net_pnls):.1f}%")
        print(f"  Profitable after fee:    {100*sum(1 for p in net_pnls if p > 0)/len(net_pnls):.1f}%")
        print(f"  Lost >5% after fee:      {100*sum(1 for p in net_pnls if p < -5)/len(net_pnls):.1f}%")
        print(f"  Lost >15% after fee:     {100*sum(1 for p in net_pnls if p < -15)/len(net_pnls):.1f}%")


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode",   required=True, choices=["kol", "dump"])
    p.add_argument("--input",  required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--rpc", help="QuickNode RPC URL (or reads QUICKNODE_BSC_RPC_URL from .env)")
    p.add_argument("--bnb-price", type=float, default=600.0,
                   help="BNB/USD price for USD1 stablecoin conversion (default: 600.0)")
    args = p.parse_args()

    global BNB_PRICE_USD
    BNB_PRICE_USD = args.bnb_price

    rpc_url = args.rpc
    if not rpc_url:
        env = load_env()
        rpc_url = (env.get("QUICKNODE_RPC_URL") or env.get("QUICKNODE_BSC_RPC_URL")
                   or env.get("QUICK_NODE_BSC_RPC") or "")
    if not rpc_url:
        print("ERROR: RPC URL required (--rpc or QUICKNODE_RPC_URL in .env)")
        sys.exit(1)

    if not os.path.exists(args.input):
        print(f"ERROR: Input file not found: {args.input}")
        sys.exit(1)

    print(f"RPC: {rpc_url[:60]}...")
    print(f"PROXY_MANAGER: {PROXY_MANAGER}")
    print(f"VIRTUAL_BNB: {VIRTUAL_BNB}  BNB_PRICE_USD: {BNB_PRICE_USD}")

    if args.mode == "kol":
        process_kol_mode(rpc_url, args.input, args.output)
    else:
        process_dump_mode(rpc_url, args.input, args.output)


if __name__ == "__main__":
    main()
