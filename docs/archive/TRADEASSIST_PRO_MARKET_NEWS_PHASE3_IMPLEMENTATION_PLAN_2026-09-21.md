# TradeAssist Pro — Market News Intelligence
## Phase-3 Implementation & Migration Plan

**Date:** 2026-09-21
**Phase:** 3 — Implementation Planning Only (no code, no DB, no migration)
**Predecessor Documents:**
- `TRADEASSIST_PRO_MARKET_NEWS_FORENSIC_AUDIT_2026-09-21.md` (Phase-0)
- `TRADEASSIST_PRO_MARKET_NEWS_PHASE2_ARCHITECTURE_2026-09-21.md` (Phase-2)
**Repository:** `/home/venkat/trade` (Django 4.2, Daphne port 8002, SQLite, Redis DB 2)
**Constraint:** This document is an implementation plan only. Nothing herein modifies code, schema, APIs, frontend, signals, AutoTrade, broker execution, or trading logic.

---

## 1. PHASE-2 VALIDATION FINDINGS

### V-1: Two Celery News Tasks Exist (NOT One)

**Phase-2 assumption:** A single `refresh_news_engine` Celery task refreshes news.

**Actual code evidence:**

| Task | Schedule | Function | Saves to DB? |
|------|----------|----------|-------------|
| `marketdata.refresh_news_engine` | every 3 min (crontab `*/3`) | `marketdata/tasks.py:48` | **No** — cache prewarm only |
| `marketdata.tasks.fetch_market_news` | every 3 min (8–16h weekdays), every 30 min (16–20h) | `accounts/tasks.py:1292` | **Yes** — calls `save_articles_to_db()` |

Both run at overlapping intervals. `fetch_market_news` uses `force=True` on `get_news_intelligence()`, bypassing cache entirely. RSS feeds are fetched **twice every 3 minutes** during market hours.

**Phase-2 validation:** Phase-2's single `refresh_news_engine` description was **incomplete**. The unified ingestion must account for BOTH tasks and consolidate them.

### V-2: `MarketEvent` Does NOT Equal `MarketNews`

**Phase-2 assumption:** News impact detection queries `MarketNews`.

**Actual code evidence:** `accounts/market_events.py:174` `_check_news_impact()` queries `MarketEvent` model (`accounts/models.py:494`), a **calendar of scheduled events** (RBI_MPC, US_FED, US_CPI, etc.) — NOT the RSS article store. `MarketNews` (`marketdata/models.py:279`) stores RSS articles.

### V-3: `NewsMarketImpact` and `VolatilityEvent` Already Exist

**Phase-2 assumption:** These would be new tables.

**Actual code evidence:** `marketdata/models.py:969` and `models.py:983` already define `VolatilityEvent` and `NewsMarketImpact`. These are populated by `execution_engine.detect_news_impact()`.

### V-4: `get_sentiment()` is a Dead Stub

**Actual code evidence:** `views.py:3397`:
```python
def get_sentiment(text):
    # textblob triggers scipy.constants which crashes _Py_dg_dtoa on this system.
    return "Neutral"
```
Always returns "Neutral". Dead code.

### V-5: `fetch_market_news` IS the Real Pipeline (Not Orphaned)

**Phase-2 assumption:** `fetch_and_save_news` is orphaned.

**Actual code evidence:** `accounts/tasks.py:1292` shows `fetch_market_news` IS a Celery task. But it uses `get_sentiment()` → always "Neutral".

### V-6: `master_signal_engine._build_macro_news_signal()` Uses `bundle["categories"]`

**Actual code evidence:** `master_signal_engine.py:2014–2019` confirms `get_news_intelligence()` returns `categories` dict and `score`. Fires when `len(active_macro) >= 2 AND deviation <= -10 or >= 10`.

### V-7: Two Separate RSS Feed Lists Confirmed

`news_engine.py:32–83` has 10 feeds. `views.py:3427–3436` has 8 different feeds including Reuters.

### V-8: `get_news_intelligence()` Fallback Uses MarketNews DB

**Actual code evidence:** `news_engine.py:612–644` falls back to `MarketNews.objects.filter(published_dt__gte=timezone.now() - timedelta(hours=24))[:30]`.

### V-9: Existing `MarketNews` Model Has Translated Fields

`MarketNews` has `title_te`, `title_hi`, `title_ta`, `title_kn`, `title_ml` and `content_te`...`content_ml` fields.

---

## 2. CURRENT → TARGET COMPONENT MAPPING

| CURRENT COMPONENT | FILE:FUNCTION | TARGET COMPONENT | ACTION |
|-------------------|---------------|------------------|--------|
| `RSS_FEEDS` list | `news_engine.py:32–83` | `NewsSource` model + `SourceAdapter` | REFACTOR |
| `fetch_articles()` | `news_engine.py:478` | `IngestionService.fetch_all()` | REFACTOR |
| `_parse_dt()` | `news_engine.py:445–455` | `TimestampService.parse()` | REFACTOR |
| `_score()` | `news_engine.py:385–427` | `SentimentAnalyzer.rules()` | DEPRECATED as primary |
| `_categories()` | `news_engine.py:430–432` | `EntityExtractor.extract_categories()` | REFACTOR |
| `_sectors()` | `news_engine.py:435–437` | `MarketRelevanceService.sector_hints()` | REFACTOR |
| `_high_impact()` | `news_engine.py:440–442` | `ImpactScorer.detect()` | DEPRECATED |
| `get_news_intelligence()` | `news_engine.py:599–658` | `NewsOrchestrator.run()` | REFACTOR |
| `_compute_sentiment()` | `news_engine.py:540–578` | `SentimentAggregator.compute()` | REPLACE |
| `compute_sector_sentiment()` | `news_engine.py:708–791` | `SectorAggregationService.compute()` | REFACTOR |
| `MarketNews` model | `models.py:279–329` | `NewsArticle` canonical model | REPLACE |
| `save_articles_to_db()` | `news_engine.py:672–705` | `PersistenceAdapter.store()` | REFACTOR |
| `fetch_and_save_news()` | `views.py:3426–3474` | MERGE into `IngestionService` | DEPRECATED |
| `get_sentiment()` | `views.py:3397` | REMOVE | DEPRECATED (dead stub) |
| `translate_news_item()` | `views.py:3402–3423` | `NormalizationService.translate()` | REFACTOR |
| `KEYWORDS_POSITIVE/NEGATIVE` | `views.py:3838–3869` | REMOVE | DEPRECATED |
| `SECTOR_KEYWORDS` | `views.py:3871–3879` | REMOVE | DEPRECATED |
| `calculate_impact()` | `views.py:3882–3939` | `ImpactScorer.compute()` | REPLACE |
| `news_api()` | `views.py:3786–3819` | New canonical API endpoint | REFACTOR |
| `news_page()` | `views.py:3486–3689` | New unified news page | REFACTOR |
| `update_news()` | `views.py:3825–3835` | Keep as manual refresh | KEEP |
| `get_news_sentiment_score()` | `news_engine.py:661–669` | `SentimentService.get_score()` | REPLACE |
| `detect_news_impact()` | `execution_engine.py:187–253` | `NewsRelevanceService.get_impact()` | REFACTOR |
| `_build_macro_news_signal()` | `master_signal_engine.py:2008–2056` | Read from canonical events | REFACTOR |
| `_check_news_impact()` | `accounts/market_events.py:174` | **KEEP as-is** | KEEP |
| `fetch_market_news` task | `accounts/tasks.py:1292` | Merge into unified pipeline | DEPRECATED |
| `refresh_news_engine` task | `marketdata/tasks.py:48` | Merge into unified pipeline | DEPRECATED |
| Telegram news section | `telegram_service.py:841–854` | Rebuild using `NewsArticle` | REPLACE |
| `context_processors.news_counts` | `context_processors.py:116` | Read from canonical model | REFACTOR |
| `NewsMarketImpact` model | `models.py:983` | Keep, extend if needed | KEEP |
| `VolatilityEvent` model | `models.py:969` | Keep as-is | KEEP |
| `MarketEvent` model | `accounts/models.py:494` | Keep as-is | KEEP |

---

## 3. CANONICAL DATA MODEL — IMPLEMENTATION PLAN

### 3.1 Model: `NewsSource`

| Field | Type | Nullable | Purpose |
|-------|------|----------|---------|
| `source_id` | UUID (PK) | No | Canonical identifier |
| `name` | CharField(200) | No | Display name |
| `tier` | IntegerField | No | 1=Indian market, 2=Indian business, 3=Global macro, 4=Geopolitical |
| `url` | URLField(500) | No | RSS/JSON feed URL |
| `format` | CharField(20) | No | "RSS" or "JSON" |
| `reliability_score` | FloatField | No (default 0.5) | Historical accuracy |
| `latency_p95` | FloatField | No (default 15.0) | Observed fetch latency |
| `availability_pct` | FloatField | No (default 100.0) | 30-day availability |
| `failure_streak` | IntegerField | No (default 0) | Consecutive failures |
| `last_successful_fetch` | DateTimeField | Yes | When last fetch succeeded |
| `is_active` | BooleanField | No (default True) | Enable/disable |
| `india_market_focus` | BooleanField | No (default True) | Covers Indian markets? |
| `global_macro_focus` | BooleanField | No (default False) | Covers global macro? |
| `geopolitical_focus` | BooleanField | No (default False) | Covers geopolitics? |
| `created_at` | DateTimeField | No (auto_now_add) | |
| `updated_at` | DateTimeField | No (auto_now) | |

**Indexes:** `source_id` (PK), `is_active`, `tier`

### 3.2 Model: `NewsEvent`

