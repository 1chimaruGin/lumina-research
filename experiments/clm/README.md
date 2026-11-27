# CLM-8B: can a contrastive language model pick winning spikes?

**CLM-8B** is Stanford/NVIDIA's *Contrastive Language Model* (released 2026-09-23,
Apache-2.0): a frozen **Qwen3-8B** encoder with two trained ~20M-parameter
projection heads (state head, action head). It does not generate text. It
scores candidate actions against a state and returns probabilities — a
verifier / "System One" decision model. Official repo:
<https://github.com/Contrastive-LM/CLM>, weights
<https://huggingface.co/Contrastive-LM/CLM-v0.1-8B>.

## Layout

| path | what |
|---|---|
| `.venv/` | isolated runtime: contrastive-lm 0.1.0, vLLM 0.31, torch 2.13 + CUDA 13 |
| `run.sh` | `start` / `stop` / `status` / `logs` for the two services |
| `demo_spike.py` | zero-shot read of CLM on real Binance volume spikes from market-intel |
| `encoder_repo.txt` | which encoder checkpoint `run.sh` serves |
| `logs/` | `vllm.log`, `clm.log`, pid files |

## Running

```bash
./run.sh start        # encoder on :8090 (a few minutes to load), CLM API + playground on :8700
./run.sh status
./run.sh stop
```

Playground: <http://localhost:8700/>. Python:

```python
from clm import CLMClient, Engine, Noul, Choice, Score
CLMClient().system_one(state="...", questions={"q": Noul(instructions="Is this urgent?")})
Engine(emb_url="http://127.0.0.1:8090/v1/embeddings").rank("state", ["cand A", "cand B"])
```

Nothing auto-starts after a reboot; run `./run.sh start` again.

## Decisions that are not defaults

* **Encoder is Qwen's FP8 checkpoint** (`Qwen/Qwen3-8B-FP8`, 9.4 GB), not bf16.
  The bf16 weights are 16.4 GB and the RTX 5070 Ti has 16.3 GB with ~1.4 GB
  already in use. Serving takes ~15.1 GB at `--gpu-memory-utilization 0.80`
  with `--enforce-eager`.
* **`VLLM_USE_DEEP_GEMM=0`.** FP8 on Blackwell makes vLLM pick DeepGEMM, whose
  JIT asserts on a CUDA toolkit directory (`deep_jit backend.hpp:200`). This
  machine has the driver only, no `nvcc`. Off, vLLM's built-in FP8 kernels work.
* **States are prose, never JSON.** The README is explicit: the heads were
  trained on prose; objects are rendered as `key: value` lines. `demo_spike.py`
  builds a short paragraph per spike from only what was knowable at the spike
  minute.
* The reference head's numbers differ from the README's worked example
  (urgency 0.88 vs 0.41 on the same sentence) — same decisions, different
  calibration, plausibly the FP8 encoder. Treat absolute probabilities as
  relative scores.

## What it knows about our spikes, zero-shot: nothing

`demo_spike.py --n 300` on the 300 most recent finished Binance spikes
(2026-10-17):

```
AUC of P("gains 10% before dropping 5%") vs real outcome:  0.480   (coin flip; in-house scorer ~0.65)
mean P(runs): winners 0.328   losers 0.330
chose "enter": 38/38 winners, 262/262 losers
```

It answers ~0.33 for every spike and "buy now" for every spike. That is the
expected result for a model post-trained on computer-use, gaming and
tool-calling trajectories; it has never seen market microstructure. Do not
read anything into the per-spike numbers.

## Where it could still be worth something

The README documents **fine-tuning the heads on your own data** with the
encoder frozen (`finetune.py`, cheap: 20M params). We have ~9k historical and
~3.7k live Binance spikes with outcomes. The honest prior is that a head
trained on prose renderings of the same features will not beat the gradient
boosted model that already reads those features directly. The experiment that
is *not* already covered: embed the prose state with the frozen Qwen3-8B and
add that embedding as features to the existing scorer, judged at equal
trades/day on the usual walk-forward. If that adds nothing, the encoder has
nothing to offer here either.

## Fine-tuned on our spikes (2026-10-17): learns, but loses to the scorer

`spikes/` holds the whole experiment — rerun it end to end with:

```bash
cd ~/LuminaV2/market-intel && ./.venv/bin/python ~/LuminaV2/experiments/clm/spikes/build_dataset.py   # data + labels
cd ~/LuminaV2/experiments/clm/upstream && for M in 2026-08 2026-09 2026-10; do                          # needs ./run.sh start
  ../.venv/bin/python train/finetune.py --task choice --data ../spikes/data/fold_$M --workflow spike \
    --init-ckpt ~/.cache/clm/CLM_v0.1-8B.pt --out-dir ../spikes/runs/fold_$M \
    --embed-url http://127.0.0.1:8090/v1/embeddings --served-model-name qwen3-8b --embed-model Qwen/Qwen3-8B-FP8 \
    --max-len 2048 --embed-cache ../spikes/embeddings --targets hard --choice-select soft_ce --epochs 30 --patience 6; done
cd ~/LuminaV2/experiments/clm && .venv/bin/python spikes/evaluate.py
```

7,403 Binance spikes, each written as a paragraph from the same 39 inputs the
live scorer uses; label = +10% before −5% within 24h. Walk-forward: train on
months before M, test on M. Out of sample over Aug–Oct (1,846 spikes):

| | AUC | win rate of top picks, 1 / 2 / 4 per day | EV per trade, 1 / 2 / 4 per day |
|---|---|---|---|
| fine-tuned CLM | 0.622 | 29 / 25 / 24% | +0.94 / +0.09 / +0.32% |
| zero-shot CLM | 0.574 | 25 / 22 / 18% | +1.12 / +0.85 / +0.48% |
| **our scorer** | **0.640** | **36 / 34 / 29%** | **+1.04 / +0.98 / +0.29%** |

The scorer wins AUC in every one of the three months. A 50/50 blend does not
help the top picks either. Zero-shot CLM's EV of +1.12% at 1/day is not an
edge: its win rate is the lowest of the three, and at 31 trades a month the
EV is carried by a handful of large outcomes — every EV gap here is inside the
day-bootstrap noise. Fine-tuning is mechanically sound — it lifts CLM
from 0.574 to 0.622 — but it relearns, from prose, what the scorer already
reads directly from numbers.

**Local patch:** `upstream/train/finetune.py` gained `--choice-select soft_ce`.
Upstream picks epochs by accuracy, which on a 14%-positive label freezes the
head at "always lose" after one epoch.
