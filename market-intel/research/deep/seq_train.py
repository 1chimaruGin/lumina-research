#!/usr/bin/env python3
"""
§4.34 Temporal CNN on raw minute candles + scorer features; walk-forward by quarter, 3 seeds.
Runs in .venv-dl (torch). Reads out/seq_spikes.npz, writes out/seq_pred.npz (deep, gbm, stack).
"""
from __future__ import annotations
import pathlib as _pl

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from sklearn.ensemble import HistGradientBoostingRegressor

OUT = _pl.Path(__file__).resolve().parents[2] / "out"
DAY = 86_400_000
PARAMS = dict(max_depth=3, max_iter=300, learning_rate=0.04, min_samples_leaf=40, l2_regularization=1.0, random_state=0)
QUARTERS = ["2025-01", "2025-04", "2025-07", "2025-10", "2026-01", "2026-04", "2026-07", "2026-10"]
dev = torch.device("cuda")


class Block(nn.Module):
    def __init__(self, c, d):
        super().__init__()
        self.conv = nn.Conv1d(c, c, 5, padding=2*d, dilation=d); self.norm = nn.BatchNorm1d(c); self.act = nn.GELU()

    def forward(self, x):
        return x + self.act(self.norm(self.conv(x)))


class Net(nn.Module):
    def __init__(self, cin, ns, c=32):
        super().__init__()
        self.inp = nn.Conv1d(cin, c, 1)
        self.blocks = nn.Sequential(*[Block(c, d) for d in (1, 2, 4, 8)])
        self.smlp = nn.Sequential(nn.Linear(ns, 64), nn.GELU(), nn.Dropout(0.1))
        self.head = nn.Sequential(nn.Linear(2*c + c + 64, 128), nn.GELU(), nn.Dropout(0.2), nn.Linear(128, 2))

    def forward(self, x, s):
        h = self.blocks(self.inp(x))
        z = torch.cat([h.mean(-1), h.amax(-1), h[..., -30:].mean(-1), self.smlp(s)], 1)
        return self.head(z)


def fit_predict(X, S, y, tr, te, seed):
    torch.manual_seed(seed); np.random.seed(seed)
    idx = np.flatnonzero(tr); cut = int(len(idx)*0.9); a, v = idx[:cut], idx[cut:]
    mu, sd = np.nanmean(S[a], 0), np.nanstd(S[a], 0) + 1e-6
    Sn = np.nan_to_num((S - mu)/sd).clip(-6, 6).astype(np.float32)
    yt = (np.clip(y, -0.5, 0.5)*10).astype(np.float32)
    Xg = torch.from_numpy(X).to(dev); Sg = torch.from_numpy(Sn).to(dev); Yg = torch.from_numpy(yt).to(dev)
    net = Net(X.shape[1], S.shape[1]).to(dev)
    opt = torch.optim.AdamW(net.parameters(), lr=1e-3, weight_decay=1e-4)
    lossf = nn.HuberLoss(delta=1.0)
    best, bad, state = 1e9, 0, None
    for ep in range(30):
        net.train(); perm = torch.from_numpy(np.random.permutation(a)).to(dev)
        for k in range(0, len(perm), 256):
            b = perm[k:k+256]
            opt.zero_grad(); loss = lossf(net(Xg[b], Sg[b]), Yg[b]); loss.backward(); opt.step()
        net.eval()
        with torch.no_grad():
            vb = torch.from_numpy(v).to(dev); vl = lossf(net(Xg[vb], Sg[vb]), Yg[vb]).item()
        if vl < best - 1e-4:
            best, bad, state = vl, 0, {k: t.clone() for k, t in net.state_dict().items()}
        else:
            bad += 1
            if bad >= 4:
                break
    net.load_state_dict(state); net.eval()
    with torch.no_grad():
        tb = torch.from_numpy(np.flatnonzero(te)).to(dev)
        return net(Xg[tb], Sg[tb]).cpu().numpy()/10, ep + 1


def main() -> None:
    z = np.load(OUT / "seq_spikes.npz")
    X, S, y, ok, ts, month = z["X"], z["S"], z["y"], z["ok"], z["ts"], z["month"]
    ok = ok & np.isfinite(y).all(1)
    deep = np.full((len(X), 2), np.nan, np.float32); gbm = deep.copy()
    for qi, Q in enumerate(QUARTERS):
        q0 = int(pd.Timestamp(Q + "-01", tz="UTC").timestamp()*1000)
        q1 = int(pd.Timestamp(QUARTERS[qi+1] + "-01", tz="UTC").timestamp()*1000) if qi + 1 < len(QUARTERS) else 10**15
        tr = ok & (ts <= q0 - DAY); te = (ts >= q0) & (ts < q1) & np.isfinite(S[:, -1])
        if not te.any():
            continue
        preds = []
        for seed in range(3):
            p, ep = fit_predict(X, S, y, tr, te, seed); preds.append(p)
        deep[te] = np.mean(preds, 0)
        for j in range(2):
            gbm[te, j] = HistGradientBoostingRegressor(**PARAMS).fit(S[tr], y[tr, j]).predict(S[te])
        print(f"  {Q}: train {int(tr.sum()):,}, test {int(te.sum()):,}, last seed stopped at epoch {ep}", flush=True)
    np.savez(OUT / "seq_pred.npz", deep=deep, gbm=gbm, stack=(deep + gbm)/2)
    print("saved out/seq_pred.npz")


if __name__ == "__main__":
    main()
