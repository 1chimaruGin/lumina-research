#!/usr/bin/env python3
"""
§4.24 Tail capture as a portfolio: exit grid x sizing x leverage, chosen on 2024-11 -> 2025-12, judged on
2026-01 -> 2026-09 (never used for the choice).

    python research/backtest/tail_portfolio.py

Unit outcomes per spike and rule are computed once on the 7-day 1-minute paths (out/agent_paths.npz):
return relative to the entry mid, exit bar, and the worst low before exit (for liquidation at leverage L).
Trail levels use the running high up to the PREVIOUS bar; a bar that gaps through a level exits at its open;
a bar touching both a stop and a target is a stop. Costs: 0.08% round trip on notional, 0.10% slippage on
every stop/trail exit, funding 0.01% per 8 h on notional. Kill criteria: RESEARCH.md §4.24.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import itertools
import json

import numpy as np
import pandas as pd

from vss.config import OUT_DIR

PRE = 30                         # bars before the spike in the cached paths; spike at PRE, entry bar PRE + 1
FEE, SLIP, FUND8H, MAINT = 0.0008, 0.0010, 0.0001, 0.005
DAYM = 1440
SEL = ("2024-11", "2025-12"); TEST = ("2026-01", "2026-09")
MAX_OPEN, MAX_DD = 10, 0.60


def load():
    z = np.load(OUT_DIR / "agent_paths.npz")
    P = pd.read_parquet(OUT_DIR / "agent_pool.parquet")
    e = 1 + P.entry_rel.to_numpy()[:, None]
    s = PRE + 2                                           # first bar after the entry bar
    rel = lambda a: ((1 + a[:, s:]) / e - 1).astype(np.float32)
    return P, rel(z["O"]), rel(z["H"]), rel(z["L"]), rel(z["C"])


def first(mask: np.ndarray) -> np.ndarray:
    """Index of the first True per row, or the row length when none."""
    any_ = mask.any(1)
    return np.where(any_, mask.argmax(1), mask.shape[1])


def trail_rule(O, H, L, C, w, s, hold, start=None):
    """15/25/35% trail from the running high (previous bars), initial stop s, max hold `hold` bars."""
    n, T = H.shape
    hold = min(hold, T)
    Hh, Lh, Oh, Ch = H[:, :hold], L[:, :hold], O[:, :hold], C[:, :hold]
    runmax = np.maximum.accumulate(np.nan_to_num(Hh, nan=-1.0), axis=1)
    prev = np.concatenate([np.zeros((n, 1), np.float32), runmax[:, :-1]], axis=1)   # high so far before this bar
    prev = np.maximum(prev, 0.0)
    level = np.maximum((1 + prev) * (1 - w) - 1, -s)
    hit = np.nan_to_num(Lh, nan=1.0) <= level
    j = first(hit)
    rows = np.arange(n)
    jj = np.minimum(j, hold - 1)
    lv = level[rows, jj]
    op = np.nan_to_num(Oh[rows, jj], nan=0.0)
    stopped = j < hold
    px = np.where(stopped, np.minimum(lv, op) - SLIP, np.nan_to_num(Ch[rows, hold - 1], nan=0.0))
    end = np.where(stopped, j, hold - 1)
    return px, end


def bracket_rule(O, H, L, C, tp=0.15, sl=0.15, hold=DAYM):
    Hh, Lh = H[:, :hold], L[:, :hold]
    js = first(np.nan_to_num(Lh, nan=1.0) <= -sl); jt = first(np.nan_to_num(Hh, nan=-1.0) >= tp)
    rows = np.arange(len(H))
    px = np.where((js <= jt) & (js < hold), -sl - SLIP, np.where(jt < hold, tp, np.nan_to_num(C[rows, hold - 1], nan=0.0)))
    end = np.where((js <= jt) & (js < hold), js, np.where(jt < hold, jt, hold - 1))
    return px, end


def partial_rule(O, H, L, C):
    """Half sold at +50% (limit), the rest trailed 35% with a 25% stop, 7 d."""
    px_t, end_t = trail_rule(O, H, L, C, 0.35, 0.25, 7*DAYM)
    jt = first(np.nan_to_num(H[:, :7*DAYM], nan=-1.0) >= 0.50)
    took = jt < end_t                                     # target reached before the trail exit
    return np.where(took, 0.5*0.50 + 0.5*px_t, px_t), end_t


def pyramid_rule(O, H, L, C):
    """T(25%, 15%, 7 d) plus a second unit added at +20% with its own 25% trail / 15% stop; returns per 2 units."""
    px1, end1 = trail_rule(O, H, L, C, 0.25, 0.15, 7*DAYM)
    ja = first(np.nan_to_num(H[:, :7*DAYM], nan=-1.0) >= 0.20)
    px2 = np.zeros(len(H)); end2 = end1.copy()
    for r in np.flatnonzero(ja < end1):
        a = ja[r]; f = 1.20 * (1 + SLIP)
        o, h, l, c = ((x[r:r+1, a+1:7*DAYM] + 1) / f - 1 for x in (O, H, L, C))
        if o.shape[1] == 0:
            continue
        p, e = trail_rule(o, h, l, c, 0.25, 0.15, o.shape[1])
        px2[r] = p[0]; end2[r] = a + 1 + e[0]
    added = ja < end1
    # per position of 2 margin units reserved at entry: unit 2 idle (0) when never added
    return (px1 + np.where(added, px2, 0.0)) / 2, np.maximum(end1, np.where(added, end2, 0)), added


def worst_low(L, end):
    """Worst low from entry through the exit bar (for liquidation)."""
    cm = np.minimum.accumulate(np.nan_to_num(L, nan=0.0), axis=1)
    return cm[np.arange(len(L)), np.minimum(end, L.shape[1] - 1)]


def outcomes(O, H, L, C) -> dict:
    out = {"B": bracket_rule(O, H, L, C)}
    for w, s, d in itertools.product((0.15, 0.25, 0.35), (0.15, 0.25), (1, 3, 7)):
        out[f"T{int(w*100)}/{int(s*100)}/{d}d"] = trail_rule(O, H, L, C, w, s, d*DAYM)
    out["P"] = partial_rule(O, H, L, C)
    px, end, added = pyramid_rule(O, H, L, C)
    out["Y"] = (px, end)
    return {k: (np.asarray(px, float), np.asarray(end, int), worst_low(L, np.asarray(end, int))) for k, (px, end) in out.items()}


def trade_returns(px, end, wl, Lev):
    """Return on margin per trade at leverage Lev, costs charged, liquidation at 1/L - maint."""
    liq = wl <= -(1.0/Lev - MAINT)
    r = Lev*px - Lev*FEE - Lev*FUND8H*(end/480.0)
    return np.where(liq, -1.0, np.maximum(r, -1.0))


def simulate(t_in, t_out, ret, f, max_open=MAX_OPEN):
    """Chronological fixed-fraction compounding on realized equity. Returns (terminal, max drawdown, n traded)."""
    eq, peak, mdd = 1.0, 1.0, 0.0
    open_: list[tuple[int, float, float]] = []            # (exit time, margin, return)
    n = 0
    order = np.argsort(t_in, kind="stable")
    for i in order:
        while open_ and open_[0][0] <= t_in[i]:
            _, m, rr = open_.pop(0)
            eq += m*rr; peak = max(peak, eq); mdd = max(mdd, 1 - eq/peak)
        if eq <= 1e-6:
            break
        used = sum(m for _, m, _ in open_)
        m = f*eq
        if len(open_) >= max_open or used + m > eq:
            continue
        open_.append((t_out[i], m, ret[i])); open_.sort(key=lambda x: x[0]); n += 1
    for _, m, rr in open_:
        eq += m*rr; peak = max(peak, eq); mdd = max(mdd, 1 - eq/peak)
    return eq, mdd, n


def main() -> int:
    P, O, H, L, C = load()
    t_in = (P.ts.to_numpy() // 60_000).astype(np.int64)
    res = outcomes(O, H, L, C)
    month = P.month.to_numpy()
    sel = (month >= SEL[0]) & (month <= SEL[1]); test = (month >= TEST[0]) & (month <= TEST[1])

    print("=== unit outcomes (1x, before fees), all pool spikes ===")
    for k, (px, end, wl) in res.items():
        print(f"  {k:<12} mean {px.mean()*100:+.2f}%  median {np.median(px)*100:+.2f}%  >= +50% {np.mean(px >= 0.5)*100:4.1f}%  "
              f">= +100% {np.mean(px >= 1.0)*100:4.1f}%  hold med {np.median(end)/60:.1f} h")

    rows = []
    for (k, (px, end, wl)), f, Lev in itertools.product(res.items(), (0.05, 0.10, 0.20), (1, 2, 3)):
        ret = trade_returns(px, end, wl, Lev)
        t_out = t_in + 2 + end
        for lab, m in (("sel", sel), ("test", test)):
            term, mdd, n = simulate(t_in[m], t_out[m], ret[m], f)
            rows.append({"rule": k, "f": f, "L": Lev, "period": lab, "terminal": term, "mdd": mdd, "n": n,
                         "liq": float(np.mean(ret[m] <= -1.0))})
    G = pd.DataFrame(rows)
    S = G[G.period == "sel"].set_index(["rule", "f", "L"]); T = G[G.period == "test"].set_index(["rule", "f", "L"])
    ok = S[S.mdd <= MAX_DD]
    print(f"\n=== selection 2024-11 -> 2025-12: {int(sel.sum())} spikes; top 10 by terminal (max DD <= 60%) ===")
    print(ok.sort_values("terminal", ascending=False).head(10).round(3).to_string())
    best = ok.terminal.idxmax()
    print(f"\nCHOSEN: {best}  selection terminal {S.loc[best, 'terminal']:.2f}x  DD {S.loc[best, 'mdd']*100:.0f}%")
    tb = T.loc[best]
    print(f"TEST 2026-01 -> 2026-09 ({int(test.sum())} spikes): terminal {tb.terminal:.2f}x  max DD {tb.mdd*100:.0f}%  traded {int(tb.n)}  liquidated {tb.liq*100:.1f}%")

    # week-block bootstrap of the test trades, same sizing (weeks re-laid end to end)
    rule, f, Lev = best
    px, end, wl = res[rule]; ret = trade_returns(px, end, wl, Lev)
    ti, te, rt = t_in[test], (t_in + 2 + end)[test], ret[test]
    wk = ti // (7*DAYM); weeks = np.unique(wk); rng = np.random.default_rng(0); terms = []
    for _ in range(2000):
        pick = rng.choice(weeks, len(weeks)); a_in, a_out, a_r = [], [], []
        for k, w in enumerate(pick):
            msk = wk == w; off = (k - w)*7*DAYM
            a_in.append(ti[msk] + off); a_out.append(te[msk] + off); a_r.append(rt[msk])
        terms.append(simulate(np.concatenate(a_in), np.concatenate(a_out), np.concatenate(a_r), f)[0])
    terms = np.array(terms)
    p_loss = float(np.mean(terms < 1.0))
    print(f"bootstrap terminal: median {np.median(terms):.2f}x  p10 {np.percentile(terms, 10):.2f}x  p90 {np.percentile(terms, 90):.2f}x  P(<1.0) {p_loss*100:.0f}%")
    passed = bool(tb.terminal >= 2.0 and tb.mdd <= MAX_DD and p_loss < 0.20)
    print("VERDICT:", "PASS" if passed else "FAIL")

    print("\n=== for reference: the best TEST result of any configuration (hindsight, not a strategy) ===")
    print(T.sort_values("terminal", ascending=False).head(5).round(3).to_string())
    out = {"chosen": list(best), "sel": S.loc[best].to_dict(), "test": tb.to_dict(),
           "boot": {"median": float(np.median(terms)), "p10": float(np.percentile(terms, 10)), "p_loss": p_loss}, "pass": passed}
    (OUT_DIR / "tail_portfolio.json").write_text(json.dumps(out, indent=1, default=float))
    G.to_parquet(OUT_DIR / "tail_portfolio_grid.parquet", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
