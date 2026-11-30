# CAI Dashboard and Pipeline Review

**Date:** 2026-09-23  
**Scope:** `/cai/dashboard/`, CAI audit/finding/validation flow, and the related live AI shadow evidence and post-market evaluation path.  
**Validation:** Static code review only; the local web server was not reachable from this workspace. No live provider, market-feed, or Celery behavior is claimed as verified.

## CAI's intended role

CAI is a research and review loop. It reads canonical signals, market evidence, and resolved outcomes; deterministic analyzers establish measurable facts; an AI provider may explain those facts or propose a hypothesis; a canonical backtest compares supported strategy parameters; a human reviews any result. CAI must not place orders, change live risk controls, or mutate signal/execution policy by itself.

The dashboard is an operations view of those stored records. “Enabled” means a feature flag is on; it does not establish that the data feed is fresh, a provider is healthy, or an audit ran today.

## Fixes made

| Area | Problem | Change |
|---|---|---|
| Today's Audit | The page reused each index's latest audit, even when it belonged to an earlier date. | The section now queries audit rows for the current IST date only. |
| Finding ordering | “Recent Findings” was ordered by severity text before date, which was neither severity rank nor recency. | Recent findings are now ordered by creation time; triage uses an explicit severity rank. |
| Validation counters | The “require attention” total excluded active Paper Validation requests. The “Validated” card described a status as proof of improvement. | Active count includes Paper Validation; cards expose failed and paper-validation states, and approved status is described as human-marked with comparison evidence to inspect. |
| Live-shadow provenance | Cache freshness was derived from a numeric `ts`, although the feed stores a wall-clock string there and its authoritative ISO timestamp in `observed_at`. Synthetic option-chain data could also be labelled fresh. | Age now uses the shared quote timestamp parser. Only fresh Upstox/Angel One cache data is `FRESH_CACHE`; synthetic, stale, and unknown sources retain distinct provenance. |
| AI evidence | Provenance was stored beside evidence but omitted from the provider prompt. | The prompt now includes the provenance map and explicitly tells providers that synthetic/theoretical/stale core prices cannot support a live assessment. |
| Live-shadow guard | A valid but overconfident AI response could pass despite degraded core spot evidence; malformed primary output skipped the configured local fallback. | Degraded core evidence bypasses AI and deterministically returns `DATA_DEGRADED`. Invalid primary output now tries the optional local provider before rules. `tried_providers` lists only providers actually called. |
| Shadow status copy | “ADVISORY — LIVE” could imply an active feed, and the description called a sequential failover chain “parallel.” | The label now says “ENABLED,” timestamps include the IST date, and the description distinguishes flag state from feed/observation health. |
| Post-market grading | Unlinked intraday observations were graded from the whole-session open-to-close move, which includes price movement before and after the event and is not an event outcome. | Only a linked, resolved TradeSignal supplies outcome ground truth. Other observations remain `INSUFFICIENT_EVIDENCE` until CAI has a defined and persisted post-event evaluation horizon. |
| Backtest validation | `days` was treated as a changeable strategy knob, but resolver logic used the proposed value for both baseline and variant, making a days-only change a no-op and obscuring sample comparability. | `days` is now held as the common evaluation window; only `vix_cap` and `ce_only` vary. Mismatched data-quality tiers return `INCONCLUSIVE`. |
| CAI disabled state | The dashboard did not distinguish stored history from active CAI processing. | When `CAI_ENABLED` is false, the page states that stored records remain visible while scheduled audit/validation processing is disabled. |
| Manual audit request | Audits called multiple external providers synchronously inside the web request. | Manual audits now enqueue the existing Celery task, validate the requested index/date, and report queue failure instead of holding the page request open. The Celery task ID is stored on completed/created audit rows. |
| Manual validation request | Baseline/variant backtests ran synchronously in the web request; “Create validation request” also implied the comparison ran immediately. | Backtest execution now queues a task for the specific request. UI copy separates request creation from queued backtest execution and states that live strategy settings are not changed. |
| Audit retries | Re-running an audit could duplicate findings and action items; concurrent dispatch could forcibly reset a recently running audit. | Existing findings are reused by run/type and signal or missed-opportunity identity, and a run already active for under 15 minutes is left alone. |

## Remaining accuracy limits

- Existing persisted CAI grades are not rewritten by this code change. The corrected evaluator will apply when observations are next evaluated; historical unsupported market-wide grades need a separately reviewed backfill if they are used in reports.
- Market-wide live observations still lack a defined post-event horizon and independent realized target. They are therefore intentionally not scored as useful/false alerts. Define and persist that outcome contract before reporting their accuracy.
- A live runtime pass is still required to confirm the deployed Django code, Celery schedule/worker, Redis market cache, provider status, and current-day audit records.
- The audit-run table has no database uniqueness constraint for `(session_date, index)`. A rare simultaneous first dispatch could create duplicate run rows; existing finding reuse does not serialize that initial insert. A schema migration should add uniqueness after checking existing records.
- Re-running completed audits updates the same run and reuses matched findings. Because AI-generated titles/evidence can vary, unmatched findings from a prior pass are retained rather than automatically deleted; lifetime finding counts are not guaranteed to represent unique hypotheses.

## Changed source

- `cai/views.py`
- `cai/analytics.py`
- `cai/validation.py`
- `cai/tasks.py`
- `cai/templates/cai/dashboard.html`
- `cai/templates/cai/finding_detail.html`
- `marketdata/live_ai_shadow.py`

No database schema changes or historical row mutations were made.
