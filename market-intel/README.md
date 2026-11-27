# market-intel

**Goal: every super-pump token super-spiked first — find *which* spiked token is
the one that runs.**

The spike is the filter, not the signal. Roughly 100+ coins super-spike every
day; almost all go nowhere and a handful go 5-10x. Detecting the spike is easy
and is already solved here. Everything that matters is the *selection* step
afterwards, and that is what this repo is now organised around.

## The finding that reframes everything else in this file

**This project selects VOLATILITY, not DIRECTION.** Every "edge" reported below
was measured as `P(price reaches +X%)`, and that metric rewards coins that move
a lot — which also move a lot *down*. The proof is a symmetric barrier race:
from the entry, does +X% get touched before -X%, both the same distance so
volatility cancels?

| barrier (7d) | picks up-first | random up-first |
|---|---|---|
| ±10% | 49.0% | 47.7% |
| ±20% | 54.8% | 54.0% |
| ±30% | 69.8% | 69.7% |
| ±50% | **83.8%** | **83.6%** |

Identical to random at every distance. The score really does find more +50%
moves than random (4.3% vs 1.4% in 3 days) — and more -20% drawdowns too
(11.2% vs 4.9%). Both numbers are true and they are the same fact.

This explains every result in this repo: why pump rate beat random, why dump
rate also beat random, why the ratio never improved at any gate or window, and
why every directional feature — taker buy share, aggression, buy/sell imbalance
— failed across six independent data axes.

**Use `direction_test.py` on any new feature before believing it.** Ranking on
"P(reaches +X%)" will make a volatility signal look like a pump signal, which is
exactly what happened here for a long time.

### Score END-TO-END or the metric will lie to you

The single most expensive mistake in this project, made twice in different
directions:

    optimise "P(reaches +X%)"          -> selects VOLATILITY, reads as a pump signal
    optimise "direction GIVEN it moved" -> selects LOW volatility, stops moving

The second one produced a rule at 88% direction that was NET WORSE than doing
nothing, because "price flat despite repeated spikes" is a low-volatility filter
and low volatility persists:

| | rule fires | baseline |
|---|---|---|
| resolves (+/-30% touched in 7d) | 10.4% | 13.3% |
| up-first GIVEN resolved | **84.1%** | 76.2% |
| **end-to-end P(+30% first)** | **8.7%** | **10.1%** |

+7.9pp of direction bought for -2.9pp of movement, and the movement loss wins.

The only metric that cannot be gamed this way is the product, counted over ALL
events including the ones that never move:

    score = P(+barrier touched before -barrier within N days)

`experiment_sweep.py` scores every hypothesis this way and prints both halves by
default.

### What the broad sweep found

246 single conditions, then 930 including all pairs. Baseline 9.57%.

| condition | n | end-to-end | edge | 1st half | 2nd half |
|---|---|---|---|---|---|
| `px_range_in_cluster` top10 | 1,761 | **16.92%** | +7.35pp | +5.75 | +8.93 |
| `rvol_1d` top10 | 2,468 | 16.86% | +7.29pp | +5.55 | +9.40 |
| `rvol_1d` top20 | 4,935 | 16.51% | +6.94pp | +5.16 | +9.09 |
| best PAIR (`spike_qv` top10 & `ret_day` top20) | 686 | 15.60% | +6.03pp | +5.62 | +8.13 |

**Every winner is a volatility measure**, and `price_flat_while_spiking` scores
best INVERTED (bottom quintile, +4.46pp) — the opposite of the rule above.

**No pair beats the best single.** That is now the sixth time combining features
has failed to improve on the strongest one alone; these features are largely
redundant proxies for the same activity, so combining adds constraint without
adding information.

Best achieved: **16.92% vs a 9.57% base = 1.77x**. For 90% precision at this
base rate the requirement is an **85x** likelihood ratio, so this is still ~48x
short.

### COUNTING beats averaging — the first combination method that works

Rank-averaging failed six times: blended scores were always worse than the best
single feature in them. Counting how many validated conditions FIRE does the
opposite. Averaging lets a strong condition be diluted by weak ones; a count
only ever adds evidence.

15 conditions (each a top/bottom decile of a feature that survived both halves),
scored end-to-end:

| fires >= | n | +/-30%/7d | n | +/-20%/14d |
|---|---|---|---|---|
| base | 19,733 | 9.51% | 19,733 | 29.36% |
| 3 | 3,938 | 15.64% | 3,855 | 37.30% |
| 4 | 1,833 | 18.49% | 1,780 | 39.89% |
| 5 | 711 | 21.66% | 676 | 41.42% |
| **6** | **213** | **26.76%** | **201** | **48.26%** |
| exactly 0 | 8,060 | **5.87%** | | |

Monotone at every level and positive in BOTH halves at every level. Best single
condition was 16.92%; counting reaches 26.76% at the same setting — a **2.81x**
lift, and zero-conditions-firing gives 5.87%, so it separates both ways.

At +/-20%/14d it reaches **48.26%**. On 10x leverage a +/-20% price move is
+/-200% on capital, so that setting is the practically relevant one.

### The barrier x horizon grid — the setting decides the difficulty

Every result above was measured at one arbitrary point (+/-30% over 7 days).
That choice fixes the base rate, and the base rate governs the arithmetic. The
full 6x4 grid, best condition that survives BOTH halves at each point:

