# TradeAssist Pro — Market News Intelligence
## Phase-2 Architecture & Product Design

**Date:** 2026-09-21
**Phase:** 2 — Design Only (no code, no DB, no migration, no UI changes)
**Predecessor:** `TRADEASSIST_PRO_MARKET_NEWS_FORENSIC_AUDIT_2026-09-21.md` (Phase-0 forensic audit, COMPLETE)
**Repository:** `/home/venkat/trade` (Django 4.2, Daphne port 8002, SQLite, Redis DB 2)
**Constraint:** This document is architecture/design only. Nothing herein modifies code, schema, APIs, frontend, signals, AutoTrade, broker execution, or trading logic.

---

## 1. Executive Summary

The forensic audit (Phase 0) established that TradeAssist Pro currently runs **two disconnected news pipelines**:

- **`marketdata.news_engine`** — live RSS → keyword scoring → Redis bundle cache → UI/signals/sector mood
- **`views.fetch_and_save_news` → `MarketNews` model** — separate RSS feeds → `get_sentiment()` → SQLite storage → `detect_news_impact()` in execution engine

These two pipelines share no unified identity, use different feeds, different scoring logic, different storage, and different consumers. The result is a system where the **signal engine and AutoTrade query an empty/stale DB table**, while the **UI shows live RSS data** that never reaches the trading engine.

The Phase-2 design proposes a **unified canonical news intelligence system** with properly separated concerns: article sentiment ≠ market relevance ≠ India relevance ≠ index/sector/stock mapping ≠ impact ≠ confidence ≠ freshness ≠ time horizon ≠ market reaction ≠ trading signal.

---

## 2. Current Architecture Assessment

### 2.1 Components Surviving from Audit

| Component | File | Status | Recommendation |
|-----------|------|--------|----------------|
| `RSS_FEEDS` list | `news_engine.py:32–83` | **Survive** | Retain as primary source list; reorganize by category tier |
| `_parse_dt()` | `news_engine.py:445–455` | **Adapt** | Keep parsing logic; fix fallback to preserve uncertainty |
| `_score()` | `news_engine.py:385–427` | **Deprecate as primary** | Keep as one input among many; remove as sole sentiment driver |
| `_categories()` | `news_engine.py:430–432` | **Survive** | Retain regex patterns as evidence source, not as final classification |
| `_sectors()` | `news_engine.py:435–437` | **Adapt** | Keep as initial entity hints, not as final sector attribution |
| `_high_impact()` | `news_engine.py:440–442` | **Deprecate** | Replace with contextual impact model |
| `get_news_intelligence()` | `news_engine.py:599–658` | **Adapt** | Become orchestrator function calling unified pipeline |
| `_compute_sentiment()` | `news_engine.py:540–578` | **Deprecate** | Replace with multi-dimensional relevance + sentiment |
| `compute_sector_sentiment()` | `news_engine.py:708–791` | **Adapt** | Rebuild on canonical model with confidence-weighted aggregation |
| `MarketNews` model | `models.py:279` | **Canonical** | Evolve into `NewsArticle` canonical model |
| `save_articles_to_db()` | `news_engine.py:672–705` | **Adapt** | Become persistence adapter |
| `fetch_and_save_news()` | `views.py:3426–3474` | **Deprecate as standalone** | Merge into unified ingestion |
| `translate_news_item()` | `views.py:3402–3423` | **Adapt** | Move to normalization stage |
| `detect_news_impact()` | `execution_engine.py:187–235` | **Adapt** | Read from canonical model, not DB table |
| `get_news_sentiment_score()` | `news_engine.py:661–669` | **Deprecate** | Replace with multi-dimensional relevance + confidence |
| `_build_macro_news_signal()` | `master_signal_engine.py:2008–2056` | **Adapt** | Read from canonical relevance/events, not raw sentiment |
| Celery `refresh_news_engine` | `tasks.py:48–58` | **Adapt** | Become periodic pipeline refresh |
| `news_page()` | `views.py:3486–3689` | **Adapt** | New UI reads from unified API |
| `news_api()` | `views.py:3786–3819` | **Adapt** | New API endpoint on canonical model |

### 2.2 Components to Deprecate or Remove

| Component | File | Reason |
|-----------|------|--------|
| `fetch_news` reference | `telegram_service.py:843` | Import does not exist; Telegram news is dead code |
| `get_sentiment()` | `views.py:3397` | Separate, cruder scoring than `_score()`; orphaned pipeline |
| `KEYWORDS_POSITIVE/NEGATIVE` | `views.py:3838–3869` | Duplicate of `BULLISH_KW`/`BEARISH_KW`; different weights |
| `calculate_impact()` | `views.py:3882–3939` | Separate impact logic for orphaned `MarketNews` |
| `SECTOR_KEYWORDS` | `views.py:3871–3879` | Duplicate of `SECTOR_PATTERNS` in news_engine |
| `HIGH_IMPACT_KW` keyword list | `news_engine.py:248–296` | Keyword-based high-impact is not context-aware |
| `CACHE_KEY_SECTOR` | `news_engine.py:378` | Replaced by unified aggregation |

### 2.3 Consumer Map (How Current System Reads News)

```
news_engine (RSS bundle)
  ├── news_page/ → UI mood gauge, article list, sector board
  ├── news_api/ → React frontend
  ├── signal_engine.get_news_sentiment_score() → ±8 signal adjustment
  ├── master_signal_engine._build_macro_news_signal() → macro signal
  └── context_processors.news_counts → sidebar chip

MarketNews (DB table)
  ├── execution_engine.detect_news_impact() → news-driven blocker
  ├── alert_engine.safety_filters() → news-driven penalty
  ├── cai.evidence.py → AI pipeline context
  └── accounts.market_events._check_news_impact() → trap detection
```

**Critical gap:** These two read paths query different data sources and produce inconsistent results. A single article processed by `news_engine` is never visible to `detect_news_impact()`.

---

## 3. Target Architecture

### 3.1 Principle: Separation of Concerns

The system must maintain **12 distinct dimensions** that must never be collapsed into a single score:

| # | Dimension | Purpose | Example |
|---|-----------|---------|---------|
| 1 | Article Sentiment | How the article frames the topic | Bullish/Bearish/Neutral on a company |
| 2 | Market Relevance | Does this affect any financial market? | "Israel tourism" = low; "RBI policy" = high |
| 3 | India Relevance | Does this affect Indian markets specifically? | "Fed rate" = medium; "India GDP" = high |
| 4 | Index Relevance | Which index: NIFTY, SENSEX, BANKNIFTY, none? | "Bank Nifty OI" = BANKNIFTY |
| 5 | Sector Relevance | Which sector(s): IT, BANKING, AUTO, etc.? | "TCS earnings" = IT |
| 6 | Stock Relevance | Which specific stocks/companies? | "Reliance Q3" = RELIANCE.NS |
| 7 | Impact | How significant could the effect be? | RBI rate cut = HIGH; company earnings = MEDIUM |
| 8 | Confidence | How confident is the classification? | Clear RBI statement = HIGH; ambiguous tweet = LOW |
| 9 | Freshness | How recent is the information? | Published 2 min ago = FRESH; 4 hours ago = AGING |
| 10 | Time Horizon | How long does this matter? | RBI policy = 1–3 months; earnings = 1–3 days |
| 11 | Event Type | What kind of event? | POLICY, EARNINGS, MACRO, GEOPOLITICAL, COMPANY |
| 12 | Market Reaction | What actually happened after? | (Historical) NIFTY -0.3% 1h after |

**Design rule:** Each dimension is stored as a separate field/attribute. No single "score" should subsume these.

### 3.2 High-Level Pipeline

```
SOURCE
  │
  ▼
RAW ARTICLE
  │
  ▼
NORMALIZATION
  │
  ▼
CANONICAL EVENT
  │
  ▼
DEDUPLICATION
  │
  ▼
TIMESTAMPING
  │
  ▼
ENTITY EXTRACTION
  │
  ▼
MARKET RELEVANCE
  │
  ▼
INDEX/SECTOR/STOCK MAPPING
  │
  ▼
SENTIMENT
  │
  ▼
IMPACT
  │
  ▼
CONFIDENCE
  │
  ▼
TIME HORIZON
  │
  ▼
STORAGE
  │
  ▼
REAL-TIME UI
  │
  ▼
MARKET REACTION
  │
  ▼
HISTORICAL RESEARCH
```

### 3.3 Stage-by-Stage Explanation

#### STAGE 1: SOURCE

RSS/public feeds (current), with optional future expansion. Each source has metadata:
- `source_id`, `name`, `tier` (Indian-market / Indian-business / Global-macro / Geopolitical)
- `url`, `format` (RSS/JSON/HTML), `reliability_score`
- `latency_p95` (observed), `availability_pct`
- `last_successful_fetch`, `failure_count`

#### STAGE 2: RAW ARTICLE

