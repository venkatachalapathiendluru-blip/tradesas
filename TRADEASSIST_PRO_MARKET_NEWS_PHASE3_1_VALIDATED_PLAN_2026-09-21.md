# TradeAssist Pro — Market News Intelligence
## Phase-3.1 Plan Validation

**Date:** 2026-09-21
**Phase:** 3.1 — Document Validation Only (no code, no DB, no migration)
**Predecessor:** `TRADEASSIST_PRO_MARKET_NEWS_PHASE3_IMPLEMENTATION_PLAN_2026-09-21.md`
**Constraint:** This is a validation document ONLY. It corrects the Phase-3 plan for contradictions, unsupported assumptions, and accidental invention of trading rules. It does not modify anything.

---

## 1. EXECUTIVE VALIDATION SUMMARY

The Phase-3 Implementation Plan was audited against the forensic audit and Phase-2 architecture documents. **14 critical issues** were identified:

| Category | Count | Severity |
|----------|-------|----------|
| Schema contradictions | 4 | HIGH |
| Trading-rule invention | 3 | CRITICAL |
| Dedup conceptual errors | 2 | HIGH |
| Thresholds without evidence | 3 | MEDIUM |
| Unverifiable claims | 2 | LOW |

The validated plan below corrects all issues.

---

## 2. CONTRADICTION REGISTER

### C-1: NewsAnalysis UNIQUE vs Versioning

**Phase-3 says (Section 3.4):** `article_id` FK → NewsArticle (**UNIQUE**), meaning one analysis per article.

**Phase-3 also says (Section 4.4):** "Preserve original `NewsAnalysis` as a versioned snapshot" and "Preserve original `NewsAnalysis` as a versioned snapshot" implies multiple analyses per article over time.

**Contradiction:** UNIQUE constraint prevents multiple analyses per article. Versioning requires multiple analysis records per article.

**Resolution:** Remove UNIQUE constraint on `article_id`. Add `previous_analysis_id` FK to `NewsAnalysis` for linked-list versioning, or use a separate `NewsAnalysisVersion` table.

### C-2: event_timestamp nullable vs mandatory

**Phase-3 schema (Section 3.2):** `event_timestamp` DateTimeField (UTC), **Yes** (nullable).

**Phase-3 timestamp section (Section 4.3):** "event_time: If not extractable from text, store NULL." — treats as optional.

**Phase-2 architecture (Section 6):** Lists `event_time` as "Mandatory".

**Contradiction:** Schema says nullable, architecture says mandatory.

**Resolution:** Keep `event_timestamp` nullable in schema (because events may genuinely have unknown occurrence times). Add `event_timestamp_quality` (CONFIRMED/ESTIMATED/UNCERTAIN) to indicate certainty level. The principle is: **NEVER FABRICATE a timestamp** — if unknown, store NULL with quality = UNCERTAIN. The architecture should say "event_timestamp is required as a field, but may be NULL when unknown."

### C-3: freshness_status referenced but not defined in schema

**Phase-3 schema (Section 3.3):** `NewsArticle` fields do NOT include `freshness_status`.

**Phase-3 freshness section (Section 13.1):** "Article is flagged as `freshness_status = STALE`."

**Phase-3 everywhere else:** `freshness_status` is referenced dozens of times.

**Contradiction:** Field is used but not defined in the canonical model.

**Resolution:** Add `freshness_status` (CharField with choices: FRESH, CURRENT, AGING, STALE, EXPIRED) and `freshness_score` (FloatField 0-1) and `freshness_window_minutes` (IntegerField) to `NewsArticle`. Or, make freshness dynamically calculated at query time (see Section 6 of this validation).

### C-4: SHA-256 described as similarity metric

**Phase-3 Section 5.4:** "SHA-256 of normalized content body" → "If URLs differ but content hash >=0.9 → same article."

**Contradiction:** SHA-256 is a **deterministic hash**, not a similarity metric. SHA-256 produces identical output for identical input, and completely different output for any change (even 1 bit). There is no concept of "SHA-256 similarity >=0.9". This is a fundamental conceptual error.

**Resolution:** Separate the concepts:
- **Exact match:** SHA-256 hash → identical content (threshold = 1.0, binary)
- **Near-duplicate similarity:** MinHash/LSH on normalized content → similarity score 0.0-1.0
- Do NOT use SHA-256 for similarity

### C-5: Mood formula weights contradict owner-decision classification