| barrier / horizon | base | best condition | precision | lift | LR still needed for 90% |
|---|---|---|---|---|---|
| **+/-10% / 14d** | 45.7% | `px_vs_spike_vwap` top10 | **51.7%** | 1.13x | **8.4x** |
| +/-10% / 7d | 36.4% | `ret_since_first_spike` top10 | 45.2% | 1.24x | 10.9x |
| +/-15% / 14d | 37.2% | `ret_prior_7d` top10 | 45.1% | 1.21x | 11.0x |
| +/-30% / 7d | 9.5% | `px_range_in_cluster` top10 | 17.0% | 1.78x | 44.0x |
| +/-40% / 3d | 2.2% | `rvol_1d` top10 | 5.9% | **2.70x** | 143.6x |

**Precision and lift move in opposite directions.** Small barrier + long horizon
gives high precision and almost no skill; large barrier + short horizon gives
real skill on an event too rare to reach 90%. The +/-30%/7d default used
throughout this repo was near the worst possible choice for the stated goal.

The easiest point on the entire grid still needs **8.4x more** likelihood ratio.
A gradient-boosted model over all 53 features at that point reaches **55.1% vs a
50.9% base (+4.2pp, AUC 0.533)** — and its precision FALLS as confidence rises
(top 20% 55.1%, top 5% 49.9%, top 1% 35.6%, below base). That inverted curve has
now appeared on every direction target tested; on movement targets the same
pipeline produces the correct rising curve. The pipeline works; direction is not
in the data.

### Scale of the search, so nobody repeats it

- 246 single conditions, 930 including all pairs
- 24 barrier x horizon settings
- gradient boosting on 3 feature sets x 2 targets
- 42 feature-directions through the symmetric barrier test
- 9 purpose-built sequence/cluster features
- 6 regime gates
- 4 non-price data axes (positioning, trade-level flow, news, on-chain)

**> 1,200 hypotheses.** Movement is predictable at ~1.8x lift. Direction is not,
at any setting, by any method tried.

### The one directional signal found

Running all 21 features x both directions through `direction_test.py` — the
symmetric race, where volatility cannot help — 8 of 42 beat random by >2pp, and
four survive a split-half check. Random control: 56.6% up-first.

| feature | take | up-first | vs random | 1st half | 2nd half |
|---|---|---|---|---|---|
| `oi_usd` | **low** | **62.8%** | **+6.1pp** | +4.5 | **+15.5** |
| `crowd_gap` | low | 61.6% | +4.9pp | +1.9 | +15.8 |
| `global_acct_ratio` | high | 61.0% | +4.4pp | +1.3 | +16.7 |
| `ret_day` | low | 61.2% | +4.6pp | **+6.8** | +2.1 |

Positive in BOTH halves — the first thing in this project to pass that test on
direction rather than movement. Three of the four are positioning, telling one
story: **small open interest, retail crowded long, top traders not.**

Two things stop this being a finished answer. The effect is far larger in the
second half (+15pp vs +4pp), so it is regime-sensitive, and `oi_usd` is one of
the two features that previously had |t| > 5 and then reversed sign on a bigger
sample — it earned suspicion.

Worth noting what rules out the obvious confound: raw liquidity (`base_qv`) has
essentially NO directional signal (-0.5pp low, -4.8pp high), so this is not
simply "small coins go up". It is open interest specifically.

Combining them makes it worse (+4.9 -> +13.0pp vs +4.5 -> +15.5pp for `oi_usd`
alone) — the fifth time blending rank-averaged scores has hurt.

### Established, restated honestly

- **Real:** the ranking finds coins about to move, ~2-4x better than random, and
  it survives independence correction, cohort controls and funding costs.
- **Not real:** any claim that it finds coins about to go UP.
- **Untouched by any feature tested:** direction.
- **Sample sizes:** 409M 1m bars, 530 symbols, 2 years; 81M positioning rows;
  1,405 trade-level windows; 85 news symbols; 286 on-chain windows.

---

## Setup

```bash
./scripts/setup.sh                     # venv + deps
./.venv/bin/python scripts/selftest.py # offline correctness check, no network
```

## The research loop

```bash
P=./.venv/bin/python

$P -m vss universe                          # pick the thin pairs
$P -m vss download --days 60                # bulk 1m klines (free archives)
$P -m vss coverage                          # audit gaps BEFORE trusting anything
$P -m vss detect --ma-ratio 25 --min-vol 50000
$P -m vss research --horizon 15             # edge vs unconditional baseline
$P -m vss backtest --all-sides --notional 200
$P -m vss sweep --folds 5                   # walk-forward, OOS only
```

Everything lands in `out/`: `events.parquet`, `edge_table.csv`, `trades.csv`,
`equity.csv`, `walkforward_folds.csv`.

## Testing a single pair

Every research command takes `--symbols`. It is authoritative — the pair does
**not** need to be in the saved universe, so you can test anything Binance lists:

```bash
P=./.venv/bin/python

$P -m vss download --market um --symbols WIFUSDT --days 60   # any pair, listed or not
$P -m vss detect   --market um --symbols WIFUSDT --ma-ratio 15
$P -m vss research --symbols WIFUSDT --horizon 15
$P -m vss backtest --symbols WIFUSDT --all-sides --slip-sweep
$P -m vss live     --market um --symbols WIFUSDT,DEEPUSDT    # watch just these
```

Comma-separate for a basket: `--symbols DEEPUSDT,NAORISUSDT,PUNDIXUSDT`.

Three things to know:

- **`--market` is remembered** in `out/config.json` between runs. If you ever run
  `universe --market spot`, later commands stay on spot until you pass
  `--market um` again. Every command prints which market it used; if a symbol has
  no data on that market you get an explicit warning and the download command to
  fix it, not a silent empty result.
