#!/usr/bin/env python3
"""§4.41 Hyperliquid wallets: does monthly realized PnL persist, and does copying last month's top 20 pay?
Kill criteria: RESEARCH.md §4.41."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
import glob, json, os
import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from vss import klines
from vss.config import DATA_DIR, OUT_DIR

MIN, DAY = 60_000, 86_400_000
COST = 0.0020                      # taker 0.05% + slippage 0.05%, per side, x2
MONTHS = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
END = pd.Timestamp("2026-11-15", tz="UTC").value // 10**6


def load():
    fs = glob.glob(str(OUT_DIR / "hl_fills" / "*.parquet"))
    parts = [pd.read_parquet(f) for f in fs]
    F = pd.concat([p for p in parts if len(p) and "coin" in p], ignore_index=True)
    trunc = {p.addr.iloc[0] for p in parts if len(p) and p.truncated.iloc[0]}
    empty = sum(1 for p in parts if not len(p) or "coin" not in p)
    F = F[~F.addr.isin(trunc)]
    F["month"] = pd.to_datetime(F.time, unit="ms").dt.strftime("%Y-%m")
    F["pnl"] = F.closedPnl.fillna(0) - F.fee.fillna(0)
    F["closing"] = F.dir.astype(str).str.startswith("Close") | F.dir.astype(str).str.contains(">")
    return F, len(fs), len(trunc), empty


def binance_sym(coin):
    if ":" in coin or coin.startswith("@"):
        return None
    if coin.startswith("k") and coin[1:].isupper():
        return f"1000{coin[1:]}USDT"
    return f"{coin}USDT"


def copy_month(F, leaders, month, delay_s, cache):
    t0 = pd.Timestamp(month + "-01", tz="UTC").value // 10**6
    t1 = min(pd.Timestamp(month + "-01", tz="UTC") + pd.offsets.MonthBegin(1), pd.Timestamp(END, unit="ms", tz="UTC")).value // 10**6
    G = F[F.addr.isin(leaders) & (F.time >= t0) & (F.time < t1)].sort_values("time")
    trades = []
    for (a, coin), g in G.groupby(["addr", "coin"]):
        sym = binance_sym(coin)
        if sym is None or not (DATA_DIR / "klines/um" / f"{sym}-1m.parquet").exists():
            continue
        if sym not in cache:
            d = klines.load("um", sym); cache[sym] = (d.ts.to_numpy(), d.open.to_numpy(float))
        t, o = cache[sym]
        def px(ts):
            i = np.searchsorted(t, ((ts + delay_s*1000) // MIN + 1)*MIN)
            return (o[i], t[i]) if i < len(t) else (np.nan, None)
        cur, ent = 0, None
        for r in g.itertuples():
            pos = r.startPosition + (r.sz if r.side == "B" else -r.sz)
            s = int(np.sign(round(pos, 12)))
            if s != cur:
                if cur != 0 and ent is not None:
                    p, _ = px(r.time); trades.append({"addr": a, "coin": coin, "day": ent[1] // DAY, "ret": cur*(p/ent[0] - 1) - COST})
                cur = s; ent = px(r.time) if s != 0 else None
        if cur != 0 and ent is not None:
            p, _ = px(t1 - 2*MIN); trades.append({"addr": a, "coin": coin, "day": ent[1] // DAY, "ret": cur*(p/ent[0] - 1) - COST})
    return pd.DataFrame(trades)


def boot_mean(x, blk, n=2000, seed=0):
    rng = np.random.default_rng(seed); u, inv = np.unique(blk, return_inverse=True)
    s = np.bincount(inv, x, len(u)); c = np.bincount(inv, None, len(u)); v = []
    for _ in range(n):
        k = rng.integers(0, len(u), len(u)); v.append(s[k].sum()/c[k].sum())
    return np.percentile(v, [2.5, 97.5])


def main() -> int:
    F, nfiles, ntrunc, nempty = load()
    print(f"{nfiles} wallets fetched; {ntrunc} dropped as > 20k fills (MM/HFT); {nempty} with no fills since 2026-05; "
          f"{F.addr.nunique()} wallets, {len(F):,} fills", flush=True)
    P = F.groupby(["addr", "month"]).pnl.sum().unstack(fill_value=0.0)
    NC = F[F.closing].groupby(["addr", "month"]).size().unstack(fill_value=0)
    res, cache = {"pairs": {}}, {}
    pooled = []
    rng = np.random.default_rng(0)
    for a, b in zip(MONTHS[:-1], MONTHS[1:]):
        if a not in P or b not in P:
            continue
        act = NC.get(a, pd.Series(dtype=float)).reindex(P.index).fillna(0) >= 5
        x, y = P.loc[act, a].to_numpy(), P.loc[act, b].to_numpy()
        rho = spearmanr(x, y).correlation
        bs = [spearmanr(x[k], y[k]).correlation for k in (rng.integers(0, len(x), len(x)) for _ in range(500))]
        lo, hi = np.percentile(bs, [2.5, 97.5])
        top = P.loc[act, a] >= P.loc[act, a].quantile(0.9)
        tmed = float(P.loc[act][top][b].median()); bmed = float(P.loc[act][~top][b].median())
        top_pos = float((P.loc[act][top][b] > 0).mean())
        elig = P.index[act & (NC.get(a, pd.Series(dtype=float)).reindex(P.index).fillna(0) >= 20)]
        leaders = P.loc[elig, a].sort_values(ascending=False).index[:20].tolist()
        cp = {}
        for dl in (10, 60, 300):
            T = copy_month(F, leaders, b, dl, cache)
            if dl == 60 and len(T):
                pooled.append(T)
            if len(T):
                l2, h2 = boot_mean(T.ret.to_numpy(), T.day.to_numpy())
                cp[dl] = {"n": len(T), "mean": float(T.ret.mean()), "lo": float(l2), "hi": float(h2), "sum": float(T.ret.sum()/max(len(leaders), 1))}
            else:
                cp[dl] = {"n": 0, "mean": np.nan, "lo": np.nan, "hi": np.nan, "sum": np.nan}
        res["pairs"][f"{a}->{b}"] = {"n": int(act.sum()), "rho": float(rho), "lo": float(lo), "hi": float(hi),
                                     "top_med_next": tmed, "rest_med_next": bmed, "top_pos_share": top_pos, "copy": cp}
        c = cp[60]
        print(f"  {a} -> {b}: wallets {act.sum():>4}  Spearman {rho:+.3f} [{lo:+.3f},{hi:+.3f}]  top-decile next-month median ${tmed:,.0f} "
              f"(rest ${bmed:,.0f}; {top_pos*100:.0f}% of top decile positive)  | copy top-20 @60s: {c['n']} trades, mean {c['mean']*100:+.2f}% "
              f"[{c['lo']*100:+.2f},{c['hi']*100:+.2f}]  (10s {cp[10]['mean']*100:+.2f}%, 300s {cp[300]['mean']*100:+.2f}%)", flush=True)
    pr = res["pairs"].values()
    persist = sum(1 for v in pr if v["rho"] > 0 and v["lo"] > 0) >= 4 and sum(1 for v in pr if v["top_med_next"] > 0) >= 4
    TA = pd.concat(pooled) if pooled else pd.DataFrame({"ret": [], "day": []})
    plo, phi = boot_mean(TA.ret.to_numpy(), TA.day.to_numpy()) if len(TA) else (np.nan, np.nan)
    print(f"  copy pooled @60s: {len(TA)} trades, mean {TA.ret.mean()*100:+.2f}% [{plo*100:+.2f},{phi*100:+.2f}], months positive {sum(1 for v in pr if v['copy'][60]['sum'] > 0)}/{len(res['pairs'])}")
    copy_ok = sum(1 for v in pr if v["copy"][60]["sum"] > 0) >= 4 and plo > 0
    print(f"\nVERDICT persistence: {'PASS' if persist else 'FAIL'}   copy (secondary): {'PASS' if (persist and copy_ok) else 'FAIL'}")
    res["persist_pass"] = bool(persist); res["copy_pass"] = bool(persist and copy_ok)
    (OUT_DIR / "hl_persistence.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
