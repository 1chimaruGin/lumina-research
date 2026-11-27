"""
The position agent, in SHADOW: watches every live Binance alert the scorer
rates >= 0.85, paper-trades agent v1 on it, and logs every decision beside
what the live system does. It touches no position and no live-app code.

    python -m live.agent_shadow --theta 0.25          # loop, one tick per minute
    python -m live.agent_shadow --theta 0.25 --once   # one tick, then exit

Agent v1 (research/agent/, RESEARCH.md §4.12):
  entry   mid of the bar after the spike (the backtest's entry)
  runner  trailing stop 15% below the running peak (peak seeded at entry), up to 7 days
  cut     at checkpoints 5..720 min, while the position is still open under +15/-15,
          exit at the bar close when P(stop) > theta -- P(stop) from
          live/models/agent_pstop.joblib on live/agent_features.checkpoint_features
  refs    logged beside the agent on the same bars, so every alert carries four arms:
            bracket_ref  the +15/-15 24h bracket (today's rule)
            trail_ref    the 15% trail alone, no cut (is the cut costing EV? RESEARCH.md §4.14)
            cutb_ref     the bracket + the same cut while the bracket is still open
                         (the part that replicated off Binance, §6 item 1)
          a position stays tracked until the agent AND all three refs have resolved

Bars come from Binance's public REST 1-minute klines, one request per tracked
position per minute (<= ~25 positions in flight at 3.5 alerts/day x 7 days;
well inside the rate limit). Decisions are a deterministic function of the bars,
so on restart every open position is replayed from its spike and only events
not already in the log are written.

Table: live.db agent_log(spike_id, symbol, spike_ts, t, action, p_stop, ret_now,
level, realized, theta, model, at) -- read it with research/agent/shadow_verdict.py.
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from live.agent_features import CHECKPOINTS, PATH, checkpoint_features, still_open, trail_level   # noqa: E402
from live import crowd                                                                            # noqa: E402
from live.common import DB_PATH, MIN                                                              # noqa: E402
from predict5 import FEATS                                                                        # noqa: E402

log = logging.getLogger("live.agent")
POOL_PCT, TRAIL, UP, DN = 0.85, 0.15, 0.15, -0.15
HORIZON = 7*1440
FEE, FUND = 0.0008, 0.0003
MODEL = HERE / "models" / "agent_pstop.joblib"
SHADOW_FROM = 1790812800000      # 2026-10-01 00:00 UTC: first month after the P(stop) training window
KLINES = "https://fapi.binance.com/fapi/v1/klines"
SCHEMA = """
create table if not exists agent_log(
  spike_id text, symbol text, spike_ts integer, t integer, action text,
  p_stop real, ret_now real, level real, realized real, theta real, model text, at integer,
  primary key(spike_id, action, t));
create index if not exists agent_log_spike on agent_log(spike_id);
create table if not exists agent_tags(
  spike_id text primary key, symbol text, spike_ts integer, taker_1h real, n_rows integer,
  crowded integer, thresh real, version text, at integer);
