"""Render the README charts (light + dark SVG) from numbers in market-intel/RESEARCH.md.

    market-intel/.venv/bin/python docs/charts/make_charts.py

Every value below is copied from the research ledger section named next to it,
so the charts can be checked against the source.
"""
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "assets"

THEMES = {
    # validated palette (dataviz reference instance); GitHub page surfaces
    "light": dict(surface="#ffffff", text="#191919", muted="#666666", grid="#e6e6e6",
                  s1="#257de0", s2="#f47230", faint="#9dc8f7"),
    "dark": dict(surface="#0d1117", text="#efefef", muted="#9c9c9c", grid="#30363d",
                 s1="#338ced", s2="#e76624", faint="#1b64be"),
}


def _style(ax, t):
    ax.set_facecolor(t["surface"])
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(t["muted"])
    ax.tick_params(colors=t["muted"], length=0, labelsize=10)
    ax.yaxis.grid(True, color=t["grid"], linewidth=0.8)
    ax.set_axisbelow(True)


def _title(fig, t, title, subtitle):
    fig.text(0.04, 0.95, title, fontsize=14, fontweight="bold", color=t["text"], va="top")
    fig.text(0.04, 0.885, subtitle, fontsize=10, color=t["muted"], va="top")


def latency(t, path):
    """§4.45: net return per Binance announcement by reaction latency, exit +30 min,
    after 0.20% slippage + 0.05% fee each side; dev period, 95% day-bootstrap CI."""
    lat = ["1 s", "3 s", "5 s\n(pre-registered)", "10 s", "60 s"]
    mean = [12.59, 5.42, 3.04, 1.26, 0.50]
    lo = [7.48, 0.95, -1.48, -2.48, None]
    hi = [18.27, 10.75, 8.56, 5.36, None]

    fig, ax = plt.subplots(figsize=(8, 4.4), dpi=100)
    fig.patch.set_facecolor(t["surface"])
    fig.subplots_adjust(left=0.08, right=0.97, top=0.78, bottom=0.17)
    _style(ax, t)
    x = range(len(lat))
    ax.bar(x, mean, width=0.56, color=t["s1"], zorder=2)
    for i, (m, a, b) in enumerate(zip(mean, lo, hi)):
        if a is not None:
            ax.plot([i, i], [a, b], color=t["text"], linewidth=1.4, zorder=3)
            ax.plot([i - 0.08, i + 0.08], [a, a], color=t["text"], linewidth=1.4, zorder=3)
            ax.plot([i - 0.08, i + 0.08], [b, b], color=t["text"], linewidth=1.4, zorder=3)
        top = b if b is not None else m
        ax.text(i + 0.14 if a is not None else i, top + 0.5 if a is None else m + 0.4,
                f"{m:+.2f}%", ha="left" if a is not None else "center",
                fontsize=10, color=t["text"], fontweight="bold")
    ax.axhline(0, color=t["muted"], linewidth=1)
    ax.set_xticks(list(x), lat)
    ax.set_ylabel("net return per event (%)", color=t["muted"], fontsize=10)
    ax.set_ylim(-4, 20)
    _title(fig, t, "The announcement edge is gone in ~5 seconds",
           "89 Binance announcements · net of costs · exit after 30 min · whiskers = 95% CI")
    fig.savefig(path, format=Path(path).suffix[1:], facecolor=t["surface"])
    plt.close(fig)


def direction(t, path):
    """README 'selects VOLATILITY, not DIRECTION': symmetric barrier race within 7 days."""
    bars = ["±10%", "±20%", "±30%", "±50%"]
    picks = [49.0, 54.8, 69.8, 83.8]
    rand = [47.7, 54.0, 69.7, 83.6]

    fig, ax = plt.subplots(figsize=(8, 4.4), dpi=100)
    fig.patch.set_facecolor(t["surface"])
    fig.subplots_adjust(left=0.08, right=0.97, top=0.72, bottom=0.12)
    _style(ax, t)
    w = 0.34
    for i, (p, r) in enumerate(zip(picks, rand)):
        ax.bar(i - w / 2 - 0.01, p, width=w, color=t["s1"], zorder=2)
        ax.bar(i + w / 2 + 0.01, r, width=w, color=t["s2"], zorder=2)
        ax.text(i - w / 2 - 0.01, p + 1.2, f"{p:.1f}", ha="center", fontsize=9.5, color=t["text"])
        ax.text(i + w / 2 + 0.01, r + 1.2, f"{r:.1f}", ha="center", fontsize=9.5, color=t["text"])
    ax.set_xticks(range(len(bars)), [f"{b} barrier" for b in bars])
    ax.set_ylabel("up-barrier touched first (%)", color=t["muted"], fontsize=10)
    ax.set_ylim(0, 100)
    # legend in a row under the title (identity never colour-alone: values are labelled)
    fig.text(0.04, 0.80, "■", color=t["s1"], fontsize=12, va="center")
    fig.text(0.07, 0.80, "model's top picks", color=t["text"], fontsize=10, va="center")
    fig.text(0.27, 0.80, "■", color=t["s2"], fontsize=12, va="center")
    fig.text(0.30, 0.80, "random spiked coins", color=t["text"], fontsize=10, va="center")
    _title(fig, t, "The scorer finds movement, not direction",
           "From entry, does +X% get hit before −X% within 7 days? Same answer as random at every distance.")
    fig.savefig(path, format=Path(path).suffix[1:], facecolor=t["surface"])
    plt.close(fig)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    plt.rcParams["font.family"] = "DejaVu Sans"
    plt.rcParams["svg.fonttype"] = "none"
    for name, t in THEMES.items():
        latency(t, OUT / f"latency-{name}.svg")
        direction(t, OUT / f"direction-{name}.svg")
    print("wrote", sorted(p.name for p in OUT.glob("*.svg")))


if __name__ == "__main__":
    main()