- **`detect` overwrites `out/events.parquet`.** `research` and `backtest` read
  that file, so run them right after the `detect` they belong to.
- **One pair is a small sample.** DEEPUSDT over 45 days yields 26 events — enough
  to look spectacular (73% win on `contra`, tolerates ~58bps slippage) and far
  too few to believe. Single-pair runs are for *understanding* a pair's behaviour
  and sanity-checking the pipeline. Decide with the full universe, where the same
  pair turned out to be carrying 68% of the pooled P&L.

## The live loop

```bash
$P -m vss live                              # binance perps, websocket, intrabar
$P -m vss live --market spot --ma-ratio 30
$P -m vss live-ccxt --exchanges bybit,okx,gate,mexc,bitget
```

Alerts go to console + `out/live_alerts.jsonl`, and to Telegram if
`TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` are set, and to `--webhook URL` if given
(point it at platform/api to reuse the existing alerts UI).

---

## What the spike detector actually is

Two ratios on the volume of one 1m candle, both measured against a baseline built
**only from prior closed bars**:

```text
prev_ratio = v / v[1]                     # the Pine "5m leg"
ma_ratio   = v / mean(v[1 .. v[N]])       # the Pine "1m leg"
z          = (v - mean) / std
```

plus the filters that decide whether a ratio is *real*:

| filter | why it exists |
|---|---|
| `min_spike_quote_vol` | In a dead pair a $0.10 → $10 bar is a "100× spike" nobody can trade. This is the single most important filter and the current `strategy.py` has no equivalent. |
| `min_base_quote_vol` | Kills pairs whose baseline is so thin the ratio is meaningless. |
| `max_pre_move` | Do not chase a move that already happened before the spike bar. |
| `cooldown_bars` | One spike is one event, not forty. |
| `taker_buy_share` | Who lifted the offer — the directional read. |
| `trades_ratio` | One $400k print is a transfer; 900 prints is a campaign. |

`vol_col="quote"` means ratios use **dollar** volume, so a candle that doubles in
price does not fake a volume spike.

## Differences from `platform/api/app/api/routes/strategy.py`

This exists because the live scanner in the backend cannot be researched as-is.

| | `strategy.py` | here |
|---|---|---|
| candle read | `ohlcv[-1]` — the **in-progress** bar | closed bars offline; intrabar live, but the baseline is always closed bars |
| repaint | yes, ratio grows through the minute | no — offline events are reproducible |
| detection latency | 45s loop × chunks of 8 with 1s sleeps → minutes | websocket, same second as the print |
| dollar floor | none | `min_spike_quote_vol` |
| both legs | both computed on 1m despite `ratio_5m` naming | explicit, one timeframe, documented |
| forward returns | never measured | measured against an unconditional baseline |
| costs | n/a | taker fees + sqrt-impact slippage |

The Pine indicator's zone logic (spike candle high/low, cooldown validation,
direction on first break) is preserved: every live alert carries `zone_high`,
`zone_low`, `zone_mid`.

---

## How the results stay honest

This is the part that matters. It is easy to make a volume-spike backtest print
+$100/day and lose money live.

- **Entry is the next bar's open.** You learn the ratio when the candle closes;
  you buy the next tick. `--entry spike_close` exists only as an optimistic
  bound — it assumes a fill at the exact close, which needs intrabar detection.
  Never quote it as the expected result.
- **Baselines never see the current bar.** Every rolling window is `shift(1)`.
- **Intrabar ties go to the stop.** If a bar's range contains both the target and
  the stop, we do not know the path, so the stop wins.
- **Gaps fill at the open**, not at the stop level.
- **MFE/MAE are diagnostics, not P&L.** They are the best price the trade ever
  saw. No exit rule captures them. Only `backtest` numbers are P&L.
- **Slippage is modelled as square-root impact** against that bar's own dollar
  volume: `slip = k · √(notional / bar_quote_volume)`. On these pairs it is the
  dominant cost — a $200 exit into a $2k/min bar is ~190bps, ~20× the fee. The
  self-test pins this down explicitly.
- **Every conditional number is printed against an unconditional baseline** drawn
  from the same symbols over the same period, with a Welch t-stat. `|t| < 2`
  means you found nothing.
- **`sweep` reports out-of-sample only.** Params are chosen on the training folds
  and scored on the fold that follows. The in-sample grid is available behind
  `--in-sample` and is labelled as the search, not the edge.
- **Concentration is always reported.** `top_symbol_pnl_share` near 1.0 means one
  ticker is carrying the whole result — that is a story, not an edge.

### Read the output in this order

1. `coverage` — if `completeness < 0.9`, gaps are inflating your ratios.
2. `research` edge table — is `lift` positive with `|t| > 2` at any horizon?
   If not, stop. Nothing downstream will save it.
3. `research` quintile tables — *which* spikes work. Usually the answer is in
   `base_ma` (baseline liquidity) and `ma_ratio`, and the direction is in
   `taker_buy_share`.
4. `backtest --all-sides` — does the lift survive fees and impact?
5. `sweep` — does it survive out of sample?

A signal can pass 2 and 3 and still die at 4. That is the normal outcome and it
is the reason step 4 exists.

---

## What the data actually said (first run)

Sample: 60 thinnest USDT-M perps, 2026-06-19 → 2026-08-02, 3.89M 1m bars, bar
completeness 1.000. 925 spike events at `ma_ratio≥10, prev_ratio≥8, ≥$50k/candle`
(≈21/day). One window, one universe subset — reproduce before relying on it.

