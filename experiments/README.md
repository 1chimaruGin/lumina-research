# Experiments

Self-contained side studies. Neither is part of a running system.

| Folder | Question | Result |
| --- | --- | --- |
| [`clm/`](clm/) | Can Stanford/NVIDIA's CLM-8B (frozen Qwen3-8B encoder + trained heads), served locally on a 16 GB GPU, rank market-intel's volume spikes better than its gradient-boosted scorer? | Zero-shot AUC 0.48 (coin flip). Fine-tuned on 7,403 spikes with walk-forward folds: AUC 0.62 vs the scorer's 0.64; the scorer wins in every test month. Closed. |
| [`zk/`](zk/) | Teaching implementations: a STARK proof for a Fibonacci trace, and a Schnorr zero-knowledge proof. | Study code. |

CLM's patched trainer and its datasets live outside git (`clm/upstream/`,
`clm/spikes/data*/`); the README in `clm/` records the exact rerun recipe.
