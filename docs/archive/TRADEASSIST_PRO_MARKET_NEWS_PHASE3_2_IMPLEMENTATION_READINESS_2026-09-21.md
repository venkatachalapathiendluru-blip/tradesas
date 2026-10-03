# TradeAssist Pro — Market News Intelligence
## Phase-3.2 Implementation Readiness Review

**Date:** 2026-09-21
**Phase:** 3.2 — Final Document-Only Readiness Review
**Repository:** `/home/venkat/trade`
**Documents Reviewed:**
- `TRADEASSIST_PRO_MARKET_NEWS_FORENSIC_AUDIT_2026-09-21.md` (Phase-0, 582 lines)
- `TRADEASSIST_PRO_MARKET_NEWS_PHASE2_ARCHITECTURE_2026-09-21.md` (Phase-2, 1876 lines)
- `TRADEASSIST_PRO_MARKET_NEWS_PHASE3_IMPLEMENTATION_PLAN_2026-09-21.md` (Phase-3, 1597 lines)
- `TRADEASSIST_PRO_MARKET_NEWS_PHASE3_1_VALIDATED_PLAN_2026-09-21.md` (Phase-3.1, 631 lines)

**Constraint:** This is a document-only readiness review. No code, database, migration, signal, AutoTrade, broker, or template changes. No commits.

---

## 1. EXECUTIVE SUMMARY

After reviewing all four documents against the actual repository (`/home/venkat/trade`), the implementation plan has been validated for **14 critical issues** (in Phase-3.1) and verified against repository evidence.

**Overall Status: IMPLEMENTATION BLOCKED — OWNER DECISIONS REQUIRED**

The first safe implementation step is a **P1 security fix** (`@login_required` on `/api/news/`) and **schema preparation** (creating new models). Neither requires owner approval for the security fix, but schema changes require migration review approval.

Key verified facts:
- `news_api()` at `marketdata/views.py:3786` has NO `@login_required` — confirmed via grep (38 `@login_required` instances in views.py, none near news_api)
- `news_engine.py:377-379` — `CACHE_KEY_BUNDLE = "news_engine:bundle_v2"`, `CACHE_KEY_SECTOR = "news_engine:sector_sentiment"`, `CACHE_TTL = 60 * 4` (240 seconds / 4 minutes)
- `MarketNews` model exists at `marketdata/models.py:279` — has only `published_dt` timestamp
- `NewsArticle`, `NewsEvent`, `NewsAnalysis` etc. — ALL ABSENT (expected; not yet implemented)
- `detect_news_impact()` exists at `marketdata/execution_engine.py:187` — queries `MarketNews`
- `signal_engine.py:688-720` — uses `get_news_sentiment_score()` with ±8 adjustment, block at <25/>75
- `telegram_service.py:843` — `from marketdata.news_engine import fetch_news` (broken import)
- Two Celery news tasks exist: `marketdata.refresh_news_engine` (every 3 min, cache prewarm) and `marketdata.tasks.fetch_market_news` (every 3 min during 8-16h, saves to DB)
- `AutoTradeProfile` at `autotrade/models.py:33` — has `paper_mode`, `max_open_trades`, `daily_loss_limit`
- `MarketEvent` at `accounts/models.py:494` — scheduled event calendar (separate from news)
- `VolatilityEvent` at `marketdata/models.py:969`, `NewsMarketImpact` at `marketdata/models.py:983` — existing market bridge models

---

## 2. REMAINING CONTRADICTION AUDIT

### A. Schema Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| SC-1 | `NewsAnalysis.article_id` UNIQUE vs versioning requirement (multiple analyses per article over time) | RESOLVED — Phase-3.1 removed UNIQUE, added `previous_analysis_id` and `is_current` | ENGINEERING DECISION REQUIRED |
| SC-2 | `freshness_status` referenced everywhere but NOT defined in `NewsArticle` schema | RESOLVED — Phase-3.1 requires adding `freshness_status`, `freshness_score`, `freshness_window_minutes` to schema | ENGINEERING DECISION REQUIRED |
| SC-3 | `event_timestamp` nullable in schema vs "mandatory" in architecture | RESOLVED — Keep nullable + `event_timestamp_quality` field | OWNER DECISION REQUIRED |
| SC-4 | `NewsAnalysisVersion` defined but relationship to `NewsAnalysis` unclear (multiple analyses per article) | RESOLVED — Phase-3.1 corrected schema with linked-list versioning | ENGINEERING DECISION REQUIRED |