**1. Spikes mean-revert. They do not continue.** Forward return from the next
bar's open, against the unconditional baseline:

| horizon | mean ret | p_up | lift | t |
|---|---|---|---|---|
| 15m | −0.106% | 45.0% | −0.103% | −1.89 |
| 60m | −0.237% | 41.1% | −0.226% | −2.96 |
| 240m | −0.423% | 39.1% | −0.381% | −3.61 |

It gets monotonically worse with horizon and it is significant past 30m. Buying
the spike — the original "ride the wave" thesis — is the **worst** of the four
sides tested.

**2. The real structure is directional, and it is contrarian.** The spike bar's
taker-buy share predicts the *opposite* of what it looks like:

| taker-buy share quintile | fwd 15m | p_up |
|---|---|---|
| 0.001–0.279 (sellers hit bids) | **+0.106%** | 55.1% |
| 0.279–0.373 | **+0.200%** | **67.0%** |
| 0.373–0.565 | −0.032% | 44.9% |
| 0.565–0.673 | −0.390% | 28.1% |
| 0.673–0.990 (buyers lift offers) | −0.412% | 29.7% |

Cleanly monotone, 67% → 28%. A buy-driven spike is distribution; a sell-driven
spike is capitulation. That is what the `contra` side trades.

**3. Spike *size* does not help.** Forward return is flat-to-negative across
`ma_ratio` quintiles — a 1000× spike is no better than a 15× one. Same for the
spike's dollar volume. Do not tune thresholds upward hoping for better trades;
they only make the sample smaller.

**4. And then execution eats it.** `backtest --all-sides --slip-sweep`:

| slip_k | round trip | long | short | rule | **contra** |
|---|---|---|---|---|---|
| 0 (fees only) | 6.6 bps | −13.45 | −1.37 | −19.23 | **+4.41** |
| 0.002 | 16 bps | −17.48 | −5.47 | −23.26 | **+0.31** |
| 0.005 | 33 bps | −24.40 | −12.52 | −30.21 | −6.71 |
| 0.05 (default) | 211 bps | −98.03 | −87.70 | −104.18 | −81.55 |

$/day at $200 notional. Only `contra` is ever positive, and only below ~16bps
round-trip. Walk-forward confirms it is marginal even at zero slippage: 2 of 3
OOS folds positive, pooled **+$1.33/day at 53.4% win — with one symbol carrying
68% of the P&L.**

**Verdict.** The signal is statistically real (67% vs 28% is not noise) but it is
worth ~20–30bps, and these books cost more than that to cross. The binding
constraint is execution, not detection.

One caveat that cuts the other way, stated because it matters: the sqrt-impact
model is calibrated against each bar's *realised* volume, and on CEX perps
market makers quote continuously whether or not anyone traded that minute. So a
$200 order into a "$1k/min" bar is probably cheaper than the model charges. The
number to argue about is the **16bps breakeven** — measure your actual fills
against it. That is the whole question, and it is why `--slip-sweep` exists
rather than a single headline P&L.

## Which conditions actually precede a pump

```bash
python analyze_pump.py --symbol BLESSUSDT --start 2025-09-23 --end 2025-10-20
python study_pump_conditions.py --pump 0.30 --horizon 1440
python study_pump_conditions.py --exclude BLESSUSDT      # does it survive?
```

`analyze_pump.py` is a single-symbol case study with charts. `study_pump_conditions.py`
is the cross-sectional test: 5,971 spikes over 63 symbols, labelled by whether
price made **+30% within 24h** of the next bar's open. Base rate **2.2%**.

### The headline: the ratio is inverted

| `ma_ratio` quintile | pump rate | z |
|---|---|---|
| 8–13× | **4.9%** | +4.3 |
| 13–23× | 2.8% | +1.2 |
| 23–41× | 2.1% | −0.3 |
| 41–81× | 0.8% | −5.8 |
| **81–4900×** | **0.6%** | **−7.4** |

**The huge ratios are the worst signal there is** — a 100×+ spike pumps at a
*quarter* of the base rate. This is the opposite of what the ratio-hunting
premise assumes, and it is monotone across all five buckets.

The reason is mechanical: `ma_ratio` is a *ratio*, so it is maximised by a tiny
denominator. A 4900× print means the pair normally trades nothing, not that a
whale arrived. What actually predicts a pump is **absolute** activity:

| condition | best bucket | pump rate | vs base | z |
|---|---|---|---|---|
| `rvol_60` — prior-hour volatility | top 20% | **7.5%** | 3.4× | +7.0 |
| `base_qv` — normal liquidity of the pair | top 20% | **7.0%** | 3.2× | +6.4 |
| `spike_qv` — dollars in the spike bar | top 20% | **5.7%** | 2.6× | +5.2 |
| `ret_prior_24h` — already trending up | top 20% | 5.1% | 2.3× | +4.5 |
| `drawdown_24h` — pulled back from the 24h high | deepest 20% | 4.4% | 2.0× | +3.7 |
| `spikes_prior_24h` — spike clustering | 6–15 prior | 3.4% | 1.5× | +2.0 |

Two features are U-shaped, not monotone: `ret_bar` (a hard *down* spike bar,
3.6%, and a hard *up* bar, 4.1%, both beat the flat middle at 1.0%) and
`taker_buy_share` (extreme buy-side aggression ≥72% is *worse* than the middle).
A spike with no price reaction is the one to ignore.

### Stacking them

