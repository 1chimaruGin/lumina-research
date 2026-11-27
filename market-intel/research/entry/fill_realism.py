#!/usr/bin/env python3
"""
Realistic entry fills from aggTrades vs the assumed mid-of-next-bar (RESEARCH.md §6 item 2).

    python research/entry/fill_realism.py          # writes out/fill_realism.json

Every backtest enters at the MID of the bar after the spike. A real market buy
sent when the spike bar closes fills a few seconds later, at the ask, while the
first seconds of that bar are usually the fastest part of the move. This measures
the gap on the agent pool spikes whose day has an aggTrades file (Sep 2025 on).

Fill model: the order is sent at the next bar's open + LAT seconds and fills at
the quantity-weighted price of the taker-BUY aggTrades (is_buyer_maker = False,
i.e. trades at the ask) in the following 5 seconds; if no buys printed, all
trades in the window; if none at all, the spike is skipped for that latency.
Pessimistic variant: the highest buy print in the window ("swept to the top").

Reported per latency (1, 2, 5, 10 s): slippage vs mid in bp (median / mean /
p90), the share of fills ABOVE the bar's high-low mid, and the +15/-15 bracket
EV re-run from the fill price instead of the mid (first touch on the stored
paths, same fee). Pre-registered reading: if the 2-second fill costs more than
30 bp on average or moves bracket EV by more than -0.3pp, all entry claims so far
are optimistic by that amount and future entry research must use fills.
"""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # repo root

import json

import numpy as np
import pandas as pd

from vss import klines
from vss.config import DATA_DIR, OUT_DIR

LATS = (1, 2, 5, 10)
WIN_MS = 5000
UP, DN, FEE, DAYB = 0.15, -0.15, 0.0008, 1440
AGG = DATA_DIR / "aggtrades" / "um"


def load_day(sym: str, day: str) -> pd.DataFrame | None:
    f = AGG / sym / f"{day}.parquet"
    return pd.read_parquet(f, columns=["price", "quantity", "transact_time", "is_buyer_maker"]) if f.exists() else None


def bracket_ev(hi, lo, cl, e):
    """+15/-15 first touch inside 24h from entry e (relative to spike close), net of fee."""
    h = (1 + hi)/(1 + e) - 1; l = (1 + lo)/(1 + e) - 1
    u = np.flatnonzero(h >= UP); d = np.flatnonzero(l <= DN)
    fu = u[0] if len(u) else None; fd = d[0] if len(d) else None
    if fd is not None and (fu is None or fd <= fu):
        return DN - FEE
    if fu is not None:
        return UP - FEE
    last = np.flatnonzero(~np.isnan(cl))[-1]
    return (1 + cl[last])/(1 + e) - 1 - FEE


