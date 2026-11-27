"""Definitions shared by build_dataset.py (market-intel venv) and the CLM-side
scripts (clm venv). Kept dependency-free so both environments can import it.

Changing QUESTION changes every embedded state text (the state head sees
context + question) and invalidates the embedding cache and trained heads."""

FOLDS = ("2026-08", "2026-09", "2026-10")      # walk-forward: train on months < M, test on M

# --- the post-scorer GATE: "take it or leave it" on a spike the scorer flagged ---
GATE_QID = "gate"
GATE_QUESTION = {GATE_QID: {
    "type": "choice",
    "instructions": ("Our scoring model has flagged this spike. Should we take the trade: buy at the "
                     "next candle for a 10% gain before a 5% loss within 24 hours?"),
    "criteria": {
        "take": "Take it. The price will reach +10% before it ever falls 5%.",
        "leave": "Leave it. The price will fall 5% first, or go nowhere within a day.",
    },
}}

# --- the earlier REPLACEMENT-scorer experiment (closed: loses to the scorer) ---
QID = "trade"
QUESTION = {QID: {
    "type": "choice",
    "instructions": ("Within the next 24 hours, will this coin's price gain 10% from the "
                     "next candle before it falls 5%?"),
    "criteria": {
        "win": "Yes. The price reaches +10% before it ever falls 5%.",
        "lose": "No. The price falls 5% first, or never reaches +10% within a day.",
    },
}}

# numeric columns of the gate's NEW information (build_gate.py writes them,
# gate_eval.py feeds them to the GBM arms). Here so the evaluator never has to
# import build_gate, whose imports need market-intel's venv.
NEWNUM = ["bench", "same_min", "same_5min", "btc_1h", "btc_24h", "reg7_n", "reg7_win",
          "reg7_hi_n", "reg7_hi_win", "act7", "tr_n", "tr_wins", "tr_stops", "tr_win_rate",
          "tr_last_res", "tr_last_age_h", "tr_last_peak", "n_open"]