| filter | n | pump rate | vs base |
|---|---|---|---|
| base rate | 5,971 | 2.2% | — |
| `rvol` top 20% | 1,195 | 7.5% | 3.4× |
| + `base_qv` top 20% | 634 | 11.0% | 5.0× |
| + `ma_ratio` **bottom half** | 576 | 10.9% | 4.9× |
| + `spike_qv` top 20% | 363 | **13.2%** | **6.0×** |
| `ma_ratio` top 20% alone | 1,195 | 0.6% | 0.3× |

### Read this caveat before using any of it

BLESSUSDT is 22% of all events on its own — it has 312 days of history against
45 for the rest — and 61% of that final stacked bucket. So the study prints a
concentration warning and you must re-run with `--exclude BLESSUSDT`. Doing so:
base rate falls to 0.86%, the stacked filter still returns **6.4% across 32
distinct symbols — a 7.4× lift**, and every feature above keeps its rank and
sign. The finding survives; the exact percentages do not.

Also note what a 13% pump rate means: **87% of the time it does not pump.** This
is a filter for where to look, not a trade. Pair it with the cost work above —
`backtest --slip-sweep` — before assuming any of it is monetisable.

## Multi-timeframe thresholds (1m x 5m)

```bash
python optimize_thresholds.py --symbol SKYAIUSDT --pump 0.30
python optimize_thresholds.py --symbol SKYAIUSDT --ratio-type prev   # TradingView's volume/volume[1]
python optimize_thresholds.py --all --min-events 20
```

A spike fires only when **both** timeframes are stretched at once, and the whole
(1m, 5m) grid is swept. `--ratio-type` matters: `ma` is volume vs the mean of N
prior bars, `prev` is TradingView's `volume/volume[1]`. They are not
interchangeable — `prev` reaches far higher numbers because one quiet bar in the
denominator is enough, so a "x150" quoted from a Pine script is almost always
`prev`.

The 5m leg is the **running** sum inside the current 5m bucket vs previous
*completed* buckets. Taking the finished 5m candle instead would use volume from
minutes that have not happened yet — which is exactly what `request.security`
does, and why it repaints.

### Result across 304 symbols x 180 days

| 1m ≥ | 5m ≥ | symbols | events | lift |
|---|---|---|---|---|
| 5× | 10× | 304 | 66,102 | **1.77×** |
| 5× | 20× | 298 | 19,275 | 1.60× |
| 10× | 20× | 291 | 16,621 | 1.55× |
| 20× | 5× | 304 | 126,894 | 0.78× |
| 50× | 5× | 302 | 51,567 | 0.74× |
| 100× | 5× | 283 | 17,153 | **0.71×** |

**The 5m leg carries the signal and the 1m leg should be LOW.** Every
high-1m-threshold row is below 1.0× — worse than picking a bar at random. The
useful setting is a *loose* 1m filter with a *moderate* 5m one, which is close to
the opposite of the usual instinct to crank both up.

Cells only a handful of symbols can even reach are hidden by default (they
describe those symbols, not the threshold).

## Full-universe backtest — and the 90% accuracy question

```bash
python backtest_all.py --sweep                    # 49 TP/SL configs, all symbols
python backtest_all.py --tp 0.05 --sl 0.30
```

304 symbols, 180 days, **37,649 trades**, rule = 1m(vol/SMA10) ≥ 50× AND
5m(vol/prev) ≥ 150× on base volume, entry at the next bar's open, stop wins any
same-bar tie.

**90% accuracy is reachable.** It just has to be bought with payoff shape:

| TP | SL | win rate | expectancy/trade | verdict |
|---|---|---|---|---|
| 0.2% | 90% | **96.7%** | −0.097% | loses |
| 0.3% | 90% | **95.0%** | −0.097% | loses |
| 0.5% | 90% | **91.9%** | −0.084% | loses |
| 2% | 90% | 67.5% | −0.017% | loses |

Those are with slippage set to **zero** — fees only. Turn realistic impact back
on (~166bps average on these books) and the tiny targets collapse to a 1–23% win
rate, because the slippage is larger than the target itself.

The decisive number: at zero slippage, expectancy is −0.097%/trade against
10bps of round-trip fees, so **gross expectancy is +0.003%/trade — 0.3bps.**
The rule has essentially *zero* edge before costs. It is not a good signal
ruined by fees; there is nothing there to ruin.

Across the whole 49-config sweep, **no configuration had positive expectancy.**

Why 90% win rate and negative expectancy coexist: a 0.2% target with a 90% stop
wins 96.7% of the time and gives it all back on the 3.3%. Win rate is a choice
about payoff shape, not evidence of an edge. The number that decides whether
something makes money is expectancy, which is why this script always prints them
side by side.

## Picking the winner from a day's cohort

```bash
python rank_daily.py --pump 2 --horizon-days 30 --top-k 3
python rank_daily.py --pump 5 --horizon-days 30
```

This is the core question. Every day ~115 coins clear the spike filter; the
script ranks that day's cohort and measures how often a winner lands in your
top-k, against the base rate of picking at random *from the same day's list*.

Ranking **within the day** is the point. Scoring against a fixed global
threshold mixes in the market — a day when everything rips flatters any signal.
Same-day comparison cancels the tape, the BTC move and the session, leaving
cross-sectional selection skill.

### What survives out of sample (2x in 30d, top-3 of each day)

