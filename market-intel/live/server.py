"""Local web page + JSON API for the live paper-trading view (http://localhost:8080)."""

from __future__ import annotations

import asyncio
import json
import os
import hmac
import base64
import logging
import re
from datetime import datetime, timezone
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _page_style import STYLE                                  # noqa: E402
from vss.config import DATA_DIR                                # noqa: E402

from .common import AFTER, DAY_MS, MIN, _db_lock, encode_chart, now_ms   # noqa: E402

log = logging.getLogger("live.server")
HERE = Path(__file__).resolve().parent
CHART_JS = (HERE.parent / "_chart_draw.js").read_text()


VENUES = ["binance", "bybit", "okx", "aster", "hyperliquid"]


BRIEFS: dict = {}
_briefs_mtime = 0.0


def load_briefs():
    """Reread only when the file changes; news_brief.py rewrites it per brief."""
    global BRIEFS, _briefs_mtime
    f = DATA_DIR / "news/briefs.json"
    try:
        m = f.stat().st_mtime
        if m != _briefs_mtime:
            BRIEFS = json.loads(f.read_text())
            _briefs_mtime = m
    except (OSError, ValueError):
        pass
    return BRIEFS


def day_rows(engine, n_days):
    start = (now_ms()//DAY_MS - (n_days - 1))*DAY_MS
    d0 = pd.Timestamp(start, unit="ms").strftime("%Y-%m-%d")
    load_briefs()
    with _db_lock:
        R = pd.read_sql("select * from spikes where date >= ? order by ts", engine.db, params=(d0,))
    days = []
    if R.empty:
        return days, R
    R["xv"] = R["xv"].apply(lambda x: json.loads(x) if x else None)
    for date, g in sorted(R.groupby("date"), key=lambda kv: kv[0], reverse=True):
        per = {}
        for v in VENUES:
            gv = g[g["venue"] == v]
            rows = []
            if len(gv):
                # EVERY token that qualified, ranked by PEAK AFTER — the day's
                # biggest movers first, not the biggest volume spikes. For a day
                # still running this is the peak so far, so the order keeps
                # changing until every row is 24 h old.
                rank = (gv.groupby("symbol")["max_gain"].max()
                          .sort_values(ascending=False, na_position="last"))
                for r_i, sym in enumerate(list(rank.index), 1):
                    sp = gv[gv["symbol"] == sym].sort_values("ts")
                    for k, (_, r) in enumerate(sp.iterrows(), 1):
                        rec = {c: (None if not isinstance(r[c], (dict, list)) and pd.isna(r[c]) else r[c])
                               for c in R.columns if c != "features"}
                        rec.update({"rank": r_i, "spike_no": k, "n_spikes": len(sp)})
                        b = BRIEFS.get(f"{r['symbol']}@{int(r['ts'])}")
                        # only the fields the chip needs; the full brief is
                        # fetched on demand so the days payload stays small
                        rec["news"] = (None if not b else
                                       {k2: b.get(k2) for k2 in
                                        ("cause", "confidence", "n_sources")})
                        rows.append(rec)
            per[v] = {"n_tokens": int(gv["symbol"].nunique()), "n_spikes": int(len(gv)), "rows": rows}
        days.append({"date": date, "venues": per})
    return days, R


# The raw feed is mostly noise for our purposes: tokenised equities, stock
# perps, fee notices. We trade crypto perps, so those are dropped outright.
EV_DROP = re.compile(
    r"\b(stock|equity|equities|bstocks|x-perp|tokenized|tokenised|nasdaq|"
    r"s&p|direxion|etf|fiat|p2p|card|pay|loan|vip|word of the day|quiz|"
    r"referral|championship|dual investment|maker fee|trading bots?)\b", re.I)
TICK = re.compile(r"\b([A-Z0-9]{2,12})\b")


# Dashboard work runs here, never on the event loop: the loop also carries every
# exchange websocket and the page, and movers() alone reads ~6 GB of the store --
# done inline it froze the whole app for 6-7 s on each News refresh.
UI_POOL = ThreadPoolExecutor(2, thread_name_prefix="ui")
MOVERS_TTL = 600_000
_MOVERS: dict = {}          # hours -> {"ts", "rows", "job"}


async def movers_cached(engine, hours):
    """The last movers for this window, at once; a stale one is refreshed in the
    background (the caller still gets the old rows). Only the first call waits."""
    c = _MOVERS.setdefault(hours, {"ts": 0, "rows": None, "job": None})
    if now_ms() - c["ts"] >= MOVERS_TTL and c["job"] is None:
        async def run():
            try:
                rows = await asyncio.get_running_loop().run_in_executor(UI_POOL, movers, engine, hours)
                c.update(ts=now_ms(), rows=rows)
            except Exception:                                   # noqa: BLE001
                log.exception("movers refresh failed")
            finally:
                c["job"] = None
        c["job"] = asyncio.ensure_future(run())
    if c["rows"] is None and c["job"] is not None:
        await asyncio.shield(c["job"])
    return c["rows"] or []


def movers(engine, hours=24, min_qv=2e6):
    """Every tracked symbol's move over the window, from the LIVE bars.

    The parquet store deliberately lags a day (binance_flush only writes bars
    older than yesterday), so reading it gives two-day-old movers. The running
    app holds the current day in memory, which is the only fresh source we have.
    Touches every symbol, so callers go through movers_cached().
    """
    out = []
    for venue, det in engine.detectors.items():
        if venue != "binance":
            continue
        end = now_ms()//MIN*MIN
        for sym in det.symbols:
            try:
                d = det.bars.get(sym, end - (hours*60 + 5)*MIN, end)
            except Exception:                                   # noqa: BLE001
                continue
            if len(d) < hours*30:          # need at least half the window
                continue
            cl = d.close.to_numpy(float)
            qv = float(d.quote_volume.sum())
            if qv < min_qv or not cl[0]:
                continue
            out.append({"coin": det.coin_of.get(sym, sym), "symbol": sym,
                        "ret": float(cl[-1]/cl[0] - 1),
                        "peak": float(d.high.max()/cl[0] - 1),
                        "low": float(d.low.min()/cl[0] - 1),
                        "qv": qv, "n": len(d)})
    out.sort(key=lambda r: -r["ret"])
    return out


EV_DATE = re.compile(
    r"(20\d\d-\d\d-\d\d)"
    r"|(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+20\d\d)"
    r"|((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+20\d\d)", re.I)


def title_date(t: str):
    """When the announcement says the thing HAPPENS. An exchange notice is
    published days before the listing, so the publish date is the wrong clock
    for an 'upcoming' list."""
    m = EV_DATE.search(t or "")
    if not m:
        return None
    raw = next(g for g in m.groups() if g)
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y",
                "%b %d %Y", "%B %d %Y"):
        try:
            return int(pd.Timestamp(datetime.strptime(raw, fmt), tz="UTC").timestamp()*1000)
        except ValueError:
            continue
    return None


def recent_events(engine, days=30, limit=150):
    """The announcement feed, all tokens. Free, always populated, and the only
    news layer with full coverage -- per-spike briefs never will have.

    Tickers are matched against the symbols we actually track, which finds far
    more than parenthesised-only extraction and cannot produce false coins."""
    f = DATA_DIR / "news/announcements.parquet"
    if not f.exists():
        return []
    universe = set()
    for d in engine.detectors.values():
        universe |= {d.coin_of.get(sym, sym) for sym in d.symbols}
    universe = {c for c in universe if c and len(c) >= 2}
    N = pd.read_parquet(f)
    cut = now_ms() - days*DAY_MS
    N = N[N.published_ts >= cut]
    N = N.drop_duplicates(["venue", "published_ts", "title"])
    N = N[~N.title.str.contains(EV_DROP, na=False)]
    out = []
    for _, r in N.sort_values("published_ts", ascending=False).iterrows():
        coins = sorted({w for w in TICK.findall(r.title or "") if w in universe})
        coin = r.coin if (r.coin in universe) else (coins[0] if coins else None)
        ed = title_date(r.title)
        out.append({"ts": int(r.published_ts), "event_ts": ed,
                    "venue": r.venue, "coin": coin,
                    "coins": coins, "type": r.event_type, "title": r.title,
                    "url": r.url, "known": bool(coin),
                    "upcoming": bool(ed and ed >= now_ms() - DAY_MS)})
        if len(out) >= limit:
            break
    # tokens we track first: an event on a coin we watch is the whole point
    out.sort(key=lambda e: (not e["known"], -e["ts"]))
    return out


def summary(R):
    """Calls, and what became of them, per exchange. Verdicts only 24 h after entry:
    worst before peak < -5% = miss, else peak after > +5% = hit, else flat."""
    out = {}
    for v in VENUES:
        part = R[R["venue"] == v]
        c = part[part["call"] == 1]
        done = c[c["final"] == 1]
        miss = done[done["worst_pre"] < -0.05]
        hit = done[(done["worst_pre"] >= -0.05) & (done["max_gain"] > 0.05)]
        flat = done[(done["worst_pre"] >= -0.05) & (done["max_gain"] <= 0.05)]
        out[v] = {"spikes": int(len(part)), "calls": int(len(c)), "hits": int(len(hit)),
                  "misses": int(len(miss)), "flat": int(len(flat)), "open": int(len(c) - len(done)),
                  "hit_rate": (len(hit)/len(done)) if len(done) else None,
                  "usd_24h": float(done["end_ret"].sum()*100) if len(done) else 0.0,
                  "tested": v == "binance"}
    return out