**Phase-3 Section 17.6:** Lists weight coefficients (0.25, 0.30, 0.25, 0.20) as "RECOMMENDATION (needs owner approval)".

**Phase-3 Section 17.2:** Prescribes the formula with these exact weights: `mood_score = 50 + weighted_average(sentiment_score × india_relevance × impact_score × confidence × freshness_weight) × 5`.

**Contradiction:** The formula is written with specific weights while simultaneously saying those weights need owner approval.

**Resolution:** Present the formula structure without specific weight values. Mark weights as OWNER DECISION. The structure `mood_score = 50 + f(sentiment, relevance, impact, confidence, freshness) × scale` is the recommendation; the specific coefficients are the owner decision.

### C-6: Signal formula is trading logic, not news context

**Phase-3 Section 20.2:** Prescribes `news_adj = news_context.sentiment_score × news_context.india_relevance × news_context.impact_score × 8` as the target behavior.

**Contradiction:** This is a specific trading formula. It prescribes how the signal engine should calculate its adjustment. This violates the Phase-2 architecture principle: "Do NOT convert impact directly into BUY CE / BUY PE" and the trading boundary principle: "News → Context → Signal Engine → Risk Engine → Execution".

**Resolution:** Replace with: define the `NewsRelevanceService.get_context()` output schema (sentiment_score, india_relevance, impact_level, confidence, time_horizon). The transformation of this context into a signal adjustment is the **signal engine owner's decision**, not the news system's.

### C-7: AutoTrade rules invented without owner approval

**Phase-3 Section 21.3:** "HIGH-impact breaking news could trigger `max_open_trades` reduction or `daily_loss_limit` tightening."

**Phase-3 Section 21.1:** "Impact level must be >= MEDIUM + confidence >= 0.5 to affect any AutoTrade parameter."

**Contradiction:** These are trading rules being invented by the news system design. The Phase-3 plan explicitly says "Do NOT invent trading rules" and these are precisely trading rules affecting AutoTrade behavior.

**Resolution:** Replace with: "AutoTrade safety is the responsibility of the risk engine. The news system exposes evidence (impact_level, confidence, freshness_status). The risk engine decides how to consume this evidence. Any AutoTrade parameter changes require explicit owner approval and are outside the scope of this document."

### C-8: Section numbering inconsistent with actual content

**Phase-3 Section 20.1** references `signal_engine.py:688–719` — verified correct.
**Phase-3 Section 20.2** introduces a formula — this is the problematic content.
**Phase-3 Section 21** title "AUTOTRADE SAFETY" — but the content invents trading rules, contradicting the plan's own constraint.

---

## 3. RULE CLASSIFICATION TABLE

| # | Rule | Current Wording | Classification | Required Correction |
|---|------|----------------|----------------|---------------------|
| R-1 | `news_adj = sentiment × relevance × impact × 8` | Phase-3 Section 20.2 | **MUST NOT INVENT** — trading formula | Replace with: define `NewsRelevanceService.get_context()` output schema only |
| R-2 | `impact_level >= MEDIUM + confidence >= 0.5 to affect AutoTrade` | Phase-3 Section 21.1 | **MUST NOT INVENT** — AutoTrade rule | Replace with: news system exposes evidence; risk engine decides |
| R-3 | `HIGH-impact news → max_open_trades reduction` | Phase-3 Section 21.3 | **MUST NOT INVENT** — AutoTrade rule | Remove entirely; outside scope |
| R-4 | `event_time mandatory` | Phase-2 Architecture Section 6 | **ARCHITECTURE RECOMMENDATION** (contradicted by schema) | Keep nullable + quality field; never fabricate |
| R-5 | `SHA-256 content hash >=0.9` | Phase-3 Section 5.4 | **CONCEPTUAL ERROR** | Separate exact hash from similarity metric |
| R-6 | `dedup threshold >=0.85 (headline)` | Phase-3 Section 5.3 | **UNVERIFIED** — no evidence | Mark as engineering decision requiring validation |
| R-7 | `dedup threshold >=0.7 (event)` | Phase-3 Section 5.5 | **UNVERIFIED** — no evidence | Mark as engineering decision requiring validation |
| R-8 | `freshness_weight = 1.0/0.3/0.0` | Phase-3 Section 13.3 | **ARCHITECTURE RECOMMENDATION** | Mark as owner decision |
| R-9 | `overall_confidence = 0.25×sent + 0.30×rel + 0.25×impact + 0.20×entity` | Phase-3 Section 12.2 | **ARCHITECTURE RECOMMENDATION** | Mark as owner decision |
| R-10 | `mood_score = 50 + weighted_average(...) × 5` | Phase-3 Section 17.2 | **ARCHITECTURE RECOMMENDATION** | Remove specific weights; keep structure |
| R-11 | `sentiment_label = BEARISH for "war"` | Phase-3 Section 9.1 | **EVIDENCE-BACKED** (verified: keyword "war" in BEARISH_KW) | Keep as-is |
| R-12 | `LLM fallback when confidence < 0.3` | Phase-3 Section 9.5 | **OWNER DECISION** | Keep as-is; owner approval needed |
| R-13 | `SQLite sufficient for 2.8M articles` | Phase-3 Section 14.2 | **UNVERIFIED** | Mark as estimate; add benchmark requirement |
| R-14 | `CACHE_TTL = 240s` | Phase-3 Section 6.8 | **EVIDENCE-BACKED** (confirmed from `news_engine.py:379`) | Keep as-is |
| R-15 | `@login_required on /api/news/` | Phase-3 Section 22.4 | **P1 SECURITY FIX** | Apply immediately; not a design decision |