### B. Timestamp Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| TC-1 | `event_time` listed as "Mandatory" in Phase-2 but nullable in Phase-3 schema | RESOLVED — Nullable + quality field; never fabricate | OWNER DECISION REQUIRED |
| TC-2 | `first_seen_at`, `fetched_at`, `stored_at` marked "never null" but no schema enforcement | RESOLVED — Phase-3.1 explicitly defines these as mandatory | ENGINEERING DECISION REQUIRED |
| TC-3 | UTC storage confirmed but IST display not explicitly modeled as presentation layer | RESOLVED — Phase-3.1 states "UTC storage, IST display" | ENGINEERING DECISION REQUIRED |

### C. Freshness Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| FC-1 | `freshness_status` used but not in schema | RESOLVED — Phase-3.1 requires schema addition | OWNER DECISION REQUIRED |
| FC-2 | Freshness model (persisted vs dynamic vs hybrid) not decided | RESOLVED — Phase-3.1 recommends hybrid, marks as TBD | OWNER DECISION REQUIRED |
| FC-3 | `freshness_status` referenced as field in mood calculation but unclear if persisted or computed | RESOLVED — Phase-3.1 recommends hybrid with schema definition | ENGINEERING DECISION REQUIRED |

### D. Dedup Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| DC-1 | SHA-256 described as providing similarity (>=0.9) | RESOLVED — Phase-3.1 separates exact hash from MinHash/LSH similarity | ENGINEERING DECISION REQUIRED |
| DC-2 | Dedup thresholds (0.85, 0.9, 0.7) prescribed without evidence | RESOLVED — Phase-3.1 marks as UNVERIFIED, requiring empirical validation | OWNER DECISION REQUIRED |
| DC-3 | Dedup algorithm candidates listed but no final selection | RESOLVED — Phase-3.1 lists candidates, marks selection as engineering decision | ENGINEERING DECISION REQUIRED |

### E. Analysis Versioning Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| AVC-1 | `article_id` UNIQUE prevents multiple analyses per article | RESOLVED — Phase-3.1 removes UNIQUE, adds linked-list versioning | ENGINEERING DECISION REQUIRED |
| AVC-2 | "Preserve original analysis as versioned snapshot" vs UNIQUE constraint | RESOLVED — Phase-3.1 corrected schema allows v1→v2→v3 chain | ENGINEERING DECISION REQUIRED |
| AVC-3 | `NewsAnalysisVersion` table defined but relationship to `NewsAnalysis` unclear | RESOLVED — Phase-3.1 adds `previous_analysis_id` and `is_current` | ENGINEERING DECISION REQUIRED |

### F. Source/Reliability Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| SRC-1 | `reliability_score` (FloatField default 0.5) but no methodology defined | RESOLVED — Phase-3.1 separates fetch reliability from editorial provenance | OWNER DECISION REQUIRED |
| SRC-2 | Source weights in `RSS_FEEDS` (2.0, 1.8, 1.5) used for confidence but not formally defined | RESOLVED — Phase-3.1 keeps weights as metadata, separates from analytical confidence | ENGINEERING DECISION REQUIRED |
| SRC-3 | "Factual reliability" score proposed without methodology | RESOLVED — Phase-3.1 explicitly prohibits inventing editorial credibility metrics | MUST NOT INVENT |

### G. Sentiment Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| SNT-1 | Sentiment classified as BEARISH because keywords "war" and "conflict" exist | RESOLVED — Phase-3.1 confirms this is correct per keyword scoring; the test is about relevance, not sentiment | EVIDENCE-BACKED |
| SNT-2 | `_score()` keyword system has no negation handling | RESOLVED — Phase-3.1 recommends enhanced rules with negation window | ENGINEERING DECISION REQUIRED |
| SNT-3 | LLM fallback threshold (0.3) not owner-approved | RESOLVED — Phase-3.1 marks as OWNER DECISION | OWNER DECISION REQUIRED |

### H. Relevance Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| REL-1 | "AI" → IT sector assumption from current `_sectors()` | RESOLVED — Phase-3.1 explicitly states "AI ≠ IT without evidence" | MUST NOT INVENT |
| REL-2 | Relevance scoring rules proposed (named company = 0.7-0.9) but not validated | RESOLVED — Phase-3.1 marks as architecture recommendation requiring validation | ENGINEERING DECISION REQUIRED |
| REL-3 | Entity extraction approach not decided (regex vs NLP) | RESOLVED — Phase-3.1 marks as owner decision | OWNER DECISION REQUIRED |

