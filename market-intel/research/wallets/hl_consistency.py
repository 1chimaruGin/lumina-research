#!/usr/bin/env python3
"""§4.54 Copy consistent Hyperliquid traders (3-month weekly-PnL Sharpe). Kill criteria: RESEARCH.md §4.54."""
from __future__ import annotations
import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import json
import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from hl_persistence import load, copy_month, boot_mean
from vss.config import OUT_DIR

WEEK = 7*86_400_000
PAIRS = [(("2026-06", "2026-07", "2026-08"), "2026-09"), (("2026-07", "2026-08", "2026-09"), "2026-10"), (("2026-08", "2026-09", "2026-10"), "2026-11")]


def main() -> int:
    F, *_ = load()
    F["week"] = F.time // WEEK
    res, pooled, cache = {"pairs": {}}, {d: [] for d in (10, 60, 300)}, {}
    rng = np.random.default_rng(0)
    for form, test in PAIRS:
        G = F[F.month.isin(form)]
        wk = G.groupby(["addr", "week"]).pnl.sum().unstack(fill_value=0.0)
        active = (G.groupby(["addr", "week"]).size().unstack(fill_value=0) > 0).sum(axis=1)
        ncl = G[G.closing].groupby("addr").size()
        tot = G.groupby("addr").pnl.sum()
        sd = wk.std(axis=1).replace(0, np.nan)
        score = wk.mean(axis=1)/sd
        elig = score.index[(active.reindex(score.index) >= 8) & (ncl.reindex(score.index).fillna(0) >= 30) & (tot.reindex(score.index) > 0) & score.notna()]
        nxt = F[F.month == test].groupby("addr").pnl.sum().reindex(elig).fillna(0.0)
        x, y = score[elig].to_numpy(), nxt.to_numpy()
        rho = spearmanr(x, y).correlation if len(x) > 5 else np.nan
        bs = [spearmanr(x[k], y[k]).correlation for k in (rng.integers(0, len(x), len(x)) for _ in range(500))] if len(x) > 5 else [np.nan]
        lo, hi = np.nanpercentile(bs, [2.5, 97.5])
        leaders = score[elig].sort_values(ascending=False).index[:20].tolist()
        cp = {}
        for dl in (10, 60, 300):
            T = copy_month(F, leaders, test, dl, cache)
            if len(T):
                pooled[dl].append(T); l2, h2 = boot_mean(T.ret.to_numpy(), T.day.to_numpy())
                cp[dl] = {"n": len(T), "mean": float(T.ret.mean()), "lo": float(l2), "hi": float(h2)}
            else:
                cp[dl] = {"n": 0, "mean": np.nan, "lo": np.nan, "hi": np.nan}
        top_next = float(nxt[leaders].median()) if leaders else np.nan
        res["pairs"][f"{form[0]}..{form[-1]}->{test}"] = {"eligible": len(elig), "rho": float(rho), "lo": float(lo), "hi": float(hi), "top20_next_median": top_next, "copy": cp}
        c = cp[60]
        print(f"  {form[0]}..{form[-1]} -> {test}: eligible {len(elig):>4}  Spearman {rho:+.3f} [{lo:+.3f},{hi:+.3f}]  top-20 next-month median ${top_next:,.0f}  "
              f"| copy @60s {c['n']} trades mean {c['mean']*100:+.2f}% [{c['lo']*100:+.2f},{c['hi']*100:+.2f}]  (10s {cp[10]['mean']*100:+.2f}%, 300s {cp[300]['mean']*100:+.2f}%)", flush=True)
    TA = pd.concat(pooled[60]) if pooled[60] else pd.DataFrame({"ret": [], "day": []})
    plo, phi = boot_mean(TA.ret.to_numpy(), TA.day.to_numpy())
    mpos = sum(1 for v in res["pairs"].values() if v["copy"][60]["mean"] > 0)
    print(f"  copy pooled @60s: {len(TA)} trades, mean {TA.ret.mean()*100:+.2f}% [{plo*100:+.2f},{phi*100:+.2f}], months positive {mpos}/3")
    persist = all(v["lo"] > 0 for v in res["pairs"].values())
    passed = bool(persist and plo > 0 and mpos >= 2)
    print("\nVERDICT (consistency selection):", "PASS (-> forward paper test)" if passed else "FAIL")
    res["pass"] = passed
    (OUT_DIR / "hl_consistency.json").write_text(json.dumps(res, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