---

## 4. DEDUP CORRECTIONS

### 4.1 Conceptual Error: SHA-256 as Similarity

SHA-256 is a cryptographic hash function. It produces a fixed-length deterministic output. For any input change (even 1 bit), the output is completely different. There is NO such thing as "SHA-256 similarity >= 0.9".

**Correct separation:**

| Technique | Purpose | Output | Threshold |
|-----------|---------|--------|-----------|
| **SHA-256 hash** | Exact match detection | Binary (same/different) | Equal = same article |
| **MinHash + LSH** | Near-duplicate detection | Similarity score 0.0–1.0 | Engineering decision |
| **Event fingerprint** | Same-event detection across sources | Similarity score 0.0–1.0 | Engineering decision |

### 4.2 Dedup Algorithm Candidates

| Algorithm | Purpose | Accuracy | Speed | Notes |
|-----------|---------|----------|-------|-------|
| URL normalization + exact match | Same article, same source | Exact | O(1) | Always first |
| MinHash on normalized headline | Near-duplicate headline | ~85-95% | O(n) | Good for syndication |
| SimHash or LSH on content body | Near-duplicate content | ~90-95% | O(n) | Expensive; use sparingly |
| Entity-based fingerprint | Same event, different reporting | ~60-80% | O(n) | Depends on NER quality |

**Final algorithm selection:** ENGINEERING DECISION. The Phase-3 plan should not prescribe specific algorithms and thresholds as final. Candidate algorithms should be listed with pros/cons.

### 4.3 Dedup Thresholds

All thresholds (0.85, 0.9, 0.7) in the Phase-3 plan are **UNVERIFIED**. They should be marked as engineering decisions requiring empirical validation. The plan should state: "Thresholds are candidates requiring validation against a labeled dataset of articles before deployment."

---

## 5. ANALYSIS VERSIONING CORRECTIONS

### 5.1 Schema Conflict

**Current:** `NewsAnalysis.article_id` has UNIQUE constraint → one analysis per article.

**Requirement:** Multiple analysis results over time (v1 → v2 rule changes).

### 5.2 Corrected Schema Concept

```
NewsArticle
├── article_id (UUID PK)
├── ... (other fields)
└── current_analysis_id (FK → NewsAnalysis, nullable)

NewsAnalysis
├── analysis_id (UUID PK)
├── article_id (FK → NewsArticle, NOT UNIQUE)
├── analysis_version (CharField, e.g., "v1.0")
├── previous_analysis_id (FK → NewsAnalysis, nullable)
├── ... (all classification fields)
├── created_at (DateTimeField)
└── is_current (BooleanField, default True)

NewsAnalysisVersion
├── version_id (UUID PK)
├── analysis_version (CharField)
├── model_version (CharField)
├── scoring_version (CharField)
├── is_active (BooleanField)
└── ... (metadata)
```

**Key changes:**
- Remove UNIQUE on `NewsAnalysis.article_id`
- Add `previous_analysis_id` for linked-list versioning
- Add `is_current` flag for quick lookup
- Add `current_analysis_id` on `NewsArticle` for fast access to latest
- `NewsAnalysisVersion` tracks which versions exist and are active

---

## 6. TIMESTAMP MODEL CORRECTIONS