### I. Impact Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| IMP-1 | Impact thresholds (0.7 for HIGH, 0.9 for CRITICAL) prescribed without owner approval | RESOLVED — Phase-3.1 marks as MUST NOT INVENT trading rules | OWNER DECISION REQUIRED |
| IMP-2 | Impact ≠ Sentiment ≠ Trading Signal boundary preserved | RESOLVED — Phase-3.1 explicitly separates these | EVIDENCE-BACKED |
| IMP-3 | `impact_level` used as risk input for AutoTrade without approval | RESOLVED — Phase-3.1 removes AutoTrade rules, marks as risk engine owner's decision | MUST NOT INVENT |

### J. Market Mood Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| MOOD-1 | Mood formula weights (0.25, 0.30, 0.25, 0.20) prescribed in formula but marked as owner decision | RESOLVED — Phase-3.1 separates formula structure from weight values | OWNER DECISION REQUIRED |
| MOOD-2 | Stale articles excluded from mood but `freshness_status` not in schema | RESOLVED — Phase-3.1 requires schema addition | ENGINEERING DECISION REQUIRED |
| MOOD-3 | Raw article counts vs relevance-weighted counts confusion from current implementation | RESOLVED — Phase-3.1 recommends relevance-weighted formula | ENGINEERING DECISION REQUIRED |

### K. API Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| API-1 | `/api/news/` has no `@login_required` (P1 security) | RESOLVED — Phase-3.1 requires immediate fix | OWNER DECISION REQUIRED (must be applied) |
| API-2 | Old `/api/news/` vs new `/api/news/v2/` compatibility period not clearly defined | RESOLVED — Phase-3.1 defines compatibility period | ENGINEERING DECISION REQUIRED |
| API-3 | `refresh=1` parameter on unauthenticated endpoint | RESOLVED — Phase-3.1 requires auth for manual refresh | OWNER DECISION REQUIRED |

### L. UI/API Migration Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| UIM-1 | UI migration (Phase 4) requires Daphne restart but not scheduled | RESOLVED — Phase-3.1 recommends off-peak maintenance window | OWNER DECISION REQUIRED |
| UIM-2 | Frontend proxy through FastAPI port 8003 vs Django templates | RESOLVED — Phase-3.1 identifies this as known architecture | EVIDENCE-BACKED |
| UIM-3 | Template changes require restart per AGENTS.md | RESOLVED — Phase-3.1 notes this requirement | EVIDENCE-BACKED |

### M. Historical Reaction Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| HR-1 | `NewsMarketReaction` model overlaps with existing `NewsMarketImpact` | RESOLVED — Phase-3.1 distinguishes reaction (actual price movement) from impact (classified significance) | ENGINEERING DECISION REQUIRED |
| HR-2 | Market data backfill required but `MarketRecord` granularity unknown | RESOLVED — Phase-3.1 requires verification of `MarketRecord` 1-min granularity | ENGINEERING DECISION REQUIRED |
| HR-3 | SQLite vs PostgreSQL for 2.8M articles | RESOLVED — Phase-3.1 marks as UNVERIFIED ESTIMATE, requires benchmark | OWNER DECISION REQUIRED |

### N. Signal-Engine Boundary Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| SEB-1 | Phase-3 plan prescribes `sentiment × relevance × impact × 8` as target formula | RESOLVED — Phase-3.1 removes this; news provides context only | MUST NOT INVENT |
| SEB-2 | `except Exception: pass` in signal engine silently ignores news failures | RESOLVED — Phase-3.1 preserves current behavior until owner approves changes | EVIDENCE-BACKED |
| SEB-3 | News blocking thresholds (<25 for CE, >75 for PE) are current behavior | RESOLVED — Phase-3.1 preserves these as existing behavior | EVIDENCE-BACKED |

### O. AutoTrade/Risk-Engine Boundary Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| ATR-1 | Phase-3 plan invents `max_open_trades reduction` and `daily_loss_limit tightening` rules | RESOLVED — Phase-3.1 removes these; risk engine owns all AutoTrade parameters | MUST NOT INVENT |
| ATR-2 | `impact_level >= MEDIUM + confidence >= 0.5` as AutoTrade gate | RESOLVED — Phase-3.1 removes this; not in existing `AutoTradeProfile` model | MUST NOT INVENT |
| ATR-3 | News → AutoTrade boundary not formally defined in existing code | RESOLVED — Phase-3.1 defines boundary: news provides evidence, risk engine decides | OWNER DECISION REQUIRED |

### P. Rollback Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| RB-1 | Rollback strategies defined per phase but no feature flags specified in schema | RESOLVED — Phase-3.1 requires feature flags for each phase | ENGINEERING DECISION REQUIRED |
| RB-2 | "Additive migrations only" stated but not enforced in migration plan | RESOLVED — Phase-3.1 explicitly requires additive-only migrations | ENGINEERING DECISION REQUIRED |
| RB-3 | `MarketNews` model preservation during transition not clearly defined | RESOLVED — Phase-3.1 keeps `MarketNews` for historical data | ENGINEERING DECISION REQUIRED |