| rank by | 1st half | 2nd half | verdict |
|---|---|---|---|
| lowest `rvol_1d`→highest | 1.70× | **3.24×** | holds |
| lowest `ret_prior_7d` (worst week) | 2.10× | **3.13×** | holds |
| lowest `range_pos_30d` (near 30d low) | 1.47× | **2.55×** | holds |
| lowest `drawdown_30d` (far below high) | 1.98× | **2.32×** | holds |
| lowest `ret_day` (weakest today) | 2.21× | 1.97× | holds |
| **highest `ma_ratio` (biggest spike)** | 1.25× | **1.16×** | **fails** |

Every survivor says the same thing: **buy the crushed ones.** Per-pick 2x rate
is 15.2% vs a 6.6% cohort base, across 114 distinct symbols.

### The honest caveat

Simulating the picks with real price paths (TP 2x, SL −40%, 30d, 20bps):

| | top-3 by score | whole cohort | edge |
|---|---|---|---|
| 1st half | +11.52% | +11.71% | **−0.19pp** |
| 2nd half | +2.59% | −8.09% | **+10.68pp** |

In the first half everything rose and the score added **nothing** — that return
was beta, not selection. The edge appears only in the second, falling half. That
is one observation per regime. Promising, not established.

Target size decides whether this is learnable at all:

| target | winner rows | **distinct coins** | 1st half | 2nd half |
|---|---|---|---|---|
| 2x | 1,190 | **105** | 2.10× | 3.13× |
| 3x | 361 | 41 | 3.22× | 3.23× |
| 5x | 106 | 14 | 4.00× | 1.31× |
| 10x | 12 | **5** | 3.54× | **0.00×** |

Five coins did 10x in six months: STO (32.4×), SIREN (12.6×), SKYAI (12.5×),
POWER (12.3×), AIOT (11.0×). You cannot fit a selector to five examples, which
is exactly why the 10x column dies out of sample. **2x is where the evidence
lives; 10x needs a bigger universe and more history, not cleverer features.**

## News and attention

```bash
python monitor_news.py --test                  # fetch once, show what matched
python monitor_news.py                         # live, records to data/news/
python monitor_news.py --backfill SKYAIUSDT,BLESSUSDT --days 200
```

Price and volume are coincident — the move is already happening. News is the
*reason* a token spikes, and an airdrop, mainnet date or partnership is
announced before the buying finishes.

| source | key | history | use |
|---|---|---|---|
| Cointelegraph, Decrypt, The Block, CryptoSlate, CoinDesk (RSS) | none | **~50 items, no backfill** | live attention |
| GDELT 2.0 doc API | none | **years** | historical feature |
| CoinGecko `/coins/list`, `/search/trending` | none | live | ticker→name map |
| CryptoPanic | blocked without a key | — | — |

Like open interest, RSS **cannot be backfilled** — record it or lose it. GDELT is
the only free way to put news into a study of past spikes; it is rate-limited to
one request per ~5s, so backfill is slow but unattended. It works: querying
"Bless Network" over Sept–Oct 2025 returns the 2025-09-24 article on the price
surging after its airdrop.

### Ticker matching is case-sensitive, deliberately

Headlines write tickers in caps and ordinary English in lower case. An earlier
version uppercased the text first, which turned "the" into ticker THE and "meme"
into MEME and made **115 of 124 headlines match something**. Requiring literal
caps — for project names too, since they are proper nouns — cuts that to 31/124,
with the residue being real capitalised collisions like the GENIUS Act.

## Positioning and flow — the axes price cannot see

> **Correction.** An earlier version of this file said open interest older than
> 30 days "cannot be bought at any price" and that the live recorder was urgent.
> That was wrong. The **30-day cap is on the REST endpoint only** — the daily
> archive carries the full history at 5-minute resolution, free:
> `futures/um/daily/metrics/{SYM}/{SYM}-metrics-{DATE}.zip`. Same for
> trade-level flow via `aggTrades`. Both are testable on history today.

```bash
python download_metrics.py --days 180     # OI + positioning, all symbols
python oi_study.py --pump 2               # does positioning rank the winners?
python whale_study.py --pump 2            # whale vs swarm, case-control
```

### Positioning: confirmed at 2x, and two features I over-trusted

Re-run on **525 symbols x 698 days** (81.3M positioning rows), against the
original 304-symbol / 181-day result. What held and what did not:

| feature | old t (2x) | new t (2x) | verdict |
|---|---|---|---|
| `global_acct_ratio` (retail long) | +5.59 | **+10.15** | **held, stronger** |
| `crowd_gap` (top traders − retail) | −7.72 | **−4.44** | **held** |
| `top_pos_ratio` | −5.36 | **+4.18** | **flipped sign** |
| `oi_usd` | +6.80 | **−5.22** | **flipped sign** |

I originally called all four "one coherent story". Two of them were
small-sample artefacts and reversed outright on 5x the data. The story that
survives is narrower: **retail crowded long, top traders not.**

As a same-day ranked selector at 2x: `global_acct_ratio` highest gives
**27.4% vs 16.6% random = 1.65x**, `crowd_gap` lowest **26.4% vs 16.6% = 1.59x**.
Real, but well below the 2.78x the small sample suggested.

**And it inverts at 5x.** On the same data with a 5x target, `global_acct_ratio`
**lowest** becomes the best cell (4.3% vs 1.6% = 2.66x) — the exact opposite
direction. Positioning finds squeezes, which pop and stop; it does not find the
sustained re-ratings that make 5x. For 5x the price score is better
(3.13x / 3.92x split-half vs 2.66x).

### Whale or swarm? Swarm — and this one got STRONGER with more data

