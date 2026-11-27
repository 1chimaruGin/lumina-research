#!/usr/bin/env python3
"""
mcap_lib.py — Reusable four.meme mcap computation.

Formula (matches GMGN within 1-3%):
  mcap_usd = (quote_in / tokens_out) × TOTAL_SUPPLY (1B)
    BNB-pair: × bnb_price_at_block
    USD1-pair: already USD
  mcap_bnb = mcap_usd / current_bnb_price   # GMGN normalizes to current BNB price

Main entry point:
  result = compute_mcaps(rpc, token_addr, create_block, ...)
"""
from __future__ import annotations

import json
import time
import urllib.request
import urllib.error
from typing import Optional
import threading

PROXY_MANAGER         = "0x5c952063c7fc8610ffdb798152d69f0b9550762b"
TOKEN_MANAGER_HELPER3 = "0xF251F83e40a78868FcfA3FA4599Dad6494E46034"
SELECTOR_GET_TOKEN_INFO = "0x1f69565f"

TOPIC_PURCHASE = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942"
TOPIC_SALE     = "0x0a5575b3648bae2210cee56bf33254cc1ddfbc7bf637c0af2ac18b14fb1bae19"

CHAINLINK_BNB_USD = "0x0567F2323251f0Aab15c8dFb1967E4e8A7D42aeE"
LATEST_ANSWER     = "0x50d25bcd"

PANCAKE_V2_FACTORY = "0xcA143Ce32Fe78f1f7019d7d551a6402fC5350c73"
WBNB               = "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c"
SELECTOR_GET_PAIR  = "0xe6a43905"
TOPIC_SYNC         = "0x1c411e9a96e071241c2f21f7726b17ae89e3cab4c78be50e062b03a9fffbbad1"

TOTAL_SUPPLY    = 1_000_000_000
INITIAL_RESERVE = 800_000_000


# ── RPC ─────────────────────────────────────────────────────────────────────