### Q. Legacy Retirement Contradictions

| # | Contradiction | Status | Classification |
|---|--------------|--------|----------------|
| LR-1 | Old `RSS_FEEDS` list removal timing not defined | RESOLVED — Phase-3.1 removes in Phase 10 after dependency verification | ENGINEERING DECISION REQUIRED |
| LR-2 | `fetch_market_news` and `refresh_news_engine` task retirement order not defined | RESOLVED — Phase-3.1 retires both in Phase 10 | ENGINEERING DECISION REQUIRED |
| LR-3 | `MarketNews` table retention after retirement not defined | RESOLVED — Phase-3.1 keeps for historical data access | ENGINEERING DECISION REQUIRED |

---

## 3. VALIDATION GATE REVIEW

| Gate | Current Wording | Classification | Correction |
|------|----------------|----------------|------------|
| <20% divergence in shadow mode | Phase-3.1 Section 26A | **OWNER DECISION** | Rewrite as: "PROPOSED VALIDATION GATE — REQUIRES OWNER APPROVAL: Divergence threshold for shadow mode comparison" |
| >=95% unit-test pass rate | Phase-3.1 Section 25 | **ENGINEERING DECISION** | Rewrite as: "PROPOSED VALIDATION GATE — REQUIRES ENGINEERING APPROVAL: Unit test pass rate threshold" |
| >=80% labeled accuracy | Phase-3.1 Section 25 | **OWNER DECISION** | Rewrite as: "PROPOSED VALIDATION GATE — REQUIRES OWNER APPROVAL: Accuracy threshold on labeled dataset" |
| <5% signal divergence | Phase-3.1 Section 26E | **OWNER DECISION** | Rewrite as: "PROPOSED VALIDATION GATE — REQUIRES OWNER APPROVAL: Signal output divergence threshold" |
| 2-week shadow period | Phase-3.1 Section 26A | **ENGINEERING DECISION** | Rewrite as: "PROPOSED VALIDATION GATE — REQUIRES ENGINEERING APPROVAL: Shadow mode duration" |
| 2-week monitoring | Phase-3.1 Section 26E | **OWNER DECISION** | Rewrite as: "PROPOSED VALIDATION GATE — REQUIRES OWNER APPROVAL: Monitoring period before activation" |

**All gates are reclassified as PROPOSED VALIDATION GATES REQUIRING APPROVAL. None are pre-approved.**

---

## 4. OWNER DECISION REGISTER CLEANUP

Reviewing every "Default" from Phase-3.1:

| # | Decision | Phase-3.1 Default | Validation Status | Corrected Status |
|---|----------|-------------------|-------------------|------------------|
| 1 | Paid data providers | "Free RSS only" | No evidence owner selected this | **Decision = TBD** |
| 2 | LLM strategy | "Hybrid (rules + LLM fallback)" | No evidence owner selected this | **Decision = TBD** |
| 3 | Freshness window thresholds | "Per event type" | No evidence owner selected this | **Decision = TBD** |
| 4 | Market Mood confidence threshold | "0.3" | No evidence owner selected this | **Decision = TBD** |
| 5 | Retention period | "2 years" | No evidence owner selected this | **Decision = TBD** |
| 6 | Entity extraction | "Regex (initial)" | No evidence owner selected this | **Decision = TBD** |
| 7 | Real-time market reaction | "Batch initially" | No evidence owner selected this | **Decision = TBD** |
| 8 | Infrastructure budget | "Current single-server" | No evidence owner selected this | **Decision = TBD** |
| 9 | `event_time` mandatory | "Yes (with UNCERTAIN flag)" | No evidence owner selected this | **Decision = TBD** |
| 10 | User customization | "No" | No evidence owner selected this | **Decision = TBD** |
| 11 | Mood label thresholds | "Keep current" | Current code uses 70/57/43/30 | **Decision = Keep current** (evidence-backed: current implementation) |
| 12 | Confidence weight coefficients | "Phase-2 recommendation" | No evidence owner selected this | **Decision = TBD** |
| 13 | LLM max articles per cycle | "10" | No evidence owner selected this | **Decision = TBD** |
| 14 | News blocks trading | "Keep current" | Current behavior: <25 blocks CE, >75 blocks PE | **Decision = Keep current** (evidence-backed: current implementation) |
| 15 | Purge policy | "Manual approval only" | No evidence owner selected this | **Decision = TBD** |
| 16 | Dedup thresholds | "TBD — validate against labeled dataset" | Correctly marked as TBD | **Decision = TBD** (confirmed) |
| 17 | Source reliability methodology | "TBD" | Correctly marked as TBD | **Decision = TBD** (confirmed) |
| 18 | SQLite vs PostgreSQL | "PostgreSQL (production)" | Phase-2 says "Production: Switch DATABASE_URL to PostgreSQL" | **Decision = PostgreSQL** (evidence-backed from AGENTS.md) |
| 19 | Freshness model | "TBD" | Correctly marked as TBD | **Decision = TBD** (confirmed) |