| Field | Type | Nullable | Purpose |
|-------|------|----------|---------|
| `event_id` | UUID (PK) | No | Canonical event identifier |
| `event_summary` | TextField | No | Human-readable description |
| `event_type` | CharField(30) | No | POLICY, EARNINGS, MACRO_DATA, GEOPOLITICAL, REGULATION, COMPANY, MARKET_DATA |
| `event_timestamp` | DateTimeField (UTC) | Yes | When event occurred |
| `event_timestamp_quality` | CharField(20) | No (default "UNCERTAIN") | CONFIRMED, ESTIMATED, UNCERTAIN |
| `event_actors` | JSONField | No (default []) | Named entities |
| `event_sources` | JSONField | No (default []) | Source IDs |
| `dedup_confidence` | FloatField | No (default 0.0) | |
| `magnitude` | FloatField | Yes | Estimated magnitude |
| `surprise_factor` | FloatField | Yes | How surprising vs consensus |
| `created_at` | DateTimeField | No (auto_now_add) | |
| `updated_at` | DateTimeField | No (auto_now) | |

**Indexes:** `event_id` (PK), `event_type`, `event_timestamp`

### 3.3 Model: `NewsArticle`

| Field | Type | Nullable | Purpose |
|-------|------|----------|---------|
| `article_id` | UUID (PK) | No | Canonical article identifier |
| `event_id` | FK → NewsEvent | No | Link to canonical event |
| `source_id` | FK → NewsSource | No | Which feed |
| `raw_id` | CharField(500) | Yes | Source-specific ID |
| `canonical_url` | URLField(500) | Yes | Canonical URL for dedup |
| `title_raw` | TextField | No | Original title |
| `content_raw` | TextField | No | Full article text |
| `summary` | TextField | Yes | Short summary |
| `source_published_at` | DateTimeField (UTC) | Yes | Source publication time |
| `source_updated_at` | DateTimeField (UTC) | Yes | Source update time |
| `source_tz` | CharField(20) | Yes | Source timezone |
| `timezone_unresolved` | BooleanField | No (default False) | TZ ambiguous? |
| `first_seen_at` | DateTimeField (UTC) | No | First encountered |
| `fetched_at` | DateTimeField (UTC) | No | HTTP receive time |
| `stored_at` | DateTimeField (UTC) | No | Persistence time |
| `analyzed_at` | DateTimeField (UTC) | Yes | Classification time |
| `updated_at` | DateTimeField (UTC) | Yes | Re-analysis time |
| `raw_metadata` | JSONField | No (default {}) | RSS tags, author |
| `is_duplicate_of` | FK → NewsArticle | Yes | Syndication copy |
| `article_status` | CharField(20) | No (default "ACTIVE") | ACTIVE, ARCHIVED, PURGED |

**Indexes:** `event_id`, `source_published_at`, `first_seen_at`, `article_status`

### 3.4 Model: `NewsAnalysis`

| Field | Type | Nullable | Purpose |
|-------|------|----------|---------|
| `analysis_id` | UUID (PK) | No | |
| `article_id` | FK → NewsArticle (UNIQUE) | No | One per article |
| `analysis_version` | CharField(50) | No | |
| `model_version` | CharField(50) | No | |
| `scoring_version` | CharField(50) | No | |
| `sentiment_label` | CharField(20) | No (default "UNKNOWN") | BULLISH, BEARISH, NEUTRAL, MIXED, UNKNOWN |
| `sentiment_score` | FloatField | No (default 0.0) | -1.0 to 1.0 |
| `sentiment_confidence` | FloatField | No (default 0.0) | 0.0 to 1.0 |
| `sentiment_evidence` | JSONField | No (default []) | |
| `sentiment_model` | CharField(20) | No (default "RULES") | RULES, HYBRID, LLM |
| `event_sentiment_aggregate` | FloatField | No (default 0.0) | |
| `global_relevance` | FloatField | No (default 0.0) | |
| `india_relevance` | FloatField | No (default 0.0) | |
| `nifty_relevance` | FloatField | No (default 0.0) | |
| `sensex_relevance` | FloatField | No (default 0.0) | |
| `banknifty_relevance` | FloatField | No (default 0.0) | |
| `impact_level` | CharField(20) | No (default "LOW") | LOW, MEDIUM, HIGH, CRITICAL |
| `impact_score` | FloatField | No (default 0.0) | 0.0 to 1.0 |
| `impact_confidence` | FloatField | No (default 0.0) | |
| `impact_evidence` | JSONField | No (default []) | |
| `impact_breadth` | CharField(20) | No (default "LOCALIZED") | LOCALIZED, SECTOR, INDEX, MARKET_WIDE, GLOBAL |
| `time_horizon` | CharField(20) | No (default "INTRADAY") | BREAKING, INTRADAY, SHORT_TERM, MEDIUM_TERM, LONG_TERM, STRUCTURAL |
| `overall_confidence` | FloatField | No (default 0.0) | |
| `dedup_confidence` | FloatField | No (default 0.0) | |
| `created_at` | DateTimeField | No (auto_now_add) | |
| `updated_at` | DateTimeField | No (auto_now) | |

**Indexes:** `article_id` (UNIQUE), `impact_level`, `india_relevance`, `overall_confidence`, `sentiment_label`

### 3.5 Model: `NewsEntity`

Fields: `entity_id` (UUID PK), `article_id` (FK), `event_id` (FK), `entity_type` (CharField: COMPANY/SECTOR/INDEX/COMMODITY/CURRENCY/POLICY/GEOGRAPHY/PERSON), `entity_name` (CharField 200), `entity_confidence` (FloatField default 0.5), `entity_metadata` (JSONField default {}), `created_at`.

**Indexes:** `article_id`, `event_id`, `entity_type`, `entity_name`

### 3.6 Model: `NewsMarketMapping`

Fields: `mapping_id` (UUID PK), `article_id` (FK), `event_id` (FK), `target_type` (CharField: INDEX/SECTOR/STOCK), `target_name` (CharField 200), `relevance_score` (FloatField default 0.0), `relevance_confidence` (FloatField default 0.5), `evidence` (JSONField default {}), `created_at`.

**Indexes:** `article_id`, `target_type`, `target_name`, `relevance_score`

### 3.7 Model: `NewsMarketReaction`

Fields: `reaction_id` (UUID PK), `event_id` (FK), `index_name` (CharField), `window` (CharField: 5m/15m/30m/1h/EOD/next_day), `price_change_pct` (FloatField), `direction` (CharField: UP/DOWN/FLAT), `volatility_change` (FloatField), `volume_change_pct` (FloatField nullable), `baseline_price` (DecimalField nullable), `measured_at` (DateTimeField), `data_source` (CharField), `created_at`.

**Indexes:** `event_id`, `index_name`, `window`, `created_at`

### 3.8 Model: `NewsAnalysisVersion`

Fields: `version_id` (UUID PK), `analysis_version` (CharField unique), `model_version` (CharField), `scoring_version` (CharField), `description` (TextField), `created_at`, `is_active` (BooleanField default False).

**Indexes:** `analysis_version` (unique), `is_active`

### 3.9 Model: `NewsSourceHealth`

Fields: `source_id` (FK), `fetch_timestamp` (DateTimeField), `success` (BooleanField), `latency_seconds` (FloatField), `article_count` (IntegerField default 0), `error_message` (TextField nullable), `created_at`.

**Indexes:** `source_id`, `fetch_timestamp`

### 3.10 Existing Models to Keep

| Model | File | Why Keep |
|-------|------|----------|
| `MarketNews` | `models.py:279` | Legacy data; migrate over time |
| `NewsMarketImpact` | `models.py:983` | Existing market bridge |
| `VolatilityEvent` | `models.py:969` | VIX spike tracking |
| `MarketEvent` | `accounts/models.py:494` | Scheduled event calendar |
| `MarketRecord` | `models.py:16` | Market OHLCV data |

---

## 4. TIMESTAMP IMPLEMENTATION PLAN

### 4.1 Timezone Standard

- **All internal storage uses UTC** (confirmed by existing code: `news_engine.py:29` uses `IST = pytz.timezone("Asia/Kolkata")` for display, `timezone.now()` for UTC).
- **Display converts to IST** for the Indian market audience.
- **Source timezone** stored as `source_tz` field; if unknown, `timezone_unresolved = True`.

### 4.2 UTC Storage Confirmation

Existing code pattern in `news_engine.py:620–623`:
```python
_pub = n.published_dt
if _pub is not None and _pub.tzinfo is None:
    _pub = _pub.replace(tzinfo=pytz.UTC)
```
Confirms UTC normalization is already in practice. New model enforces this at storage layer.

### 4.3 Missing Timestamp Behavior

**Critical rule:** Never replace unknown timestamps with `timezone.now()`.

- `source_published_at`: If unavailable, store `NULL`. Set `timezone_unresolved = True`.
- `event_time`: If not extractable from text, store `NULL`. Set `event_timestamp_quality = "UNCERTAIN"`.
- `first_seen_at`: Always known (when system encountered the article). Never null.
- `fetched_at`: Always known (HTTP receive time). Never null.
- `stored_at`: Always known (DB persistence time). Never null.

### 4.4 Updated Article Behavior

If `source_updated_at > source_published_at`:
- Store both timestamps.
- Update `NewsArticle.content_raw`, `NewsArticle.summary` if changed.
- Set `NewsArticle.updated_at = timezone.now()`.
- Trigger re-analysis (set `analyzed_at = NULL` to flag for re-classification).
- Preserve original `NewsAnalysis` as a versioned snapshot.

### 4.5 Delayed Article Behavior

If `fetched_at - source_published_at > 6 hours`:
- Article is flagged as `freshness_status = "STALE"`.
- Article is still stored and searchable.
- Market mood excludes articles with `freshness_status != FRESH/CURRENT`.

### 4.6 Precision Standards