def agent_summary(engine, days=30):
    """Shadow agent v1 against three references on the same live alerts, from agent_log
    (written by live/agent_shadow.py): the +15/-15 bracket, the 15% trail alone (no cut) and
    the bracket + cut. Arms are compared on the positions where all four have resolved.
    Older rows without a logged bracket+cut fall back to deriving it from the agent's cut."""
    since = now_ms() - days*DAY_MS
    try:
        with _db_lock:
            L = pd.read_sql("select spike_id, symbol, spike_ts, t, action, p_stop, realized, theta, model, at "
                            "from agent_log where spike_ts >= ?", engine.db, params=(since,))
    except Exception:                                           # noqa: BLE001  (table not there yet)
        return {"days": days, "entered": 0}
    if L.empty:
        return {"days": days, "entered": 0}

    def ref(action, name):
        r = L[L.action == action].sort_values("at").drop_duplicates("spike_id")
        return r[["spike_id", "t", "realized"]].rename(columns={"t": f"t_{name}", "realized": name})

    term = L[L.action.isin(["trail_exit", "cut", "horizon"])].sort_values("at").drop_duplicates("spike_id")
    ent = L[L.action == "enter"][["spike_id", "symbol", "spike_ts", "theta", "model"]].drop_duplicates("spike_id")
    X = (ent.merge(term[["spike_id", "t", "action", "realized", "p_stop"]], on="spike_id", how="left")
            .merge(ref("bracket_ref", "bracket"), on="spike_id", how="left")
            .merge(ref("trail_ref", "trail"), on="spike_id", how="left")
            .merge(ref("cutb_ref", "cutb"), on="spike_id", how="left")
            .merge(ref("cut", "cut_real"), on="spike_id", how="left"))
    derived = X.cutb.isna() & X.bracket.notna()
    X.loc[derived, "cutb"] = np.where(X.t_cut_real[derived].notna() & (X.t_cut_real[derived] < X.t_bracket[derived]),
                                      X.cut_real[derived], X.bracket[derived])
    try:
        with _db_lock:
            T = pd.read_sql("select spike_id, taker_1h, crowded from agent_tags", engine.db)
    except Exception:                                           # noqa: BLE001  (no tags yet)
        T = pd.DataFrame(columns=["spike_id", "taker_1h", "crowded"])
    X = X.merge(T, on="spike_id", how="left")
    closed = X[X.realized.notna()]
    full = closed[closed.bracket.notna() & closed.trail.notna() & closed.cutb.notna()]

    def stats(v):
        v = pd.Series(v).dropna()
        if v.empty:
            return None
        return {"n": int(len(v)), "mean": float(v.mean()), "win": float((v > 0).mean()),
                "avg_loss": float(v[v < 0].mean()) if (v < 0).any() else 0.0,
                "worst": float(v.min()), "best": float(v.max())}

    def diff(a, b):
        d = (full[a] - full[b]).dropna()
        return None if d.empty else {"pp": float(d.mean()), "se": float(d.std(ddof=1)/np.sqrt(len(d))) if len(d) > 1 else None}

    nz = lambda v: None if pd.isna(v) else float(v)
    rows = [{"when": datetime.fromtimestamp(r.spike_ts/1000, timezone.utc).strftime("%m-%d %H:%M"), "symbol": r.symbol,
             "action": r.action, "t": int(r.t), "agent": float(r.realized),
             "bracket": nz(r.bracket), "trail": nz(r.trail), "cutb": nz(r.cutb)}
            for r in closed.sort_values("spike_ts", ascending=False).head(15).itertuples()]
    return {"days": days, "entered": int(len(X)), "closed": int(len(closed)), "open": int(X.realized.isna().sum()),
            "compared": int(len(full)), "cutb_derived": int(derived[full.index].sum()) if len(full) else 0,
            "theta": float(X.theta.iloc[0]) if X.theta.notna().any() else None,
            "model": str(X.model.iloc[0]) if X.model.notna().any() else None,
            "agent": stats(full.realized), "bracket": stats(full.bracket), "trail": stats(full.trail), "cutb": stats(full.cutb),
            "agent_vs_bracket": diff("realized", "bracket"), "trail_vs_bracket": diff("trail", "bracket"),
            "cutb_vs_bracket": diff("cutb", "bracket"), "agent_vs_trail": diff("realized", "trail"),
            "diff_pp": diff("realized", "bracket")["pp"] if len(full) else None,
            "exits": {k: int(v) for k, v in closed.action.value_counts().items()},
            "median_t": float(closed.t.median()) if len(closed) else None, "rows": rows,
            "crowd": {name: {"n": int(len(g)), **{k: (float(g[c].mean()) if len(g) else None)
                                                  for k, c in (("agent", "realized"), ("trail", "trail"), ("cutb", "cutb"), ("bracket", "bracket"))}}
                      for name, g in (("crowded", full[full.crowded == 1]), ("normal", full[full.crowded == 0]))},
            "untagged": int(full.crowded.isna().sum())}


