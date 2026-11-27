"""Alert sinks: console, JSONL file, generic webhook, Telegram."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import aiohttp

from .config import OUT_DIR

log = logging.getLogger("vss.alerts")


def _fmt(a: dict) -> str:
    ts = datetime.fromtimestamp(a["ts"] / 1000, tz=timezone.utc).strftime("%H:%M:%S")
    arrow = "▲" if a.get("ret_spike", 0) >= 0 else "▼"
    return (
        f"{ts}  {a['symbol']:<14} {arrow} "
        f"ma×{a['ma_ratio']:>7.1f}  prev×{a['prev_ratio']:>7.1f}  "
        f"${a['spike_quote_vol']:>10,.0f} (base ${a['base_ma']:>9,.0f})  "
        f"buy {a.get('taker_buy_share', 0) * 100:>4.0f}%  "
        f"px {a['price']:<12.8g} {a.get('ret_spike', 0) * 100:+.2f}%  "
        f"[{a.get('phase', 'live')} {a.get('elapsed_s', 0):>2.0f}s]"
    )


class ConsoleSink:
    def __init__(self, quiet: bool = False):
        self.quiet = quiet

    async def send(self, a: dict) -> None:
        if not self.quiet:
            print(_fmt(a), flush=True)


class JsonlSink:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or OUT_DIR / "live_alerts.jsonl")
        self.path.parent.mkdir(parents=True, exist_ok=True)

    async def send(self, a: dict) -> None:
        with self.path.open("a") as fh:
            fh.write(json.dumps(a, default=str) + "\n")


class WebhookSink:
    """POSTs the raw alert JSON — point it at your platform/api backend."""

    def __init__(self, url: str):
        self.url = url

    async def send(self, a: dict) -> None:
        try:
            async with aiohttp.ClientSession() as s:
                await s.post(self.url, json=a,
                             timeout=aiohttp.ClientTimeout(total=10))
        except Exception as e:                                  # noqa: BLE001
            log.warning("webhook failed: %s", e)


class TelegramSink:
    def __init__(self, token: str | None = None, chat_id: str | None = None):
        self.token = token or os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = chat_id or os.getenv("TELEGRAM_CHAT_ID", "")

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    async def send(self, a: dict) -> None:
        if not self.enabled:
            return
        text = (
            f"🚨 *VOLUME SPIKE* `{a['symbol']}`\n"
            f"ma×{a['ma_ratio']:.1f} · prev×{a['prev_ratio']:.1f}\n"
            f"spike ${a['spike_quote_vol']:,.0f} vs base ${a['base_ma']:,.0f}\n"
            f"taker buy {a.get('taker_buy_share', 0) * 100:.0f}% · "
            f"candle {a.get('ret_spike', 0) * 100:+.2f}%\n"
            f"price `{a['price']}`"
        )
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        try:
            async with aiohttp.ClientSession() as s:
                await s.post(url, json={
                    "chat_id": self.chat_id,
                    "text": text,
                    "parse_mode": "Markdown",
                }, timeout=aiohttp.ClientTimeout(total=10))
        except Exception as e:                                  # noqa: BLE001
            log.warning("telegram failed: %s", e)


class Fanout:
    def __init__(self, sinks: list):
        self.sinks = [s for s in sinks if s is not None]

    async def send(self, a: dict) -> None:
        await asyncio.gather(*(s.send(a) for s in self.sinks), return_exceptions=True)