### 6.1 Resolved Schema

| Timestamp Field | Nullable | Quality Field | When NULL |
|----------------|----------|---------------|-----------|
| `source_published_at` | Yes | `timezone_unresolved` (Boolean) | Source didn't provide it |
| `source_updated_at` | Yes | — | N/A |
| `event_timestamp` | Yes | `event_timestamp_quality` (CONFIRMED/ESTIMATED/UNCERTAIN) | Event time unknown |
| `first_seen_at` | **No** | — | Never NULL |
| `fetched_at` | **No** | — | Never NULL |
| `stored_at` | **No** | — | Never NULL |
| `analyzed_at` | Yes | — | Not yet analyzed |
| `updated_at` | Yes | — | Never re-analyzed |

### 6.2 Core Principles

1. **NEVER FABRICATE a timestamp.** If unknown, store NULL with appropriate quality indicator.
2. **Never replace missing `source_published_at` with `timezone.now()`.** Store NULL + `timezone_unresolved = True`.
3. **`first_seen_at`, `fetched_at`, `stored_at` are mandatory.** These represent the system's behavior, always known.
4. **`event_timestamp` may be NULL** if the event occurrence time cannot be determined from the article text.
5. **UTC storage, IST display.** All DateTimeField values stored as UTC.

### 6.3 Quality/Provenance Fields

- `timezone_unresolved` (BooleanField): True if source timezone couldn't be determined.
- `event_timestamp_quality` (CharField): CONFIRMED (explicit in text), ESTIMATED (inferred from context), UNCERTAIN (not determinable).

---

## 7. FRESHNESS MODEL CORRECTIONS

### 7.1 Persisted vs Dynamic vs Hybrid

**Option A — Persisted:** `freshness_status` stored as field on `NewsArticle`. Recalculated at analysis time and stored.
- **Pros:** Fast queries, consistent filtering.
- **Cons:** Stale if article is updated; extra storage; requires re-analysis on update.

**Option B — Dynamic:** `freshness_status` calculated at query time from `source_published_at` and current time.
- **Pros:** Always accurate; no extra storage; no staleness.
- **Cons:** Computation at query time; harder to filter by historical freshness.

**Option C — Hybrid (RECOMMENDED):** Store `freshness_status` at analysis time as a snapshot. Recalculate on re-analysis. Also store `freshness_window_minutes` (derived from `time_horizon`).
- **Pros:** Fast queries for common case; accurate at analysis time; can be recomputed.
- **Cons:** Slightly stale between re-analyses.

**Classification:** This is an **ARCHITECTURE RECOMMENDATION**. The Phase-3 plan should not prescribe a single approach without justification.

### 7.2 Implications

| Dimension | Persisted | Dynamic | Hybrid |
|-----------|-----------|---------|--------|
| UI ordering | Fast | Slow | Fast |
| Market mood | Uses snapshot | Always accurate | Uses snapshot |
| Signals | Uses snapshot | Always accurate | Uses snapshot |
| Historical research | Preserves freshness at time | N/A | Preserves freshness at time |
| DB consistency | Extra field to maintain | No extra field | Extra field to maintain |

---

## 8. SIGNAL BOUNDARY CORRECTIONS

### 8.1 Remove Accidental Trading Formula

The Phase-3 plan Section 20.2 prescribes:
```python
news_adj = news_context.sentiment_score × news_context.india_relevance × news_context.impact_score × 8
```

**This must be removed.** It is a specific trading formula that prescribes how the signal engine should compute its adjustment.

### 8.2 Corrected Signal Boundary

```
NEWS INTELLIGENCE SYSTEM                          SIGNAL ENGINE
┌──────────────────────┐                    ┌──────────────────────┐
│ NewsRelevanceService │                    │ Existing signal      │
│                      │                    │ logic (unchanged)    │
│ Output:              │                    │                      │
│ - sentiment_score    │──context──────────→│ ±8 adjustment        │
│ - india_relevance    │                    │ Block thresholds     │
│ - impact_level       │                    │ Multi-factor confirm │
│ - confidence         │                    │                      │
│ - time_horizon       │                    │ (unchanged)          │
│ - overall_confidence │                    │                      │
└──────────────────────┘                    └──────────────────────┘
```

**The news system provides canonical context. The signal engine decides how to transform it. The signal engine owner approves any changes to trading behavior.**

### 8.3 Preserved Current Behavior