Case-control on trade-level `aggTrades`, 60-minute window ending at the spike.
Re-run at 4x the sample (405 cases at 5x vs 1,000 controls drawn from the same
days):

| feature | t @ 360 events | **t @ 1,405 events** | winners | losers |
|---|---|---|---|---|
| `wh_gini` (flow concentration) | −2.86 | **−8.81** | 0.706 | 0.749 |
| `wh_big_share` (volume in outsized prints) | −2.18 | **−8.27** | 11.0% | 17.9% |
| `wh_top10pct_share` | −1.88 | **−6.58** | 58.6% | 62.8% |
| `wh_big_count` | −1.66 | **−3.59** | 3.0 | 4.5 |
| `wh_trades_per_min` | +1.74 | **+2.47** | 11.8 | 9.3 |

**Broad participation beats whale concentration**, and every concentration
measure agrees. A spike carried by a few large prints is a *negative* sign; the
ones that run have flow spread across many smaller trades.

This is the one signal that strengthened under more data — t went from −2.9 to
−8.8. Compare the positioning features, two of which had |t| > 5 and then
reversed sign. Getting stronger on a bigger, different sample is what a real
effect does; that asymmetry is the main reason to trust this one and not those.

Aggressive-buy share was ~0.49 in both groups. Direction of aggression has now
failed to predict anything in every single test in this repo.

## Portfolio simulation — the independence fix

```bash
python portfolio_sim.py --pump 2 --tp 2 --sl 0.40 --compare
```

Every lift number elsewhere in this file counts each spike-day as an independent
event. They are not. A coin that spikes for twenty days before running is
counted twenty times, and those 30-day forward windows overlap almost entirely.
`portfolio_sim.py` removes the duplication the way a real book would: **one
position per symbol at a time**, capped concurrency, entry at the next bar's
open, taker fees plus real funding. The control is the same machine picking at
random from the same daily cohorts under the same constraints, over 12 seeds.

| config | metric | score | random mean (sd) | random range | percentile |
|---|---|---|---|---|---|
| **TP2x / SL−40%** (n=803) | EV | **+2.97%** | −1.09% (0.82) | −2.47 .. **+0.09** | **100%** |
| | hit 2x | **13.33%** | 5.72% | 5.06 .. 6.94 | **100%** |
| TP5x / SL−60% (n=700) | EV | +0.75% | −0.29% (1.56) | −2.73 .. +2.07 | 58% |
| | hit 5x | 1.00% | 0.54% | 0.14 .. 1.01 | 92% |

**At a 2x target the edge survives the fix decisively** — it beats all 12 random
seeds on both measures, and its EV is ~5 standard deviations above the random
mean, above even the best seed by a wide margin. Hit rate 13.33% vs 5.72% is a
2.33x lift on genuinely independent trades.

**At a 5x target the EV edge does not survive** (58th percentile, inside the
noise) even though hit rate does (92nd). The reason is mechanical: with a 5x
target only ~1% of trades ever reach it, so expectancy is dominated by the stops
and timeouts rather than by selection. The signal is real; a 5x exit is the
wrong way to harvest it.

So the honest conclusion is narrower than the headline lifts suggest and firmer
than a first 3-seed read implied: **this selects for 2x moves, on independent
trades, reproducibly. It does not select 5x-or-bust exits.**

## News — tested, and mostly a cautionary tale

```bash
python monitor_news.py --backfill "$(cat data/newssyms.txt)" --days 400
```

GDELT backfill on 67 coins that reached 5x plus 90 controls: 33,660 daily
attention rows, 85 symbols.

### The query-name trap

GDELT is asked for a *project name*, and CoinGecko supplies names like `FIGHT`,
`Movement` (MOVE), `Optimism` (OP), `Usual`, `Portal`, `Towns`, `Bounce`. Those
are ordinary English words, so what came back was how often the world's news
says "fight" or "movement" — nothing to do with the token. And those symbols had
the *highest* apparent coverage.

That produced a confound: generic-name coins get fake attention scores, and they
are also the larger, older coins that rarely 5x. The uncorrected result said
**winners have LESS news, t = −7.28**. Filtering to the 75 symbols with a
distinctive name **flipped the sign to t = +3.15**. Contamination did not weaken
the answer, it inverted it.

| feature (2x, distinctive names only) | winners | losers | t |
|---|---|---|---|
| `base30` baseline attention | 0.00639 | 0.00278 | **+5.05** |
| `w7` 7-day attention | 0.00618 | 0.00272 | **+4.91** |
| `surge` 7d vs 30d | 1.165 | 1.001 | **+2.99** |

### But it does not rank

| target | price | news surge | news w7 | price+surge |
|---|---|---|---|---|
| 2x | **1.44x** | 1.18x | 1.20x | 1.25x |
| 5x | **1.72x** | 1.22x | **0.70x** | 1.07x |

News discriminates winners from losers when pooled, and ranks them barely better
than chance within a day. Price beats it at both targets, and blending the two
makes price *worse*.

### The pattern across every non-price axis

Three independent data sources now tell the same story:

| axis | pooled discrimination | ranks within a day? | blended with price |
|---|---|---|---|
| positioning | t = +10.15 | 1.65x at 2x, inverts at 5x | 0.76x — worse |
| swarm / whale | t = −8.81 | 1.75x at 2x, 0.92x at 5x | 0.87x / 0.00x — worse |
| news | t = +5.05 | 1.18-1.22x | 1.25x / 1.07x — worse |