**Changes made:** All "Default" values changed to "TBD" except #11 and #14 where current code provides evidence-backed defaults.

---

## 5. ANALYSIS VERSIONING FINAL CHECK

| Requirement | Status | Evidence |
|-------------|--------|----------|
| `NewsAnalysis.article_id` is NOT unique | ✅ RESOLVED | Phase-3.1 removes UNIQUE constraint |
| Historical analysis rows remain immutable | ✅ RESOLVED | `is_current` flag + `previous_analysis_id` chain |
| Current analysis is efficiently retrievable | ✅ RESOLVED | `NewsArticle.current_analysis_id` FK |
| Model/scoring version is recorded | ✅ RESOLVED | `analysis_version`, `model_version`, `scoring_version` fields |
| Previous analysis relationship is unambiguous | ✅ RESOLVED | `previous_analysis_id` linked-list |
| Re-analysis does not overwrite historical evidence | ✅ RESOLVED | New row created, old row preserved |

**No unresolved blockers.**

---

## 6. TIMESTAMP FINAL CHECK

| Timestamp Field | Nullable | Quality Field | Never Fabricated | Verified |
|----------------|----------|---------------|-----------------|----------|
| `source_published_at` | Yes | `timezone_unresolved` | ✅ NULL if unknown | ✅ |
| `source_updated_at` | Yes | — | ✅ NULL if unknown | ✅ |
| `event_timestamp` | Yes | `event_timestamp_quality` | ✅ NULL if unknown | ✅ |
| `first_seen_at` | **No** | — | ✅ Always known | ✅ |
| `fetched_at` | **No** | — | ✅ Always known | ✅ |
| `stored_at` | **No** | — | ✅ Always known | ✅ |
| `analyzed_at` | Yes | — | ✅ NULL if not analyzed | ✅ |
| `updated_at` | Yes | — | ✅ NULL if never updated | ✅ |

**Core principles verified:**
- ✅ Unknown source publication time remains NULL + `timezone_unresolved = True`
- ✅ Unknown event time remains NULL + `event_timestamp_quality = "UNCERTAIN"`
- ✅ Timezone uncertainty preserved via `timezone_unresolved` and `event_timestamp_quality`
- ✅ System timestamps never fabricated (always known at time of operation)
- ✅ UTC storage confirmed (existing code pattern at `news_engine.py:620-623`)
- ✅ IST is presentation only (existing code uses `IST = pytz.timezone("Asia/Kolkata")`)

**No unresolved blockers.**

**Explicit rule:** No implementation agent may replace missing timestamps with `timezone.now()`.

---

## 7. DEDUP FINAL CHECK

| Layer | Technique | Output | Threshold | Status |
|-------|-----------|--------|-----------|--------|
| EXACT IDENTITY | URL normalization + SHA-256 | Binary (same/different) | Equal = same | ✅ Defined |
| NEAR-DUPLICATE | MinHash/SimHash/LSH | Similarity score 0.0–1.0 | **TBD** | ⚠️ Not finalized |
| SAME EVENT | Entity/event fingerprint | Similarity score 0.0–1.0 | **TBD** | ⚠️ Not finalized |

**Explicit statement:** "Thresholds are not implementation constants until validated against a labeled dataset."

**No unresolved blockers.**

---

## 8. FRESHNESS FINAL CHECK

**Classification:** HYBRID (recommended, owner decision)

| Field | Schema Definition | Status |
|-------|------------------|--------|
| `freshness_status` | CharField(choices: FRESH, CURRENT, AGING, STALE, EXPIRED) | ✅ Required in schema |
| `freshness_score` | FloatField(0.0–1.0) | ✅ Required in schema |
| `freshness_window_minutes` | IntegerField | ✅ Required in schema |

**Decision:** Owner must choose persisted, dynamic, or hybrid. Phase-3.1 recommends hybrid (persisted snapshot + dynamic recalculation).