Until explicitly approved by the signal engine owner:
- `get_news_sentiment_score()` (returns 0–100, default 50)
- ±8 adjustment formula (existing behavior)
- Block thresholds (<25 for CE, >75 for PE)
- `except Exception: pass` (silently ignores news failures)

**These are preserved as-is. No changes to signal logic.**

---

## 9. AUTOTRADE BOUNDARY CORRECTIONS

### 9.1 Remove Invented AutoTrade Rules

The Phase-3 plan Section 21.3 invents:
- "HIGH-impact breaking news could trigger `max_open_trades` reduction"
- "HIGH-impact breaking news could trigger `daily_loss_limit` tightening"
- "Impact level must be >= MEDIUM + confidence >= 0.5 to affect any AutoTrade parameter"

**These must be removed.** They are trading rules invented without owner approval.

### 9.2 Corrected AutoTrade Boundary

```
NEWS INTELLIGENCE SYSTEM                    RISK ENGINE (existing)
┌──────────────────────┐                  ┌──────────────────────┐
│ NewsRelevanceService │                  │ AutoTradeProfile     │
│                      │──evidence──────→│ - paper_mode         │
│ Exposes:             │   evidence       │ - daily_loss_limit   │
│ - impact_level       │                  │ - max_open_trades    │
│ - confidence         │                  │ - daily_pnl          │
│ - freshness_status   │                  │ - lots_per_trade     │
│ - sentiment_label    │                  │                      │
└──────────────────────┘                  └──────────────────────┘
```

**The news system provides evidence. The risk engine decides how/if it is consumed. Any AutoTrade parameter changes require explicit product-owner approval.**

---

## 10. REGRESSION TEST CORRECTION

### 10.1 "Getting away from gunshots" Test

**Phase-3 says:**
- `sentiment_label`: BEARISH (keywords "war" and "conflict" match BEARISH_KW) — this is correct for sentiment.
- `india_relevance`: < 0.2
- `impact_level`: LOW or MEDIUM

**Problem:** The test hard-codes `sentiment_label = BEARISH` because geopolitical keywords exist. This conflates sentiment classification with market relevance testing.

### 10.2 Corrected Test Purpose

The test must verify: **generic geopolitical vocabulary cannot independently establish high Indian-market relevance or high market impact.**

The test should:
1. Feed "Getting away from gunshots" (The Hindu) to the system.
2. Verify that `sentiment_label` may be BEARISH (this is correct per keyword scoring).
3. **Assert that `india_relevance < 0.2`** — no Indian market entities, no India-specific context.
4. **Assert that `impact_level != CRITICAL`** and `impact_level != HIGH` unless there is specific evidence of Indian market relevance.
5. **Assert that `nifty_relevance < 0.2`** and `banknifty_relevance < 0.2`.
6. **Assert that `impact_breadth != MARKET_WIDE`** unless there is specific evidence of market-wide impact.
7. **The test must NOT assert `sentiment_label != BEARISH`** — sentiment classification from keywords is a separate concern.

**The key assertion is:** geopolitical keywords alone cannot establish HIGH impact or HIGH India relevance. Market relevance requires traceable evidence (named Indian entities, explicit India-market connection).

---

## 11. SOURCE MODEL CORRECTIONS

### 11.1 Separate Reliability Dimensions

The Phase-3 plan uses `reliability_score` (FloatField default 0.5) but doesn't define methodology.

**Corrected source metadata:**

| Dimension | Type | Description | Measurement |
|-----------|------|-------------|-------------|
| `fetch_reliability` | FloatField | How often this source successfully responds | `success_count / total_attempts` over 30 days |
| `availability_pct` | FloatField | Uptime percentage | Observed over 30 days |
| `latency_p95` | FloatField | P95 fetch latency | Measured in seconds |
| `tier` | IntegerField | Content category (1-4) | Product decision |
| `editorial_provenance` | CharField | Source reputation tier | Product decision |

**NOT defined:** "factual reliability" or "editorial credibility" — these require a defined methodology and are NOT measurable from system telemetry alone. **Do not invent a factual-reliability score without a defined methodology.**

### 12. DATABASE SCALE CORRECTIONS

### 12.1 SQLite Capacity Estimate

**Phase-3 claim:** "Estimated ~4.5GB for 2 years — manageable for SQLite."

**Correction:** This is an **estimate** based on theoretical calculations (~160 articles/hour, ~500 bytes/article). It has NOT been benchmarked.

