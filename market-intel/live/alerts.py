#!/usr/bin/env python3
"""
Telegram alerts for high-scoring spikes.

    TELEGRAM_BOT_TOKEN=...   in .env   (chmod 600, never committed)
    TELEGRAM_CHAT_ID=...     in .env

Nothing below 0.85 is sent. Everything at or above it is sent with the band
attached, because the three bands behave differently enough to warrant
different handling -- measured on 6,763 walk-forward spikes and replicated on
live data:

  0.95-1.00   mean peak 29.7%, median 21.4%; median 12.6h to the high,
              23% of them peak inside 4h
  0.90-0.95   mean peak 22.3%, median 17.6%; median 15.0h
  0.85-0.90   mean peak 25.6%, median 16.9%; median 16.0h

Two things this deliberately does NOT do.

It does not alert on bybit or okx. Their top quintile lands at or below their
own base rate -- there is no measured edge to act on, so an alert would be
noise wearing a score.

It does not alert twice for one event. A single spike commonly fires on three
exchanges within the same minute: CASHCAT scored 1.00 on okx, bybit and
hyperliquid for one 5.3% move. Alerts are keyed on the COIN inside a 30-minute
window, so the first venue to clear the bar sends and the rest are suppressed,
with the extra venues named in that one message.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path

import aiohttp
import pandas as pd

from .common import DB_PATH, _db_lock

log = logging.getLogger(__name__)

MIN_SCORE = 0.85
VENUES = ("binance",)          # alerts are Binance-only by request
DEDUP_MIN = 30
API = "https://api.telegram.org/bot{tok}/sendMessage"

# label, emoji, and what the research says to expect. Ordered high to low; the
# first band whose floor the score clears wins.
# Intensity rather than traffic-light: a red dot on a long signal reads as
# "bad" at a glance. Each row also carries that band's own history — median
# peak, median hours to the high, and the share that peak inside 4h — so the
# message states what this score has been worth before rather than forecasting
# this one.
BANDS = (
    (0.95, "TOP 5%", "\U0001F525", 21.4, 12.6, 23),
    (0.90, "HIGH",   "\u26A1",     17.6, 15.0, 17),
    (0.85, "WATCH",  "\U0001F441", 16.9, 16.0, 16),
)

SCHEMA = """
create table if not exists alerts(
  coin text, ts integer, sent_at integer, band text, venue text, symbol text,
  score real, primary key(coin, ts));