| Timestamp | Precision | Implementation |
|-----------|-----------|----------------|
| `event_time` | Minute | `DateTimeField` with minute precision |
| `source_published_at` | Second | `DateTimeField` from RSS `published_parsed` |
| `source_updated_at` | Second | `DateTimeField` from RSS `updated_parsed` |
| `first_seen_at` | Second | `DateTimeField` at fetch start |
| `fetched_at` | Second | `DateTimeField` at HTTP response |
| `stored_at` | Second | `DateTimeField` at DB commit |
| `analyzed_at` | Second | `DateTimeField` at classification complete |

---

## 5. CANONICAL NEWS EVENT ID — DEDUP IMPLEMENTATION PLAN

### 5.1 Dedup Order (Priority Sequence)

```
1. Canonical URL match (exact) → same NewsArticle, link to same NewsEvent
2. Normalized headline fuzzy match (>=0.85 similarity) → same article
3. Content hash match (>=0.9 similarity) → same article, different URL
4. Event fingerprint match (named entities + key facts) → same event
5. No match → create new NewsEvent, create new NewsArticle
```

### 5.2 Canonical URL Matching

- Normalize URL: strip trailing `/`, `?ref=...`, tracking params.
- Exact match on normalized URL → definite same article.
- Implementation: `hashlib.sha256(normalized_url.encode()).hexdigest()`.

### 5.3 Normalized Headline Fingerprint

- Lowercase, strip punctuation, remove stop words, stem words.
- Compute MinHash signature → LSH similarity.
- Threshold >=0.85 → same article (different outlet).
- Catches syndicated articles ("RBI holds rates" from ET and MoneyControl).

### 5.4 Content Hash

- SHA-256 of normalized content body (strip HTML, whitespace).
- If URLs differ but content hash >=0.9 → same article, different URL.
- Computationally expensive; only run if #2 and #3 fail.

### 5.5 Event Fingerprint

- Extract named entities (companies, dates, numbers, policy terms).
- Create fingerprint: sorted tuple of (entity_type, entity_name, key_numbers).
- Match against existing `NewsEvent.event_actors` + `event_metadata`.
- If match >=0.7 → same event, different reporting.

### 5.6 Uncertainty Preservation

If dedup confidence <0.7:
- Create separate `NewsEvent`.
- Link article to its own event.
- Flag `dedup_confidence: LOW`.
- Do NOT merge uncertain articles.

### 5.7 Update Handling

When `source_updated_at > source_published_at`:
- Keep same `NewsEvent`.
- Create new `NewsArticle` linked to existing `NewsEvent`.
- Set `is_duplicate_of = previous_article` (points to earlier version).
- Trigger re-analysis.

---

## 6. INGESTION PLAN

### 6.1 Current State

Two overlapping Celery tasks:
- `marketdata.refresh_news_engine` (every 3 min, cache prewarm only)
- `marketdata.tasks.fetch_market_news` (every 3 min during 8–16h, saves to DB)

Both call `get_news_intelligence(force=True)` which fetches all 10 RSS feeds.

### 6.2 Unified Ingestion Service

**Target:** Single `IngestionService` that replaces both tasks.

```
IngestionService.fetch_all()
  ├── SourceAdapter.each_active()
  │   ├── Tier 1: fetch with retry
  │   ├── Tier 2: fetch with retry
  │   ├── Tier 3: fetch with retry
  │   └── Tier 4: fetch with retry
  ├── DeduplicationService.process(articles)
  ├── TimestampService.parse_all(articles)
  ├── NormalizationService.clean_all(articles)
  └── PersistenceAdapter.store_all(articles)
```

### 6.3 Source Adapter Abstraction

```python
class SourceAdapter:
    def __init__(self, source: NewsSource):
        self.source = source
    def fetch(self) -> list[RawArticle]:
        """Fetch RSS/JSON, return raw articles."""
    def health_check(self) -> SourceHealth:
        """Return latency, success rate, failure count."""
```

### 6.4 Fetch Scheduling

Replace both existing tasks with a single `unified_news_fetch` task:
- **Market hours (8–16h weekdays):** Every 3 minutes
- **Evening (16–20h weekdays):** Every 30 minutes
- **Off-hours:** Every 30 minutes
- **Offset by 1 minute** from signal generation tasks to avoid overlap

### 6.5 Concurrency and Timeout

- `ThreadPoolExecutor(max_workers=len(active_sources))` — dynamic pool size.
- `socket.setdefaulttimeout(12)` — per-feed timeout (confirmed in existing code).
- `feedparser` with connection pooling.
- No unbounded concurrency — pool size = number of active sources (max 12).

### 6.6 Retry Behavior

| Attempt | Delay | Action |
|---------|-------|--------|
| 1 | Immediate | Fetch |
| 2 | 2s | Fetch |
| 3 | 5s | Fetch |
| Failed | — | Mark source `failure_streak++`, log error |

If `failure_streak >= 3`: Mark `is_active = False`, alert ops.
If success after failure: Reset `failure_streak = 0`.

### 6.7 Rate Limiting

- Per-source: max 1 request per 30 seconds.
- Global: max 10 concurrent requests (pool size limit).
- If rate limit detected (HTTP 429): back off for 60 seconds.

### 6.8 Cache Behavior

- After successful fetch: `cache.set("news_engine:bundle_v2", bundle, CACHE_TTL=240)`
- Cache stampede protection: `cache.add()` with lock.
- If cache is stale: serve stale data with `stale: true` flag, trigger async refresh.

### 6.9 Celery Responsibilities

Single task `unified_news_fetch`:
1. Call `IngestionService.fetch_all()`
2. Log summary: articles fetched, duplicates removed, new events created
3. Update `NewsSourceHealth` records
4. Return: `{fetched: N, new: M, duplicates: D, errors: E}`

Manual refresh (`refresh=1` query param): Same logic, bypasses cache, requires authentication.

---

## 7. SOURCE PRIORITY

### 7.1 Tier Classification (from actual feed lists)

**PRIMARY (Tier 1 — Indian Market)**
- Economic Times Markets, MoneyControl, CNBC TV18 (weight 2.0 in current RSS_FEEDS)

**SECONDARY (Tier 2 — Indian Business)**
- LiveMint, Business Standard, Financial Express, NDTV Profit

**GLOBAL MACRO (Tier 3)**
- Reuters Business (in `views.py` feed list, not in `news_engine.py`)

**BACKGROUND (Tier 4 — Geopolitical)**
- The Hindu (general news, geopolitical context)

### 7.2 Fetch Order

1. Tier 1 (3 sources) — market-critical
2. Tier 2 (5 sources) — business context
3. Tier 3 (1 source) — global macro
4. Tier 4 (1 source) — contextual only

### 7.3 Weighting

Current `weight` field in `RSS_FEEDS` assigns Tier 1: 2.0, Tier 2: 1.5–1.8. Keep weights as source metadata. Use for confidence scoring, NOT for direct sentiment influence.

### 7.4 Source Health Tracking

Each source gets `availability_pct_30d` and `latency_p95_seconds` tracked in `NewsSourceHealth`. Sources with `availability_pct < 80%` for 3 days are auto-flagged.

---

## 8. CLASSIFICATION PIPELINE — IMPLEMENTATION SEQUENCE

### 8.1 Stage-by-Stage Map

| Stage | Existing Code | Target Code | New Code | Tests |
|-------|--------------|-------------|----------|-------|
| RAW ARTICLE | `fetch_articles()` | `IngestionService.fetch_all()` | `SourceAdapter` | Feed fetch tests |
| NORMALIZATION | `translate_news_item()` | `NormalizationService.clean()` | Text cleaning, tz resolution | Normalization tests |
| DEDUP | `save_articles_to_db()` dedup | `DeduplicationService.resolve()` | URL/hash/headline matching | Dedup tests |
| ENTITY EXTRACTION | `_categories()`, `_sectors()` | `EntityExtractor.extract()` | Named entity recognition | Entity tests |
| MARKET RELEVANCE | `_sectors()` keyword matching | `MarketRelevanceService.compute()` | Evidence-based mapping | Relevance tests |
| SENTIMENT | `_score()` | `SentimentAnalyzer.compute()` | Rules + LLM fallback | Sentiment tests |
| IMPACT | `_high_impact()`, `calculate_impact()` | `ImpactScorer.compute()` | Contextual model | Impact tests |
| CONFIDENCE | None | `ConfidenceCalculator.compute()` | Per-dimension confidence | Confidence tests |
| TIME HORIZON | None | `TimeHorizonClassifier.classify()` | Event-type-based horizon | Horizon tests |
| PERSISTENCE | `save_articles_to_db()` | `PersistenceAdapter.store()` | New model writes | Persistence tests |

### 8.2 Pipeline Execution Order

```
1. SourceAdapter.fetch() → RawArticle[]
2. NormalizationService.clean(RawArticle[]) → NormalizedArticle[]
3. TimestampService.parse(NormalizedArticle[]) → TimestampedArticle[]
4. DeduplicationService.resolve(TimestampedArticle[]) → (NewsEvent, NewsArticle) pairs
5. EntityExtractor.extract(NewsArticle) → NewsEntity[]
6. MarketRelevanceService.compute(NewsArticle) → relevance map
7. SentimentAnalyzer.compute(NewsArticle) → sentiment fields
8. ImpactScorer.compute(NewsArticle) → impact fields
9. ConfidenceCalculator.compute(NewsArticle) → confidence fields
10. TimeHorizonClassifier.classify(NewsArticle) → time_horizon
11. PersistenceAdapter.store(NewsArticle, NewsEvent, NewsAnalysis, NewsEntity, NewsMarketMapping)
```

### 8.3 Error Handling per Stage

If any stage fails for a specific article:
- Store the article with `article_status = "PARTIAL"` and flag which stage failed.
- Continue pipeline for other articles.
- If `SentimentAnalyzer` fails: `sentiment_label = "UNKNOWN"`, `sentiment_confidence = 0.0`.
- If `MarketRelevanceService` fails: all relevance scores = 0.0 (article excluded from mood).
- If pipeline fails entirely for one source: mark source unhealthy, continue with other sources.