"""


COLD_START_PER_TICK = 10      # positions whose full history is fetched in one tick (7 days = 7 requests each)


def fetch_klines(symbol: str, start_ms: int, end_ms: int | None = None) -> list[list]:
    """1-minute klines from start_ms; pages of 1500. On a rate-limit answer (429/418) it
    backs off a minute and returns what it has -- the caller simply tries again next tick."""
    out, start = [], start_ms
    while True:
        q = {"symbol": symbol, "interval": "1m", "startTime": start, "limit": 1500}
        if end_ms:
            q["endTime"] = end_ms
        try:
            with urllib.request.urlopen(KLINES + "?" + urllib.parse.urlencode(q), timeout=20) as r:
                rows = json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 418):
                log.warning("rate limited (%s); backing off 60s", e.code); time.sleep(60)
                return out
            raise
        out += rows
        if len(rows) < 1500:
            return out
        start = rows[-1][0] + MIN
        time.sleep(0.1)


TERMINAL = ("trail_exit", "cut", "horizon")
REFS = ("bracket_ref", "trail_ref", "cutb_ref")


def decide(bars: np.ndarray, spike_ts: int, spike_qv: float, feats: dict, pct: float,
           theta: float, model, now_ms: int, cut_from: int = 30) -> list[dict]:
    """Replay agent v1 over CLOSED bars (rows: openTime,o,h,l,c,vol,closeTime,qv). Returns the
    events: enter, the resolved refs (bracket_ref, trail_ref, cutb_ref), then the agent's holds
    at checkpoints and its one terminal exit."""
    ev = []
    closed = bars[bars[:, 6] <= now_ms]
    ts = closed[:, 0].astype(np.int64)
    i_e = np.flatnonzero(ts == spike_ts + MIN)
    if not len(i_e):
        return ev
    e = int(i_e[0]); entry = (closed[e, 2] + closed[e, 3])/2
    ev.append({"t": 0, "action": "enter", "level": float(entry)})
    after = closed[e+1:]
    if not len(after):
        return ev
    hi = after[:, 2]/entry - 1; lo = after[:, 3]/entry - 1; cl = after[:, 4]/entry - 1
    vol = after[:, 7]/max(spike_qv, 1e-9)
    n = len(cl)
    X_cols = PATH + FEATS + ["pct_period"]
    pcache: dict[int, float] = {}

    def p_stop(t):                       # one P(stop) per checkpoint, shared by the agent and bracket+cut
        if t not in pcache:
            f = checkpoint_features(hi, lo, cl, vol, t)
            x = pd.DataFrame([{**f, **{k: feats.get(k) for k in FEATS}, "pct_period": pct}])[X_cols].astype(float)
            pcache[t] = float(model.predict_proba(x)[:, 1][0])
        return pcache[t]

    # bracket reference (24h)
    h24, l24 = hi[:1440], lo[:1440]
    u = np.flatnonzero(h24 >= UP); d = np.flatnonzero(l24 <= DN)
    brk = None
    if len(d) and (not len(u) or d[0] <= u[0]):
        brk = {"t": int(d[0]) + 1, "action": "bracket_ref", "realized": DN - FEE - FUND*(d[0]+1)/1440}
    elif len(u):
        brk = {"t": int(u[0]) + 1, "action": "bracket_ref", "realized": UP - FEE - FUND*(u[0]+1)/1440}
    elif n >= 1440:
        brk = {"t": 1440, "action": "bracket_ref", "realized": float(cl[1439]) - FEE - FUND}
    if brk:
        ev.append(brk)
    # trail-only reference (no cut, 7 days)
    for t in range(1, min(n, HORIZON) + 1):
        lvl = trail_level(hi, t - 1, TRAIL)
        if lo[t-1] <= lvl:
            ev.append({"t": t, "action": "trail_ref", "level": float(lvl), "realized": float(lvl) - FEE - FUND*t/1440}); break
    else:
        if n >= HORIZON:
            ev.append({"t": HORIZON, "action": "trail_ref", "ret_now": float(cl[HORIZON-1]),
                       "realized": float(cl[HORIZON-1]) - FEE - FUND*HORIZON/1440})
    # bracket + cut reference: the cut at a checkpoint while the bracket is still open, else the bracket
    cutb = None
    for t in CHECKPOINTS:
        if t > n or not still_open(hi, lo, t, UP, DN):
            break
        p = p_stop(t)
        if p > theta and t >= cut_from:
            cutb = {"t": t, "action": "cutb_ref", "p_stop": p, "ret_now": float(cl[t-1]), "realized": float(cl[t-1]) - FEE - FUND*t/1440}
            break
    if cutb is None and brk is not None:
        cutb = {**brk, "action": "cutb_ref"}
    if cutb:
        ev.append(cutb)
    for t in range(1, n + 1):
        # trail breach in bar t-1 against the peak before it
        lvl = trail_level(hi, t - 1, TRAIL)
        if lo[t-1] <= lvl:
            ev.append({"t": t, "action": "trail_exit", "level": float(lvl), "ret_now": float(cl[t-1]),
                       "realized": float(lvl) - FEE - FUND*t/1440}); return ev
        if t in CHECKPOINTS and still_open(hi, lo, t, UP, DN):
            p = p_stop(t)
            # no cut before `cut_from`: at 5-15 min the model is weakest and stops are hours
            # away -- the first live week cut two +10% winners at minute 5 (RESEARCH.md §4.12)
            if p > theta and t >= cut_from:
                ev.append({"t": t, "action": "cut", "p_stop": p, "ret_now": float(cl[t-1]),
                           "realized": float(cl[t-1]) - FEE - FUND*t/1440}); return ev
            ev.append({"t": t, "action": "hold", "p_stop": p, "ret_now": float(cl[t-1]), "level": float(lvl)})
        if t >= HORIZON:
            ev.append({"t": t, "action": "horizon", "ret_now": float(cl[t-1]), "realized": float(cl[t-1]) - FEE - FUND*t/1440}); return ev
    return ev


class Shadow:
    def __init__(self, theta: float, cut_from: int = 30):
        self.theta, self.cut_from = theta, cut_from
        bundle = joblib.load(MODEL); self.model = bundle["model"]
        self.version = f"{bundle.get('version', '?')}/cutfrom{cut_from}"
        self.db = sqlite3.connect(DB_PATH, timeout=30); self.db.executescript(SCHEMA)
        self.tracked: dict[str, dict] = {}

    def closed_ids(self) -> set:
        """Positions whose agent exit AND all three refs are logged."""
        return {r[0] for r in self.db.execute(
            "select spike_id from agent_log group by spike_id having "
            "sum(action in ('trail_exit','cut','horizon')) > 0 and sum(action='bracket_ref') > 0 "
            "and sum(action='trail_ref') > 0 and sum(action='cutb_ref') > 0")}

    def pick_up(self, now_ms: int) -> None:
        # 30 days back, not 7, so positions closed before the refs existed are replayed once to backfill them;
        # never before SHADOW_FROM: the P(stop) model was trained through 2026-09, so earlier alerts are in-sample
        rows = self.db.execute(
            "select symbol, ts, qv, features, pct_live from spikes where venue='binance' and pct_live >= ? "
            "and features is not null and ts >= ? order by ts", (POOL_PCT, max(now_ms - 30*1440*MIN, SHADOW_FROM))).fetchall()
        done = self.closed_ids()
        for sym, ts, qv, fj, pct in rows:
            sid = f"{sym}:{ts}"
            if sid in self.tracked or sid in done:
                continue
            self.tracked[sid] = {"symbol": sym, "ts": int(ts), "qv": float(qv or 0), "feats": json.loads(fj),
                                 "pct": float(pct), "bars": None}

    def tag_missing(self, now_ms: int, limit: int = 20) -> int:
        """Crowded-taker tag for entered positions that have none yet (newest first; the source keeps 30 days)."""
        rows = self.db.execute(
            "select distinct l.spike_id, l.symbol, l.spike_ts from agent_log l left join agent_tags g on g.spike_id = l.spike_id "
            "where l.action = 'enter' and g.spike_id is null and l.spike_ts >= ? order by l.spike_ts desc limit ?",
            (now_ms - 29*1440*MIN, limit)).fetchall()
        n = 0
        for sid, sym, ts in rows:
            try:
                g = crowd.tag(sym, int(ts))
            except Exception as e:                              # noqa: BLE001
                log.warning("crowd tag %s: %s", sid, e); continue
            if g is None:
                continue                                        # rows not published yet; next tick
            self.db.execute("insert or ignore into agent_tags values(?,?,?,?,?,?,?,?,?)",
                            (sid, sym, int(ts), g["taker_1h"], g["n_rows"], g["crowded"], g["thresh"], g["version"], now_ms))
            n += 1
        if n:
            self.db.commit(); log.info("tagged %d alert(s) crowded/normal", n)
        return n

    def tick(self, now_ms: int) -> None:
        self.pick_up(now_ms)
        self.tag_missing(now_ms)
        cold = 0
        # newest first, so a fresh alert is never starved by a cold-start backlog
        for sid, s in sorted(self.tracked.items(), key=lambda kv: -kv[1]["ts"]):
            try:
                if s["bars"] is None:
                    if cold >= COLD_START_PER_TICK:
                        continue
                    cold += 1
                    rows = fetch_klines(s["symbol"], s["ts"], now_ms)
                else:
                    rows = fetch_klines(s["symbol"], int(s["bars"][-1, 0]) + MIN, now_ms)
            except Exception as e:                              # noqa: BLE001
                log.warning("klines %s: %s", s["symbol"], e); continue
            if rows:
                new = np.array(rows, dtype=float)[:, :8]
                s["bars"] = new if s["bars"] is None else np.vstack([s["bars"], new])
            bars = s["bars"]
            if bars is None or not len(bars):
                continue
            events = decide(bars, s["ts"], s["qv"], s["feats"], s["pct"], self.theta, self.model, now_ms, self.cut_from)
            for ev in events:
                self.db.execute("insert or ignore into agent_log values(?,?,?,?,?,?,?,?,?,?,?,?)",
                                (sid, s["symbol"], s["ts"], ev["t"], ev["action"], ev.get("p_stop"), ev.get("ret_now"),
                                 ev.get("level"), ev.get("realized"), self.theta, self.version, now_ms))
            self.db.commit()
            acts = {e["action"] for e in events}
            term = [e for e in events if e["action"] in TERMINAL]
            if term and not s.get("logged"):
                log.info("%s agent closed by %s at t=%d realized %+.2f%%", sid, term[0]["action"], term[0]["t"], term[0]["realized"]*100)
                s["logged"] = True
            if term and all(r in acts for r in REFS):
                log.info("%s complete: agent %+.2f%%  " % (sid, term[0]["realized"]*100)
                         + "  ".join(f"{e['action']} {e['realized']*100:+.2f}%" for e in events if e["action"] in REFS))
                self.tracked.pop(sid, None)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--theta", type=float, default=0.25)
    ap.add_argument("--cut-from", type=int, default=30, help="earliest checkpoint (min) at which the cut may fire")
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sh = Shadow(a.theta, a.cut_from)
    log.info("shadow agent v1 up: theta=%.2f cut_from=%dm model=%s pool>=%.2f", a.theta, a.cut_from, sh.version, POOL_PCT)
    while True:
        now = int(time.time()*1000)
        sh.tick(now)
        log.info("tick: %d position(s) tracked", len(sh.tracked))
        if a.once:
            return 0
        nxt = (now//MIN + 1)*MIN + 5_000
        time.sleep(max(1.0, (nxt - int(time.time()*1000))/1000))


if __name__ == "__main__":
    raise SystemExit(main())