class RPC:
    """Lightweight JSON-RPC client with per-block BNB price cache."""
    def __init__(self, url: str):
        self.url = url
        self._bnb_price_cache: dict = {}
        self._lock = threading.Lock()

    def call(self, method: str, params: list, timeout: int = 20,
             max_retries: int = 5) -> dict:
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        last_err = None
        for attempt in range(max_retries):
            try:
                req = urllib.request.Request(self.url, data=payload,
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code in (429, 503) and attempt < max_retries - 1:
                    # Exponential backoff with jitter
                    delay = min(0.5 * (2 ** attempt), 8.0)
                    time.sleep(delay)
                    continue
                raise
            except Exception as e:
                last_err = e
                if attempt < max_retries - 1:
                    time.sleep(0.5 * (2 ** attempt))
                    continue
                raise
        raise last_err if last_err else RuntimeError("unknown rpc failure")

    def eth_call(self, to: str, calldata: str, block) -> str:
        tag = hex(block) if isinstance(block, int) else block
        r = self.call("eth_call", [{"to": to, "data": calldata}, tag])
        if "error" in r:
            raise RuntimeError(f"eth_call@{tag}: {r['error']}")
        return r.get("result", "0x")

    def bnb_price_usd(self, block) -> Optional[float]:
        """Chainlink BNB/USD. Cached by block (or by 'latest' → refreshed each call)."""
        key = block if isinstance(block, int) else "latest"
        # Bucket historical blocks by 500 (Chainlink updates every ~10min ≈ 800 blocks)
        if isinstance(block, int):
            key = block // 500
        with self._lock:
            if key in self._bnb_price_cache:
                return self._bnb_price_cache[key]
        try:
            raw = self.eth_call(CHAINLINK_BNB_USD, LATEST_ANSWER, block).removeprefix("0x")
            if len(raw) < 64:
                return None
            iv = int(raw[:64], 16)
            if iv >= (1 << 255):
                iv -= (1 << 256)
            price = iv / 1e8
            with self._lock:
                self._bnb_price_cache[key] = price
            return price
        except Exception:
            return None

    def get_token_info(self, addr: str, block) -> list:
        padded = addr.lower().removeprefix("0x").zfill(64)
        raw = self.eth_call(TOKEN_MANAGER_HELPER3, SELECTOR_GET_TOKEN_INFO + padded, block).removeprefix("0x")
        return [int(raw[i*64:(i+1)*64], 16) for i in range(len(raw) // 64)]

    def get_logs(self, address: str, topics: list, from_block: int, to_block: int,
                 max_chunk: int = 2000) -> list:
        out = []
        start = from_block
        while start <= to_block:
            end = min(start + max_chunk - 1, to_block)
            try:
                r = self.call("eth_getLogs", [{
                    "address": address,
                    "topics":  topics,
                    "fromBlock": hex(start),
                    "toBlock":   hex(end),
                }])
                out.extend(r.get("result", []))
            except Exception:
                if max_chunk > 100:
                    out.extend(self.get_logs(address, topics, start, end, max_chunk // 2))
            start = end + 1
        return out

    def get_pair_address(self, token_addr: str) -> Optional[str]:
        a = token_addr.lower().removeprefix("0x").zfill(64)
        b = WBNB.lower().removeprefix("0x").zfill(64)
        try:
            raw = self.eth_call(PANCAKE_V2_FACTORY, SELECTOR_GET_PAIR + a + b, "latest").removeprefix("0x")
            if len(raw) < 64:
                return None
            pair = "0x" + raw[24:64]
            return pair if int(pair, 16) != 0 else None
        except Exception:
            return None

    def block_number(self) -> int:
        return int(self.call("eth_blockNumber", [])["result"], 16)


# ── Parsers ─────────────────────────────────────────────────────────────────

def parse_trade(log: dict) -> Optional[dict]:
    data = log.get("data", "").removeprefix("0x")
    if len(data) < 8 * 64:
        return None
    def w(i): return data[i*64:(i+1)*64]
    return {
        "block":         int(log["blockNumber"], 16),
        "log_index":     int(log.get("logIndex", "0x0"), 16),
        "token":         "0x" + w(0)[24:].lower(),
        "actor":         "0x" + w(1)[24:].lower(),
        "is_buy":        log["topics"][0].lower() == TOPIC_PURCHASE.lower(),
        "tokens_out":    int(w(3), 16),
        "quote_in":      int(w(4), 16),
        "token_reserve": int(w(6), 16),
        "total_funds":   int(w(7), 16),
        "tx_hash":       log.get("transactionHash", ""),
    }


def parse_sync(log: dict) -> Optional[dict]:
    data = log.get("data", "").removeprefix("0x")
    if len(data) < 2 * 64:
        return None
    return {
        "block":    int(log["blockNumber"], 16),
        "reserve0": int(data[0:64], 16),
        "reserve1": int(data[64:128], 16),
    }


def mcap_usd_from_trade(quote_in_wei: int, tokens_out_wei: int,
                         is_bnb_quote: bool, bnb_price_at_block: float) -> Optional[float]:
    if tokens_out_wei == 0:
        return None
    price = quote_in_wei / tokens_out_wei
    mc_quote = price * TOTAL_SUPPLY
    if is_bnb_quote:
        if not bnb_price_at_block or bnb_price_at_block <= 0:
            return None
        return mc_quote * bnb_price_at_block
    return mc_quote


# ── Main compute ────────────────────────────────────────────────────────────

TIME_WINDOWS_SEC = [5, 10, 15, 30, 45, 60, 120]
BSC_BLOCK_TIME_S = 0.45


def compute_mcaps(rpc: RPC, token_addr: str, create_block: int,
                  scan_blocks: int = 500,
                  kol_buy_block: Optional[int] = None,
                  bnb_price_current: Optional[float] = None,
                  check_migration: bool = True,
                  time_windows_sec: Optional[list] = None) -> dict:
    """
    Compute all mcap metrics for a four.meme token.
    Returns dict with USD + BNB values, plus status fields.
    """
    addr = token_addr.lower()
    out = {
        "quote_is_bnb": None, "max_funds": None,
        "bnb_price_at_create": None, "bnb_price_current": None,
        "dev_buy_avg_usd": None, "dev_buy_avg_bnb": None,
        "after_dev_buy_usd": None, "after_dev_buy_bnb": None,
        "entry_usd": None, "entry_bnb": None,
        "kol_mcap_usd": None, "kol_mcap_bnb": None,
        "final_usd": None, "final_bnb": None,
        "peak_usd": None, "peak_bnb": None,
        "low_usd": None, "low_bnb": None,
        "migration_usd": None, "migration_bnb": None,
        "migrated": 0, "events_scanned": 0, "error": "",
        # mcap at each time window — filled below
        "mcap_at": {},  # {seconds: mcap_usd}
        # unique non-dev buyer count at each time window
        "buyers_at": {},  # {seconds: int}
    }
    if time_windows_sec is None:
        time_windows_sec = TIME_WINDOWS_SEC

    try:
        # quote detection + maxFunds at create_block
        info = rpc.get_token_info(addr, create_block)
        if len(info) < 12:
            out["error"] = "getTokenInfo_short"
            return out
        is_bnb_quote = (info[2] == 0)
        max_funds = info[10] / 1e18
        out["quote_is_bnb"] = 1 if is_bnb_quote else 0
        out["max_funds"] = max_funds

        # BNB prices
        bnb_px_block = rpc.bnb_price_usd(create_block)
        if bnb_price_current is None:
            bnb_price_current = rpc.bnb_price_usd("latest")
        out["bnb_price_at_create"] = bnb_px_block
        out["bnb_price_current"]   = bnb_price_current

        if is_bnb_quote and not bnb_px_block:
            out["error"] = "no_bnb_price"
            return out
        if not bnb_price_current:
            out["error"] = "no_current_bnb_price"
            return out

        # migration graduation threshold
        if is_bnb_quote:
            migration_bnb_native = 5.0 * max_funds
            out["migration_usd"] = migration_bnb_native * bnb_price_current
            out["migration_bnb"] = migration_bnb_native
        else:
            out["migration_usd"] = 5.0 * max_funds
            out["migration_bnb"] = out["migration_usd"] / bnb_price_current

        # fetch trade events on bonding curve
        to_block = create_block + scan_blocks
        raw_logs = rpc.get_logs(PROXY_MANAGER, [[TOPIC_PURCHASE, TOPIC_SALE]],
                                create_block, to_block)
        events = []
        for lg in raw_logs:
            e = parse_trade(lg)
            if e and e["token"] == addr:
                events.append(e)
        events.sort(key=lambda e: (e["block"], e["log_index"]))
        out["events_scanned"] = len(events)

        if not events:
            return out

        # identify dev: actor of first BUY in creation block
        first_buy = next((e for e in events if e["is_buy"]), None)
        if not first_buy:
            return out
        dev = first_buy["actor"]

        # dev buys in creation block
        dev_buys_cb = [e for e in events
                       if e["block"] == create_block and e["is_buy"] and e["actor"] == dev]
        if dev_buys_cb:
            dev_q = sum(e["quote_in"] for e in dev_buys_cb)
            dev_t = sum(e["tokens_out"] for e in dev_buys_cb)
            dev_avg_u = mcap_usd_from_trade(dev_q, dev_t, is_bnb_quote, bnb_px_block)
            if dev_avg_u is not None:
                out["dev_buy_avg_usd"] = dev_avg_u
                out["dev_buy_avg_bnb"] = dev_avg_u / bnb_price_current

            # after dev buy: marginal mcap using xy=k with V back-computed from first buy
            y0 = INITIAL_RESERVE * 10**18
            Δx = first_buy["quote_in"]
            Δy = first_buy["tokens_out"]
            V_wei = Δx * (y0 - Δy) // Δy if Δy > 0 else 0
            last_db = dev_buys_cb[-1]
            R_wei = last_db["token_reserve"]
            F_wei = last_db["total_funds"]
            if R_wei > 0 and V_wei > 0:
                marg = (V_wei + F_wei) / R_wei
                mc_q = marg * TOTAL_SUPPLY
                after_u = mc_q * bnb_px_block if is_bnb_quote else mc_q
                out["after_dev_buy_usd"] = after_u
                out["after_dev_buy_bnb"] = after_u / bnb_price_current

        # estimate (sniper) = first non-dev buy or first buy after creation block
        entry_ev = next((e for e in events
                         if e["is_buy"] and (e["actor"] != dev or e["block"] > create_block)), None)
        if entry_ev:
            entry_u = mcap_usd_from_trade(entry_ev["quote_in"], entry_ev["tokens_out"],
                                          is_bnb_quote, bnb_px_block)
            if entry_u is not None:
                out["entry_usd"] = entry_u
                out["entry_bnb"] = entry_u / bnb_price_current

        # kol mcap: event at or just before kol_buy_block
        if kol_buy_block is not None:
            kol_candidates = [e for e in events if e["block"] <= kol_buy_block]
            if kol_candidates:
                kol_ev = kol_candidates[-1]
                kol_u = mcap_usd_from_trade(kol_ev["quote_in"], kol_ev["tokens_out"],
                                            is_bnb_quote, bnb_px_block)
                if kol_u is not None:
                    out["kol_mcap_usd"] = kol_u
                    out["kol_mcap_bnb"] = kol_u / bnb_price_current

        # peak/low on bonding curve (low only counts post-entry events)
        entry_block = entry_ev["block"] if entry_ev else create_block
        entry_logidx = entry_ev["log_index"] if entry_ev else -1

        buy_mcaps_u = []
        post_entry_mcaps_u = []
        final_u = None
        for e in events:
            mu = mcap_usd_from_trade(e["quote_in"], e["tokens_out"], is_bnb_quote, bnb_px_block)
            if mu is None:
                continue
            final_u = mu
            if e["is_buy"]:
                buy_mcaps_u.append(mu)
            if (e["block"], e["log_index"]) > (entry_block, entry_logidx):
                post_entry_mcaps_u.append(mu)

        peak_u = max(buy_mcaps_u) if buy_mcaps_u else None
        low_u  = min(post_entry_mcaps_u) if post_entry_mcaps_u else None

        # mcap at each time window: take last event at or before (create_block + ~T/0.75 blocks)
        # This represents "what would GMGN show at time T after creation"
        timed_events = [(e["block"], e["log_index"],
                         mcap_usd_from_trade(e["quote_in"], e["tokens_out"],
                                             is_bnb_quote, bnb_px_block))
                        for e in events]
        timed_events = [(b, li, m) for b, li, m in timed_events if m is not None]
        for t_sec in time_windows_sec:
            cutoff_block = create_block + int(round(t_sec / BSC_BLOCK_TIME_S))
            at_window = [m for b, li, m in timed_events if b <= cutoff_block]
            if at_window:
                out["mcap_at"][t_sec] = at_window[-1]  # last mcap before the cutoff
            else:
                out["mcap_at"][t_sec] = None
            # unique non-dev buyers up to this cutoff (proxy for organic holder count).
            # Excludes dev (expected) and sell events (sellers removed balance).
            buyers = set()
            for e in events:
                if e["block"] > cutoff_block:
                    break  # events are sorted by (block, log_index)
                if e["is_buy"] and e["actor"] != dev:
                    buyers.add(e["actor"])
            out["buyers_at"][t_sec] = len(buyers)

        # post-migration: extend peak/low via PancakeSwap V2 Sync events if migrated
        # Skip migration check if token's bonding curve never got near graduation
        # (saves 1 RPC call per dead token — and most tokens die on curve).
        # We check the highest totalFunds seen vs maxFunds; need >= 80% to bother.
        max_funds_wei = info[10]
        max_total_funds_seen = max((e["total_funds"] for e in events), default=0)
        could_graduate = (max_funds_wei > 0 and
                          max_total_funds_seen >= int(0.80 * max_funds_wei))
        if check_migration and could_graduate:
            try:
                info_now = rpc.get_token_info(addr, "latest")
                if len(info_now) >= 12 and info_now[11]:
                    out["migrated"] = 1
                    pair = rpc.get_pair_address(addr)
                    if pair:
                        token_is_token0 = int(addr, 16) < int(WBNB, 16)
                        latest_blk = rpc.block_number()
                        syncs = rpc.get_logs(pair, [TOPIC_SYNC], create_block, latest_blk,
                                             max_chunk=5000)
                        ps_pts = []
                        for lg in syncs:
                            s = parse_sync(lg)
                            if not s:
                                continue
                            r_tok = s["reserve0"] if token_is_token0 else s["reserve1"]
                            r_wbnb = s["reserve1"] if token_is_token0 else s["reserve0"]
                            if r_tok == 0 or r_wbnb == 0:
                                continue
                            if r_wbnb < int(0.1 * 10**18) or r_tok < int(1e6 * 10**18):
                                continue
                            price_bnb = r_wbnb / r_tok
                            mc_u = price_bnb * TOTAL_SUPPLY * bnb_px_block
                            ps_pts.append((s["block"], mc_u, r_wbnb / 1e18))
                        if ps_pts:
                            peak_pt = max(ps_pts, key=lambda x: x[1])
                            peak_wbnb = peak_pt[2]
                            lp_floor = peak_wbnb * 0.60
                            low_cands = [p for p in ps_pts if p[2] >= lp_floor]
                            low_pt = min(low_cands, key=lambda x: x[1]) if low_cands else peak_pt
                            # For migrated tokens, override peak/low with post-migration values
                            peak_u = peak_pt[1]
                            low_u  = low_pt[1]
            except Exception:
                pass  # migration check failures shouldn't abort the whole token

        if peak_u is not None:
            out["peak_usd"] = peak_u
            out["peak_bnb"] = peak_u / bnb_price_current
        if low_u is not None:
            out["low_usd"] = low_u
            out["low_bnb"] = low_u / bnb_price_current
        if final_u is not None:
            out["final_usd"] = final_u
            out["final_bnb"] = final_u / bnb_price_current

    except Exception as e:
        out["error"] = str(e)[:120]
    return out