---

## 9. SENTIMENT IMPLEMENTATION

### 9.1 Current System Weaknesses

`_score()` at `news_engine.py:385–427` uses BULLISH_KW/BEARISH_KW dictionaries. Weaknesses:
- No negation handling ("no rate cut" → bullish)
- No context awareness ("surge" bullish for markets, bearish for inflation)
- Substring matching causes false positives
- Geopolitical keywords create false sentiment
- No confidence estimation

### 9.2 Architecture Decision: Option C — Hybrid (Rules + LLM Fallback)

| Dimension | Primary | Fallback |
|-----------|---------|----------|
| Normal articles | Deterministic rules | — |
| Ambiguous articles | Deterministic rules | LLM |
| High-impact articles | Deterministic rules | LLM |
| Mixed sentiment | Deterministic rules | LLM |

**Why Hybrid (not LLM-only):**
- Latency: LLM 2–10s/article incompatible with 3-min refresh cycle for 80 articles.
- Cost: LLM API costs scale linearly with article count.
- Explainability: Rules show which keywords drove sentiment.
- Reliability: LLM can fail; rules never fail.

### 9.3 Rules Engine (Primary)

Enhanced `_score()` with:
- Negation window: 3 words before keyword flips polarity.
- Concession detection: "but", "however", "although" triggers MIXED.
- Attribution detection: "analysts expect" → sentiment belongs to speaker, not market.
- Confidence estimation: keyword density, match quality, negation proximity.

### 9.4 LLM Fallback

Triggered when:
- `rules_confidence < 0.3`
- `sentiment_label == MIXED`
- `impact_level IN {HIGH, CRITICAL}`
- Article is `HIGH-impact` AND `india_relevance > 0.5`

### 9.5 Thresholds Requiring Owner Approval

| Threshold | Purpose | Default | Owner Decision |
|-----------|---------|---------|----------------|
| `rules_confidence < 0.3` | LLM trigger | 0.3 | YES |
| `impact_level IN {HIGH, CRITICAL}` | LLM trigger | — | YES |
| LLM max articles per cycle | Cost cap | 10 | YES |
| LLM timeout | Latency cap | 5s | YES |
| LLM fallback rate cap | Cost cap | 20% | YES |

---

## 10. MARKET RELEVANCE IMPLEMENTATION

### 10.1 Evidence Sources Available in Repository

| Evidence | Location | Use |
|----------|----------|-----|
| Index constants | `marketdata/models.py` | NIFTY, SENSEX, BANKNIFTY names |
| IndexConfig | `marketdata/models.py` | Lot sizes, strike steps |
| Upstox instrument cache | `autotrade/services/instrument_lookup.py` | Stock symbols, sector mapping |
| Option chain data | `optionchain/data_cache.py` | Current market data |
| MarketRecord | `marketdata/models.py` | Historical OHLCV |
| FiiDiiRecord | `marketdata/models.py` | FII/DII flow data |
| `NIFTY_STOCKS`, `SECTOR_ORDER` | `marketdata/screener_data.py` | Stock-to-sector mapping |

### 10.2 Key Principle

**"AI" does NOT automatically mean IT sector.** Relevance requires evidence:
- "TCS announces AI platform" → IT sector relevance (TCS named)
- "AI regulation globally" → LOW India relevance unless Indian companies mentioned

### 10.3 Relevance Scoring

| Evidence Type | Relevance Score | Confidence |
|---------------|----------------|------------|
| Named company in NIFTY 50 | 0.7–0.9 | 0.8–0.95 |
| Named company not in NIFTY 50 | 0.3–0.5 | 0.6–0.7 |
| Sector explicitly named | 0.6–0.8 | 0.7–0.85 |
| Index explicitly named | 0.8–1.0 | 0.9–0.95 |
| Topic with known market linkage | 0.3–0.5 | 0.4–0.6 |
| Generic keyword | 0.0–0.2 | 0.1–0.3 |

---

## 11. IMPACT ENGINE IMPLEMENTATION

### 11.1 Impact Levels

| Level | Description | Examples |
|-------|-------------|----------|
| LOW | Minimal market relevance | Local event, company trivia |
| MEDIUM | Sector or single-index relevance | Company earnings, sector regulation |
| HIGH | Market-wide or multi-index relevance | RBI policy, FOMC, CPI data |
| CRITICAL | Global, market-moving, breaking | Emergency RBI announcement |

### 11.2 Impact Factors

| Factor | Source | How Determined |
|--------|--------|----------------|
| Market relevance | `MarketRelevanceService` | india_relevance, index_relevance |
| Event type | `NewsEvent.event_type` | POLICY, EARNINGS, MACRO_DATA, etc. |
| Magnitude | `NewsEvent.magnitude` | Rate change bps, price change % |
| Affected assets | `NewsMarketMapping` | Count of targets with relevance >=0.5 |
| Breadth | `NewsAnalysis.impact_breadth` | LOCALIZED → MARKET_WIDE |
| Freshness | `NewsArticle.freshness_status` | FRESH/CURRENT vs AGING/STALE |
| Historical importance | Event type mapping | Policy events > company events |
| Confidence | `NewsAnalysis.overall_confidence` | Higher confidence → higher impact weight |

### 11.3 Impact ≠ Sentiment ≠ Trading Signal

```
Article: "RBI holds repo rate unchanged"
  sentiment_label: NEUTRAL (no directional bias)
  impact_level: HIGH (market-moving event)
  trading_signal: Determined by signal engine (NOT news system)
```

### 11.4 Thresholds Requiring Owner Approval

| Threshold | Purpose | Default | Owner Decision |
|-----------|---------|---------|----------------|
| impact_score >=0.7 for HIGH | Impact level boundary | 0.7 | YES |
| impact_score >=0.9 for CRITICAL | Impact level boundary | 0.9 | YES |
| 2+ macro categories for HIGH | Macro event threshold | — | YES |
| Impact × freshness weight | Mood calculation | — | YES |
| Whether news can block trading | Signal integration | YES (current: <25 blocks CE) | YES |

---

## 12. CONFIDENCE MODEL IMPLEMENTATION

### 12.1 Per-Dimension Confidence

| Dimension | High When | Low When |
|-----------|-----------|----------|
| `sentiment_confidence` | Clear keyword match, no negation | Mixed language, concession, conditional |
| `relevance_confidence` | Named entities present | Generic topic, no specific market connection |
| `impact_confidence` | Event type is well-known, magnitude clear | Event is novel, magnitude unclear |
| `entity_confidence` | Company/sector explicitly named | Implied via topic only |
| `dedup_confidence` | Exact URL match or high headline similarity | Fuzzy match only |

### 12.2 Overall Confidence Formula

```
overall_confidence = 0.25 * sentiment_conf + 0.30 * relevance_conf + 0.25 * impact_conf + 0.20 * entity_conf
```

Weights are Phase-2 recommendation; need owner approval.

### 12.3 Low-Confidence Handling

- `overall_confidence < 0.3`: Article stored with `confidence: LOW`. Excluded from mood. Flagged for review.
- `0.3 <= overall_confidence < 0.5`: Article included in mood with reduced weight.
- `overall_confidence >= 0.5`: Full weight in mood calculation.

---

## 13. FRESHNESS ENGINE IMPLEMENTATION

### 13.1 Freshness Status Transitions

```
FRESH (< 15 min from source_published_at)
  → CURRENT (15 min – freshness_window)
  → AGING (freshness_window – 2× freshness_window)
  → STALE (> 2× freshness_window)
  → EXPIRED (> 2× event horizon)
```

### 13.2 Freshness Windows by Time Horizon

| Time Horizon | Freshness Window | FRESH Duration |
|-------------|-----------------|----------------|
| BREAKING | 30 min | 0–30 min |
| INTRADAY | 4 hours | 0–4 hours |
| SHORT_TERM | 24 hours | 0–24 hours |
| MEDIUM_TERM | 1 week | 0–1 week |
| LONG_TERM | 1 month | 0–1 month |
| STRUCTURAL | Indefinite | N/A |

### 13.3 Market Mood Formula with Freshness

```
freshness_weight = 1.0 if FRESH/CURRENT, 0.3 if AGING, 0.0 if STALE/EXPIRED
mood_contribution = sentiment_score × india_relevance × impact_score × confidence × freshness_weight
mood_score = 50 + weighted_average(mood_contributions) × 5
```

---

## 14. HISTORICAL STORAGE

### 14.1 Data Categories

| Category | Data | Retention | Storage |
|----------|------|-----------|---------|
| **LIVE DATA** | NewsArticle + NewsAnalysis (last 24h) | 24h hot → 1 month warm | Normal DB |
| **RESEARCH DATA** | NewsArticle + NewsAnalysis (1 month–2 years) | 2 years | Normal DB, compressed |
| **ARCHIVE** | NewsArticle + NewsAnalysis (2+ years) | 5 years | Compressed, read-only |
| **Aggregated** | Daily mood, sentiment distribution | 5 years | Aggregated tables |
| **Reactions** | NewsMarketReaction | 2 years | Normal DB |
| **Raw** | Raw article text | 1 year | JSONB/compressed |

### 14.2 Database Growth Estimate

- ~160 articles/hour → ~3,840 articles/day
- ~2 years retention → ~2.8 million articles
- Estimated ~4.5GB for 2 years with all related tables — manageable for SQLite.

### 14.3 Data Lifecycle

```
FRESH (0–30 min) → CURRENT (30 min–4h) → AGING (4h–1 week) → STALE (1 week–1 month) → ARCHIVE (1 month–2 years) → PURGE (2+ years)
```

**Purge requires explicit product-owner approval.**

### 14.4 Retention Adjustments

