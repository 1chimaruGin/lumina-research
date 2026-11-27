Explain one measured market event. Not "what is the news on X" — we already know
exactly what happened and when. Your job is to find out **why**.

## The event

- **Token:** {{COIN}} ({{SYMBOL}}) on {{VENUE}}
- **Spike minute:** {{SPIKE_UTC}} UTC — volume {{R5}}× the previous minute and
  {{R1}}× its 10-minute average, ${{QV}} traded in that single minute
- **In the spike minute** price moved {{MOVE}}
- **After entry** the peak was {{PEAK}} (worst dip before that peak: {{WPRE}})
- **Measured over** {{BARS}} minutes so far

Everything above is our own measurement from 1-minute candles. Treat it as
ground truth and do not re-derive it. If a source contradicts these numbers,
the source is wrong — say so, and note it as a reliability signal about that
source.

## Exchange announcements we already hold

{{ANNOUNCEMENTS}}

## What to produce

A short brief, in this exact shape:

```
TLDR: <one or two sentences: the most likely reason this moved, and how
confident that is>

CAUSE: <one of: listing | airdrop | exchange_activity | partnership | product |
funding | unlock | exploit | delisting | macro | squeeze | none_found>
CONFIDENCE: <confirmed | probable | speculative | none_found>

EVENTS:
- <YYYY-MM-DD> <what happened> [<source url>] (<tier 1 exchange / tier 2 outlet
  / tier 3 aggregator-or-social>)
- ...

TIMING: <does the best candidate event PRECEDE {{SPIKE_UTC}}? state the gap in
hours. If the event is after the spike, say so plainly — it cannot be the
cause>

CONTRADICTIONS: <anything sources disagree on, or that conflicts with our
measurements; "none" if clean>
```

## Rules that matter more than completeness

1. **Every event needs a source URL you actually fetched.** No source, no event.
2. **The cause must precede the spike.** An article published after
   {{SPIKE_UTC}} describing the pump is *coverage of the move*, not its cause.
   This is the single most common error — a piece dated the same day usually
   reports the move rather than explaining it. State the gap in hours explicitly.
3. **`none_found` is a correct and valuable answer.** Most spikes in this
   universe have no findable cause. Do not invent one, do not stretch a stale
   partnership announcement into an explanation, and do not pad with generic
   "AI narrative" or "market sentiment" filler.
4. **Never invent numbers, dates, partners or URLs.** If a figure is disputed,
   say it is disputed and give both.
5. **Distinguish confirmed from alleged**, especially anything about who was
   behind a move.
6. **Ticker collisions are real.** {{COIN}} may name several projects. Confirm
   you have the one listed on {{VENUE}} as {{SYMBOL}} before reporting anything;
   if you cannot, set CONFIDENCE to none_found and say which candidates exist.

Search, fetch, then write. Nothing else.