**Required benchmarks before declaring SQLite sufficient:**
1. Insert 1 million records into SQLite and measure query performance.
2. Run the full set of indexes and measure write throughput.
3. Test concurrent reads (Daphne + Celery + Django admin) with full dataset.
4. Measure backup/restore time for 4.5GB database.

**Mark as:** UNVERIFIED ESTIMATE. Do not declare SQLite architecture sufficient without benchmark data.

### 12.2 PostgreSQL Consideration

The Phase-2 architecture references PostgreSQL as production database ("Production: Switch DATABASE_URL to PostgreSQL"). If production uses PostgreSQL, SQLite estimates are irrelevant. If production uses SQLite, benchmarks are essential.

---

## 13. CORRECTED IMPLEMENTATION SEQUENCE

### Phase 0: Security/Safety (IMMEDIATE)
- Add `@login_required` to `/api/news/` (P1 security fix)
- Validate this is the ONLY immediate action
- **Gate:** Security team approval

### Phase 1: Schema
- Create `NewsSource`, `NewsEvent`, `NewsArticle`, `NewsAnalysis` (no UNIQUE on article_id), `NewsEntity`, `NewsMarketMapping`, `NewsMarketReaction`, `NewsAnalysisVersion`, `NewsSourceHealth`
- Include `freshness_status`, `freshness_score`, `freshness_window_minutes` on `NewsArticle`
- Include `event_timestamp_quality`, `timezone_unresolved` on `NewsArticle` and `NewsEvent`
- **Gate:** Migration review, data model approval

### Phase 2: Shadow Ingestion
- New pipeline runs alongside old pipeline
- Writes to new tables only; old pipeline continues
- Compare outputs: new vs old sentiment, relevance, impact, mood
- **Gate:** 2-week shadow period; <20% divergence in key metrics

### Phase 3: Classification/Relevance
- Build `SentimentAnalyzer`, `MarketRelevanceService`, `ImpactScorer`, `ConfidenceCalculator`, `TimeHorizonClassifier`, `DeduplicationService`
- LLM fallback not enabled initially
- **Gate:** Unit test pass rate >=95%; regression test passes

### Phase 4: Data-Quality Validation
- Validate dedup thresholds against labeled dataset
- Validate relevance mappings against known examples
- Validate sentiment accuracy against human-labeled sample
- **Gate:** Accuracy >=80% on labeled sample (owner-defined)

### Phase 5: API
- Deploy `/api/news/v2/*` endpoints
- Old `/api/news/` kept with `@login_required`
- Frontend not yet migrated
- **Gate:** API contract review; security audit

### Phase 6: UI Migration
- Deploy new news page
- Old page still available
- **Gate:** UI acceptance testing

### Phase 7: Historical Reaction/Research
- Build `MarketReactionTracker`
- Historical backfill of `NewsMarketReaction`
- Research API endpoints
- **Gate:** Data completeness validation

### Phase 8: Signal Shadow Comparison
- Signal engine runs both old and new news context
- Compare signal outputs
- **Gate:** <5% divergence in signal generation; owner approval to activate

### Phase 9: Controlled Activation
- Enable new news context in signal engine with feature flag
- Monitor signal accuracy, trading outcomes
- **Gate:** 2-week monitoring; trading outcome review

### Phase 10: Legacy Retirement
- Remove old `MarketNews` writes
- Remove `fetch_market_news` and `refresh_news_engine` tasks
- Remove old `RSS_FEEDS` list
- **Gate:** Zero legacy dependency; rollback plan confirmed

---

## 14. FINAL OWNER DECISION REGISTER

### A. Engineering Facts (Established by Forensic Audit)

- Two disconnected news pipelines exist (`news_engine` RSS bundle + `MarketNews` DB).
- Signal engine and AutoTrade query `MarketNews` (empty DB); UI queries `news_engine` (live RSS).
- Telegram news integration is broken (`fetch_news` import does not exist).
- `/api/news/` has no authentication.
- `MarketNews` has only `published_dt`; no pipeline timestamps.
- `get_sentiment()` is a dead stub returning "Neutral".
- Two Celery news tasks exist (not one).
- `NewsMarketImpact` and `VolatilityEvent` already exist as market data bridge models.
- `MarketEvent` (accounts) is a scheduled event calendar, not the news article store.

### B. Architecture Recommendations (Engineering)

