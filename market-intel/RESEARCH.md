# market-intel — Research Ledger

Living record of what has been tested on the volume-spike system, what the
verdict was, and what is queued. One line per finding where possible; the
script named is the evidence. Update this file whenever a test closes.

Last updated: 2026-10-17

---

## 0. Rules of evidence (every entry below was judged by these)

1. **Walk-forward only.** Train on months before M, test on M. No row is ever
   scored by a model that saw it.
2. **First-touch outcome, not peak.** A trade is judged by the user's rule —
   does the high touch the target *before* the low touches the stop inside the
   window. "Touched +10% at some point" overstated everything.
   `research/filters/bracket_eval.py`. Ties inside one minute go to the stop.
3. **Equal trades per day.** Any filter, gate or pool change is compared with
   the plain scorer at the *same trade count*. Raising the base rate is free;
   this is the test that killed `s_rng`, the $200K floor and the spike-count
   filter.
4. **Day-level bootstrap.** Spikes inside a day are correlated. A difference
   whose 95% interval includes zero is "cannot tell apart", not a win.
5. **Selected statistics deflate.** A number chosen from a grid is optimistic.
   Pre-specify the arm; one blend, one threshold.
6. **Only information known at the spike minute enters a model.** `peak_usd`,
   `worst_pre` (peak-conditioned) and anything after entry are forbidden as
   inputs. The +$102k headline died on exactly this.
7. **Check the store before trusting a recent read.** A hole in the kline store
   makes a winner look flat. `research/ops/fill_store_gap.py --scan`.

---

## 1. The system as it runs today

| part | state |
|---|---|
| Detector | 1-min bar with 5m ratio ≥50× and 1m ratio ≥50×, $ floor $300K (binance/bybit/okx) / $100K (aster/hyperliquid), no stables, no top-50 |
| Entry | mid of the candle after the spike; measurement starts the bar after |
| Scorer | `HistGradientBoostingRegressor(quantile=0.90)` on log1p(peak), 39 inputs (`predict5.FEATS`) + `same_min/same_5min`; monthly retrain; causal percentile |
| Operating point | frozen at pct ≥ 0.95 (`operating_point.py`): ~1.13 calls/day, 30% precision at +20%, holds 33% of all +50% moves |
| Bracket | +15% / −15%, weekly horizon tested best; +10/−5 is the user's judging rule |
| Live app | `live/run.sh`, :8080; Telegram alerts ≥0.85 Binance only (`live/alerts.py`) |
| Shadow | hyperliquid-only head (`live/model_hl.py`) scored beside pooled, feeds no decision — verdict ~Nov 7 via `research/venues/shadow_verdict.py` |
| Capture | hyperliquid's own spikes now subscribe their trade feed (both wallets per fill) since 2026-10-17 |

**Live performance (Oct):** 114 decided trades, −1.15%/trade, 36% win vs
55–59% backtest; 0.95+ returned −2.31% vs +2.83% promised, outside the CI.
Timeouts dominate → a *selection* failure, not an exit failure.

---

## 2. DONE — verdicts

### 2.1 Target and horizon
- **24h window is wrong for big pumps**: 72.5% of +50% runners peak on days 4–7; a 7-day target lifts the top 1% to 67.8% ≥20% vs 40.7%. `project_horizon_24h_wrong`
- **+30%/day is the right target for selection** (56.9% precision at p≥0.40) but frequency is the constraint (~2.5/mo).
- **Quantile-90 on log-peak beats classifying P(≥20%)** directly (v3-q90): top 1% hits +20% 52.8% vs 50.9%.
- **Short horizon**: 1h race AUC 0.83 vs 24h 0.62, but ±3% brackets die on stop slippage alone. `project_short_horizon_target`, `project_risk_study`
- **Objective sweep on hyperliquid** (8 arms): shipped q90 wins. Don't retarget per venue. `research/venues/hl_target.py`

### 2.2 Entry
- **Immediate entry is best.** No limit/breakout entry beats entering now; delay costs from ~3 min. `project_entry_is_now`
- **Limit entry is dead**: hit|fill flat 14–16% at every depth. `worst_pre` is peak-conditioned and hid 75% of real fills (97% losers). `project_limit_entry_dead`
- **Delayed scoring is dead**: top-5% EV +2.14% at the spike minute decays negative by 60 min. `research/entry/delay_scoring.py`
- **Pre-spike prediction is impossible**: minute-level AUC 0.628, zero hits in the top 0.01%; nothing is upstream of the spike minute (spot same-minute 77%, 86% solo, 97% BTC-flat). `research/features/pre_spike_hazard.py`, `project_spike_cause_simultaneous`
- **Which coins will spike tomorrow IS predictable** (AUC 0.79) — but only because recently-spiky coins keep spiking, and those spikes are the WORST (5.0% win vs 15.9%). `research/features/prespike_coinday.py`

### 2.3 Selection / scoring
- Score separates deciles 3.9% → 42.7% (11×) and picks super-pumps *better* at the extreme (17.8× lift at +50%). `project_score_monotonicity`
- **Only 0.95+ is tradeable**: 0.85–0.94 are expectancy-negative after costs. `project_bracket_truth`, `project_band_separation`
- **Score predicts timing** (winners peak at 12.6h vs 17.1h), validated live p=0.000 — not a trading rule. `project_score_predicts_timing`
- **Cannot score the tail**: 8 spikes in 290 days reached +100%; no objective separates them. Monsters are an exit problem. `project_cannot_score_the_tail`
- **Model improvement study**: only winsorising the target helped; recency weighting, LightGBM, bagging, seeds, 2nd stage, ensembling all null or worse.
- **Per-venue models: do not** (5 arms tie/lose pooled). Hyperliquid-only retest 2026-10-17: beats pooled ~+4pp EV at 2 trades/day, robust to warmup, dead at 4/day → shadow, not promoted. `research/venues/train_hyperliquid.py`
- **Per-venue calibration rejected**; rank venues by raw score not percentile. `live/calib.py`
- **The live percentile starves the top band**; walk-forward top 1% is excellent; dedup lifts ≥0.95 from 33.9% → 41.7%. `project_live_calibration`