- `NewsMarketReaction`: Match `MarketRecord` retention.
- `NewsAnalysisVersion`: Keep indefinitely (model versioning history).
- `NewsSourceHealth`: Keep 90 days (operational metrics).

---

## 15. MARKET REACTION — IMPLEMENTATION PLAN

### 15.1 Data Requirements

1. **Index OHLCV data** at 1-minute granularity (already in `MarketRecord`).
2. **News event timestamp** precise to minute (`NewsEvent.event_timestamp`).
3. **Baseline price** at last bar before `event_timestamp`.
4. **Volume data** (already in `MarketRecord`).

### 15.2 Reaction Windows

| Window | Purpose | Data Source |
|--------|---------|-------------|
| 5m | Immediate shock | Real-time feed |
| 15m | Initial reaction | Real-time feed |
| 30m | Short-term digestion | Real-time feed |
| 1h | Intraday reaction | Real-time feed |
| EOD | Full-day reaction | Historical DB |
| next_day | Overnight/next-session | Historical DB |

### 15.3 Reaction Calculation

```
reaction_pct = (price_at_event_time + window - price_at_event_time) / price_at_event_time * 100
```

Where `price_at_event_time` is the close of the bar ending at `event_timestamp`.

### 15.4 Data Source for Reaction

`MarketRecord` already stores OHLCV data per index per interval. The `NewsMarketReaction` model connects `NewsEvent` to `MarketRecord` data at specific windows.

**Required for reliable reaction:**
- `MarketRecord` must have sufficient historical depth at 1-min granularity.
- `NewsEvent.event_timestamp` must be precise to minute.
- Baseline must be the last bar before `event_timestamp`, not before the article publication time.

---

## 16. EVENT STUDY / RESEARCH CAPABILITY

### 16.1 Research Framework

The canonical database supports:

**Event studies:**
- Select all `NewsEvent` of type `EVENT_TYPE` with `impact_level >= LEVEL` in date range.
- Compute average/index/market reaction across windows.
- Compute distribution (mean, median, std dev, percentiles).

**Historical news analysis:**
- Sentiment trends over time.
- Fraction of NIFTY-relevant news that is BULLISH vs BEARISH.

**Signal validation:**
- "When signal engine says 'BUY PE after bearish news', what is actual win rate?"
- Compare signal outcomes against news sentiment and reaction data.

**Backtesting research:**
- "Does the signal engine's news adjustment (±8 pts) improve or degrade signal accuracy?"

### 16.2 Important Trading Principle

**Historical correlation does NOT guarantee future profitability.** Research findings inform model refinement and risk management. They do not constitute trading advice or performance guarantees.

### 16.3 Data Requirements for Research

- Complete `NewsEvent` + `NewsArticle` history (2+ years).
- Complete `NewsMarketReaction` data (requires market data backfill).
- Signal engine output history (already in `TradeSignal` model).
- Market OHLCV data (already in `MarketRecord` model).

---

## 17. MARKET MOOD — IMPLEMENTATION PLAN

### 17.1 Current Problem

Current `_compute_sentiment()` uses only top 25 articles. An irrelevant article ("local temple festival") counts the same as relevant news ("RBI policy decision").

### 17.2 Proposed Mood Formula

```
mood_score = 50 + weighted_average(
    sentiment_score × india_relevance × impact_score × confidence × freshness_weight
) × 5
```

Where the sum is over all articles with `freshness_status IN {FRESH, CURRENT}` and `india_relevance >= 0.1`.

### 17.3 Label Mapping

- >= 70 → BULLISH
- >= 57 → MILDLY BULLISH
- >= 43 → NEUTRAL
- >= 30 → MILDLY BEARISH
- < 30 → BEARISH

### 17.4 Mood Components Displayed

- Mood score (0–100) with label
- **Relevance-weighted** bull/bear/neutral counts
- Top contributing events (which news is driving the mood)
- Confidence in mood (how many high-confidence articles contributed)
- Freshness status

### 17.5 Mood and Stale Data

Articles past their freshness window are **excluded from mood calculation entirely**. Including stale news creates a mood that reflects yesterday's events.

### 17.6 Classification: FACT vs RECOMMENDATION vs OWNER DECISION

| Component | Classification |
|-----------|---------------|
| Weighted formula using relevance × impact × confidence × freshness | FACT (Phase-2 recommendation, implementable as-is) |
| Weight coefficients (0.25, 0.30, 0.25, 0.20) | RECOMMENDATION (needs owner approval) |
| India relevance threshold for mood inclusion (0.1) | OWNER DECISION |
| Whether to exclude low-confidence articles entirely | OWNER DECISION |
| Mood label thresholds (70/57/43/30) | FACT (carried from current implementation) |

---

## 18. SECTOR MOOD — IMPLEMENTATION PLAN

### 18.1 Current Problem

Current `_sectors()` uses keyword matching: "AI" → IT sector. False attribution. An article about "AI regulation" mentioning AI in general context gets attributed to IT without evidence of Indian IT company involvement.

### 18.2 Proposed Sector Model

```
NewsArticle
  └── sector_relevance: map {SECTOR_NAME: {score: float, confidence: float, evidence: list}}
```

### 18.3 Sector Attribution Rules

**High confidence (score >= 0.7):**
- Article explicitly names a company in the sector (e.g., "TCS" → IT).
- Article explicitly names the sector (e.g., "banking sector stocks" → BANKING).

**Medium confidence (0.3–0.7):**
- Article discusses a topic with known sector linkage (e.g., "crude oil" → OIL_GAS).
- Article discusses a policy affecting a sector (e.g., "GST collection" → BANKING/FINANCIAL_SERVICES).

**Low confidence (< 0.3):**
- Topic mentions a sector keyword without specific evidence.
- These are **hints**, not attributions. Appear in "possible sectors" field.

### 18.4 Sector Mood Aggregation

```
sector_mood_score = SUM(sentiment_score × sector_confidence × impact_score × confidence) / SUM(sector_confidence × impact_score × confidence)
```

Only articles with `sector_confidence >= 0.3` contribute to sector mood.

### 18.5 Use Existing Mappings Where Possible

- `NIFTY_STOCKS` and `SECTOR_ORDER` from `marketdata/screener_data.py` — use for stock-to-sector mapping.
- `marketdata.IndexConfig` — use for index identification.
- Do NOT create duplicate sector mappings if authoritative mappings already exist.

### 18.6 Sector Confidence Display

Each sector in the UI shows:
- Sector mood score and label
- Number of articles with HIGH confidence attribution
- Number of articles with LOW confidence hints (separately shown)
- Top contributing events

---

## 19. UI MIGRATION — IMPLEMENTATION PLAN

### 19.1 Design Principles (from Phase-2)

1. **Relevance-first ordering**: Breaking market-relevant news at top.
2. **Dimension visibility**: Each article shows relevance, impact, freshness, confidence.
3. **Context over headlines**: Traders need "which index/sector is affected" at a glance.

### 19.2 Recommended UI Sections

| Section | What | Data Source | Refresh |
|---------|------|-------------|---------|
| Breaking News Ticker | Top-priority breaking events | `NewsArticle` (impact >= HIGH, fresh) | 30s |
| News Feed | Full feed ordered by relevance×freshness×impact | `NewsArticle` (fresh/current) | 60s |
| Market Mood Gauge | Relevance-weighted sentiment | Aggregated `NewsAnalysis` | 60s |
| Index/Sector Impact | Per-index and per-sector impact | Aggregated `NewsMarketMapping` | 60s |
| Event Timeline | Chronological events with impact levels | `NewsEvent` | 5min |
| Freshness Indicators | Per-article freshness badge | `NewsArticle.freshness_status` | 60s |
| Historical Context | "How did market react to similar events?" | `NewsMarketReaction` | On-demand |

### 19.3 Frontend Proxy

React frontend proxies through FastAPI port 8003. New API endpoints serve canonical model data. Frontend migration occurs in Phase 4 (after API stabilization).

### 19.4 UI Migration Risk

- **Phase 4 UI migration is the riskiest phase** because it involves template changes requiring Daphne restart per AGENTS.md.
- Plan UI migration for off-peak hours or maintenance window.

---

## 20. NEWS → SIGNAL INTEGRATION

### 20.1 Current Behavior

`signal_engine.py:688–719`:
```python
news_score = get_news_sentiment_score()  # 0-100, 50 neutral
news_adj = int((news_score - 50) / 7)    # ±8 adjustment
if direction == "CE" and news_score < 25: return None  # BLOCK
if direction == "PE" and news_score > 75: return None  # BLOCK
except Exception: pass  # SILENT FAILURE
```

### 20.2 Target Behavior

```python
news_context = NewsRelevanceService.get_context(index, direction)
# Returns: {sentiment_score, india_relevance, impact_level, confidence, time_horizon}
news_adj = news_context.sentiment_score × news_context.india_relevance × news_context.impact_score × 8
news_adj = max(-8, min(8, news_adj))
if news_context.confidence < 0.3:
    news_adj = news_adj / 2  # Low-confidence news has reduced influence
if news_context.india_relevance < 0.1:
    news_adj = 0  # Irrelevant to Indian markets
```

### 20.3 Migration Risk

- **Risk:** Changing signal behavior could affect trading outcomes.
- **Mitigation:** Phase 5 (Signal shadow comparison) — run old and new logic side-by-side, compare outputs, only activate when results match within tolerance.

### 20.4 Rollback Strategy

If new signal integration produces worse results:
- Revert to `get_news_sentiment_score()` (old function, preserved as adapter).
- Toggle feature flag to disable new integration.

### 20.5 Hard Boundary

```
NEWS (facts) → CONTEXT/EVIDENCE → SIGNAL ENGINE (multi-factor) → RISK ENGINE → EXECUTION
```