The raw parsed entry from the source. Fields:
- `raw_id` (source-specific), `title`, `content_raw`, `summary`, `link`, `author`
- `source_published_at` (as reported by source, may be null), `source_updated_at`
- `source_tz` (source's claimed timezone, may be ambiguous)
- `fetched_at` (when our system received it), `http_status`, `headers`

**Rule:** Raw article is never modified. It is immutable.

#### STAGE 3: NORMALIZATION

Transform raw article into a clean, language-normalized representation:
- Strip HTML, decode entities, normalize whitespace
- Extract clean text body (separate from summary)
- Detect source language; flag for translation if needed
- Normalize date to UTC internal representation (see Section 6)
- Preserve original title and link verbatim
- Extract `raw_metadata` (RSS tags, categories, author tags)

#### STAGE 4: CANONICAL EVENT

**This is the most important conceptual shift.** An article is a *report* of an *event*. Multiple articles can report the same event.

A `NewsEvent` represents a real-world occurrence:
- `event_id` (canonical, e.g., hash of normalized event description)
- `event_summary` (human-readable description)
- `event_type` (POLICY, EARNINGS, MACRO_DATA, GEOPOLITICAL, REGULATION, COMPANY, etc.)
- `event_actors` (RBI, Fed, TCS, NIFTY, etc.)
- `event_timestamp` (when the event actually occurred or was announced)

Example: Two articles — "RBI holds repo rate" (ET) and "RBI monetary policy unchanged" (MoneyControl) — should resolve to the same `NewsEvent`.

#### STAGE 5: DEDUPLICATION

Link each `NewsArticle` to a `NewsEvent` (or create a new one).

Dedup signals (see Section 7):
- Canonical URL match
- Normalized headline similarity (fuzzy)
- Content hash match
- Event fingerprint match

A single article can only belong to **one event**. An event can have **many articles** (syndication).

#### STAGE 6: TIMESTAMPING

See Section 6 for the full timestamp model. Key principle: **never replace missing timestamps with "now"**. Each timestamp field captures a specific point in the pipeline.

#### STAGE 7: ENTITY EXTRACTION

Extract structured entities from the normalized article:
- `companies` (TCS, Reliance, HDFC Bank, etc.)
- `sectors` (IT, BANKING, AUTO, etc.)
- `indices` (NIFTY, SENSEX, BANKNIFTY)
- `commodities` (Crude Oil, Gold)
- `currencies` (USD/INR)
- `policies` (repo rate, fiscal deficit)
- `geographies` (India, US, Middle East)
- `people` (Powell, RBI Governor)

Entity extraction produces **hints**, not final attributions. Section 8 validates them.

#### STAGE 8: MARKET RELEVANCE

For each article, compute:
- `global_relevance` (does this affect any market?)
- `india_relevance` (does this affect Indian markets?)
- `index_relevance` → map to {NIFTY, SENSEX, BANKNIFTY, NONE}
- `sector_relevance` → map to sector(s) with confidence
- `stock_relevance` → map to specific stocks with confidence

**Rule:** Relevance is evidence-based. An article mentioning "TCS quarterly results" has HIGH IT-sector relevance and NIFTY relevance. An article mentioning "Israel tourism" has LOW India relevance regardless of geopolitical context.

#### STAGE 9: SENTIMENT

See Section 9. Sentiment applies to the **event**, not just the article. Multiple articles about the same event may express different sentiments. The event-level sentiment is an aggregation.

#### STAGE 10: IMPACT

See Section 10. Impact is independent of sentiment. A "bearish" article about a company with tiny market cap has LOW impact even if sentiment is strongly negative. A "neutral" article about an RBI policy decision has HIGH impact.

#### STAGE 11: CONFIDENCE

See Section 11. Confidence represents how certain the system is about its classifications. Confidence is decomposed per dimension (sentiment_confidence, relevance_confidence, impact_confidence).

#### STAGE 12: TIME HORIZON

See Section 12. Every event gets a time horizon classification.

#### STAGE 13: STORAGE

Canonical storage with full history, versioning, and audit trail. See Section 23.

#### STAGE 14: REAL-TIME UI

Dashboard reads from the canonical model via a read-optimized API. Market mood is computed from **relevance-weighted, confidence-weighted** sentiment — not raw article counts. See Sections 17–18.

#### STAGE 15: MARKET REACTION

See Section 15. Future data pipeline connecting events to market movements.

#### STAGE 16: HISTORICAL RESEARCH

See Section 16. Long-term retention and analysis capabilities.

---

## 4. Unified News Pipeline

### 4.1 Target Unified Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                    INGESTION LAYER                               │
│  RSS Feed(s) ──→ Fetcher ──→ RawArticle ──→ Normalizer          │
│  (Tier 1: Indian    ──→    ──────────→    ──────────→           │
│   market feeds)                                         │
│  (Tier 2: Indian    ──→    ──────────→    ──────────→           │
│   business feeds)                                       │
│  (Tier 3: Global    ──→    ──────────→    ──────────→           │
│   macro feeds)                                          │
└──────────────────────────┬──────────────────────────────────────┘
                           │ RawArticle[]
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│                    PROCESSING LAYER                              │
│  CanonicalEvent ←── Deduplicator                                │
│       │              (fuzzy headline, URL, content hash)        │
│       │                                                           │
│       ├──→ Timestamps (event_time, published_at, ...)             │
│       ├──→ EntityExtractor (companies, sectors, indices)          │
│       ├──→ MarketRelevance (india, index, sector, stock)          │
│       ├──→ Sentiment (article-level + event-level)                │
│       ├──→ Impact (contextual, evidence-based)                    │
│       ├──→ Confidence (per-dimension)                             │
│       └──→ TimeHorizon                                          │
└──────────────────────────┬──────────────────────────────────────┘
                           │ NewsArticle + NewsEvent
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│                    PERSISTENCE LAYER                              │
│  NewsArticle (canonical) ──→ NewsEvent ──→ NewsAnalysis          │
│       │                                                           │
│       ├──→ NewsEntity (companies, sectors, indices)               │
│       └──→ NewsMarketMapping (index/sector/stock relevance)       │
└──────────────────────────┬──────────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│                    CONSUMPTION LAYER                              │
│  ┌──────────┐  ┌───────────┐  ┌─────────────┐  ┌─────────────┐ │
│  │ UI Page  │  │ REST API  │  │ Signal Eng. │  │  AutoTrade  │ │
│  │ (Mood)   │  │ (Feeds)   │  │ (Context)   │  │  (Context)  │ │
│  └──────────┘  └───────────┘  └─────────────┘  └─────────────┘ │
│                                                                  │
│  ┌──────────┐  ┌───────────┐  ┌─────────────┐                  │
│  │  Alert   │  │   Telegram│  │  CAI/AI     │                  │
│  │  Engine  │  │  Service  │  │  Pipeline   │                  │
│  └──────────┘  └───────────┘  └─────────────┘                  │
└─────────────────────────────────────────────────────────────────┘
```

### 4.2 Existing Components → Target Components Mapping

| Current Component | Target Role | Fate |
|-------------------|-------------|------|
| `RSS_FEEDS` list | `Source` table | **Survives** (reorganized into tiers) |
| `_fetch_feed()` | `Fetcher` adapter | **Survives** (per-source adapter) |
| `fetch_articles()` | `IngestionService` | **Adapts** to pipeline |
| `_score()` | Input to `SentimentAnalyzer` | **Deprecates as sole driver** |
| `_categories()` | `EntityExtractor` hints | **Survives** as evidence source |
| `_sectors()` | `MarketRelevance` hints | **Survives** as evidence source |
| `_high_impact()` | Input to `ImpactScorer` | **Deprecates** |
| `get_news_intelligence()` | `NewsOrchestrator` | **Adapts** to unified model |
| `compute_sector_sentiment()` | `SectorAggregationService` | **Rebuilds** on canonical model |
| `MarketNews` model | `NewsArticle` (canonical) | **Becomes** canonical model |
| `save_articles_to_db()` | `PersistenceAdapter` | **Adapts** |
| `fetch_and_save_news()` | Ingestion adapter | **Merges** into unified pipeline |
| `translate_news_item()` | `NormalizationService` step | **Moves** to normalization |
| `detect_news_impact()` | `NewsRelevanceService` | **Reads** canonical model |
| `get_news_sentiment_score()` | `SentimentService` output | **Replaces** with multi-dim |
| Celery `refresh_news_engine` | `PipelineRefreshTask` | **Adapts** |

### 4.3 Deprecated Components

- `fetch_news` (never existed; Telegram dead code)
- `get_sentiment()` (orphaned pipeline scoring)
- `KEYWORDS_POSITIVE/NEGATIVE` (duplicate keyword lists)
- `calculate_impact()` (replaced by ImpactScorer)
- `SECTOR_KEYWORDS` in views.py (duplicate of SECTOR_PATTERNS)
- `HIGH_IMPACT_KW` list (replaced by contextual impact model)
- `CACHE_KEY_SECTOR` (replaced by unified aggregation)

### 4.4 Consumer Migration

**Signal engine** (`signal_engine.py:694–719`): Currently calls `get_news_sentiment_score()`. Must migrate to read `NewsAnalysis.sentiment` + `NewsAnalysis.confidence` from canonical model. The ±8 adjustment logic can survive, but it should operate on **relevance-weighted sentiment** for the specific index being traded, not a global score.

**Master signal engine** (`master_signal_engine.py:2008–2056`): Currently calls `get_news_intelligence()`. Must migrate to read `NewsEvent` + `NewsArticle` canonical data. The macro-news signal logic can survive but should use `event_type`, `india_relevance`, and `impact` fields rather than raw sentiment score.

**Execution engine** (`execution_engine.py:187–235`): Currently queries `MarketNews` DB model. Must migrate to query `NewsArticle` canonical model. The `detect_news_impact()` logic should read `impact`, `event_type`, and `freshness` from the canonical model.

**Alert engine** (`alert_engine.py:254–291`): Same as execution engine — read from canonical model.

**CAI pipeline** (`cai/evidence.py:198–212`): Currently queries `MarketNews`. Must migrate to canonical model with full article text and analysis version.

**Telegram service**: Rebuild news section using `NewsArticle` canonical model; remove broken `fetch_news` import.

---

## 5. Source Strategy

### 5.1 Current Source Audit

Current `RSS_FEEDS` (10 sources) all serve Indian financial markets. The audit confirmed these are the live sources used by `news_engine`. `fetch_and_save_news()` uses a different 8-source set including Reuters.

### 5.2 Proposed Source Tiers

**Tier 1 — Indian Market Data (highest priority)**
- Economic Times Markets, MoneyControl, Business Standard, Financial Express, NDTV Profit, CNBC TV18, The Hindu Business
- These are the current feeds. They provide real-time Indian market context.
- Characteristic: `india_market_relevance = HIGH`, latency low, availability moderate.

**Tier 2 — Indian Business & Economic**
- The Hindu (general), LiveMint
- Broader Indian economic coverage.
- Characteristic: `india_relevance = HIGH`, but `market_relevance` varies.

**Tier 3 — Global Macro**
- Currently only via indirect coverage in Tier 1/2 feeds.
- Recommended addition: Reuters Business (`reuters.com/rssFeed/businessNews`) — already in `fetch_and_save_news` list.
- Characteristic: `global_macro_relevance = HIGH`, `india_relevance` varies (Fed → medium, US markets → medium).

**Tier 4 — Geopolitical / Specialized**
- No dedicated geopolitical feed currently.
- Current system catches these via keyword matching in Tier 1–3 articles.
- Characteristic: `india_relevance` depends on event. "Israel" article may have LOW India relevance despite geopolitical significance.

### 5.3 Source Characteristics That Matter

| Characteristic | Why It Matters | How to Measure |
|----------------|---------------|----------------|
| Reliability | Trustworthy reporting = higher confidence | Historical accuracy vs ground truth |
| Publication timestamp | Freshness of original report | `source_published_at` precision |
| Latency | How quickly feed reflects events | `fetched_at - source_published_at` p95 |
| Duplication | Same event across multiple feeds = same event | Content hash / headline similarity |
| Credibility | Source reputation affects confidence | Tier assignment |
| Market relevance | Does this source cover market-moving news? | Ratio of market-relevant articles |
| Availability | Consistent uptime = reliable pipeline | `availability_pct` over 30 days |

### 5.4 Source Recommendations

**Keep current Tier 1/2 sources.** They are free, reliable enough, and cover Indian markets adequately.

**Add Reuters** (already in `fetch_and_save_news` list) as Tier 3 for global macro. This is the same URL already referenced in the orphaned pipeline — no new provider needed.

**Do NOT add paid providers** unless the product owner explicitly approves a budget. The existing public RSS architecture is sufficient for the design target.

**Geopolitical coverage** should be achieved by monitoring the global macro feeds for keywords (war, sanctions, conflict) rather than adding a separate geopolitical feed.

### 5.5 Source Metadata Model

Each source gets metadata stored alongside the feed configuration:
- `tier`: 1/2/3/4
- `india_market_focus`: boolean
- `global_macro_focus`: boolean
- `geopolitical_focus`: boolean
- `reliability_score`: float (0–1, initially 0.5, adjusted by observation)
- `latency_p95_seconds`: observed
- `availability_pct_30d`: observed
- `failure_count_consecutive`: current streak
- `last_successful_fetch`: timestamp
- `rate_limit_headers`: observed (for respectful fetching)

---

## 6. Timestamp Model

### 6.1 Problem Statement

The forensic audit established that `MarketNews` has only `published_dt` and that `_parse_dt()` falls back to `timezone.now()` when no RSS timestamp exists. This means **stale articles appear as "just now"** and **temporal audit is impossible**.

### 6.2 Timestamp Fields

| Field | Mandatory | Description | Timezone | Precision |
|-------|-----------|-------------|----------|-----------|
| `event_time` | **Mandatory** | When the real-world event occurred or was announced | UTC | Minute |
| `source_published_at` | **Mandatory** | When the source article claims to be published | UTC (normalized from source tz) | Second |
| `source_updated_at` | Optional | When the source last updated the article | UTC | Second |
| `first_seen_at` | **Mandatory** | When our system first encountered this article | UTC | Second |
| `fetched_at` | **Mandatory** | When our HTTP client received the RSS response | UTC | Second |
| `stored_at` | **Mandatory** | When the article was persisted to DB | UTC | Second |
| `analyzed_at` | **Mandatory** | When classification/relevance was computed | UTC | Second |
| `displayed_at` | Optional | When the article was rendered in UI (for audit) | UTC | Second |
| `updated_at` | Optional | When the article's analysis was recomputed (e.g., after dedup resolution) | UTC | Second |

### 6.3 Timezone Standard

**All internal storage uses UTC.** Display converts to IST (Asia/Kolkata, UTC+5:30) for the Indian market audience.

**Rationale:** UTC is unambiguous, avoids DST issues, and aligns with the global market data convention. IST conversion is purely presentational.

**Source timezone handling:**
- RSS `published_parsed` and `updated_parsed` are parsed by `feedparser` into UTC-aware datetimes.
- If a source reports a local time without timezone, the system must **not assume IST**. Instead, it stores `source_tz` as a separate field and flags the timestamp as `timezone_unresolved`.
- If `source_tz` cannot be determined, `source_published_at` is stored as `NULL` with `timezone_unresolved = True`. The `event_time` may still be extracted from article text.

### 6.4 Handling Missing Timestamps

**Critical rule:** Never replace missing publication timestamps with "now".

If `source_published_at` is unavailable:
- Set `source_published_at = NULL`
- Set `timezone_unresolved = True`
- `event_time` may be extracted from article text if determinable (e.g., "RBI decision announced at 10:00 AM IST on Sept 21")
- The article is still stored and displayed, but flagged as `timestamp_quality: UNCERTAIN`

### 6.5 Handling Updated Articles

If `source_updated_at > source_published_at`:
- The article was revised after initial publication.
- Store the original `source_published_at` and the `source_updated_at`.
- `analyzed_at` is updated to reflect re-analysis.
- `updated_at` records when our system re-processed it.

### 6.6 Handling Delayed Articles

If `fetched_at - source_published_at > threshold` (e.g., 6 hours):
- The article is **late**.
- `freshness` is computed accordingly (see Section 13).
- The article is still valid but its market impact window may have closed.

### 6.7 Precision Standards

| Timestamp | Precision | Rationale |
|-----------|-----------|-----------|
| `event_time` | Minute | Most events are announced at a specific time; seconds rarely matter |
| `source_published_at` | Second | RSS feeds typically provide second-level precision |
| `first_seen_at` | Second | Needed for latency measurement |
| `fetched_at` | Second | Needed for pipeline timing audit |
| `stored_at` | Second | Needed for dedup race condition detection |
| `analyzed_at` | Second | Needed for versioning |

### 6.8 Missing Publication Timestamp Preservation

If no timestamp is determinable:
```
source_published_at: NULL
timezone_unresolved: True
timestamp_quality: UNCERTAIN
event_time: NULL (unless extractable from text)
```

The article is stored with full metadata about its uncertainty. UI displays "timestamp unknown" or "source time unresolved" rather than fabricating a time.

---

## 7. News Event Identity & Deduplication

### 7.1 Identity Model

Each article gets a canonical identity through the `NewsEvent` entity:

**`NewsEvent`** represents a real-world occurrence:
- `event_id` (UUID, canonical)
- `event_summary` (human-readable, e.g., "RBI monetary policy decision September 2026")
- `event_type` (POLICY, EARNINGS, MACRO_DATA, GEOPOLITICAL, REGULATION, COMPANY, MARKET_DATA)
- `event_actors` (list: RBI, NIFTY, TCS, etc.)
- `event_timestamp` (when the event occurred)
- `event_source` (which source first reported it)
- `created_at` (when we first identified this event)
- `updated_at` (when we refined the event)

**`NewsArticle`** represents a specific report of an event:
- `article_id` (UUID)
- `event_id` (FK to NewsEvent)
- `source_id` (FK to Source)
- `raw_id` (source-specific ID)
- `title_raw`, `content_raw`, `summary`
- `source_published_at`, `source_updated_at`
- `canonical_url`
- All per-dimension fields (sentiment, relevance, impact, confidence, horizon)

### 7.2 Deduplication Signals

The system must recognize these cases:

| Case | Description | Dedup Method |
|------|-------------|--------------|
| Same article, single feed | Article appears once | URL match |
| Same article, multiple feeds | Syndicated article | Canonical URL OR fuzzy headline match |
| Updated article | Same article revised | Same URL, `source_updated_at` differs |
| Syndicated article | Same story, different outlet | Fuzzy headline + content similarity |
| Same event, different reporting | Different outlets covering the same event | Event fingerprint match |

### 7.3 Dedup Mechanisms

**Primary key: canonical URL** — if the URL matches exactly, it's the same article.

**Secondary: headline fingerprint** — normalized headline (lowercase, strip punctuation, remove stop words) → MinHash/LSH similarity. Threshold: ≥0.85 similarity = same article.

**Tertiary: content hash** — SHA-256 of normalized content body. If URLs differ but content hash matches (≥0.9 similarity), it's the same article from a different outlet.

**Quaternary: event fingerprint** — for same-event-different-reporting, extract key entities (actors, dates, numbers) and compute event fingerprint. If event fingerprint matches an existing event, link to it.

### 7.4 Update Handling

When an article's `source_updated_at` is newer than its stored `source_published_at`:
- Update `content_raw`, `summary` if changed.
- Update `analyzed_at` to trigger re-classification.
- Preserve original analysis in `NewsAnalysis` version history.
- Flag `article_modified = True`.

### 7.5 Uncertainty Preservation

If dedup confidence is below threshold (e.g., 0.7):
- Create a **separate** `NewsEvent`.
- Link both articles to their respective events.
- Flag both with `dedup_confidence: LOW`.
- Do NOT merge uncertain articles into one event.

---

## 8. Market Relevance Model

### 8.1 Conceptual Design

Relevance is **not** a single boolean. It's a multi-dimensional mapping:

```
NewsArticle
  ├── global_relevance: float [0.0, 1.0]
  ├── india_relevance: float [0.0, 1.0]
  ├── index_relevance: map {NIFTY: float, SENSEX: float, BANKNIFTY: float, NONE: float}
  ├── sector_relevance: map {SECTOR_NAME: float, ...}
  └── stock_relevance: map {STOCK_TICKER: float, ...}
```

Each float represents the **confidence-weighted evidence** that the article affects that dimension.

### 8.2 Evidence-Based Mapping

Relevance is determined by **evidence**, not just keyword presence:

**Evidence types:**
1. **Named entity** — Article explicitly names a company, sector, index, or commodity.
2. **Contextual association** — Article discusses a topic known to affect a specific market (e.g., "crude oil prices" → OIL_GAS sector, NIFTY via inflation).
3. **Causal linkage** — Article describes a mechanism (e.g., "RBI repo rate decision affects bank lending rates").
4. **Indirect/weak association** — Article mentions a topic with known but weak market correlation.

**Example evaluation:**

Article: "Israel tourism in Dharamkot"
- `global_relevance`: 0.3 (geopolitical context)
- `india_relevance`: 0.1 (localized to Himachal tourism, not market-moving)
- `index_relevance`: {NIFTY: 0.05, SENSEX: 0.05, BANKNIFTY: 0.0, NONE: 0.85}
- `sector_relevance`: {TOURISM: 0.3, TRAVEL: 0.2}
- `stock_relevance`: {HINDUAN_TOURISM: 0.15} (if mentioned)

Article: "RBI monetary policy decision"
- `global_relevance`: 0.7 (global markets watch RBI)
- `india_relevance`: 0.95
- `index_relevance`: {NIFTY: 0.9, SENSEX: 0.85, BANKNIFTY: 0.95, NONE: 0.05}
- `sector_relevance`: {BANKING: 0.9, FINANCIAL_SERVICES: 0.85, REALTY: 0.4, AUTO: 0.3}
- `stock_relevance`: {HDFC_BANK: 0.7, ICICI_BANK: 0.7, SBIN: 0.65, ...}

### 8.3 Key Design Principle

**"AI" does not automatically mean IT sector.** An article about "AI regulation" may affect TECH/GOVERNMENT globally but have LOW India relevance unless it names Indian companies. An article about "AI chip demand" may affect IT sector if it mentions TCS/Infosys.

**The system must require evidence for every relevance mapping.** A relevance score of 0.0 means "no evidence of relevance." A score > 0.5 requires named entities or explicit causal linkage.

### 8.4 Relevance Computation Stages

1. **Entity extraction** — Identify companies, sectors, indices, commodities mentioned.
2. **Named-entity relevance** — If "TCS" is mentioned, IT sector relevance ≥ 0.8, NIFTY relevance ≥ 0.7, STOCK_TCS ≥ 0.9.
3. **Topic relevance** — If topic is "RBI policy" without specific company, BANKING sector ≥ 0.8, NIFTY ≥ 0.7.
4. **Indirect relevance** — If topic is "crude oil" without Indian company mention, OIL_GAS sector ≥ 0.5, NIFTY ≥ 0.3 (via inflation channel).
5. **Relevance decay** — If no named entities and topic is generic ("global markets"), India relevance stays low (≤ 0.2).

---

## 9. Sentiment Model

### 9.1 Current System Weaknesses

The current `_score()` keyword system has documented weaknesses:
- **No negation handling** — "no rate cut" scores as bullish because "rate cut" is in BULLISH_KW.
- **Phrase matching via substring** — "rate cut" matches inside "rate cuts are coming".
- **Geopolitical keywords cause false sentiment** — "war" is in BEARISH_KW, but a news article about "war" could be about defense stocks (bullish for defense sector).
- **No context awareness** — "surge" is bullish for markets but could describe inflation (bearish).
- **No confidence estimation** — returns a single score with no uncertainty measure.

### 9.2 Sentiment Representation

```
NewsAnalysis
  ├── sentiment_label: enum {BULLISH, BEARISH, NEUTRAL, MIXED}
  ├── sentiment_score: float [-1.0, 1.0]  (-1 = fully bearish, +1 = fully bullish)
  ├── sentiment_confidence: float [0.0, 1.0]
  ├── sentiment_evidence: list of {keyword, weight, direction}
  ├── analysis_version: string (e.g., "v1.2-keyword-20260921")
  ├── sentiment_model: enum {RULES, HYBRID, LLM}
  └── event_sentiment_aggregate: float [-1.0, 1.0]  (aggregate across all articles for this event)
```

### 9.3 Architecture Comparison

| Approach | Latency | Cost | Explainability | Failure Mode | Reliability |
|----------|---------|------|----------------|--------------|-------------|
| **Deterministic rules** (current) | ~1ms | Free | High (keyword visible) | Context-blind, false positives | Medium |
| **ML classifier** | ~10ms | Low (once trained) | Medium (feature attribution) | Needs training data, concept drift | Medium-High |
| **LLM** | ~2-10s | Moderate | Low (black box) | Rate limits, hallucination | Medium |
| **Hybrid** | ~50ms-2s | Low-moderate | High (rules + LLM override) | Complex orchestration | High |

### 9.4 Recommendation: Hybrid Architecture

**Primary: Deterministic rules** (evolved from current `_score()`).
- Fast, free, explainable.
- Used for all articles.
- Produces initial `sentiment_label`, `sentiment_score`, `sentiment_confidence`.
- Confidence is derived from keyword density and match quality.

**Secondary: LLM fallback** for edge cases.
- Triggered when: confidence < threshold, sentiment is MIXED, or article is high-impact.
- Used to resolve ambiguity (e.g., "The market surged but concerns remain" → MIXED).
- LLM output overrides or refines the rule-based output.
- LLM calls are cached and rate-limited.

**NOT recommended:** Pure LLM sentiment analysis for every article. Latency (2-10s per article) is incompatible with the 3-minute refresh cycle and would create a bottleneck.

**NOT recommended:** Pure ML without rules. ML needs training data that doesn't exist yet, and concept drift in financial language is high.

### 9.5 Negation and Context Handling

The hybrid model must handle:
- **Negation**: "no rate cut", "not bullish", "failed to meet estimates"
- **Concession**: "surged but concerns remain", "gains offset by losses elsewhere"
- **Conditional**: "if RBI cuts rates, markets could rally"
- **Attribution**: "analysts expect bullish growth" (sentiment belongs to analysts, not the market)

These are handled by LLM fallback and by enhanced rule patterns (negation window: 3 words before keyword).

### 9.6 Event-Level Sentiment Aggregation

When multiple articles report the same event:
- Aggregate sentiment scores weighted by source reliability and article confidence.
- Label: majority vote with confidence threshold.
- If articles disagree significantly → `sentiment_label = MIXED`.

---

## 10. Impact Model

### 10.1 Core Principle

**IMPACT ≠ SENTIMENT ≠ TRADING SIGNAL.**

These are three separate concepts:

| Concept | Question | Example |
|---------|----------|---------|
| **Sentiment** | How does the article frame the topic? | "RBI holds rates" → neutral-to-bearish for rate-cut hopefuls |
| **Impact** | How significant could the effect be? | RBI policy decision → HIGH impact regardless of direction |
| **Trading Signal** | What action should the trader take? | Signal engine combines impact + sentiment + OI + VIX → BUY PE |

### 10.2 Impact Dimensions

```
NewsArticle
  ├── impact_level: enum {LOW, MEDIUM, HIGH, CRITICAL}
  ├── impact_score: float [0.0, 1.0]  (magnitude, direction-agnostic)
  ├── impact_confidence: float [0.0, 1.0]
  ├── impact_evidence: list of {factor, weight, value}
  └── impact_breadth: enum {LOCALIZED, SECTOR, INDEX, MARKET_WIDE, GLOBAL}
```

### 10.3 Impact Factors

What contributes to impact (each is a separate evidence input):

| Factor | Description | Example |
|--------|-------------|---------|
| **Market relevance** | Does this affect any market? | RBI policy = HIGH |
| **Event type** | Category of event | POLICY > COMPANY_EVENT > LOCAL_NEWS |
| **Magnitude** | Scale of the event | Repo rate change 50bps > 25bps |
| **Affected assets** | How many assets are affected | NIFTY-wide > single stock |
| **Breadth** | Scope of impact | Market-wide > sector > company |
| **Freshness** | How recent is the information | Breaking news > 1-day-old news |
| **Historical importance** | How significant is this event type historically | FOMC meeting > company earnings |
| **Confidence** | How confident is the classification | Confirmed RBI statement > rumor |

### 10.4 Impact ≠ Sentiment Examples

| Article | Sentiment | Impact |
|---------|-----------|--------|
| "RBI holds repo rate unchanged" | NEUTRAL (no directional bias) | HIGH (market-moving event) |
| "TCS Q3 profits beat estimates by 2%" | BULLISH (for TCS) | MEDIUM (single company) |
| "War tensions escalate in Middle East" | BEARISH (market fear) | HIGH (global, oil, defense) |
| "Local temple festival in Tamil Nadu" | NEUTRAL | LOW (local, not market-moving) |
| "Crude oil prices surge 5% on OPEC cut" | BEARISH (for India as oil importer) | HIGH (inflation, current account) |
| "Startup launches new app" | NEUTRAL | VERY LOW (no market relevance) |

### 10.5 Impact and Trading Signal Boundary

**Impact does not directly translate to BUY CE / BUY PE.**

The signal engine uses impact as **one input among many** (alongside OI, VIX, PCR, technical levels, event risk). A HIGH-impact bearish news event might result in the signal engine generating a SELL signal or blocking a BUY — but this decision is made by the signal engine's multi-factor logic, not by the news system alone.

**The news system provides context. The signal engine decides action.**

### 10.6 Impact Calibration

Impact levels are calibrated by:
- **Affected market scope**: LOCALIZED < SECTOR < INDEX < MARKET_WIDE < GLOBAL
- **Event type severity**: REGULATORY/POLICY > MACRO_DATA > COMPANY_EVENT > GENERAL_NEWS
- **Historical precedent**: Events with known market-moving history get higher baseline impact.

---

## 11. Confidence Model

### 11.1 Per-Dimension Confidence

Each dimension has its own confidence:

```
NewsAnalysis
  ├── sentiment_confidence: float [0.0, 1.0]
  ├── relevance_confidence: float [0.0, 1.0]
  ├── impact_confidence: float [0.0, 1.0]
  ├── entity_confidence: float [0.0, 1.0]
  ├── dedup_confidence: float [0.0, 1.0]
  └── overall_confidence: float [0.0, 1.0]  (weighted composite)
```

### 11.2 Confidence Derivation

| Dimension | High Confidence When | Low Confidence When |
|-----------|---------------------|---------------------|
| Sentiment | Clear keyword match, no negation, no ambiguity | Mixed language, concession, conditional |
| Relevance | Named entities present, explicit causal linkage | Generic topic, no specific market connection |
| Impact | Event type is well-known, magnitude is clear, breadth is documented | Event is novel, magnitude unclear, scope uncertain |
| Entity | Company/sector explicitly named | Implied via topic only |
| Dedup | Exact URL match or high headline similarity | Fuzzy match only, partial content overlap |

### 11.3 Overall Confidence

`overall_confidence = weighted_average(sentiment_conf, relevance_conf, impact_conf, entity_conf)`

Weights should be tuned by product owner. A reasonable starting point: sentiment 0.25, relevance 0.30, impact 0.25, entity 0.20.

### 11.4 Low-Confidence Handling

Articles with `overall_confidence < 0.3`:
- Still stored and displayed.
- Flagged with `confidence: LOW` in UI.
- Excluded from Market Mood calculation (or weighted minimally).
- Flagged for human review or LLM fallback.

---

## 12. Time Horizon

### 12.1 Conceptual Design

Every event is classified by how long its market relevance persists:

```
NewsArticle
  └── time_horizon: enum {BREAKING, INTRADAY, SHORT_TERM, MEDIUM_TERM, LONG_TERM, STRUCTURAL}
```

### 12.2 Horizon Mapping by Event Type

| Event Type | Typical Horizon | Notes |
|------------|----------------|-------|
| BREAKING NEWS | Minutes | Circuit breakers, emergency announcements |
| EARNINGS | 1–3 days | Results reaction, then fade |
| MACRO_DATA (CPI, GDP, IIP) | 1–2 weeks | Initial reaction, then digestion |
| RBI POLICY | 1–3 months | Rate trajectory, not just the decision |
| FED POLICY | 1–6 months | Rate path, global liquidity |
| GEOPOLITICAL | Days to months | Depends on escalation/de-escalation |
| REGULATION | 1–6 months | Implementation timeline |
| COMPANY EVENTS (M&A, management) | 1–4 weeks | Deal progression |
| COMMODITY SHOCKS | 1–4 weeks | Supply-demand rebalancing |
| STRUCTURAL (demographic, climate) | Years | Long-term context, not trading |

### 12.3 Horizon Determination

Horizon is determined by `event_type` and `magnitude`:
- A major RBI policy shift (50bps) → MEDIUM_TERM (1–3 months).
- A routine RBI statement → INTRADAY to SHORT_TERM.
- A surprise RBI emergency meeting → BREAKING.

**The system does NOT hard-code horizons as fixed values.** Instead, `event_type` provides a base horizon that is adjusted by `magnitude` and `surprise_factor`.

### 12.4 Horizon and UI Ordering

- BREAKING events appear at the top of the news feed regardless of timestamp.
- INTRADAY events are highlighted in the "current context" section.
- LONG_TERM/STRUCTURAL events appear in a "context" panel, not in the breaking feed.
- As an event ages past its horizon, it moves from "current" to "historical" and its impact on Market Mood diminishes.

---

## 13. Freshness Model

### 13.1 Freshness Concept

Freshness is distinct from timestamp. An article can be timestamp-accurate but stale in market relevance.

```
NewsArticle
  ├── freshness_status: enum {FRESH, CURRENT, AGING, STALE, EXPIRED}
  ├── freshness_score: float [0.0, 1.0]  (1 = brand new, 0 = fully stale)
  └── freshness_window_minutes: int  (how long this article is "current")
```

### 13.2 Freshness by Time Horizon

| Time Horizon | Freshness Window | FRESH → STALE |
|-------------|-----------------|---------------|
| BREAKING | 0–30 min | 30 min |
| INTRADAY | 0–4 hours | 4 hours |
| SHORT_TERM | 0–24 hours | 24 hours |
| MEDIUM_TERM | 0–1 week | 1 week |
| LONG_TERM | 0–1 month | 1 month |
| STRUCTURAL | Indefinite | N/A |

### 13.3 Freshness and UI Behavior

| Freshness | UI Behavior |
|-----------|-------------|
| FRESH (< 15 min) | Highlighted, elevated in ordering, may trigger alert |
| CURRENT (< freshness_window) | Normal ordering, included in Market Mood |
| AGING (> freshness_window but < 2x) | Grayed out, excluded from Market Mood, still searchable |
| STALE (> 2x freshness_window) | Moved to historical archive, excluded from real-time UI |
| EXPIRED (> 2x horizon) | Archived, available only for research |

### 13.4 Freshness and Market Mood

Market Mood must **only** include articles with `freshness_status ∈ {FRESH, CURRENT}`. Including stale articles distorts the mood gauge because old news no longer affects current trading.

---

## 14. Historical Retention

### 14.1 Retention Strategy

| Data | Retention Period | Rationale |
|------|-----------------|-----------|
| Raw article text | 1 year | Full-text search, research, legal |
| NewsArticle + NewsEvent | 2 years | Event study, reaction analysis |
| NewsAnalysis (sentiment, relevance, impact) | 2 years | Model versioning, research |
| NewsMarketReaction | 2 years | Reaction study, signal validation |
| NewsMarketMapping | 2 years | Relevance model training |
| Aggregated daily mood | 5 years | Long-term trend analysis |
| Archived/stale articles | 5+ years (compressed) | Historical context, rare queries |

### 14.2 Archive Strategy

Articles older than their freshness window + 1 week are moved to an **archive** partition. Archive data is:
- Not served by the real-time UI.
- Available via research API.
- Compressed for storage efficiency.
- Retained for event study and backtesting.

### 14.3 Research Use Cases

The retention strategy enables:
- "What happened to NIFTY 1h after an RBI policy announcement in the last 2 years?"
- "How does NIFTY react to FOMC decisions vs RBI decisions?"
- "What is the average 1-day move after a HIGH-impact geopolitical event?"
- "Does our sentiment model correlate with actual market moves?"

**Important:** Historical correlation does NOT guarantee future profitability. Research findings are used to validate and refine models, not to make trading claims.

### 14.4 Data Lifecycle

```
FRESH (0–30 min) → CURRENT (30 min–4h) → AGING (4h–1 week) → STALE (1 week–1 month) → ARCHIVE (1 month–2 years) → PURGE (2+ years)
```

Purge is configurable and requires explicit product-owner approval.

---

## 15. Market Reaction Model

### 15.1 Conceptual Design

Market reaction connects a `NewsEvent` to observed market movements:

```
NewsMarketReaction
  ├── event_id (FK to NewsEvent)
  ├── index (NIFTY, SENSEX, BANKNIFTY)
  ├── window (5m, 15m, 30m, 1h, EOD, next_day)
  ├── price_change_pct: float
  ├── direction: enum {UP, DOWN, FLAT}
  ├── volatility_change: float
  ├── volume_change_pct: float
  ├── measured_at: timestamp
  └── data_source: enum (realtime_feed, historical_db)
```

### 15.2 Reaction Windows

| Window | Purpose | Data Source |
|--------|---------|-------------|
| 5m | Immediate shock | Real-time feed |
| 15m | Initial reaction | Real-time feed |
| 30m | Short-term digestion | Real-time feed |
| 1h | Intraday reaction | Real-time feed |
| EOD | Full-day reaction | Historical DB (end-of-day) |
| next_day | Overnight/next-session | Historical DB |

### 15.3 Data Requirements

To compute reaction reliably, the system needs:
1. **Index OHLCV data** at the required granularity (1-min bars for intraday windows, daily for EOD/next_day).
2. **News event timestamp** precise to minute (`event_time`).
3. **Baseline price** at the moment before news impact (typically the last close before `event_time` or the last intraday bar before `event_time`).
4. **Volume data** to distinguish genuine moves from thin-volume noise.

### 15.4 Reaction Calculation

```
reaction_pct = (price_at_event_time + window - price_at_event_time) / price_at_event_time * 100
```

Where `price_at_event_time` is the close of the bar ending at `event_time`.

### 15.5 Reaction Study Applications

- "Average NIFTY 1h reaction after HIGH-impact RBI events: -0.3% ± 0.5%"
- "70% of MEDIUM-impact geopolitical events show >0.5% move within 30 min"
- "BANKNIFTY reacts more strongly to RBI policy than NIFTY"

**No trading claims are made from reaction data.** Reaction data validates whether the news system correctly identifies market-relevant events, not whether trading on news is profitable.

---

## 16. Event Study / Research Capability

### 16.1 Research Framework

The canonical database supports:

**Event studies:**
- Select all `NewsEvent` of type `EVENT_TYPE` with `impact_level ≥ LEVEL` in date range.
- Compute average/index/market reaction across windows.
- Compute distribution (mean, median, std dev, percentiles).

**Historical news analysis:**
- "How has RBI policy sentiment trended over 2 years?"
- "What fraction of NIFTY-relevant news is BULLISH vs BEARISH?"

**Reaction distribution:**
- Histogram of 1h NIFTY moves after HIGH-impact events.
- Comparison between event types (policy vs earnings vs geopolitical).

**Sector reaction:**
- "How does BANKNIFTY react to RBI events vs how NIFTY reacts?"

**Signal validation:**
- "When our signal engine says 'BUY PE after bearish news', what is the actual win rate?"
- Compare signal outcomes against news sentiment and reaction data.

### 16.2 Backtesting Research

The historical database enables research that feeds into signal engine validation:
- "Does the signal engine's news adjustment (±8 pts) improve or degrade signal accuracy?"
- "What is the correlation between news confidence and actual market reaction?"

**No claim of profitability.** Research findings inform model refinement and risk management. They do not constitute trading advice or performance guarantees.

### 16.3 Data Requirements for Research

- Complete `NewsEvent` + `NewsArticle` history (2+ years).
- Complete `NewsMarketReaction` data (requires market data backfill).
- Signal engine output history (already stored in `TradeSignal` model).
- Market OHLCV data (already stored in `MarketRecord` model).

---

## 17. UI Design

### 17.1 Design Principles

Based on the forensic audit (existing `news_page.html` ~1416 lines) and Phase-2 architecture:

1. **Relevance-first ordering**: Breaking market-relevant news at top, not chronological.
2. **Dimension visibility**: Each article shows relevance, impact, freshness, confidence — not just sentiment.
3. **Context over headlines**: Traders need to know "which index/sector is affected" at a glance.
4. **Market mood from relevant data**: Mood gauge uses relevance-weighted sentiment, not raw counts.

### 17.2 Recommended UI Sections

#### Section A: Breaking News Ticker
- **What**: Top-priority breaking events with HIGH impact and FRESH status.
- **Why**: Traders need immediate awareness of market-moving events.
- **Data**: `NewsArticle` where `impact_level ∈ {HIGH, CRITICAL}` AND `freshness_status = FRESH`.
- **Refresh**: Real-time push (WebSocket) or 30s polling.

#### Section B: Market News Feed
- **What**: Full news feed, ordered by (relevance × freshness × impact).
- **Why**: Comprehensive view of all market-relevant news.
- **Data**: `NewsArticle` filtered by `freshness_status ∈ {FRESH, CURRENT}`, ordered by composite score.
- **Filters**: Index (NIFTY/SENSEX/BANKNIFTY), sector, impact level, sentiment, time horizon.
- **Refresh**: 30–60s polling.

#### Section C: Market Mood Gauge
- **What**: Overall market mood, computed from relevance-weighted sentiment.
- **Why**: Traders need a quick read on market direction from news.
- **Data**: Weighted average of `sentiment_score` × `india_relevance` × `impact_score` × `confidence` for all FRESH/CURRENT articles.
- **Refresh**: 60s.

#### Section D: Index/Sector Impact Panel
- **What**: Per-index and per-sector impact summary.
- **Why**: Traders need to know which specific index/sector is affected.
- **Data**: Aggregation of `NewsArticle` by `index_relevance` and `sector_relevance`.
- **Refresh**: 60s.

#### Section E: Event Timeline
- **What**: Chronological timeline of news events with impact levels.
- **Why**: Historical context and trend identification.
- **Data**: `NewsEvent` timeline, grouped by event type.
- **Refresh**: 5min.

#### Section F: Freshness & Confidence Indicators
- **What**: Visual indicators per article (freshness badge, confidence bar).
- **Why**: Traders need to know how reliable and recent each piece of information is.
- **Data**: `freshness_status`, `overall_confidence` from canonical model.

#### Section G: Historical Context Panel
- **What**: "How did the market react to similar events in the past?"
- **Why**: Provides research-backed context for current events.
- **Data**: `NewsMarketReaction` aggregated by event type.
- **Refresh**: On-demand (not real-time).

### 17.3 Component Data Sources

| Component | Data Source | Refresh |
|-----------|-------------|---------|
| Breaking Ticker | `NewsArticle` (impact ≥ HIGH, fresh) | 30s |
| News Feed | `NewsArticle` (fresh/current) | 60s |
| Mood Gauge | Aggregated `NewsAnalysis` | 60s |
| Index/Sector Panel | Aggregated `NewsMarketMapping` | 60s |
| Event Timeline | `NewsEvent` | 5min |
| Freshness Indicators | `NewsArticle.freshness_status` | 60s |
| Historical Context | `NewsMarketReaction` | On-demand |

### 17.4 Market Mood Redesign

The current mood gauge counts BULLISH/BEARISH/NEUTRAL articles and maps to a 0–100 score. This is distorted by irrelevant articles.

**Proposed mood formula:**
```
mood_score = Σ (sentiment_score × india_relevance × impact_score × confidence) / Σ (india_relevance × impact_score × confidence)
```

Where the sum is over all articles with `freshness_status ∈ {FRESH, CURRENT}` and `india_relevance ≥ 0.1`.

This ensures:
- Irrelevant articles ("local temple festival") have near-zero weight.
- HIGH-impact articles with HIGH relevance dominate the mood.
- Low-confidence articles contribute minimally.
- Stale articles are excluded entirely.

---

## 18. Market Mood — Detailed Design

### 18.1 Current Problem

Current `_compute_sentiment()` (L540) uses only top 25 articles regardless of relevance. An article about "Israel tourism" counts the same as "RBI policy decision" in the mood calculation. This distorts the gauge.

### 18.2 Proposed Mood Calculation

```
mood_score = 50 + weighted_average(sentiment_score × relevance_weight × impact_weight × confidence_weight) × 5
```

Where:
- `sentiment_score ∈ [-1.0, 1.0]`
- `relevance_weight = india_relevance` (or index-specific relevance if filtering by index)
- `impact_weight = impact_score` (normalized 0–1)
- `confidence_weight = overall_confidence`

Label mapping (same as current):
- ≥ 70 → BULLISH
- ≥ 57 → MILDLY BULLISH
- ≥ 43 → NEUTRAL
- ≥ 30 → MILDLY BEARISH
- < 30 → BEARISH

### 18.3 Mood Components Displayed

Instead of just "Bull: 2, Bear: 4, Neutral: 19", the UI should show:
- Mood score (0–100) with label
- **Relevance-weighted** bull/bear/neutral counts
- Top contributing events (which news is driving the mood)
- Confidence in mood (how many high-confidence articles contributed)
- Freshness status (how many articles are FRESH vs AGING)

### 18.4 Mood and Stale Data

Articles past their freshness window are **excluded from mood calculation entirely**. Including stale news creates a mood that reflects yesterday's events, not today's trading environment.

---

## 19. Sector Mood

### 19.1 Current Problem

Current `_sectors()` uses simple keyword matching: "AI" → IT sector. This produces false attribution. An article about "AI regulation" mentioning AI in a general context gets attributed to IT without evidence of Indian IT company involvement.

### 19.2 Proposed Sector Model

```
NewsArticle
  └── sector_relevance: map {SECTOR_NAME: {score: float, confidence: float, evidence: list}}
```

### 19.3 Sector Attribution Rules

**High confidence** (score ≥ 0.7):
- Article explicitly names a company in the sector (e.g., "TCS" → IT).
- Article explicitly names the sector (e.g., "banking sector stocks" → BANKING).

**Medium confidence** (0.3–0.7):
- Article discusses a topic with known sector linkage (e.g., "crude oil prices" → OIL_GAS).
- Article discusses a policy affecting a sector (e.g., "GST collection" → BANKING/FINANCIAL_SERVICES).

**Low confidence** (< 0.3):
- Topic mentions a sector keyword without specific evidence (e.g., "AI" without Indian company mention).
- These are **hints**, not attributions. They appear in a "possible sectors" field, not as definitive mapping.

### 19.4 Sector Mood Aggregation

```
sector_mood_score = Σ (sentiment_score × sector_confidence × impact_score × confidence) / Σ (sector_confidence × impact_score × confidence)
```

Only articles with `sector_confidence ≥ 0.3` contribute to sector mood. Low-confidence hints are excluded.

### 19.5 Sector Confidence Display

Each sector in the UI shows:
- Sector mood score and label
- Number of articles with HIGH confidence attribution
- Number of articles with LOW confidence hints (separately shown)
- Top contributing events

---

## 20. News → Trading Boundary

### 20.1 Architecture Principle

```
NEWS (facts)
  ↓
CONTEXT / EVIDENCE (news intelligence: relevance, impact, sentiment, confidence)
  ↓
SIGNAL ENGINE (multi-factor confirmation: OI, VIX, PCR, technicals, news context)
  ↓
RISK ENGINE (position sizing, loss limits, margin checks)
  ↓
EXECUTION (AutoTrade: paper/live orders)
```

### 20.2 What News Intelligence Provides

- **Context**: "There is HIGH-impact RBI policy news with BEARISH sentiment and HIGH confidence."
- **Relevance**: "This affects BANKNIFTY with 0.9 relevance."
- **Impact**: "Impact level is HIGH, expected horizon 1–3 months."
- **Market reaction** (historical): "Last 5 similar events saw NIFTY average -0.3% in 1h."

### 20.3 What News Intelligence Does NOT Provide

- **It does NOT say "BUY PE" or "BUY CE".**
- It does NOT make trading decisions.
- It does NOT execute orders.
- It does NOT determine position sizing.

### 20.4 Safe Integration Points

**Signal engine reads news context:**
- The signal engine uses `india_relevance`, `impact_level`, `sentiment_score`, `confidence`, and `time_horizon` as inputs.
- The ±8 point adjustment (current) can survive but should be **scaled by relevance**: `news_adj = sentiment_score × india_relevance × impact_score × 8`.
- If `india_relevance < 0.1`, news_adj = 0 regardless of sentiment (news is irrelevant to Indian markets).
- If `confidence < 0.3`, news_adj is halved (low-confidence news has reduced influence).

**AutoTrade reads news context:**
- AutoTrade uses `impact_level` and `freshness_status` as risk inputs.
- HIGH-impact breaking news could trigger `max_open_trades` reduction or `daily_loss_limit` tightening.
- AutoTrade never reads raw sentiment as a trading signal.

**Hard boundary:**
```
News Intelligence → provides CONTEXT
Signal Engine → combines context with OI/VIX/PCR/technicals → generates SIGNAL
AutoTrade → receives signal + risk parameters → executes
```

### 20.5 What Must NOT Happen

- News must NOT directly trigger BUY/SELL orders.
- News must NOT bypass the signal engine's multi-factor confirmation.
- News must NOT modify AutoTrade parameters without risk engine approval.
- News must NOT be the sole factor in any trading decision.

---

## 21. Failure Behavior

### 21.1 Failure Modes and System Behavior

| Failure | System Behavior | User Sees |
|---------|-----------------|-----------|
| **RSS feeds all fail** | `NewsOrchestrator` returns empty feed list; attempts DB fallback (articles stored in last 24h). `freshness_status` of fallback articles is AGING. | "News feeds temporarily unavailable. Showing recent archived articles." Mood gauge shows only archived data with confidence warning. |
| **Partial RSS failure** | Working feeds continue. Failed sources marked `failure_count++`. `availability_pct_30d` updated. | Mood gauge slightly less reliable. Source health indicator shows degraded. |
| **Timestamp missing** | Article stored with `source_published_at = NULL`, `timestamp_quality: UNCERTAIN`. `freshness_status` defaults to `CURRENT` with caveat. | "Timestamp unknown" badge on article. Article still displayed but not used for mood if confidence < threshold. |
| **Classifier fails** | Article stored with `sentiment_label = UNKNOWN`, `sentiment_confidence = 0.0`. LLM fallback triggered if enabled. | Article displayed with "Analysis pending" indicator. Excluded from mood calculation. |
| **LLM fails** | Rule-based fallback continues. `sentiment_model = RULES`. Confidence reduced. | No visible error. Article shows lower confidence badge. |
| **Redis fails** | Cache misses on every request. Each request triggers RSS fetch (if feeds available) or returns DB cache. Performance degrades. | "News data may be delayed" banner. UI still functional but slower. |
| **Database fails** | Ingestion pauses. UI serves stale cache if available. | "News system unavailable" banner. Existing cached data shown with staleness warning. |
| **Duplicate event** | Articles linked to same `NewsEvent`. Sentiment aggregated. Dedup confidence shown. | Article shows "Also reported by [sources]" link. No duplicate in feed. |
| **Stale cache** | `freshness_status` transitions from FRESH → AGING → STALE. Stale articles excluded from mood. | Articles grayed out. Mood gauge reflects only fresh data. |

### 21.2 Critical Distinction

**"NO NEWS" vs "NEWS SYSTEM FAILED"**

- **NO NEWS**: All feeds return no articles. No market-relevant news exists at this moment. UI shows empty feed with message "No market-relevant news at this time." Mood = NEUTRAL (50) with note "No news input — mood neutral by default."
- **NEWS SYSTEM FAILED**: Feeds error, DB unavailable, or classifier crashes. UI shows explicit error state: "News intelligence system is experiencing issues." Mood is **not displayed** or shows last-known mood with staleness warning. **Never silently convert a system failure into NEUTRAL market mood.**

### 21.3 Graceful Degradation

- If `news_engine` fails, the signal engine should **not** default to neutral without logging the failure. It should record `news_integration_status: FAILED` and continue with other factors.
- The UI should distinguish between "mood is neutral" and "we can't determine mood."
- Alerting: operational alerts should fire when feeds are down for >5 minutes, when cache is stale for >10 minutes, or when classification failure rate >10%.

---

## 22. Observability

### 22.1 Operational Metrics

| Metric | Type | Purpose | Alert Threshold |
|--------|------|---------|-----------------|
| `feed_success_rate` | Gauge (0–1) | Percentage of feeds successfully fetched in last cycle | < 0.7 for 3 cycles |
| `feed_latency_p95` | Gauge (seconds) | P95 fetch latency | > 30s |
| `articles_per_feed` | Histogram | Distribution of articles per feed | Drop >50% from baseline |
| `duplicate_rate` | Gauge (0–1) | Fraction of articles that are duplicates | > 0.3 (possible feed loop) |
| `classification_failure_rate` | Gauge (0–1) | Fraction of articles with UNKNOWN sentiment | > 0.1 |
| `cache_hit_rate` | Gauge (0–1) | Redis cache hit ratio | < 0.5 |
| `stale_data_ratio` | Gauge (0–1) | Fraction of articles past freshness window | > 0.2 |
| `timestamp_failure_rate` | Gauge (0–1) | Fraction of articles with missing/uncertain timestamps | > 0.1 |
| `sentiment_distribution` | Histogram | BULLISH/BEARISH/NEUTRAL/MIXED counts | Sudden shift >2σ |
| `high_impact_count` | Counter | Number of HIGH/CRITICAL impact articles per hour | Baseline + 3σ |
| `pipeline_cycle_duration` | Histogram | Time from fetch to storage | > 5 minutes |
| `event_creation_rate` | Counter | New events per hour | Baseline ±3σ |
| `dedup_confidence_distribution` | Histogram | Distribution of dedup confidence | Shift in low-confidence fraction |
| `consumer_read_errors` | Counter | Errors when signal engine/UI read from canonical model | > 0 |

### 22.2 Dashboard Recommendations

- **Feed health dashboard**: Per-source success rate, latency, failure count.
- **Pipeline health**: Articles fetched → normalized → analyzed → stored throughput.
- **Mood trend**: Mood score over time with freshness overlay.
- **Impact event log**: Timeline of HIGH/CRITICAL impact events with market reaction (when available).
- **Confidence trend**: Average confidence over time (degrading confidence = model drift).

### 22.3 Audit Logging

Every pipeline stage should log:
- `article_id`, `stage`, `timestamp`, `duration_ms`, `success`/`failure`, `output_summary`.
- This enables tracing why a specific article has a specific sentiment/relevance/impact classification.

---

## 23. Database Design

### 23.1 Canonical Schema Proposal

```
NewsSource
├── source_id (PK, UUID)
├── name (string)
├── tier (enum: 1, 2, 3, 4)
├── url (string)
├── format (enum: RSS, JSON, HTML)
├── reliability_score (float [0,1])
├── latency_p95_seconds (float)
├── availability_pct_30d (float)
├── failure_count_consecutive (int)
├── last_successful_fetch (datetime UTC, nullable)
├── is_active (boolean)
├── created_at, updated_at
└── source_metadata (JSONB: headers, rate limits, timezone hints)

NewsEvent
├── event_id (PK, UUID)
├── event_summary (text)
├── event_type (enum: POLICY, EARNINGS, MACRO_DATA, GEOPOLITICAL, REGULATION, COMPANY, MARKET_DATA, OTHER)
├── event_timestamp (datetime UTC, nullable — may be unknown)
├── event_actors (JSONB: list of entity names)
├── event_sources (JSONB: list of source IDs that first reported)
├── dedup_confidence (float [0,1])
├── created_at, updated_at
└── event_metadata (JSONB: magnitude, surprise_factor, etc.)

NewsArticle
├── article_id (PK, UUID)
├── event_id (FK → NewsEvent)
├── source_id (FK → NewsSource)
├── raw_id (string, source-specific)
├── title_raw (text)
├── content_raw (text)
├── summary (text)
├── canonical_url (string, nullable)
├── source_published_at (datetime UTC, nullable)
├── source_updated_at (datetime UTC, nullable)
├── source_tz (string, nullable)
├── timezone_unresolved (boolean)
├── first_seen_at (datetime UTC)
├── fetched_at (datetime UTC)
├── stored_at (datetime UTC)
├── analyzed_at (datetime UTC)
├── updated_at (datetime UTC, nullable)
├── freshness_status (enum)
├── freshness_score (float [0,1])
├── freshness_window_minutes (int)
├── raw_metadata (JSONB: RSS tags, author, etc.)
└── article_status (enum: ACTIVE, ARCHIVED, PURGED)

NewsAnalysis
├── analysis_id (PK, UUID)
├── article_id (FK → NewsArticle, UNIQUE)
├── analysis_version (string, e.g., "v1.2-keyword-20260921")
├── sentiment_model (enum: RULES, HYBRID, LLM)
├── sentiment_label (enum: BULLISH, BEARISH, NEUTRAL, MIXED, UNKNOWN)
├── sentiment_score (float [-1,1])
├── sentiment_confidence (float [0,1])
├── sentiment_evidence (JSONB: list of {keyword, weight, direction})
├── event_sentiment_aggregate (float [-1,1])
├── global_relevance (float [0,1])
├── india_relevance (float [0,1])
├── impact_level (enum: LOW, MEDIUM, HIGH, CRITICAL)
├── impact_score (float [0,1])
├── impact_confidence (float [0,1])
├── impact_evidence (JSONB: list of {factor, weight, value})
├── impact_breadth (enum: LOCALIZED, SECTOR, INDEX, MARKET_WIDE, GLOBAL)
├── time_horizon (enum: BREAKING, INTRADAY, SHORT_TERM, MEDIUM_TERM, LONG_TERM, STRUCTURAL)
├── overall_confidence (float [0,1])
├── dedup_confidence (float [0,1])
├── created_at, updated_at
└── analysis_metadata (JSONB: LLM prompt/response if applicable)

NewsEntity
├── entity_id (PK, UUID)
├── article_id (FK → NewsArticle)
├── event_id (FK → NewsEvent)
├── entity_type (enum: COMPANY, SECTOR, INDEX, COMMODITY, CURRENCY, POLICY, GEOGRAPHY, PERSON)
├── entity_name (string)
├── entity_confidence (float [0,1])
├── entity_metadata (JSONB: ticker, sector, index, etc.)
└── created_at

NewsMarketMapping
├── mapping_id (PK, UUID)
├── article_id (FK → NewsArticle)
├── target_type (enum: INDEX, SECTOR, STOCK)
├── target_name (string)
├── relevance_score (float [0,1])
├── relevance_confidence (float [0,1])
├── evidence (JSONB: {type: named_entity|topic|indirect, detail: string})
└── created_at

NewsMarketReaction
├── reaction_id (PK, UUID)
├── event_id (FK → NewsEvent)
├── index_name (string: NIFTY, SENSEX, BANKNIFTY)
├── window (enum: 5m, 15m, 30m, 1h, EOD, next_day)
├── price_change_pct (float)
├── direction (enum: UP, DOWN, FLAT)
├── volatility_change (float)
├── volume_change_pct (float)
├── measured_at (datetime UTC)
├── data_source (enum: realtime_feed, historical_db)
└── created_at

NewsAnalysisVersion
├── version_id (PK, UUID)
├── analysis_version (string)
├── model_version (string)
├── scoring_version (string)
├── description (text)
├── created_at
└── is_active (boolean)
```

### 23.2 Normalization vs JSON Fields

**Normalized fields** (first-class columns):
- All timestamps, confidence scores, relevance scores, impact scores, sentiment scores.
- These are queried frequently and need indexing.
- `event_type`, `sentiment_label`, `impact_level`, `freshness_status`, `time_horizon` are enums stored as columns.

**JSONB fields** (flexible metadata):
- `entity_metadata`, `impact_evidence`, `sentiment_evidence`, `event_metadata`, `analysis_metadata`.
- These contain variable/evolving structure and don't need frequent querying.
- Useful for audit trail and future schema evolution without migrations.

### 23.3 Indexes

Critical indexes for performance:
- `NewsArticle(event_id, source_published_at)` — event timeline query.
- `NewsArticle(freshness_status, analyzed_at)` — fresh article retrieval.
- `NewsAnalysis(impact_level, india_relevance, overall_confidence)` — filtered UI query.
- `NewsEntity(event_id, entity_type)` — entity aggregation.
- `NewsMarketMapping(target_name, relevance_score)` — sector/index/stock filtering.
- `NewsMarketReaction(event_id, index_name, window)` — reaction study.

### 23.4 Backward Compatibility with Current `MarketNews`

The current `MarketNews` model fields should map to the new canonical model:
- `MarketNews.title` → `NewsArticle.title_raw`
- `MarketNews.content` → `NewsArticle.content_raw`
- `MarketNews.source` → `NewsSource.name`
- `MarketNews.published_dt` → `NewsArticle.source_published_at`
- `MarketNews.sentiment` → `NewsAnalysis.sentiment_label`
- `MarketNews.impact_score` → `NewsAnalysis.impact_score`
- `MarketNews.sectors` → `NewsEntity` (entity_type=SECTOR)
- `MarketNews.summary` → `NewsAnalysis.sentiment_evidence` (or separate field)

A migration view or adapter can serve existing queries during transition.

---

## 24. Versioning

### 24.1 Problem

If sentiment rules change from v1 → v2, historical news should remain interpretable. Changing the scoring algorithm must not retroactively alter stored analyses.

### 24.2 Version Model

```
NewsAnalysis
├── analysis_version (string, e.g., "v1.2-keyword-20260921")
├── model_version (string, e.g., "sentiment-v2.1")
├── scoring_version (string, e.g., "relevance-v1.0")
└── analysis_metadata (JSONB: full parameters used)
```

### 24.3 Versioning Rules

1. **Each analysis is immutable once stored.** When rules change, new articles use the new version; old articles retain their original version.
2. **`NewsAnalysisVersion`** table tracks which versions are active, deprecated, or experimental.
3. **Historical queries specify version.** "Show me sentiment from v1.0 analyses" vs "show me current v2.1 sentiment."
4. **Comparative analysis is supported.** "How did v1 vs v2 classify the same article?" (requires re-running old version on stored raw text).
5. **Migrations are additive, not destructive.** Old columns are never deleted; new columns are added. JSONB fields absorb schema evolution.

### 24.4 Version Rollout

- New version deployed as `is_active = false` (experimental).
- Run shadow analysis on new version for existing articles → compare results.
- If results are consistent, flip `is_active = true`.
- Old version remains queryable for audit.
- Deprecation timeline: 30 days notice before disabling old version.

---

## 25. Migration Strategy

### 25.1 Phase Overview

| Phase | Description | Duration (est.) | Dependencies |
|-------|-------------|-----------------|--------------|
| **Phase 0** | Discovery & audit | COMPLETE | — |
| **Phase 1** | Canonical news model (DB schema) | 1–2 weeks | Phase 0 complete |
| **Phase 2** | Unified ingestion pipeline | 2–3 weeks | Phase 1 complete |
| **Phase 3** | Classification/relevance module | 2–3 weeks | Phase 2 complete |
| **Phase 4** | UI redesign | 2–4 weeks | Phase 3 complete |
| **Phase 5** | Market reaction data pipeline | 2–3 weeks | Phase 1 complete (parallel) |
| **Phase 6** | Historical research/API | 2 weeks | Phase 5 complete |
| **Phase 7** | Trading integration (signal engine) | 2–3 weeks | Phase 3 complete |

### 25.2 Phase 1: Canonical News Model

- Create `NewsSource`, `NewsEvent`, `NewsArticle`, `NewsAnalysis`, `NewsEntity`, `NewsMarketMapping` tables.
- Migrate existing `MarketNews` data into `NewsArticle` with appropriate field mapping.
- Add `NewsAnalysisVersion` table.
- Create indexes and migration view for backward compatibility.
- **Rollback**: Drop new tables; restore `MarketNews` as canonical.

### 25.3 Phase 2: Unified Ingestion

- Build `IngestionService` combining `fetch_articles()` and `fetch_and_save_news()` logic.
- Remove `RSS_FEEDS` duplication between `news_engine` and `views.fetch_and_save_news`.
- Add source tier metadata.
- Implement `NormalizationService`.
- **Rollback**: Revert to separate pipelines.

### 25.4 Phase 3: Classification/Relevance

- Build `SentimentAnalyzer` (hybrid rules + LLM fallback).
- Build `MarketRelevanceService` with evidence-based mapping.
- Build `ImpactScorer` with contextual model.
- Build `ConfidenceCalculator`.
- Build `TimeHorizonClassifier`.
- Build `DeduplicationService`.
- Build `CanonicalEventResolver`.
- **Rollback**: Use `_score()` and `_categories()` as fallback.

### 25.5 Phase 4: UI Redesign

- Rebuild news page with new sections (Section A–G).
- New market mood calculation.
- Freshness/confidence indicators.
- Historical context panel.
- **Rollback**: Restore old `news_page.html`.

### 25.6 Phase 5: Market Reaction

- Build `MarketReactionTracker`.
- Connect to `MarketRecord` OHLCV data.
- Populate `NewsMarketReaction` for historical events.
- **Rollback**: Disable reaction tracker; table remains empty.

### 25.7 Phase 6: Historical Research

- Build research API endpoints.
- Build event study queries.
- Build aggregation endpoints.
- **Rollback**: Research endpoints return empty/placeholder.

### 25.8 Phase 7: Trading Integration

- Migrate `signal_engine.py` to read from canonical model.
- Migrate `execution_engine.detect_news_impact()` to canonical model.
- Migrate `master_signal_engine._build_macro_news_signal()`.
- Migrate `alert_engine`.
- Rebuild Telegram news section.
- **Rollback**: Signal engine reads from old `get_news_sentiment_score()` (if still available).

### 25.9 Rollback Strategy

- Each phase has a defined rollback point (previous phase's state).
- Feature flags control new pipeline activation.
- Old `MarketNews` model and `news_engine` functions are preserved as adapters until Phase 7 completes.
- Database migrations are additive only (no destructive changes).
- Configuration toggles enable/disable new pipeline per component.

---

## 26. Testing Strategy

### 26.1 Unit Tests

| Test | Target | Description |
|------|--------|-------------|
| `test_score_with_negation` | SentimentAnalyzer | "no rate cut" does not score bullish |
| `test_score_with_concession` | SentimentAnalyzer | "surged but concerns remain" → MIXED |
| `test_relevance_named_entity` | MarketRelevanceService | "TCS earnings" → IT sector ≥ 0.7 |
| `test_relevance_generic_topic` | MarketRelevanceService | "global markets" → india_relevance < 0.3 |
| `test_impact_vs_sentiment` | ImpactScorer | RBI policy → impact HIGH regardless of sentiment |
| `test_dedup_same_article` | DeduplicationService | Same URL → same event |
| `test_dedup_syndicated` | DeduplicationService | Same story, different outlet → same event |
| `test_dedup_different_events` | DeduplicationService | Different stories → different events |
| `test_timestamp_missing` | TimestampService | Missing published_at → UNCERTAIN, not "now" |
| `test_freshness_transition` | FreshnessService | FRESH → AGING → STALE over time |
| `test_confidence_calculation` | ConfidenceCalculator | High keyword density → high confidence |

### 26.2 Integration Tests

| Test | Description |
|------|-------------|
| `test_pipeline_end_to_end` | RSS fetch → canonical event → analysis → storage |
| `test_signal_engine_context` | Signal engine reads canonical model, gets relevance-weighted context |
| `test_execution_engine_impact` | Execution engine reads canonical model, gets impact data |
| `test_mood_calculation` | Mood gauge uses relevance-weighted sentiment, not raw counts |
| `test_market_reaction` | Event → reaction calculation against historical OHLCV |

### 26.3 Failure Tests

| Test | Description |
|------|-------------|
| `test_all_feeds_fail` | System returns empty feed + stale data + "unavailable" message |
| `test_partial_feed_failure` | Working feeds continue, failed sources marked |
| `test_classifier_fails` | Article stored with UNKNOWN sentiment, LLM fallback triggered |
| `test_redis_failure` | Pipeline continues without cache, performance degrades gracefully |
| `test_duplicate_event` | Same event reported by multiple sources → single event, multiple articles |

### 26.4 Historical Tests

| Test | Description |
|------|-------------|
| `test_event_study_nifty_rbi` | Average NIFTY reaction after RBI events in last 2 years |
| `test_sentiment_versioning` | v1 and v2 analyses coexist, queries specify version |
| `test_retention_purge` | Articles older than 2 years are archived/purged correctly |

---

## 27. Open Questions

1. **Should LLM sentiment analysis be mandatory or optional?** Currently recommended as fallback only. Product owner must decide if cost/latency is acceptable for mandatory use.

2. **What is the acceptable freshness threshold for Market Mood?** The design proposes excluding articles past their freshness window. The exact window duration per event type needs product validation.

3. **Should `event_time` be mandatory?** The design says yes, but many RSS feeds don't provide it. How should the system handle articles where `event_time` cannot be extracted?

4. **What entity extraction approach?** Should we use regex-based named entity recognition (fast, no dependencies) or an NLP library (more accurate, adds dependency)?

5. **How to handle pre-market vs intraday vs post-market news?** A news article at 8 AM IST (pre-market) has different impact than the same article at 2 PM IST (intraday). Should freshness be adjusted by session phase?

6. **What is the minimum confidence threshold for Market Mood inclusion?** The design proposes 0.3, but this needs calibration.

7. **Should `NewsMarketReaction` be computed in real-time or batch?** Real-time requires persistent WebSocket connections; batch is simpler but less responsive.

8. **How many years to retain `NewsMarketReaction` data?** 2 years is proposed, but the `MarketRecord` table has longer history. Should reaction data match that horizon?

9. **Should the system support user-customized relevance thresholds?** Some traders may care about specific sectors or stocks not in the default mapping.

10. **How to handle breaking news that contradicts itself?** (e.g., "RBI holds rates" → "RBI cuts rates" 10 min later). The dedup and event resolution system must handle corrections.

---

## 28. Owner Decisions Required

### A. Facts Established by Forensic Audit

- Two disconnected news pipelines exist (`news_engine` RSS bundle + `MarketNews` DB).
- Signal engine and AutoTrade query `MarketNews` (empty DB); UI queries `news_engine` (live RSS).
- Telegram news integration is broken (`fetch_news` import does not exist).
- `/api/news/` has no authentication.
- `MarketNews` has only `published_dt`; no pipeline timestamps.
- Sentiment computed on top 25 articles while UI shows 80 total counts.
- Signal engine `except Exception: pass` silently ignores news failures.
- `fetch_and_save_news` is orphaned (no Celery beat task).
- `HIGH_IMPACT_KW` is a simple keyword list, not context-aware.
- Market Mood uses raw article counts, not relevance-weighted sentiment.

### B. Recommended Architecture

- Unified canonical pipeline with 12 separated dimensions.
- `NewsEvent` + `NewsArticle` + `NewsAnalysis` model structure.
- Hybrid sentiment (rules + LLM fallback).
- Evidence-based market relevance (not keyword-only).
- Impact model independent of sentiment.
- Relevance-weighted Market Mood.
- Market reaction data pipeline for research.
- Versioning for analysis evolution.
- Comprehensive observability and failure handling.

### C. Decisions Requiring Product-Owner Approval

| # | Decision | Options |
|---|----------|---------|
| 1 | Add paid data providers? | Free RSS only / Add Reuters / Add premium feeds |
| 2 | LLM sentiment mandatory or fallback? | Rules only / Hybrid / LLM mandatory |
| 3 | Freshness window thresholds? | Per event type / Fixed 1-hour / Customizable |
| 4 | Market Mood confidence threshold? | 0.3 / 0.5 / 0.7 |
| 5 | Retention period for reaction data? | 1 year / 2 years / 5 years |
| 6 | Entity extraction approach? | Regex / NLP library / Hybrid |
| 7 | Real-time market reaction? | Batch / Real-time WebSocket / Both |
| 8 | Budget for infrastructure? | Current single-server / Redis cluster / Separate worker nodes |
| 9 | Should `event_time` be mandatory? | Yes (with UNCERTAIN flag) / No (allow NULL) |
| 10 | User customization of relevance? | No / Per-user sector watchlist / Full customization |

### D. Items That Must NOT Be Invented

- **Trading rules**: Do not invent new signal logic, entry/exit criteria, or position sizing rules.
- **Profitability claims**: Do not claim historical correlation implies future profitability.
- **Broker integration changes**: Do not modify AutoTrade execution logic.
- **UI mockups**: Do not create pixel-perfect UI designs. Section 17 describes components and data flow, not visual design.
- **Signal engine adjustments**: Do not modify the ±8 adjustment logic directly. Propose how news context should feed the existing engine, but let signal engine owners decide implementation.
- **Market data sources for reaction**: Do not assume real-time market data feeds beyond what exists (`MarketRecord`, `optionchain` data).
- **Entity lists**: Do not hard-code specific company/sector lists as final business rules. Use them as examples in the design.

---

## 29. Implementation Phases — Detailed

### Phase 1 (Weeks 1–2): Canonical Model

**Deliverables:**
- New DB tables (NewsSource, NewsEvent, NewsArticle, NewsAnalysis, NewsEntity, NewsMarketMapping, NewsMarketReaction, NewsAnalysisVersion).
- Migration script for existing `MarketNews` data.
- Migration view for backward compatibility.
- Unit tests for model definitions.

**No code changes to existing consumers yet.**

### Phase 2 (Weeks 2–4): Unified Ingestion

**Deliverables:**
- `IngestionService` combining both pipelines.
- Source tier metadata.
- `NormalizationService`.
- `DeduplicationService` (basic: URL match + headline fuzzy).
- `CanonicalEventResolver` (basic: same-URL and same-headline dedup).
- Pipeline orchestrator.
- Unit tests.

**Consumers still read from old paths.** New pipeline writes to both old and new tables during transition.

### Phase 3 (Weeks 4–7): Classification/Relevance

**Deliverables:**
- `SentimentAnalyzer` (evolved rules + negation handling).
- `MarketRelevanceService` (evidence-based mapping).
- `ImpactScorer` (contextual model).
- `ConfidenceCalculator`.
- `TimeHorizonClassifier`.
- `FreshnessService`.
- LLM fallback integration (optional, based on owner decision).
- Unit and integration tests.

**Consumers still read from old paths.** New analyses stored in `NewsAnalysis`.

### Phase 4 (Weeks 6–10): UI Redesign

**Deliverables:**
- New `news_page` view with unified API.
- Market mood redesign (relevance-weighted).
- Section A–G components.
- Freshness/confidence indicators.
- Historical context panel.
- Template changes (requires Daphne restart per AGENTS.md).

### Phase 5 (Weeks 5–8): Market Reaction (Parallel)

**Deliverables:**
- `MarketReactionTracker`.
- Historical backfill of `NewsMarketReaction`.
- Reaction study API endpoints.
- Unit tests.

### Phase 6 (Weeks 8–10): Historical Research

**Deliverables:**
- Research API endpoints (event study, reaction distribution).
- Aggregation endpoints (sector mood history, index reaction history).
- Unit tests.

### Phase 7 (Weeks 9–12): Trading Integration

**Deliverables:**
- Signal engine reads from canonical model (migration).
- Execution engine reads from canonical model (migration).
- Master signal engine migration.
- Alert engine migration.
- Telegram rebuild.
- Old `news_engine` functions preserved as adapters.
- End-to-end integration tests.

**After Phase 7 completes, old `MarketNews` model and `news_engine` paths can be deprecated.**

---

## 30. Final Recommendation

### 30.1 Immediate Actions (No Code Changes)

1. **Product owner reviews Section 28 (Owner Decisions)** and approves/rejects each decision.
2. **Product owner reviews Section 29 (Implementation Phases)** and approves the phase timeline.
3. **Engineering confirms** that the 12-dimension separation model (Section 3.1) aligns with product mental model.
4. **Engineering confirms** that the trading boundary model (Section 20) is acceptable.

### 30.2 Design Philosophy Summary

The unified Market News Intelligence System should:

- **Separate concerns rigorously**: sentiment ≠ relevance ≠ impact ≠ confidence ≠ freshness ≠ horizon ≠ reaction ≠ trading signal.
- **Be evidence-based**: every relevance mapping, sentiment label, and impact level must have traceable evidence.
- **Preserve uncertainty**: missing timestamps, low-confidence classifications, and ambiguous sentiment are stored as such — never fabricated.
- **Distinguish system failure from "no news"**: a failed pipeline must be visible, not silently converted to neutral.
- **Preserve the trading boundary**: news provides context; the signal engine decides action.
- **Support research without claiming profitability**: historical reaction data validates models, not trading strategies.
- **Be operably observable**: every pipeline stage is measurable, alertable, and auditable.
- **Evolve without destroying history**: versioning, additive migrations, and immutable analyses.

### 30.3 Starting Point

All design decisions are grounded in the forensic audit evidence:
- Current `news_engine.py` (RSS feeds, `_score`, `_categories`, `_sectors`, `_high_impact`, `get_news_intelligence`, `compute_sector_sentiment`).
- Current `views.py` (news_page, news_api, update_news, fetch_and_save_news, calculate_impact, get_sentiment).
- Current `models.py` (MarketNews model with only `published_dt`).
- Current `signal_engine.py` (±8 adjustment, block thresholds 25/75).
- Current `master_signal_engine.py` (_build_macro_news_signal, macro_cats).
- Current `execution_engine.py` (detect_news_impact querying MarketNews).
- Current `telegram_service.py` (broken `fetch_news` import).
- Current Celery beat schedule (refresh_news_engine every 3 min).
- Current Redis cache keys (news_engine:bundle_v2, news_engine:sector_sentiment, TTL 4 min).

**This is design only. Nothing herein modifies code, database, APIs, frontend, signals, or trading logic.**

---

*Document generated 2026-09-21. Based on forensic audit TRADEASSIST_PRO_MARKET_NEWS_FORENSIC_AUDIT_2026-09-21.md. All claims about current behavior reference actual repository evidence. UNVERIFIED items are marked as such.*
