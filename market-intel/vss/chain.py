"""
On-chain access — historical token transfers, keyless.

Why this exists: everything else in this repo reads the exchange. By the time a
CEX volume spike prints, the buying is already happening. On-chain is the only
place to see the wallets *position themselves first*, so it is the one remaining
place a genuinely leading signal could live.

Getting historical logs for free is the hard part, and most routes are closed:

  * public RPC `eth_getLogs` — works for the last few thousand blocks only.
    Anything a day old returns "Archive requests require a personal token".
    Tested: publicnode, bsc-dataseed, defibit, drpc, blastapi (10-block cap),
    1rpc (50-block cap), meowrpc (method unsupported).
  * Etherscan V2 — needs an API key, and BSC needs a paid plan.
  * Blockscout — **works, keyless, historical, with block-range filtering**:
        /api?module=account&action=tokentx&contractaddress=..&startblock=..&endblock=..
    plus `getblocknobytime` to turn a spike timestamp into a block number.

Coverage is the price of being keyless: Blockscout has public instances for
ethereum, base, arbitrum, polygon, optimism, gnosis and zksync, but **not BSC**.
That reaches 273 of our 476 tokens and about half of all spike-days.

Nothing here needs a key. If a BSC or Solana route is added later the feature
code does not change — only this module.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

import aiohttp
import numpy as np
import pandas as pd

from .config import DATA_DIR

log = logging.getLogger("vss.chain")

CHAIN_DIR = DATA_DIR / "chain"

# CoinGecko platform id -> Blockscout host
BLOCKSCOUT = {
    "ethereum": "https://eth.blockscout.com",
    "base": "https://base.blockscout.com",
    "arbitrum-one": "https://arbitrum.blockscout.com",
    "polygon-pos": "https://polygon.blockscout.com",
    "optimistic-ethereum": "https://optimism.blockscout.com",
    "xdai": "https://gnosis.blockscout.com",
    "zksync": "https://zksync.blockscout.com",
}

# average seconds per block, only used to size the initial block guess
BLOCK_SECS = {"ethereum": 12.0, "base": 2.0, "arbitrum-one": 0.25,
              "polygon-pos": 2.1, "optimistic-ethereum": 2.0,
              "xdai": 5.0, "zksync": 1.0}

TX_COLS = ["blockNumber", "timeStamp", "hash", "from", "to", "value",
           "tokenDecimal"]


class Blockscout:
    """Keyless Blockscout client, paced so the public instances keep serving."""

    def __init__(self, min_spacing: float = 0.35, concurrency: int = 3):
        self.min_spacing = min_spacing
        self.sem = asyncio.Semaphore(concurrency)
        self._last: dict[str, float] = {}
        self.stats = {"calls": 0, "errors": 0, "rate_limited": 0}

    async def _get(self, session, platform: str, params: dict,
                   retries: int = 4) -> dict | None:
        host = BLOCKSCOUT.get(platform)
        if not host:
            return None
        for attempt in range(retries):
            async with self.sem:
                gap = time.time() - self._last.get(platform, 0.0)
                if gap < self.min_spacing:
                    await asyncio.sleep(self.min_spacing - gap)
                self._last[platform] = time.time()
                try:
                    async with session.get(f"{host}/api", params=params,
                                           timeout=aiohttp.ClientTimeout(total=60)) as r:
                        self.stats["calls"] += 1
                        if r.status in (429, 503):
                            self.stats["rate_limited"] += 1
                            await asyncio.sleep(3 * (attempt + 1))
                            continue
                        r.raise_for_status()
                        return await r.json(content_type=None)
                except asyncio.CancelledError:
                    raise
                except Exception as e:                          # noqa: BLE001
                    if attempt == retries - 1:
                        self.stats["errors"] += 1
                        log.debug("blockscout %s failed: %s", platform, e)
                        return None
                    await asyncio.sleep(1.5 * (attempt + 1))
        return None

    async def block_at(self, session, platform: str, ts_ms: int) -> int | None:
        """Block number at or before a timestamp."""
        d = await self._get(session, platform, {
            "module": "block", "action": "getblocknobytime",
            "timestamp": int(ts_ms / 1000), "closest": "before"})
        try:
            return int((d or {}).get("result", {}).get("blockNumber"))
        except (TypeError, ValueError):
            return None

    async def transfers(self, session, platform: str, contract: str,
                        from_block: int, to_block: int,
                        max_pages: int = 12) -> pd.DataFrame:
        """
        Token transfers in a block range.

        Blockscout caps a page at 10k rows. If a window is busier than that we
        take what the cap gives and record that it was truncated — a silently
        clipped window would understate exactly the busiest tokens, which are
        the ones that matter.
        """
        rows, page, truncated = [], 1, False
        while page <= max_pages:
            d = await self._get(session, platform, {
                "module": "account", "action": "tokentx",
                "contractaddress": contract,
                "startblock": from_block, "endblock": to_block,
                "page": page, "offset": 10000, "sort": "asc"})
            res = (d or {}).get("result")
            if not isinstance(res, list) or not res:
                break
            rows.extend(res)
            if len(res) < 10000:
                break
            page += 1
            if page > max_pages:
                truncated = True
        if not rows:
            return pd.DataFrame(columns=TX_COLS)

        df = pd.DataFrame(rows)
        keep = [c for c in TX_COLS if c in df.columns]
        df = df[keep].copy()
        for c in ("blockNumber", "timeStamp"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        dec = pd.to_numeric(df.get("tokenDecimal"), errors="coerce").fillna(18)
        df["amount"] = pd.to_numeric(df["value"], errors="coerce") / (10 ** dec)
        df["from"] = df["from"].str.lower()
        df["to"] = df["to"].str.lower()
        df.attrs["truncated"] = truncated
        return df.dropna(subset=["blockNumber", "timeStamp"])


def cache_path(platform: str, contract: str, tag: str) -> Path:
    return CHAIN_DIR / platform / contract.lower() / f"{tag}.parquet"


async def window_transfers(bs: Blockscout, session, platform: str,
                           contract: str, end_ts_ms: int, days: int,
                           use_cache: bool = True) -> pd.DataFrame:
    """
    Transfers over the `days` ending at `end_ts_ms`.

    The window ENDS at the spike, so nothing after the decision point can leak
    into a feature.
    """
    tag = f"{int(end_ts_ms / 1000)}_{days}d"
    p = cache_path(platform, contract, tag)
    if use_cache and p.exists():
        try:
            return pd.read_parquet(p)
        except Exception:                                       # noqa: BLE001
            pass

    start_ts = end_ts_ms - days * 86_400_000
    b0 = await bs.block_at(session, platform, start_ts)
    b1 = await bs.block_at(session, platform, end_ts_ms)
    if b0 is None or b1 is None or b1 <= b0:
        return pd.DataFrame(columns=TX_COLS)

    df = await bs.transfers(session, platform, contract, b0, b1)
    if use_cache:
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            df.to_parquet(p, index=False)
        except Exception:                                       # noqa: BLE001
            pass
    return df


def load_contracts() -> dict:
    import json
    p = DATA_DIR / "contracts.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text())


def reachable(contracts: dict) -> dict[str, tuple[str, str]]:
    """{BASE_SYMBOL: (platform, contract)} for tokens Blockscout can serve."""
    out = {}
    for sym, v in contracts.items():
        for plat, addr in (v.get("platforms") or {}).items():
            if plat in BLOCKSCOUT and addr:
                out[sym] = (plat, addr.lower())
                break
    return out



# ── Alchemy (BSC + Solana + EVM), archive-capable ───────────────────────────
#
# The route that finally opens BSC. Free-tier `eth_getLogs` is capped at a
# 10-block range (useless: a 7-day window is ~1.3M blocks), but
# `alchemy_getAssetTransfers` has no range cap, paginates, and carries block
# timestamps. Verified reaching back 240+ days on BSC.
#
# CoinGecko platform id -> Alchemy network slug. Blockscout covers the other EVM
# chains adequately; Alchemy is here for the one it cannot serve at all.
ALCHEMY_NET = {
    "binance-smart-chain": "bnb-mainnet",
    "ethereum": "eth-mainnet",
    "base": "base-mainnet",
    "arbitrum-one": "arb-mainnet",
    "polygon-pos": "polygon-mainnet",
    "optimistic-ethereum": "opt-mainnet",
}


def alchemy_key() -> str | None:
    """Read the key from .env — never hardcoded, never logged."""
    import os
    if os.environ.get("ALCHEMY_API_KEY"):
        return os.environ["ALCHEMY_API_KEY"]
    p = Path(__file__).resolve().parent.parent / ".env"
    if not p.exists():
        return None
    for line in p.read_text().splitlines():
        if line.startswith("ALCHEMY_API_KEY="):
            return line.split("=", 1)[1].strip()
    return None


class Alchemy:
    """Token-transfer history via alchemy_getAssetTransfers."""

    def __init__(self, key: str | None = None, min_spacing: float = 0.06,
                 concurrency: int = 4):
        self.key = key or alchemy_key()
        self.sem = asyncio.Semaphore(concurrency)
        self.min_spacing = min_spacing
        self._last = 0.0
        self._blk_memo: dict[str, dict[int, int]] = {}
        self.stats = {"calls": 0, "errors": 0, "rate_limited": 0}

    def url(self, platform: str) -> str | None:
        net = ALCHEMY_NET.get(platform)
        return f"https://{net}.g.alchemy.com/v2/{self.key}" if net and self.key else None

    async def _rpc(self, session, platform: str, method: str, params: list,
                   retries: int = 4) -> dict | None:
        url = self.url(platform)
        if not url:
            return None
        for attempt in range(retries):
            async with self.sem:
                gap = time.time() - self._last
                if gap < self.min_spacing:
                    await asyncio.sleep(self.min_spacing - gap)
                self._last = time.time()
                try:
                    async with session.post(
                            url, json={"jsonrpc": "2.0", "id": 1,
                                       "method": method, "params": params},
                            timeout=aiohttp.ClientTimeout(total=90)) as r:
                        self.stats["calls"] += 1
                        if r.status == 429:
                            self.stats["rate_limited"] += 1
                            await asyncio.sleep(2 * (attempt + 1))
                            continue
                        d = await r.json(content_type=None)
                except asyncio.CancelledError:
                    raise
                except Exception as e:                          # noqa: BLE001
                    if attempt == retries - 1:
                        self.stats["errors"] += 1
                        log.debug("alchemy %s failed: %s", method, e)
                        return None
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
            if "error" in d:
                msg = str(d["error"].get("message", ""))[:90]
                if "rate" in msg.lower() or "capacity" in msg.lower():
                    await asyncio.sleep(2 * (attempt + 1))
                    continue
                self.stats["errors"] += 1
                log.debug("alchemy error: %s", msg)
                return None
            return d
        return None

    async def block_ts(self, session, platform: str, blk: int) -> int | None:
        d = await self._rpc(session, platform, "eth_getBlockByNumber",
                            [hex(int(blk)), False])
        try:
            return int(d["result"]["timestamp"], 16)
        except (TypeError, KeyError, ValueError):
            return None

    async def block_at(self, session, platform: str, ts: int,
                       tol: int = 300) -> int | None:
        """
        Block at or just before a unix timestamp, by Illinois false position.

        Three things here are load-bearing, each of them learned from a wrong
        answer rather than assumed:

        1. NO constant blocks-per-second estimate. BSC block time went
           3s -> 0.75s -> 0.45s inside our two-year sample, so a fixed rate puts
           a 2024 timestamp millions of blocks off and the window silently comes
           back empty.
        2. NO learned bracket index. Seeding the bracket from (ts, block) pairs
           collected earlier in the run was wrong on 3 of 7 test dates: one stale
           pair collapses the bracket around the wrong region, and the error
           survives verification because the seeded `lo_ts` is itself the lie
           being checked.
        3. Illinois, not plain interpolation. Block rate accelerated so sharply
           that block-vs-time is strongly convex, and plain interpolation stalls
           on it: every probe lands above the target, `lo` never moves, and the
           bracket shrinks about 1% per step — 12 probes covered 0.03% of the
           gap. Illinois halves the retained endpoint's weight whenever the same
           side wins twice, restoring geometric convergence. Those halved values
           are kept apart from the true timestamps so they cannot leak into the
           convergence test or the verification.

        The answer is verified against the chain before it is returned. On any
        doubt this returns None and the caller drops the window: a plausible
        transfer set from the wrong week would corrupt every feature built on it,
        and would do so invisibly.
        """
        memo = self._blk_memo.setdefault(platform, {})
        if ts in memo:
            return memo[ts]

        head = await self._rpc(session, platform, "eth_blockNumber", [])
        if not head:
            return None
        try:
            hi = int(head["result"], 16)
        except (TypeError, KeyError, ValueError):
            return None
        hi_ts = await self.block_ts(session, platform, hi)
        if hi_ts is None:
            return None
        if ts >= hi_ts:
            memo[ts] = hi
            return hi
        lo = 1
        lo_ts = await self.block_ts(session, platform, lo)
        if lo_ts is None or ts <= lo_ts:
            return None

        w_lo, w_hi, side = lo_ts, hi_ts, 0      # Illinois-adjusted weights
        for _ in range(60):
            if hi - lo <= 1 or abs(lo_ts - ts) <= tol:
                break
            span = w_hi - w_lo
            guess = (lo + int((hi - lo) * (ts - w_lo) / span) if span > 0
                     else (lo + hi) // 2)
            guess = min(max(guess, lo + 1), hi - 1)
            g_ts = await self.block_ts(session, platform, guess)
            if g_ts is None:
                guess = (lo + hi) // 2
                g_ts = await self.block_ts(session, platform, guess)
                if g_ts is None:
                    return None                 # never return an unchecked block
            if g_ts <= ts:
                lo, lo_ts, w_lo = guess, g_ts, g_ts
                if side == -1:                  # lo won twice -> pull hi's weight in
                    w_hi = ts + (w_hi - ts) // 2
                side = -1
            else:
                hi, hi_ts, w_hi = guess, g_ts, g_ts
                if side == 1:                   # hi won twice -> pull lo's weight in
                    w_lo = ts - (ts - w_lo) // 2
                side = 1

        if lo_ts > ts or (ts - lo_ts) > max(tol * 4, 1800):
            log.debug("block_at unverified %s ts=%d lo_ts=%d", platform, ts, lo_ts)
            return None
        memo[ts] = lo
        return lo

    async def transfers(self, session, platform: str, contract: str,
                        from_block: int, to_block: int,
                        max_pages: int = 20) -> pd.DataFrame:
        """
        ERC-20 transfers of one contract over a block range, paginated.

        A window that hits `max_pages` is marked truncated rather than quietly
        clipped: silent clipping would understate exactly the busiest tokens,
        which are the ones the whole hypothesis is about.
        """
        rows, page_key, truncated = [], None, False
        for i in range(max_pages):
            p = {"fromBlock": hex(int(from_block)), "toBlock": hex(int(to_block)),
                 "contractAddresses": [contract], "category": ["erc20"],
                 "maxCount": "0x3e8", "withMetadata": True,
                 "excludeZeroValue": True, "order": "asc"}
            if page_key:
                p["pageKey"] = page_key
            d = await self._rpc(session, platform, "alchemy_getAssetTransfers", [p])
            if not d:
                break
            res = d.get("result") or {}
            batch = res.get("transfers") or []
            rows.extend(batch)
            page_key = res.get("pageKey")
            if not page_key or not batch:
                break
            if i == max_pages - 1:
                truncated = True
        if not rows:
            return pd.DataFrame(columns=TX_COLS + ["amount"])

        recs = []
        for t in rows:
            iso = (t.get("metadata") or {}).get("blockTimestamp")
            if not iso:
                continue
            try:
                ts = pd.Timestamp(iso).timestamp()
            except (ValueError, TypeError):
                continue
            recs.append({
                "blockNumber": int(t.get("blockNum", "0x0"), 16),
                "timeStamp": ts,
                "hash": t.get("hash", ""),
                "from": (t.get("from") or "").lower(),
                "to": (t.get("to") or "").lower(),
                "value": t.get("value") or 0.0,
                "tokenDecimal": np.nan,
                "amount": float(t.get("value") or 0.0),
            })
        df = pd.DataFrame(recs)
        if df.empty:
            return pd.DataFrame(columns=TX_COLS + ["amount"])
        df.attrs["truncated"] = truncated
        return df


async def alchemy_window(al: "Alchemy", session, platform: str, contract: str,
                         end_ts_ms: int, days: float,
                         use_cache: bool = True) -> pd.DataFrame:
    """
    Transfers over the `days` ending at `end_ts_ms`, via Alchemy.

    Block bounds come from a verified timestamp search, never a blocks-per-second
    estimate — see Alchemy.block_at. The window ENDS at the spike, so nothing
    after the decision point can leak into a feature.
    """
    tag = f"al_{int(end_ts_ms / 1000)}_{days}d"
    p = cache_path(platform, contract, tag)
    if use_cache and p.exists():
        try:
            return pd.read_parquet(p)
        except Exception:                                       # noqa: BLE001
            pass

    end_s = int(end_ts_ms / 1000)
    start_s = int(end_s - days * 86400)
    b1 = await al.block_at(session, platform, end_s)
    b0 = await al.block_at(session, platform, start_s)
    if b0 is None or b1 is None or b1 <= b0:
        return pd.DataFrame(columns=TX_COLS + ["amount"])

    df = await al.transfers(session, platform, contract, b0, b1)
    if not df.empty:
        df = df[(df["timeStamp"] >= start_s) & (df["timeStamp"] <= end_s)]
    if use_cache:
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            df.to_parquet(p, index=False)
        except Exception:                                       # noqa: BLE001
            pass
    return df


def alchemy_reachable(contracts: dict) -> dict[str, tuple[str, str]]:
    """{BASE: (platform, contract)}, preferring BSC — the chain Blockscout lacks."""
    out = {}
    for sym, v in contracts.items():
        plats = v.get("platforms") or {}
        for plat in ("binance-smart-chain", "ethereum", "base", "arbitrum-one"):
            if plats.get(plat):
                out[sym] = (plat, plats[plat].lower())
                break
    return out
