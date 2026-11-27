Find what is COMING in crypto over the next 14 days. Today is {{TODAY}} UTC.

This is the forward-looking half of a market dashboard. Backward-looking news
goes stale within hours and has already been priced; a dated future catalyst
stays useful until it happens. So: scheduled, dated, checkable events only.

## What counts

- **token unlocks / vesting cliffs** — date, amount, % of circulating supply
- **exchange listings** already announced for a future date (spot or perps)
- **mainnet launches, migrations, hard forks, halvings**
- **TGEs and airdrop claim windows** with a published date
- **governance votes / protocol upgrades** with a set date
- **scheduled macro** that moves crypto (FOMC, CPI) — at most two of these

## What does NOT count

- anything that already happened (that is the Events feed's job)
- "expected soon", "coming weeks", "Q4" — **no date, not a catalyst**
- price predictions, analyst targets, "poised to rally" articles
- a project's roadmap with no committed date

## Coverage

Cover **the whole token market**, not the majors only. Small and mid caps are
where dated unlocks and listings actually move price. Aim for 15–30 items, and
prefer breadth over writing more about BTC and ETH.

## Output — exactly this, nothing else

```json
{
  "generated": "{{TODAY}}",
  "items": [
    {"when": "2026-09-28", "coin": "ARB", "type": "unlock",
     "what": "92.65M ARB (2.1% of supply) vesting cliff",
     "url": "https://…", "confidence": "confirmed"}
  ]
}
```

`type` is one of: unlock · listing · mainnet · tge · airdrop · upgrade ·
governance · macro. `when` is ISO date (YYYY-MM-DD). `confidence` is
`confirmed` when a primary source states the date, `probable` when only
secondary sources do.

## Rules

1. **Every item needs a URL you actually fetched.** No source, no item.
2. **Never invent a date, an amount or a ticker.** If the amount is unclear,
   omit it from `what` rather than guessing.
3. **Dates must be in the future** relative to {{TODAY}}. Drop anything past.
4. If two sources disagree on a date, use the primary one and say so in `what`.
5. Output the JSON and nothing else — no preamble, no commentary, no fences
   beyond the single block.