**A strong pooled t-stat does not imply ranking usefulness**, and rank-averaging
two scores has now failed four times out of four. The likely reason is that each
of these separates *coin types* — liquid vs thin, covered vs obscure — which is
information that largely cancels once you compare coins that spiked on the same
day. The price score is the only one that survives that cancellation.

## Recording live (still useful, no longer urgent)

```bash
python record_derivatives.py                    # start today, leave it running
python record_derivatives.py --backfill-funding # one-shot, funding only
```

The REST endpoint `/futures/data/openInterestHist` does cap at 30 days (verified:
29 days back works, 35 returns `-1130 invalid startTime`) — but as noted above,
the daily archive has the full history, so **this recorder is for resolution
finer than 5 minutes and for liquidations**, which are archived nowhere. OI and
positioning no longer need it.

This is the *leading* counterpart to volume: a volume spike is coincident (the
volume already printed), while open interest plus funding tells you who is
trapped before price moves — which is the mechanism behind most violent perp
pumps, since a squeeze is forced buying.

Rate limits are handled off Binance's own numbers, not a local guess:

| stream | source | cost |
|---|---|---|
| open interest | `/fapi/v1/openInterest` per symbol | weight 1 each, paced by `X-MBX-USED-WEIGHT-1M` |
| mark + funding | `/fapi/v1/premiumIndex` | weight 10 for **all 855 perps in one call** |
| positioning ratios | `/futures/data/*` | separate stricter IP bucket, hard-spaced |
| liquidations | `!forceOrder` websocket | free, but no REST fallback exists |
| top of book | `!bookTicker` websocket | free, all-market |

Measured on 4 symbols: **28 of 2400 weight/min (1.2%)**. 429/418 back off on
`Retry-After`.

## Listing monitor

```bash
python monitor_listings.py --test     # parse the live feeds once
python monitor_listings.py
```

Polls Upbit, Bithumb and Binance for listing announcements *and* diffs their
market lists, because the two fail differently — a title-format change blinds the
parser, while the diff is language-independent but fires slightly later. Alerts
are tagged with whether a Binance perp exists to trade it on. No API key needed
for any venue.

This is the only channel where a high hit rate is realistic, because it is not a
prediction at all: the exchange announces its intention before the buying
happens. The difficulty is latency, not accuracy.

## External data — what is free and what is not

Verified from this machine:

| source | status | use |
|---|---|---|
| Binance futures REST + WS | free, no key | everything above |
| Upbit announcements + `market/all` | free, no key | listing detection |
| Bithumb `market/all` | free, no key | listing detection |
| Binance CMS announcements | free, no key | spot + futures listings |
| Etherscan / BscScan V2 | **free key required** | exchange netflow, token transfers |
| DefiLlama `/emissions` | **HTTP 402 — Pro only** | unlock schedules |
| Coinglass | **paid key** | cross-exchange liquidations |
| Nansen / Arkham | **paid** | labelled smart-money wallets |

Two gaps worth knowing about. **Liquidations**: this host's Binance edge accepts
the `!forceOrder` subscription and then delivers nothing (`!bookTicker` on the
same connection works fine), so the recorder has a watchdog that says so rather
than logging a silent zero. Fixing it means either running the recorder from a
host that can reach fstream market data, or paying for Coinglass. **Unlocks**:
DefiLlama moved emissions behind Pro, so that one now costs money or a scraper.

## Layout

```
vss/
  config.py      dataclass config, endpoints, fee defaults per market
  universe.py    low-liquidity symbol selection
  klines.py      data.binance.vision bulk + REST tail + parquet store
  detect.py      features and spike events (offline + live parity helper)
  label.py       forward returns, MFE/MAE, unconditional baseline
  research.py    edge tables, quintile/hour/symbol breakdowns
  backtest.py    bar-by-bar sim, costs, portfolio stats
  sweep.py       grid + expanding-window walk-forward
  pipeline.py    LRU frame store (bounded memory over 39M bars)
  live.py        binance websocket scanner
  live_ccxt.py   multi-exchange volume-delta scanner
  alerts.py      console / jsonl / webhook / telegram sinks
  news.py        RSS + GDELT, case-sensitive ticker matching
  recorder.py    OI / funding / positioning / liquidations
scripts/
  setup.sh       venv + deps
  selftest.py    offline correctness suite (no network)

top-level scripts (plain `python x.py`, no `python -m`):
  vss.py                    universe/download/detect/research/backtest/sweep/live
  rank_daily.py             WHICH spiked coin runs  <- the core question
  analyze_pump.py           single-symbol case study + charts
  study_pump_conditions.py  cross-sectional condition study
  optimize_thresholds.py    1m x 5m threshold grid
  backtest_all.py           full-universe TP/SL sweep
  monitor_news.py           news monitor + GDELT backfill
  monitor_listings.py       Upbit/Bithumb/Binance listing monitor
  record_derivatives.py     start this today; OI expires in 30 days
```

### Multi-exchange detection

Bybit/OKX/Gate/MEXC/Bitget publish no free bulk 1m archive, so research is
Binance-only. Detection is not: `live-ccxt` samples `fetch_tickers()` — one
request per exchange covering *every* symbol — and differences the rolling 24h
quote volume to recover the flow in each interval. One request per venue per
cycle instead of one per symbol.

Caveat, stated plainly: because the 24h window is rolling, that delta also
subtracts the flow from the same interval 24h earlier, so it can go slightly
negative on a quiet pair. Next to a 30× spike that is a rounding error, but it
makes this channel a **detector, not a measurement** — confirm on the venue's own
candles before sizing.
