# Token news engine — design

Why this and not another feature: every input the models use describes the
**shape** of a spike — its bar, its volume, its momentum. None describes its
**cause**. A 50× volume minute can be a listing, an airdrop, a squeeze, one
large order, an index rebalance or wash trading, and those have completely
different follow-through. That missing layer is the most plausible explanation
for precision stalling at ~47% and for the score having no gradient at the top.

So the goal is not a news feed to read. It is a **causal layer**, structured
enough to become a feature and honest enough to trust on a screen.

## What "reliable" has to mean here

Crypto news is mostly recycled press releases, paid placement and, increasingly,
generated filler. The threat-briefing backfill in this project hit every failure
mode worth naming, and the rules below come from those specific burns:

1. **Publication date ≠ event date.** A rekt.news post-mortem published Sept 14
   described an Aug 30 exploit; a DeFiHackLabs PR dated Sept 17 carried a Sept 15
   on-chain event. Three independent researchers each dated the same drain to a
   different day. Every record therefore stores `event_ts` and `published_ts`
   separately, and `event_ts` is never inferred from the article's date.
2. **Figures get revised.** A loss reported at ~$2.8M became ~$9.3M two days
   later. A record is a claim at a point in time, not a fact; revisions append.
3. **Aggregators lie by omission.** One aggregator had no data at all for the
   period and was silently returning empty; two others returned 403/429. A feed
   that returns nothing must be logged as *unavailable*, never as *no news*.
4. **Single-source claims are not facts.** They are recorded and marked.

## Source tiers

**Tier 1 — primary, timestamped, authoritative.** An exchange announcing its own
listing is definitionally correct about it.

| source | status | content |
|---|---|---|
| Binance CMS announcements | verified reachable, 200 | New Listing (2,263), Latest Activities (3,138), Delisting (433), Maintenance, API |
| OKX `/api/v5/support/announcements` | verified reachable, 200 | listings, delistings, with `pTime` |
| Bybit / Aster / Hyperliquid announcements | to verify | same class |
| Our own venue listing tables | already in the lake | first-seen date per symbol per venue |
| Our own klines | already in the lake | ground truth for any price claim |

**Tier 2 — established outlets.** CoinDesk, The Block, Decrypt, Cointelegraph.
Reached by search, not by feed. Claims need a Tier 1 cross-check or a second
Tier 2 source before they are presented as settled.

**Tier 3 — aggregators, blogs, project Medium/X.** Recorded, always marked,
never the sole basis for a displayed claim. Useful mainly as a pointer to
something Tier 1 can confirm.

## Architecture

Two layers, because they have different latencies and different reliability.

**Layer A — the poller (continuous, structured, cheap).**
Runs beside the live app on the same minute loop. Polls Tier 1 feeds, parses
titles into structured events, resolves the ticker, writes to `token_news`.
This is what makes news available *at spike time*: when a spike fires we can
already answer "was there an announcement for this token in the last 24h".

**Layer B — the researcher (on demand, open web, expensive).**
For a specific token, a Claude agent searches, fetches, cross-checks and writes
the TLDR — the same pattern as the threat-briefing generator, with the same
sourcing rules. Triggered by clicking a row, or batched nightly for the day's
spiked tokens. Its output is cached so the same token is not re-researched.

Layer A is the feature. Layer B is the explanation.

## Token identity — the pitfall that will bite first

Tickers collide constantly; "AGT" is several different projects. Resolution
order, most reliable first:

1. the exchange's own listing record for that exact symbol (we hold this)
2. contract address from the exchange listing announcement, matched on-chain
3. CoinGecko `/search` (verified reachable) → coin id, then cross-check that its
   listed venues include the venue we saw the spike on
4. unresolved → the token is marked `identity: ambiguous` and Layer B is told to
   confirm which project it is before reporting anything

A record whose identity is ambiguous never contributes a feature value.

## Schema

```sql
create table token_news(
  coin text,            -- resolved project, not the raw ticker
  symbol text,          -- venue symbol the claim was matched to
  venue text,
  event_ts integer,     -- when it HAPPENED (null if not establishable)
  published_ts integer, -- when it was reported
  event_type text,      -- listing | delisting | airdrop | activity | unlock
                        -- | partnership | exploit | funding | listing_rumour | other
  headline text,
  url text,             -- fetched, not guessed
  source text,
  tier integer,         -- 1 | 2 | 3
  corroborations integer,
  verified text,        -- how it was checked: exchange_api | onchain | klines | none
  confidence text,      -- confirmed | unconfirmed | disputed
  identity text,        -- resolved | ambiguous
  revision_of integer   -- rowid this supersedes, for revised figures
);
```

## The verification we can do that nobody else can

We hold minute klines for every listed symbol. Any price claim in an article is
checkable against our own data: "AGT surged 40% on Aug 3" either shows up in the
bars or it does not. That turns a large class of Tier 2/3 claims from "trust the
outlet" into "verify locally", and it costs nothing. Claims that fail this check
mark the *source* as unreliable, which feeds back into its tier over time.

## What it plugs into

- **The page.** A news chip per row: event type, hours since, source tier.
  Clicking opens the Layer B TLDR.
- **The models.** Two new features: `news_type` (categorical) and
  `hours_since_news`. These are the first inputs that describe cause rather than
  shape.
- **The daily report.** Same TLDR, already-familiar format.

## How we find out whether it is worth building

The announcement feeds have history (2,263 listing posts, 3,138 activities), so
this is testable before any of it is wired in:

1. crawl Tier 1 history for the 489 tokens in the spike table
2. join to the 9,156 spikes on (coin, ±24h)
3. measure: what share of spikes have an explaining event at all, and does
   `news_type` separate outcomes — same walk-forward, same paired bootstrap as
   every other feature test in this project

If the answer is "8% of spikes have news and it doesn't separate", we have spent
a day and learned something real. If listings and airdrops behave differently
from unexplained spikes, it is the first causal feature the project has.

## Honest risks

- **Most spikes probably have no news.** That is a likely outcome, and it is
  itself informative — it would mean these are mostly microstructure events, not
  information events, which would explain a great deal.
- **Rate limits.** The Binance per-catalog endpoint reset the connection during
  probing. Backfill needs slow paginated crawling with backoff, and the schema
  differs between the composite and per-catalog endpoints.
- **Feed schema drift.** These are undocumented internal endpoints; they change.
  The poller must fail loudly, not silently return empty.
- **Look-ahead.** An announcement's `published_ts` must be strictly before the
  spike minute for it to be usable as a feature, and the same
  truncate-and-compare test used in `verify_at_spike.py` applies here.