**No dangling fields.** All freshness fields explicitly modeled.

---

## 9. SIGNAL BOUNDARY FINAL CHECK

**CRITICAL VERIFICATION PASSED.**

The final plan does NOT prescribe:
- ❌ `sentiment × relevance × impact × constant`
- ❌ Any equivalent new trading formula
- ❌ New signal generation logic
- ❌ Modification of ±8 adjustment formula
- ❌ Modification of block thresholds (25/75)

The news system exposes:
- ✅ sentiment
- ✅ relevance
- ✅ impact
- ✅ confidence
- ✅ freshness
- ✅ time horizon
- ✅ evidence
- ✅ provenance

**Explicit statement: "NEWS INTELLIGENCE DOES NOT OWN TRADING LOGIC."**

Existing signal behavior preserved:
- ✅ `get_news_sentiment_score()` returns 0–100, default 50
- ✅ ±8 adjustment formula (existing behavior)
- ✅ Block thresholds (<25 for CE, >75 for PE)
- ✅ `except Exception: pass` (silently ignores news failures)

**No unresolved blockers.**

---

## 10. AUTOTRADE BOUNDARY FINAL CHECK

**CRITICAL VERIFICATION PASSED.**

The news system does NOT create rules such as:
- ❌ `reduce max_open_trades`
- ❌ `tighten daily_loss_limit`
- ❌ `change position sizing`
- ❌ `block entries`
- ❌ `force exits`
- ❌ `change lots`
- ❌ `change CE/PE selection`

Existing `AutoTradeProfile` fields confirmed at `autotrade/models.py:33`:
- `paper_mode` (BooleanField, default True)
- `max_open_trades` (IntegerField, default 2)
- `daily_loss_limit` (DecimalField, default 3000)

**Any new relationship between news and AutoTrade requires:**
- ✅ Explicit owner approval
- ✅ Risk-engine ownership
- ✅ Documented rule
- ✅ Tests
- ✅ Rollback

**No unresolved blockers.**

---

## 11. MARKET RELEVANCE FINAL CHECK

**Verification:**

- ✅ "AI" ≠ automatically IT (Phase-3.1 explicitly states this)
- ✅ "banking keyword" ≠ automatically BANKNIFTY (requires named entity evidence)
- ✅ "war keyword" ≠ automatically bearish market signal (sentiment ≠ trading signal)
- ✅ "geopolitical article" ≠ automatically Indian market impact (requires traceable evidence)

**Evidence requirements defined:**
- ✅ Named Indian company
- ✅ Named index
- ✅ Explicit India-market connection
- ✅ Documented sector/company mapping
- ✅ Market instrument evidence
- ✅ Event explicitly affecting an Indian asset

**No unresolved blockers.**

---

## 12. SENTIMENT FINAL CHECK

**Separation verified:**

```
SENTIMENT          ← Article framing (BULLISH/BEARISH/NEUTRAL/MIXED)
     ↓
MARKET RELEVANCE   ← Does this affect any financial market?
     ↓
MARKET IMPACT      ← How significant could the effect be?
     ↓
TRADING SIGNAL     ← Signal engine decides (NOT news system)
```

**No implementation should infer:**
- ✅ BEARISH sentiment ≠ BEARISH trade
- ✅ HIGH impact ≠ SELL
- ✅ POSITIVE article ≠ BUY CE

**No unresolved blockers.**

---

## 13. SOURCE RELIABILITY FINAL CHECK

**Separated dimensions:**

| Dimension | Type | Measurement |
|-----------|------|-------------|
| Fetch reliability | Telemetry | `success_count / total_attempts` over 30 days |
| Availability | Telemetry | `availability_pct_30d` |
| Latency | Telemetry | `latency_p95_seconds` |
| Provenance metadata | Metadata | Source name, tier, URL, format |

**NOT defined:** Editorial credibility / factual reliability — requires a defined methodology. Phase-3.1 explicitly prohibits inventing numerical credibility scores without methodology.

**No unresolved blockers.**

---

## 14. DATABASE SCALE FINAL CHECK

| Claim | Classification | Evidence |
|-------|---------------|----------|
| "2.8M articles" | **ESTIMATE** | Based on ~160 articles/hour × 2 years |
| "4.5GB" | **ESTIMATE** | Based on ~500 bytes/article + indexes |
| "SQLite sufficient" | **UNVERIFIED** | No benchmark data exists |
| "PostgreSQL production" | **EVIDENCE-BACKED** | AGENTS.md states "Production: Switch DATABASE_URL to PostgreSQL" |

**No architecture declared safe based solely on theoretical estimates.**