News must NOT directly trigger BUY/SELL. News must NOT bypass signal engine's multi-factor confirmation. News must NOT modify AutoTrade parameters without risk engine approval.

---

## 21. AUTOTRADE SAFETY

### 21.1 Protection Mechanisms

| Threat | Protection |
|--------|-----------|
| Bad news classification | Impact level must be >= MEDIUM + confidence >= 0.5 to affect any AutoTrade parameter |
| Stale news | Freshness check: articles past freshness window excluded from AutoTrade context |
| Duplicate news | Dedup prevents duplicate impact assessment |
| Missing news | If news system unavailable, AutoTrade continues with other factors only |
| Classifier failure | `sentiment_label = "UNKNOWN"` → AutoTrade ignores news context entirely |
| RSS outage | Freshness check fails → news context excluded → AutoTrade proceeds normally |

### 21.2 Fail-Safe Behavior

- **If news system is completely unavailable:** AutoTrade proceeds with non-news factors only. `news_integration_status = "FAILED"` logged. Trading is NOT blocked by news system failure.
- **If news system returns conflicting data:** Use the highest-confidence source. If confidence < threshold, ignore news context.
- **If news system returns HIGH impact but stale:** Use stale data only for information, not for blocking or modifying trades.

### 21.3 Explicit Protection Rules

1. AutoTrade never reads raw sentiment as a trading signal.
2. AutoTrade uses `impact_level` and `freshness_status` as risk inputs only.
3. HIGH-impact breaking news could trigger `max_open_trades` reduction or `daily_loss_limit` tightening — but only through the risk engine, not directly.
4. News context is ONE input among many (OI, VIX, PCR, technicals). It is never the sole factor.

---

## 22. API MIGRATION

### 22.1 Current API Endpoints

| Endpoint | View | Auth | Notes |
|----------|------|------|-------|
| `/api/news/` | `news_api` | **None** | Unauthenticated, amplification vector |
| `/marketdata/news/` | `news_page` | Login | Django template |
| `/marketdata/news/update/` | `update_news` | Login + POST | Force refresh |
| `/marketdata/news/sector-sentiment/` | `sector_sentiment_view` | Login | |
| `/marketdata/news/ai/analyze-news/` | `ai_analyze_news` | Login | |
| `/marketdata/news/ai/sentiment-stats/` | `news_sentiment_stats` | Login | |
| `/marketdata/news/ai/latest-alert/` | `latest_news_alert` | Login | |

### 22.2 Future Canonical API

| Endpoint | Description | Auth |
|----------|-------------|------|
| `/api/news/v2/articles` | List NewsArticle with filters | Login |
| `/api/news/v2/articles/{id}` | Single article with full analysis | Login |
| `/api/news/v2/events` | NewsEvent list | Login |
| `/api/news/v2/mood` | Market mood calculation | Login |
| `/api/news/v2/sectors` | Sector mood breakdown | Login |
| `/api/news/v2/impact` | Impact summary | Login |
| `/api/news/v2/reaction/{event_id}` | Market reaction data | Login |
| `/api/news/v2/refresh` | Force refresh (POST + auth) | Login |

### 22.3 Compatibility Period

- Old `/api/news/` endpoint kept active during transition, returns both old and new format.
- Old endpoints marked as `deprecated` in response headers.
- Frontend migrated in Phase 4 (after API stabilization).
- Old endpoints removed in Phase 7 (after frontend migration complete).

### 22.4 Security Fix

**`/api/news/` must get `@login_required` immediately** (see Phase-2 DEF-02). This is a P1 security fix that should be applied before or during Phase 1.

---

## 23. TELEGRAM

### 23.1 Current State

`telegram_service.py:841–854`:
```python
try:
    from marketdata.news_engine import fetch_news  # ← DOES NOT EXIST
    news = fetch_news(max_items=3)
    ...
except Exception:
    pass  # SILENT
```

### 23.2 Target State

Rebuild using canonical `NewsArticle` model:
```python
try:
    from marketdata.news_article_service import get_recent_articles
    news = get_recent_articles(limit=3, min_india_relevance=0.3)
    if news:
        lines.append("<b>📰 Latest News:</b>")
        for n in news:
            icon = sentiment_icon(n.sentiment_label)
            lines.append(f"  {icon} {n.title[:90]} [{n.impact_level}]")
except Exception:
    logger.warning("Telegram news failed: %s", e)
```

### 23.3 Recommendation

Telegram should consume **canonical news events** (not raw RSS articles). This ensures:
- Only market-relevant articles are sent (india_relevance >= threshold).
- Impact level is shown so users know significance.
- Sentiment label is accurate (from canonical analysis, not keyword scoring).

---

## 24. OBSERVABILITY

### 24.1 Operational Metrics

| Metric | Type | Purpose | Alert Threshold |
|--------|------|---------|-----------------|
| `feed_success_rate` | Gauge (0–1) | Feed success percentage | < 0.7 for 3 cycles |
| `feed_latency_p95` | Gauge (seconds) | P95 fetch latency | > 30s |
| `articles_per_feed` | Histogram | Distribution per feed | Drop >50% from baseline |
| `duplicate_rate` | Gauge (0–1) | Fraction duplicates | > 0.3 |
| `classification_failure_rate` | Gauge (0–1) | Fraction with UNKNOWN sentiment | > 0.1 |
| `cache_hit_rate` | Gauge (0–1) | Redis cache hit ratio | < 0.5 |
| `stale_data_ratio` | Gauge (0–1) | Fraction past freshness window | > 0.2 |
| `timestamp_failure_rate` | Gauge (0–1) | Fraction with missing timestamps | > 0.1 |
| `sentiment_distribution` | Histogram | BULLISH/BEARISH/NEUTRAL/MIXED | Sudden shift >2σ |
| `high_impact_count` | Counter | HIGH/CRITICAL per hour | Baseline +3σ |
| `pipeline_cycle_duration` | Histogram | Fetch→storage time | > 5 minutes |
| `event_creation_rate` | Counter | New events per hour | Baseline ±3σ |
| `llm_fallback_count` | Counter | LLM fallback triggers | >20% of articles |
| `llm_failure_count` | Counter | LLM failures | >5% of triggers |
| `db_write_failure_count` | Counter | DB write errors | >0 |
| `consumer_read_errors` | Counter | Signal/UI read errors | >0 |

### 24.2 Dashboard Recommendations

- **Feed health:** Per-source success rate, latency, failure count.
- **Pipeline health:** Articles fetched → normalized → analyzed → stored throughput.
- **Mood trend:** Mood score over time with freshness overlay.
- **Impact event log:** Timeline of HIGH/CRITICAL events with market reaction (when available).
- **Confidence trend:** Average confidence over time (degrading confidence = model drift).

### 24.3 Audit Logging

Every pipeline stage logs: `article_id`, `stage`, `timestamp`, `duration_ms`, `success`/`failure`, `output_summary`.

---

## 25. TEST STRATEGY

### 25.1 Unit Tests

| Test | Target | Description |
|------|--------|-------------|
| `test_score_with_negation` | SentimentAnalyzer | "no rate cut" does not score bullish |
| `test_score_with_concession` | SentimentAnalyzer | "surged but concerns remain" → MIXED |
| `test_relevance_named_entity` | MarketRelevanceService | "TCS earnings" → IT sector >= 0.7 |
| `test_relevance_generic_topic` | MarketRelevanceService | "global markets" → india_relevance < 0.3 |
| `test_impact_vs_sentiment` | ImpactScorer | RBI policy → impact HIGH regardless of sentiment |
| `test_dedup_same_article` | DeduplicationService | Same URL → same event |
| `test_dedup_syndicated` | DeduplicationService | Same story, different outlet → same event |
| `test_dedup_different_events` | DeduplicationService | Different stories → different events |
| `test_timestamp_missing` | TimestampService | Missing published_at → UNCERTAIN, not "now" |
| `test_freshness_transition` | FreshnessService | FRESH → AGING → STALE over time |
| `test_confidence_calculation` | ConfidenceCalculator | High keyword density → high confidence |
| `test_geopolitical_not_high_impact` | ImpactScorer | "Israel tourism" → LOW india_relevance, LOW impact |

### 25.2 Regression Test: "Getting away from gunshots"

**Purpose:** Verify geopolitical keywords alone cannot establish high Indian-market impact.

**Test case:** Article "Getting away from gunshots" (The Hindu) with keywords "war", "conflict".

**Expected result:**
- `sentiment_label`: BEARISH (keywords "war" and "conflict" match BEARISH_KW) — this is correct for sentiment.
- `india_relevance`: < 0.2 (no Indian market entities, no India-specific context).
- `impact_level`: LOW or MEDIUM (not HIGH/CRITICAL) because india_relevance is low.
- `impact_breadth`: LOCALIZED (not MARKET_WIDE or GLOBAL).
- `nifty_relevance`: < 0.2
- `india_relevance`: < 0.2

**This test must pass** to confirm the new relevance model prevents irrelevant geopolitical articles from distorting Market Mood and signal integration.

### 25.3 Integration Tests

| Test | Description |
|------|-------------|
| `test_pipeline_end_to_end` | RSS fetch → canonical event → analysis → storage |
| `test_signal_engine_context` | Signal engine reads canonical model, gets relevance-weighted context |
| `test_execution_engine_impact` | Execution engine reads canonical model, gets impact data |
| `test_mood_calculation` | Mood gauge uses relevance-weighted sentiment |
| `test_market_reaction` | Event → reaction calculation against historical OHLCV |

### 25.4 Failure Tests

| Test | Description |
|------|-------------|
| `test_all_feeds_fail` | Empty feed + stale data + "unavailable" message |
| `test_partial_feed_failure` | Working feeds continue, failed sources marked |
| `test_classifier_fails` | Article stored with UNKNOWN sentiment |
| `test_redis_failure` | Pipeline continues without cache |
| `test_duplicate_event` | Same event reported by multiple sources → single event |
| `test_no_news_vs_system_failed` | Verify "NO NEWS" ≠ "NEWS SYSTEM FAILED" |

