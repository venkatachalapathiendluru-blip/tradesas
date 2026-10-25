---
name: news-review
description: Read pending market news stories and score them for Indian index option buyers (sentiment, score -5..+5, impact 0-100, CE/PE note), then submit the verdicts. Use when asked to read/score/review the news queue, run /news-review, or clear pending Claude news reads.
---

# News review — Claude reads the news queue

The News page shows Claude's read of each story once it exists; until then it
falls back to the code-core keyword score. Your job: read the pending stories,
judge them like an experienced Indian index options trader, and submit.

Display only — these verdicts never place trades.

## Loop

1. `venv/bin/python manage.py news_review stats` — how many are waiting.
2. `venv/bin/python manage.py news_review pending --limit 40` — next batch, highest
   priority first (since the last close, market-relevant, high impact, newest).
   Each story has `id`, `title`, `source`, `published_ist`, `since_last_close`,
   `excerpt`, and the `code` score for reference only — form your own view.
3. Write the verdicts to a file in the scratchpad (not the repo) and submit:
   `venv/bin/python manage.py news_review submit <file>.json --model "<your model id>"`.
   A batch is all-or-nothing: if it is rejected, fix the named row and resubmit.
4. Repeat until `pending` is empty or the user's limit is reached. Report how many
   were read, how many skipped, and the notable bearish/bullish drivers.

## Output format

`market_relevant` defaults to true for any scored story; use `skip` for non-market stories.

```json
{"verdicts": [
  {"id": 9703, "sentiment": "BEARISH", "score": -3.0, "impact": 75,
   "confidence": "HIGH", "horizon": "NEXT_OPEN", "indices": ["NIFTY", "SENSEX"],
   "sectors": ["Aviation", "Oil & Gas"], "market_relevant": true,
   "option_note": "PE-supportive at the open; CE holders exit below S1",
   "reason": "Missile strike on Riyadh airport escalates Gulf conflict — crude up, risk-off"},
  {"id": 9704, "skip": true, "reason": "Local crime story, no market link"}
]}
```

Fields: `sentiment` BULLISH | BEARISH | NEUTRAL · `score` −5…+5 (sign must match the
sentiment; NEUTRAL within ±0.5) · `impact` 0…100 · `confidence` HIGH | MEDIUM | LOW ·
`horizon` INTRADAY | NEXT_OPEN | DAYS | WEEKS · `indices` from NIFTY, BANKNIFTY, SENSEX ·
`option_note` ≤ 200 chars · `reason` ≤ 300 chars. Use `"skip": true` for stories with no
market link (politics without a policy angle, crime, sport, celebrity, lifestyle).

## Rubric — direction for Indian indices (NIFTY / BANKNIFTY / SENSEX)

**Judge every story for the first Indian open after it was published** — not for
today. A Thursday-night missile strike is a NEXT_OPEN driver for Friday's open even
if you read it on Sunday. Only call a story "already in the price" when it is a recap
of a session that had closed before the story came out. (The open-outlook track record
replays past sessions with these reads; a today's-view score would make history wrong.)

Judge the effect on **Indian index prices at the next session**, not on the
company or country in the headline.

- **Bearish:** war / missile / terror escalation in the Gulf, Middle East or a
  shipping lane; crude oil up sharply (India imports ~85 %); rupee weakening; FII
  selling; RBI/Fed hawkish (hike, higher-for-longer, liquidity tightening); US/Asia
  sell-off; weak GDP/IIP/PMI; high CPI/WPI; big index-heavyweight misses or
  downgrades (Reliance, HDFC Bank, ICICI, Infosys, TCS); sanctions / tariffs on India.
- **Bullish:** ceasefire / de-escalation; crude falling; rupee strengthening; FII
  buying; rate cuts or dovish guidance; strong US/Asia; good macro data; heavyweight
  beats / upgrades; reforms, tax cuts, big inflows.
- **Score relief as big as the threat it removes.** A threat lifted (tariff waived,
  sanctions paused, ceasefire, crude falling back) moves the open as much as the threat
  would have — "100% US tariffs on India waived" is +3 / impact ~70, not +2 / 50. On 18 Oct
  2026 bullish relief stories sat at impact 40–50 while matching bearish ones got 60–85,
  so the high-impact list showed 13 bearish vs 1 bullish. Score the same event once at full
  impact; duplicate coverage of it gets a lower impact so it is not counted three times.
- **Neutral means no direction at all** (score within ±0.5). If a story leans either
  way — even slightly — call it BULLISH or BEARISH and let a LOW impact say how little
  it matters. Session recaps keep their direction (a +1.3% rally recap is BULLISH)
  with impact ≤ 15 because it is already in the price.
- **Neutral examples:** single small-cap news, IPO listings, opinion pieces without new facts,
  "stocks to buy" lists, results previews, recaps of a session that already closed
  (already in the price — impact ≤ 20).
- A story's own sentiment can differ from its index effect: "US diesel prices surge"
  is bearish for India (oil), "Oil companies' profits jump" is not bullish for NIFTY.

## Score and impact scale

| score | meaning |
|---|---|
| 0–±0.5 | no direction (NEUTRAL) |
| ±1 | slight lean — BULLISH/BEARISH with low impact |
| ±1.5–2.5 | sector-level or mild index drift |
| ±3–4 | likely to move the index open / first hour |
| ±4.5–5 | gap-maker: war escalation, surprise RBI/Fed move, crash abroad |

| impact | meaning |
|---|---|
| 0–20 | noise, recap, opinion |
| 30–50 | sector mover, minor macro print |
| 60–80 | moves NIFTY/BANKNIFTY at the open or intraday |
| 85–100 | gap-maker, volatility event |

Confidence: HIGH when the effect is well established (crude ↔ India, rate decision);
LOW when it depends on details not in the story.

## option_note — what a buyer should do with it

One line an option buyer can act on: which side it supports (CE/PE), when it
matters (at the open, intraday, over days), and the risk (IV jump, gap). Never a
strike recommendation. Examples: "PE-supportive at the open; avoid fresh CE until
crude cools", "Banks-led — BANKNIFTY more sensitive than NIFTY", "Already priced
in — no new edge".