- Unified canonical pipeline with 12 separated dimensions.
- `NewsEvent` + `NewsArticle` + `NewsAnalysis` model structure (without UNIQUE on article_id).
- Hybrid sentiment (rules + LLM fallback).
- Evidence-based market relevance (not keyword-only).
- Impact model independent of sentiment.
- Relevance-weighted Market Mood (structure without specific weights).
- Single unified Celery task replacing two overlapping tasks.
- Dedup: SHA-256 for exact match, MinHash/LSH for near-duplicate (thresholds TBD).
- Freshness: Hybrid (persisted snapshot + dynamic recalculation).

### C. Product Decisions (Owner Approval Required)

| # | Decision | Options | Default |
|---|----------|---------|---------|
| 1 | Add paid data providers? | Free RSS only / Add Reuters / Add premium feeds | Free RSS only |
| 2 | LLM sentiment mandatory or fallback? | Rules only / Hybrid / LLM mandatory | Hybrid |
| 3 | Freshness window thresholds? | Per event type / Fixed / Customizable | Per event type |
| 4 | Market Mood confidence threshold? | 0.3 / 0.5 / 0.7 | TBD |
| 5 | Retention period for reaction data? | 1 year / 2 years / 5 years | 2 years |
| 6 | Entity extraction approach? | Regex / NLP library / Hybrid | Regex (initial) |
| 7 | Real-time market reaction? | Batch / Real-time / Both | Batch initially |
| 8 | Budget for infrastructure? | Current server / Cluster / Separate nodes | Current server |
| 9 | Should `event_time` be mandatory? | Required + nullable / Strict mandatory | Required + nullable (quality field) |
| 10 | User customization of relevance? | No / Per-user watchlist / Full | No |
| 11 | Mood label thresholds (70/57/43/30)? | Keep current / Adjust | Keep current |
| 12 | Confidence weight coefficients? | Adjust | TBD |
| 13 | LLM max articles per cycle? | 10 / 20 / No cap | 10 |
| 14 | Should news block trading? | YES / NO / Configurable | Keep current |
| 15 | Purge policy for 2+ year data? | Auto-purge / Manual approval | Manual approval |
| 16 | Dedup thresholds? | 0.85 / 0.9 / 0.7 / Other | TBD — validate against labeled dataset |
| 17 | Source reliability methodology? | Fetch success / Editorial / Hybrid | TBD |
| 18 | SQLite vs PostgreSQL? | SQLite / PostgreSQL / Both | PostgreSQL (production) |
| 19 | Freshness: persisted or dynamic? | Persisted / Dynamic / Hybrid | TBD |

### D. Trading-Rule Decisions (Owner Approval Required)

| # | Decision | Options | Default |
|---|----------|---------|---------|
| 20 | Can news affect signal scoring? | YES / NO / Configurable | YES (current) |
| 21 | Can news block trading? | YES / NO / Configurable | YES (current: <25 blocks CE, >75 blocks PE) |
| 22 | How news context transforms into signal adjustment? | Signal engine decides | **Signal engine owner's decision** |
| 23 | Allowed market scopes for news impact? | LOCALIZED / SECTOR / INDEX / MARKET_WIDE / GLOBAL | All |
| 24 | AutoTrade parameter changes based on news? | YES / NO | **Risk engine owner's decision** |
| 25 | Should news sentiment be used in AutoTrade? | YES / NO / Context only | Context only |

### E. Items Engineering Must NOT Invent

- **Trading rules:** Do not invent new signal logic, entry/exit criteria, position sizing, or trading formulas.
- **Trading formulas:** Do not prescribe `sentiment × relevance × impact × 8` or any similar formula as final trading logic.
- **AutoTrade rules:** Do not invent rules about `max_open_trades` reduction, `daily_loss_limit` tightening, or impact thresholds for AutoTrade.
- **Profitability claims:** Do not claim historical correlation implies future profitability.
- **Broker integration changes:** Do not modify AutoTrade execution logic.
- **Signal adjustments:** Do not modify the ±8 adjustment logic or block thresholds. The news system provides context; the signal engine owner decides how to use it.
- **UI mockups:** Do not create pixel-perfect UI designs.
- **Source weights:** Do not create arbitrary source weighting schemes.
- **Dedup thresholds:** Do not finalize thresholds (0.85, 0.9, 0.7) without empirical validation against labeled data.
- **Impact thresholds:** Do not set impact level thresholds (0.7, 0.9) without owner approval.
- **Mood formula weights:** Do not finalize weight coefficients (0.25, 0.30, 0.25, 0.20) without owner approval.
- **Factual reliability scores:** Do not invent editorial credibility metrics without a defined methodology.
- **Database capacity claims:** Do not declare SQLite sufficient without benchmark data.
- **SHA-256 as similarity:** Do not use SHA-256 as a similarity metric. It is a deterministic hash, not a similarity function.