### 25.5 Historical Tests

| Test | Description |
|------|-------------|
| `test_event_study_nifty_rbi` | Average NIFTY reaction after RBI events |
| `test_sentiment_versioning` | v1 and v2 analyses coexist |
| `test_retention_purge` | Articles older than 2 years archived/purged |

---

## 26. ROLLOUT STRATEGY

### Phase A: Shadow Mode

- New pipeline runs alongside old pipeline.
- New pipeline writes to `NewsArticle`, `NewsEvent`, `NewsAnalysis` tables.
- Old pipeline continues serving UI and signals.
- Compare outputs: new vs old sentiment, relevance, impact, mood.
- **Duration:** 2 weeks.
- **No user-facing changes.**

### Phase B: Dual-Write

- New pipeline writes to both new tables AND `MarketNews` (via adapter).
- Old pipeline continues unchanged.
- Consumers (signal engine, execution engine) still read old data.
- Verify data consistency between old and new.
- **Duration:** 2 weeks.

### Phase C: Read Comparison

- Create comparison endpoints that return both old and new analysis side-by-side.
- Signal engine runs both old and new news context in parallel.
- Compare signal outputs. If divergence > threshold, log and investigate.
- **Duration:** 2 weeks.

### Phase D: UI Migration

- Deploy new news page with unified sections.
- Old `news_page` still available at `/marketdata/news/`.
- New page at `/marketdata/news/intelligence/` (new URL).
- **Duration:** 2–4 weeks.

### Phase E: Signal Shadow Comparison

- Signal engine uses new news context but does NOT apply it to trading.
- Compare old signal output (without news) vs new signal output (with news context).
- Verify news context improves signal accuracy.
- **Duration:** 2 weeks.

### Phase F: Canonical System Activation

- Switch signal engine to read from canonical model.
- Switch execution engine to read from canonical model.
- Old `get_news_sentiment_score()` preserved as adapter.
- **Duration:** 1 week.

### Phase G: Legacy Pipeline Retirement

- Remove old `MarketNews` writes (feed `fetch_and_save_news` pipeline).
- Keep `MarketNews` table for historical data access.
- Remove `fetch_market_news` and `refresh_news_engine` Celery tasks.
- Remove old `RSS_FEEDS` list from `news_engine.py`.
- **Duration:** 1 week.

---

## 27. ROLLBACK STRATEGY

### Phase A Rollback

- **Trigger:** New pipeline produces significantly different sentiment/impact (>20% divergence).
- **Action:** Stop new pipeline. Keep old pipeline running.
- **Data safety:** New tables preserved; no data lost.
- **User impact:** None (shadow mode only).
- **Trading impact:** None.

### Phase B Rollback

- **Trigger:** Dual-write causes DB errors or data corruption.
- **Action:** Stop new pipeline writes. Keep `MarketNews` writes only.
- **Data safety:** `MarketNews` remains primary. New tables kept for reference.
- **User impact:** None.
- **Trading impact:** None.

### Phase C Rollback

- **Trigger:** Signal comparison shows new news context degrades signal accuracy.
- **Action:** Disable new signal context. Keep old signal engine.
- **Data safety:** Both signal outputs logged.
- **User impact:** None (signal not yet using new context).
- **Trading impact:** None.

### Phase D Rollback

- **Trigger:** New UI has rendering issues or performance problems.
- **Action:** Switch back to old `news_page`. Remove new URL.
- **Data safety:** New page data still in DB.
- **User impact:** Temporary UI regression.
- **Trading impact:** None (UI only).

### Phase E/F Rollback

- **Trigger:** New signal context causes trading losses in comparison.
- **Action:** Revert to `get_news_sentiment_score()`. Toggle feature flag off.
- **Data safety:** News context preserved in new tables.
- **User impact:** Signal behavior reverts to current.
- **Trading impact:** Reverts to current behavior.

### Phase G Rollback

- **Trigger:** Legacy retirement causes missing data in consumers.
- **Action:** Restore `MarketNews` writes via `fetch_market_news` task.
- **Data safety:** `MarketNews` data restored.
- **User impact:** Minimal.
- **Trading impact:** Minimal.

### Critical Protection

**AutoTrade, signal generation, and broker execution are ALWAYS protected:**
- Feature flags control new pipeline activation per component.
- Old `news_engine` functions preserved as adapters until Phase 7 completes.
- Database migrations are additive only (no destructive changes).
- Configuration toggles enable/disable new pipeline per component.

---

## 28. PERFORMANCE

### 28.1 RSS Fetch Frequency

- Current: 10 feeds × 2 tasks = 20 fetches per 3 min during market hours.
- Unified: 10 feeds × 1 task = 10 fetches per 3 min.
- **Reduction: 50% fewer RSS fetches.**

### 28.2 Database Writes

- Current: ~5–20 articles per `save_articles_to_db()` call (MarketNews).
- Unified: ~10–80 articles per cycle (NewsArticle + NewsEvent + NewsAnalysis + NewsEntity + NewsMarketMapping).
- **Increase:** More write operations per article due to normalized model.
- **Mitigation:** Batch writes within single transaction. `NewsEntity` and `NewsMarketMapping` writes are separate but batched.

### 28.3 Classification Workload

- Current: `_score()` + `_categories()` + `_sectors()` + `_high_impact()` per article.
- Unified: Same functions + relevance + confidence + horizon per article.
- **Increase:** ~2× classification time per article.
- **Mitigation:** Concurrent processing via ThreadPoolExecutor. ~2 min per cycle for 80 articles.

### 28.4 LLM Workload

- Only triggered for articles with confidence < 0.3, MIXED sentiment, or HIGH/CRITICAL impact.
- Expected: ~10–20% of articles trigger LLM fallback.
- With cap of 10 LLM calls per cycle: max 10 LLM calls per 3 min.
- **Cost:** ~$0.01–0.05 per cycle (depends on LLM provider and model).

### 28.5 Redis Usage

- Current: 2 cache keys (`news_engine:bundle_v2`, `news_engine:sector_sentiment`).
- Unified: Additional keys per entity type.
- **Increase:** More granular cache keys. TTL 240s for all.
- **Mitigation:** Cache stampede protection via `cache.add()` with lock.

### 28.6 Celery Workload

- Current: 2 tasks × 10 feeds = 20 concurrent HTTP requests per 3-min cycle.
- Unified: 1 task × 10 feeds = 10 concurrent HTTP requests per 3-min cycle.
- **Reduction: 50% fewer Celery task invocations.**

### 28.7 API Response Size

- Current `/api/news/`: returns up to 20 articles with title, url, source, sentiment, score, hi, categories, published.
- Unified `/api/news/v2/articles`: returns up to 20 articles with full analysis fields.
- **Increase:** ~2–3× larger response due to additional fields.
- **Mitigation:** Pagination, field selection, compression.

### 28.8 Infrastructure Requirements

- **Current deployment is sufficient** for the unified pipeline.
- No additional infrastructure needed.
- Single Daphne server on port 8002.
- Single Celery worker.
- Redis DB 2.
- SQLite database (estimated 4.5GB for 2 years of data).

---

## 29. SECURITY

### 29.1 API Authentication

- **Immediate fix:** `news_api()` at `views.py:3786` must get `@login_required`.
- **Future:** All `/api/news/v2/*` endpoints require authentication.
- **Rate limiting:** Add per-user rate limiting to prevent abuse.
- **Manual refresh:** `refresh=1` parameter requires authenticated POST only.

### 29.2 RSS SSRF Protection

- `Article` class in `fetch_and_save_news()` makes HTTP requests to RSS URLs.
- **Risk:** If an RSS feed is compromised to point to internal URLs, SSRF is possible.
- **Mitigation:** Validate URLs against allowlist of known RSS domains. Disallow non-HTTP/HTTPS protocols.

### 29.3 Source Allowlist

- `NewsSource.is_active` flag controls which sources are fetched.
- **Never fetch from unregistered sources.**
- **Source URL validation:** Only allow URLs matching registered `NewsSource.url`.

### 29.4 HTML Sanitization

- Article titles and content rendered in templates.
- Django templates auto-escape by default.
- **Verify:** Ensure `news_api` JSON responses don't inject scripts into frontend.
- Frontend must escape JSON strings before rendering.

### 29.5 LLM Prompt Injection Protection

- Article text sent to LLM for sentiment analysis.
- **Risk:** Article could contain prompt injection attempts.
- **Mitigation:** System prompt is fixed and immutable. User input passed as parameter, not concatenated into prompt. Output parsed as structured JSON with strict schema validation.

### 29.6 Rate Limiting

- Per-user API rate limiting for `/api/news/v2/*` endpoints.
- Per-IP rate limiting for unauthenticated endpoints.
- Manual refresh endpoint limited to authenticated users only.

### 29.7 Cache Stampede Protection