create index if not exists alerts_sent on alerts(sent_at);
"""


def band_for(score: float):
    """(name, icon, median_peak_pct, median_hours, pct_inside_4h) or None."""
    for b in BANDS:
        if score >= b[0]:
            return b[1:]
    return None


def _from_env(name: str) -> str:
    """Environment first, then .env — the same convention vss.chain.alchemy_key
    uses. Never hardcoded, never logged, never echoed."""
    v = os.environ.get(name, "").strip()
    if v:
        return v
    p = Path(__file__).resolve().parent.parent / ".env"
    if not p.exists():
        return ""
    for line in p.read_text().splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip()
    return ""


def creds() -> tuple[str, str] | None:
    tok, chat = _from_env("TELEGRAM_BOT_TOKEN"), _from_env("TELEGRAM_CHAT_ID")
    return (tok, chat) if tok and chat else None


def esc(s: str) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Alerter:
    """Registered as a spike hook; one instance per process."""

    def __init__(self, engine):
        self.e = engine
        with _db_lock:
            engine.db.executescript(SCHEMA)
            engine.db.commit()
        self.enabled = creds() is not None
        if not self.enabled:
            log.warning("telegram alerts OFF — set TELEGRAM_BOT_TOKEN and "
                        "TELEGRAM_CHAT_ID in .env to enable")

    # ---------------------------------------------------------------- data --
    def row(self, venue: str, symbol: str, ts: int):
        with _db_lock:
            r = self.e.db.execute(
                "select venue, symbol, coin, ts, pct_live, pct, score_big, r5, r1, qv, tier2 "
                "from spikes where venue=? and symbol=? and ts=?",
                (venue, symbol, ts)).fetchone()
        return dict(r) if r else None

    def recently_alerted(self, coin: str, ts: int) -> bool:
        lo = ts - DEDUP_MIN*60_000
        with _db_lock:
            n = self.e.db.execute(
                "select count(*) from alerts where coin=? and ts between ? and ?",
                (coin, lo, ts + DEDUP_MIN*60_000)).fetchone()[0]
        return n > 0

    def also_on(self, coin: str, ts: int, venue: str) -> list[str]:
        """Other venues that logged the same coin within the dedup window."""
        lo, hi = ts - DEDUP_MIN*60_000, ts + 60_000
        with _db_lock:
            rows = self.e.db.execute(
                "select distinct venue from spikes where coin=? and ts between ? and ? "
                "and venue != ?", (coin, lo, hi, venue)).fetchall()
        return sorted(r[0] for r in rows)

    def mark(self, coin: str, ts: int, band: str, venue: str, symbol: str, score: float):
        with _db_lock:
            self.e.db.execute(
                "insert or ignore into alerts(coin, ts, sent_at, band, venue, symbol, score) "
                "values(?,?,?,?,?,?,?)",
                (coin, ts, int(time.time()*1000), band, venue, symbol, score))
            self.e.db.commit()

    # --------------------------------------------------------------- send --
    def bar(self, venue: str, symbol: str, ts: int):
        """The spike minute's OHLC from the detector's live tail.

        The database cannot supply a price here: `entry` is the mid of the bar
        AFTER the spike, and that bar does not exist yet when this hook fires.
        COLS order is ts, open, high, low, close, volume, quote_volume."""
        try:
            b = self.e.detectors[venue].bars.minute(symbol, int(ts))
            if b and len(b) >= 5:
                return {"open": float(b[1]), "high": float(b[2]),
                        "low": float(b[3]), "close": float(b[4])}
        except Exception:                                       # noqa: BLE001
            pass
        return None

    @staticmethod
    def px(v) -> str:
        """Crypto prices run from 80,000 to 0.0000001, so fixed decimals are
        useless. Four significant figures, never scientific notation — nobody
        wants to read 3.985e-06 off a phone at speed."""
        if v is None or not (v == v) or v <= 0:
            return "-"
        if v >= 1000:
            return f"{v:,.2f}"
        if v >= 1:
            return f"{v:.4f}".rstrip("0").rstrip(".")
        import math
        dp = min(-int(math.floor(math.log10(v))) + 3, 12)
        return f"{v:.{dp}f}".rstrip("0")

    @classmethod
    def px_pair(cls, lo, hi) -> str:
        """Both ends of a range at the SAME precision. Formatting them
        independently gives 0.061 - 0.0638, where the ragged decimals read as
        a typo rather than a range."""
        if lo is None or hi is None or lo <= 0 or hi <= 0:
            return "-"
        import math
        dp = min(-int(math.floor(math.log10(min(lo, hi)))) + 3, 12) if min(lo, hi) < 1 else 4
        if min(lo, hi) >= 1000:
            dp = 2
        return f"{lo:,.{dp}f} - {hi:,.{dp}f}"

    @staticmethod
    def money(v) -> str:
        v = v or 0
        return f"${v/1e6:.1f}M" if v >= 1e6 else f"${v/1e3:.0f}K"

    def compose(self, r: dict, band: tuple, others: list[str]) -> str:
        """Built for a phone. The verdict on line one, the token large, the
        numbers in a monospace block so they align, and one line of what this
        band has been worth historically. Anything else is noise on a small
        screen at speed."""
        name, icon, med, hrs, fast = band
        score = r["pct_live"] if r["pct_live"] is not None else r["pct"]
        t = pd.Timestamp(r["ts"], unit="ms")
        b = self.bar(r["venue"], r["symbol"], r["ts"])
        line = [f"score     {score:.2f}"]
        if b:
            line.append(f"price     {self.px(b['close'])}")
            line.append(f"range     {self.px_pair(b['low'], b['high'])}")
            if b["open"] > 0:
                line.append(f"in bar    {(b['close']/b['open'] - 1)*100:+.1f}%")
        line += [
            f"volume    {self.money(r['qv'])}",
            f"ratio     {r['r5']:.0f}x / {r['r1']:.0f}x",
            f"spike     {t.strftime('%H:%M')} UTC",
        ]
        rows = "\n".join(line)
        out = [
            f"{icon} <b>{esc(name)}</b>",
            "",
            f"<b>{esc(r['coin'] or r['symbol'])}</b>   <code>{esc(r['symbol'])}</code>",
            f"<pre>{esc(rows)}</pre>",
            f"Band history: median peak <b>+{med}%</b>, high lands about "
            f"<b>{hrs}h</b> out, {fast}% inside 4h.",
        ]
        if others:
            out.append(f"\u2713 also spiking on {esc(', '.join(others))}")
        return "\n".join(out)

    async def send(self, text: str) -> bool:
        c = creds()
        if not c:
            return False
        tok, chat = c
        try:
            async with aiohttp.ClientSession() as s:
                async with s.post(API.format(tok=tok),
                                  json={"chat_id": chat, "text": text,
                                        "parse_mode": "HTML",
                                        "disable_web_page_preview": True},
                                  timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    if resp.status != 200:
                        body = (await resp.text())[:200]
                        log.warning("telegram send failed %s: %s", resp.status, body)
                        return False
            return True
        except Exception as e:                                  # noqa: BLE001
            log.warning("telegram send error: %s", e)
            return False

    # --------------------------------------------------------------- hook --
    async def on_spike(self, venue: str, symbol: str, ts: int) -> None:
        """Never raises: a broken alert must not take down the minute loop."""
        try:
            if venue not in VENUES:
                return
            r = self.row(venue, symbol, int(ts))
            if not r:
                return
            score = r["pct_live"] if r["pct_live"] is not None else r["pct"]
            if score is None or score < MIN_SCORE:
                return
            band = band_for(score)
            if band is None:
                return
            coin = r["coin"] or symbol
            if self.recently_alerted(coin, int(ts)):
                log.info("alert suppressed (duplicate within %dm): %s", DEDUP_MIN, coin)
                return
            # claim it BEFORE awaiting the network, so two venues firing in the
            # same minute cannot both pass the check and both send
            self.mark(coin, int(ts), band[0], venue, symbol, float(score))
            text = self.compose(r, band, self.also_on(coin, int(ts), venue))
            if self.enabled:
                ok = await self.send(text)
                log.info("ALERT %s %s %s score=%.3f sent=%s", band[0], venue, symbol, score, ok)
            else:
                log.info("ALERT (not sent, no creds) %s", text.replace("\n", " | "))
        except Exception:                                       # noqa: BLE001
            log.exception("alert hook failed")