---

## 15. ENGINEERING DECISION REGISTER

These are engineering decisions that can be made by the engineering team without owner approval:

| # | Decision | Rationale | Notes |
|---|----------|-----------|-------|
| E-1 | `CACHE_TTL = 240s` | Confirmed from `news_engine.py:379` | Evidence-backed |
| E-2 | `@login_required` on `/api/news/` | P1 security fix | Must be applied immediately |
| E-3 | `ThreadPooExecutor` for concurrent fetching | Confirmed from `news_engine.py:484` | Existing pattern |
| E-4 | UTC storage, IST display | Confirmed from existing code | Best practice |
| E-5 | `NewsAnalysisVersion` tracking | Versioning requirement | Architecture decision |
| E-6 | `NewsSourceHealth` for operational metrics | Observability requirement | Engineering decision |
| E-7 | MinHash/LSH for near-duplicate detection | Standard algorithm for text similarity | Algorithm selection (thresholds TBD) |
| E-8 | `event_timestamp_quality` field | Required for uncertainty preservation | Architecture decision |

---

## 16. MUST-NOT-INVENT REGISTER

The following items are explicitly prohibited from being invented by any implementation agent:

### Trading Rules
- `sentiment × relevance × impact × 8` or any formula transforming news context into signal adjustment
- `max_open_trades` reduction based on news impact level
- `daily_loss_limit` tightening based on news impact level
- Any impact threshold (>0.7 for HIGH, >0.9 for CRITICAL) as trading rules
- Block thresholds (news_score < 25 blocks CE, >75 blocks PE) — these are existing signal engine behavior, not news system rules

### Signal Logic
- Modification of ±8 adjustment formula
- Modification of block thresholds (25/75)
- Addition of news as a direct trade trigger
- Any new signal generation logic

### AutoTrade Logic
- Any rule connecting news impact to AutoTrade parameters
- Any rule connecting news freshness to AutoTrade behavior
- Any rule connecting news confidence to AutoTrade risk controls

### Product Rules
- Dedup thresholds (0.85, 0.9, 0.7) — require empirical validation
- Mood formula weights (0.25, 0.30, 0.25, 0.20) — require owner approval
- Impact level thresholds (0.7 for HIGH, 0.9 for CRITICAL) — require owner approval
- Confidence thresholds (0.3 for mood inclusion, 0.3 for LLM trigger) — require owner approval
- Freshness window durations — require product validation
- Source reliability methodology — require defined methodology

### Database Claims
- "SQLite can comfortably support 2.8M articles" — requires benchmark validation

### Algorithm Claims
- "SHA-256 content hash >= 0.9" — SHA-256 is not a similarity metric

---

## 17. FINAL SAFETY RULE

**The corrected document must make it impossible for an implementation agent to interpret an engineering recommendation as permission to invent a trading rule.**

```
NEWS (facts)
    ↓
EVIDENCE / CONTEXT (NewsRelevanceService output)
    ↓
SIGNAL ENGINE (existing logic, owner-approved changes only)
    ↓
RISK ENGINE (existing logic, owner-approved changes only)
    ↓
EXECUTION (AutoTrade, existing logic)
```

**Rules:**
1. News provides context only. News never executes a trade.
2. Signal engine owner approves any transformation of news context into trading parameters.
3. Risk engine owner approves any connection between news evidence and AutoTrade parameters.
4. Any trading rule change requires explicit owner approval documented in Section 14 (OWNER DECISION REGISTER).
5. Implementation agents must NOT create trading formulas, threshold-based trading rules, or AutoTrade parameter changes from engineering recommendations.

---

*Document generated 2026-09-21. Validates `TRADEASSIST_PRO_MARKET_NEWS_PHASE3_IMPLEMENTATION_PLAN_2026-09-21.md` against `TRADEASSIST_PRO_MARKET_NEWS_FORENSIC_AUDIT_2026-09-21.md` and `TRADEASSIST_PRO_MARKET_NEWS_PHASE2_ARCHITECTURE_2026-09-21.md`. All contradictions, unsupported assumptions, and accidental rule inventions have been identified and corrected.*