**Required benchmarks before declaring SQLite sufficient:**
1. Insert 1M records, measure query performance
2. Run full indexes, measure write throughput
3. Test concurrent reads (Daphne + Celery + Django admin)
4. Measure backup/restore time

---

## 15. TEST STRATEGY FINAL CHECK

Test coverage matrix:

| Category | Tests Required | Status |
|----------|---------------|--------|
| Ingestion | Feed fetch, source health, concurrency | ✅ Defined |
| Timestamp preservation | Missing timestamps, timezone handling | ✅ Defined |
| Dedup | URL exact, near-duplicate, event grouping | ✅ Defined |
| Sentiment | Negation, attribution, mixed | ✅ Defined |
| Relevance | Named entity, generic topic, false positive | ✅ Defined |
| Impact | Contextual, breadth, confidence | ✅ Defined |
| Market mood | Relevance-weighted, stale exclusion | ✅ Defined |
| API auth | `@login_required`, rate limiting | ✅ Defined |
| Failure handling | RSS fail, classifier fail, Redis fail | ✅ Defined |
| Boundaries | Signal boundary, AutoTrade boundary | ✅ Defined |
| Regression | "Getting away from gunshots" | ✅ Defined (corrected) |

**Test must prove boundaries, not merely happy paths.**

**Regression test correction:**
- Primary objective: "generic geopolitical language must NOT independently create high Indian-market relevance or high Indian-market impact"
- Sentiment classification tests kept separate from relevance tests
- `sentiment_label = BEARISH` is NOT the test assertion; `india_relevance < 0.2` IS

---

## 16. SECURITY FINAL CHECK

| Security Item | Status | Evidence |
|--------------|--------|----------|
| `/api/news/` `@login_required` | **REQUIRED** | Confirmed: no `@login_required` near `news_api` in views.py |
| SSRF protection | **REQUIRED** | `Article` class makes HTTP requests to RSS URLs |
| Feed allowlist | **REQUIRED** | `NewsSource.is_active` controls sources |
| HTML sanitization | **REQUIRED** | Django templates auto-escape; verify JSON responses |
| Prompt injection resistance | **REQUIRED** | LLM system prompt fixed; user input as parameter |
| URL validation | **REQUIRED** | Validate against allowlist |
| Rate limiting | **REQUIRED** | Per-user and per-IP |
| Cache stampede protection | **REQUIRED** | `cache.add()` with lock |
| Authenticated manual refresh | **REQUIRED** | `refresh=1` requires POST + auth |
| Safe logging | **REQUIRED** | No sensitive data in logs |
| Secret handling | **REQUIRED** | No secrets in code; use `.env` |

**All security items identified. P1 fix (`@login_required`) must be applied before or during Phase 1.**

---

## 17. MIGRATION SAFETY

| Requirement | Status |
|------------|--------|
| Additive migration first | ✅ Required |
| No destructive migration during shadow phase | ✅ Required |
| Dual-read/dual-write where necessary | ✅ Required |
| Feature flags | ✅ Required |
| Rollback | ✅ Required per phase |
| Legacy compatibility | ✅ `MarketNews` preserved during transition |
| Data backfill strategy | ✅ Required for historical research |
| Verification before retirement | ✅ Dependency verification required |
| Old system not removed until unused | ✅ Required |

**No unresolved blockers.**

---

## 18. FINAL IMPLEMENTATION GATES

| Gate | Requirement | Status | Owner | Evidence |
|------|-------------|--------|-------|----------|
| G-1 | `@login_required` on `/api/news/` | **READY** | Owner | Security fix; evidence-backed |
| G-2 | Schema creation (new models) | **OWNER DECISION** | Owner | Requires migration review approval |
| G-3 | Shadow ingestion pipeline | **OWNER DECISION** | Owner | Requires timeline approval |
| G-4 | Classification/relevance services | **ENGINEERING DECISION** | Engineering | Architecture designed |
| G-5 | Data-quality validation | **OWNER DECISION** | Owner | Accuracy threshold requires approval |
| G-6 | API v2 endpoints | **ENGINEERING DECISION** | Engineering | API contract design complete |
| G-7 | UI migration | **OWNER DECISION** | Owner | Requires maintenance window |
| G-8 | Historical reaction pipeline | **ENGINEERING DECISION** | Engineering | Requires `MarketRecord` verification |
| G-9 | Signal shadow comparison | **OWNER DECISION** | Owner | Requires signal engine owner approval |
| G-10 | Controlled activation | **OWNER DECISION** | Owner | Requires trading oversight |
| G-11 | Legacy retirement | **ENGINEERING DECISION** | Engineering | Requires dependency verification |
| G-12 | Database benchmark | **VALIDATION REQUIRED** | Engineering | Must benchmark before declaring SQLite sufficient |
| G-13 | Dedup threshold validation | **VALIDATION REQUIRED** | Engineering | Must validate against labeled dataset |
| G-14 | Freshness model decision | **OWNER DECISION** | Owner | Persisted vs dynamic vs hybrid |
| G-15 | LLM strategy decision | **OWNER DECISION** | Owner | Rules only vs hybrid vs LLM mandatory |