### 2.4 Features tested (all judged by AUC increment / equal trades, not univariate t-stats)
| feature | verdict |
|---|---|
| spot-pair presence | **biggest single win**: no-spot coins pump 3×; +0.028 AUC |
| book depth (52 GB) | huge univariate t, −0.002 AUC increment → NO |
| liquidations | +0.13 spearman univariate, AUC −0.012, redundant with `s_rng` → NO |
| aggTrades whale/crowd | runners are crowd-led; nothing trades OOS; CRV was one repeat actor |
| BTC / spot share / spot-minute | all null as features |
| 5-min post-entry path | +0.003 AUC |
| news / exchange announcements | cover 0.5% of spikes at 24h, do not separate outcomes |
| `buy_share_spike` (permutation #1) | ablation: removing it costs nothing — permutation importance lied |
| prior-30d spike count | monotone 21.8% → 5.6% win across 6 buckets, 12/12 months, corr 0.124 with `n_big_14d` — **but** converts to nothing at equal trades on Binance (model already avoids them) and made the HL model worse |
| simultaneity (`same_min` ≥5) | 11.2% win vs 17.2% solo; model holds the input and has not learned to discount it — **the one open defect** |

### 2.5 Filters and pool changes
- qv floor: keep $300K, no ceiling; 200K/300K/500K tie at equal trades; ceilings hurt.
- Spike-range filter: base rate doubles, converts to nothing.
- Re-entry / "already ran" filter: false; most-extended bucket performs best.
- Drop the day-level spike filter (older pipeline): top-1 23.9% → 32.2%.

### 2.6 Exits
- **Exit converts nothing**: every horizon + trailing stop ≈ 0.0% vs oracle +11.81%; 0/124 exit rules beat a fixed bracket; breakeven stop hurts. `project_exit_converts_nothing`
- Bracket grid: +15/−15 weekly best; no ladder beat a single target; −15 optimal in all 10 ladder×horizon rows. `research/filters/ladder_stop.py`
- Per-venue brackets: hyperliquid wants the *widest* (+20/−15), +0.01pp over shipped; tighter stops help only the small venues (okx +0.73pp).
- Don't build RL for exits.

### 2.7 Venues
- Binance primary; aster + hyperliquid secondary; bybit/okx not targets.
- **Hyperliquid is the only venue with positive measured EV** (+0.68% at +15/−15; binance −0.15%, okx −1.22%) — 2,142 live rows.
- Non-binance venues get **0%** on `trade_usd_spike / trades_ratio / buy_share_spike` (binance-only kline fields); hyperliquid also 2% on `ret_30d`. The pooled model is weakest exactly there. `project_venue_feature_gap`
- Hyperliquid trade feed carries both counterparty wallets — the only wallet-level data in the project; capture of its own spikes began 2026-10-17.

### 2.8 Models outside the scorer
- **CLM-8B (Stanford/NVIDIA contrastive decision model)** installed at `LuminaV2/clm`. Zero-shot on spikes: AUC 0.48 (nothing). Fine-tuned on 7.4k spike paragraphs, walk-forward: AUC 0.622 vs scorer 0.640, scorer wins all 3 months, 50/50 blend hurts top picks. As a *replacement* scorer: closed. `clm/spikes/`
- Upstream trainer selects epochs on accuracy → freezes at "always lose" on a 14%-positive label; local `--choice-select soft_ce` fixes it.
- **CLM post-scorer gate ("take it or leave it") — closed, null.** 2026-10-17. The gate was handed information the scorer never had: the coin's last ≤5 decided spike outcomes, burst size at the minute, 7-day decided win rate, BTC 1h/24h, and the scorer's percentile as text. Four arms, walk-forward Aug–Oct, judged *inside each band* at equal trades. `clm/spikes/build_gate.py`, `gate_eval.py`, `runs_gate/`.

  | inside band, pooled ≥0.85 (383 spikes) | AUC | top-50% EV vs scorer |
  |---|---|---|
  | scorer percentile | 0.619 | — |
  | GBM on the scorer's own inputs | 0.545 | −0.42pp [−1.32, +0.47] |
  | GBM + the new information | 0.491 | −1.01pp [−2.18, +0.13] |
  | CLM fine-tuned on prose with the new information | 0.523 | −0.65pp [−1.56, +0.26] |

  The new information made the tree model **worse** in every band (ΔAUC −0.110 / +0.001 / −0.065; pooled −0.053) — null-to-harmful at this sample size. No arm beats the scorer in any band at either trade rate (24 cells, all "cannot tell apart"); CLM's one lead (0.95+, top-25%, +1.73pp [−1.77, +5.78]) rests on 30 trades. As a literal veto (p > 0.5) the head takes 1 of 383 — it sits at the 13% base rate. A win-classifier on the scorer's existing inputs does not re-rank inside bands either, consistent with the earlier "second stage fails". **Kill criterion met; the candle monitor (§4.6) is not pursued.**

### 2.9 Infrastructure facts that bit
- Store flushes **once a day**; a reboot loses up to a day of in-memory bars. Refill with `fill_store_gap.py` for the full range, then `--scan`.
- `klines.update_tail` is async and takes a **list** (a string iterates into letters).
- Quick Cloudflare tunnels change URL on every restart; guard must detect proxy headers, not `request.remote`.
- Never `pgrep/pkill -f` a pattern that appears in your own command line.
- HF cache `du` under-reports (xet blobs live elsewhere); trust `stat -L` on the snapshot.

---

## 3. OPEN / RUNNING

| item | what settles it | when |
|---|---|---|
| Hyperliquid shadow model | `research/venues/shadow_verdict.py` promote/retire | ~Nov 7 |
| Hyperliquid order-flow + wallet features | `research/venues/hl_orderflow.py` — do the 3 blanked features + distinct-buyer / top-wallet share carry signal | ~Nov 7 (needs 2–3 wk capture) |
| Alerter fires at ≥0.85 while 0.85–0.94 are negative EV | user decision | — |
| Live sizing while −1.15%/trade | user decision | — |

---

## 4. TO TEST — prioritized backlog

Each item: hypothesis · information it adds · test · kill criterion.
Order is by (chance it works × size of win ÷ cost).

### 4.1 Post-scorer gate — "take it or leave it" — CLOSED 2026-10-17 (see §2.8)
- Kill criterion met: no arm cleared zero in any band or pooled; the added information hurt the tree model. Would reopen only with (a) a *specific* new signal, not a bag of features, or (b) ~3× the band data, or (c) text-bearing spikes (§4.5), where CLM has a real edge.

### 4.2 Market condition / regime (information the scorer has never had)
- Trailing 7-day and 30-day *decided* win rate of spikes (overall and ≥0.85) as a feature and as a gate ("don't trade when the week is losing").
- Spike *wave* state: pump days cluster (autocorr 0.61); tomorrow's count is forecastable 4% → 62%. Does being inside a wave change the per-spike win rate at equal trades?
- Funding rate, OI change, BTC realised vol, BTC 24h return, dominance trend, weekend/session (Asian session carries 76% of pump days).
- Volatility regime of the coin itself vs its 30-day norm.
- **Kill:** judge at equal trades, not base rate; most of these will move base rate and nothing else.
- **First pass done (in the gate, §2.8):** trailing-7-day win rate, weekly spike count and BTC 1h/24h, added as features alongside track record and burst, made a tree model worse inside the bands.
- **Timing by band, 24 months, +15/−15 (2026-10-18, `research/pages/band_timing_page.py`, pages: [0.85–0.89](https://claude.ai/artifact/UCLJhXKT4hJbaUSQRe3gWh) · [0.90–0.94](https://claude.ai/artifact/RDBXY7cCCr11eXoFiM8snC) · [0.95–1.00](https://claude.ai/artifact/VUAGEcD4LpYJeu17sV28RY)).** *Weekends are not worse overall:* 0.85–0.89 +0.23pp vs weekdays (0.3 SE); 0.90–0.94 −0.65pp (0.9 SE); **0.95–1.00 +1.54pp (1.6 SE) — weekends better in the top band**, suggestive only. *Hours:* top band worst at 00–01 UTC (08–09 SGT, Asia open: −4.3% / −3.1%, n=44/32) and best at 15–16 UTC (US open: +3.6% / +4.3%, n=32/45); by session the top band is Asia −0.41% ±0.67, Europe +0.45% ±0.82, **US +0.82% ±0.70**. Lower bands show no stable session pattern (0.90–0.94 is worst in Asia, 0.85–0.89 best in Asia). *Caveats:* hour cells carry SE 1–2pp and there are 24×7×3 of them; the session split for the top band is the only pattern with a mechanism (US-session participation) and it is < 2 SE. Not a rule; a candidate feature (session) for the scorer, to be judged at equal trades. Regime is not dead as an idea — it was never tested *alone* or as an on/off switch on the day — but the cheap version is null.

### 4.3 Simultaneity — the one known defect (RUNNING 2026-10-18)
- Spikes firing with ≥5 others win 11.2% vs 17.2% solo (reproduced in the gate data: 14.0% vs 10.3%) and 50% of bursts are all-or-nothing. The model has `same_min/same_5min` and has not learned it.
- **Arms, fixed in advance** (`research/filters/burst_cap.py`): re-rank the scorer's percentile by (i) `cap1` keep only the best spike per burst, (ii) `ex5` demote ≥5 partners, (iii) `ex1` demote any partner. Demotion not removal → exactly equal trades/day. Judged at k = 1/2/4 per day over all ten months (no fitting), day bootstrap, monthly sign count. Also: does the burst effect survive *inside* the scorer's top picks at all.
- **Kill:** no arm clears zero at any k, or the effect is absent inside the top picks.
- **RESULT 2026-10-18 — CLOSED; the "defect" was an aggregate artifact, and the effect REVERSES at the top.** Over all spikes bursts lose; inside the scorer's top picks they *win*: top-2/day solo 26% / EV −0.29% vs 5+ partners 45% / +3.64% (n=11); top-4/day solo 25% / −0.20% vs 5+ 50% / +4.17% (n=22); same direction at every k. The scorer already demotes bursts in general (15% of spikes, ~7% of top picks) and the burst spikes it keeps are the good ones — a high-scored spike firing with others is a market-wide move. All three re-rankings: cannot tell apart or lose (`cap1` at k=4 −0.09pp [−0.19, −0.01]; `ex1` negative 6/10 months); `cap1`/`ex5` change only 1–3% of picks. **Do not penalise bursts at the top.** Small-n hint only: high-score-in-burst may deserve *more* size, not less.
- **Side finding, important:** the scorer's top-k-per-day picks are ≈ zero EV over ten months (k=1 +0.10%, k=2 −0.12%, k=4 −0.08%) while the 0.95–0.96 *band* is +1.09%. **An absolute score threshold beats a per-day quota** — on a day with no high-score spike, the right trade count is zero. Every equal-trades test in this ledger used quotas to compare arms fairly; that is correct for comparison but not how to trade.

### 4.4 Coin memory
- Last-N outcomes of the same coin (in 4.1). Beyond that: per-coin win rate shrunk toward the global rate; "this coin has never held a +10% in 8 tries".
- Also as an exclusion: coins whose spikes are chronically 50× because of low baseline volume (the 229× vs 99× volume finding).

### 4.5 Text — CLM's actual strength
- Announcements cover 0.5% of spikes at 24h, so the pool is small — but CLM called a delisting headline bearish at 95% zero-shot. Test on the 0.5%: does a text verdict change the outcome distribution? If yes, widen the text sources (X/Telegram/project feeds) and retest.
- Kill: no separation on the covered spikes.

### 4.6 Candles after entry — a LEARNED position monitor (RUNNING 2026-10-17)
- **Why reopened:** every prior exit test was a *hand rule* (124 rules, trailing stops, ladders, breakeven — all ≈ 0.0% vs oracle +11.8%). No one tested a model that reads the path at minute *t* and predicts the outcome *from there*. Not CLM — a light GBM on ~12 path features, microseconds per call. `research/exit_path/monitor_dataset.py`, `monitor_eval.py`.
- **Information test:** at t = 5/15/30/60/120/240/480, among positions still open under +10/−5, AUC of the forward race from entry features vs entry+path (walk-forward Aug–Oct). Also whether "reaches +20% later" is visible from inside the position.
- **Policy test:** early-exit monitor (close when P(win from here) < θ; variant B only when under water), θ chosen on month M−1, judged on M, vs the plain bracket: EV/trade, win rate, share of the bracket's winners' payoff kept, outcome on the top-5% spikes, outcome on the bracket's stops; day bootstrap. A time-stop hand rule is included to separate model from timing.
- **Kill (pre-specified):** path AUC increment < 0.02 at every horizon → the path carries nothing, close for good. Policy beats the bracket only by giving up the tail (winners' payoff kept < ~90%) → not shippable. Pass → shadow beside live trades before any position is touched.
- **RESULT, information (2026-10-17): the path carries real information and it GROWS with time — kill criterion NOT met.** AUC of the forward +10/−5 race, entry vs entry+path, pooled Aug–Oct: t=5 +0.020 · 15 +0.047 · 30 +0.071 · 60 +0.078 · 120 +0.102 · 240 +0.140 · **480 +0.214** (0.557 → 0.772; path alone 0.800). "Reaches +20% later" is also visible from inside the position (0.72–0.77). This is the first post-entry signal in the project that survived.
- **RESULT, policy v1 (P(win) < θ): converts none of it.** A: EV +0.09% vs bracket +0.47% (−0.38pp [−0.82, +0.06]), exits 70% of positions at minute 5, keeps 51% of winners' payoff, top-5% spikes +2.65% vs +6.29%. B (only under water): −0.28pp, keeps 66%. Time-stop hand rule @240m: −0.07pp, keeps 86%, cuts stops −5.00 → −3.73. **P(win) is the wrong decision variable** — the decision is E[payoff if held] vs P&L now. → policy v2, `monitor_policy2.py`.
- **RESULT, policy v2 (exit iff E[payoff if held] < P&L now − margin): fails the same way.** Any position: EV +0.18% vs +0.47% (−0.29pp [−0.69, +0.06]), exits 42% at median minute 5, keeps 57% of winners' payoff, top-5% +3.14% vs +6.29%, EV per capital-hour 0.020% vs 0.028% (worse). Under water only: −0.18pp [−0.50, +0.10], keeps 71%, capital-hour tie. Selected margins flip sign across folds (−0.01 / +0.02 / +0.02) — no stable optimum. **Diagnosis:** both policies decide at minute 5 where the increment is +0.02; and a mean regressor on a fat-right-tailed payoff under-prices the option value of holding, so it sells the positions that produce the +20%s. → v3 (last pre-specified variant): decisions allowed only at t ≥ 120 / t ≥ 240, where the information actually is; time-stop given the same capital accounting.
- **RESULT, policy v3 (decisions only at t ≥ 120 / ≥ 240) — the learned monitor CLOSES: no EV gain, capital-efficiency only.** Best cell, MIN_T=240 under-water-only: EV **+0.47% vs +0.47%** (−0.00pp [−0.14, +0.12]), keeps 94% of winners' payoff, top-5% +5.68 vs +6.29, stops −4.20 vs −5.00, hold 13.2h vs 16.5h → EV per capital-hour 0.035% vs 0.028%. The no-model **time-stop @240m** gets most of it: +0.37% (−0.10pp), 86% kept, hold 11.4h, 0.033%/h. Margins still flip sign across folds. That best cell is one of 10 arms run (v1 A/B, v2 ×2, v3 ×4, time-stop) — a selected statistic — and it is a *tie*. **Verdict:** after 124 hand rules and now a learned model at the horizons where the path is informative, an early exit does not add money per trade. What it can do is return capital ~20–30% sooner at equal EV, and a 4-hour time-stop on under-water positions does that without a model. Worth shipping only when capital binds (more bands/venues/size).
- **Why exits can't convert the information:** every variant pays for its saved losses by selling the tail — winners' payoff kept 51–94%, top-5% spikes always below the bracket. The +20%s come from positions that looked mediocre early, and a mean estimate of forward payoff under-prices that option. Same lesson as `project_exit_converts_nothing`, now with the strongest possible attempt.
- **The direction the information CAN still convert — untested:** not cutting losers but *extending winners*. "Reaches +20% later" is visible from inside the position (AUC 0.72–0.77), and the bracket sells every winner at +10%. Test: at the minute the target is touched, if P(+20% later | path) > φ, hold with a trailing stop instead of taking profit; else take +10%. Needs an "at target touch" checkpoint added to `monitor_dataset.py`. Unconditional ladders failed (`ladder_stop.py`); this is the conditional version. → §4.6b.
- **Timing facts (all 7,403 spikes):** median stop at **412 min**, median target at 525 min; only 6.6% of stops inside 5 min, 15.9% inside 30 min, 26.6% inside 2 h. 74% of positions still open at 8 h. Stops are slow, not crashes — this is why every fast-cut rule failed.
- **Caution on the conditional tables:** "+3% at 30 min → 48% win" is mostly geometry (the target is now 6.8% away and the stop 7.8%), not an entry edge — consistent with wait-and-confirm entry being dead (`project_delay_scoring_dead`). It is valid for the HOLD/EXIT decision of an existing position only.
- Sub-questions worth answering first with the GBM, cheaply: does the first 5/15/30-minute drawdown predict a *stop* (not the win)? Does a second volume burst within the hour predict continuation?

### 4.6b Extend winners conditionally — hold through the target when the path says +20% is coming (RUNNING 2026-10-18)
- **Hypothesis:** the bracket sells every winner at +10%; "reaches +20% later" is visible from inside the position (AUC 0.72–0.77, §4.6). A conditional extension keeps the tail the bracket gives away. Unconditional ladders failed (`ladder_stop.py`) — this is the conditional version, and it acts only on winners, so it cannot sell the tail the way exits did.
- **Build:** add an "at first +10% touch" checkpoint to `monitor_dataset.py` (path state at that minute). Label: from there, does the high reach +20% before the low breaches a trail (peak −5%) or the window ends. Payoff if extended = +20%, or the trail price, or the close.
- **Policy:** at the touch, if P(+20% | path) > φ → extend with the trail; else take +10%. φ chosen on month M−1. Judged vs plain bracket on EV/trade, with the extension's own losses (gave back below +10%) reported separately.
- **Kill:** no EV gain at any φ chosen out of sample, or gain only in one month.
- **RESULT 2026-10-18 — CLOSED, null, and it corrects a claim in §4.6.** 998 bracket winners. Extending *every* winner with a peak−5% trail: CAP +9.96%, RIDE +10.01% vs the bracket's +10.00% — a dead tie (+0.07pp [−0.04, +0.20] over all spikes). Only **11.3%** of winners reach +20% before the trail; **76.5%** trail out (giving back up to 5pp); the two cancel. The conditional policy extended 3 of 293 winners — the model has nothing to say: **at the touch, +20% is not predictable** (entry+touch AUC 0.574, touch alone 0.495). The §4.6 line "reaches +20% later is visible from inside (0.72–0.77)" was measured over *all open positions*, where it mostly reflects whether the position reaches +10% at all; **conditional on already being a winner, the residual is noise.** Small-n hints only, not results: touches inside 15 min ran on 19% vs ~10% later (n=90); a touch bar closing above +12% ran on 26% with RIDE +14.4% (n=50).
- **Where this leaves exits — closed in both directions.** Cutting losers: no money (124 rules + learned v1–v3). Extending winners: no money (unconditional ladders, now conditional). The path carries information but the payoff geometry (thin tail, 5pp trail give-back, slow 7-hour stops) means no post-entry action beats the fixed bracket. **The system's entire edge is selection at the spike minute plus a fixed bracket.** Stop spending on post-entry rules; spend on selection quality in the top band, sizing, and new data.

### 4.6c No time cap — hold until a fixed or dynamic SL hits (RUNNING 2026-10-18)
- **Hypothesis (user):** the 24h window truncates winners (72.5% of +50% runners peak on days 4–7; 51% of positions hit neither level in 24h). Drop the target and the clock; exit only on a stop.
- **Arms, fixed in advance** (`research/exit_path/nocap_race.py`), horizons 7d and 14d, all 7.4k spikes with store coverage: reference B24 (+10/−5, 24h) and B24-15 (+15/−15); `FIX` SL −5/−10/−15% from entry, no target; `TRAIL` −10/−15/−20% from the running peak (initial stop = that far below entry); `HYB` hard −5% from entry *and* trail −15% from peak, whichever is higher. First-touch, conservative intra-bar order, funding 0.03%/day, fee 0.08% on all arms. Per band; **EV per trade and EV per capital-day**; share still open at horizon end; day bootstrap vs B24 in 0.95–0.98; monthly signs.
- **Kill:** no arm beats B24 on EV per capital-day in 0.95–0.98 with an interval clear of zero. Pass → state-dependent trail (supervised) next, never RL.
- **RESULT 2026-10-18 — the premise is right, the rule is not; CLOSED on capital-day, with two real findings.**
  *The tail beyond 24h is large:* in 0.95–0.98 the median peak goes 11.0% (24h) → 19.8% (7d) → 27.5% (14d); p90 39% → 73% → 103%; 43–55% of spikes peak ≥1.5× their 24h peak later. The user's observation is correct.
  *No stop-only rule converts it.* 0.95–0.98, n=277 (7d): B24 +0.97%/trade at **+3.91% per capital-day** (median hold 0.07 d). Fixed stops with no target bleed — FIX_5/10/15 all negative per trade and **lose on capital-day with intervals clear of zero** (−4.0 to −4.5pp). Trails earn more per trade (TRAIL_15 +2.32%, HYB +2.23%, +0.9–1.4pp over B24, intervals include zero) at 3–10× the capital time, so **worse per capital-day** (−1.2 to −3.1pp, ~). 14d horizon: same picture, slightly weaker. Kill criterion met.
  *Finding 1 — the shipped +15/−15 24h bracket beats the user's +10/−5 judging rule:* **+1.15pp [+0.15, +2.19]** per trade in 0.95–0.98, interval clear of zero, at 0.8 d median hold. Judging on +10/−5 understates the system; the bracket we run is the right one.
  *Finding 2 — the 0.99+ band flips from worst to best under a wide trail* (n=62): +10/−5 gives +0.24%; TRAIL_20 gives **+5.02% (7d) / +6.27% (14d)** per trade, 51–53% win, p90 +38%, max +114%. This is the "0.99 is trash" complaint resolved: the top percentile is the most *volatile* band — a tight stop kills it, a wide trail harvests it. One of 36 cells on 62 rows → hypothesis, not a result. → §4.6d.
  *Why it can't be banked yet:* every per-trade gain here costs capital time; the clean comparison needs a portfolio simulation with a position cap, and the 0.99+ cell needs the backfilled 2024–25 data (§4.11) before anyone sizes on it.

### 4.6d Band-dependent exit — wide trail for the top 1% — CLOSED 2026-10-18 (kill met; the shipped bracket stands)
- **Hypothesis:** the right exit depends on the band's volatility: 0.99+ (0% timeouts, 67% stops under −5%, p90 7d peak +123%) wants TRAIL_20 with no target; 0.95–0.98 wants +15/−15. A static map band → rule, not a learned monitor.
- **Test:** pre-register the two cells; judge on the backfilled 2024–25 spikes (out of sample for this hypothesis) and in a portfolio simulation with a concurrency cap so capital time is paid for. Kill: 0.99+/TRAIL_20 does not beat 0.99+/B24_15 on the new data.
- **RESULT 2026-10-18 (night), top 1% by within-month percentile, 7-day horizon, funding + fee charged:**

  | top 1% | 2024–25 (n=98) EV/trade · win · cap-day | 2026 (n=72) EV/trade · win · cap-day |
  |---|---|---|
  | **+15/−15, 24h (shipped)** | +1.16% · 51% · +2.26%/d | **+3.72% · 62% · +8.90%/d** |
  | TRAIL_15 | **+3.36%** · 43% · **+3.41%/d** | +4.02% · 49% · +4.89%/d |
  | TRAIL_20 | +2.20% · 43% · +1.24%/d | +4.67% · 44% · +2.99%/d |
  | HYB (−5% hard + −15% trail) | +1.88% · 27% · +4.84%/d | +1.19% · 26% · +3.35%/d |
  | FIX_5 (tight stop, no target) | **−2.73%** · 11% | **−1.24%** · 8% |

  Reading: **the top 1% is strongly positive under every sane exit in both years** — the edge is the selection; the exit choice among trails and the +15/−15 bracket is second-order and year-dependent (trails ahead per trade in 2024–25, the bracket ahead per capital-day in 2026). The one rule that destroys the band in both years is the tight fixed stop. The TRAIL_20 "+5–6%" hint survives in 2026 (+4.7% / +5.3% at 14d) but not in 2024–25 (+2.2%); the bracket itself is +3.7% in 2026. 0.95–0.98 under +15/−15 flips sign by year (−1.25% / +0.80%) — not reliable money.
- **CIs (day bootstrap, top 1% vs the shipped +15/−15):** no trail clears zero in either year — TRAIL_15 +2.19pp [−0.34, +4.82] (2024–25), +0.31pp [−2.42, +3.11] (2026); TRAIL_20 +1.06pp [−1.52, +3.82] / +0.98pp [−2.67, +4.76]; per capital-day the trails are *behind* in 2026 (TRAIL_20 −5.99pp [−12.59, +0.00]). Two arms are significantly **worse** than +15/−15 at the top: the tight fixed stop (−3.88pp [−6.14, −1.55] in 2024–25; −10.2pp per capital-day in 2026) and the user's +10/−5 rule in 2026 (−3.19pp [−5.84, −0.69]). **Kill criterion met → closed. Keep +15/−15 at the top; never a tight stop there.** The exit question is now closed in every direction on 24 months of data.

### 4.7 Pre-spike / sub-minute structure
- Sub-minute reconstruction of the spike minute from aggTrades (18 GB on disk): the model sees that minute as one bar. Does intra-minute shape (first 10 s share of volume, number of distinct price levels) add AUC?
- Order-book snapshots at the spike (binance books are already held): imbalance, depth consumed.

### 4.8 Hyperliquid
- When capture matures: wallet features (distinct buyers, top-wallet share, new-buyer share), then retrain the HL head with full features. Compare to pooled at equal trades.
- Per-venue bracket for the small venues (okx +0.73pp) — low priority, small money.

### 4.9 Sizing and portfolio (RUNNING 2026-10-18)
- Kelly-style sizing on scorer percentile (worked on BSC: multiplicative bonuses, never exclusion gates). Concurrency cap per day; correlation inside a burst.
- **Test, fixed in advance** (`research/sizing/band_kelly.py`): bands 0.85–0.89 / 0.90–0.94 / 0.95–0.96 / 0.97–0.98 / 0.99+; causal f* = mean/var of the band's payoff from months < M; compounding over the judged months for flat-2%-on-≥0.85, flat-2%-on-0.95+, Kelly-proportional at the same mean stake, Kelly-proportional 0.95+ only, half-Kelly absolute. Judged on growth per unit of max drawdown.
- **Kill:** Kelly-proportional does not beat flat-on-0.95+ on growth/DD.
- **RESULT 2026-10-18 — CLOSED: flat stake on 0.95+ wins; Kelly-shaped allocation loses on growth/DD; the lower bands are a pure drag.** Per band (full sample): 0.85–0.89 EV −0.66% f*<0 · 0.90–0.94 −0.40% f*<0 · **0.95–0.96 +1.09%** (win 36.7%) · 0.97–0.98 +0.54% · **0.99+ −0.00%** (win 33%, **stop 67%, timeout 0%**, n=66). Compounding over Apr–Oct: flat 2% on ≥0.85 **−6.1%** log growth; flat 2% on 0.95+ +2.0%, DD 1.9%, growth/DD **1.07**; Kelly-proportional at the same mean stake +7.2% but DD 8.7%, growth/DD 0.83; half-Kelly absolute (mean stake 90% of equity) +21% with **60% drawdown** — estimation error dominates at this sample size. Nominal f* ≈ 2× notional because the per-trade loss is capped at −5%; realised drawdown says size far below it.
- **SUPERSEDED 2026-10-18 by the 24-month data (§4.11):** on 2× the rows and a stationary percentile, **0.99+ is the best band in both years** and 0.95–0.96 is negative in both. The sizing conclusion that survives: flat stake, concentrated at the very top (top 1–3% per period), under +15/−15; nothing below.
- ~~**The 0.99+ anomaly**~~ (n=66, SE ≈ 0.9pp, so not yet distinguishable from +1%): the very top percentile resolves *every* time (0% timeouts) and stops two-thirds of the time — the most *volatile* band, not the most profitable. This is the signature of the user's day-one complaint that 0.99 picks were "trash". Worth one cheap follow-up on the live percentile (`pct_live`) before anyone trusts it either way. **Done:** on the independent live sample (Binance since Sep 11, banded by `pct_live`) 0.99+ is n=11, win 18%, **stop 82%, timeout 0%**, EV −2.27% ±1.83. Same signature — always resolves, mostly by stopping. Two independent samples, both tiny, both pointing the same way: treat 0.99+ as the most volatile band, not the best, until there is enough data to say otherwise.

### 4.11 Data: more episodes without downloading anything (found 2026-10-18; backfill DONE, reproduced)
- `research/data/backfill_spikes.py` re-implements the scan from the live code (detector constants, `featurize.per_symbol` on the engine's 31-day slice, `featurize.market`, `outcome`, first-touch races for +10/−5 and +15/−15; `has_spot` from the spot store's listing time). It must reproduce the known Sep 2025–Sep 2026 set — recall/precision on (symbol, ts), per-feature agreement, race verdict agreement — before the 2024–25 rows are used. Known approximation: top-50 exclusion uses today's CoinGecko rank.
- **Reproduction PASSED (2026-10-18):** on the Sep 2025–Sep 2026 overlap, recall **99.1%**, precision **97.6%**; every miss/extra is exclusion-list drift (ENA/QNT/BTW now top-50; ASTER/1000SHIB/M no longer). Feature agreement on 9,078 matched rows: 100% on r5, qv, s_rng, m60, pos24, from_hi7, ret_30d, has_spot, n_today, entry, max_gain, min_draw, end_ret; 96–97% on best_day_30d, age_days, mkt60, since_last (pool/first-bar differences); 66% on `sofar` (same-minute ordering ties, documented in featurize). **+10/−5 verdicts agree 100%.** The rebuilt set is `out/backfill_spikes.parquet`: **17,069 spikes**, 499 symbols, 2024-08 → 2026-09 — **+7,900 new** (Aug 2024–Sep 2025). Base win rates +10/−5: 2024 11.4%, 2025 12.4%, 2026 13.1%; +15/−15: 5.1% / 7.1% / 8.6%.
- **24-month scoring (`research/data/causal_pct.py`) — diagnostics, 2026-10-18:** the rebuilt scorer ranks the *same* 2026 rows as well as the original (Spearman 0.937; AUC 0.703 vs 0.690). A 24-month OOF distribution **inflates 2026 bands** (≥0.95 holds 9.6% of 2026 spikes, ≥0.99 2.2%; stationary would be 5% / 1%) because 2026 scores run higher than 2024–25's — a calibration artifact, not a ranking change; live `pct_live` (trailing 30 d) does not have it. Training start 2024-08 vs 2025-09 moves 2026 AUC by < 0.012: **more history neither helps nor hurts ranking.**
- **CORRECTED band picture, within-month percentile (stationary), 2× data:** the only robustly positive band is the **top 1%** — EV10 +1.12% (2024–25, n=98) / +0.55% (2026, n=72); **EV15 +1.26% / +3.81%**; top 1%/month under +15/−15 is +2.4 to +3.8% across all four training windows. 0.97–0.98 is positive only in 2026 under +15/−15 (+1.49%). **0.95–0.96 is negative in both years** (EV10 −0.34% / −0.74%; EV15 −2.04% / +0.32%). Yesterday's "0.95–0.96 sweet spot, 0.99+ zero-EV" (§4.9) was a 10-month, 166/66-row artifact. **The frozen 0.95 operating point and the band map need re-examination on this basis** — the money is in the top 1–3% per period, under +15/−15.
- Bursts at the top hold in both years (5+ partners win 30% n=10 / 75% n=8 vs solo 25% / 27%). Threshold-vs-quota is unresolved: a stationary band *is* a per-period quota; the robust statement is "trade the top ~1–3% per period".
- The kline store (536 symbols, 465M 1-min bars, 16.7 GB) starts **2024-08-04** for 450 symbols; the spike dataset starts **2025-09-15**. ≈13 months of stored history were never scanned → plausibly **~9k more spikes**, doubling every sample-size-limited result in this ledger (band EVs, 0.99+ anomaly, bursts at the top, monitor folds).
- The 39 scorer inputs (`predict5.FEATS`) are kline-derived (`live/featurize.py`), including the three order-flow fields Binance klines carry historically; `has_spot` needs a listing-date source or the current spot list as an approximation. External snapshots (OI, funding, top-trader ratios) in `prespike50.csv` will be missing for 2024–25 — those are not in FEATS.
- **Also unexploited:** 18 GB of aggTrades (sub-minute) on disk; `data/live_research/books` (binance order books at spikes).
- **Plan:** re-run the spike scan + featurize over 2024-08 → 2025-09, race the outcomes, extend walk-forward to ~24 months. Then re-run the band and burst tables first (cheapest, most sample-starved). Watch for regime drift: 2024–25 may differ from 2026.
- **Other data quality levers, by value:** (1) this backfill; (2) fix the venue feature gap so hyperliquid/bybit/okx rows carry order-flow features (`project_venue_feature_gap`); (3) sub-minute fills from aggTrades for honest slippage on entries/exits; (4) store flush hourly + on shutdown so live rows stop losing days; (5) version control.

### 4.12 THE AGENT on the ≥0.85 pool (user's brief, 2026-10-18 — RUNNING)
- **Brief (user):** the research bands (top 1–3%) are not trusted — they lost live. Pool = everything the scorer rates **≥ 0.85** (~5 Binance calls/day). After that, an **agent** decides: best entry, cut the loss if it is going to dump, let the big ones run. Goal: catch big spikes and win big. Judged on live behaviour.
- **What the 24-month data already gives the agent:** the post-entry path carries real information (the one result that scaled); in the broad pool a −15% trail beat the +15/−15 bracket in *both* years (0.85–0.89: +1.26% / +0.36% vs +0.20% / +0.01%), the opposite of the narrow top.
- **Build:** (1) `research/agent/build_paths.py` — exact minute paths, 30 min before → 7 days after, for every pool spike; (2) `entry_policies.py` — immediate vs confirmation vs volume-confirmation vs pullback, same exit, EV per trade *and* per signal; (3) dump detection from the path with the exit judged on loss size and drawdown as well as EV; (4) runner management (trail / no cap); (5) shadow beside live alerts before any position is touched.
- **(1) DONE:** 2,406 pool spikes (≥0.85 within-period), Nov 2024 → Sep 2026, 3.5/day, 100% with the full 7-day path. `out/agent_paths.npz`, `out/agent_pool.parquet`.
- **(2) ENTRY — CLOSED 2026-10-18: immediate entry stands.** Confirmation (5/15/30 min, ±1% hold) and volume-confirmation: flat or negative per signal in both years. **Pullback limits looked like the first entry win of the project (+0.50pp per signal, intervals clear of zero in both years) and it was an artifact:** the fill window included the bar whose own mid defined the limit. With the window starting the next bar and a trade-through fill, every pullback variant is *worse* than immediate (−1%/120m through: −0.43pp [−0.68, −0.21] under the bracket, −0.67pp [−1.08, −0.29] under the trail). Consistent with `project_entry_is_now` and `project_limit_entry_dead`. **Rule for the ledger: a limit fill may only be checked from the bar after the bar that set the limit, and should require trading through.**
- **(4) RUNNERS — a 15% trail beats the +15/−15 bracket on this pool** (`agent_policy.py`, immediate entry, funding + fee, 2,095 spikes in months with a walk-forward model): pooled EV **+0.67% vs −0.09%**, **+0.76pp [+0.11, +1.43]** — clears zero; 2024–25 +1.08pp [+0.12, +2.09] clears; 2026 +0.41pp [−0.36, +1.27] does not. Win rate lower (39% vs 45%), winners bigger (payoff kept 94–105%), worst-5% slightly better (−14.4% vs −15.1%), hold 2.1 d vs 0.8 d; per capital-day +0.31%/d vs −0.12%/d. This is the opposite of the top-1% result (bracket won there) — **on the broad pool the trail is the right default.**
- **(3) DUMP CUT — first run inconclusive by design:** the P(stop) model is real (AUC 0.67 at 5 min → 0.79 at 12 h) but the threshold grid (0.5–0.9) sat above a 12%-base classifier, so the cut fired on 0–6% of positions and changed nothing. One hint at θ=0.5 in 2024–25: avg loss −7.17% → −6.69%, max DD 10.2% → 7.9% at equal EV — the risk-reduction shape wanted. Rerun at θ = 0.2–0.5 done:
- **(3) DUMP CUT — it is a risk control, not an EV source.** With the trail as the base, cutting at P(stop) > θ at checkpoints: pooled EV +0.56–0.59% (vs trail alone +0.67%, bracket −0.09%; vs bracket still clears zero at θ 0.2/0.25/0.35/0.4), **average loss −8.8% → −7.0% (θ=0.2), worst-5% −14.4% → −13.8%, max DD 11.7% → 10.9%, hold 2.1 → 1.8 d**, at the cost of ~0.1pp EV pooled and of selling some runners (winners' payoff kept 73–85% vs 94%). In 2026 the cost is larger (EV +0.29–0.40% vs trail +0.60%; kept 61–73%) for a bigger risk gain (avg loss −6.5% vs −8.6%, DD 8.1% vs 11.6%). Under the *bracket* the cut is EV-neutral pooled and slightly negative in 2026 — the cut only pays its way when the trail is there to pay for it. **θ is a risk-appetite dial, not an optimisation.**
- **AGENT v1 = immediate entry · 15% trail · cut at P(stop) > θ, θ chosen on month M−1** (selected θ stable: 0.2–0.25 in 15 of 19 months). Pooled, 2,095 spikes: **EV +0.82% vs bracket +0.09% (+0.74pp [+0.11, +1.40])**, win 38%, avg loss −7.3% (bracket −7.8%, trail −8.8%), worst-5% −14.1%, **max DD 9.8% (bracket 11.2%)**, cuts 21%, hold 1.8 d. 2024–25: +1.18% (+1.26pp [+0.28, +2.31]). 2026: +0.46% vs +0.27% (+0.19pp [−0.58, +0.98]) with avg loss −6.9% vs −8.4% and DD 8.7% vs 11.2% — an EV tie with materially less risk. At ~3.5 signals/day ≈ +2.9%/day per unit stake pooled (2026 ≈ +1.6%/day) before slippage.
- **Slippage sensitivity (0.30% round trip instead of 0.08%):** agent v1 pooled **+0.64% vs bracket −0.13% (+0.78pp [+0.15, +1.44])**, max DD 10.2% vs 15.2%; 2024–25 +1.05% (+1.35pp [+0.34, +2.37]); 2026 +0.24% vs +0.05% (+0.19pp ~). The trail alone +0.45% (+0.76pp, clears). The edge absorbs ~4× the base friction; the bracket does not (it goes negative). **Step 5 (shadow) next: standalone process reading live.db, logging enter/hold/cut/trail-exit per minute beside the live system; θ = user's risk appetite (default 0.25).**
- **(5) SHADOW DEPLOYED 2026-10-18, θ = 0.25 (user's choice pending; restart with `--theta`).** `live/agent_shadow.py` — standalone process, touches no live-app code and no position: every Binance alert ≥ 0.85 is paper-traded by agent v1 from Binance REST 1-minute bars, decisions replayed deterministically (restart-safe), logged to `live.db agent_log`. Live P(stop) model `live/models/agent_pstop.joblib` (17,113 rows through 2026-09; walk-forward AUC Jul 0.74 / Aug 0.59 / Sep 0.74 — August was a weak month for the model). Shared feature code `live/agent_features.py`; tests `live/test_agent_shadow.py` (15). Start: `nohup ./.venv/bin/python -m live.agent_shadow --theta 0.25 > live/logs/agent_shadow.log 2>&1 &` (pid in `live/logs/agent_shadow.pid`). **Not auto-started after a reboot** (§4.10). Read with `research/agent/shadow_verdict.py` — not before a few dozen closed positions over >1 week (~Nov 15). First tick: 8 closed positions from the past week, all losses (−4.7% to −13.5%); two cuts fired at t=5 at −10% and −13% — dumps in the current regime are fast, and the trail alone would have taken −15% on them.
- **Replay of the first week (14 closed, Oct 14–17; forward logging starts 2026-10-18):** agent −6.6% vs bracket −5.3% (noise at n=14), but **the cut sold two winners at minute 5** — ZK (cut −1.7%, bracket +14.9%) and LAB (cut −2.4%, bracket +11.7%); 5 of 8 cuts fired at t=5, where the model is weakest (AUC 0.65–0.67) and stops are far off (median 7 h). Same mechanism the 2026 backtest showed (winners' payoff kept 65%). **Pre-registered test RUNNING:** cut allowed only from t ≥ 30 / 60 / 120 min (`CUT_MIN_T`). Kill: no gain in 2026 winners' payoff kept at ≤ 0.1pp EV cost. The shadow's θ stays 0.25 until this returns.
- **RESULT: passes, with EV up.** Agent v1 (θ on M−1) by earliest cut: t≥5 → 2026 kept 65%, EV +0.46%, pooled +0.82%; **t≥30 → kept 72%, EV +0.58%, pooled +0.88%**; t≥60 → 74% / +0.47% / +0.86%; t≥120 → 77% / +0.51% / +0.88%. Loss protection given up is small (pooled avg loss −7.3% → −7.7%; trail alone −8.8%). **Adopted `--cut-from 30`** (smallest change that removes the observed mechanism, best 2026 EV); shadow restarted 2026-10-18 with θ 0.25, cut from 30 min; log rows carry `agent-pstop-v1/cutfrom30`. Tests 16/16.

### 4.10 Infrastructure (unblocks everything above)
- Flush in-memory bars **hourly and on shutdown** (reboots cost a day each).
- **After any reboot, four things must be restarted by hand today:** the live app (`live/run.sh start`), the Cloudflare tunnel, the store refill for the gap, and the shadow agent (`nohup ./.venv/bin/python -m live.agent_shadow --theta 0.25 > live/logs/agent_shadow.log 2>&1 &`). The shadow replays safely from `agent_log`, so a gap costs only the minutes it was down.
- systemd units for the live app, tunnel and refill; named Cloudflare tunnel for a permanent URL.
- Version control for `market-intel` (0 files tracked).

---

## 6. Overnight plan — 2026-10-18 night (user asleep; loop running)

**Goal:** one system that catches the big spikes and wins big, cuts the dumps, and does it live — on the ≥0.85 pool, judged on forward live results. Agent v1 is the candidate; tonight either makes it more likely to hold up live or makes the live measurement trustworthy.

**Approvals (user, 2026-10-18 ~04:00 JST):** items 6 and 7 approved ("1. Yes"); loop approved ("Go"). User's constraint: capital is scarce — **nothing goes live without the shadow earning it**; protect capital over speed.

**Rules for the night:** no change to the live operating point, bracket, alerter or any position; the shadow agent keeps running (θ 0.25, cut from 30 min); every test pre-registers its kill criterion; walk-forward, equal trades, day bootstraps; long compute runs in the background.

| # | item | status |
|---|---|---|
| 1 | Second-market validation: backfill bybit / okx / aster spikes, trail-vs-bracket and agent v1 on those pools | **done — FAIL (K1, K2 hit; K3 ok).** Pools (within venue-month pct ≥0.85, nothing re-fitted): bybit 115, okx 66, aster 51 = 232 spikes / 72 days. Pooled: BRACKET +0.92%, TRAIL15 +0.20% (−0.71pp [−2.39,+1.01]), agent v1 +0.43% (−0.47pp [−2.18,+1.35]). The **cut transfers** (saved P(stop) AUC 0.72 at t≥30; agent−TRAIL15 +0.24pp pooled, positive on okx +0.73 [+0.25,+1.33] and aster +0.32 [0.00,+0.81]); the **trail base does not** (negative on all three venues; also only −0.10pp on Binance in the same 3 months). Follow-up CUTB = bracket + cut: +0.02pp pooled [−0.53,+0.61] — not proposable. Underpowered (CI ±2pp) but the sign is consistent. `research/venues/second_market.py`, `out/second_market.json`, logs `out/logs/second_market*.log` |
| 2 | Realistic entry fills from aggTrades vs the assumed mid-of-next-bar | **done — entry assumption stands.** 838 pool spikes (Mar 2025–Sep 2026) with aggTrades on the entry day. Taker-buy VWAP in the 5 s after next-bar open + latency: 1 s −1 bp med / −4 mean; **2 s +2 med / −4 mean**; 5 s +4 / −1; 10 s +8 / +1 (vs mid). Bracket EV from the fill vs from the mid: +0.07 / −0.02 / −0.16 / −0.19pp. Mid is unbiased but single fills are noisy (p90 +115 bp; "swept to the top of the window" +60 bp mean). By band at 2 s: 0.85–0.94 +2 bp mean, 0.95+ −14 bp (fills *better* than mid at the top). Pre-registered bar (30 bp / −0.3pp) not approached. `research/entry/fill_realism.py`, `out/fill_realism.json` |
| 3 | Session-of-day as a scorer feature, equal trades, 24 months | **done — DO NOT ADD.** BASE (41 live inputs) vs TIME (+ hour sin/cos + weekend), monthly q90 walk-forward, within-month bands (equal trades by construction), 15,944 spikes. Pool ≥0.85 EV15: 2024-25 −0.04pp [−0.24,+0.16], 2026 −0.14pp [−0.32,+0.03], pooled **−0.09pp [−0.22,+0.04]**; ≥0.95 +0.21pp [−0.16,+0.57]; top-1/day +0.58pp [+0.22,+0.93] (+0.66 in 2024-25, +0.48 in 2026). Pools overlap 92%. Reading: time-of-day only re-orders the extreme top, which the user does not trade; on the pool it is nothing. `research/features/session_feature.py`, `out/session_feature.json` |
| 4 | Agent knobs offline: trail 10/15/20, θ by band, partial profit at +20% | **done — keep agent v1 as is (adoption rule: beat v1 with lower bound >0 in both years → none).** 2,095 pool spikes with walk-forward P(stop). Pooled vs agent v1: TRAIL10 −0.60pp [−1.12,−0.09], TRAIL20 −0.28 [−0.79,+0.26], TRAIL15 alone +0.04 [−0.17,+0.29] (the cut helps in 2024-25 +0.06, hurts in 2026 −0.15 — a wash), PART50@20+TRAIL15 −0.17 [−0.44,+0.13] (+cut −0.21 [−0.40,−0.03]), θ chosen on M−1 −0.09 [−0.22,+0.04], θ by band (0.85–0.94 / 0.95+) −0.07 [−0.19,+0.06]. 15% is the right width; taking half at +20% gives away the runners; band-specific θ adds nothing. `research/agent/knobs.py`, `out/agent_knobs.json`, P(stop) cache `out/agent_pstop_wf.parquet` |
| 5 | Agent-shadow page on the dashboard | **done, deployed 04:38 JST.** `/api/agent?days=N` + `#agent` section under the scoreboard: agent v1 vs bracket vs a derived **bracket + cut** arm (cut exit when it came before the bracket resolved), exits, median minutes, last 15 closed. Test `live/test_agent_page.py`. First read (57 closed / 55 with reference, Oct 10–17): **agent −5.31%/trade, win 19% vs bracket −4.10%, win 25%; agent − bracket −1.10pp (naive ±2.33pp)**; exits trail 43 / cut 14; median 1,277 min. One bad week, not a verdict — but the direction is against the agent so far. **Calibration against 79 backtest weeks (≥15 pool spikes):** a week with agent mean ≤ −5.3% happens 10% of the time, agent − bracket ≤ −1.1pp 34%, agent < bracket 47%, win ≤ 19% 13%; weekly diff median +0.14pp, p10 −3.6pp, p90 +5.2pp. The live week is a bottom-decile week, consistent with the backtest's own spread; the per-trade edge is small against week-to-week noise, so the shadow needs ~8–10 weeks, not one |
| 6 | Hourly + on-shutdown bar flush; supervisor for the four processes (deploy after tests) | **deployed 04:38 JST** (tests: `live/test_ops.py` 7/7, `test_agent_page.py` 2/2, legacy 16+22+alerts+featurize all pass). `live/ops.py`: SIGTERM/SIGINT → `flush_all` (every venue's tail before the current minute → store, research rows → disk), hourly `snapshot_tails` → `data/klines/tail/<venue>.parquet` (cheap; a full Binance store rewrite is 16 GB so no hourly merge), `restore_tails` before the gap fills. `live/supervise.sh` in cron `*/5` + `@reboot` (pid files + health URL only): restarts app (down, or Binance feed >30 min stale), cloudflared (writes new URL to `live/logs/tunnel_url.txt`), shadow agent; Telegram via `live/notify.py`; daily store scan after 01:00 UTC. **Scan finding:** first run flagged 55 holes — 40 were the unflushed window (scan now stops at the daily cut and covers all 536 symbols); the **real holes: 138 across 7 ranges — Oct 8 19:28→Oct 9 23:00 (46 symbols), Oct 11 16:00→Oct 12 09:00 (46), Oct 12 13:00→22:59 (44), Oct 12→Oct 14 (BCH, TAO)** — being refilled from REST (`out/logs/hole_fill.log`). Any recent-performance read over Oct 8–14 was on holed data for ~45 symbols. Shutdown flush verified on restart #2 (see report); recorder dict-mutation bug fixed and deployed on restart #3 |
| 7 | market-intel under version control (.gitignore for data/.venv/out, commit) | **done** — commit `a6ab00a` on `develop`, 292 files, no stores/secrets/binaries (checked: no `.env`, `live.db`, `.joblib`, nothing >5 MB) |

**Morning report (2026-10-18, loop finished 05:00 JST; all four processes healthy, supervisor on cron):**

*What was done (all seven items; every test pre-registered; nothing live changed except the approved reliability deploy):*
1. **Second market — FAIL for the trail, PASS for the cut.** On bybit/okx/aster pools (232 spikes, nothing re-fitted) TRAIL15 is −0.71pp vs the bracket and agent v1 −0.47pp; the P(stop) cut transfers (AUC 0.72; agent beats TRAIL15 on every venue). Bracket+cut: +0.02pp — nothing to propose. CI ±2pp: the sign is consistent, the size is not resolvable.
2. **Entry fills are honest.** Real 2-second taker fills on 838 aggTrades days: +2 bp median / −4 bp mean vs the mid we assume; bracket EV −0.02pp. No haircut needed; >5 s latency starts to cost.
3. **Time-of-day as a scorer input: DO NOT ADD.** −0.09pp on the ≥0.85 pool at equal trades; only top-1/day gains, which you do not trade.
4. **Agent knobs: keep v1.** Trail 10/20, half-off at +20%, θ by band, θ chosen monthly — none beats v1 in both years; 10% trail costs −0.60pp.
5. **Dashboard** now has a *Shadow agent v1* section (agent vs bracket vs bracket+cut, last 15 positions) at `/`.
6. **Reliability deployed:** clean shutdown flush (SIGTERM), hourly tail snapshots + restore on start, `live/supervise.sh` in cron every 5 min and at reboot (restarts app / tunnel / shadow, Telegram note on each action, daily store scan). You will get the new tunnel URL by Telegram whenever the tunnel restarts.
7. **Version control:** commits `a6ab00a` (first tracked tree) and `d68a9ae` (tonight's work) on `develop`; `.gitignore` keeps data/stores/models/.env out.

*Data quality finding:* the store had **real holes on Oct 8–9, Oct 11–12 and Oct 12–14 for 46 symbols** (34 excluded majors + 12 universe symbols such as 1000SHIB, STG, STORJ). Refilled from REST overnight (`out/logs/hole_fill.log`). One false Telegram alert went out at 04:40 JST from the first scan (it counted the unflushed window); the scanner is fixed.

*Live shadow, first week (Oct 10–17, 57 closed):* agent −5.31%/trade, win 19%; bracket −4.10%, win 25%; agent − bracket **−1.10pp**. Against 79 backtest weeks this is a bottom-decile week (10% of weeks are ≤ −5.3%; 34% have diff ≤ −1.1pp). Not a verdict; it needs 8–10 weeks.

*What needs your decision:*
- **θ** (0.25 running; 0.20/0.40 were the alternatives) — keep 0.25 until the shadow has a month; nothing tonight argues for a change.
- **Whether the agent's trail is worth keeping at all** off-Binance: the honest reading is that the trail's edge is Binance-only (and small in 2026) while the *cut* is the robust part. Options: (a) keep agent v1 in shadow as is; (b) add a second shadow arm "bracket + cut" (zero live risk; the dashboard already derives it from the same log). I recommend (b) alongside (a).
- **Hole refill done (05:45 JST):** 75,875 + 46,874 + 33,434 bars written across 536 symbols for the three ranges; rescan up to the daily cut: **0 holes**.
- **Clean shutdown verified (restart #2, 04:46–04:51 JST):** SIGTERM → Binance tail flushed for 490 symbols in ~3 min, all venues written, snapshots taken (1,960 / 1,936 / 1,024 / 1,092 / 541 rows), `clean shutdown` logged; store end moved from Oct 17 03:59 to 19:45 UTC (= the minute before the signal); on start the snapshot was restored and the gap fills had nothing to fetch. A stop now costs ~4 min and loses nothing.
- **Bug found in the old log and fixed:** `live/recorders.py` iterated the same dict the spike hook mutates — 47 × "research minute failed" in a week, each dropping that minute's books/OI/snapshots; now a copy. Deployed with a third clean restart (04:54–04:58 JST, flush 212 s, tails restored, feed live). Commits `a6ab00a`, `d68a9ae`, `00d53de`.

### 4.13 Agent actions from the dump model: SHORT FLIP and PYRAMID (pre-registered 2026-10-18 19:30 JST, before results)

**Why:** the P(stop) cut is the only agent component that replicated off Binance (§6 item 1); the trail did not, and selling runners early hurt (§6 item 4). Two actions that lean on those facts, offline on the same arrays (`research/agent/flip_pyramid.py`):

- **FLIP(θs):** at the first checkpoint t ≥ 30 min with P(stop) > θs ∈ {0.40, 0.50, 0.60}, close the long (as the cut) **and open a short** at that close. Short exits: (a) mirror bracket −15/+15 within 24 h, conservative tie; (b) 15% trail from the running low, 24 h. Costs 0.08% + 0.03%/day on the short too (no funding credit assumed).
- **PYRAMID(θp):** at checkpoints t ∈ {30, 60, 120, 240}, if the position is ≥ +5% and P(stop) < θp ∈ {0.05, 0.10}, add one unit at the close; both units follow agent v1 (15% trail + cut). Compared **per unit of capital deployed** (PnL / units), not per trade.

**Judging:** Binance 24 m with walk-forward P(stop), per year and pooled; then bybit/okx/aster pools with the saved live model. Day bootstraps vs agent v1.
**Kills (pre-registered):** FLIP — the short leg's own EV per flip ≤ 0 pooled, or negative in either year, or ≤ 0 on the three venues pooled → shorting the dumps is dead. PYRAMID — per-unit EV ≤ agent v1 per-unit EV pooled, or lower bound ≤ 0 in either year, or negative vs agent on the venues → do not add to winners. Adoption into the shadow design only if a variant survives all three.

**RESULT (2026-10-18 19:50 JST): both killed.**
- **FLIP — dead.** The short leg's own EV: 2024-25 +1.8 to +2.1pp per flip (n 32–45, CI wide), **2026 −3.1pp (θ 0.4, n 52), −4.3pp (θ 0.5, n 24)**, pooled −0.5 to −0.8pp; venues +2.4pp on 11 flips (noise). Combined arm vs agent v1: −0.04pp pooled, −0.17pp in 2026. The dump model ranks *which* positions will stop, but by the time P(stop) is high the price has already done most of the falling (the cut is executed at a −5…−13% close); what follows is not a shortable trend. Shorting the dumps is closed.
- **PYRAMID — dead.** Per unit of capital it is strictly worse: **−0.43pp [−0.49,−0.38] (θp 0.05) and −0.53pp [−0.60,−0.47] (θp 0.10) pooled, negative in both years and −0.78/−0.97pp on the venues.** Per trade (2 units) it is a wash (+0.05 / +0.17pp, CIs include 0): the second unit enters +5% higher and leaves on the same trail, so it is simply a worse trade than the first. Adding to winners does not raise return on capital.
- Together with §6 items 1 and 4: on this pool the agent's possible actions are exhausted offline — immediate entry, one unit, 15% trail, cut from 30 min. What remains is the live shadow verdict and selection.
`research/agent/flip_pyramid.py`, `out/flip_pyramid.json`, `out/logs/flip_pyramid.log`.

### 4.14 Select the pool for the agent's horizon (pre-registered 2026-10-19, before results)

**Why:** every action lever is exhausted (§4.13). The scorer still ranks on the **24 h** peak (built for the bracket) while the agent holds up to **7 days** on a 15% trail, and big pumps peak on days 4–7 ([[24h window is WRONG]]). The pool has never been selected for what the agent harvests.

**Design** (`research/selection/horizon_selector.py`), 24 months Binance, walk-forward by month, same monthly HistGBR and inputs as the live scorer:
- **A (today):** q90 on log1p(24 h peak), 1-day label embargo.
- **C:** q90 on log1p(**7-day** peak from entry), 7-day embargo (only spikes whose 7 d window closed before month M).
- **B:** squared-error regressor on the **TRAIL15 realised net** (clipped −30%…+100%), 7-day embargo.
Pool = within-month percentile ≥ 0.85 under each score → **identical trade count per month**. Every spike gets bracket / TRAIL15 / agent v1 outcomes from its own minute path; agent v1's cut uses one walk-forward P(stop) model trained on all spikes (months < M), so the three pools are judged by the same agent.

**Adoption (pre-registered):** C or B replaces A in the shadow design only if agent-v1 EV per trade improves vs A with **day-bootstrap lower bound > 0 pooled AND the point difference ≥ 0 in both 2024-25 and 2026**. Secondary (reported, not decisive): share of the pool reaching +20% / +50% inside 7 d, worst-5%, overlap with A. Otherwise the 24 h selector stays.

**RESULT (2026-10-19): KEEP A — neither alternative passes.** 15,335 spikes Dec 2024–Sep 2026, pools ≈2,270 each (equal count by construction).
| pool | agent EV | TRAIL15 | bracket | +50% in 7 d | overlap A | agent vs A (day boot) |
|---|---|---|---|---|---|---|
| A 24 h peak (today) | +0.19% | +0.32% | −0.28% | 15.0% | 100% | — |
| **C 7-day peak** | **+0.52%** | +0.73% | −0.00% | 15.6% | 63% | **+0.33pp [−0.23,+0.88]**; 2024-25 +0.37, 2026 +0.27 |
| B TRAIL15 net | −0.05% | +0.04% | +0.32% | 10.0% | 32% | −0.24pp [−0.98,+0.49] |
- **C leans right in both years but fails the lower-bound test**, and month by month it is a coin flip: **C > A in 12 of 22 months, median +0.10pp**; the mean is carried by Apr 2025 (+5.1pp; without it the mean is +0.11pp). Swapped spikes (27% of the pool): only-C +0.58% vs only-A −0.32%. Not enough to change the scorer.
- **B (rank on the trail's own result) is worse** — it picks calmer spikes (+50% in 7 d drops to 10%) that the bracket likes and the trail does not.
- **Side finding — the cut costs EV on Binance again:** with one P(stop) trained on all spikes, agent < TRAIL15 alone in every pool (A −0.13pp, C −0.21pp). Same sign as §6 item 4 (TRAIL15 alone +0.04pp over v1). The cut is a loss-size dial, not an EV source on Binance; off-Binance it was the only part that helped (§6 item 1).
- Levels are not comparable across harnesses (this one recomputes A with a 1-day label embargo and includes Dec 2024–Feb 2025, when the agent lost −3.8…−4.4% per trade); only within-harness differences count.
`research/selection/horizon_selector.py`, `out/horizon_selector.json`, rows `out/horizon_selector_rows.parquet`, path cache `out/sel_spikes.parquet` + `out/sel_ckpt.parquet` (all 17k spikes, 7 d outcomes — reusable for any further selection test).

### 4.15 Positioning at the spike: open interest, long/short ratios, taker flow (pre-registered 2026-10-19, before results)

**Why:** every action lever is exhausted (§4.13) and the horizon swap was an "almost" (§4.14). The 39 scorer inputs are all kline-derived; **who is positioned** has never been in the scorer. Hypothesis: a spike made by shorts being squeezed (open interest falling, crowded shorts) and one made by fresh leveraged longs (open interest jumping) follow through differently over 7 days. Data on disk: `data/metrics/um` (Binance archive, 5-min OI, top-trader position/account ratios, global account ratio, taker buy/sell ratio; 530 symbols, 100% coverage Aug 2024 → Sep 8 2026).

**Features** (`research/selection/positioning.py`):
- **POS-strict** (only snapshots stamped at or before the spike bar's open — fully causal): log OI (USD), OI / prior-60-min volume, OI change over 1 h / 4 h / 24 h (contracts), top-trader position ratio, top-trader account ratio, global account ratio and its 24 h change, taker ratio now and over the last hour.
- **POS-near** (adds the first snapshot after the spike bar closes, up to ~4 min after our entry): OI change across the spike, taker ratio and global ratio change across the spike. Live this would come from the real-time OI endpoint at entry; **historically it is up to ~4 min optimistic**, so it is reported, not adoptable.

**Arms:** A (today's scorer) vs A+POS-strict vs A+POS-near; same monthly walk-forward HistGBR q90 on the 24 h peak, 1-day embargo; pool = within-month pct ≥ 0.85 (equal trades); agent v1 / TRAIL15 / bracket outcomes per spike from §4.14's path cache. Months Dec 2024 → Aug 2026.
**Adoption (pre-registered):** A+POS-strict replaces A in the shadow design only if agent EV per trade improves with **day-bootstrap lower bound > 0 pooled and ≥ 0 in both years**. If POS-near passes but strict does not, the next step is a live real-time OI feature in shadow, never a direct swap. Also reported: agent EV by quintile of OI change and global ratio inside the A pool (descriptive).

**RESULT (2026-10-19): KEEP A.** 14,879 spikes Dec 2024–Aug 2026, pools ≈2,200.
| pool | agent EV | TRAIL15 | bracket | +50% in 7 d | overlap A | agent vs A |
|---|---|---|---|---|---|---|
| A | +0.22% | +0.30% | −0.30% | 15.0% | 100% | — |
| **A+POS-strict** | **+0.43%** | +0.56% | −0.06% | 15.6% | 85% | **+0.21pp [−0.12,+0.56]**; 2024-25 +0.17, 2026 +0.26 |
| A+POS-near (optimistic) | +0.17% | +0.22% | −0.36% | 14.7% | 77% | −0.06pp [−0.49,+0.36] |
- Strict positioning leans right in both years, like the 7-day target did; neither clears the lower bound alone. Adding the post-spike snapshot makes it worse — what happens to OI *during* the spike does not help.
- **Descriptive, inside the A pool (40 cells, so expect a few by chance):** the one pattern that holds in both years — **heavy taker buying in the hour before the spike (top quintile of `pos_taker_1h`) → −1.77%/trade (−1.4% / −2.3%)** vs +0.22% for the pool; top-trader position ratio top two quintiles −0.68 / −0.90%, middle quintile +1.5% in both years. Crowded aggressive buying before the spike = the move is already spent. Tested properly in §4.16.
`research/selection/positioning.py`, `out/positioning.json`, features `out/pos_features.parquet`.

### 4.16 Combo selector + crowded-taker filter (pre-registered 2026-10-19, before results)

- **COMBO:** q90 on the **7-day** peak (§4.14 C) with **BASE + POS-strict** inputs; 7-day embargo. Both parts leaned positive in both years separately. Adoption: same bar as §4.14/4.15 (pooled LB > 0, both years ≥ 0).
- **CROWD filter (suggested by §4.15's data → stricter bar):** a pool spike is "crowded" if `pos_taker_1h` exceeds the **80th percentile of pool spikes in the months before** (walk-forward threshold); crowded spikes are skipped and the month's slots are refilled with the next-ranked uncrowded spikes (**equal trades**). Applied to A and to COMBO. Adoption only if: pooled LB > 0 **and** ≥ +0.2pp in **each** year **and** positive on the **Sep 2026 forward month** (never used to choose the filter).
- Metrics topped up through Oct 18 first so September has full coverage.

**RESULT (2026-10-19): nothing adopted — but A+CROWD is the strongest in-sample result of the selection work.**
| pool | 2024-25 vs A | 2026 vs A | pooled vs A | Sep 2026 forward (n≈66) |
|---|---|---|---|---|
| COMBO (7 d + POS) | +0.33pp | +0.00pp | +0.20pp [−0.35,+0.76] | +1.09pp [−1.71,+4.84] |
| **A+CROWD** | **+0.45pp** | **+0.60pp [+0.09,+1.10]** | **+0.52pp [+0.17,+0.89]** (agent +0.74% vs +0.22%) | **−1.49pp [−3.27,+0.66]** |
| COMBO+CROWD | +0.01pp | +0.30pp | +0.14pp | −1.15pp |
- **COMBO fails:** the two "almost" levers do not stack (overlap with A drops to 58–63%; the gains wash out).
- **A+CROWD passes every in-sample condition** (pooled LB > 0, ≥ +0.2pp in each year, 2026 alone clears) **and fails the one clean test**: the September forward month is −1.49pp on 66 spikes. The forward CI is ±2pp, so September cannot kill it either — but the idea was chosen by looking at Dec 2024–Aug 2026 (§4.15 quintiles), so the in-sample numbers cannot prove it. Pre-registered verdict: **REJECT for adoption; track forward.**
- Live definition if tracked: crowded = mean taker buy/sell volume ratio over the hour before the spike > **1.395** (80th percentile of pool spikes through Sep 2026; median 1.11). Needs ~2–3 months of live alerts (≈0.7 crowded alerts/day) to read.
`research/selection/combo_crowd.py`, `out/combo_crowd.json`.

**RERUN WITH CORRECT ALIGNMENT (2026-10-19; supersedes the two tables above):** rows stamped ≤ spike − 5 min (fully closed before the spike bar opens).
| arm | 2024-25 | 2026 | pooled | Sep 2026 forward |
|---|---|---|---|---|
| A+POS-strict | −0.22pp | +0.43pp [+0.05,+0.84] | **+0.06pp [−0.31,+0.42]** | — |
| A+POS-near (optimistic) | −0.47pp | +0.01pp | −0.26pp | — |
| COMBO | +0.26pp | −0.10pp | +0.11pp | +0.60pp |
| **A+CROWD** | +0.19pp | **+0.60pp [+0.10,+1.10]** | **+0.37pp [−0.02,+0.77]** | −0.71pp [−3.14,+2.79] |
- The misaligned run overstated positioning: strict inputs fall from +0.21 to **+0.06pp** — no information. CROWD falls from +0.52 to **+0.37pp** and now fails even in-sample (LB −0.02; 2024-25 +0.19 < +0.2 bar).
- What survives: inside the A pool, the top quintile of pre-spike taker buying is still the worst in both years (−1.31%: −0.7% / −2.2%); top-trader position ratio top quintile −1.08% (−1.4 / −0.3). A consistent sign, a small, unproven effect.
- Verdicts unchanged (KEEP A, REJECT); the only remaining test is forward. Misaligned outputs kept as `out/*.misaligned.*`.

### 4.17 Scorer health check (2026-10-20) — the scorer is fine; the live band is too wide; profit is lumpy

User: "market is bad or our scorer is bad? I don't see spikes > 10%." (`research/health/scorer_health.py`, `live_vs_r24.py`; numbers below use `score_big`, the column the alert band is built from.)
1. **Market is quiet:** share of coins with an intraday +10% day 8.1 / 7.8 / 6.4% in the weeks of Sep 28 / Oct 5 / Oct 12 vs 10.8% median (14th / 11th / 5th percentile of 18 months). But all spikes still reach +10% at the normal rate (15–17% vs 14%), and quiet regimes are historically the scorer's **best** (lift 2.39, agent +1.1%/trade vs −1.2% in active weeks).
2. **No decay:** research walk-forward edge *improves* over 24 months (lift slope +0.036/month [+0.006,+0.067], AUC 0.67 → 0.74). **October live AUC 0.707** (normal); the true top 15% of October's live spikes hit +10% **37%** of the time (history 38–39%).
3. **Live model = research model in practice:** on 823 live spikes the 24-month research model scores AUC 0.660 vs live 0.652, top-15% +10% 31% vs 32%, Spearman 0.95. Retraining on 24 months would not have helped.
4. **BUG — the live alert band is too wide:** `pct_live` ranks Binance spikes against a 30-day reference of **all five venues** (`live/calib.py`, deliberate for cross-venue alerts). Other venues score lower, so **25% of Binance spikes land ≥ 0.85** instead of 15%. Settled live spikes Sep 14–Oct 18: `pct_live ≥ 0.85` (25%, n 192) +10% **27%**, bracket −1.19%, TRAIL15 −1.85%; frozen-dist `pct ≥ 0.85` (20%, n 159) +10% **34%**, bracket −0.51%, TRAIL15 −0.77%; same-model Binance trailing 30 d (10%, n 76) +10% 33%, bracket −2.45%. Differences not significant at this n; all bands lost money.
5. **BUG — the live Binance model trains on other venues' rows:** `live/model.training_rows()` reads finished live rows of every venue (1,987 hyperliquid, 345 bybit, 148 okx, 82 aster vs 658 binance + 9,156 prespike50). Rebuilt October model Binance-only: AUC 0.724 vs 0.721 — **harmless for accuracy, but wrong**; the same rows also leak into the Binance counting pool after restarts (same-named bybit/aster symbols).
6. **Profit is lumpy:** pool agent EV by month — **11 of 22 months negative**; the best 3 months (Sep 2025 +5.8%, Apr 2026 +4.9%, Mar 2026 +2.1%) produce **360% of the total**; weekly EV autocorrelation +0.16. Five losing weeks is a normal stretch for this system, not a breakdown.
7. Side note: the 2× live same-minute counts vs research on Sep 11–18 are a one-off start-up artifact (re-detected spikes also present in prespike50), not ongoing.
**Proposed fixes (user decision — they change alerts):** (a) a Binance-only band for Binance alerts and for the agent pool (frozen `pct`, or a Binance-only trailing reference); (b) Binance-only training rows for the Binance model.

### 4.18 Regime allocation — can the good weeks be seen coming? (pre-registered 2026-10-20, before results)

**Why:** §4.17 — 11 of 22 months lose and 3 months carry 360% of the profit. If the good weeks are visible at week start, staking only (or more) in them is the biggest lever left.
**Units:** ISO weeks (Mon 00:00 UTC), Dec 2024 → Sep 2026, pool A (within-month pct ≥ 0.85, §4.14 rows), week PnL = sum of agent-v1 net over the week's pool spikes (1 unit each).
**Predictors, known at week start only:** market share of coins with a +10% UTC day over the last 7 / 28 days and their difference; BTC return 7 / 28 days and 14-day realized vol; Binance spike count last 7 d / last 28 d; the pool's own realised agent EV and +20% rate over spikes from 35 → 7 days before the week (fully closed).
**Tests:** (1) Spearman of each predictor with next-week EV, Benjamini–Hochberg q 0.10 (reported). (2) **Allocation:** walk-forward ridge regression of week EV on the standardized predictors (expanding, first 26 weeks training only); rules ON/OFF (stake 1 if predicted > 0 else 0) and HALF (1 vs 0.5). Compared with always-trade on out-of-sample weeks: total PnL, per-week Sharpe, worst 8-week drawdown; week-block bootstrap of the difference.
**Kill (pre-registered):** allocation is dropped if its OOS total PnL ≤ always-trade or the bootstrap lower bound of the difference ≤ 0. No predictor is promoted on its univariate correlation alone.

**RESULT (2026-10-20): DROP.** 93 weeks, 52% of them losing; 67 out-of-sample weeks (Jun 2025 → Sep 2026).
- Univariate: only market breadth relates, and **negatively** (mkt7 / mkt28 ρ −0.23, p 0.028 — not surviving BH): busier markets → worse weeks for the pool, same sign as §4.17's regime table. BTC trend/vol, spike-count trend and the pool's own recent results: nothing (|ρ| ≤ 0.06).
- Allocation (OOS units of 1 per trade): always-trade **+11.30**, ON/OFF **+9.49** (−1.80 [−17.5,+13.1]), HALF +10.39 (−0.90 [−9.1,+6.8]). Fails the pre-registered bar.
- Observation, not a claim: ON/OFF traded 39% of weeks, kept 84% of the PnL, max drawdown 1.91 vs 8.66 units, weekly Sharpe 0.23 vs 0.16; ON weeks +1.51%/trade vs OFF −0.02%. With CIs of ±15 units this is indistinguishable from luck. Not adopted.
`research/regime/week_allocation.py`, `out/week_allocation.json`.

### 4.19 Direction chooser — long, short or skip per spike (pre-registered 2026-11-12, before results)

**Why:** the live shadow, Oct 1 → Nov 11 (203 positions), loses on every long exit rule, and the worse the higher the score: Binance top 10% −4.00%/trade [−6.7, −1.2], −15% stop hit first 52% (top 5%: 63%) vs 9–26% in every backtest month. A blanket flip to short is a bet on six weeks (backtest top 10%, 23 months: long −0.14%, short −0.02%, short ahead in 12/23 months). The question is whether the side can be **chosen per spike** from what is known at entry.
**Data:** Binance 50x spike set (`out/backfill_spikes.parquet`, extended with `out/backfill_spikes_octnov.parquet` from the same store and code), size-model score walk-forward as in `causal_pct.py`, within-month pct. Paths from `research/agent/build_paths.py`.
**Races, recomputed per side from minute bars:** entry = mid of the bar after the spike (unchanged); ±15% first touch inside 24 h, timeout exits at the 24 h close; a bar that touches both levels counts as the **loss for whichever side is held** (long: stop; short: stop). Fee 0.08% round trip on every trade; funding not charged (noted: after pumps funding mostly favours shorts, so this is conservative for short).
**Arms, walk-forward by month (scored months 2024-11 → 2026-09 = development; 2026-10-01 → 2026-11-11 = holdout, not looked at until the development verdict is written):**
- L: always long, pool A (within-month pct ≥ 0.85). S: always short, pool A.
- **C (primary): direction chooser on pool A.** HistGradientBoosting classifier, same params as the scorer, 3 classes from the long race (up first / down first / timeout), inputs = the scorer's 41 entry features + score pct. Trained for month M on months < M, dropping rows with ts > M − 24 h (their outcomes are not known at M). Side = long if P(up) ≥ P(down) else short. Same trades as L and S — equal trades by construction.
- C-skip (secondary, reported only): trade the half of pool A with the larger |P(up) − P(down)|, side as C.
- C-all (secondary, reported only): over ALL spikes, the top 15% per month by |P(up) − P(down)|, side as C.
**Kill (pre-registered, primary arm C, development period):** adopted for shadow only if ALL hold — (1) C − L ≥ +0.5 pp/trade with day-block bootstrap 95% lower bound > 0; (2) C EV > 0 with lower bound > 0; (3) C positive in both 2025 and 2026 (Jan–Sep); (4) ≥ 60% of months positive. **Holdout:** C ≥ 0 and C ≥ L on Oct 1 → Nov 11. Development pass + holdout fail = not adopted. No live trading change without the user's approval.
**Diagnostics (no verdict):** offline stop rate by band for Oct–Nov vs the live shadow (regime or live artifact); live `score_big` vs offline score on the same Oct–Nov spikes (parity).

**DEVELOPMENT RESULT (2026-11-12, written before the holdout was opened): FAIL — not adopted.** 2,133 pool-A trades, 2025-03 → 2026-09 (the chooser needs 2,000 training rows, so scoring starts in March 2025), races recomputed from bars (long side matches the stored res15 on 100% of 14,952 rows).
- L (always long) +0.13%/trade [−0.35, +0.62]; S (always short) −0.29% [−0.78, +0.19]; **C (chooser) +0.08% [−0.37, +0.54]; C − L −0.05 pp [−0.49, +0.39].** Fails (1) and (2).
- C by year 2025 −0.21%, 2026 +0.36% — fails (3); 11/19 months positive (58%) — fails (4).
- Secondary: confident half of the pool −0.07% (n 1,071); top 15%/month by confidence over all spikes +0.20% (n 2,129). Neither is a lead.
- The side is not predictable from what is known at entry: the chooser went short on 21% of trades and those choices were no better than a coin's. Same conclusion as the earlier direction work (model ranks movement, not side).
`research/selection/direction_chooser.py`, `out/direction_rows.parquet`, `out/direction_chooser.json`, `logs/direction_dev.log`.

**HOLDOUT (Oct 1 → Nov 11 2026, opened after the verdict above), 122 pool-A trades:** L −3.00% [−5.30, −0.19], S **+2.84% [+0.03, +5.14]**, C −0.54% [−2.85, +2.59] (C − L +2.46 pp, only because it shorted 19%). The chooser did not see the regime coming; the holdout does not rescue it.
**Diagnostics — the live result is the market, not a live fault:**
- Offline, the same pipeline on Oct–Nov gives the long −15% stop first in **59.5% of the 0.95+ band** (history 21.3%), 29.3% of 0.90–0.94 (history 12.0%), 12.2% of 0.85–0.89 (history 10.1%) — the live shadow's 52–63% is reproduced exactly.
- Parity: 814 of 823 offline Oct–Nov spikes are in the live DB; Spearman(offline score, live `score_big`) 0.963, top-15% overlap 83%.
- So the size model is doing what it was built to do — rank the biggest moves — and in Oct–Nov the biggest moves after a spike are **down**. Short wins on the pool in 7 of 19 development months (e.g. 2025-10 +1.85%, 2026-06 +1.59%) and loses in the rest; nothing at entry tells them apart.

### 4.20 Regime switch — side from how recent pool spikes resolved (pre-registered 2026-11-12, before results)

**Why:** §4.19 — the side is not readable at entry, but it comes in runs (Oct–Nov 2026: top band stopped 60% vs 21%). If runs last longer than the information delay, the recent past picks the side.
**Rule (causal):** for a pool-A spike at t, take the pool-A spikes whose long race had **resolved** (first touch or 24 h timeout) before t within the last W days; if their mean long payoff < 0 → short, else long; fewer than 10 resolved → long. **Primary W = 14 d**; W = 7 and 30 reported.
**Data/races/fees:** as §4.19 (`out/direction_rows.parquet` + touch times from the bars). Dev 2025-03 → 2026-09 decides; Oct 1 → Nov 11 is reported but is **no longer blind** (seen in §4.19).
**Kill:** R − L ≥ +0.5 pp/trade with day-bootstrap lower bound > 0; R > 0 with lower bound > 0; positive in 2025 and 2026; ≥ 60% of months.

### 4.21 Two-sided breakout — let the price pick the side (pre-registered 2026-11-12, before results)

**Why:** the scorer ranks move size, not side (§4.19). A two-sided stop entry takes whichever side breaks first.
**Rule:** at the entry bar's mid E (same as every arm), arm a buy-stop at E·(1+k) and a sell-stop at E·(1−k) for the 24 h window. First touch fills that side at the trigger **plus 0.10% adverse slippage**; a bar that touches both triggers counts as a −15% loss. After the fill: ±15% bracket from the fill price, per-side conservative ties, timeout at the end of the original 24 h window. Fee 0.08% per trade. No trigger → no trade (0). **Primary k = 3%**; k = 2% and 5% reported; a 15% trail after the fill reported as secondary.
**Unit:** EV per pool-A spike (untriggered = 0), so it is compared with L at equal opportunity; EV per filled trade reported too.
**Kill (dev):** B − L ≥ +0.5 pp per spike with lower bound > 0; B per spike > 0 with lower bound > 0; positive in 2025 and 2026; ≥ 60% of months.

**RESULTS (2026-11-12), dev 2025-03 → 2026-09, 2,133 pool-A spikes / 554 days; L = +0.13% [−0.35, +0.62], 13/19 months:**
- **§4.20 regime switch W = 14 d (primary): +0.41%/trade [−0.04, +0.88], vs L +0.28 pp [−0.37, +0.89], 14/19 months, 2025 +0.02% / 2026 +0.79%, short 40% of the time. FAIL** on (1) (+0.28 < +0.5 and lower bound < 0) and (2) (lower bound −0.04). The best dev arm of any side test so far, but a near miss is a miss. W = 7: +0.24%; W = 30: +0.15% (not used for the verdict). Oct–Nov (not blind): W14 +1.70% (short 79%), W30 +3.62%.
- **§4.21 two-sided breakout k = 3% (primary): +0.09%/spike [−0.33, +0.50], vs L −0.04 pp, 11/19 months. FAIL.** Triggers fill on 99% of spikes, win 22% / stop 20% per fill: letting the price pick the side buys nothing. k = 2%: −0.12%; k = 5%: +0.03%; k = 3% + 15% trail: +0.35% (2026 −0.06%). Oct–Nov: k = 3% +1.14%.
- Reading: the side has some persistence over ~2 weeks (R14 > L in 14/19 months) but not enough to clear the bar; a breakout trigger reads nothing the bracket does not.
`research/selection/side_free.py`, `out/side_free.json`, `out/side_free_paths.npz`, `logs/side_free.log`.

### 4.22 Market state picks the side (pre-registered 2026-11-12, before results)

**Why:** §4.20 shows side runs of ~2 weeks inside the pool. If they follow the market, BTC's trend should read them with no lag from 24 h race resolution.
**Rule (primary):** BTC 7-day return from the last closed 1-minute bar ≤ spike ts: < 0 → short, ≥ 0 → long. Reported only: BTC 30-day return; R14 and BTC-7d agreeing → that side, disagreeing → skip (EV per spike, skip = 0).
**Rows/races/fees/kill:** as §4.20 (dev decides, Oct–Nov reported). Note for the record: this is the 4th side rule tried on the same dev rows (after §4.19 C, §4.20 R, §4.21 B), so a pass this close to the bar would need replication before it is trusted.

**RESULT (2026-11-12): FAIL.** Dev: BTC-7d rule −0.11%/trade [−0.57, +0.38], vs L −0.24 pp, 9/19 months (BTC 7d < 0 on 46% of spikes). BTC-30d +0.19% (2025 −0.39%); R14 & BTC-7d agreeing (62% traded) +0.18%. Long EV by BTC-7d quartile is not monotone (−0.13 / +0.63 / +0.59 / −0.56%), stop rates flat 12–16%. In Oct–Nov BTC-7d was negative on 79% of spikes, so the rule looks good there (+2.94%) by coincidence of that window only. **The market's trend does not pick the side.** Script inline in `logs/market_side.log` (uses `side_free.py`).
**Where the side work stands (§4.19–4.22):** four rules, none passes; the only consistent hint is the 14-day persistence of how pool spikes resolve (§4.20, 14/19 months, +0.28 pp, not significant).

### 4.23 Post-spike on-chain pilot — does token flow after the spike say where price goes? (pre-registered 2026-11-13, before any fetch)

**Why:** every price/volume/order-flow exit rule converts nothing (§§ exits), and every side rule fails (§4.19–4.22). On-chain transfers are the one information source never looked at **after** a spike, and latency is not binding there (a 10-min-late signal keeps 76% of the oracle exit). Only 185 spikes had the window on disk, so it is fetched.
**Rows:** pool-A spikes (§4.19 rows, within-month pct ≥ 0.85), 2025-03 → 2026-11-11, token reachable on BSC / Ethereum / Base / Arbitrum (`vss.chain.alchemy_reachable`). Window fetched per spike: [ts − 44 h, ts + 4 h] via `alchemy_window` (cached `al_<end>_2.0d`).
**Features at checkpoint t after the spike (label-free; no exchange-address labels):** over (ts, ts + t] vs the 40 h baseline [ts − 44 h, ts − 4 h]: log ratio of transfers/hour; log ratio of token amount/hour; top-5 senders' share of the post amount; unique senders/hour ratio; share of the post amount sent by addresses that **received** the token in the baseline (holders distributing).
**Price-only features at t:** return so far, max and min so far, realized 1-min volatility so far (from the same bars as the races).
**Outcome:** forward return from the close at t to the 24 h close; rows already resolved by a ±15% touch before t are dropped (they are no longer a decision).
**Test (primary t = 60 min; t = 30, 120, 240 reported):** walk-forward by month (expanding, ≥ 6 months training), small GBM (scorer params) on price-only vs price + chain; out-of-fold Spearman with the forward return; day-block bootstrap of the difference.
**Kill:** dead if Δρ (price + chain − price-only) < +0.03 or its 95% lower bound ≤ 0 at t = 60, or if < 400 dev rows are covered. **A pass is only a gate:** it earns a trading test (cut / flip on the chain signal, portfolio-simulated), not a verdict on profit.
**Prior evidence found after pre-registering (an Oct 10 study that was never entered here, re-run 2026-11-13):** `research/exit_path/post_chain_study.py` on 286 moves that peaked ≥ +5% (142 tokens, 8,941 checkpoints, 24 h post windows, venue-hub inflow learned from each token's own pre-spike transfers): "still upside from t" AUC price-only **0.750**, + on-chain activity 0.748, + hub inflow 0.737. Single features ≤ 0.52 except those that proxy size/time. **On-chain added nothing there.** §4.23 still runs (unconditioned rows, forward-return target), but its prior is now low; it fetches in the background while §4.24 runs.
**RESULT §4.23 + §4.27b (2026-11-13): FAIL.** 1,545 windows fetched (0 failures, 45.8 k Alchemy calls); 1,038 dev rows at t = 60 min still undecided (744 scored after the 6-month warm-up). Out-of-fold Spearman with the forward 24 h return, walk-forward:
| t | price-only | price + chain | chain-only | Δ [95%] | combined lower bound |
|---|---|---|---|---|---|
| **60 (primary)** | −0.047 | +0.026 | −0.003 | +0.073 [−0.013, +0.152] | −0.056 |
| 30 | −0.024 | +0.068 | +0.040 | +0.092 [+0.013, +0.173] | −0.003 |
| 120 | −0.066 | −0.006 | +0.026 | +0.060 [−0.026, +0.145] | −0.085 |
| 240 | −0.080 | −0.037 | +0.025 | +0.044 [−0.035, +0.121] | −0.115 |
Fails at the primary checkpoint (Δ interval crosses 0; combined skill not above 0). t = 30 is the closest miss of any intelligence source (Δ interval above 0, combined +0.068 but its lower bound −0.003) — reported, not promoted. Quintiles at t = 60 are non-monotone and noisy (≈ 200 rows each; e.g. new-receiver swarm −1.26 / +0.84 / +1.40 / +1.56 / −0.06%; hub inflow +1.40 / −1.00 / 0.00 / +0.59 / +1.47%). **On-chain whale distribution, exchange-hub inflow, holder selling and new-holder swarms do not predict the next 24 h at a level that can be traded.** Worth one re-test when 6 more months of windows exist (the t = 30 swarm hint). `research/onchain/fetch_pool_window.py`, `research/onchain/post_flow.py`, `out/post_flow_rows.parquet`, `out/post_flow.json`, `logs/post_flow.log`.

### 4.24 Tail capture as a portfolio — can the runners make +100%? (pre-registered 2026-11-13, before results)

**Why:** the user's bar is > +100%, not +0.x%/trade. Pool spikes occasionally run +50–500% inside 7 days; the question is whether any exit + sizing + leverage structure turns that tail into a compounded +100% **after** the many losers, in a simulation that charges everything.
**Rows:** `out/agent_pool.parquet` + `out/agent_paths.npz` (2,406 pool spikes, within-period pct ≥ 0.85, 2024-11 → 2026-09, 1-min paths to 7 d). Entry = mid of the bar after the spike.
**Exit grid (fixed now):** B: ±15% bracket, 24 h. T(w, s, h): trail w ∈ {15, 25, 35}% from the running high, initial stop s ∈ {15, 25}%, max hold h ∈ {1, 3, 7} d. P: sell half at +50%, trail the rest 35%, stop 25%, 7 d. Y: pyramid — T(25, 15, 7 d) plus a second equal unit added at +20% with its own trail. Bars that touch both a stop and a target: stop first.
**Portfolio (event-driven, chronological, compounding):** equity 1.0; each pool spike opens a position with margin = f × realized equity, notional = L × margin; f ∈ {5, 10, 20}%, L ∈ {1, 2, 3}; at most 10 open; skipped if full or margin short. Liquidation when the adverse move from entry reaches 1/L − 0.5% (margin lost). Costs: 0.08% round trip + 0.10% slippage on every stop/trail exit, funding 0.01% per 8 h on notional.
**Selection then test (no peeking):** the configuration with the highest terminal wealth on **2024-11 → 2025-12** among those with max drawdown ≤ 60% is chosen; it is then run fresh (equity 1.0) on **2026-01 → 2026-09**, which plays no part in the choice. Oct–Nov 2026 reported if paths are built.
**Kill (on the 2026 test only):** FAIL unless terminal ≥ 2.0 (+100%) AND max drawdown ≤ 60% AND, under a week-block bootstrap of the test trades (2,000 draws, same sizing), P(terminal < 1.0) < 20%.

**RESULT (2026-11-13): FAIL.** Chosen on 2024-11 → 2025-12: trail 35%, stop 25%, 7-day hold, 5% margin, 1× — **1.93× there (DD 50%)**. On 2026-01 → 09 it made **0.67×** (DD 44%, 464 trades, no liquidations); bootstrap median 0.70×, p90 1.05×, **P(loss) 86%**.
- The tail is real but thin: with a 35% trail held 7 days, 4.2–4.9% of pool spikes return ≥ +50% and 1.3–1.5% ≥ +100% (1×, before fees), and the median trade is −5% to −10%. Mean per trade at best +0.92% before costs.
- Leverage only hurts: no 2× or 3× configuration reaches the top of either period; with these drawdowns the losers compound against the leverage.
- Hindsight check (not a strategy): the best of all 198 configurations on 2026 is 1.45× with a 77% drawdown. **No exit/sizing/leverage structure on this pool reaches +100% in 2026, even picked after the fact.**
- Reading: the rule that won 2025 (wide trail, long hold) lost 2026 — the same regime flip as §4.19. Big tails exist, but the pool's selection is not sharp enough to pay for the losers in every year.
`research/backtest/tail_portfolio.py`, `out/tail_portfolio.json`, `out/tail_portfolio_grid.parquet`, `logs/tail_portfolio.log`.

### 4.25 User's question: "most tokens dump first then pump — enter at the dip" (exploratory check, 2026-11-13, not pre-registered)

Top-band spikes, limit buy d below the entry mid (24 h), then +10% / −10% from the **fill**, timeout at 24 h, fee 0.08%. Mar 2025 → Sep 2026 (2,133 spikes): immediate −0.14%/trade (win 33% / stop 29%); −5% fills 63%, −0.18%/fill (win 26%); −10% fills 33%, −0.07%; −15% fills 16%, −0.21%; −20% fills 9%, −0.58%. **A dip fill does not raise the chance of +10% — it lowers it (33% → 26%).** Oct 1 → Nov 11 (122, already seen): −15% fills 38%, **+1.35%/fill, win 43%**; −10% +0.05%; immediate −1.31%. One depth out of four in one dumping window — a candidate to watch, not a result.
Why the dashboard looks otherwise: 22% of spikes peak ≥ +16% inside 24 h and 40% of those dipped ≥ 6% first — but of all spikes that dip ≥ 6%, only 15% go on to peak ≥ +16%. "Worst before peak" is measured on coins that pumped; it hides the dips that kept dumping. Same finding as the earlier limit-entry ledger entry. `logs/dip_entry.log`.

### 4.26 Predicted dip entry + predicted TP + leverage — the user's design (pre-registered 2026-11-13, before results)

**User's brief:** "good prediction of worst before, entry there, precise TP, high leverage — not rules."
**Targets (every scored spike, 24 h after the entry bar, relative to the entry mid E):** `lo` = lowest low, `hi` = highest high. (Not "worst before peak" — that is peak-conditioned; `lo` is knowable as a forecast target.)
**Models:** HistGradientBoosting quantile regressors (scorer params), walk-forward by month, trained on all spikes with ts ≤ month start − 24 h, inputs = scorer's 41 features + score pct. Predict q-quantiles of `lo` and `hi`.
**Trade per pool-A spike (primary: dip q = 0.5, TP q = 0.5):** limit buy at E·(1 + lô) for 24 h; once filled, take profit at E·(1 + hî) (a limit; must be touched after the fill bar), stop at fill·(1 − s) with s = max(5%, (lô − lô₀.₁)) + 2% using the 0.1-quantile of `lo`; skip if hî − lô < 4%. Leverage per trade L = min(10, ⌊0.8 / s⌋) so liquidation is always beyond the stop. Timeout at 24 h close. Fee 0.08%, stop slippage 0.10%, funding 0.01%/8 h × L.
**Reported secondary:** dip q ∈ {0.3, 0.7} × TP q ∈ {0.3, 0.7}; calibration (fill rate vs 1 − q, TP-hit rate).
**Money test:** $100, margin 10% of equity per trade at the per-trade L, ≤ 10 open, every two-month window 2025-03 → 2026-09: median $, share ≥ $1,100, share < $50.
**Kill (dev 2025-03 → 2026-09):** FAIL unless (1) per filled trade at 1× > 0 with day-bootstrap lower bound > 0, (2) beats immediate entry with the same predicted TP/stop per spike, and (3) the median two-month window ends above $100. The user's bar ($1,100 in two months) is reported, not required for a pass.

**RESULT (2026-11-13): FAIL.** The models are well calibrated (pool dev: actual below predicted lo q0.1/0.3/0.5/0.7 = 14/33/51/71%; hi q0.3/0.5/0.7 = 28/46/66%) and the dip has real rank skill (Spearman 0.325; high only 0.159). But trading on them loses: **primary −0.32%/trade at 1× [−0.86, +0.26]**, fill 51%, TP hit 34%, median leverage 7×, **$100 → median $63 after two months, 0% of windows ≥ $1,100, 39% below $50**; predicted-dip minus immediate −0.12 pp [−0.48, +0.25]. All four secondary quantile pairs lose (−0.22 to −0.52%). Oct–Nov (seen): primary +1.50% [−0.83, +4.42], median $137 — the recent dump regime again, not the 19 months.
Reading (§4.26): knowing **how deep** a spike will dip is possible; knowing whether it **bounces after** the dip is not — a fill at the predicted dip is selected toward the spikes that keep falling (TP hit 54% immediate → 34% from the dip). `research/entry/predicted_dip_tp.py`, `out/dip_tp_targets.parquet`, `out/predicted_dip_tp.json`, `logs/predicted_dip_tp.log`.

### 4.27 Intelligence features — whales, swarms, news (pre-registered 2026-11-13, before results)

**User's brief:** "intelligence models — check whale movement, swarm movement and news." Each source is tested for **incremental** skill over price-only at a decision point after the spike; a source that adds nothing is dropped before any trading test.

**4.27a Hyperliquid wallets (the only identity data we have; recorded since 2026-10-12, 1.71 M trades, 33.5 k wallets).**
Rows: Hyperliquid-venue spikes since 2026-10-12 and Binance spikes since then whose coin trades on Hyperliquid, each with ≥ 20 Hyperliquid trades in (ts, ts + 30 min]. Outcomes from that venue's own 1-min bars: forward return from the close at ts + 30 min to the close at ts + 24 h (primary); secondary: "dump first" = forward low ≤ −10% before forward high ≥ +10%.
Features at t = 30 min from the wallet trades in (ts, ts + 30 min]: trades; distinct buy / sell wallets and their log ratio; **fresh-buyer share** (buy wallets never seen in any earlier recorded trade = new swarm); **top-5 buyers' share of buy notional, top-5 sellers' share of sell notional** (whale concentration); largest single wallet's net notional / total; taker-buy notional share; **smart-money net share** — wallets whose net buying in the first 30 min of ≥ 2 EARLIER spikes (resolved ≥ 24 h before ts) was followed by a positive mean forward return; their net notional / total.
Price-only at t: return since the spike close, max and min since the spike, 1-min realized vol.
Test: one month in one regime, so **5-fold cross-validation grouped by day** (walk-forward impossible); small GBM price-only vs price + wallets; out-of-fold Spearman with the forward return; day-block bootstrap of the difference. Univariate Spearman per feature with Benjamini–Hochberg q 0.10 (reported).
**Kill:** dead if Δρ < +0.03 or its 95% lower bound ≤ 0. A pass is a gate only, and is regime-limited until it repeats on weeks recorded after today.

**RESULT 4.27a (2026-11-13): FAIL — the letter of the gate passed, the substance did not, and it is rejected.** 1,245 spikes (Hyperliquid 1,000, Binance 245) over 30 days with ≥ 20 wallet fills in the first 30 min. Out-of-fold Spearman with the forward return: price-only **−0.158**, price + wallets **−0.059**, Δ +0.099 [+0.043, +0.159]. The baseline itself has negative skill, so "beating" it means nothing (any constant would); the gate assumed a non-negative baseline and I am stating that override openly, in the conservative direction. Wallet-only model −0.06 (Hyperliquid −0.08, Binance +0.02). No wallet feature survives Benjamini–Hochberg (best: largest-wallet net +0.053, p 0.06); quintiles of max_net / top-5 sellers / fresh buyers / smart money are flat (−1.3% … +0.1%). Dump-first base rate 8%; smart-money net −0.003 when dumping vs +0.012 otherwise. **Whale concentration, swarm breadth, fresh wallets and "smart" wallets in the first 30 min do not predict the next 24 h here.** One month, one regime: the recorder keeps collecting, re-test when ≥ 3 months exist. `research/features/hl_wallets.py`, `out/hl_wallet_rows.parquet`, `out/hl_wallet_trades.parquet`, `logs/hl_wallets.log`.

**4.27b On-chain whales/swarms** = §4.23 as pre-registered (fetch in progress), with these features added before results: transfers from the top-5 holders of the baseline window (whale distribution), count of first-time receivers (swarm), and inflow to learned hub addresses (from `post_chain_study.py`). Same kill as §4.23.

**4.27c Binance whale vs crowd** (aggTrades on disk): at t = 30 min, share of notional from trades ≥ $50k vs < $1k, and their net sides; same test and kill as 4.27a but walk-forward by month on 2025-03 → 2026-09 where aggTrades exist.
**RESULT 4.27c (2026-11-13): FAIL.** 4,957 Binance spikes with aggTrades in the first 30 min (2024-11 → 2026-09), 4,913 scored out-of-fold walk-forward. Spearman with the forward 24 h return: price-only −0.003, price + whale/crowd −0.013, whale/crowd-only +0.020; Δ −0.010 [−0.044, +0.022]. Every feature's quintiles are flat within ±0.9%. **Big-trade vs small-trade flow after the spike says nothing about the next 24 h** — same as the earlier whale-vs-crowd entry. `research/features/whale_crowd_t30.py`, `out/whale_t30_rows.parquet`, `logs/whale_t30.log`.

**4.27d News:** flag = an exchange announcement or researched catalyst for the coin within 72 h before the spike (`data/news/announcements.parquet`, `catalysts.json`); reported as the forward-return difference flagged vs not with a bootstrap CI; no model (coverage was 0.5% of spikes).
**RESULT 4.27d (2026-11-13): no use.** 16,198 Binance spikes 2024-11 → 2026-09: an exchange announcement for the coin in the 72 h before the spike on **43 (0.3%)**; their ±15% long payoff −0.37% vs −0.07% without, diff −0.30 pp [−3.78, +3.19]. Pool A: 13 of 2,446 (0.5%), +0.70% vs −0.03% (too few for an interval). Spikes are not announcement-driven; a news input cannot move a model that sees it on 0.3% of rows. `logs/news_flag.log`.

### 4.28 Positioning AFTER the spike — who piled in during the first 30 min (pre-registered 2026-11-13, before results)

**Why:** §4.15 tested positioning before the spike (null). Never tested: what the crowd does in the first 30 min — new open interest, long/short account shifts, taker pressure — which is exactly "swarm" behaviour on the derivatives side and could mark the pumps that will be sold into.
**Rows:** Binance spikes 2024-11 → 2026-09 (§4.19 rows) with 5-min metrics (`data/metrics/um`). A row stamped t covers [t, t + 5 min), so at the decision time ts + 30 min only stamps ≤ ts + 25 min are used; the baseline is the last stamp ≤ ts − 5 min.
**Features:** log change of OI and of OI-USD (baseline → last usable), change of top-trader position ratio, top-trader account ratio and global account ratio, mean taker ratio over stamps in (ts − 5 min, ts + 25 min], baseline OI-USD (size). Price-only at t as §4.27c.
**Test/kill:** identical to §4.27c — walk-forward GBM by month (≥ 6 months training), out-of-fold Spearman with the forward 24 h return; FAIL unless Δρ ≥ +0.03 with lower bound > 0 AND the combined model's own lower bound > 0.
**RESULT (2026-11-13): FAIL.** 16,189 spikes with metrics, 12,533 scored out-of-fold walk-forward: price-only +0.008, price + positioning −0.009, positioning-only −0.006; Δ −0.017 [−0.042, +0.007]. The only near-monotone quintile is OI-USD growth in the first 30 min (+0.31% → −0.43% forward), too weak to carry a model. **What the derivatives crowd does in the first half hour does not predict the next 24 h.** `research/features/positioning_t30.py`, `out/positioning_t30_rows.parquet`, `logs/positioning_t30.log`.

### 4.29 Research-loop final report (2026-11-13) — the user's bar: $100 → $1,100 in two months

**Tested since 2026-11-12, every one pre-registered and judged walk-forward on 19 months:**
| § | Idea | Verdict | Key number |
|---|---|---|---|
| 4.19 | Per-spike long/short chooser | FAIL | +0.08%/trade vs long +0.13% |
| 4.20 | Regime switch (last 14 d of pool outcomes) | FAIL, closest | +0.41%/trade [−0.04, +0.88], 14/19 months |
| 4.21 | Two-sided breakout | FAIL | +0.09% |
| 4.22 | BTC trend picks the side | FAIL | −0.11% |
| 4.23/27b | On-chain whales, hubs, swarms after the spike | FAIL | Δρ +0.073 [−0.013, +0.152] |
| 4.24 | Tail capture as a portfolio (trail, hold, sizing, leverage) | FAIL | 2026 test 0.67×; hindsight best 1.45× |
| 4.25 | Dip limit entry | no gain | win 33% → 26% |
| 4.26 | Predicted dip entry + predicted TP + leverage | FAIL | $100 → median $63 |
| 4.27a | Hyperliquid wallets (whales, swarms, smart money) | FAIL | wallet-only ρ −0.06 |
| 4.27c | Binance whale vs crowd | FAIL | ρ −0.01 |
| 4.27d | News | no use | 0.3% coverage |
| 4.28 | Derivatives crowd after the spike | FAIL | ρ −0.01 |
**Two-month odds measured on the same data:** 11× happened in 2/22 windows for the best fixed configuration, which lost money in 64% of windows; heavy stakes with ≥ 5× leverage ended below 10% of capital in 90% of windows.
**What the evidence says:** the scorer finds spikes that will move a lot; nothing public at entry or in the first 4 h — price, size, whales, swarms, wallets, positioning, on-chain flow, news — tells which way. Every edge measured is a fraction of a percent per trade and changes sign between years. No structure on this data turns that into 11× in two months except by luck.
**What would be needed to reopen it:** information other traders don't have (it is not in public flow data), or a different market where direction is predictable. **Paper-only candidates for the shadow, if the user approves:** §4.20 regime switch, §4.25 −15% dip entry, §4.23 t = 30 on-chain swarm signal — each needs months of fresh live data before it can count. Re-tests scheduled by data, not effort: Hyperliquid wallets at ≥ 3 months recorded; on-chain at ≥ 6 more months of windows.

### 4.30 Every token is different — per-token exits (pre-registered 2026-11-13, before results)

**User's brief:** "tokens are all different, even the same token; static −15% / static TP/SL will never work."
**Rows:** pool A (within-month pct ≥ 0.85), long, 24 h of 1-min bars after the entry bar relative to the entry mid E. Dev 2025-03 → 2026-09 decides; Oct 1 → Nov 11 2026 reported only. Costs: fee 0.08% round trip, slippage 0.10% on stop and trail exits. **Baselines per spike:** the live ±15 bracket, and trail 15% with a −15% stop (agent base, the best fixed exit).
**Coin memory** (per spike, from earlier spikes of the same symbol — any score — whose 24 h window closed before ts): count, days since the last one, median and last `lo` (24 h low) and `hi` (24 h high), share that dumped first (−10% before +10%), median 24 h return, last spike's trail-15 payoff. **σ24** = pre-spike 1-min vol (`vol60`) × √1440.
- **4.30a Coin-memory exits** (the literal "this token behaves like this"): with ≥ 3 prior spikes, TP = shrunk median past `hi`, stop = shrunk median past |`lo`| + 2% (shrink (n·x + 5·g)/(n + 5), g = median over all spikes resolved before the month); fewer priors → ±15.
- **4.30b Volatility-scaled bracket:** TP = a·σ24, stop = b·σ24 clipped to [3%, 40%], (a, b) ∈ {1, 2, 3, 5} × {1, 2, 3}, chosen each month as the best mean on pool rows of all earlier months, applied to that month.
- **4.30c Learned per-spike exit chooser** (not a rule): 24 long policies — brackets TP {5, 10, 15, 25, 40}% × stop {5, 10, 15, 25}%, trail {8, 15, 25}% with a −15% stop, hold to 24 h with a −40% stop. One GBM per policy (scorer params) predicts that policy's net payoff from the scorer's 41 inputs + pct + σ24 + coin memory, walk-forward by month on all spikes resolved ≤ month start − 24 h; each spike gets the argmax policy. Primary: always trade (equal trades). Secondary: abstain when the best prediction ≤ 0; and a 48-policy set with the mirrored shorts.
- **4.30d Information:** does coin memory add skill predicting `lo`, `hi` and the trail-15 payoff? Walk-forward GBM without vs with coin memory, out-of-fold Spearman on pool dev, Δ with a day bootstrap.
**Kill (each of a/b/c):** FAIL unless per-trade EV > 0 with day-bootstrap lower bound > 0, AND beats trail-15 per spike by ≥ +0.5 pp with lower bound > 0, AND positive in both 2025 and 2026. 4.30d is an information gate only: Δρ ≥ +0.03 with lower bound > 0.
**Money test (reported for all):** $100, margin 10% of equity, ≤ 10 open, leverage 1×/3×/5×, liquidated when the adverse move before exit reaches 1/L − 0.5%, funding 0.01%/8 h × L; every two-month window: median $, share ≥ $1,100.

**RESULT (2026-11-13): all four primaries FAIL.** Dev pool 2,133 spikes (82% with ≥ 3 earlier spikes of the same coin), Oct–Nov 122. Baselines dev: ±15 bracket +0.12% [−0.37, +0.60]; trail 15 +0.25% [−0.31, +0.84].
| Arm | Dev EV/trade | vs trail 15 | 2025 / 2026 | $100 → 2 mo median (1× / 5×) | Oct–Nov |
|---|---|---|---|---|---|
| 4.30a coin-memory TP/stop (median TP 5.4%, stop 7.4%) | +0.04% [−0.30, +0.37] | −0.21 pp | −0.05 / +0.13 | $100 / $81 | −1.39% |
| 4.30b vol-scaled bracket (walk-forward a, b) | +0.08% [−0.42, +0.61] | −0.17 pp | −0.07 / +0.23 | $102 / $75 | −0.51% |
| **4.30c learned exit chooser, long 24 (primary)** | +0.35% [−0.27, +1.10] | +0.10 pp [−0.41, +0.71] | +0.28 / +0.41 | $99 / $82 | −1.46% |
| 4.30c secondary: abstain ≤ 0 | +0.45% [−0.26, +1.24] | +0.07 pp | +0.37 / +0.52 | $99 / $80 | −0.97% |
| **4.30c secondary: long + short 48** | **+0.77% [+0.15, +1.52]** | +0.52 pp [−0.29, +1.38] | +0.64 / +0.91 | $116 / $155 (6% of windows ≥ $1,100 at 5×) | −0.59% (vs trail +1.45 pp) |
4.30b's walk-forward choice flips from 1σ/3σ (2025) to 5σ/1σ and 2σ/1σ (2026): the best width is not stable. 4.30d: coin memory adds nothing to predicting the dip (Δρ +0.000 [−0.008, +0.010]), the high (−0.009), the trail payoff (+0.003) or dump-first (+0.004). Hindsight ceiling (best long policy per spike) +7.93%/trade — the chooser gets 0.35% of it.
**Reading:** a token's own past spikes say nothing about its next one beyond what the scorer already sees; per-token widths from volatility or memory are no better than one fixed width. The one notable number is the **long + short chooser: the first arm in this ledger with a dev EV lower bound above zero (14/19 months, both years positive)** — but it is a secondary among six, it misses the trail-15 comparison (lower bound −0.29), and Oct–Nov is negative. A near miss is a miss; it is re-tested on independent data in §4.31 before anything else. `research/exit_path/per_token_exits.py`, `out/per_token_exits.json`, `out/all_paths_24h.npz`, `logs/per_token_exits.log`.

### 4.31 Replicate the long + short exit chooser (pre-registered 2026-11-13, before results)

**Why:** §4.30c's 48-policy chooser was the first arm with a dev EV lower bound above zero, but it was a secondary among six and Oct–Nov was negative. Before any paper deployment it must hold on data it was not selected on.
**Checks (all on dev 2025-03 → 2026-09, same walk-forward, same 48 policies, same costs):**
1. **Independent spikes:** the chooser applied to Binance spikes with within-month pct 0.50–0.85 (never part of pool A, not used to select the arm): EV/trade with day-bootstrap 95% interval.
2. **Model robustness:** three alternative GBM settings — (depth 2, leaf 100, 200 iters), (depth 4, leaf 40, 300 iters, lr 0.03), (depth 3, leaf 200, 300 iters) — on pool A: EV and lower bound for each.
3. **Where it comes from:** pool A EV split by the side picked; and versus a one-structure direction chooser (each spike: long HOLD, short HOLD or the better-predicted of the two only).
**Pass (all required):** (1) EV > 0 with lower bound > 0; (2) lower bound > 0 in ≥ 2 of the 3 alternative settings; (3) reported. Pass → the arm goes to paper-only tracking on live alerts (no money, no change to alerts/operating point). Fail → closed.
Other venues are not used: their spike files cover Jul–Oct 2026 only, have no scores, and overlap the Binance spikes in time.

**RESULT (2026-11-13): FAIL — closed.** (2) passes: on pool A the arm holds under every setting — base +0.77% [+0.15, +1.52], depth-2 +0.91% [+0.29, +1.65], depth-4 +0.94% [+0.32, +1.69], leaf-200 +0.49% [−0.05, +1.03] (2 of 3 alternatives clear zero). **(1) fails:** on the 4,945 independent spikes at pct 0.50–0.85 it makes **+0.00% [−0.20, +0.22]** (alternatives −0.00 to +0.21%, none clears zero). (3) both halves contribute on pool A — picked-long spikes +1.16% (same spikes, trail 15: +0.65%), picked-short +0.35% (trail 15: −0.20%); short share swings 29–62% by month; a direction-only version (long or short HOLD) makes +0.41% [−0.33, +1.18]. **Reading:** the edge exists only on the 2,133 spikes the arm was selected on; a model that knows how to pick the exit for a spike should show something on the next 5,000 and shows nothing. It may be pool-specific (bigger movers leave more room for the structure choice), but that is the explanation a selected result would need, and the pre-registered test says closed. `research/exit_path/chooser_replicate.py`, `out/chooser_replicate.json`, `logs/chooser_replicate.log`.

### 4.32 Beta-hedged spike trades (pre-registered 2026-11-14, before results)

**Why:** live and Oct–Nov losses are "the market" (§4.19); never tested: take the spike trade and short the market against it, so only the coin's own move is left.
**Rows:** pool A dev (2,133) and Oct–Nov; exits from §4.30 (trail 15 / stop 15 primary; ±15 bracket secondary), 24 h paths.
**Hedge:** β = OLS slope of the coin's 1 h returns on BTC's over the 7 days before the spike, clipped to [0, 3]; short β × notional of BTCUSDT at the entry bar's mid, closed on the same bar as the coin exit; hedge leg pays 0.08% fee. Secondary: β fixed at 1.
**Pass:** hedged EV > 0 with day-bootstrap lower bound > 0 AND positive in 2025 and 2026. Reported: hedged minus unhedged with interval; std of monthly means hedged vs unhedged; Oct–Nov.
**RESULT (2026-11-14): FAIL.** β median 1.01 (p10 0.00, p90 2.16). Dev (2,080 with β): trail 15 unhedged +0.28% [−0.29, +0.87] → **hedged +0.29% [−0.23, +0.87]**, difference +0.01 pp [−0.15, +0.18]; std of monthly means 1.24% → 1.15%. β = 1 and the ±15 bracket: −0.03 to −0.07 pp. **BTC moves only −0.04% on average over a dev trade (−0.33% Oct–Nov)**: Oct–Nov trail 15 −2.71% → −2.35% hedged; bracket −4.17% → −3.62% (+0.55 pp [+0.07, +0.89] at β = 1). **Reading:** the Oct–Nov losses are the spiking coins falling back on their own, not the market; a BTC hedge removes almost none of it. `research/exit_path/beta_hedge.py`, `out/beta_hedge.json`, `logs/beta_hedge.log`.

### 4.33 Market-neutral cross-sectional portfolio — a second system (pre-registered 2026-11-14, before results)

**Why:** every test so far trades one spike at a time and needs direction. A dollar-neutral long/short book across the whole Binance perp universe needs only *relative* ranking — the thing the models do have skill at — and is untested here.
**Data:** daily bars built from the 1-min store (00:00 UTC close), Binance USDT perps 2024-08 → 2026-11. Universe each day: listed ≥ 30 days, 20-day median quote volume ≥ $5 M.
**Signals known at the close of day d:** r1 (day d return), r3, r7, r30, distance from the 30-day high, 30-day realized vol, volume shock (qv_d / 20-day median), taker-buy share of day d, intraday range, and n spikes of the coin on day d (live scorer pool A). Target: close d → close d + 1 (and d + 3 for the secondary 3-day hold).
**Portfolios (walk-forward by month, fitted only on days ≤ month start − 2):** (i) each single signal: long top 20%, short bottom 20%, sign from its past IC; (ii) **combined (primary):** a GBM regressor on the cross-sectional ranks of all signals predicting the next-day cross-sectional rank; long top 20% / short bottom 20%, equal weight, 1× gross per side. Costs: 0.05% per side on turnover. Funding: charged where history exists (2026+), reported separately.
**Pass (dev 2025-03 → 2026-09):** combined net daily mean > 0 with week-block bootstrap lower bound > 0, annualized Sharpe ≥ 1.0, both years positive. Money: $100 at 1×/2×/3× gross, two-month windows, median and share ≥ $1,100.
**RESULT (2026-11-14): FAIL.** Panel 174,782 coin-days, 530 symbols, median 225 coins/day in the universe. Dev (579 days): **combined −0.104%/day net [−0.336, +0.118], Sharpe −0.71**, 8/19 months positive; before costs −0.015%/day (turnover costs 0.089%/day); with funding (2026) −0.29%/day; 3-day hold +0.023%/day [−0.71, +0.73]. Single signals (sign from past IC): momentum r3/r7/r30 and range/taker-share −0.16 to −0.20%/day; the only positive ones are size `lqv` +0.105% [−0.030, +0.242] Sharpe 1.09 (2025 +0.005%, 2026 +0.216%) and dd30 +0.048% — one of twelve, interval crosses zero. Oct–Nov combined +0.04%/day [−0.89, +1.04] (the report crashed on the funding line after this; dev decides). **Reading:** on Binance perps the next-day cross-section is not predictable from price, volume, taker flow or spikes with a daily book; costs alone eat more than the gross. `research/portfolio/xsection.py`, `out/daily_bars_um.parquet`, `logs/xsection.log`.

### 4.34 Deep model on raw minute candles (pre-registered 2026-11-14, before results)

**Why:** every model here reads 41 hand-made features; none reads the chart. A neural net on the raw sequence could see shapes the features miss.
**Input per spike:** the 360 1-min bars before the spike plus the spike bar — log return, high-low range, log volume vs the window median, taker-buy share, trade count ratio — and BTC's log returns on the same bars; plus the 41 scorer features and pct.
**Model:** 1D temporal CNN (dilated, 4 blocks) + scalar MLP, two heads: net payoff of long trail-15 and of short trail-15 (§4.30, clipped ±50%). Walk-forward by quarter (trained on spikes resolved ≤ quarter start − 1 day; last 10% of training by time for early stopping); 3 seeds averaged.
**Trade:** each spike takes the side with the higher predicted payoff (trail 15). Compared with the same rule from a GBM on the 41 features, and with long trail-15.
**Pass (all):** dev pool A EV > 0 with lower bound > 0; beats long trail-15 by ≥ +0.5 pp with lower bound > 0; AND on the independent band (pct 0.50–0.85) EV > 0 with lower bound > 0 (the §4.31 lesson).
**RESULT (2026-11-14): FAIL.** 18,152 spikes with 6 h of minute bars; 8 walk-forward quarters (train 2.1k → 17.3k spikes), early stopping at epochs 5–9, 3 seeds, RTX 5070 Ti (`.venv-dl`, torch 2.11 cu128 — a separate env, the live venv is untouched). Side = higher predicted trail-15 payoff:
| Model | Dev pool A | vs long trail 15 | Band 0.50–0.85 | Oct–Nov | ρ(pred, actual long−short) |
|---|---|---|---|---|---|
| **Deep (CNN on raw candles)** | **−0.24% [−0.70, +0.20]** (80% short) | −0.49 pp | −0.14% [−0.40, +0.12] | −2.09% | +0.026 |
| GBM, 41 features (quarterly) | +0.44% [−0.08, +0.97] | +0.19 pp | +0.21% [−0.03, +0.44] | −0.75% | +0.053 |
| Stack (mean) | +0.23% [−0.25, +0.74] | −0.02 pp | +0.09% | −1.87% | +0.060 |
**Reading:** the raw chart adds nothing a 41-feature GBM does not already see — the deep model is *worse* on its own and dilutes the GBM in a stack. The six hours before a spike do not contain the direction of the next 24 h in a form a CNN can find on 18k examples. `research/deep/seq_data.py`, `research/deep/seq_train.py`, `out/seq_spikes.npz`, `out/seq_pred.npz`, `logs/seq_{prep,train,eval}.log`.

### 4.35 New-listing bleed: short fresh Binance perps (pre-registered 2026-11-14, before results)

**Why:** every test so far trades *spikes* and asks the model a direction. A different profit source is structural: new perps list at high FDV with low float, and unlocks plus airdrop selling push them down for weeks. No prediction, just a calendar rule. The xsection panel (§4.33) excluded coins younger than 30 days, so this was never looked at.
**Universe:** Binance USDT perps whose first daily bar is ≥ 2024-08-11 (the first week of the store is excluded: those starts are the data start, not listings). Listing day L = first day with ≥ 1,380 one-minute bars. **Survivorship:** delisted perps are not in the store; delisted coins mostly collapse, so this biases the test *against* the short.
**Trade:** short at the close of day L+k, k ∈ {1 (primary), 3, 7}; hold H ∈ {7, 14 (primary), 30} days; exit at the close. Costs 0.08% fee + 0.10% slippage round trip. **Funding: actual Binance history (fetched from the public API), paid/received by the short** — new listings often carry negative funding, which could eat the edge. Secondary: hedged with a long BTC leg of equal notional; and the long side (sign flip) reported only.
**Judge:** per-trade mean net of costs and funding, bootstrap by entry week; dev = entries 2025-03 → 2026-09 decides; 2024-08 → 2025-02 and Oct–Nov 2026 reported. **Pass (primary k=1, H=14):** mean > 0 with lower bound > 0, 2025 and 2026 both positive, ≥ 60% of quarters positive. **Money:** $100, each listing gets a 10% slot (max 10 open), 1×/2×/3×, short liquidated when the daily high reaches +1/leverage − 0.5% maintenance; two-month windows, median and share ≥ $1,100.

**RESULT (2026-11-14): FAIL — a sell-options payoff.** 232 dev listings (87 earlier). Primary (short at L+1 close, hold 14 d, net of costs and real funding): **mean −15.20% [−48.25, +5.23], median +10.44%, win 64%**, 4/7 quarters, 2025 −21.34%, 2026 +5.04%. Funding is a real cost: the short pays −2.10% on average over 14 d (new listings run negative funding). The mean is one coin: **COAIUSDT (2025-09) rose ≈ +5,460% within 14 d → −3,640% unlevered**; the worst 5 trades are 144% of the total loss, and without the worst 3 the mean is +4.3%. Money ($100, 10% slots, liquidation at the daily high): median $91 at 1×, $94 at 2×, $72 at 3×, 0% of windows reach $1,100. Every k × H cell has a positive median (+5 to +19%) and 59–71% wins; none has a mean lower bound above zero in dev; 2024-08 → 2025-02 is positive in every cell (hold 30 d +13.8 to +14.7%, lower bounds above zero) — that period has no COAI-style squeeze. The hedged column shows NaN for H ≥ 14 (a missing BTC daily bar on some exit days; a report bug, not in the primary). **Reading:** new perps do bleed (two-thirds of them, by ~10% in two weeks), but the edge is selling a tail that Binance listings deliver about once a year, and a 10%-slot short book cannot survive it. A stop-capped version is the obvious follow-up but would be fitted on this same sample after seeing the tail; it needs listings after 2026-11 to be judged. `research/listing/listing_bleed.py`, `out/listing_bleed.json`, `logs/listing_bleed.log`.

### 4.36 Perp straddle: two-sided stop entry after a spike (pre-registered 2026-11-14, before results)

**Why:** the size model ranks the *magnitude* of the move, not its direction (§4.19, §4.31, §4.34 all failed on side). The instrument that pays on magnitude without a side is a straddle. On perps a straddle is approximated by a buy-stop above and a sell-stop below: whichever breaks first fills, the other is cancelled. Long-only breakout entries were tested (and lost to entering now); the two-sided version was not.
**Rows:** pool A (pct_m ≥ 0.85) and the independent band 0.50–0.85, 24 h paths from §4.30 (entry mid of the bar after the spike).
**Trade:** at the entry mid e place a buy-stop at e(1+k) and a sell-stop at e(1−k), k ∈ {2, 3 (primary), 5}%. The first bar touching a level fills there + 0.10% slippage; **if one bar touches both, the trade is charged a whipsaw loss of 2k + costs** (conservative). After the fill: trail 15 / stop 15 from the fill price over the rest of the 24 h window (no extra time). No fill in 24 h → return 0, no fee.
**Judge per spike** (unfilled = 0), against long trail-15 entered now. **Pass (all):** dev pool A EV > 0 with lower bound > 0; beats long trail-15 by ≥ +0.5 pp with lower bound > 0; band 0.50–0.85 EV > 0 with lower bound > 0; both years positive.

**RESULT (2026-11-14): FAIL (near miss on pool A; nothing on the band).** Same-bar double touches are rare (1.0% at k=3%), so the whipsaw charge is not what decides it. Per spike, unfilled = 0:
| k | Dev pool A (2,133) | vs long trail 15 | Band 0.50–0.85 (4,945) | Oct–Nov pool A (122) |
|---|---|---|---|---|
| 2% | +0.36% [−0.13, +0.86] | +0.11 pp [−0.50, +0.70] | −0.09% | −0.39% |
| **3% (primary)** | **+0.41% [−0.06, +0.91]**, 13/19 months, 2025 +0.80%, 2026 +0.03% | **+0.16 pp [−0.47, +0.75]** | **−0.04% [−0.30, +0.22]** | +0.98% (vs long +3.02 pp [−0.03, +5.36]) |
| 5% | +0.15% [−0.32, +0.62] | −0.10 pp | −0.10% | +0.12% |
| long trail 15 now | +0.25% [−0.31, +0.84] | — | −0.23% | −2.04% |
Money (k=3%, dev): $100 → 2 months median $121 at 5×, 0% of windows reach $1,100. **Reading:** letting the first ±3% break choose the side is the most robust side rule in the ledger — it never loses badly and it was the only arm positive in the Oct–Nov dump (+3 pp over going long) — but on dev it adds only +0.16 pp over plain long with an interval wide on both sides, and on independent spikes it is zero. The direction of the first break does not carry into the rest of the 24 h. `research/exit_path/straddle.py`, `out/straddle.json`, `logs/straddle.log`.

### 4.37 Cross-venue funding carry: Binance vs Hyperliquid (pre-registered 2026-11-14, before results)

**Why:** a profit source with no price prediction at all. Hyperliquid funds hourly, Binance every 8 h (4 h on some); on alts the two rates often disagree for days. Short the perp on the venue paying the higher rate, long it on the other: price risk cancels, the spread is collected.
**Data:** public funding history from both venues (fetched), daily closes from both venues for the basis leg; coins listed on both.
**Rule (daily at 00:00 UTC):** s = Binance funding − Hyperliquid funding summed over the past 24 h, per coin. Enter when the trailing 3-day mean |s| ≥ θ, θ ∈ {0.03, 0.05 (primary), 0.10}%/day, on the side that collects s; exit when the 3-day mean falls below θ/2 or flips sign. Equal notional both legs. P&L = next-day funding received − paid + basis change (difference of the two venues' daily closes) − costs 0.05% Binance + 0.045% Hyperliquid taker per leg per side. Up to 10 coins at once, equal weight.
**Judge:** daily return on capital (both legs' margin at 1×), week-block bootstrap. **Pass:** dev mean > 0 with lower bound > 0, annualized Sharpe ≥ 2, both years positive. Money reported as APR and $100 → two months at 1×/2×/3×. **Stated before results: carry cannot reach +1,000% in two months; its role would be a steady base layer, judged on its own.**

**RESULT (2026-11-15): FAIL (Sharpe criterion) — real but small and slippage-fragile.** 105,000 coin-days, 192 coins on both venues; the daily funding spread is small (median |s| 0.015%/day, p90 0.071%, p99 0.231%). Primary (θ 0.05%/day, 1×, dev 579 days): **+0.0328%/day [+0.0055, +0.0739] = +12.7% APR, Sharpe 1.56** (needs 2), 13/19 months, 2025 +0.038%, 2026 +0.027%; $100 → $101 median in two months. θ 0.03% and 0.10% look the same (+13.2% / +13.9% APR, Sharpe 1.62 / 1.73). Adding 0.10% slippage per entry pushes every lower bound below zero (+6–8% APR). Oct 2026: about 0 (−0.2 to +1.1% APR). At 2×/3× the book loses (−40 to −75% APR), because a leg on one venue can be liquidated while its hedge sits on the other; that check is crude (Binance daily range only) but the risk is real without cross-venue margin. **Reading:** the cleanest edge in this round — positive in both years, the lower bound above zero — but it is a ~13%-a-year savings rate that needs 1× capital on two venues and tight execution, not a route to +1,000% in two months. `research/carry/xvenue_carry.py`, `research/carry/fetch_funding.py`, `out/funding_bin.parquet`, `out/funding_hl.parquet`, `out/hl_daily.parquet`, `out/xvenue_carry.json`, `logs/xvenue_carry.log`.

### 4.38 Funding-settlement snipe (pre-registered 2026-11-14, before results)

**Why:** on small Binance perps funding sometimes runs at 0.1–2% *per settlement* (every 1–8 h). A short held across a positive settlement is paid that rate; longs who refuse to pay close just before it. That is a payoff from the exchange's mechanics, not from predicting the coin, and it recurs many times a day, so it could compound.
**Gate (causal):** the *previous* settlement's rate for the same symbol (fully known) is ≥ θ in absolute value, θ ∈ {0.05, 0.10 (primary), 0.30}%. Side = the side that is paid (short if positive, long if negative).
**Trade:** open at the 1-min open of T − 30 min before the next settlement T, close at the open of T + 30 min; receive or pay the *actual* rate at T. Variants (reported): T − 60 / T + 0, T − 10 / T + 10, T − 30 / T + 120. Costs 0.08% fee + 0.10% slippage round trip (slippage likely worse on these thin coins: also reported at 0.30%).
**Judge:** per trade net (price + funding − costs), bootstrap by day; dev = 2025-03 → 2026-09 decides. **Pass (primary):** mean > 0 with lower bound > 0, 2025 and 2026 both positive, ≥ 60% of months positive, AND still > 0 at 0.30% slippage. **Money:** $100, 20% of equity per trade, max 5 at once, 1×/2×/3×, two-month windows, median and share ≥ $1,100.

**RESULT (2026-11-14): FAIL — the market prices funding in exactly.** The gate is reliable (the next rate has the gate's sign 96–98% of the time), and the paid side does collect it (+0.15 / +0.25 / +0.52% per settlement at θ 0.05 / 0.10 / 0.30%), but the price moves against the paid side by as much or more. Primary (θ 0.10%, T−30 / T+30, 36,653 dev trades, 483 symbols): **net −0.233% [−0.285, −0.178]**, price move alone −0.307%, 2/19 months positive; −0.43% at 0.30% slippage; money $100 → $30 median at 1×. Every θ × window cell is negative except T−60 / T+0 (holding into the settlement only): +0.005% at θ 0.10%, +0.077% [−0.057, +0.211] at θ 0.30% (2025 +0.32%, 2026 −0.09%), and negative at 0.30% slippage. Oct 2026 −0.33%. **Observation (not tested here, see §4.39):** the adverse move sits mostly around and after T — at θ 0.30% the price leg is −0.26% over T−60 → T but −0.63% over T−30 → T+30 and −0.69% over T−10 → T+10, so the paying side seems to gain *after* the settlement, when it owes nothing until the next one. `research/carry/settlement_snipe.py`, `out/settlement_snipe_rows.parquet`, `out/settlement_snipe.json`, `logs/settlement_snipe.log`.

### 4.39 Post-settlement fade (pre-registered 2026-11-14 after the §4.38 observation, before computing it)

**Why:** §4.38 suggests that around a large settlement the price moves toward the *paying* side, and that most of that move is after the settlement. Entering just after the settlement takes that move without owing funding until the next settlement (1–8 h later).
**Contamination:** the hypothesis comes from dev aggregates of overlapping windows; the exact window below was not computed. So the decision needs data outside dev too.
**Gate (causal at entry):** the rate just settled at T, |r(T)| ≥ θ, θ ∈ {0.05, 0.10 (primary), 0.30}%. Side = the paying side (long if r > 0, short if r < 0).
**Trade:** open at the open of the 1-min bar T+1 min (after the settlement, so no funding is owed at T), close at the open of T+30 min (primary); T+10 and T+60 reported. Exits are long before the next settlement. Costs 0.08% + 0.10% slippage; 0.30% slippage reported.
**Pass (all):** dev 2025-03 → 2026-09 mean > 0 with day-bootstrap lower bound > 0, both years positive, ≥ 60% of months positive; **AND 2024-08 → 2025-02 (not used to form the idea) mean > 0 with lower bound > 0; AND Oct 2026 mean > 0**; AND dev mean > 0 at 0.30% slippage. Money: $100, 20% of equity per trade, max 5 open, 1×/2×/3×.

**RESULT (2026-11-14): FAIL — the effect is real but smaller than the cost.** Primary (θ 0.10%, T+1 → T+30, 36,636 dev trades): **gross price move to the paying side +0.086% [+0.050, +0.125], 14/19 months positive** — the post-settlement drift exists — but **net −0.094% [−0.130, −0.055]** after 0.18% round-trip costs, 2/19 months; −0.29% at 0.30% slippage; 2024-08 → 2025-02 −0.21%, Oct 2026 −0.25%. Liquid coins only (≥ $1M traded in the hour before) do not change it (−0.094%). Best cell θ 0.30% / exit T+60: +0.055% [−0.067, +0.179], 2025 negative. Money $100 → $45 median at 1×. **Reading:** the §4.38 pattern was real, about 0.09% in 30 minutes, but a taker round trip costs twice that. It would need maker fills on both legs (≈ 0.04%), and §4.x showed limit fills on these coins are adverse-selected. Closed. `research/carry/post_settlement.py`, `out/post_settlement_rows.parquet`, `out/post_settlement.json`, `logs/post_settlement.log`.

### 4.40 Maker execution on the post-settlement drift (pre-registered 2026-11-16, before results)

**Why:** §4.39 found a real +0.086% drift toward the paying side in the 30 min after a large settlement, killed by 0.18% taker costs. Professional traders pay maker fees (≈ 0.02%/side) instead. Whether resting orders capture the drift depends on adverse selection: they fill most when price moves against them.
**Rows:** settlements with |r(T)| ≥ 0.10% whose symbol-day has Binance aggTrades on disk (1,765; mostly 2025-10 → 2026-09).
**Entry (maker):** at T+60 s post a limit on the paying side at the touch — buy at the last seller-initiated trade price (short: sell at the last buyer-initiated price) before T+60 s. **Filled only if a later trade prints strictly through the limit within 5 min** (queue-conservative); fill = limit. Unfilled → no trade (0).
**Exit (maker, then taker):** at T+30 min post a limit at the opposite touch; filled if a trade prints strictly through within 5 min; otherwise exit as taker at the first trade after T+35 min with 0.10% slippage.
**Fees:** maker 0.02%, taker 0.05% per side. **Reference:** taker in at the first trade after T+60 s and out at T+30 min, 0.10% slippage each side.
**Judge:** per signal (unfilled = 0) and per fill, day bootstrap; dev = 2025-03 → 2026-09. **Pass:** per-signal EV > 0 with lower bound > 0, per-fill net > 0, 2025 and 2026 both positive. Reported: fill rates, and the taker outcome of filled vs unfilled signals (the adverse-selection gap).

**RESULT (2026-11-16): FAIL — adverse selection eats exactly the edge the fee saving buys.** 1,762 dev signals; the resting entry fills 87% of the time, the maker exit 91% of fills. Taker reference −0.137% [−0.289, +0.002]; gross drift on these signals +0.163% [+0.011, +0.302]. **Maker per signal +0.036% [−0.111, +0.170]** (2025 −0.011%, 2026 +0.050%); per fill +0.041%. The split is the whole story: **signals where the resting order filled drifted only +0.081%; the 13% that never filled drifted +0.734%** [+0.47, +1.06] — the order gets hit when price comes to it (against the trade) and is left behind when the move is real. **Reading:** cheaper fees do not convert this drift; the maker fills the wrong half. A maker-then-chase hybrid would have to re-enter after the price has already run, which is the §4.x "delay costs" pattern. `research/carry/maker_settlement.py`, `out/maker_settlement_rows.parquet`, `out/maker_settlement.json`, `logs/maker_settlement.log`.

### 4.41 Do Hyperliquid's top traders keep winning, and can they be copied? (pre-registered 2026-11-16, before results)

**Why:** the user's point — top traders win big. Hyperliquid publishes every wallet's fills, so the claim can be measured instead of assumed: is their PnL skill (persistent) or survivors of a lottery, and does copying them after the fact pay?
**Universe:** wallets on the public leaderboard (snapshot 2026-11-16, 47,724 rows, 53% negative all-time — losers included) with account value ≥ $10k and all-time volume ≥ $1M; **a random sample of 1,500 (seed 0)** — not the current top list, which would select on the outcome. Fills from userFillsByTime, 2026-05-01 → 2026-11-15; wallets with > 20,000 fills in the window (market makers / HFT, uncopyable) are dropped and counted.
**Persistence (primary):** rank wallets by realized PnL (closedPnl − fees) in a formation month, measure the next month; five pairs Jun→Jul … Oct→Nov. Pass: Spearman(formation, next) > 0 with wallet-bootstrap lower bound > 0 in ≥ 4/5 pairs, AND the formation top decile's next-month median PnL > 0 in ≥ 4/5.
**Copy test (secondary, only meaningful if persistence passes):** each month follow the formation top 20 by PnL (min 20 closed trades): mirror each Open/Close fill direction with fixed notional, price = Binance 1-min open after fill time + delay (60 s primary; 10 s, 300 s reported), taker 0.05% + 0.05% slippage per side; coins not on Binance skipped. Pass: test-month copy return > 0 in ≥ 4/5 months and per-trade net lower bound > 0 (day bootstrap).
**Caveat stated up front:** the leaderboard is today's set of live accounts; wallets abandoned at zero may be missing, which biases toward persistence (against a fail).

**RESULT (2026-11-16): FAIL — a little skill, not enough to copy.** 1,500 sampled wallets (12,720 eligible); 2 dropped as > 20k fills, 98 inactive since 2026-05; 1,400 wallets, 3.68M fills. Formation → next month:
| Pair | wallets | Spearman (wallet bootstrap) | top-decile next-month median | top decile positive | copy top-20 @60 s per trade |
|---|---|---|---|---|---|
| Jun → Jul | 597 | +0.072 [−0.030, +0.167] | $0 | 48% | −0.26% [−0.58, +0.08] |
| Jul → Aug | 572 | +0.078 [−0.019, +0.182] | +$10,949 | 59% | −0.50% |
| Aug → Sep | 632 | **+0.272 [+0.186, +0.360]** | +$36,477 | 66% | **+4.26% [+1.79, +7.72]** |
| Sep → Oct | 718 | +0.040 [−0.048, +0.124] | **−$12,868** | 40% | **−2.13% [−3.57, −0.51]** |
| Oct → Nov | 749 | **+0.192 [+0.108, +0.270]** | −$758 | 43% | +0.04% |
Persistence: Spearman positive in 5/5 but lower bound > 0 in only 2/5, top-decile median > 0 in 2/5 → **FAIL**. Copy pooled (1,333 trades): **+0.08% [−0.53, +0.79], 2/5 months positive → FAIL**. Delay barely matters (10 s / 60 s / 300 s within 0.05 pp) — these wallets hold long, so latency is not the obstacle; selection is. **Reading:** last month's PnL ranks a little skill (ρ > 0 every month) mixed with a lot of luck; a big winning month is followed by an average or losing one as often as not. `research/wallets/fetch_hl_fills.py`, `research/wallets/hl_persistence.py`, `out/hl_fills/`, `out/hl_leaderboard_20261116.json`, `out/hl_persistence.json`, `logs/hl_persistence.log`.

### 4.42 Liquidation-cascade fade (pre-registered 2026-11-16, before results)

**Why:** a cascade of forced liquidations is selling (or buying) that nobody chose; it can overshoot and snap back. Top discretionary traders say they "buy the liquidation wick" — an unverified claim, so test it. This uses the recorded Binance forceOrder feed, which no test has traded on (§ liquidation feature only used it as a scorer input).
**Data:** `data/live_research/liquidations/*/binance.parquet`, 2026-09-17 → 2026-11-15 (59 days; all after the dev window, so the whole span is fresh and the rule is fixed in advance, no tuning). Side SELL = a long force-closed. Binance's stream sends at most one liquidation per symbol per second, so recorded USD is a lower bound.
**Event (primary):** in one 1-min bar, force-closed longs ≥ $100k notional AND the bar's close ≤ −1% vs its open → fade = buy. Mirror: shorts ≥ $100k AND close ≥ +1% → sell. One event per symbol per 30 min.
**Trade:** enter at the next bar's open; exit at the open of +30 min (primary); +15 and +60 reported; costs 0.08% + 0.10% slippage. Thresholds $50k / $250k reported.
**Pass:** mean net > 0 with day-bootstrap lower bound > 0; both halves (09-17 → 10-15, 10-16 → 11-15) positive; long fades and short fades each reported. Money: $100, 20% of equity per trade, 1×/3×/5×.

**RESULT (2026-11-16): FAIL on the primary; one secondary cell is a lead for a forward test.** (A first run read only the pre-2026-10-10 single-file layout; since then the recorder writes hourly `binance_HHMMSS.parquet` parts — fixed, duplicates dropped; 51 of 59 days have Binance data.) 1,446 cascade bars, 217 symbols. **Primary (≥ $100k, +30 min): +0.081% [−0.907, +0.873], win 63%**, H1 −0.06%, H2 +0.18%; money $100 → $103 at 1×. Fades win often (60–73%) but give back on cascades that keep going. Cells: ≥ $50k +30 min +0.58% [−0.16, +1.32] (both halves +); **≥ $250k +60 min +1.02% [+0.12, +2.03], both halves + (n 200)**; buy-the-long-wipe ≥ $250k +30 min win 73%, +0.43%. That cell is one of 15 looked at, so it is not a pass; it is pre-registered below as a forward test on data recorded from 2026-11-17, and a historical proxy (open-interest drop) is tested in §4.43. `research/liq/cascade_fade.py`, `out/cascade_events.parquet`, `out/cascade_fade.json`, `logs/cascade_fade.log`.
**Forward test (pre-registered now):** ≥ $250k long or short liquidations in a bar with a ≥ 1% bar against, fade at the next open, exit +60 min, costs 0.18%; judged on events from 2026-11-17 on once n ≥ 200: pass if mean > 0 with day-bootstrap lower bound > 0.

### 4.43 Cascade fade, historical: open-interest drop as the liquidation proxy (pre-registered 2026-11-16, before results)

**Why:** §4.42's lead (fade ≥ $250k cascades, +60 min) has only 51 days of liquidation records. Forced closes shrink open interest, so a sharp OI drop during a sharp move marks a cascade in the 5-min metrics we hold since 2024-08 — enough for the dev window.
**Timing (per §4.2x positioning lesson):** the metrics row stamped t covers [t, t+5m), so at decision time E (a 5-min boundary) the newest usable row is stamped E−5m. ΔOI = oi(E−5m)/oi(E−10m) − 1; price move = close of minute E−1 / open of minute E−5 − 1.
**Event (primary):** ΔOI ≤ −3% and price move ≤ −2% → buy (long wipe); ΔOI ≤ −3% and price move ≥ +2% → sell (short squeeze). One event per symbol per 60 min. Reported: ΔOI ≤ −2% / −5%, price ±3%.
**Trade:** enter at the open of minute E+1 (one minute of latency), exit at the open of E+61 (primary, the §4.42 lead's horizon); +30 reported; costs 0.18%.
**Sanity:** on the overlap with the recorded feed (2026-09-17 → 10-17), share of proxy events with ≥ $100k recorded liquidations within ±5 min.
**Pass:** dev 2025-03 → 2026-09 mean > 0 with day-bootstrap lower bound > 0, 2025 and 2026 both positive, ≥ 60% of months positive; 2024-08 → 2025-02 and Oct 2026 reported. Money: $100, 20% of equity per trade, 1×/3×/5×, two-month windows.

**RESULT (2026-11-16): FAIL — and the proxy is not a cascade detector.** Sanity first: of 531 proxy events overlapping the recorded feed, **only 12% had ≥ $100k of recorded liquidations** within −10/+5 min — most 5-min OI drops during a 2% move are voluntary closes, not forced ones. So this tests "fade a sharp move on falling OI", and that loses: primary (OI ≤ −3%, |move| ≥ 2%, +60 min) **−0.309% [−0.606, −0.041]** on 8,482 dev events, 6/19 months, 2025 −0.37%, 2026 −0.21%; money $100 → $56 at 1×. Every variant is negative in dev (−0.24 to −0.59%); buying long wipes is the least bad (−0.05 to −0.27%), selling squeezes the worst (−0.65 to −1.26%). 2024-08 → 2025-02 is positive in all variants (+0.03 to +0.42%) and Oct 2026 negative. **Reading:** the §4.42 lead (real forced liquidations ≥ $250k) cannot be tested on history through OI; it stays on its forward test. `research/liq/oi_cascade.py`, `out/oi_cascade_rows.parquet`, `out/oi_cascade.json`, `logs/oi_cascade.log`.

### 4.44 Binance announcement event study — trade after the bots (pre-registered 2026-11-16, before results)

**Why:** "Binance listing pump" and "delisting dump" are folklore among traders and unverified here. Bots take the first seconds; the question is whether the move *continues* after a realistic 1–2 min delay, when we could act.
**Events (Binance announcements in `data/news/announcements.parquet`, 2024-08 → 2026-10-09):** spot listings ("Will List …", "Lists …"), HODLer Airdrops and new-coin activity that names a ticker → **long**; delistings ("Will Delist A, B, C …") and Monitoring Tag additions → **short**. Tickers from the coin field or parsed from the title; only coins whose Binance USDT perp is trading (1-min bars present) at publication.
**Trade:** enter at the open of the first minute starting ≥ 60 s after `published_ts`; exits +30 min, **+4 h (primary)**, +24 h; costs 0.18%. Reported: the move from the publication minute to the entry (what the bots took).
**Pass:** dev 2025-03 → 2026-09 pooled signed return at +4 h > 0 with day-bootstrap lower bound > 0, both years positive, n ≥ 30; longs and shorts each reported. Money: $100, 20% per trade, 1×/3×.

**RESULT (2026-11-16): FAIL after 60 s — the whole move belongs to the first minute.** 137 events had a trading Binance perp (63 airdrops, 50 listings, 17 monitoring tags, 7 delistings); 80 in dev with full 24 h bars. **The move between the publication minute and our entry (1–2 min later): +12.81% [+8.48, +17.53] in the announced direction, 86% of the time** (listings +18.29%, airdrops +11.74%, delistings +10.13%, monitoring tags +6.35%). **After entry: +30 min −0.39%, +4 h (primary) +0.49% [−2.75, +3.87], median +0.06%, win 50%; +24 h −3.39%** (listings and airdrops fade back). Every type's +4 h interval spans zero. 2024-08 → 2025-02 (9 events): bots took +29.2%, +4 h after entry +5.9% [−2.4, +16.9]. **Reading:** the announcement effect is large and real, and it is a latency race — the iron law ("only first-mover copy is tradeable") holds here too. Whether a seconds-latency reader would capture it is §4.45. `research/events/announcements.py`, `out/announcement_events.parquet`, `out/announcement_events.json`, `logs/announcements.log`.

### 4.45 Announcement sniping at seconds latency (pre-registered 2026-11-16, before results)

**Why:** §4.44 showed +12.8% happens between the publication minute and +1–2 min, nothing after. A reader with seconds of latency (Binance pushes announcements over a websocket) might take part of it. Measure what is left at each latency on trade-by-trade data.
**Rows:** the 89 §4.44 events with 24 h of bars (2024-08 → 2026-10); Binance aggTrades from disk or the public daily archive (data.binance.vision), publication day and the next.
**Timestamp check first:** the median lag between `published_ts` and the first trade ≥ 2% away from the pre-publication price, in the announced direction. If published_ts trails the market's reaction, latencies below that lag are not realistic and that is reported.
**Trade:** entry at the first trade at or after pub + L, L ∈ {1, 3, **5 (primary)**, 10, 30, 60} s, **+0.20% slippage** (thin books in the rush) + 0.05% fee; exit at the first trade after entry + 5 min, **+30 min (primary)**, +4 h, 0.20% slippage + 0.05% fee.
**Pass:** L = 5 s / +30 min: dev 2025-03 → 2026-09 mean > 0 with day-bootstrap lower bound > 0, n ≥ 30, both years positive; AND still > 0 at L = 10 s. Each type reported.

**RESULT (2026-11-16): FAIL at the pre-registered 5 s — but the latency curve is the sharpest result in this ledger.** 89 events with trade data (80 dev). **Timestamps hold:** the first trade ≥ 2% in the announced direction comes **+2.3 s after `published_ts`** (median; p10 +2.1 s, p90 +3.3 s), never before it; the 60 s before publication move +0.09%. Move from the last pre-publication trade by latency: 1 s +0.04%, **3 s +7.17%, 5 s +9.65%**, 10 s +11.79%, 60 s +12.66%. Net per event (0.20% slippage + 0.05% fee each side), dev:
| Latency | exit 5 min | **exit 30 min** | exit 4 h | 30 min by year |
|---|---|---|---|---|
| 1 s | +11.05% [+7.36, +14.84] | **+12.59% [+7.48, +18.27]** | +12.67% | 2025 +17.3%, 2026 +8.3% |
| 3 s | +4.01% [+0.59, +7.79] | **+5.42% [+0.95, +10.75]** | +5.49% | 2025 +8.8%, 2026 +2.4% |
| **5 s (primary)** | +1.75% | **+3.04% [−1.48, +8.56]** | +3.22% | 2025 +6.6%, 2026 −0.2% |
| 10 s | +0.02% | +1.26% [−2.48, +5.36] | +1.54% | |
| 60 s | −0.48% | +0.50% | +1.02% | |
By type at 5 s / 30 min: listings +9.35% (n 28), monitoring tags +0.74%, airdrops +0.29%, delistings −5.54% (n 7). **Reading:** the market's reaction starts ~2 s after publication and is complete by ~10 s; whoever acts in the first 2–3 s takes +5 to +12% per event (~4 events/month). Whether we can be that fast is an engineering question — feed latency (Binance's announcement websocket vs `published_ts`) and order latency (Binance matches in AWS Tokyo; this PC is in Japan) — and the 0.20% slippage assumption is optimistic inside a 7%-in-2-seconds move. Next: measure our own feed latency forward before any trading (§4.46). `research/events/snipe_latency.py`, `research/events/fetch_event_aggtrades.py`, `out/snipe_latency_rows.parquet`, `out/snipe_latency.json`, `logs/snipe_latency.log`.

### 4.46 Upbit announcements on Binance perps — the Korean listing pump (pre-registered 2026-11-16, before results)

**Why:** "Upbit listing pump" is trader folklore (unverified here): a KRW listing on Korea's largest exchange moves the coin on every venue. Same design as §4.44–4.45, different and possibly slower-to-arbitrage source (Korean-language notices).
**Events:** Upbit trade notices (`api-manager.upbit.com` announcements, category 거래, all pages, `listed_at` to the second): **new listing (신규 거래지원) → long; delisting (거래지원 종료) → short; warning designation (유의 종목 지정) → short.** Ticker from the parentheses in the title; only coins whose Binance USDT perp trades at the notice time; 2024-08 → 2026-11.
**Trade (two parts):** (a) minute bars: entry at the open of the first minute ≥ 60 s after `listed_at`, exits +30 min / +4 h / +24 h; (b) aggTrades (disk or archive): latency L ∈ {1, 3, 5, 10, 30, 60} s, exits +5 / +30 min / +4 h; 0.20% slippage + 0.05% fee per side. Timestamp check as §4.45.
**Pass (primary = new listings, L = 5 s, exit +30 min):** dev 2025-03 → 2026-09 mean > 0 with day-bootstrap lower bound > 0, n ≥ 20, both years positive. Everything else reported.

**RESULT (2026-11-16): FAIL — Upbit listings are an even faster race; warning designations are a slow lead.** 814 notices → 192 events with a Binance perp (138 listings, 40 warnings, 14 delistings). Timestamp check: the first ≥ 2% trade comes **+1.1 s after `listed_at`** (p10 +0.5 s; never before). **New listings, dev (79):** the first minute takes **+16.12% [+13.20, +19.65], 96% of the time**; after a 1-min delay +0.66% at 30 min, −1.02% at 24 h. Latency, exit 30 min (n 69): **1 s +9.17% [+4.98, +14.49]; 3 s +2.44% [−1.12, +7.22]; 5 s (primary) +0.75% [−2.54, +5.00]**; 10 s +0.02%. Outside dev (16): 1 s +7.76%, 5 s −1.74%. Delistings (9 dev): 1–3 s ≈ +3.5–4%, gone by 30 s. **Warning designations (유의 종목 지정, short) behave the other way — no first-minute reaction (−0.39%), then a slide:** 1-min entry +1.65% at 30 min, **+2.99% [+0.71, +5.51] at 4 h**, +3.19% at 24 h (dev n 35, both years +); seconds entries +2.3 to +2.9% at 30 min with lower bounds > 0 at every latency. But outside dev the 5 warnings went −6.56% at 4 h. A secondary noticed after the fact — tested on independent warning-type events in §4.47. `research/events/upbit.py`, `out/upbit_notices.parquet`, `out/upbit_events.parquet`, `out/upbit_events.json`, `logs/upbit.log`.

### 4.47 Exchange warnings drift down slowly — independent check (pre-registered 2026-11-16, before results)

**Why:** §4.46's lead — a short after a *new* Upbit warning designation, no first-minute reaction, +2.75% at 4 h / +3.84% at 24 h on 22 dev events — was noticed after the fact (and §4.46's "warning" bucket wrongly mixed in lifted/extended designations). It needs events it was not seen on.
**Independent set:** Upbit **caution-urge notices (유의 촉구)** — a separate notice type, never used — with a Binance perp, 2024-08 → 2026-11: 15 events (counted before looking at returns). Bithumb blocks automated access, so it is not used.
**Trade:** short at the open of the first minute ≥ 60 s after `listed_at`; exits +4 h (primary), +24 h; costs 0.18%.
**Kill check (n is too small to pass):** if the 15 caution events' mean at +4 h is ≤ 0, the lead is dropped. If > 0, it goes to a **forward test**: new Upbit warning designations and caution urges from 2026-11-17, judged when n ≥ 20: pass if mean +4 h > 0 with lower bound > 0. The subtype split of §4.46 (new 22: +2.75%; lifted 7: +6.41%; extended 6: −0.15% at 4 h) is reported here for the record.

**RESULT (2026-11-16): kill check survived → forward test.** 15 caution-urge events (2025-01 → 2026-11). Short at +1 min: **+4 h mean +1.87% [−1.59, +5.74], median +1.96%, 73% positive**; +24 h +2.43% [−3.02, +7.76], median +2.57%. One event dominates the mean (KAVA 2026-11-14, +23.6%), but the median and win rate say the same thing. Unlike designations, caution urges *do* move in the first minute (+1.29% [+0.51, +2.34]). Not a pass (n 15, lower bounds below zero); the forward test above stands — warning designations + caution urges from 2026-11-17, pass at n ≥ 20 with mean +4 h > 0 and lower bound > 0. `out/upbit_caution_events.parquet`.

### 4.48 Intraday cross-sectional reversal on liquid perps (pre-registered 2026-11-16, before results)

**Why:** §4.33's daily book failed; at hourly horizons overreaction to order-flow shocks is a different, well-known (unverified here) effect, and liquid coins cost less to trade.
**Universe each hour:** Binance USDT perps ≥ 30 days old with trailing 24 h quote volume ≥ $20M (known at the hour).
**Book:** at each hour boundary rank by the past F-hour return; long the bottom 10%, short the top 10%, equal weight, 1× gross per side; hold H hours (overlapping books averaged for H > 1). **Primary F = 1, H = 4**; reported F ∈ {1, 4}, H ∈ {1, 4, 12}; and a BTC-residual signal (return minus β·BTC, β from the past 7 days of hourly bars).
**Costs:** 0.05% fee + 0.05% slippage per side on turnover (liquid names). Funding ignored (market-neutral, small).
**Pass:** dev 2025-03 → 2026-09 daily net mean > 0 with week-block lower bound > 0, annualized Sharpe ≥ 1.5, 2025 and 2026 both positive. Money: $100 at 1×/2×/3× gross, two-month windows.

**RESULT (2026-11-16): FAIL — real one-hour reversal, buried by turnover.** Hourly panel 20,019 h × 537 symbols. Primary F1/H4 (turnover 19×/day): **net −1.795%/day [−2.165, −1.457]**, 0/19 months; gross +0.118% [−0.248, +0.466]. **F1/H1 gross +1.211%/day [+0.488, +2.010], Sharpe +2.80, 13/19 months — the reversal is real at one hour — but turnover 76×/day makes it −6.31%/day net**; it is a 2026 effect (2025 gross −0.26%, 2026 +2.86%). Longer holds lose the gross too (F1/H12 +0.02%, F4/H12 −0.10%). BTC-residual signal about the same (gross +0.16%). **Reading:** one-hour cross-sectional reversal on liquid perps exists before costs; capturing it needs market-making-level costs, which §4.40 showed come with adverse selection. `research/portfolio/intraday_reversal.py`, `out/hourly_um.parquet`, `out/intraday_reversal.json`, `logs/intraday_reversal.log`.

### 4.49 Binance perp-launch announcements on Binance spot (pre-registered 2026-11-16, before results)

**Why:** a new USDⓈ-M perp lets leverage and shorts into a coin that so far only traded spot. Folklore says spot pumps on the news, or dumps once shorts arrive (both unverified). Unlike §4.44, the instrument (spot) already trades, and the effect may be slower than a listing.
**Events:** Binance announcements "Binance Futures Will Launch USDⓈ-Margined … Perpetual" (2024-08 → 2026-09), tickers parsed from `XXXUSDT` in the title (multi-coin titles split), where the coin's Binance spot USDT pair has 1-min bars at publication; postponements excluded.
**Trade:** **long spot** at the open of the first minute ≥ 60 s after publication; exits +30 min, **+4 h (primary)**, +24 h, +72 h (the perp usually opens hours later); costs 0.10% fee + 0.10% slippage round trip. Reported: the first-minute move, and the short side as a sign flip only.
**Pass:** dev 2025-03 → 2026-09 pooled +4 h mean > 0 with day-bootstrap lower bound > 0, n ≥ 30, both years positive.

**RESULT (2026-11-16): FAIL (n too small for the primary) — pump in the first minute, then a slow fade (a lead).** 218 perp-launch announcements, 78 coin events with Binance spot; only 22 have spot bars before and 72 h after (the other 56 launched the perp *before* any Binance spot listing — no independent spot sample exists). Dev (10): **first minute +17.20%**; long after +1 min: +4 h −0.10% [−4.28, +3.30] (primary, FAIL), +24 h −10.01%. As a sign flip (reported only): **short +24 h +9.61% [+5.86, +12.77], 9/10 positive; 2024-08 → 2025-02 (12): short +72 h +10.80% [+0.03, +19.53], 9/12**. Same shape as §4.35 (new perps bleed after the first day) and §4.44 (+24 h fade after listings). **Forward test (pre-registered now):** short Binance spot at +1 min after a perp-launch announcement, exit +24 h, costs 0.20%, on launches from 2026-11-17 for coins with Binance spot; pass at n ≥ 15 with mean > 0 and lower bound > 0 (spot bars from the data.binance.vision archive). `research/events/perp_launch.py`, `out/perp_launch_events.parquet`, `out/perp_launch.json`, `logs/perp_launch.log`.

### 4.50 Pairs stat-arb on liquid perps (pre-registered 2026-11-16, before results)

**Why:** a different methodology from everything above — relative value between co-moving coins, with far lower turnover than §4.48's hourly book. Classic in equities; unverified on crypto perps here.
**Formation (every Monday 00:00 UTC, using only the past 30 days of hourly closes):** universe = perps ≥ 60 days old with trailing 7-day quote volume ≥ $140M; for every pair, the OLS hedge ratio β of log prices and the correlation of hourly log returns; keep the 20 pairs with the highest return correlation (≥ 0.8) whose spread (log A − β log B) has a half-life between 2 h and 72 h (AR(1) on hourly spread).
**Trading (the following 7 days, hourly):** z = (spread − 30-day mean)/30-day sd, fixed at formation; enter when |z| ≥ 2 (short the rich leg, long the cheap leg, β-weighted, 1/20 of capital per pair, 1× gross per pair), exit at |z| ≤ 0.5, stop at |z| ≥ 4, force-close at the end of the week. Entry/exit at the next hour's first-minute price. Costs 0.05% fee + 0.05% slippage per side per leg.
**Pass:** dev 2025-03 → 2026-09 daily net mean > 0 with week-block lower bound > 0, Sharpe ≥ 1.5, both years positive. Money: $100 at 1×/2×/3×.

**RESULT (2026-11-16): FAIL.** 107 weekly formations, median 20 pairs (corr ≥ 0.8, half-life 2–72 h). Dev **net −0.043%/day [−0.064, −0.023], Sharpe −3.63**, 6/19 months, 2025 −0.025%, 2026 −0.064%; 2024-10 → 2025-02 −0.032%; Oct–Nov −0.023%. **Reading:** on liquid perps the co-moving pairs a 30-day window finds do not mean-revert enough within the next week to pay four legs of costs; spreads that diverge past 2σ tend to keep going (stops at 4σ). `research/portfolio/pairs.py`, `out/pairs.json`, `logs/pairs.log`.

### 4.51 Hour-of-day seasonality on an alt basket (pre-registered 2026-11-16, before results)

**Why:** session effects (Asian open, US open, funding hours) are folklore and unverified as a trading rule here; §4.x time-of-day tests only looked at spike outcomes, not at holding the market by hour.
**Basket:** equal-weight liquid Binance perps (≥ 30 days old, trailing 24 h quote volume ≥ $20M), hourly returns from the minute-:00 price (§4.48 panel); BTC alone reported.
**Rule (walk-forward, refit daily on the trailing 90 days only):** for each UTC hour h, the mean basket return over the past 90 days and its t-stat; hold the basket **long through hour h if t ≥ 2, short if t ≤ −2**, flat otherwise. Costs 0.10% per side whenever the position changes.
**Pass:** dev 2025-03 → 2026-09 daily net mean > 0 with week-block lower bound > 0, Sharpe ≥ 1.5, both years positive. Reported: how many hours qualify per day, and the same with t ≥ 1.5.

**RESULT (2026-11-16): FAIL — no out-of-sample hour-of-day effect.** Basket, t ≥ 2 (median 1 qualifying hour/day): **gross +0.007%/day [−0.057, +0.068]**, net −0.199%/day, 0/19 months; t ≥ 1.5: gross −0.031%. BTC alone: gross −0.011% / +0.001%. Before dev and Oct–Nov the gross is negative too. **Reading:** the hours that look strong in a 90-day window are noise; time of day is closed for holding the market as it was for spike outcomes. `research/portfolio/seasonality.py`, `out/seasonality.json`, `logs/seasonality.log`.

### 4.52 Kimchi premium: Upbit-KRW vs Binance as a signal (pre-registered 2026-11-16, before results)

**Why:** a new information source — Korean retail demand. When a coin trades at a premium on Upbit (KRW) over Binance, local demand leads or the gap closes by Binance rising/falling. Folklore, unverified.
**Data:** Upbit public daily candles (`/v1/candles/days`, UTC-day closes) for every KRW market with a Binance USDT perp, plus KRW-USDT; premium p = Upbit KRW close / (Binance close × Upbit USDT-KRW close) − 1, per coin-day, 2024-08 → 2026-11.
**Primary (cross-sectional, daily at 00:00 UTC):** signal = 1-day change in premium Δp; universe = coins in both with Binance 20-day median quote volume ≥ $5M; long the top 20% / short the bottom 20% **with the sign of the trailing 60-day mean daily rank-IC** (walk-forward, as §4.33); hold 1 day; costs 0.05% fee + 0.05% slippage per side on turnover. Secondary: signal = premium level.
**Event (reported):** premium crossing above +5% from below +2% the day before → Binance return next 1 / 3 days (sign not fixed in advance; reported both ways).
**Pass (primary):** dev 2025-03 → 2026-09 daily net mean > 0 with week-block lower bound > 0, Sharpe ≥ 1.0, both years positive.

**RESULT (2026-11-16): primary FAIL; the premium *level* is the strongest gross cross-sectional signal in the ledger.** Panel 74,019 coin-days, 232 coins (median 90/day), premium median +0.08%, p95 +0.58%. **Primary Δp:** IC −0.002, gross −0.053%/day, net −0.404%/day — FAIL. **Secondary, premium level (IC −0.028 → the trailing-IC sign shorts high-premium coins):** **gross +0.347%/day [+0.231, +0.455], Sharpe +4.43, 17/19 months**, 2025 +0.30%, 2026 +0.40%; before dev +0.134% gross; Oct–Nov **+0.320% [+0.015, +0.644]**. **Net +0.073% [−0.042, +0.181]** — daily turnover eats ~0.27%/day. Event: a premium jump above +5% (from < +2%) → Binance **−2.13% over 3 days, median −4.49% (n 67)**. **Reading:** Korean over-demand predicts underperformance on Binance; the daily book's turnover is the problem, not the signal → §4.53. Upbit pagination bug in the first run (unencoded space in `to`) fixed before any result was read. `research/events/kimchi.py`, `out/upbit_daily.parquet`, `out/kimchi_panel.parquet`, `out/kimchi.json`, `logs/kimchi.log`.

### 4.53 Kimchi premium, low-turnover book (pre-registered 2026-11-16, after §4.52's secondary result, before computing this)

**Contamination stated:** the signal (premium level, short high / long low) was seen working gross in §4.52 on every period. Only the execution changes here, so the test is whether a realistic low-turnover book keeps it after costs; the decision also requires a forward paper period.
**Signal:** premium level p (§4.52), fixed sign: **short high p, long low p** (no trailing-IC flip). Universe as §4.52.
**Books (each fixed in advance):** (a) **hysteresis (primary):** enter the top/bottom 20% by p, stay until the coin leaves the top/bottom 40%; equal weight per side, rebalanced daily; (b) hold H = 3 days, overlapping thirds; (c) hold H = 5 days. Costs 0.05% + 0.05% per side on turnover; funding charged where history exists (Binance archive, §4.37), reported both ways.
**Pass:** dev 2025-03 → 2026-09 net daily mean > 0 with week-block lower bound > 0, Sharpe ≥ 1.5, both years positive; AND 2024-08 → 2025-02 net > 0; AND Oct–Nov 2026 net > 0. Then a forward paper period from 2026-11-17 (≥ 30 days) before any money.

**RESULT (2026-11-16): FAIL — the drift is paid for through funding.** Hysteresis (primary, turnover 2.05×/day): **dev net +0.137%/day [+0.033, +0.226], Sharpe 2.04, 14/19 months, both years — but net of funding −0.005% [−0.110, +0.090]**; 2024-08 → 2025-02 net −0.065% (gross +0.151%); Oct–Nov net 0.000%. Hold 3 d: net +0.162% (Sharpe 2.97) → with funding +0.031%; hold 5 d: +0.142% → +0.026%. **Reading:** high-premium coins are where shorts pay heavy funding; the next-day underperformance the premium predicts is almost exactly what the short pays to hold it — the same "priced in through funding" result as §4.38. Before dev the signal is weak even before funding. Closed. `research/events/kimchi_book.py`, `out/kimchi_book.json`, `logs/kimchi_book.log`.

### 4.54 Copy consistent Hyperliquid traders, not last month's winners (pre-registered 2026-11-16, after §4.41, before computing this)

**Why:** §4.41 ranked by one month of raw PnL, which rewards one lucky swing and large accounts. Consistency over a longer window may separate skill from luck.
**Data:** §4.41's 1,400 wallets. **Formation = 3 months** (Jun–Aug → Sep, Jul–Sep → Oct, Aug–Oct → Nov 1–15). **Score:** weekly realized-PnL Sharpe (mean/sd of weekly PnL) over the 13 formation weeks; eligible: ≥ 8 active weeks, ≥ 30 closing fills, formation PnL > 0.
**Test:** (a) Spearman(score, next-month PnL) over eligible wallets; (b) copy the top 20 by score exactly as §4.41 (Binance price 60 s after each fill, 0.20% round trip; 10 s / 300 s reported).
**Pass:** Spearman lower bound > 0 in 3/3 AND copy pooled per-trade lower bound > 0 with ≥ 2/3 months positive. Three test months is little data; a pass would go to a forward paper test, not to money.

**RESULT (2026-11-16): FAIL — consistent traders keep earning, but their direction is not what earns.** Eligible 289 / 301 / 341 wallets. Spearman(3-month weekly-PnL Sharpe, next-month PnL): +0.082 [−0.033, +0.178], **+0.146 [+0.041, +0.242], +0.109 [+0.004, +0.213]** — lower bound > 0 in 2/3 (needs 3/3). The selected top 20 **stay profitable in every test month (next-month median +$1,790, +$1,307, +$795)**, yet copying their positions at Binance prices: +0.58% [−0.44, +1.70], −0.57%, **−1.79% [−3.30, −0.92]**; pooled 1,200 trades **−0.54% [−1.17, +0.11]**, 1/3 months; delay irrelevant (10 s ≈ 300 s). **Reading:** skill exists — consistency over three months predicts next month better than one month of PnL (§4.41) — but it lives in *how* these wallets trade (maker fills and rebates, sizing, Hyperliquid-only coins, exits) rather than in the direction a copier can mirror with taker orders. Wallet copying is closed unless execution, not direction, is copied. `research/wallets/hl_consistency.py`, `out/hl_consistency.json`, `logs/hl_consistency.log`.

**Diagnostic (2026-11-16, no verdict):** how the top-20 consistent wallets (Aug–Oct) trade vs everyone else: **maker share 69% vs 57%; 57% of their fills and 48% of their PnL are on coins with no Binance perp** (Hyperliquid-only and builder markets); median 1,493 fills and 26 coins per wallet vs 310 and 7. Their edge is a market-making style across many illiquid Hyperliquid markets — not a direction a Binance copier can mirror.

### 4.55 How fast can we see an announcement? Polling latency measurement (pre-registered 2026-11-16, before data)

**Why:** §4.45/§4.46 put the whole edge in the first 1–3 s (Binance: +12.6% at 1 s, +5.4% at 3 s; Upbit listings: +9.2% at 1 s). With $100 capital the order size is no obstacle; detection latency is. Measure it before building anything that trades.
**Method:** a standalone watcher (no trading, no live-app code) polls the public Binance CMS list (all catalogs, newest 3) and the Upbit trade-notice list (newest 5), each every 10 s, offset by 5 s (polite: ≈ 360 requests/h per host). For every notice not seen before, it records first-seen time, the published timestamp, title and category. **Detection delay = first_seen − published.** With a 10 s poll, the poll phase adds U(0, 10) s, so the publication-side delay (CDN / API visibility) is estimated by the **minimum** and the 10th percentile across notices, and by delay − U(0,10) deconvolution.
**Decision (after ≥ 10 relevant notices per venue — listings, delistings, warnings, perp launches):** if the estimated visibility delay through public polling is ≤ 1 s, a faster poller (≤ 1 s) could sit on the +5–12% part of the curve → design a paper sniper (§4.56). If it is ≥ 3 s, public polling cannot win; the only remaining route is a push feed (Binance's announcement websocket, which needs a read-only API key — the user's decision).

**Interim (2026-11-17, verdict still needs ≥ 10 notices per venue):** Binance — the two clean detections (awake, previous poll ≤ 30 s earlier) showed the notice **84.5 s and 76.7 s after `releaseDate`**; the 10 s poll explains at most 10 s, so the public CMS list itself lags publication by ~70–80 s, while the market moves +2.3 s after publication (§4.45). Upbit — the notice API refuses a 10 s cadence (429), tolerating roughly one call per 20–30 s, so polling it cannot be fast enough either. If the remaining notices agree, public polling is ruled out for both venues and only a push feed (Binance's signed announcement websocket) remains.

### 4.56 Launch-day behaviour of new Binance perps (pre-registered 2026-11-16, before results)

**Why:** big moves without a latency race — a perp's launch time is scheduled, so nobody gets there first. §4.35 shorted from the close of day 1; the first hours after launch were never tested. The recurring pattern (§4.44/4.46/4.49: pump on news, fade over 1–3 days) predicts a fade from early in the launch day.
**Events:** every Binance USDT perp whose first 1-min bar is ≥ 2024-08-11 (the §4.35 set, ≈ 320 listings, delisted coins absent — biased against the short). Launch = first bar.
**Trade (primary): short at the open of launch + 15 min, exit at launch + 24 h**; reported: entries +5 / +60 min, exits +1 h / +4 h / +72 h, and the long side. A 1× short cannot lose more than its margin, so each trade's loss is capped at −100% (liquidation when the high reaches 2× the entry). Costs 0.08% + 0.30% slippage (launch-hour books are thin). Funding from the Binance archive charged over the hold.
**Pass:** dev 2025-03 → 2026-09 mean > 0 with week-block bootstrap lower bound > 0, both years positive, ≥ 60% of quarters positive; 2024-08 → 2025-02 and Oct–Nov reported. Money: $100, 10% of equity per launch, 1×/2×, liquidation at the intrabar high.

**RESULT (2026-11-16): FAIL — a sell-options payoff again.** 232 dev launches (87 earlier). **Primary (short +15 min → 24 h): mean −2.79% [−7.08, +1.74], median +5.94%, win 63%**, 2/7 quarters; 2025 −3.67%, 2026 +0.32%. Every short cell has a positive median (+1 to +12%) and a negative mean: within 24 h of the +15 min entry the median worst rise is +17.5%, **18% of launches see +50% and 8% double** (a 1× short is liquidated). The long side mirrors it: **+1.53% mean, median −6.70%, win 36%** (earlier period +2.42%, median −4.51%) — a lottery ticket. **Reading:** new perps usually fade, but the rare squeeze is large enough to pay for all the fades; whoever is short is selling that tail. → §4.57 tests buying it with a stop. `research/listing/launch_day.py`, `out/launch_day.parquet`, `out/launch_day.json`, `logs/launch_day.log`.

### 4.57 Lottery long on new perps: stop small, let the squeeze run (pre-registered 2026-11-16, after §4.56, before computing this)

**Contamination stated:** the idea comes from §4.56's long side (same 319 launches, mean +1.5% / median −6.7%). Only the exit rule is new; the decision therefore also requires the earlier period and a forward test.
**Trade:** long at the open of launch + 15 min; **stop −10%** (fill at the stop −0.30%); **trail 25% from the running peak once up ≥ +20%**; time exit at 72 h. One position per launch. Costs 0.08% + 0.30% slippage; funding charged. Reported: stop −5% / −15%, trail 15% / 40%.
**Money (primary judge for a lottery):** $100, a fixed 10% of equity per launch, 1× and 3× (stop placed inside liquidation), all launches in order; two-month windows: median, share of windows ≥ $1,100, worst window.
**Pass:** dev 2025-03 → 2026-09 per-trade mean > 0 with week-block lower bound > 0, both years positive; AND 2024-08 → 2025-02 mean > 0; then a forward paper test on launches from 2026-11-17 (≥ 15).

**RESULT (2026-11-16): FAIL — the lottery pays, but too rarely to compound.** 232 dev launches. **Primary (stop 10%, trail 25%): +1.56% [−1.77, +4.93] per launch, median −10.35%, win 24%**, 2025 +2.69%, **2026 −2.44%**; earlier period +6.05% [−1.61, +15.43]. Wider trail 40%: +6.17% [−1.14, +17.58], best trade **+999% (one coin)**; stop 5% / trail 40% +4.57%. Money ($100, 10% per launch, two-month windows): primary median **$103 at 1×, $100 at 3×** (worst $56, best $260); trail 40% at 3×: median $95, best $465 — **0% of windows reach $1,100**. **Reading:** buying new perps with a stop does capture the rare squeeze, but one or two coins a year carry the whole mean; with ~12 launches a month and 10% slots that is a coin flip on whether the window contains one. Closed unless the squeeze can be picked in advance. `research/listing/lottery_long.py`, `out/lottery_long.parquet`, `out/lottery_long.json`, `logs/lottery_long.log`.

### 4.58 Donchian trend-following portfolio on all Binance perps (pre-registered 2026-11-16, before results)

**Why:** the big wins (+50–500% runners, §4.x "cannot score the tail") might be caught by *holding* breakouts rather than predicting them — classic CTA trend following, never run here as a portfolio. Late entry by design, so latency is irrelevant; payoff is convex (small losses, rare large wins), which is what $100 needs.
**Universe (each day):** Binance USDT perps ≥ 60 days old with 20-day median quote volume ≥ $10M. Daily bars (UTC).
**Rules (primary = long only):** enter long at the day's close when close > highest high of the prior 20 days; exit at the close when close < lowest low of the prior 10 days. **Sizing (turtle unit):** notional = 1% of equity / (ATR20 / price), capped at 20% of equity per coin and 300% gross. Reported: long/short (mirror: 20-day low breakdown, exit on the 10-day high) and 55/20-day channels.
**Costs:** 0.10% per side; funding from the Binance archive (to 2026-10), charged daily on open positions.
**Judge:** daily portfolio return on equity. **Pass:** dev 2025-03 → 2026-09 mean > 0 with week-block lower bound > 0, Sharpe ≥ 1.0, both years positive. Money: $100 compounded, two-month windows at the base size and at 2× (units doubled), median and share ≥ $1,100; 2024-10 → 2025-02 and Oct–Nov 2026 reported.

**RESULT (2026-11-16): FAIL — trend following on alts ruins at turtle size.** Long-only 20/10 (avg 14.5 positions, 2.31× gross): **dev +0.223%/day [−0.489, +0.981], Sharpe +0.41**, 10/19 months, 2025 −0.01%, 2026 +0.48%; $100 → two-month median **$86** (3×: $10); 2024-10 → 2025-02 −0.21%/day; **Oct–Nov −2.31%/day**. Long/short 20/10 and long-only 55/20 **drove equity to zero inside the simulation** (the series stop where equity hit $1). Survivorship (delisted coins absent) favours the longs, so the truth is worse. **Reading:** breakouts on alts do sometimes run, but at 1%-per-ATR sizing the whipsaws and the regime turns (Oct–Nov) cost more than the runs pay; a smaller size would only shrink a near-zero Sharpe. `research/portfolio/donchian.py`, `out/donchian.json`, `logs/donchian.log`.

### 4.59 Pre-announcement footprint: do coins move before Binance listing news? (pre-registered 2026-11-16, before results)

**Why:** §4.44/§4.45 put +12.8% in the first seconds after a listing/airdrop announcement — a race we cannot win. If insiders position before the news, the coin may show abnormal return or volume in the hours before; a detector could then buy *before* the announcement with no latency race. Step one: does a footprint exist at all.
**Events:** the §4.44 long events (Binance spot listings and HODLer airdrops of coins with a trading Binance perp), 2024-08 → 2026-10; the newly crawled announcements to 2026-11-15 included.
**Measures (Binance perp 1-min bars, all strictly before `published_ts`):** abnormal return AR = coin return − BTC return over [−24 h, −1 min] and [−72 h, −24 h]; volume ratio VR = quote volume in [−24 h, −1 min] / median 24 h volume over the prior 30 days; same for [−6 h, −1 min].
**Controls:** for every event, 10 random times from the same coin's prior 90 days with no announcement within ±7 days (matched coin, matched hour-of-day).
**Pass (a footprint exists):** event − control mean AR(−24 h) > 0 with event-bootstrap lower bound > 0 AND median VR(−24 h) event > control with the Mann-Whitney p < 0.01. If it passes, §4.60 builds a detector and judges it on precision (false alarms per true listing) and the money it makes when wrong.

**RESULT (2026-11-16): FAIL — no price footprint; a weak volume one.** **Look-ahead caught before the verdict:** the first run ended its return windows on the 1-min bar *starting* just before publication, which for a notice at hh:mm:05 is the bar that contains the announcement jump — it showed a false +15 pp "footprint". Fixed (windows end on bars closed before publication; event–control pairs keyed by symbol and time). Corrected, 30 events with 30 days of history (28 coins), 198 matched controls: abnormal return vs BTC over [−24 h, −1 min] **paired diff +2.01 pp [−0.95, +5.49]**; [−6 h] +0.85 pp [−1.09, +2.81]; [−72 h, −24 h] −0.44 pp. Volume ratio: [−24 h] median 1.18× vs 0.79× (Mann-Whitney p 0.038); **[−6 h] 1.24× vs 0.60× (p 0.002)**. **Reading:** listings do not leak into price beforehand (within this small sample); volume is somewhat higher in the last six hours, but 30 events cannot support a detector whose base rate is one listing among thousands of coin-days. Closed until the event count grows. `research/events/pre_footprint.py`, `out/pre_footprint.parquet`, `out/pre_footprint.json`, `logs/pre_footprint.log`.

### 4.60 Crowded-short squeeze: long coins with deeply negative funding (pre-registered 2026-11-16, before results)

**Why:** a big-payoff, latency-free idea: when shorts pay heavy funding for days, the crowd is short and any turn forces covering. §4.38/4.39 only looked at minutes around a settlement; holding through a multi-day squeeze was never tested. Convex payoff (pay funding, hope for a squeeze) — what $100 needs.
**Signal (daily, 00:00 UTC, causal):** a coin's funding summed over the past 3 days ≤ −0.30% (≈ −0.1% per 8 h), Binance funding archive; universe ≥ 30 days old, 20-day median quote volume ≥ $5M; one entry per coin per 7 days. Reported: thresholds −0.15% / −0.60%.
**Trade:** long at the day's close; **exit after 7 days (primary)**, 3 days reported; stop −20% on the daily low (fill at stop −0.30%); funding paid daily; costs 0.10% per side.
**Pass:** dev 2025-03 → 2026-09 per-trade mean > 0 with week-block lower bound > 0, both years positive; 2024-08 → 2025-02 and Oct 2026 reported. Money: $100, 10% of equity per signal, 1×/2×, two-month windows (median, share ≥ $1,100).

**RESULT (2026-11-16): FAIL — crowded shorts are usually right.** Primary (3-day funding ≤ −0.30%, hold 7 d, stop −20%; 2,709 dev trades): **mean −0.26% [−1.98, +1.52], median −3.41%, win 39%**, funding paid −2.17% per trade; 2025 +0.30%, 2026 −1.05%; before dev −1.74%; **Oct 2026 −8.75%**. Squeezes happen (best +443%; +1,514% at the −0.15% threshold) but not often enough: every cell's lower bound is below zero, and the shorts' funding is a real cost. **Caveat:** the money simulation gave each signal 10% of equity with no gross cap, so on days with many signals exposure exceeded 100% and some windows went below $0 — those money figures are invalid; the per-trade verdict does not depend on them. `research/carry/squeeze_long.py`, `out/squeeze_long.json`, `logs/squeeze_long.log`.

### 4.61 OKX spot-listing announcements on Binance perps — a slower race? (pre-registered 2026-11-17, before results)

**Why:** Binance and Upbit news is priced in 1–3 s (§4.45, §4.46) and their public feeds are slow or rate-limited (§4.55). OKX's public announcement API allows ~20 requests per 2 s, so a ≤ 1 s poll is possible; the question is whether the market reacts to OKX listing news slowly enough for that to matter.
**Events:** OKX "new listings" notices for **spot** listings ("OKX to list X for spot trading", "OKX will launch X/USD… for spot trading"), 2024-08 → 2026-11, ticker parsed from the title, where the coin's Binance USDT perp trades at publication; Binance aggTrades from disk or the public archive.
**Timestamp check:** median lag from `published_ts` to the first Binance trade ≥ 2% above the pre-publication price (as §4.45).
**Trade:** long at the first Binance trade at or after pub + L, L ∈ {1, 3, 5, 10, 30, 60} s (0.20% slippage + 0.05% fee per side), exit +5 / **+30 min (primary)** / +4 h. **Primary L = 5 s.**
**Pass:** dev 2025-03 → 2026-09 mean > 0 with day-bootstrap lower bound > 0, n ≥ 20, both years positive; AND at L = 10 s still > 0.

**RESULT (2026-11-17): FAIL — OKX spot listings do not move Binance prices.** 97 OKX spot-listing notices, 68 with a Binance perp, 48 with trade data (47 dev). Move from the pre-publication price: 1 s +0.03%, 10 s +0.05%, 60 s +0.13%; the first +2% comes a median **22 min** after publication (p10 84 s) and 19% never rise 2% — no announcement reaction. Net per event, 30 min exit: **5 s −0.15% [−0.72, +0.45]**; every latency −0.1 to −0.3%; 4 h −1.6 to −2.0% (lower bounds < 0). **Reading:** only the venue whose listing changes access for the coin's main buyers moves the price (Binance, Upbit KRW); an OKX spot listing for a coin already on Binance is no news. Fast OKX polling has nothing to catch. `research/events/okx_listing.py`, `out/okx_listing.parquet`, `out/okx_listing.json`, `logs/okx_listing.log`.

### 4.62 Binance perp-delisting notices: short until the contract closes (pre-registered 2026-11-17, before results)

**Why:** a perp-delisting notice gives a fixed deadline: everyone must close before it, nobody new goes long, and the coin loses its main derivatives venue. If the decline continues *after* the first minute, a short entered with a slow (polling) feed could capture it. Delisted perps are absent from the store (survivorship hid them from every earlier test); the public archive (data.binance.vision daily 1-min klines) still has them.
**Events:** "Binance Futures Will Delist USDⓈ-M … Perpetual" notices, 2024-08 → 2026-11 (35 notices; every `XXXUSDT` symbol in the title, COIN-M excluded).
**Trade:** **short at the open of the first minute ≥ 60 s after publication**; exits +4 h, **+24 h (primary)**, +72 h, or the last bar before delisting if earlier; costs 0.08% + 0.30% slippage (thin books); funding not charged (archive lacks delisted symbols — stated). Reported: the first-minute move (what the race takes).
**Pass:** dev 2025-03 → 2026-09 mean > 0 with day-bootstrap lower bound > 0, n ≥ 20, both years positive.

**RESULT (2026-11-17): FAIL (n) — a large but unstable effect.** 34 notices, 26 USDT perps named, 23 with archive bars (15 dev, 8 other). **Dev short +1 min → 24 h: +15.36% [+4.85, +25.19], median +19.37%, win 67%** (2025 +16.6%, 2026 +12.0%); +72 h +15.07% [+1.18, +27.32]. But n 15 < 20, and **outside dev the same trade lost −5.83% [−13.34, −1.53] (n 8)**. The first hours are violent both ways: dev first-minute move −11.38% for the short (some notices squeeze thin perps up), +4 h mean −14.28% with a lower bound of −80.8%. **Reading:** delisted perps do tend to fall over the following day, but the first hours can squeeze hard and the effect flips between periods; at ~1.5 notices a month a forward test needs a year. Kept as a lead: re-run when n ≥ 20 new notices. `research/events/perp_delist.py`, `out/delist_klines/`, `out/perp_delist.parquet`, `out/perp_delist.json`, `logs/perp_delist.log`.

### 4.63 Cheap options → BTC breakout: a DVOL-timed perp straddle (pre-registered 2026-11-17, before results)

**Why:** a new information source — the options market's own forecast. Deribit's DVOL (BTC 30-day implied vol) is public. When implied vol is unusually low the market prices little movement; if breakouts follow, a two-sided stop entry ("perp straddle", §4.36) on BTC with leverage is a convex, latency-free bet.
**Data:** DVOL hourly (Deribit public API) 2024-08 → 2026-11; BTCUSDT 1-min bars (Binance).
**Signal (daily, 00:00 UTC, causal):** DVOL close at 00:00 vs its trailing 90-day distribution; **compressed = bottom 20%**. Reported: bottom 10%, and IV/RV (DVOL vs 7-day realized vol of BTC) < 0.8.
**Trade (every day; compressed days are the test):** at 00:00 UTC buy-stop at +1% and sell-stop at −1% from the 00:00 price; first touch fills (+0.05% slippage); then trail 1% from the best price, exit at 24 h; same-bar double touch charged −2%. Costs 0.05% fee + 0.05% slippage per side. Reported: k = 0.5% / 2%.
**Pass:** dev 2025-03 → 2026-09 on compressed days: per-day mean > 0 with week-block lower bound > 0, both years positive; AND compressed − all-days ≥ +0.3 pp with lower bound > 0 (the timing must add something). Money: $100 at 5× and 10× on compressed days only, two-month windows (median, share ≥ $1,100, liquidation at the intraday adverse move).

**RESULT (2026-11-17): FAIL — cheap options are cheap for a reason.** DVOL hourly from Deribit, 566 dev days. When DVOL sits in its bottom 20%, **BTC's next-day move is smaller, not larger: |move| 1.33% vs 1.60% on all days** (IV/RV < 0.8 days are the exception, 2.45%, but the straddle still loses there). Straddle k 1% (primary): **compressed days −0.142%/day [−0.252, −0.013]**, all days −0.187%; compressed − all +0.045 pp [−0.064, +0.174]; every k and filter is negative in dev and before it; Oct–Nov −0.08%. Money, compressed days only: 5× median $70, 10× $46, 0% of windows reach $1,100. **Reading:** the options market's vol forecast is right on average; a perp straddle pays two stop-outs' worth of costs on days that are quiet exactly as priced. `research/vol/dvol_straddle.py`, `out/dvol_btc.parquet`, `out/dvol_straddle.parquet`, `out/dvol_straddle.json`, `logs/dvol_straddle.log`.

### 4.64 Regime switch by BTC trend: long trail-15 in up-markets, perp straddle in down-markets (pre-registered 2026-11-17, before results)

**Why:** the long exits lose in dumps (Oct–Nov live and §4.30); the two-sided straddle (§4.36) was the only arm positive in the Oct–Nov dump. §4.20 switched on the strategies' own trailing PnL (near miss); this switches on a market state known at entry and never used for switching: BTC's trend.
**Rows:** §4.30/§4.36 pool A (pct_m ≥ 0.85) and the independent band 0.50–0.85, 24 h paths.
**Rule:** at each spike, BTC's 30-day return measured at the spike minute (Binance closes, causal). **BTC30 ≥ 0 → long trail-15 (stop 15) entered now; BTC30 < 0 → straddle k = 3% (§4.36).** Reported: 14-day and 60-day trends, and the reverse mapping as a control.
**Pass:** dev pool A EV > 0 with day-bootstrap lower bound > 0; beats long trail-15 by ≥ +0.5 pp with lower bound > 0; band 0.50–0.85 EV > 0 with lower bound > 0; both years positive.

**RESULT (2026-11-17): FAIL — BTC's trend does not tell which exit will work.** Primary (BTC30 up → trail-15, down → straddle 3%): **dev pool A +0.40% [−0.15, +0.93], vs trail-15 +0.15 pp [−0.24, +0.55]**; band +0.03%; Oct–Nov −1.66%. **The reversed mapping (control) does as well or better on pool A** (BTC30 +0.26%, BTC14 +0.51% [+0.03, +1.06], BTC60 +0.42%) and is the better one in Oct–Nov (+0.34 to +0.87%), but loses on the independent band (−0.14 to −0.34%). No mapping is consistent across pool, band and period. **Reading:** a market-trend switch is noise on top of the same two arms; regime switching (§4.18, §4.20, now this) is closed. `research/exit_path/regime_switch_btc.py`, `out/regime_switch_btc.json`, `logs/regime_switch_btc.log`.

### 4.65 Hyperliquid stock perps: do closed-market moves reverse after the US open? (pre-registered 2026-11-17, before results)

**Why:** §4.54's consistent Hyperliquid winners make much of their non-Binance PnL in `xyz:` builder perps on real stocks (KIOXIA, NBIS, CRCL, MU, INTC, RKLB…). These trade 24/7 while the stock exchange is closed, so overnight/weekend prices are set by thin crypto-side flow. If they overshoot, they should snap back once the real stock trades. This needs only the perp's own price and the exchange calendar — no speed race, no stock feed.
**Data:** Hyperliquid `xyz:` hourly candles (2026-04 → 2026-11); Yahoo 60-min bars for the matching US ticker (defines exactly which hours the stock traded). Universe: xyz markets whose name is a US-listed ticker with Yahoo data (commodities, FX, indices and Asian listings excluded), ≥ 1,000 perp bars.
**Event:** each US session open (first Yahoo bar of a trading day). Closed-hours perp move M = perp close in the hour before the open ÷ perp close at the end of the previous session − 1.
**Trade (primary):** if |M| ≥ 2%, take the opposite side (−sign M) at the open hour's first price; exit after **1 h** (primary), 3 h and the session close reported. Costs 0.10% fee + 0.10% slippage per side (thin builder books).
**Also reported:** Spearman(M, the stock's actual overnight gap) — is the perp informative; Spearman(M, perp return in the first hour after the open) — negative = overshoot.
**Pass:** mean net > 0 with day-bootstrap lower bound > 0, n ≥ 50, both halves of the sample (2026-04 → 07, 2026-08 → 11) positive. The dev window rule cannot apply (perp history starts 2026-04); a pass goes to a forward paper test.

**RESULT (2026-11-17): FAIL — the stock perps price the closed market correctly.** 78 xyz perps matched to US tickers (price ratio check 0.9–1.1), 8,920 session opens. **Spearman(closed-hours perp move, the stock's actual opening gap) = +0.927** — the perp is an excellent predictor of the open. No overshoot: Spearman(M, perp return in the first hour after the open) **+0.074**, rest of session +0.095 (slight continuation). Fading |M| ≥ 2%, 1 h: **−0.59% [−0.88, −0.29]**, win 35%, both halves negative (−0.50%, −0.65%); every threshold and exit negative. Following the move instead would gross ≈ +0.2% against 0.4% round-trip costs. **Reading:** Hyperliquid's stock perps are efficient overnight price discovery; the consistent winners' PnL there (§4.54) is not a closed-market mispricing — most likely market making in thin books, which needs continuous L2 data we do not record. `research/stockperps/overnight_reversal.py`, `out/stockperps/`, `out/stockperp_overnight.parquet`, `out/stockperp_overnight.json`, `logs/stockperp_overnight.log`.

### 4.66 Market making in thin Hyperliquid markets (pre-registered 2026-11-17; data collection starts now, analysis after ≥ 7 days)

**Why:** §4.54/§4.65 point to market making as the consistent Hyperliquid winners' edge: 69% maker fills, half their PnL on xyz/HL-only markets, no closed-market mispricing. Simulate it on our own recorded data before believing it.
**Data (new recorder `research/stockperps/hl_l2_recorder.py`, no trading):** Hyperliquid websocket `l2Book` (top 5 levels, sampled ≤ 1/s per coin) and `trades` for 20 markets — the xyz stock/commodity perps and HL-only coins where the §4.54 top-20 earned most (xyz:KIOXIA, NBIS, CRCL, SPCX, SILVER, BRENTOIL, RKLB, SNDK, SKHX, MU, INTC, MSTR, HOOD, CASHCAT and others in the list) — hourly parquet in `data/hl_mm/`.
**Simulation (fixed now):** quote 1 unit (notional $50) at the best bid and best ask whenever the spread ≥ 2 × the maker fee; join the back of the queue: a quote fills only when a trade prints **through** our price (strictly better for the taker) — queue-conservative as §4.40; inventory cap ±3 units, skew quotes by one tick against inventory; mark-to-market at the mid; fees = Hyperliquid base maker fee for builder markets (taken from the API fee schedule at analysis time; 0.015% if unavailable).
**Pass:** net PnL per $ traded > 0 with day-bootstrap lower bound > 0 over ≥ 7 recorded days, positive in ≥ 60% of markets, and adverse-selection mark-out (mid 10 s after fills) reported. A pass means a paper market-maker next, not money.

### 4.67 A book of weak edges: carry + straddle + trail combined (pre-registered 2026-11-17, before results)

**Why:** no single edge passes, but three are mildly positive on dev: cross-venue funding carry (§4.37, +12.7% APR, Sharpe 1.56), the perp straddle on pool A (§4.36, +0.41%/spike) and long trail-15 on pool A (+0.25%/spike). If their daily PnL is uncorrelated, the combination's Sharpe is higher than any part, which is what makes leverage survivable. A new methodology here: portfolio construction across edges rather than another signal.
**Daily series (dev 2025-03 → 2026-09):** (a) carry: §4.37 primary book's daily return on capital (θ 0.05%, 1×); (b) straddle: each pool-A spike gets a 5% slot of a sleeve, daily PnL = sum of closed trades' returns × 5% by exit day; (c) trail-15: same construction. Weights fixed in advance: **risk parity on the trailing 90 days of each sleeve's daily vol (walk-forward)**, total scaled to a 40% annualized vol target (= about 2× the book's own vol), capped at 5× gross.
**Pass:** dev combined daily mean > 0 with week-block lower bound > 0, annualized Sharpe ≥ 2, both years positive, and pairwise sleeve correlations reported. Money: $100, two-month windows at the vol target: median, share ≥ $1,100, worst. Oct–Nov reported.

**RESULT (2026-11-17): FAIL — uncorrelated, but the walk-forward mix is worse than its best part.** Dev daily correlations: carry–straddle 0.07, carry–trail 0.03, straddle–trail 0.47. Sleeves alone (dev): carry Sharpe +1.51, straddle +1.26, trail-15 +0.66. **Combined (risk parity on trailing 90-day vol, 40% vol target; avg weights carry 0.74 / straddle 0.14 / trail 0.12, avg leverage 4.84×): +0.077%/day [−0.059, +0.208], Sharpe +0.92**, 14/18 months, both years +; Oct–Nov −0.002%/day. $100 → two-month median $106 at the target, $119 at 3× that. **Reading:** the edges are independent, but re-estimating weights and leverage from 90 days of noisy vol adds more noise than the diversification removes, and the result does not beat carry alone; the ceiling of combining these weak edges is a ~1–1.5 Sharpe book — a savings rate, not 11×. `research/portfolio/edge_book.py`, `out/edge_book.json`, `logs/edge_book.log`.

## 5. Change log
- 2026-10-20 — §4.18 regime allocation: DROP (ON/OFF −1.80 units [−17.5,+13.1] vs always-trade OOS); only market breadth relates, negatively (ρ −0.23, not BH-significant).
- 2026-10-20 — §4.17 scorer health: no decay (research edge rising; Oct live AUC 0.707); live alert band 25% of Binance spikes (cross-venue reference) → +10% 27% vs 34% on the frozen band; Binance model trained on 2.6k other-venue rows (harmless, wrong); 11/22 months lose, best 3 = 360% of profit.
- 2026-10-19 — **Crowded tag live in the shadow** (`live/crowd.py`, table `agent_tags`, dashboard split): crowded = mean taker buy/sell ratio of the 12 rows closed before the spike bar > 1.4003. Live API = archive on 101/101 alerts (same call 100%, max diff 0.003). First read Oct 1–19, 112 alerts: crowded (n 22) agent −4.32% / bracket+cut −2.91% vs normal (n 90) −2.81% / −1.29% — crowded worse on every arm by ~1.5pp, same sign as the backtest; n far too small. Read again at ~60 crowded alerts (≈ 2–3 months).
- 2026-10-19 — **CORRECTION to §4.15–4.16:** a Binance metrics row stamped t covers [t, t+5 min) (taker buy volume matches minute bars to 0.02% on that reading, 46% off on the other). The "strict" features used rows stamped ≤ spike time, so the last bucket included the spike minute and up to ~4 min after it — past our entry. Both pre-registered tests rerun with rows stamped ≤ spike − 5 min; the earlier §4.15–4.16 numbers are superseded by the rerun below them.
- 2026-10-19 — Shadow backfill done: 104 alerts ≥0.85 Oct 1–18 (Oct 1–10 replayed, P(stop) out of sample), 96 with all four arms: agent v1 −3.30%, trail-only −3.97%, **bracket+cut −2.11%**, bracket −2.97% per trade. Live so far the cut HELPS (agent − trail +0.66pp), opposite of the Binance backtest; one losing fortnight, not a verdict.
- 2026-10-19 — §4.16: COMBO (7 d + positioning) fails; A+CROWD (skip pre-spike crowded taker buying) +0.52pp [+0.17,+0.89] in-sample, both years, but Sep forward −1.49pp (n 66) → rejected for adoption, track forward.
- 2026-10-19 — §4.15 positioning (OI, long/short, taker) as scorer inputs: KEEP A (+0.21pp [−0.12,+0.56], both years +). Pre-spike crowded taker buying −1.77%/trade both years (descriptive) → §4.16. Shadow now logs trail-only and bracket+cut refs; window limited to alerts from Oct 1 (P(stop) out of sample).
- 2026-10-19 — §4.14 7-day / trail-PnL selectors: KEEP the 24 h scorer. 7-day C +0.33pp [−0.23,+0.88] (both years positive, 12/22 months); trail-PnL B −0.24pp. Cut again costs EV on Binance.
- 2026-10-18 (evening) — §4.13 short-flip and pyramid on the dump model: both killed pre-registered (short leg −3.1pp in 2026; pyramid −0.43/−0.53pp per unit, both years). Agent actions exhausted offline.
- 2026-10-18 (night) — Timing pages rebuilt from a saved builder (`research/pages/band_timing_data.py`, reproduces the earlier JSON exactly) with the user's win/draw/loss reading added: WIN = +10% before −5%, DRAW = neither in 24h, LOSS = else (= the +10/−5 race, `res10`). Weekday→weekend W/D/L: 0.85–0.89 25/23/52→20/26/54; 0.90–0.94 24/19/57→22/23/55; 0.95–1.00 28/9/63→32/14/54. Bracket rows unchanged.
- 2026-10-18 (late) — §4.6d closed with CIs: no trail beats the shipped +15/−15 at the top 1% in either year; tight stop and +10/−5 significantly worse there. Exits closed in every direction on 24 months.
- 2026-10-18 (night) — Backfill done and reproduced (99.1% / 97.6% / verdicts 100%): 17,069 spikes, +7,900 new. 24-month scoring: scorer parity confirmed; research percentile shown to drift; **band picture corrected** — top 1% is the only robust band (+2.4–3.8%/trade under +15/−15), 0.95–0.96 negative; the 0.99+ "anomaly" retracted. No-cap exits closed on capital-day; +15/−15 confirmed over +10/−5.
- 2026-10-18 (later) — §4.3 simultaneity closed: effect reverses inside the top picks, scorer already handles it, re-rankings lose. §4.9 sizing closed: flat stake on 0.95+ beats Kelly-shaped allocation on growth/DD; lower bands drag; 0.99+ band is zero-EV with 67% stops (n=66). Side finding: absolute threshold beats per-day quota.
- 2026-10-18 — Learned monitor (§4.6) and conditional winner extension (§4.6b) both closed: post-entry path carries real information (+0.21 AUC at 8h) but no exit in either direction beats the fixed bracket; best is a tie with ~20% less capital time. Exits closed for good. Correction recorded: "+20% visible from inside" does not hold conditional on being a winner.
- 2026-10-17 (later) — Post-scorer gate closed null (§2.8): new information hurt the tree model, CLM added nothing, no arm beat the scorer inside any band. Candle monitor not pursued.
- 2026-10-17 — Ledger created. CLM replacement-scorer experiment closed (loses to scorer). Gate experiment (§4.1) started. Hyperliquid own-spike trade capture live. Reboot recovery + two store holes refilled (Oct 12, Oct 15–16).
- 2026-10-16 — Hyperliquid shadow model deployed. Venue feature-coverage gap found. Pre-spike prediction tested and closed. Band pages (3) published.
