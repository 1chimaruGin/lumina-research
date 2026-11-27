"""
python -m live.test_agent_shadow

Pins the shadow agent's decision function on synthetic bars: entry, the trail,
the cut at a checkpoint, the bracket reference and the horizon, plus the
guarantees that it is deterministic (replay-safe) and that it never writes a
decision for a bar that has not closed.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from live.agent_shadow import decide, MIN                           # noqa: E402
from live.agent_features import still_open, trail_level             # noqa: E402

OK, BAD = [], []


def check(name, cond, extra=""):
    (OK if cond else BAD).append(name); print(f"  {'ok  ' if cond else 'FAIL'} {name}{'  ' + extra if extra else ''}")


class P:
    """fake model: constant P(stop)."""
    def __init__(self, p): self.p = p
    def predict_proba(self, x): return np.array([[1 - self.p, self.p]])


def bars_from(closes, spike_ts, spread=0.002, qv=1.0):
    """closed 1-min bars with o=h=l=c=close (+/- spread for h/l); row = openTime,o,h,l,c,vol,closeTime,qv."""
    out = []
    for j, c in enumerate(closes):
        t0 = spike_ts + j*MIN
        out.append([t0, c, c*(1+spread), c*(1-spread), c, 1.0, t0 + MIN - 1, qv])
    return np.array(out, float)


def main() -> int:
    spike = 1_700_000_000_000; feats = {}; pct = 0.9
    # path: spike bar 100, entry bar 100 (mid 100), then a run to 130 and a fall to 108 (peak-15% = 110.5 breached)
    closes = [100, 100] + [100 + 1.0*k for k in range(1, 31)] + [120, 112, 108, 108]
    B = bars_from(closes, spike)
    now = int(B[-1, 6]) + 1
    print("trail")
    ev = decide(B, spike, 1.0, feats, pct, theta=0.99, model=P(0.0), now_ms=now)
    acts = [e["action"] for e in ev]
    check("enters at the bar after the spike", acts[0] == "enter" and abs(ev[0]["level"] - 100) < 1e-9)
    check("bracket reference logged once (+15 touched)", acts.count("bracket_ref") == 1 and ev[[i for i, a in enumerate(acts) if a == "bracket_ref"][0]]["realized"] > 0.14)
    check("trail exit fires when the low breaches peak-15%", acts[-1] == "trail_exit")
    te = ev[-1]; check("trail exit level = peak - 15% (entry-relative)", abs(te["level"] - ((1.30*1.002 - 1) - 0.15)) < 1e-9, f"{te['level']:.4f}")
    check("no event after the terminal exit", acts.index("trail_exit") == len(acts) - 1)

    print("cut")
    flat = bars_from([100, 100] + [100 - 0.1*k for k in range(1, 40)], spike)
    ev = decide(flat, spike, 1.0, feats, pct, theta=0.25, model=P(0.5), now_ms=int(flat[-1, 6]) + 1, cut_from=0)
    acts = [e["action"] for e in ev]
    check("cut fires at the first checkpoint (t=5) when P(stop) > theta and cut_from=0", "cut" in acts and ev[acts.index("cut")]["t"] == 5)
    check("cut realizes the checkpoint close", abs(ev[acts.index("cut")]["ret_now"] - (flat[2+4, 4]/100 - 1)) < 1e-9)
    evc = decide(flat, spike, 1.0, feats, pct, theta=0.25, model=P(0.5), now_ms=int(flat[-1, 6]) + 1)   # default cut_from=30
    actc = [e["action"] for e in evc]
    check("with the deployed rule the cut waits until t=30 (holds logged at 5 and 15)",
          "cut" in actc and evc[actc.index("cut")]["t"] == 30 and [e["t"] for e in evc if e["action"] == "hold"] == [5, 15])
    ev2 = decide(flat, spike, 1.0, feats, pct, theta=0.25, model=P(0.1), now_ms=int(flat[-1, 6]) + 1)
    acts2 = [e["action"] for e in ev2]
    check("no cut when P(stop) < theta; holds logged at checkpoints 5,15,30", "cut" not in acts2 and [e["t"] for e in ev2 if e["action"] == "hold"] == [5, 15, 30])

    print("determinism and bar closure")
    ev3 = decide(flat, spike, 1.0, feats, pct, theta=0.25, model=P(0.1), now_ms=int(flat[-1, 6]) + 1)
    check("replay gives identical events", ev2 == ev3)
    early = decide(flat, spike, 1.0, feats, pct, theta=0.25, model=P(0.1), now_ms=int(flat[-1, 0]) + 10_000)   # last bar still open
    check("an open (unclosed) bar is never used", len(early) <= len(ev2) and all(e["t"] < len(flat) - 2 for e in early if e["action"] != "enter"))
    check("nothing before the entry bar has closed", decide(flat[:1], spike, 1.0, feats, pct, 0.25, P(0.1), int(flat[0, 6]) + 1) == [])

    print("horizon")
    long = bars_from([100]*(2 + 7*1440 + 5), spike)
    ev4 = decide(long, spike, 1.0, feats, pct, theta=0.99, model=P(0.0), now_ms=int(long[-1, 6]) + 1)
    check("closes at the 7-day horizon when nothing else fires", ev4[-1]["action"] == "horizon" and ev4[-1]["t"] == 7*1440)

    print("references (trail-only, bracket+cut)")
    # a slow fall: -0.3%/bar to -20%; the bracket stops at -15% (bar ~50), the trail at -15% from the seed 0
    fall = [100, 100] + [100*(1 - 0.003*k) for k in range(1, 70)] + [80]*1500
    F = bars_from(fall, spike, spread=0.0)
    nowF = int(F[-1, 6]) + 1
    evh = decide(F, spike, 1.0, feats, pct, theta=0.25, model=P(0.10), now_ms=nowF)    # no cut fires
    a = {e["action"]: e for e in evh}
    check("trail_ref logged; equals the agent's own trail exit when no cut fires",
          "trail_ref" in a and "trail_exit" in a and a["trail_ref"]["t"] == a["trail_exit"]["t"] and abs(a["trail_ref"]["realized"] - a["trail_exit"]["realized"]) < 1e-12)
    check("cutb_ref = bracket when no cut fires", "cutb_ref" in a and a["cutb_ref"]["realized"] == a["bracket_ref"]["realized"] and a["cutb_ref"]["t"] == a["bracket_ref"]["t"])
    evc2 = decide(F, spike, 1.0, feats, pct, theta=0.25, model=P(0.90), now_ms=nowF)  # cut fires at the first allowed checkpoint
    c = {e["action"]: e for e in evc2}
    check("with a cut: agent and bracket+cut both exit at t=30, trail_ref still runs to its own stop",
          c["cut"]["t"] == 30 and c["cutb_ref"]["t"] == 30 and abs(c["cutb_ref"]["realized"] - c["cut"]["realized"]) < 1e-12
          and c["trail_ref"]["t"] > 30 and c["trail_ref"]["realized"] < c["cut"]["realized"])
    check("the agent's events come after the refs (terminal last)", evc2[-1]["action"] == "cut")
    # trail breached BEFORE the checkpoint where the cut would fire: the agent leaves by the trail,
    # bracket+cut keeps holding the bracket and is cut later -- the two refs must differ
    pop = [100, 100] + [100 + 1.0*k for k in range(1, 13)] + [96] + [96]*200      # +12% then -15% off the peak at minute ~13, bracket still open
    Pp = bars_from(pop, spike, spread=0.0)
    evp = decide(Pp, spike, 1.0, feats, pct, theta=0.25, model=P(0.90), now_ms=int(Pp[-1, 6]) + 1)
    d = {e["action"]: e for e in evp}
    check("bracket+cut is computed on its own (not copied from the agent)",
          "trail_exit" in d and d["trail_exit"]["t"] < 30 and "cutb_ref" in d and d["cutb_ref"]["t"] == 30
          and abs(d["cutb_ref"]["realized"] - (-0.04 - 0.0008 - 0.0003*30/1440)) < 1e-9)
    check("no ref before it resolves: 20 bars of path -> no bracket_ref / trail_ref / cutb_ref",
          not {"bracket_ref", "trail_ref", "cutb_ref"} & {e["action"] for e in decide(F[:22], spike, 1.0, feats, pct, 0.25, P(0.1), int(F[21, 6]) + 1)})

    print("feature helpers")
    hi = np.array([0.02, 0.05, 0.01]); lo = np.array([-0.01, 0.0, -0.03])
    check("still_open true inside +-15%", still_open(hi, lo, 3))
    check("still_open false once +15% touched", not still_open(np.array([0.02, 0.16]), np.array([0.0, 0.0]), 2))
    check("trail level = peak - width, seeded at entry", abs(trail_level(hi, 3, 0.15) - (0.05 - 0.15)) < 1e-12 and abs(trail_level(hi, 0, 0.15) + 0.15) < 1e-12)

    print(f"\n{len(OK)} passed, {len(BAD)} failed")
    for b in BAD:
        print("  failed:", b)
    return 1 if BAD else 0


if __name__ == "__main__":
    raise SystemExit(main())
