"""
Send one Telegram message with the alerter's credentials.

    ./.venv/bin/python -m live.notify "live app restarted"

Used by live/supervise.sh. TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID come from the
environment or .env via alerts.creds(); nothing is printed but ok/off/fail.
"""
from __future__ import annotations

import asyncio
import sys

import aiohttp

from .alerts import API, creds, esc


async def send(text: str) -> str:
    c = creds()
    if not c:
        return "off"
    tok, chat = c
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(API.format(tok=tok), json={"chat_id": chat, "text": text, "parse_mode": "HTML",
                                                        "disable_web_page_preview": True},
                              timeout=aiohttp.ClientTimeout(total=15)) as r:
                return "ok" if r.status == 200 else f"fail {r.status}"
    except Exception as e:                                      # noqa: BLE001
        return f"fail {type(e).__name__}"


def main() -> int:
    text = " ".join(sys.argv[1:]).strip()
    if not text:
        print("usage: python -m live.notify <text>"); return 2
    print(asyncio.run(send(f"<b>market-intel</b> {esc(text)}")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