- `cache.add()` (set only if key doesn't exist) with lock.
- If cache expires, first request fetches, subsequent requests wait for result.
- Stale-while-revalidate: serve stale data while async refresh triggers.

### 29.8 Safe External URL Handling

- All RSS URLs validated against allowlist.
- No user-submitted URLs processed without validation.
- HTTP requests timeout after 12 seconds (existing `socket.setdefaulttimeout(12)`).
- Redirects followed but limited to 5 hops.

---

## 30. IMPLEMENTATION SEQUENCE

| Phase | Goal | Files Likely Affected | Models Affected | APIs Affected | Tests Required | Risk | Rollback |
|-------|------|----------------------|-----------------|---------------|----------------|------|----------|
| **Phase 1** | Canonical model | `marketdata/models.py`, migration | NewsSource, NewsEvent, NewsArticle, NewsAnalysis, NewsEntity, NewsMarketMapping, NewsMarketReaction, NewsAnalysisVersion, NewsSourceHealth | None | Model definition tests | Medium | Drop new tables |
| **Phase 2** | Unified ingestion | `marketdata/news_engine.py`, `marketdata/tasks.py`, `accounts/tasks.py` | All new models | None | Feed fetch tests, dedup tests | High | Revert to separate tasks |
| **Phase 3** | Classification/relevance | New service files, `marketdata/news_engine.py` | NewsAnalysis | None | Classification tests, relevance tests, sentiment tests | High | Fallback to `_score()` |
| **Phase 4** | UI redesign | `marketdata/views.py`, templates, `marketdata/urls.py` | Read-only | `/marketdata/news/` | UI tests, template tests | Medium | Restore old template |
| **Phase 5** | Market reaction | New service, `marketdata/models.py` | NewsMarketReaction | New API | Reaction tests, OHLCV tests | Medium | Disable reaction tracker |
| **Phase 6** | Historical research | New API endpoints | Read-only | New research API | API tests, aggregation tests | Low | Research endpoints return empty |
| **Phase 7** | Trading integration | `accounts/signal_engine.py`, `marketdata/execution_engine.py`, `marketdata/master_signal_engine.py`, `marketdata/alert_engine.py`, `accounts/telegram_service.py` | Read-only | All | Integration tests, end-to-end tests | High | Revert to `get_news_sentiment_score()` |

---

## 31. OWNER DECISION REGISTER

### A. Engineering Facts (Established by Forensic Audit)

- Two disconnected news pipelines exist (`news_engine` RSS bundle + `MarketNews` DB).
- Signal engine and AutoTrade query `MarketNews` (empty DB); UI queries `news_engine` (live RSS).
- Telegram news integration is broken (`fetch_news` import does not exist).
- `/api/news/` has no authentication.
- `MarketNews` has only `published_dt`; no pipeline timestamps.
- Sentiment computed on top 25 articles while UI shows 80 total counts.
- Signal engine `except Exception: pass` silently ignores news failures.
- `fetch_and_save_news` has a Celery task (`fetch_market_news`) but produces always-neutral sentiment.
- `HIGH_IMPACT_KW` is a simple keyword list, not context-aware.
- Market Mood uses raw article counts, not relevance-weighted sentiment.
- `get_sentiment()` is a dead stub returning "Neutral".
- `MarketEvent` (accounts) is a calendar, not the news article store.
- `NewsMarketImpact` and `VolatilityEvent` already exist as market data bridge models.

### B. Architecture Recommendations (Engineering)

- Unified canonical pipeline with 12 separated dimensions.
- `NewsEvent` + `NewsArticle` + `NewsAnalysis` model structure.
- Hybrid sentiment (rules + LLM fallback).
- Evidence-based market relevance (not keyword-only).
- Impact model independent of sentiment.
- Relevance-weighted Market Mood.
- Market reaction data pipeline for research.
- Versioning for analysis evolution.
- Comprehensive observability and failure handling.
- Single unified Celery task replacing two overlapping tasks.

### C. Product Decisions (Owner Approval Required)

| # | Decision | Options | Default |
|---|----------|---------|---------|
| 1 | Add paid data providers? | Free RSS only / Add Reuters / Add premium feeds | Free RSS only |
| 2 | LLM sentiment mandatory or fallback? | Rules only / Hybrid / LLM mandatory | Hybrid (rules + LLM fallback) |
| 3 | Freshness window thresholds? | Per event type / Fixed 1-hour / Customizable | Per event type (BREAKING=30min, INTRADAY=4h, etc.) |
| 4 | Market Mood confidence threshold? | 0.3 / 0.5 / 0.7 | 0.3 |
| 5 | Retention period for reaction data? | 1 year / 2 years / 5 years | 2 years |
| 6 | Entity extraction approach? | Regex / NLP library / Hybrid | Regex (initial), NLP (future) |
| 7 | Real-time market reaction? | Batch / Real-time WebSocket / Both | Batch initially |
| 8 | Budget for infrastructure? | Current single-server / Redis cluster / Separate worker nodes | Current single-server |
| 9 | Should `event_time` be mandatory? | Yes (with UNCERTAIN flag) / No (allow NULL) | Yes (with UNCERTAIN flag) |
| 10 | User customization of relevance? | No / Per-user sector watchlist / Full customization | No |
| 11 | Mood label thresholds (70/57/43/30)? | Keep current / Adjust | Keep current |
| 12 | Confidence weight coefficients (0.25/0.30/0.25/0.20)? | Adjust | Phase-2 recommendation |
| 13 | LLM max articles per cycle? | 10 / 20 / No cap | 10 |
| 14 | Should news block trading? | YES / NO / Configurable per user | Keep current |
| 15 | Purge policy for 2+ year data? | Auto-purge / Manual approval only | Manual approval only |

### D. Trading-Rule Decisions (Owner Approval Required)

| # | Decision | Options | Default |
|---|----------|---------|---------|
| 16 | Can news affect signal scoring? | YES / NO / Configurable per user | YES (current behavior) |
| 17 | Can news block trading? | YES / NO / Configurable per user | YES (current: <25 blocks CE, >75 blocks PE) |
| 18 | Allowed market scopes for news impact? | LOCALIZED / SECTOR / INDEX / MARKET_WIDE / GLOBAL | All |
| 19 | Max impact level that can affect AutoTrade? | MEDIUM / HIGH / CRITICAL | HIGH |
| 20 | News freshness requirement for trading impact? | FRESH only / FRESH+CURRENT / All | FRESH+CURRENT |
| 21 | Should news sentiment be used in AutoTrade? | YES / NO / Context only | Context only |
| 22 | Max articles per mood calculation? | 25 / 50 / 80 / All fresh/current | All fresh/current (relevance-weighted) |
| 23 | Should historical reaction data influence current signals? | YES / NO / Research only | Research only |

### E. Items Engineering Must NOT Invent

- **Trading rules:** Do not invent new signal logic, entry/exit criteria, or position sizing rules.
- **Profitability claims:** Do not claim historical correlation implies future profitability.
- **Broker integration changes:** Do not modify AutoTrade execution logic.
- **UI mockups:** Do not create pixel-perfect UI designs. Section 19 describes components and data flow, not visual design.
- **Signal engine adjustments:** Do not modify the ±8 adjustment logic directly. Propose how news context should feed the existing engine, but let signal engine owners decide implementation.
- **Market data sources for reaction:** Do not assume real-time market data feeds beyond what exists (`MarketRecord`, `optionchain` data).
- **Entity lists:** Do not hard-code specific company/sector lists as final business rules. Use them as examples.
- **Source weights:** Do not create arbitrary source weighting schemes. Use existing `RSS_FEEDS` weights as starting point.
- **Impact thresholds:** Do not set impact level thresholds without owner approval.
- **Relevance thresholds:** Do not set relevance thresholds without owner approval.

---

## 32. FINAL RECOMMENDATION

### 32.1 Immediate Actions (No Code Changes)

1. **Product owner reviews Section 31 (Owner Decision Register)** and approves/rejects each decision.
2. **Product owner reviews Section 30 (Implementation Phases)** and approves the phase timeline.
3. **Engineering confirms** that the 12-dimension separation model aligns with product mental model.
4. **Engineering confirms** that the trading boundary model (Section 20) is acceptable.
5. **Apply P1 security fix:** Add `@login_required` to `news_api()` at `views.py:3786`.

### 32.2 Design Philosophy Summary

The unified Market News Intelligence System should:

- **Separate concerns rigorously:** sentiment ≠ relevance ≠ impact ≠ confidence ≠ freshness ≠ horizon ≠ reaction ≠ trading signal.
- **Be evidence-based:** Every relevance mapping, sentiment label, and impact level must have traceable evidence.
- **Preserve uncertainty:** Missing timestamps, low-confidence classifications, and ambiguous sentiment are stored as such — never fabricated.
- **Distinguish system failure from "no news":** A failed pipeline must be visible, not silently converted to neutral market mood.
- **Preserve the trading boundary:** News provides context; the signal engine decides action.
- **Support research without claiming profitability:** Historical reaction data validates models, not trading strategies.
- **Be operably observable:** Every pipeline stage is measurable, alertable, and auditable.
- **Evolve without destroying history:** Versioning, additive migrations, and immutable analyses.

### 32.3 Starting Point

All design decisions are grounded in forensic audit evidence:
- Current `news_engine.py` (RSS feeds, `_score`, `_categories`, `_sectors`, `_high_impact`, `get_news_intelligence`, `compute_sector_sentiment`).
- Current `views.py` (news_page, news_api, update_news, fetch_and_save_news, calculate_impact, get_sentiment).
- Current `models.py` (MarketNews model with only `published_dt`).
- Current `signal_engine.py` (±8 adjustment, block thresholds 25/75).
- Current `master_signal_engine.py` (_build_macro_news_signal, macro_cats).
- Current `execution_engine.py` (detect_news_impact querying MarketNews).
- Current `telegram_service.py` (broken `fetch_news` import).
- Current Celery beat schedule (refresh_news_engine every 3 min, fetch_market_news every 3 min).
- Current Redis cache keys (news_engine:bundle_v2, news_engine:sector_sentiment, TTL 4 min).

**This is an implementation plan only. Nothing herein modifies code, database, APIs, frontend, signals, or trading logic.**

---

*Document generated 2026-09-21. Based on forensic audit `TRADEASSIST_PRO_MARKET_NEWS_FORENSIC_AUDIT_2026-09-21.md` and Phase-2 architecture `TRADEASSIST_PRO_MARKET_NEWS_PHASE2_ARCHITECTURE_2026-09-21.md`. All claims about current behavior reference actual repository evidence. UNVERIFIED items are marked as such.*