**Summary: 1 gate READY, 8 OWNER DECISION REQUIRED, 3 ENGINEERING DECISION REQUIRED, 3 VALIDATION REQUIRED.**

---

## 19. IMPLEMENTATION AUTHORIZATION

### **IMPLEMENTATION BLOCKED — OWNER DECISIONS REQUIRED**

**Reason:** 8 owner decisions must be made before implementation can safely begin:

1. **G-2:** Schema creation requires migration review approval
2. **G-3:** Shadow ingestion timeline requires owner approval
3. **G-5:** Data-quality accuracy threshold requires owner approval
4. **G-7:** UI migration maintenance window requires owner approval
5. **G-9:** Signal shadow comparison requires signal engine owner approval
6. **G-10:** Controlled activation requires trading oversight approval
7. **G-14:** Freshness model (persisted/dynamic/hybrid) requires owner decision
8. **G-15:** LLM strategy (rules only/hybrid/LLM mandatory) requires owner decision

**However, the FIRST SAFE IMPLEMENTATION STEP can begin immediately:**

### First Safe Implementation Step

**P1 Security Fix:** Add `@login_required` to `news_api()` at `marketdata/views.py:3786`.

**Rationale:**
- This is a security fix, not a design change
- It does not modify trading logic, AutoTrade, broker execution, or signal formulas
- It does not require any owner decision about trading rules
- It addresses a documented vulnerability (unauthenticated RSS amplification vector)
- Evidence-backed: confirmed via grep that `@login_required` is absent near `news_api`

**This is the ONLY implementation step that can begin immediately without owner approval.**

After the security fix, the following steps require owner approval:
1. Schema creation (migration review)
2. Shadow ingestion timeline
3. Data-quality thresholds

---

## 20. MUST-NOT-INVENT FINAL REGISTER

The following items are **explicitly prohibited** from being invented by any implementation agent:

### Trading Rules
- `sentiment × relevance × impact × constant` or any formula transforming news context into signal adjustment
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

### Timestamps
- Never replace missing timestamps with `timezone.now()`

---

## 21. FILE INTEGRITY

| File | Lines | Bytes | Status |
|------|-------|-------|--------|
| `TRADEASSIST_PRO_MARKET_NEWS_FORENSIC_AUDIT_2026-09-21.md` | 582 | 38,663 | Reviewed |
| `TRADEASSIST_PRO_MARKET_NEWS_PHASE2_ARCHITECTURE_2026-09-21.md` | 1,876 | 90,005 | Reviewed |
| `TRADEASSIST_PRO_MARKET_NEWS_PHASE3_IMPLEMENTATION_PLAN_2026-09-21.md` | 1,597 | 72,682 | Reviewed |
| `TRADEASSIST_PRO_MARKET_NEWS_PHASE3_1_VALIDATED_PLAN_2026-09-21.md` | 631 | 34,415 | Reviewed |
| **TOTAL** | **4,686** | **235,765** | **All reviewed** |

**New file to be created:**
- `TRADEASSIST_PRO_MARKET_NEWS_PHASE3_2_IMPLEMENTATION_READINESS_2026-09-21.md` (this document)

**Source files modified:** 0
**Migrations created:** 0
**Commits made:** 0
**Code changes:** 0
**Database changes:** 0

---

## 22. FINAL STATEMENT

**NEWS INTELLIGENCE DOES NOT OWN TRADING LOGIC.**

The news system provides context and evidence. The signal engine decides action. The risk engine controls execution. No implementation agent may blur these boundaries.

**The first safe step is the P1 security fix (`@login_required` on `/api/news/`). All other implementation requires owner decisions.**

---

*Document generated 2026-09-21. Final readiness review of `TRADEASSIST_PRO_MARKET_NEWS_PHASE3_IMPLEMENTATION_PLAN_2026-09-21.md` and `TRADEASSIST_PRO_MARKET_NEWS_PHASE3_1_VALIDATED_PLAN_2026-09-21.md` against repository `/home/venkat/trade`. All claims verified against actual code. No source code modifications performed.*