def main() -> int:
    z = np.load(OUT_DIR / "agent_paths.npz"); H, L, C, pre = z["H"], z["L"], z["C"], int(z["pre"])
    P = pd.read_parquet(OUT_DIR / "agent_pool.parquet")
    k0 = pre + 2
    t_next = P.ts + 60_000
    P["day"] = pd.to_datetime(t_next, unit="ms", utc=True).dt.strftime("%Y-%m-%d")
    rows = []
    cache = {}
    for sym, g in P.groupby("symbol"):
        kl = None
        for i, r in g.iterrows():
            t0 = int(r.ts) + 60_000
            d = load_day(sym, r.day)
            if d is None:
                continue
            if kl is None:
                kl = klines.load("um", sym)
                kt = kl.ts.to_numpy(); kh = kl.high.to_numpy(float); kll = kl.low.to_numpy(float); kc = kl.close.to_numpy(float)
            j = int(np.searchsorted(kt, t0))
            if j >= len(kt) or kt[j] != t0 or j == 0:
                continue
            mid = (kh[j] + kll[j])/2; ref = kc[j-1]; bar_hi, bar_lo = kh[j], kll[j]
            tt = d.transact_time.to_numpy(); pr = d.price.to_numpy(); q = d.quantity.to_numpy(); bm = d.is_buyer_maker.to_numpy()
            out = {"i": i, "symbol": sym, "ts": int(r.ts), "pct_period": float(r.pct_period), "mid": mid, "ref": ref, "bar_hi": bar_hi, "bar_lo": bar_lo,
                   "first_px": float(pr[np.searchsorted(tt, t0)]) if np.searchsorted(tt, t0) < len(tt) else np.nan}
            for lat in LATS:
                a, b = np.searchsorted(tt, t0 + lat*1000), np.searchsorted(tt, t0 + lat*1000 + WIN_MS)
                if b <= a:
                    out[f"fill_{lat}"] = np.nan; out[f"worst_{lat}"] = np.nan; out[f"ntr_{lat}"] = 0; continue
                sel = slice(a, b); buys = ~bm[sel]
                px, qq = (pr[sel][buys], q[sel][buys]) if buys.any() else (pr[sel], q[sel])
                out[f"fill_{lat}"] = float((px*qq).sum()/qq.sum()); out[f"worst_{lat}"] = float(px.max()); out[f"ntr_{lat}"] = int(b - a)
            rows.append(out)
    F = pd.DataFrame(rows)
    print(f"{len(F):,} pool spikes with aggTrades on the entry day (of {len(P):,}); months {pd.to_datetime(F.ts.min(), unit='ms').strftime('%Y-%m')}..{pd.to_datetime(F.ts.max(), unit='ms').strftime('%Y-%m')}")
    res = {"n": int(len(F)), "lat": {}}
    hi = H[:, k0:k0+DAYB]; lo = L[:, k0:k0+DAYB]; cl = C[:, k0:k0+DAYB]
    # mid-entry baseline on the covered subset
    idx = F.i.to_numpy(); e_mid = F.mid.to_numpy()/F.ref.to_numpy() - 1
    ev_mid = np.array([bracket_ev(hi[i], lo[i], cl[i], e) for i, e in zip(idx, e_mid)])
    print(f"\n  first print of the next bar vs mid: {np.nanmedian((F.first_px/F.mid - 1)*1e4):+.0f} bp median")
    print(f"  {'latency':<8}{'n':>6}{'slip med':>10}{'slip mean':>11}{'p90':>8}{'>mid':>7}{'>bar hi':>9}{'worst mean':>12}{'EV mid':>9}{'EV fill':>9}{'delta':>8}")
    for lat in LATS:
        f = F[f"fill_{lat}"].to_numpy(); ok = ~np.isnan(f)
        slip = (f/F.mid.to_numpy() - 1)*1e4; worst = (F[f"worst_{lat}"].to_numpy()/F.mid.to_numpy() - 1)*1e4
        e_fill = f/F.ref.to_numpy() - 1
        ev_fill = np.array([bracket_ev(hi[i], lo[i], cl[i], e) if o else np.nan for i, e, o in zip(idx, e_fill, ok)])
        o = {"n": int(ok.sum()), "slip_bp_median": float(np.nanmedian(slip)), "slip_bp_mean": float(np.nanmean(slip)), "slip_bp_p90": float(np.nanpercentile(slip, 90)),
             "share_above_mid": float(np.nanmean(slip > 0)), "share_above_bar_high": float(np.nanmean(f > F.bar_hi.to_numpy())),
             "worst_bp_mean": float(np.nanmean(worst)), "ev_mid": float(ev_mid[ok].mean()), "ev_fill": float(np.nanmean(ev_fill)), "delta_pp": float(np.nanmean(ev_fill) - ev_mid[ok].mean())}
        res["lat"][lat] = o
        print(f"  {lat:>4} s  {o['n']:>6}{o['slip_bp_median']:>+10.0f}{o['slip_bp_mean']:>+11.0f}{o['slip_bp_p90']:>+8.0f}{o['share_above_mid']*100:>6.0f}%{o['share_above_bar_high']*100:>8.0f}%{o['worst_bp_mean']:>+12.0f}{o['ev_mid']*100:>+8.2f}%{o['ev_fill']*100:>+8.2f}%{o['delta_pp']*100:>+7.2f}pp")
    # by band at 2 s
    f = F["fill_2"].to_numpy(); slip = (f/F.mid.to_numpy() - 1)*1e4
    res["band_2s"] = {}
    print("\n  2 s fill by band:")
    for name, lo_, hi_ in (("0.85-0.94", 0.85, 0.95), ("0.95-1.00", 0.95, 1.01)):
        m = (F.pct_period >= lo_) & (F.pct_period < hi_) & ~np.isnan(f)
        e_fill = f/F.ref.to_numpy() - 1
        evf = np.array([bracket_ev(hi[i], lo[i], cl[i], e) for i, e in zip(idx[m], e_fill[m])])
        o = {"n": int(m.sum()), "slip_bp_mean": float(slip[m].mean()), "slip_bp_median": float(np.median(slip[m])), "ev_mid": float(ev_mid[m].mean()), "ev_fill": float(evf.mean())}
        res["band_2s"][name] = o
        print(f"    {name}: n={o['n']}  slip {o['slip_bp_median']:+.0f} med / {o['slip_bp_mean']:+.0f} mean bp   EV mid {o['ev_mid']*100:+.2f}% -> fill {o['ev_fill']*100:+.2f}%")
    F.to_parquet(OUT_DIR / "fill_realism.parquet")
    (OUT_DIR / "fill_realism.json").write_text(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