async def off_loop(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(UI_POOL, fn, *args)


def make_app(engine):
    app = web.Application(middlewares=[guard])

    async def api_agent(req):
        n = clamp(req.query.get("days"), 30, 1, 365)
        text = await off_loop(lambda: json.dumps(agent_summary(engine, n), default=float))
        return web.Response(text=text, content_type="application/json")

    async def page(_):
        return web.Response(text=PAGE, content_type="text/html")

    async def api_days(req):
        n = clamp(req.query.get("days"), 10, 1, 60)
        def build():
            days, R = day_rows(engine, n)
            return json.dumps({"days": days, "summary": summary(R) if len(R) else {},
                               "status": status(engine), "now": now_ms()}, default=float)
        return web.Response(text=await off_loop(build), content_type="application/json")

    async def api_chart(req):
        try:
            venue, sym, ts = req.query.get("venue", "binance"), req.query["symbol"], int(req.query["ts"])
            det = engine.detectors[venue]
        except (KeyError, ValueError):
            return web.json_response(None, status=400)
        day0 = ts//DAY_MS*DAY_MS

        def build():
            with _db_lock:
                all_ts = [r[0] for r in engine.db.execute(
                    "select ts from spikes where venue=? and symbol=? and ts>=? and ts<?",
                    (venue, sym, day0, day0 + DAY_MS)).fetchall()]
            d = det.bars.get(sym, ts - 6*60*MIN, ts + (AFTER + 3)*MIN)
            sn = sorted(all_ts).index(ts) + 1 if ts in all_ts else None
            return json.dumps(encode_chart(d, ts, all_ts, sn))
        return web.Response(text=await off_loop(build), content_type="application/json")

    async def api_brief(req):
        """The full brief for one spike, fetched only when a row is opened."""
        load_briefs()
        return web.json_response(
            BRIEFS.get(f"{req.query.get('symbol')}@{req.query.get('ts')}"))

    async def api_briefs(_):
        return web.json_response(load_briefs())

    async def api_news(_):
        f = DATA_DIR / "news/daily.json"
        try:
            return web.json_response(json.loads(f.read_text()))
        except (OSError, ValueError):
            return web.json_response(None)

    async def api_catalysts(_):
        f = DATA_DIR / "news/catalysts.json"
        try:
            return web.json_response(json.loads(f.read_text()))
        except (OSError, ValueError):
            return web.json_response(None)

    async def api_movers(req):
        h = clamp(req.query.get("hours"), 24, 1, 168)
        rows = [dict(r) for r in await movers_cached(engine, h)]
        with _db_lock:
            spiked = {r[0] for r in engine.db.execute(
                "select distinct coin from spikes where ts >= ?",
                (now_ms() - h*3600*1000,)).fetchall() if r[0]}
        for r in rows:
            r["spiked"] = r["coin"] in spiked
        return web.json_response({"hours": h, "n": len(rows), "rows": rows})

    async def api_events(req):
        d = clamp(req.query.get("days"), 30, 1, 365)
        ev = await off_loop(recent_events, engine, d)
        # An event only means something if a spike FOLLOWED it, and soon. The
        # first version matched any spike within 30 days, which produced +300h
        # "links" that are pure coincidence -- newly listed tokens spike for
        # weeks. Only a spike inside FOLLOW_H of the announcement counts.
        FOLLOW_H = 48
        with _db_lock:
            rows = engine.db.execute(
                "select coin, ts, max_gain from spikes where ts >= ? and coin is not null",
                (now_ms() - (d + 2)*DAY_MS,)).fetchall()
        by_coin: dict = {}
        for coin, ts, mg in rows:
            by_coin.setdefault(coin, []).append((ts, mg))
        for e in ev:
            e["spiked"] = False
            e["after"] = None
            hits = [(ts, mg) for ts, mg in by_coin.get(e["coin"] or "", [])
                    if 0 <= ts - e["ts"] <= FOLLOW_H*3600*1000]
            if hits:
                best = max(hits, key=lambda x: (x[1] if x[1] is not None else -9))
                e["spiked"] = True
                e["after"] = {"n": len(hits),
                              "hours": round((best[0] - e["ts"])/3.6e6, 1),
                              "peak": best[1]}
        # The exchange feed is structurally retrospective: of 145 rows only 4
        # carry a future date and all four are housekeeping (margin tiers,
        # pair removals). The genuinely useful forward events are the
        # researched ones, so Events shows BOTH, labelled by origin -- otherwise
        # the tab that is supposed to say "what is coming" says almost nothing.
        try:
            cat = json.loads((DATA_DIR / "news/catalysts.json").read_text())
            for c in cat.get("items", []):
                when = int(pd.Timestamp(c["when"], tz="UTC").timestamp()*1000)
                ev.append({"ts": when, "event_ts": when, "venue": "research",
                           "coin": c.get("coin"), "coins": [], "type": c.get("type"),
                           "title": c.get("what", ""), "url": c.get("url"),
                           "known": True, "spiked": False, "after": None,
                           "upcoming": when >= now_ms() - DAY_MS,
                           "confidence": c.get("confidence", "probable")})
        except (OSError, ValueError, KeyError):
            pass
        # upcoming first, soonest first; then what already happened, newest first
        ev.sort(key=lambda e: (not e["upcoming"],
                               e["event_ts"] if e["upcoming"] else -e["ts"]))
        return web.json_response(ev)

    async def api_scoreboard(req):
        n = clamp(req.query.get("days"), 60, 1, 365)
        return web.json_response(await off_loop(scoreboard, engine, n))

    async def api_status(_):
        return web.json_response(status(engine))

    app.add_routes([web.get("/", page), web.get("/api/days", api_days), web.get("/api/agent", api_agent),
                    web.get("/api/chart", api_chart), web.get("/api/status", api_status),
                    web.get("/api/brief", api_brief),
                    web.get("/api/events", api_events),
                    web.get("/api/briefs", api_briefs),
                    web.get("/api/movers", api_movers),
                    web.get("/api/catalysts", api_catalysts),
                    web.get("/api/news", api_news),
                    web.get("/api/scoreboard", api_scoreboard)])
    return app


# Does a high score actually mean anything? The honest way to read that is not
# to scan rows -- one spike fires on three exchanges, so the same failure is on
# screen three times -- but to settle it on CLOSED 24h windows, one row per
# event. Bands are cumulative from the bottom so each line answers "if I only
# took rows at or above this, what would I have got".
BANDS = ((0.0, "all"), (0.50, ">=0.50"), (0.80, ">=0.80"),
         (0.90, ">=0.90"), (0.95, ">=0.95"), (0.99, ">=0.99"))


def scoreboard(engine, days=60):
    lo = pd.Timestamp(now_ms(), unit="ms") - pd.Timedelta(days=days)
    with _db_lock:
        R = pd.read_sql(
            "select venue, symbol, coin, ts, pct, pct_live, score_big, max_gain, worst_pre "
            "from spikes where final = 1 and max_gain is not null "
            "and (pct_live is not null or pct is not null) and date >= ? order by ts",
            engine.db, params=(lo.strftime("%Y-%m-%d"),))
    if R.empty:
        return {"n": 0, "bands": [], "days": days}
    R["p"] = R["pct_live"].fillna(R["pct"])
    # one row per token-event: same coin, within 30 minutes, any venue
    R["base"] = R["coin"].fillna(R["symbol"])
    R["ev"] = R.groupby("base")["ts"].transform(
        lambda t: (t.diff().fillna(1e18) > 30*60*1000).cumsum())
    E = (R.sort_values("p", ascending=False)
           .groupby([R["base"], R["ev"]], as_index=False).first())
    out = []
    for cut, name in BANDS:
        x = E[E["p"] >= cut]
        if len(x) < 5:
            continue
        out.append({"band": name, "n": int(len(x)),
                    "hit10": float((x.max_gain >= 0.10).mean()),
                    "hit20": float((x.max_gain >= 0.20).mean()),
                    "med": float(x.max_gain.median())})
    # Per venue, on that venue's OWN rows and NOT deduplicated -- the question
    # here is "are this exchange's scores worth anything", so a spike that also
    # fired elsewhere still counts once for each exchange that scored it.
    # Lift varies a lot by exchange: ~2.4x on aster, ~1.5x on hyperliquid and
    # binance, while bybit sits at its own base rate (0.96x). okx has too few
    # rows to call either way -- its top quintile is 20 rows.
    ven = []
    for v, g in R[R.score_big.notna()].groupby("venue"):
        if len(g) < 25:
            continue
        k = max(int(round(len(g)*0.20)), 1)
        # ranked on the RAW score, not the percentile. The percentile is taken
        # against a trailing cross-venue reference that moves day to day, so
        # picking a venue's top quintile by it mixes days with different
        # references and reshuffles the order. The raw score needs no reference.
        top = g.nlargest(k, "score_big")
        base = float((g.max_gain >= 0.10).mean())
        hit = float((top.max_gain >= 0.10).mean())
        ven.append({"venue": v, "n": int(len(g)), "base": base, "top20": hit,
                    "lift": (hit/base) if base > 0 else None})
    ven.sort(key=lambda r: -(r["lift"] or 0))
    return {"n": int(len(E)), "rows": int(len(R)), "days": days,
            "bands": out, "venues": ven}


def clamp(raw, default: int, lo: int, hi: int) -> int:
    """Query integers are user input. Unbounded, `days=100000` walks the whole
    database and builds a payload to match; non-numeric input raised a 500.
    Both matter once the port is reachable from outside the machine."""
    try:
        return max(lo, min(hi, int(raw)))
    except (TypeError, ValueError):
        return default


def dash_password() -> str:
    """Shared password for remote viewers, from .env. Same convention as the
    other secrets: never hardcoded, never logged."""
    v = os.environ.get("DASH_PASSWORD", "").strip()
    if v:
        return v
    f = Path(__file__).resolve().parent.parent / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            if line.startswith("DASH_PASSWORD="):
                return line.split("=", 1)[1].strip()
    return ""


def is_local(request) -> bool:
    """True only for traffic that reached this process directly from this
    machine or its LAN.

    The socket address is NOT sufficient. A tunnel (cloudflared, ngrok, any
    reverse proxy) connects to 127.0.0.1, so `request.remote` is loopback for
    every visitor on the internet — which let the first version of this guard
    serve the dashboard publicly with no password at all. Any request carrying
    proxy headers is therefore treated as remote, whatever its socket says.

    A local client spoofing those headers only makes the check stricter, so
    the failure direction is safe.
    """
    if (request.headers.get("CF-Connecting-IP")
            or request.headers.get("X-Forwarded-For")
            or request.headers.get("CF-Ray")
            or request.headers.get("X-Real-IP")):
        return False
    host = request.remote or ""
    return (host.startswith("127.") or host == "::1" or host.startswith("10.")
            or host.startswith("192.168.") or host == "localhost"
            or any(host.startswith(f"172.{i}.") for i in range(16, 32)))


@web.middleware
async def guard(request, handler):
    """Local traffic is untouched, so nothing about working on this machine
    changes. Anything arriving from outside must present the shared password.

    If no password is configured the remote answer is 503, never the page: a
    dashboard that quietly serves itself to the whole internet because a
    variable was unset is the failure worth engineering against."""
    if is_local(request):
        return await handler(request)
    pw = dash_password()
    if not pw:
        return web.Response(status=503, text="remote access not configured")
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Basic "):
        try:
            raw = base64.b64decode(auth[6:]).decode("utf-8", "replace")
            if hmac.compare_digest(raw.split(":", 1)[-1], pw):
                return await handler(request)
        except Exception:                                       # noqa: BLE001
            pass
    return web.Response(status=401, text="authentication required",
                        headers={"WWW-Authenticate": 'Basic realm="market-intel"'})


def status(engine):
    st = dict(engine.status)
    last = st.get("binance_last_msg")
    st["binance_live"] = bool(last and time.time() - last < 20)
    st["ws_up"] = sum(1 for k, v in st.items() if k.startswith("binance_ws_") and isinstance(v, dict) and v.get("up"))
    st["ws_total"] = sum(1 for k in st if k.startswith("binance_ws_"))
    st["symbols"] = {v: len(d.symbols) for v, d in engine.detectors.items()}
    st["ready"] = {v: d.ready for v, d in engine.detectors.items()}
    # Several model families share engine.models, keyed "<family>:<month>"; the
    # +5% classifier alone uses a bare month. Excluding families one prefix at a
    # time has now gone wrong twice -- first "big:", then "hl:" -- so select the
    # classifier by the shape of its key instead of by listing what it is not.
    clf = sorted(k for k in engine.models if ":" not in k)
    big = sorted(k for k in engine.models if k.startswith("big:"))
    hl = sorted(k for k in engine.models if k.startswith("hl:"))
    if clf:
        from .engine import cutoff
        st["model"] = {"month": clf[-1], "threshold": cutoff()}
    if hl and engine.models[hl[-1]] is not None:
        h = engine.models[hl[-1]]
        # shadow: scored and stored on hyperliquid, feeding no decision
        st["shadow_hl"] = {"month": h["month"], "n": h["n"], "days": h["days"],
                           "features": len(h["features"]),
                           "version": h["version"]}
    if big:
        b = engine.models[big[-1]]
        st["size_model"] = {"month": b["month"], "thr_flow": b["thr_flow"],
                            "thr_big": b["thr_big"], "big_q": b["big_q"],
                            "oof_rows": b["oof_rows"]}
    st["venues_live"] = {k.replace("venue_", ""): time.time() - v["last"] < 120
                         for k, v in st.items() if k.startswith("venue_")}
    return {k: v for k, v in st.items() if not k.startswith(("binance_ws_", "venue_"))}


EXTRA_CSS = """
tr.row.t100 td{background:color-mix(in srgb,var(--up) 10%,var(--surface))}
tr.row.t100 td:first-child{box-shadow:inset 3px 0 0 var(--up)}
tr.row.t50 td:first-child{box-shadow:inset 3px 0 0 var(--hair)}
tr.row.pred td{background:var(--pred-sf)}
tr.row.pred td:first-child{box-shadow:inset 3px 0 0 var(--pred)}
tr.row.on td{background:var(--spike-sf)}
.tier{font-family:"JetBrains Mono",monospace;font-size:9.5px;border-radius:3px;padding:1px 4px;margin-left:5px}
.tier-100{color:var(--up);background:color-mix(in srgb,var(--up) 16%,transparent)}
.tier-50{color:var(--ink3);background:var(--surface2)}
#board{margin:0 0 14px}
#board table{border-collapse:collapse;font-size:12px}
#board th,#board td{padding:3px 12px 3px 0;text-align:right;white-space:nowrap}
#board th:first-child,#board td:first-child{text-align:left}
#board th{color:var(--ink3);font-weight:500}
#board .bnum{font-family:"JetBrains Mono",monospace}
#board .thin{color:var(--ink3)}
#board .noskill{font-size:9.5px;border-radius:3px;padding:1px 5px;margin-left:5px;color:var(--ink3);background:var(--surface2)}
#agent{margin:0 0 14px}
#agent table{border-collapse:collapse;font-size:12px}
#agent th,#agent td{padding:3px 12px 3px 0;text-align:right;white-space:nowrap}
#agent th:first-child,#agent td:first-child,#agent td.lft{text-align:left}
#agent th{color:var(--ink3);font-weight:500}
#agent .bnum{font-family:"JetBrains Mono",monospace}
#agent .thin{color:var(--ink3)}
#agent details{margin-top:6px} #agent summary{cursor:pointer;font-size:12px}
#board h3{font-size:12px;margin:0 0 5px;font-weight:600}
#board .bhint{color:var(--ink3);font-size:11px;margin:5px 0 0;max-width:62em;line-height:1.5}
.xvb{font-family:"JetBrains Mono",monospace;font-size:9.5px;border-radius:3px;padding:1px 4px;margin-left:4px;color:var(--ink3);background:var(--surface2);opacity:.85}
.call-open{color:var(--ink2);background:var(--surface2)}
tr.row.big{background:color-mix(in srgb,var(--pred) 22%,transparent)}
.tiermark{margin-left:.35em;font-size:.9em}
.tiermark.big{color:var(--pred)}
.tiermark.flow{color:var(--ink2)}
.wrap{max-width:min(2200px,97vw)}
/* prose, legend, status and the stat tiles read best at the old width, centred;
   only the day tables get the full window */
.wrap > :not(#days){max-width:1060px;margin-left:auto;margin-right:auto}
section.week .tscroll{width:100%}
body.hide-xtra .xtra{display:none}
td.rd{white-space:nowrap}
td.rd i{opacity:.35;font-style:normal;padding:0 .15em}
td.predp i{opacity:.45;font-style:normal;padding:0 .1em}
td.s7big{color:var(--fg);background:color-mix(in srgb,var(--pred) 14%,transparent)}
td.pk7big{font-weight:600}
th.g7s,td.g7s{border-left:2px solid var(--hair)}
th.g24e,td.g24e,th.g7e,td.g7e{border-right:2px solid var(--hair)}
td .d7{display:block;font-style:normal;font-size:.76em;opacity:.55}
td.s7big .s7m{color:var(--pred);opacity:1;font-style:normal}
.colbtn{font:inherit;font-size:.82em;color:var(--ink2);background:var(--surface2);
  border:1px solid var(--hair);border-radius:6px;padding:.15em .6em;cursor:pointer}
.colbtn:hover{color:var(--ink)}
section.week table{font-size:.94em}
section.week th,section.week td{padding-left:.5em;padding-right:.5em}
#newsbox{margin:18px 0 8px;border:1px solid var(--hair);border-radius:10px;
  background:var(--surface);overflow:hidden}
.nbhead{display:flex;align-items:center;gap:12px;padding:10px 14px;border-bottom:1px solid var(--hair)}
.nbhead h2{margin:0;font-size:1.05em}
.nbtabs{display:flex;gap:6px}
.nbtab{font:inherit;font-size:.85em;padding:.2em .7em;border-radius:6px;cursor:pointer;
  border:1px solid var(--hair);background:var(--surface2);color:var(--ink2)}
.nbtab.on{color:var(--fg);border-color:var(--pred)}
.nbfilt{margin-left:auto;display:flex;gap:6px;flex-wrap:wrap}
.nbchip{font-size:.78em;padding:.12em .5em;border-radius:5px;border:1px solid var(--hair);
  color:var(--ink2);cursor:pointer;user-select:none}
.nbchip.on{color:var(--fg);border-color:var(--pred);background:var(--pred-sf)}
#nbbody{max-height:440px;overflow:auto}
.empty{padding:18px 16px;color:var(--ink2)}
.empty p{margin:.4em 0 0}
.nitem{display:flex;gap:16px;align-items:flex-start;padding:11px 16px;
  border-bottom:1px solid var(--hair)}
.nitem:last-child{border-bottom:0}
.nitem:hover{background:var(--surface2)}
.nmain{flex:1 1 auto;min-width:0}
.nhead{display:block;font-size:1.01em;font-weight:600;color:var(--fg);
  text-decoration:none;line-height:1.35}
.nhead:hover{text-decoration:underline}
.nwhy{margin:.25em 0 0;color:var(--ink2);font-size:.9em;line-height:1.45}
.nmeta{flex:0 0 auto;display:flex;flex-direction:column;align-items:flex-end;gap:5px;
  min-width:170px}
.ncoins{display:flex;gap:4px;flex-wrap:wrap;justify-content:flex-end}
.cchip{font-size:.76em;font-weight:600;padding:.1em .42em;border-radius:5px;
  background:var(--surface2);border:1px solid var(--hair);color:var(--ink)}
.nsrc{display:flex;gap:4px;flex-wrap:wrap;justify-content:flex-end}
.src{font-size:.74em;color:var(--ink2);border-bottom:1px dotted var(--hair);
  text-decoration:none}
.src.more{border:0}
.conf{font-size:.72em;padding:.08em .4em;border-radius:4px;border:1px solid var(--hair)}
.conf.ok{color:var(--pred);border-color:var(--pred)}
.conf.weak{color:var(--ink2);border-style:dashed}
.mvcols{display:grid;grid-template-columns:1fr 1fr;gap:0}
.mvcols > div + div{border-left:1px solid var(--hair)}
.mvrow{display:grid;grid-template-columns:96px 1fr 62px 58px;gap:8px;align-items:center;
  padding:5px 14px;font-size:.9em}
.mvrow.hit{background:color-mix(in srgb,var(--pred) 9%,transparent)}
.mvrow .bar{height:6px;background:var(--surface2);border-radius:3px;overflow:hidden}
.mvrow .bar i{display:block;height:100%}
.mvrow .bar i.up{background:var(--up)} .mvrow .bar i.dn{background:var(--dn)}
.mvrow .mvv{text-align:right}
.catrow{display:grid;grid-template-columns:76px 84px 1fr 130px;gap:10px;align-items:baseline;
  padding:7px 16px;border-bottom:1px solid var(--hair);font-size:.92em}
.catrow:last-child{border-bottom:0}
.cwhat{line-height:1.4}
@media(max-width:900px){.mvcols{grid-template-columns:1fr}
  .nitem{flex-direction:column;gap:6px}.nmeta{flex-direction:row;align-items:center}}
.evrow{display:grid;grid-template-columns:96px 74px 64px 1fr;gap:10px;align-items:baseline;
  padding:6px 14px;border-bottom:1px solid var(--hair);font-size:.9em}
.evrow:last-child{border-bottom:0}
.evrow.hit{background:color-mix(in srgb,var(--pred) 9%,transparent)}
.evrow.mv{grid-template-columns:120px 72px 1fr 80px}
.evrow.cat{grid-template-columns:90px 90px 90px 1fr}
.evrow .up{color:var(--up)} .evrow .dn{color:var(--dn)}
.mvhead{padding:6px 14px;font-size:.8em;letter-spacing:.06em;text-transform:uppercase;
  color:var(--ink2);background:var(--surface2);border-bottom:1px solid var(--hair)}
.evrow .evt{color:var(--ink2);font-size:.86em}
.evt .via{display:block;font-style:normal;font-size:.82em;opacity:.65}
.evrow a{color:inherit;text-decoration:none}
.evrow a:hover{text-decoration:underline}
.evcoin{font-weight:600}
.evcoin .spk{color:var(--pred);font-size:.8em;margin-left:.3em}
.evafter{display:block;color:var(--pred);font-size:.84em;margin-top:.1em}
.nw{font-size:.82em;padding:.1em .45em;border-radius:5px;border:1px solid transparent}
.nw-hi{background:var(--pred-sf);border-color:var(--pred);color:var(--fg)}
.nw-mid{border-color:var(--hair);color:var(--ink)}
.nw-lo{border-style:dashed;border-color:var(--hair);color:var(--ink2)}
.nw-nil{color:var(--ink2)}
.nw-none{opacity:.45}
.panel{display:flex;gap:16px;align-items:flex-start}
.panel .chart{flex:1 1 60%;min-width:0}
.brief{flex:1 1 40%;min-width:280px;max-width:560px;font-size:.92em;line-height:1.5}
.brief.none{color:var(--ink2)}
.bhead{display:flex;gap:.5em;align-items:center;margin-bottom:.5em}
.btldr{margin:.2em 0 .6em}
.btime,.bcon{margin:.4em 0;color:var(--ink2);font-size:.95em}
.bcon{border-left:2px solid var(--hair);padding-left:.6em}
.blinks{display:flex;flex-wrap:wrap;gap:.4em;margin-top:.6em}
.blinks a{font-size:.85em;color:var(--ink2);text-decoration:none;border-bottom:1px dotted var(--hair)}
.blinks a:hover{color:var(--fg)}
@media(max-width:1100px){.panel{flex-direction:column}.brief{max-width:none}}
th.sortable{cursor:pointer;user-select:none}
th.sortable:hover{color:var(--ink)}
th.sorted{color:var(--ink)}
th.sorted::after{content:' \2193';font-size:.85em}
th.sorted[data-dir="asc"]::after{content:' \2191'}
.livebit{font-size:9.5px;color:var(--ink3);margin-left:4px}
.livebit.gappy{color:var(--warn,#d08c3c);border-bottom:1px dotted currentColor;cursor:help}
.floormark{color:var(--warn,#d08c3c);margin-left:4px;cursor:help;font-size:10px}
.openmark{color:var(--accent,#2a78d6);margin-left:5px;cursor:help;font-size:10.5px;white-space:nowrap;opacity:.9}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;vertical-align:middle}
.dot.on{background:var(--ok)} .dot.off{background:var(--bad)}
.statusline{font-family:"JetBrains Mono",monospace;font-size:12px;color:var(--ink2);margin:10px 0 0}
.vtabs{display:flex;flex-wrap:wrap;gap:6px;margin-left:auto;margin-right:10px}
.vtab{font-family:"JetBrains Mono",monospace;font-size:11.5px;color:var(--ink2);background:var(--surface2);
 border:1px solid var(--hair);border-radius:4px;padding:3px 10px;cursor:pointer}
.vtab span{color:var(--ink3);margin-left:4px}
.vtab:hover{border-color:var(--ink3)}
.vtab.on{color:var(--ink);background:color-mix(in srgb,var(--spike) 22%,var(--surface2));border-color:var(--spike)}
.vtab.on span{color:var(--ink2)}
tr.row.pred-ut td:first-child{box-shadow:inset 3px 0 0 color-mix(in srgb,var(--pred) 55%,transparent)}
tr.row.pred-ut td{background:color-mix(in srgb,var(--pred-sf) 60%,var(--surface))}
.untested{font-family:"JetBrains Mono",monospace;font-size:9px;color:var(--warn);background:var(--warn-sf);border-radius:3px;padding:0 4px;margin-left:4px}
.bf{font-family:"JetBrains Mono",monospace;font-size:9.5px;color:var(--warn);background:var(--warn-sf);border-radius:3px;padding:1px 5px;margin-left:8px}
"""

APP_JS = r"""
function v(n){ return getComputedStyle(document.body).getPropertyValue(n).trim(); }
const $ = s => document.querySelector(s);
const pc = (x,d=1) => x==null ? '—' : (x*100>=0?'+':'') + (x*100).toFixed(d) + '%';
const usd = x => x==null ? '—' : x>=1e6 ? '$'+(x/1e6).toFixed(1)+'M' : '$'+(x/1e3).toFixed(1)+'K';
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function cls(x){ return x==null||x===0 ? '' : (x>0?'up':'dn'); }
function sev(x){ if(x==null) return '<span class="sev">—</span>';
  const k = x>-0.03?'ok':(x>=-0.05?'warn':'bad'), g = x>-0.03?'○':(x>=-0.05?'◐':'●');
  return `<span class="sev sev-${k}"><i>${g}</i>${pc(x)}</span>`; }
function dir(x){ if(x==null) return '<span class="dir">—</span>';
  return `<span class="dir dir-${x>0?'up':'dn'}"><i>${x>0?'▲':'▼'}</i>${pc(x)}</span>`; }
const VNAME = {binance:'Binance', bybit:'Bybit', okx:'OKX', aster:'Aster', hyperliquid:'Hyperliquid'};
const VSHORT = {binance:'Bn', bybit:'By', okx:'OK', aster:'As', hyperliquid:'Hy'};
const VORDER = ['binance','bybit','okx','aster','hyperliquid'];
function xvCells(x, venue){
  if(!x) return '<td class="n xtra"><span class="q">pending</span></td><td class="t xtra"><span class="q">—</span></td><td class="n xtra">—</td>';
  const sp=new Set(x.spiked_on||[]), rx=new Set(x.reacted_on||[]), li=new Set(x.listed||[]), na=new Set(x.unavailable||[]);
  const chips = VORDER.filter(k => k!==venue).map(k => {
    const l = VSHORT[k]; let g,c,t;
    if(!li.has(k)){g='·';c='xv-none';t='not listed';}
    else if(na.has(k)){g='–';c='xv-none';t='no data for that minute';}
    else if(sp.has(k)){g='●';c='xv-spk';t='also spiked';}
    else if(rx.has(k)){g='◐';c='xv-rx';t='volume reacted';}
    else {g='○';c='xv-quiet';t='listed, quiet';}
    return `<span class="xv ${c}" title="${VNAME[k]}: ${t}">${l}<i>${g}</i></span>`; }).join('');
  const L = x.leader;
  const lead = !L ? '—' : L==='same minute' ? 'same minute' : L==='no clear move' ? '<span class="q">move &lt; 1%</span>'
    : L===venue ? `<b>${VNAME[L]}</b>` : `<b>${esc(L.split('+').map(z=>VNAME[z]||z).join(' + '))}</b> ${x.lead_min}m early`;
  const sh = x.share==null ? '—' : Math.round(x.share*100)+'%';
  return `<td class="n xvcell xtra">${chips}</td><td class="t xtra">${lead}</td><td class="n xtra">${sh}</td>`;
}
function callCell(r){
  if(r.score==null) return '<td class="n"><span class="q" title="not enough history to score">n/a</span></td>';
  if(!r.call) return `<td class="n"><span class="q">— ${Math.round(r.score*100)}</span></td>`;
  // live until 24 h after entry; then: worst before peak < -5% = miss,
  // peak after > +5% = hit, neither = flat
  let m;
  if(!r.final) m='<span class="call call-open" title="updating until 24 h after entry">⏳ live</span>';
  else if(r.worst_pre!=null && r.worst_pre < -0.05) m='<span class="call call-miss" title="worst before peak below -5%">✗ miss</span>';
  else if(r.max_gain!=null && r.max_gain > 0.05) m='<span class="call call-hit">✓ hit</span>';
  else m='<span class="call call-open" title="peak not above +5%, worst before peak not below -5%">– flat</span>';
  const ut = r.untested ? '<span class="untested" title="the model was trained and measured on Binance only; on this exchange its accuracy is unknown">untested</span>' : '';
  return `<td class="n">${m}${ut}<span class="q"> ${Math.round(r.score*100)}</span></td>`;
}
function scoreCell(r){
  /* Shown: the percentile against the LAST 30 DAYS OF LIVE SCORES. The
     percentile that ships with the model is measured on its training months,
     where scores ran hotter -- against it only 0.5% of live rows clear 0.99
     instead of 1%, which starved the top band and made it read as noise.
     r.pct is kept underneath because the 0.95 tier is frozen for a forward
     test; it is what the ★/● marks still come from, and it shows on hover. */
  const v = r.pct_live!=null ? r.pct_live : r.pct;
  if(v==null) return '<td class="n"><span class="q" title="not enough history to score">—</span></td>';
  const mark = r.tier2==='big' ? '<span class="tiermark big" title="monster watch: top 1% of the size model, about one every five days">\u2605</span>'
             : r.tier2==='flow' ? '<span class="tiermark flow" title="everyday tier: above the budget threshold, up to 3 a day">\u25CF</span>' : '';
  const t = r.pct_live!=null && r.pct!=null
    ? ` title="${v.toFixed(3)} against the last 30 days of live scores; ${r.pct.toFixed(3)} against the model's training months"` : '';
  return `<td class="n predp"${t}>${v.toFixed(2)}${mark}</td>`;
}
/* The chip answers "is there anything to read" without opening the row.
   Three states that must never be confused: a found cause, researched-and-
   nothing-found, and NOT YET RESEARCHED. Only the tier rows get a brief, so
   most rows are the third -- showing them as "no news" would read absence of
   effort as absence of news. */
const CAUSE_LABEL = {listing:'listing', airdrop:'airdrop', exchange_activity:'activity',
  partnership:'partner', product:'product', funding:'funding', unlock:'unlock',
  exploit:'exploit', delisting:'delist', macro:'macro', squeeze:'squeeze'};
function newsCell(r){
  const n = r.news;
  if(!n) return '<td class="n"><span class="q nw-none" title="not researched yet">—</span></td>';
  if(n.cause === 'none_found')
    return '<td class="n"><span class="nw nw-nil" title="researched, no dated cause found that precedes the spike">none</span></td>';
  const lab = CAUSE_LABEL[n.cause] || n.cause;
  const c = n.confidence === 'confirmed' ? 'nw-hi'
          : n.confidence === 'probable' ? 'nw-mid' : 'nw-lo';
  return `<td class="n"><span class="nw ${c}" title="${esc(n.cause)} · ${esc(n.confidence)} · ${n.n_sources} sources — click the row to read it">${esc(lab)}</span></td>`;
}
/* Two scores side by side, deliberately not merged: the 24h one is frozen for
   the forward test, the 7d one is the candidate. Whichever actually calls the
   runners should win on live data, not on a backtest. */
function pk7Cell(r){
  if(r.peak_7d == null) return '<td class="n"><span class="q">—</span></td>';
  const open = !r.final_7d, big = r.peak_7d >= 0.20;
  // an open window still shows the peak SO FAR, marked, rather than a blank
  return `<td class="n ${cls(r.peak_7d)}${big?' pk7big':''}" title="${open?'peak so far, window still open':'peak within 7 days'} · peaked day ${(r.tpeak_7d||0).toFixed(1)}">${pc(r.peak_7d)}<i class="d7">d${(r.tpeak_7d||0).toFixed(1)}${open?'…':''}</i></td>`;
}
function score7Cell(r){
  if(r.pct_7d == null) return '<td class="n g7s"><span class="q">—</span></td>';
  const big = r.tier_7d === 'big';
  return `<td class="n predp g7s${big?' s7big':''}" title="7-day target${big?' · top 5%':''}">${(r.pct7_live!=null?r.pct7_live:r.pct_7d).toFixed(2)}${big?'<i class="s7m">★</i>':''}</td>`;
}
function predCell(r){
  if(r.score_big==null) return '<td class="n"><span class="q">—</span></td>';
  const mean = (Math.expm1(r.score_big)*100).toFixed(1);
  if(r.pred_lo==null || r.pred_hi==null)
    return `<td class="n predp" title="expected peak">+${mean}%</td>`;
  const lo = (Math.expm1(r.pred_lo)*100).toFixed(0), hi = (Math.expm1(r.pred_hi)*100).toFixed(0);
  return `<td class="n predp" title="middle half of outcomes the model expects for a spike like this (25th–75th percentile); expected value +${mean}%">+${lo}<i>…</i>${hi}%</td>`;
}
/* How much of the 24h window this row has actually SEEN.

   It used to show only while a row was open, on the assumption that settled
   meant fully observed. That stopped being true when `final` was changed to
   settle on elapsed time rather than on counting 1440 bars -- the right fix for
   rows that could never settle, but it means a window whose minutes are missing
   now closes anyway. 114 rows are settled on under 1400 bars, two of them on
   seventy minutes, and they were rendering as if complete.

   A peak measured over 70 minutes is not a peak, so an incomplete window is
   marked whether or not it has closed, with the two cases distinguished:
   still filling, versus closed with minutes missing and never coming back. */
const FULL_BARS = 1400;
/* WHEN the peak landed, measured from entry. `peak_min` has always been stored
   and never shown on the 24h side, while the progress badge sat right next to
   the peak value -- so a row whose peak came at 54 minutes but which had been
   watched for 9 hours rendered as "+11.4% 9h" and read as "peaked after 9h".
   The 7-day column already shows its timing this way (d0.8); this matches it. */
function peakWhen(r){
  if(r.peak_min == null || r.max_gain == null) return '';
  const m = r.peak_min;
  const txt = m < 90 ? `${m}m` : `${(m/60).toFixed(1)}h`;
  return `<i class="d7" title="the peak landed ${m} minutes after entry">${txt}</i>`;
}
/* Any peak measured over less than the full 24h is provisional, and the
   Peak-after column is where that has to be visible — the running-hours badge
   lives two columns away in "At +24h", which is easy to miss. Three high
   scores read as losers on 2026-10-11 because their windows were 13.9h, 11.4h
   and SIX MINUTES old and the column showed the number as if it were final.

   Two distinct states, because they mean opposite things: a window still
   filling will very likely go higher, while one that closed short never will. */
function floorMark(r){
  if(r.entry == null) return '';
  const b = r.bars || 0;
  if(b >= FULL_BARS) return '';
  const h = (b/60).toFixed(1);
  if(!r.final) return `<span class="openmark" title="still running — only ${b} of 1440 minutes watched (${h}h). This is the peak SO FAR and will likely rise; most high scores take 12-15h to top out.">\u25F7 ${h}h</span>`;
  return `<span class="floormark" title="window closed with only ${b} of 1440 minutes (${h}h) — bars were missing, so this peak is a FLOOR, not the real peak">\u25B1</span>`;
}
function liveBit(r){
  if(r.entry == null) return '<span class="livebit">waiting</span>';
  const h = Math.floor((r.bars||0)/60);
  if(!r.final) return `<span class="livebit" title="still open: ${r.bars||0} of 1440 minutes watched so far">${h}h so far</span>`;
  if((r.bars||0) >= FULL_BARS) return '';
  return `<span class="livebit gappy" title="window closed with only ${r.bars||0} of 1440 minutes — bars were missing">${h}h only</span>`;
}
/* The SAME spike often fires on three exchanges at once. Each one is its own
   row in its own tab, so a single call that failed reads as three failures --
   CASHCAT scored 1.00 on okx, bybit and hyperliquid for one 5.3% move.

   Grouped here rather than read off xv.spiked_on, for two reasons. That column
   is filled by a deferred loop, so it is empty for minutes after a spike; and
   it is written per row as the loop reaches it, so it comes out ASYMMETRIC --
   MEW on okx listed bybit while the bybit row listed nothing, because bybit's
   turn came before okx had spiked. Grouping by `coin` inside a 30-minute
   window is symmetric and matches how /api/scoreboard merges events, so the
   badge and the scoreboard cannot disagree. */
const XV_WINDOW = 30*60*1000;
function buildXv(days){
  const all = [];
  for(const d of days||[]) for(const t of Object.values(d.venues||{})) for(const r of t.rows||[]) all.push(r);
  const by = {};
  for(const r of all){ const k = r.coin || r.symbol; (by[k] = by[k] || []).push(r); }
  const map = {};
  for(const k in by){
    const rs = by[k].slice().sort((a,b) => a.ts - b.ts);
    let cl = [], last = null;
    const flush = c => {
      const vs = [...new Set(c.map(x => x.venue))];
      for(const x of c) map[`${x.venue}_${x.symbol}_${x.ts}`] = vs.filter(v => v !== x.venue);
    };
    for(const r of rs){
      if(last !== null && r.ts - last > XV_WINDOW){ flush(cl); cl = []; }
      cl.push(r); last = r.ts;
    }
    if(cl.length) flush(cl);
  }
  return map;
}
function xvb(r){
  const o = (window.__xv || {})[`${r.venue}_${r.symbol}_${r.ts}`] || [];
  if(!o.length) return '';
  return `<span class="xvb" title="the same spike also fired on ${o.join(', ')} within 30 minutes -- one event, not ${o.length+1} separate calls">+${o.length}v</span>`;
}
function rowHtml(r, repDays){
  const uid = `${r.venue}_${r.symbol}_${r.ts}`;
  const tier = r.tier===100 ? '<span class="tier tier-100">100×</span>' : '<span class="tier tier-50">50×</span>';
  const key = r.venue+'|'+r.symbol;
  const rep = repDays[key]>1 ? `<span class="rep" title="qualified on this exchange on ${repDays[key]} days">${repDays[key]}d</span>` : '';
  const t = new Date(r.ts), tt = t.toUTCString().slice(0,3)+' '+t.toUTCString().slice(8,11)+' '+t.getUTCDate()+' '+t.toISOString().slice(11,16);
  const tint = r.tier2==='big' ? 'big' : (r.tier2==='flow' ? 'pred' : (r.call ? 'pred' : ''));
  const cl = ['row', r.tier===100?'t100':'t50', tint, (tint&&r.untested)?'pred-ut':''].join(' ');
  return `<tr class="${cl}" data-uid="${uid}" data-venue="${r.venue}" data-sym="${esc(r.symbol)}" data-ts="${r.ts}" tabindex="0" role="button">
   <td class="rk"><span class="chev">›</span>${r.rank}</td>
   <td class="sym">${esc(r.coin||r.symbol)}<span class="q">USDT</span>${tier}${rep}${xvb(r)}</td>
   ${scoreCell(r)}
   <td class="n sevcell">${sev(r.worst_pre)}</td>
   <td class="n ${cls(r.max_gain)} g24">${pc(r.max_gain)}${peakWhen(r)}${floorMark(r)}</td>
   <td class="n sevcell g24e">${sev(r.worst_post)}</td>
   ${score7Cell(r)}
   <td class="n sevcell">${sev(r.wpre_7d)}</td>
   ${pk7Cell(r)}
   <td class="n sevcell g7e">${sev(r.wpost_7d)}</td>
   <td class="n ${cls(r.end_ret)}">${pc(r.end_ret)}${liveBit(r)}</td>
   <td class="n rd">${Math.round(r.r5).toLocaleString()}<i>/</i>${Math.round(r.r1).toLocaleString()}×</td>
   <td class="n">${usd(r.qv)}</td>
   <td class="n dircell">${dir(r.spike_cl)}</td>
   <td class="n ${cls(r.spike_hi)}">${pc(r.spike_hi)}</td>
   ${callCell(r)}
   ${newsCell(r)}
   ${xvCells(r.xv, r.venue)}
   <td class="t">${tt}</td></tr>`;
}
function head(venue){ return `<thead><tr><th>#</th><th>Token</th><th class="g24s" title="24h target, frozen for the forward test">Score 24h</th><th title="worst drawdown before the 24h peak">Worst before</th><th title="peak within 24h of entry">Peak after</th><th class="g24e" title="worst drawdown after the 24h peak">Worst after</th><th class="g7s" title="7-day target: 72% of 50%+ runners peak on days 4-7">Score 7d</th><th title="worst drawdown before the 7-day peak">Worst before</th><th title="peak within 7 days; the small number is which day it landed">Peak after</th><th class="g7e" title="worst drawdown after the 7-day peak">Worst after</th><th>At +24h</th>
 <th title="5m × / 1m × volume readings">Readings</th><th>Spike vol</th><th>Direction</th><th>Spike bar</th><th>+5% call</th><th title="why it moved: cause and confidence, from the news brief">News</th>
 <th class="xtra">Other exchanges</th><th class="xtra">Moved first</th><th class="xtra">${VNAME[venue]} $ share</th><th>Spike time</th></tr></thead>`; }
let lastBody = '', openRows = new Map();
function stats(s){
  const hr = x => x==null ? '—' : Math.round(x*100)+'%';
  const B = s.binance||{};
  const others = VORDER.slice(1).map(v => s[v]||{});
  const oc = others.reduce((a,x)=>a+(x.calls||0),0), oh = others.reduce((a,x)=>a+(x.hits||0),0),
        om = others.reduce((a,x)=>a+(x.misses||0),0), of = others.reduce((a,x)=>a+(x.flat||0),0);
  const od = oh+om+of;
  return `<div class="stats">
   <div class="stat"><b>${B.calls||0}</b><i>Binance calls, 7 days</i></div>
   <div class="stat"><b>${B.hits||0} · ${B.misses||0} · ${B.flat||0}</b><i>Binance hit · miss · flat</i></div>
   <div class="stat"><b>${hr(B.hit_rate)}</b><i>Binance hit rate</i></div>
   <div class="stat"><b>${B.open||0}</b><i>Binance calls still live</i></div>
   <div class="stat"><b>${oc}</b><i>other exchanges' calls (untested)</i></div>
   <div class="stat"><b>${od?Math.round(oh/od*100)+'%':'—'}</b><i>other exchanges' hit rate</i></div>
  </div>`;
}
function statusLine(st){
  const on = st.binance_live, m = st.model, vl = st.venues_live||{};
  const venues = VORDER.map(v => {
    const live = v==='binance' ? on : vl[v];
    const gf = st['gap_fill_'+v];
    return `${VNAME[v]} ${live?'✓':'✗'}${gf&&gf!=='done'?' (catching up '+gf+')':''}`;
  }).join(' · ');
  return `<p class="statusline"><span class="dot ${on?'on':'off'}"></span>${venues}
   ${m?` · model ${m.month}, cut-off ${Math.round(m.threshold*100)}`:''}
   · research ${st.research?Object.entries(st.research.rows_written).map(([k,n])=>k+' '+n.toLocaleString()).join(', '):'starting'}</p>`;
}
let activeTab = {};
function dayTable(d){
  const v = activeTab[d.date] || 'binance', t = d.venues[v];
  const tabs = VORDER.map(k => `<button class="vtab ${k===v?'on':''}" data-date="${d.date}" data-venue="${k}">${VNAME[k]} <span>${(d.venues[k]||{}).n_spikes||0}</span></button>`).join('');
  const body = t && t.rows.length ? t.rows.map(r=>rowHtml(r, window.__rep)).join('') : `<tr><td colspan="17" class="hint" style="text-align:left;padding:14px">No qualifying spikes on ${VNAME[v]} this day.</td></tr>`;
  return {tabs, qual: t ? `${t.n_tokens} qualified · ${t.n_spikes} spikes` : '', table: `<table>${head(v)}<tbody>${body}</tbody></table>`};
}
/* The scoreboard exists because the table cannot answer "is a high score
   worth anything". Settled 24h windows only, one row per event across venues,
   bands cumulative -- read a line as "if I only took these, this is what I
   got". */
function boardHtml(b){
  if(!b || !b.bands || !b.bands.length) return '';
  const base = b.bands[0];
  const pc1 = x => (x*100).toFixed(1)+'%';
  const rows = b.bands.map(r => {
    const lift = base.hit10 ? (r.hit10/base.hit10) : 0;
    const thin = r.n < 20 ? ' class="thin"' : '';
    return `<tr${thin}><td>${r.band}</td><td class="bnum">${r.n}</td><td class="bnum">${pc1(r.hit10)}</td>`+
           `<td class="bnum">${pc1(r.hit20)}</td><td class="bnum">${pc1(r.med)}</td>`+
           `<td class="bnum">${lift.toFixed(2)}\u00d7</td>`+
           `<td class="thin">${r.n < 20 ? 'too few to read' : ''}</td></tr>`;
  }).join('');
  /* Per exchange the score is NOT equally good: walk-forward research found a
     ~2.4x lift on aster, ~1.5x on hyperliquid and binance, but bybit sits at
     its own base rate. Flagged at or under 1.05x; a venue with under 150 rows
     is greyed because its top quintile is too small to call either way. */
  const vrows = (b.venues||[]).map(r => {
    const dead = r.lift!=null && r.lift <= 1.05;
    return `<tr${r.n<60?' class="thin"':''}><td>${r.venue}${dead?' <span class="noskill" title="the top quintile does no better than this venue\'s own base rate -- the score carries no information here">no skill</span>':''}</td>`+
      `<td class="bnum">${r.n}</td><td class="bnum">${pc1(r.base)}</td><td class="bnum">${pc1(r.top20)}</td>`+
      `<td class="bnum">${r.lift==null?'—':r.lift.toFixed(2)+'\u00d7'}</td></tr>`;
  }).join('');
  const vtab = vrows ? `<h3 style="margin-top:12px">Which exchanges can it score? <span class="thin">each venue's own rows, top quintile vs that venue's base rate</span></h3>
    <table><thead><tr><th>exchange</th><th>rows</th><th>base +10%</th><th>top 20% +10%</th><th>lift</th></tr></thead><tbody>${vrows}</tbody></table>` : '';
  return `<h3>Does the score work? <span class="thin">last ${b.days} days · ${b.n} events from ${b.rows} rows, cross-exchange duplicates merged · settled 24h windows only</span></h3>
  <table><thead><tr><th>score</th><th>events</th><th>reached +10%</th><th>reached +20%</th><th>median peak</th><th>lift on +10%</th><th></th></tr></thead><tbody>${rows}</tbody></table>
  ${vtab}
  <p class="bhint">Bands are cumulative. A single spike fires on several exchanges at once, so rows are merged to one event before counting &mdash; otherwise one failed call is counted three times. Any band under 20 events is noise, not a verdict.</p>`;
}
function agentHtml(a){
  if(!a || !a.entered) return '';
  const pc = x => x==null ? '—' : (x*100).toFixed(2)+'%';
  const p0 = x => x==null ? '—' : (x*100).toFixed(0)+'%';
  const dd = d => !d ? '—' : (d.pp>=0?'+':'')+(d.pp*100).toFixed(2)+'pp' + (d.se==null ? '' : ' ±'+(1.96*d.se*100).toFixed(2));
  const st = (name, s, d) => !s ? '' : `<tr><td>${name}</td><td class="bnum">${s.n}</td><td class="bnum">${pc(s.mean)}</td><td class="bnum">${p0(s.win)}</td>`+
      `<td class="bnum">${pc(s.avg_loss)}</td><td class="bnum">${pc(s.worst)}</td><td class="bnum">${pc(s.best)}</td><td class="bnum">${d===undefined?'—':dd(d)}</td></tr>`;
  const rows = (a.rows||[]).map(r => `<tr><td>${r.when}</td><td class="lft">${r.symbol}</td><td class="lft">${r.action}</td><td class="bnum">${r.t}</td>`+
      `<td class="bnum">${pc(r.agent)}</td><td class="bnum">${pc(r.bracket)}</td><td class="bnum">${pc(r.trail)}</td><td class="bnum">${pc(r.cutb)}</td></tr>`).join('');
  const exits = Object.entries(a.exits||{}).map(([k,v]) => `${k} ${v}`).join(', ');
  return `<h3>Shadow agent v1 <span class="thin">last ${a.days} days · ${a.entered} live alerts ≥0.85 entered, ${a.closed} closed, ${a.open} open · ${a.compared} with all four arms resolved · θ ${a.theta}, cut from 30 min · paper, fees + funding charged</span></h3>
  <table><thead><tr><th>arm (same positions)</th><th>n</th><th>mean</th><th>win</th><th>avg loss</th><th>worst</th><th>best</th><th>vs bracket</th></tr></thead>
  <tbody>${st('agent v1 (15% trail + cut)', a.agent, a.agent_vs_bracket)}${st('trail only (no cut)', a.trail, a.trail_vs_bracket)}${st('bracket + cut', a.cutb, a.cutb_vs_bracket)}${st('bracket +15/−15 (today’s rule)', a.bracket)}</tbody></table>
  <p class="bhint">± = naive 95% band (days are correlated, so wider in truth) · agent vs trail-only ${dd(a.agent_vs_trail)} = what the cut is worth live · exits: ${exits || '—'} · median minutes to exit ${a.median_t==null?'—':Math.round(a.median_t)}${a.cutb_derived ? ' · '+a.cutb_derived+' bracket+cut values derived from older rows' : ''}. Under ~50 positions over several weeks nothing here is a verdict.</p>
  ${a.crowd ? `<h3 style="margin-top:10px">Crowded before the spike? <span class="thin">mean taker buy/sell ratio over the hour before the spike &gt; 1.40 \u00b7 tracked, not traded (RESEARCH.md \u00a74.16) \u00b7 same positions as above${a.untagged ? ' \u00b7 '+a.untagged+' not tagged yet' : ''}</span></h3>
  <table><thead><tr><th>alerts</th><th>n</th><th>agent v1</th><th>trail only</th><th>bracket + cut</th><th>bracket</th></tr></thead><tbody>${['crowded','normal'].map(k => { const c = a.crowd[k]; return `<tr${c.n < 20 ? ' class="thin"' : ''}><td>${k}</td><td class="bnum">${c.n}</td><td class="bnum">${pc(c.agent)}</td><td class="bnum">${pc(c.trail)}</td><td class="bnum">${pc(c.cutb)}</td><td class="bnum">${pc(c.bracket)}</td></tr>`; }).join('')}</tbody></table>` : ''}
  ${rows ? `<details><summary class="thin">last ${a.rows.length} closed positions</summary><table><thead><tr><th>spike (UTC)</th><th>symbol</th><th>agent exit</th><th>min</th><th>agent</th><th>bracket</th><th>trail only</th><th>bracket+cut</th></tr></thead><tbody>${rows}</tbody></table></details>` : ''}`;
}
async function loadAgent(){
  try { const a = await (await fetch('/api/agent?days=30')).json(); $('#agent').innerHTML = agentHtml(a); }
  catch(e){ /* optional, like the board */ }
}
async function loadBoard(){
  try { const b = await (await fetch('/api/scoreboard?days=60')).json(); $('#board').innerHTML = boardHtml(b); }
  catch(e){ /* the board is optional; never block the table on it */ }
}
async function load(){
  let data;
  try { data = await (await fetch('/api/days?days=7')).json(); } catch(e){ $('#status').innerHTML='<p class="statusline"><span class="dot off"></span>app not reachable</p>'; return; }
  $('#status').innerHTML = statusLine(data.status);
  const body = JSON.stringify(data.days) + JSON.stringify(data.summary);
  if(body === lastBody) return;
  lastBody = body; window.__days = data.days;
  $('#stats').innerHTML = stats(data.summary||{});
  loadBoard();
  loadAgent();
  const rep = {};
  for(const d of data.days) for(const [v,t] of Object.entries(d.venues)) for(const s of new Set(t.rows.map(r=>r.symbol))) rep[v+'|'+s]=(rep[v+'|'+s]||0)+1;
  window.__rep = rep;
  window.__xv = buildXv(data.days);
  renderAll();
}
function renderAll(){
  const open = [...openRows.keys()];
  openRows.forEach(o => clearInterval(o.timer)); openRows.clear();
  $('#days').innerHTML = (window.__days||[]).map(d => {
    const dt = new Date(d.date+'T00:00:00Z');
    const wd = dt.toLocaleDateString('en-US',{weekday:'long',timeZone:'UTC'});
    const md = dt.toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric',timeZone:'UTC'});
    const x = dayTable(d);
    return `<section class="week" data-date="${d.date}"><div class="whead"><h2>${wd}<span class="per">${md}</span></h2>
      <div class="vtabs">${x.tabs}</div><button class="colbtn" data-cols>${colsHidden()?'+ cross-exchange':'− cross-exchange'}</button><span class="qual">${x.qual}</span></div>
      <div class="tscroll">${x.table}</div></section>`;
  }).join('') || '<p class="hint">No spikes yet in the last 7 days.</p>';
  document.querySelectorAll('button.vtab').forEach(b => b.addEventListener('click', () => {
    activeTab[b.dataset.date] = b.dataset.venue; renderAll(); }));
  document.querySelectorAll('tr.row').forEach(tr => {
    tr.addEventListener('click', () => toggle(tr));
    tr.addEventListener('keydown', e => { if(e.key==='Enter'||e.key===' '){ e.preventDefault(); toggle(tr);} });
  });
  document.querySelectorAll('button[data-cols]').forEach(b => b.addEventListener('click', () => {
    const now = !colsHidden();
    document.body.classList.toggle('hide-xtra', now);
    try { localStorage.setItem('hideXtra', now ? '1' : '0'); } catch (e) {}
    document.querySelectorAll('button[data-cols]').forEach(
      x => x.textContent = now ? '+ cross-exchange' : '− cross-exchange');
  }));
  wireSort();
  for(const uid of open){ const tr=document.querySelector(`tr.row[data-uid="${uid}"]`); if(tr) toggle(tr); }
}

/* Click a column head to sort that table; the choice is remembered per date+
   venue and re-applied after each refresh, so a sort does not vanish when the
   page polls.  Values are read off the cells, so K/M suffixes and percentages
   work and blanks always sink. */
/* The three cross-exchange columns are the widest and the least often read, so
   they start folded away and the table fits without a horizontal scroll. The
   choice is remembered. */
function colsHidden(){ return document.body.classList.contains('hide-xtra'); }
(function initCols(){
  let v = '1';
  try { v = localStorage.getItem('hideXtra') ?? '1'; } catch (e) {}
  document.body.classList.toggle('hide-xtra', v !== '0');
})();
const sortBy = {};
function cellVal(td){
  const t = (td.innerText||'').trim();
  if(!t || t === '—' || t === 'n/a') return null;
  const m = t.replace(/,/g,'').match(/-?\d+(\.\d+)?/);
  if(!m) return t.toLowerCase();
  let v = parseFloat(m[0]);
  if(/\dK/.test(t)) v *= 1e3; else if(/\dM/.test(t)) v *= 1e6; else if(/\dB/.test(t)) v *= 1e9;
  return v;
}
function applySort(tab, i, dir){
  const tb = tab.tBodies[0];
  tb.querySelectorAll('tr.chartrow').forEach(r => r.remove());
  const sign = dir === 'desc' ? -1 : 1;
  [...tb.querySelectorAll('tr.row')].map(tr => [cellVal(tr.cells[i]), tr])
    .sort((a,b) => {
      if(a[0] === null) return 1;
      if(b[0] === null) return -1;
      if(typeof a[0] === 'string' || typeof b[0] === 'string')
        return sign * String(a[0]).localeCompare(String(b[0]));
      return sign * (a[0] - b[0]);
    }).forEach(([,tr]) => tb.appendChild(tr));
  const th = tab.tHead.rows[0].cells[i];
  if(th){ th.dataset.dir = dir; th.classList.add('sorted'); }
}
function wireSort(){
  document.querySelectorAll('section.week').forEach(sec => {
    const key = sec.dataset.date + '|' + (activeTab[sec.dataset.date] || '');
    const tab = sec.querySelector('table');
    if(!tab || !tab.tHead) return;
    [...tab.tHead.rows[0].cells].forEach((th, i) => {
      th.classList.add('sortable'); th.tabIndex = 0;
      th.title = 'Sort by ' + (th.innerText.trim() || 'this column');
      const run = () => {
        const cur = sortBy[key];
        const dir = (cur && cur.i === i && cur.dir === 'desc') ? 'asc' : 'desc';
        sortBy[key] = {i, dir};
        [...tab.tHead.rows[0].cells].forEach(h => { delete h.dataset.dir; h.classList.remove('sorted'); });
        applySort(tab, i, dir);
      };
      th.addEventListener('click', run);
      th.addEventListener('keydown', e => {
        if(e.key === 'Enter' || e.key === ' '){ e.preventDefault(); run(); } });
    });
    const keep = sortBy[key];
    if(keep) applySort(tab, keep.i, keep.dir);
  });
}
function briefHtml(b){
  if(!b) return '<div class="brief none"><b>No brief yet.</b><p>Only the tier rows are researched. '
    + 'This spike has not been looked at — which is not the same as having no news.</p></div>';
  if(b.cause === 'none_found') return '<div class="brief none"><b>No cause found.</b><p>'
    + esc(b.tldr || 'Nothing dated was found that precedes the spike.') + '</p></div>';
  const links = (b.raw.match(/https?:\/\/[^\s\]\)]+/g) || []);
  const uniq = [...new Set(links)].slice(0, 8);
  return `<div class="brief">
    <div class="bhead"><span class="nw ${b.confidence==='confirmed'?'nw-hi':b.confidence==='probable'?'nw-mid':'nw-lo'}">${esc(b.cause)}</span>
      <span class="q">${esc(b.confidence)} · ${uniq.length} sources</span></div>
    <p class="btldr">${esc(b.tldr||'')}</p>
    ${b.timing ? `<p class="btime"><b>Timing.</b> ${esc(b.timing)}</p>` : ''}
    ${b.contradictions && !/^none/i.test(b.contradictions)
       ? `<p class="bcon"><b>Contradictions.</b> ${esc(b.contradictions)}</p>` : ''}
    <div class="blinks">${uniq.map(u => `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(new URL(u).hostname.replace(/^www\./,''))}</a>`).join('')}</div>
  </div>`;
}
async function drawRow(td, tr){
  const q = `venue=${tr.dataset.venue}&symbol=${encodeURIComponent(tr.dataset.sym)}&ts=${tr.dataset.ts}`;
  const [tok, brief] = await Promise.all([
    fetch(`/api/chart?${q}`).then(r => r.json()),
    fetch(`/api/brief?${q}`).then(r => r.json()).catch(() => null)]);
  if(!tok) return true;
  const view = td._view; td._wired = false;
  // chart and cause side by side: "why did this move" is read against the price
  td.innerHTML = '<div class="panel"><figure class="chart"><canvas></canvas>'
    + '<div class="tip" hidden></div></figure>' + briefHtml(brief) + '</div>';
  draw(td, tok, view);
  return tok.complete;
}
async function toggle(tr){
  const uid = tr.dataset.uid;
  if(openRows.has(uid)){ const o=openRows.get(uid); clearInterval(o.timer); o.row.remove(); openRows.delete(uid); tr.classList.remove('on'); return; }
  const td = document.createElement('td'); td.colSpan = tr.children.length;
  const row = document.createElement('tr'); row.className='chartrow'; row.appendChild(td);
  tr.after(row); tr.classList.add('on');
  const o = {row, timer:null}; openRows.set(uid, o);
  const done = await drawRow(td, tr);
  if(!done) o.timer = setInterval(() => drawRow(td, tr), 30000);
}

/* ---- News panel -------------------------------------------------------
   Three layers with very different coverage, which is why they are separate
   tabs rather than one list: EVENTS is the announcement feed and covers every
   token for free; EXPLAINED is the per-spike research, which is expensive and
   will always be sparse. Showing them together would make the sparse one look
   broken. */
let EV = [], evFilter = new Set(), nbTab = 'news', MV = null, CAT = null, NEWS = null, mvHours = 24;
const EV_TYPES = ['listing','activity','airdrop','delisting','perp','other'];
function evTime(ts){
  const d = new Date(ts), now = Date.now();
  const h = Math.round((now - ts)/3600000);
  if(h < 24) return h <= 0 ? 'just now' : h + 'h ago';
  const dd = Math.round(h/24);
  return dd < 7 ? dd + 'd ago' : d.toISOString().slice(5,10);
}
function pcCol(v){ return v >= 0 ? 'up' : 'dn'; }
function dayLabel(iso){
  const d = new Date(iso + 'T00:00:00Z'), t = new Date();
  const days = Math.round((d - new Date(t.toISOString().slice(0,10) + 'T00:00:00Z'))/86400000);
  if(days === 0) return 'Today';
  if(days === 1) return 'Tomorrow';
  if(days < 0) return d.toLocaleDateString('en-US',{month:'short',day:'numeric',timeZone:'UTC'});
  return d.toLocaleDateString('en-US',{weekday:'short',month:'short',day:'numeric',timeZone:'UTC'});
}
function srcChips(list, n){
  const a = (list||[]).slice(0,3).map(d => `<span class="src">${esc(d)}</span>`).join('');
  const extra = (n||0) > 3 ? `<span class="src more">+${n-3}</span>` : '';
  return a + extra;
}
function renderNews(){
  const body = $('#nbbody'), filt = $('#nbfilt');
  if(nbTab === 'news'){
    filt.innerHTML = NEWS ? `<span class="q">${NEWS.generated||''} · ${NEWS.fetched||0} articles → ${(NEWS.items||[]).length} verified</span>` : '';
    if(!NEWS || !(NEWS.items||[]).length){
      body.innerHTML = '<div class="empty"><b>No news scan yet.</b>'
        + '<p>Run <code>news_daily.py</code> — Brave fetches the day across majors, '
        + 'the market, and whatever our own bars say is moving; Claude keeps what is real.</p></div>';
      return;
    }
    body.innerHTML = NEWS.items.map(it => `
      <article class="nitem">
        <div class="nmain">
          <a class="nhead" href="${esc(it.url||'#')}" target="_blank" rel="noopener">${esc(it.headline||'')}</a>
          ${it.why ? `<p class="nwhy">${esc(it.why)}</p>` : ''}
        </div>
        <div class="nmeta">
          <div class="ncoins">${(it.coins||[]).slice(0,4).map(c=>`<span class="cchip">${esc(c)}</span>`).join('')}</div>
          <div class="nsrc">${srcChips(it.sources, it.n_sources)}</div>
          <span class="conf ${it.confidence==='verified'?'ok':'weak'}">${it.confidence==='verified'?`${it.n_sources||2} sources`:'single source'}</span>
        </div>
      </article>`).join('');
    return;
  }
  if(nbTab === 'movers'){
    filt.innerHTML = [4,24].map(h =>
      `<span class="nbchip ${mvHours===h?'on':''}" data-h="${h}">${h}h</span>`).join('')
      + `<span class="q" style="margin-left:.6em">${MV?MV.n+' symbols over $2M':''}</span>`;
    if(!MV){ body.innerHTML = '<div class="evrow"><span class="q">loading…</span></div>'; return; }
    const top = MV.rows.slice(0, 12), bot = MV.rows.slice(-12).reverse();
    const mx = Math.max(...MV.rows.slice(0,12).map(x=>Math.abs(x.ret)), 0.01);
    const row = x => `<div class="mvrow ${x.spiked?'hit':''}">
        <span class="evcoin">${esc(x.coin)}${x.spiked?'<span class="spk">●</span>':''}</span>
        <span class="bar"><i style="width:${Math.min(100,Math.abs(x.ret)/mx*100).toFixed(0)}%"
          class="${pcCol(x.ret)}"></i></span>
        <span class="n ${pcCol(x.ret)}">${(x.ret*100).toFixed(1)}%</span>
        <span class="q mvv">$${(x.qv/1e6).toFixed(0)}M</span></div>`;
    body.innerHTML = `<div class="mvcols">
      <div><div class="mvhead">Gainers</div>${top.map(row).join('')}</div>
      <div><div class="mvhead">Losers</div>${bot.map(row).join('')}</div></div>`;
    return;
  }
  if(nbTab === 'catalysts'){
    filt.innerHTML = '';
    if(!CAT || !CAT.items || !CAT.items.length){
      body.innerHTML = '<div class="evrow"><span class="q">No catalyst scan yet. '
        + 'Run <code>market_digest.py</code> — it researches upcoming unlocks, listings '
        + 'and launches across the whole market, not just tokens that spiked.</span></div>';
      return;
    }
    const byDay = {};
    CAT.items.forEach(c => (byDay[c.when] = byDay[c.when] || []).push(c));
    body.innerHTML = Object.keys(byDay).sort().map(d => `
      <div class="mvhead">${esc(dayLabel(d))}<span class="q"> · ${d}</span></div>`
      + byDay[d].map(c => `
        <div class="catrow">
          <span class="cchip">${esc(c.coin||'—')}</span>
          <span class="evt">${esc(c.type||'')}</span>
          <span class="cwhat">${esc(c.what||'')}</span>
          <span>${c.url?`<a href="${esc(c.url)}" target="_blank" rel="noopener" class="src">source</a>`:''}
            ${c.confidence!=='confirmed'?'<span class="conf weak">probable</span>':''}</span>
        </div>`).join('')).join('');
    return;
  }
  if(nbTab === 'events'){
    filt.innerHTML = EV_TYPES.map(t =>
      `<span class="nbchip ${evFilter.has(t)?'on':''}" data-t="${t}">${t}</span>`).join('')
      + `<span class="nbchip ${evFilter.has('spiked')?'on':''}" data-t="spiked">spiked only</span>`;
    let rows = EV;
    const types = [...evFilter].filter(x => x !== 'spiked');
    if(types.length) rows = rows.filter(e => types.includes(e.type));
    if(evFilter.has('spiked')) rows = rows.filter(e => e.spiked);
    const up = rows.filter(e => e.upcoming), past = rows.filter(e => !e.upcoming);
    const render = e => `
      <div class="evrow ${e.spiked?'hit':''}">
        <span class="q">${e.event_ts ? dayLabel(new Date(e.event_ts).toISOString().slice(0,10)) : evTime(e.ts)}</span>
        <span class="evcoin">${e.coin ? esc(e.coin) : '<span class="q">—</span>'}</span>
        <span class="evt">${esc(e.type)}${e.venue==='research'?'<i class="via">researched</i>':''}</span>
        <span><a href="${esc(e.url||'#')}" target="_blank" rel="noopener">${esc(e.title)}</a>${
          e.after ? `<span class="evafter">spiked ${e.after.hours}h later${
            e.after.peak!=null ? ' · peak '+(e.after.peak*100).toFixed(1)+'%' : ''
          }${e.after.n>1 ? ' · '+e.after.n+' spikes' : ''}</span>` : ''}</span>
      </div>`;
    body.innerHTML = (up.length ? '<div class="mvhead">Now &amp; upcoming</div>'
        + up.map(render).join('') : '')
      + (past.length ? '<div class="mvhead">Already happened</div>'
        + past.slice(0, 40).map(render).join('') : '')
      || '<div class="empty"><b>No events match.</b></div>';
  } else {
    filt.innerHTML = '';
    const bs = Object.values(window.__briefs || {});
    body.innerHTML = bs.length ? bs.sort((a,b)=>b.ts-a.ts).map(b => `
      <div class="evrow ${b.cause!=='none_found'?'hit':''}">
        <span class="q">${evTime(b.ts)}</span>
        <span class="evcoin">${esc(b.symbol.replace(/USDT$/,''))}</span>
        <span class="evt">${esc(b.cause)}</span>
        <span>${esc((b.tldr||'').slice(0,190))}</span>
      </div>`).join('')
      : '<div class="evrow"><span class="q">No spikes researched yet. '
        + 'Briefs are generated for the tier rows; run <code>news_brief.py</code> to add more.</span></div>';
  }
}
async function loadNews(){
  try{
    const [ev, br, mv, cat, nw] = await Promise.all([
      fetch('/api/events?days=30').then(r=>r.json()),
      fetch('/api/briefs').then(r=>r.json()),
      fetch('/api/movers?hours='+mvHours).then(r=>r.json()),
      fetch('/api/catalysts').then(r=>r.json()).catch(()=>null),
      fetch('/api/news').then(r=>r.json()).catch(()=>null)]);
    EV = ev; window.__briefs = br; MV = mv; CAT = cat; NEWS = nw;
  }catch(e){}
  renderNews();
}
document.addEventListener('click', ev => {
  const tab = ev.target.closest('.nbtab');
  if(tab){ nbTab = tab.dataset.tab;
    document.querySelectorAll('.nbtab').forEach(b => b.classList.toggle('on', b === tab));
    renderNews(); return; }
  const hc = ev.target.closest('.nbchip[data-h]');
  if(hc){ mvHours = +hc.dataset.h; MV = null; renderNews();
    fetch('/api/movers?hours='+mvHours).then(r=>r.json()).then(m=>{MV=m;renderNews();}); return; }
  const chip = ev.target.closest('.nbchip[data-t]');
  if(chip){ const t = chip.dataset.t;
    evFilter.has(t) ? evFilter.delete(t) : evFilter.add(t); renderNews(); return; }
  const tg = ev.target.closest('#nbtoggle');
  if(tg){ const b = $('#nbbody'); const hid = b.style.display === 'none';
    b.style.display = hid ? '' : 'none'; tg.textContent = hid ? 'hide' : 'show'; }
});
loadNews(); setInterval(loadNews, 300000);
load(); setInterval(load, 30000);
"""

PAGE = f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Spike paper trading</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap">
<style>{STYLE}{EXTRA_CSS}</style></head><body data-theme="dark"><div class="wrap">
<header>
  <p class="eyebrow">market-intel · live paper trading</p>
  <h1>Spike paper trading<span class="wk">Binance · Bybit · OKX · Aster · Hyperliquid USDT perps · last 7 days · updates every 30 s</span></h1>
  <p class="sub">Every spike where both volume readings clear <b>50×</b> on that exchange's own
  1-minute candles, with at least <b>$300,000</b> in the spike minute (<b>$100,000</b> on Aster and
  Hyperliquid), no stablecoins, no top-50 coins. Each day has a tab per exchange listing
  <b>every</b> token that qualified, ordered <b>by peak after</b> — the day's biggest movers
  first. Peak after, worst before and
  after the peak, and +24h keep updating until 24 hours after entry, so today's order is by
  peak <i>so far</i> and still moving.</p>
  <div class="cond">
    <span class="tier tier-100" style="font-size:11px">100× row</span> both readings ≥ 100×
    <span class="tier tier-50" style="font-size:11px">50× row</span> both ≥ 50×, below 100×
    <span class="call call-open">⏳ live</span><span class="call call-hit">✓ hit</span><span class="call call-miss">✗ miss</span><span class="call call-open">– flat</span>
    teal rows = model calls · decided 24 h after entry: worst before peak &lt; −5% = miss, peak after &gt; +5% = hit, neither = flat
  </div>
  <div id="status"></div>
</header>
<div id="stats"></div>
<div id="board"></div>
<div id="agent"></div>
<section id="newsbox">
  <div class="nbhead">
    <h2>News</h2>
    <div class="nbtabs">
      <button class="nbtab on" data-tab="news">News</button>
      <button class="nbtab" data-tab="movers">Movers</button>
      <button class="nbtab" data-tab="catalysts">Catalysts</button>
      <button class="nbtab" data-tab="events">Events</button>
      <button class="nbtab" data-tab="briefs">Explained</button>
    </div>
    <span class="nbfilt" id="nbfilt"></span>
    <button class="colbtn" id="nbtoggle">hide</button>
  </div>
  <div id="nbbody"></div>
</section>
<p class="hint"><b>Click a row</b> for its 1-minute chart (6 h before to 24 h after; it keeps
updating while the 24 hours run). Wheel to zoom, drag to pan, double-click to reset.
$100 per call, no take-profit or stop: “at +24h” is the price change a day later.</p>
<div id="days"></div>
<footer>Local app · data from Binance, Bybit, OKX, Aster and Hyperliquid public streams.
Model retrained each month on earlier months only.</footer>
</div>
<script>{CHART_JS}
{APP_JS}</script></body></html>"""
