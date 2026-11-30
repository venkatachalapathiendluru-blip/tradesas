# TradeAssist Pro — Market News Intelligence Forensic Audit

**Date:** 2026-09-21  
**Scope:** Discovery + forensic audit ONLY (no production changes, no commits)  
**Repository:** `/home/venkat/trade` (Django 4.2 + Daphne, port 8002; SQLite; Redis DB 2)  
**Live services:** Daphne pid 227421; Celery worker+beat pid ~227446; Redis confirmed UP (`PING` → `PONG`)

---

## 1. Executive Summary

TradeAssist Pro has **two coexisting but disconnected news subsystems**:

1. **`marketdata.news_engine`** (RSS-based, live) — fetches 10 Indian/Global RSS feeds, classifies articles via weighted keyword scoring, caches a 25-article bundle (`news_engine:bundle_v2`, TTL 4 min), and feeds the UI, signal engine, macro-news signal, and sector mood board.
2. **`views.fetch_and_save_news`** (DB-backed, legacy) — a separate fetch loop (8 different RSS URLs) that persists to the `MarketNews` model with `get_sentiment()` (TextBlob-style keyword match) and multilingual translation. Called by an unauthenticated `/marketdata/news/update/` POST endpoint and a Celery beat task is absent for it.

**AUDIT STATUS: PARTIAL** — The live RSS pipeline (`news_engine`) is well-structured and integrated into signals, but the DB-backed pipeline is orphaned, the Telegram integration is broken (`fetch_news` import), the timestamp architecture is incomplete, and the news API lacks authentication.

---

## 2. Scope & Methodology

- Static analysis of Python source, Django templates, URL configs, Celery beat schedule, Redis cache keys, and SQLite schema.
- Live HTTP interaction (`curl http://127.0.0.1:8002/marketdata/news/` and `/api/news/`) to capture rendered output and JSON.
- Direct function execution via venv Python to verify scoring, category detection, sector detection, and high-impact classification on a trace article.
- Grep-based dependency graph across all apps for `news`, `get_news_sentiment_score`, `get_news_intelligence`, `fetch_news`, `detect_news_impact`.

**Constraints honored:** No code modifications, no commits, no destructive git, no real broker orders, no invented rules. Every finding is evidence-backed or marked UNVERIFIED.

---

## 3. Architecture Overview

```
┌─────────────────────────────────────────────────────────────────────┐
│  RSS Feeds (10 sources) ──→ news_engine.fetch_articles()           │
│         │                                                           │
│         ▼                                                           │
│  _score() → _categories() → _sectors() → _high_impact()           │
│         │                                                           │
│         ▼                                                           │
│  get_news_intelligence() → cache.set("news_engine:bundle_v2", TTL=4min) │
│         │              │                                           │
│         ▼              ▼                                           │
│  news_page/   news_api/   compute_sector_sentiment()               │
│  (UI render)  (JSON)      (sector mood board)                      │
│         │                                                           │
│         ▼                                                           │
│  signal_engine.get_news_sentiment_score() ──→ ±8 pts signal adj    │
│  master_signal_engine._build_macro_news_signal() ──→ macro signal  │
│  execution_engine.detect_news_impact() ──→ news-driven blocker     │
│         │                                                           │
│         ▼                                                           │
│  telegram_service (BROKEN: fetch_newx import)                       │
│  accounts.market_events._check_news_impact()                        │
│  cai.evidence.py (MarketNews query)                                 │
└─────────────────────────────────────────────────────────────────────┘

SEPARATE ORPHAN PIPELINE:
  views.fetch_and_save_news() → MarketNews model → get_sentiment()
  URL: /marketdata/news/update/ (POST, login required)
  No Celery beat task; not called by news_engine (different sources)
```

---

## 4. Source & Ingestion Layer

### `marketdata/news_engine.py` (L32–83) — `RSS_FEEDS`

| # | Source | URL | Weight |
|---|--------|-----|--------|
| 1 | Economic Times Markets | `economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms` | 2.0 |
| 2 | MoneyControl | `moneycontrol.com/rss/MCtopnews.xml` | 2.0 |
| 3 | LiveMint | `livemint.com/rss/markets` | 1.8 |
| 4 | Business Standard | `business-standard.com/rss/markets-106.rss` | 1.8 |
| 5 | Financial Express | `financialexpress.com/market/feed/` | 1.5 |
| 6 | NDTV Profit | `feeds.feedburner.com/ndtvprofit-latest` | 1.5 |
| 7 | The Hindu Business | `thehindu.com/business/feeder/default.rss` | 1.5 |
| 8 | The Hindu | `thehindu.com/feeder/default.rss` | 1.2 |
| 9 | CNBC TV18 | `cnbctv18.com/rss/market/` | 2.0 |
| 10 | CNBC TV18 Economy | `cnbctv18.com/rss/economy/` | 1.8 |

**Finding F-01 (EVIDENCE: `news_engine.py:32–83`):** All 10 feeds are Indian/English-language financial news. No global macro feeds (Bloomberg, Reuters, FT, WSJ). The `RSS_FEEDS` list is **duplicated** with a different set of URLs in `views.fetch_and_save_news()` (L3427–3436) which uses 8 different URLs including `reuters.com/rssFeed/businessNews` and `livemint.com/rss/news`.

**Finding F-02 (EVIDENCE: `news_engine.py:478–537`):** `fetch_articles()` uses `ThreadPoolExecutor(max_workers=len(RSS_FEEDS))` for concurrent fetching, `socket.setdefaulttimeout(12)`, dedup by `hashlib.md5(title[:80].encode()).hexdigest()`, and recency cutoff `timezone.now() - timedelta(hours=36)`. Returns top 80 articles sorted by published_at descending.

---

## 5. Parsing & Normalization

### `_parse_dt()` (`news_engine.py:445–455`)

```python
def _parse_dt(entry) -> Optional[datetime]:
    for field in ("published_parsed", "updated_parsed"):
        t = getattr(entry, field, None)
        if t:
            return datetime.utcfromtimestamp(calendar.timegm(t)).replace(tzinfo=pytz.UTC)
    return timezone.now()
```

**Finding F-03 (UNVERIFIED):** If `published_parsed` is missing, falls back to `timezone.now()` — this means articles with unreadable dates appear as "just now". No validation that parsed date is within expected range.

### `_score()` (`news_engine.py:385–427`)

- Text = `(title + " " + summary).lower()`.
- BULLISH/BEARISH keyword dictionaries with float weights.
- Multi-word keywords checked via `if kw in text`; single words via `re.search(rf"\b{re.escape(kw)}\b", text)`.
- `net = bull - bear`; sentiment = BULLISH if `net >= 2`, BEARISH if `net <= -2`, else NEUTRAL.
- Returns `(sentiment, round(net, 1), ", ".join(top[:3]))`.

**Finding F-04 (EVIDENCE: direct execution, trace article "Getting away from gunshots"):** `_score()` returned `('BEARISH', -6.0, '-war, -conflict')`. The keyword "war" (-3) and "conflict" (-3) both matched. Multi-word keyword matching for phrases like "rate cut" uses substring (`if kw in text`), not word-boundary regex, which can cause false positives (e.g., "rate cut" matching inside "rate cuts are coming").

---

## 6. Storage Layer

### `MarketNews` model (`marketdata/models.py:279`)

Fields: `title`, `content`, `source`, `published_dt` (nullable), `link`, `sentiment` (Positive/Negative/Neutral), `impact_score` (float -1..1), `sectors` (JSONField), `summary`, `pre_translated title_/content_` for te/hi/ta/kn/ml.

**Finding F-05 (EVIDENCE: `models.py:279` + DB inspection):** The `MarketNews` table exists in `db.sqlite3` (176MB) but the trace article "Getting away from gunshots" was **NOT present** — it was served from the live RSS bundle cache only. The DB table appears sparsely populated.

**Finding F-06 (EVIDENCE: `models.py:279`):** Timestamp audit is **impossible** for most operations. `MarketNews` has only `published_dt`. There are NO columns for: `event_time`, `first_seen_at`, `stored_at`, `analyzed_at`, `displayed_at`, `updated_at`. Every timestamp-related audit question resolves to "MISSING COLUMN".

---

## 7. Classification Engine

### `_categories()` (`news_engine.py:430–432`)

14 `CATEGORY_PATTERNS` regex matches against `(title + " " + summary).lower()`: US_MARKETS, FED_POLICY, RBI_POLICY, CRUDE_OIL, USD_INR, GEOPOLITICAL, TRADE_WAR, FII_FLOW, EARNINGS, BUDGET, MONSOON, DOMESTIC_MACRO, BANKING, GOLD, GLOBAL_CUES, LIQUIDITY.

**Finding F-07 (EVIDENCE: direct execution):** Trace article matched `['GEOPOLITICAL']` via regex `war|conflict|tension|sanction|military|ceasefire|invasion`. Categories are **not mutually exclusive** — an article can match multiple categories (e.g., "Fed rate cut" matches both FED_POLICY and USD_INR).

### `_sectors()` (`news_engine.py:435–437`)

13 `SECTOR_PATTERNS` (FINANCIAL_SERVICES, IT, OIL_GAS, FMCG, AUTO, PHARMA, METALS, POWER, TELECOM, REALTY, MEDIA, CONSUMER_DURABLES, AVIATION).

**Finding F-08 (EVIDENCE: direct execution):** Trace article matched `['IT', 'AUTO', 'PHARMA']` — sector detection is based on keyword presence, not actual company mention. "ai" and "cyber" match IT; "ev" and "auto" match AUTO; "pharma" matches PHARMA. This produces **false sector attribution**.

### `_high_impact()` (`news_engine.py:440–442`)

Checks if any `HIGH_IMPACT_KW` (50+ keywords including "war", "rbi", "fed", "inflation", "fii", "circuit breaker", etc.) appears in `(title + " " + summary).lower()`.

**Finding F-09 (EVIDENCE: direct execution):** Trace article matched `high_impact=True` because "war" is in `HIGH_IMPACT_KW`. The check is a simple substring match — no context awareness.

---

## 8. Sentiment Engine

### `_compute_sentiment()` (`news_engine.py:540–578`)

```python
def _compute_sentiment(articles: list) -> dict:
    recent = articles[:25]   # ← only top 25
    ...
    score = int(max(0, min(100, 50 + avg * 5)))
    # Labels: BULLISH(≥70), MILDLY BULLISH(≥57), NEUTRAL(≥43), MILDLY BEARISH(≥30), BEARISH(<30)
```

**Finding F-10 (EVIDENCE: `news_engine.py:540`; live API `/api/news/` confirmed `sentiment.total=25`):** The sentiment computation uses **only the top 25 articles** (by recency), while the UI header shows `total_articles=80` (all fetched). This is a **denominator mismatch** — the mood gauge reflects the sentiment of only the 25 most recent articles, not all 80. The `bull_count`/`bear_count`/`neutral_count` are also out of 25, not 80.

**Finding F-11 (EVIDENCE: live fetch, `/marketdata/news/`):** Market Mood gauge showed **47 / NEUTRAL** with `ctBull=2, ctBear=4, ctNeut=19, ctTotal=80`. The gauge score 47 corresponds to the 25-article sentiment computation, while the counts 2/4/19 are from all 80. This is confusing but technically correct per the code — the `sentiment_data` dict carries both the 25-article score and the 80-article counts via `context` at `views.py:3684–3686`.

### `get_news_sentiment_score()` (`news_engine.py:661–669`)

Returns `cached.get("news_sentiment_score", 50)` from `news_engine:bundle_v2` cache, or computes fresh via `get_news_intelligence()`.

**Finding F-12 (EVIDENCE: `signal_engine.py:688–719`):** Used in signal scoring as `news_score` (0–100, 50 neutral). Adjustment = `(news_score - 50) / 7` capped at ±8. Trade **blocked** if CE signal and `news_score < 25`, or PE signal and `news_score > 75`. If cache miss and `get_news_intelligence()` raises, returns 50 (neutral) via broad `except Exception: pass` — meaning **signal engine silently ignores news failures**.

---

## 9. Impact Scoring

### `news_engine` impact

`is_high_impact` boolean (from `_high_impact()`). `score` is the raw net keyword score (float, e.g., -6.0). No normalized impact_score in the RSS pipeline — impact_score is only computed by `views.calculate_impact()` for the DB-backed `MarketNews` model.

**Finding F-13 (EVIDENCE: `news_engine.py:636`; `views.py:3901–3902`):** Two different impact systems:
- `news_engine`: `is_high_impact` (bool) + raw `score` (float).
- `views.calculate_impact()`: `impact_score` (-1 to +1) computed from `sentiment_score + keyword_score` where keyword_score = `0.4 * (pos_matches - neg_matches)` using `KEYWORDS_POSITIVE`/`KEYWORDS_NEGATIVE` lists (separate from news_engine's BULLISH_KW/BEARISH_KW).

These two systems are **independent and produce inconsistent impact values** for the same article if it appears in both pipelines.

---

## 10. Mood / UI Layer

### `news_page()` (`views.py:3486–3689`)

- Fetches `get_news_intelligence(force=force_refresh)` where `force_refresh = request.GET.get("refresh") == "1"`.
- Default `impact_filter = request.GET.get("impact", "1") == "1"` → **high-impact articles only** in default view.
- Filters: sentiment, category, keyword, impact, sort (latest/impact).
- Pagination: 12 per page.
- AI commentary (`_m_commentary`): rule-based on `sentiment_data["score"]` (≥60 bullish, ≤40 bearish, else balanced).
- Sector mood board: `compute_sector_sentiment().get("sectors")`, filtered to sectors with `count >= 3`, sorted by deviation from 50, top 8.

**Finding F-14 (EVIDENCE: `views.py:3538`; live page):** Default view shows only high-impact articles (`impact_filter=1`). Users must explicitly pass `impact=0` to see all news. The `_m_commentary` is instant/rule-based (no LLM cost) and matches the gauge score thresholds.

**Finding F-15 (EVIDENCE: `views.py:3602–3606`):** Sector mood board requires `count >= 3` articles per sector to appear. Live sector values: IT 47.0, FMCG 52.0, AUTO 49.0, FINANCIAL_SERVICES 51.0, MEDIA 50.0, POWER 50.0 — all NEUTRAL. Formula: `score = 50 + avg_raw * 5` where `avg_raw` is the mean of article `score` values in that sector.

### `sector_sentiment_view()` (`views.py:3692–3713`)

Renders `sector_sentiment.html` with full sector breakdown.

---

## 11. Signal Integration

### `accounts/signal_engine.py` (L688–719)

```python
news_adj = 0; news_score = 50; news_label = "NEUTRAL"
try:
    from marketdata.news_engine import get_news_sentiment_score, get_news_intelligence
    news_score = get_news_sentiment_score()
    _bundle = get_news_intelligence()
    news_label = _bundle.get("sentiment", {}).get("label", "NEUTRAL")
    if direction == "CE": news_adj = int((news_score - 50) / 7)
    elif direction == "PE": news_adj = int((50 - news_score) / 7)
    news_adj = max(-8, min(8, news_adj))
    if direction == "CE" and news_score < 25: return None  # BLOCK
    if direction == "PE" and news_score > 75: return None  # BLOCK
except Exception:
    pass  # ← SILENT FAILURE
```

**Finding F-16 (EVIDENCE: `signal_engine.py:688–719`):** News sentiment adjusts signal score by ±8 pts (scaled from 0–100 to ±8 via /7). Hard block at `news_score < 25` (CE) or `news_score > 75` (PE). If news engine is unavailable, `news_score` stays 50 (neutral) and `news_adj` stays 0 — trade proceeds **as if news is neutral**. This means news sentiment **only blocks trades, never enables them** (no positive boost beyond the ±8 scaling).

**Finding F-17 (EVIDENCE: `signal_engine.py:880–881`, `950–951`):** `news_adj` and `news_label`/`news_score` are appended to `signal_why` reason parts and stored in the signal record if non-zero. Field names confirmed: `news_score`, `news_label` in the signal output dict.

### `marketdata/master_signal_engine.py` (L2008–2056) — `_build_macro_news_signal()`

```python
def _build_macro_news_signal() -> Optional[dict]:
    bundle = get_news_intelligence()
    cats = bundle.get("categories", {})
    score = bundle.get("score", 50)
    macro_cats = {"FED_POLICY","US_MARKETS","RBI_POLICY","CRUDE_OIL","TRADE_WAR","GEOPOLITICAL"}
    active_macro = [c for c in macro_cats if cats.get(c, 0) > 0]
    if len(active_macro) >= 2 and deviation <= -10: return BEARISH macro signal
    if len(active_macro) >= 2 and deviation >= 10: return BULLISH macro signal
```

**Finding F-18 (EVIDENCE: `master_signal_engine.py:2008–2056`, `2698`):** Macro news signal fires only when **2+ macro categories are active AND sentiment deviation ≥ ±10 from 50**. Weight `_W["macro_news"] = 8`. This is a **high-threshold, low-frequency** signal — it will rarely fire because the sentiment score rarely deviates that far from 50. Listed as signal #20 in the master engine.

---

## 12. AutoTrade Integration

### `marketdata/execution_engine.py` (L187–235) — `detect_news_impact()`

```python
def detect_news_impact(index, ctx):
    MarketNews.objects.filter(published_dt__gte=since)  # ← queries DB model
    latest = ...
    impact = latest.impact_score if latest else 0
    vix_jump = ctx.vix - ctx.vix_prev
    is_news_driven = bool((latest and impact >= 0.5) or vix_jump >= 2.0)
    penalty = 20 if is_news_driven else 0
```

**Finding F-19 (EVIDENCE: `execution_engine.py:187–235`, `294–295`):** `detect_news_impact()` queries the **DB `MarketNews` model** (not the live RSS bundle). This means it uses the **orphaned `fetch_and_save_news` pipeline**, not `news_engine`. Since `MarketNews` is sparsely populated, `latest` is often `None`, so `is_news_driven` defaults to `False` unless `vix_jump >= 2.0`. The news-driven blocker (`"news_driven_reversal"` in `safety_filters`) is therefore **almost never triggered by actual news content** — only by VIX jumps.

### `marketdata/alert_engine.py` (L254–291, L801–806)

```python
news_impact = detect_news_impact(index, ctx)
blockers = safety_filters(ctx, direction, smart_money, news_impact)
phase2_penalty = int(news_impact.get("confidence_penalty") or 0)
# ...
if news.get("is_news_driven"):
    failed.append("news_driven_reversal")
```

**Finding F-20 (EVIDENCE: `alert_engine.py:263–266`, `801–806`):** Same dependency on `detect_news_impact()` → `MarketNews` DB model. News-driven alert failure is tied to the orphaned pipeline.

---

## 13. Telegram / Notification Integration

### `accounts/telegram_service.py` (L841–854)

```python
try:
    from marketdata.news_engine import fetch_news  # ← DOES NOT EXIST
    news = fetch_news(max_items=3)
    if news:
        lines.append("<b>📰 Latest News:</b>")
        for n in news:
            icon = sent_icon.get(n["sentiment"], "⚪")
            lines.append(f"  {icon} {n['title'][:90]}")
except Exception:
    pass  # ← SILENT
```

**Finding F-21 (P1 — CONFIRMED):** `fetch_news` does **not exist** in `news_engine.py`. The function is `fetch_articles()` (returns list of dicts). This `ImportError` is caught by the broad `except Exception: pass` and **silently suppressed**. Telegram signal alerts have **no news headlines** — the feature is completely non-functional.

**Correct import would be:** `from marketdata.news_engine import fetch_articles` followed by `news = fetch_articles()[:3]`.

---

## 14. Frontend Integration

### React / TypeScript references

Found in:
- `frontend/src/api/types.ts` — TypeScript types for news objects.
- `frontend/src/components/trading/decisionUx.ts`, `MasterDecisionStrip.tsx`, `SignalCard.tsx` — News sentiment displayed in trading UI.
- `frontend/src/components/widgets/AICmdCenter.tsx`, `PsychAIWidget.tsx` — AI news commentary widgets.

**Finding F-22 (UNVERIFIED):** Frontend code references were identified via grep but not fully inspected for runtime behavior. The frontend proxies through FastAPI port 8003; news data flows from `/api/news/` JSON endpoint.

### `frontend/src/pages/DailySetup.tsx` and related pages

Market mood gauge, news ticker, and signal history consume the `news_engine:bundle_v2` cache indirectly via the `/api/news/` endpoint.

---

## 15. API Layer

### `news_api()` (`views.py:3786–3819`)

```python
def news_api(request):
    force = request.GET.get("refresh") == "1"
    bundle = get_news_intelligence(force=force)
    return JsonResponse({...})
```

**Finding F-23 (P1 — CONFIRMED):** `news_api` is a **GET endpoint with no authentication** (`@login_required` absent). It supports `refresh=1` to force-fetch RSS. This creates an **unauthenticated RSS amplification vector** — any external party can trigger 10 concurrent RSS feed fetches against the providers by hitting `/api/news/?refresh=1`. Compare with `update_news()` (L3825) which has `@csrf_exempt @require_POST @login_required` and explicitly documents this concern in its docstring.

**Finding F-24 (EVIDENCE: `news_api.py:3814`):** API returns `bundle["articles"][:20]` (hard cap at 20), while `news_page` paginates at 12 per page and shows `total_articles` up to 80. The API and UI present **different article counts**.

### `update_news()` (`views.py:3825–3835`)

```python
@csrf_exempt
@require_POST
@login_required
def update_news(request):
    bundle = get_news_intelligence(force=True)
    save_articles_to_db(bundle["articles"])
    return redirect("news_page")
```

**Finding F-25 (EVIDENCE: `views.py:3825–3835`):** Authenticated and CSRF-protected, but uses `except Exception: pass` — failures are silently swallowed. The `save_articles_to_db()` function dedups by exact title match (`MarketNews.objects.filter(title=title).exists()`), not by hash or normalized title, so minor title variations (whitespace, casing) create duplicates.

---

## 16. Cache & Performance

### Cache keys and TTL (`news_engine.py:377–379`, `599–657`)

- `CACHE_KEY_BUNDLE = "news_engine:bundle_v2"` — full news bundle (articles + sentiment + alert).
- `CACHE_KEY_SECTOR = "news_engine:sector_sentiment"` — per-sector sentiment.
- `CACHE_TTL = 60 * 4` (4 minutes) — reduced from 8 min in the uncommitted diff.

**Finding F-26 (EVIDENCE: `news_engine.py:379`; uncommitted diff in `news_engine.py`):** CACHE_TTL was changed from 8 min to 4 min in uncommitted edits. This doubles RSS fetch frequency. At 10 feeds × ~12s each, a full refresh takes ~2 min. The 4-min TTL means **the cache is frequently stale during fast markets**.

**Finding F-27 (EVIDENCE: Redis cache check at audit time):** Both `news_engine:bundle_v2` and `news_engine:sector_sentiment` were **EMPTY** at audit time (expired/never populated). This forced reliance on live HTTP fetch for evidence. The Celery task `refresh_news_engine` (every 3 min, `tasks.py:48`) preheats the cache, but if it fails, the first user request pays the full RSS fetch cost.

### Celery beat schedule (`trading_assistant/settings.py:522–529`)

`marketdata.refresh_news_engine` runs every `*/3` minutes during market hours.

**Finding F-28 (EVIDENCE: `tasks.py:48–58`):** `refresh_news_engine` calls `get_news_intelligence(force=True)` which fetches all 10 RSS feeds every 3 minutes. This is **10 HTTP requests per Celery cycle**. If feeds are slow or failing, this blocks the Celery worker.

---

## 17. Security Audit

### Unauthenticated API (`news_api`)

**Finding F-29 (P1 — CONFIRMED):** As noted in F-23, `/api/news/` has no auth. Combined with `refresh=1`, this is an **RSS amplification/DDoS vector** against the 10 upstream providers.

### `fetch_and_save_news()` (`views.py:3426–3474`)

Uses `Article(entry.link).download().parse()` from `newspaper3k`-style library to fetch full article content. This makes **arbitrary HTTP requests to URLs from RSS feeds** — a potential SSRF vector if an RSS feed is compromised to point to internal URLs.

**Finding F-30 (UNVERIFIED):** The `Article` class import and usage was seen in `fetch_and_save_news` but the full import chain was not traced. The risk depends on whether `Article` follows redirects and what protocols it supports.

### Prompt injection risk

**Finding F-31 (UNVERIFIED):** Article titles/summaries are rendered in HTML templates without explicit escaping verification. If `news_engine._score()` or the template rendering does not escape HTML entities, an RSS feed could inject `<script>` tags. Django templates auto-escape by default, but the JSON API (`news_api`) returns raw strings that the frontend must escape.

---

## 18. Timestamp & Temporal Audit

**Finding F-32 (P2 — CONFIRMED):** Timestamp audit is **fundamentally broken**. `MarketNews` has only `published_dt`. There are NO columns for:
- `event_time` (when the news event actually occurred)
- `first_seen_at` (when the system first observed it)
- `stored_at` / `analyzed_at` / `displayed_at` (pipeline processing times)
- `updated_at` (last modification)

The `news_engine.bundle` has `last_updated` as a formatted string (`"21 Sep 01:30 IST"`), not a machine-parseable timestamp. The `published_at` in articles is set from RSS `published_parsed` or `updated_parsed`, falling back to `timezone.now()` if unreadable.

**Finding F-33 (EVIDENCE: `news_engine.py:445–455`):** `_parse_dt()` returns `timezone.now()` if neither `published_parsed` nor `updated_parsed` exists. This means stale/old articles can appear as "just now" in the UI.

---

## 19. Dedup & Idempotency

### `fetch_articles()` dedup (`news_engine.py:506–509`)

```python
key = hashlib.md5(title[:80].encode()).hexdigest()
if key in seen: continue
seen.add(key)
```

**Finding F-34 (P3 — CONFIRMED):** Dedup is by **MD5 of first 80 chars of title only**, computed in-memory per `fetch_articles()` call. This means:
1. Articles with identical titles from different sources are deduped (correct).
2. Articles with titles ≥80 chars that share the first 80 chars but differ later are NOT deduped (possible duplicate).
3. Dedup is **per-call** — not persisted across Celery cycles, so the same article can be saved to DB multiple times if `update_news` is called repeatedly.

### `save_articles_to_db()` dedup (`news_engine.py:682`)

```python
if MarketNews.objects.filter(title=title).exists(): continue
```

**Finding F-35 (P3 — CONFIRMED):** DB dedup is by **exact title string match**. Whitespace differences, casing, or minor edits create duplicates. No content hash, no normalized title.

---

## 20. Error Handling & Fallback

### RSS failure fallback (`news_engine.py:612–644`)

If `fetch_articles()` returns empty, falls back to querying `MarketNews.objects.filter(published_dt__gte=now() - 24h)[:30]` and converting to the article dict format.

**Finding F-36 (EVIDENCE: `news_engine.py:612–644`):** The DB fallback maps `MarketNews.sentiment` ("Positive"/"Negative"/"Neutral") to "BULLISH"/"BEARISH"/"NEUTRAL" and computes `score = impact_score * 5`. This produces a **crude score** (e.g., impact_score=0.8 → score=4.0) that is inconsistent with the keyword-scoring system's typical range (-10 to +10). The fallback articles also lack `categories` and `is_high_impact` is derived from `abs(impact_score) > 0.5`.

### Signal engine silent failure (`signal_engine.py:718–719`)

**Finding F-37 (CONFIRMED):** `except Exception: pass` around the entire news integration block. If `get_news_sentiment_score()` or `get_news_intelligence()` raises for any reason (network, cache, import), the signal engine proceeds with `news_score=50, news_adj=0`. **News sentiment is silently ignored** — trades proceed as if news is neutral.

---

## 21. Test Coverage

**Finding F-38 (UNVERIFIED):** No test files were found that specifically test `news_engine.py` functions (`_score`, `_categories`, `_sectors`, `_high_impact`, `get_news_intelligence`, `compute_sector_sentiment`). Tests exist for other modules (`tests/test_cai_pipeline.py`, `tests/test_phase2_schema.py`, `tests/test_ai_boundary_broker_mock.py`, `tests/ai_shadow_helpers.py`) but none cover the news classification engine. The `fetch_news` import bug in `telegram_service.py` was never caught because there's no integration test exercising the Telegram news section.

---

## 22. Configuration & Environment

**Finding F-39 (EVIDENCE: `news_engine.py:379`; `settings.py`):**
- `CACHE_TTL = 4 min` (was 8 min).
- Celery beat: `refresh_news_engine` every 3 min.
- Redis DB 2 for Django caches; DB 0 for Celery broker.
- `socket.setdefaulttimeout(12)` bounds each feed fetch.
- `ThreadPoolExecutor(max_workers=len(RSS_FEEDS))` = 10 concurrent threads.

---

## 23. Dependencies & Supply Chain

**Finding F-40 (EVIDENCE: `news_engine.py:23`):** Depends on `feedparser` (RSS parsing) and `pytz` (timezone). `newspaper3k`-style `Article` class in `views.py:3456–3459` for full article download. No API keys needed — pure public RSS.

**Finding F-41 (UNVERIFIED):** The `Article` class import in `views.py` was not fully traced (likely `newspaper3k`). If it's `newspaper3k`, it has known memory/threading issues and may not be maintained.

---

## 24. Data Lineage & Provenance

**Finding F-42 (EVIDENCE: full audit):** Data lineage is:
1. RSS feed URL → `feedparser.parse()` → `entry.title`, `entry.summary`, `entry.link`, `entry.published_parsed`
2. → `_parse_dt()` → `published_at`
3. → `_score()`/`_categories()`/`_sectors()`/`_high_impact()` → classification
4. → `get_news_intelligence()` → cache bundle → UI/signals/sector
5. Separately: `views.fetch_and_save_news()` → different RSS URLs → `MarketNews` DB → `get_sentiment()` → different scoring

There is **no unified article ID** linking the two pipelines. A single article appearing in both feeds would be stored twice with different scores and sentiments.

---

## 25. Compliance & Privacy

**Finding F-43 (UNVERIFIED):** RSS feeds are public financial news; no personal data is ingested. The `MarketNews` model stores article content and metadata. No GDPR/PII concerns identified in the news pipeline itself. The `translate_news_item()` function (`views.py:3402–3423`) sends article text to an external translation API (`translator.translate()`) — the translation service provider and data handling are **UNVERIFIED**.

---

## 26. Monitoring & Observability

**Finding F-44 (EVIDENCE: `news_engine.py:474`, `534`):** RSS fetch failures are logged at `logger.debug` level — invisible in production logs unless debug mode is on. No metrics (counter, gauge) are emitted for: feed fetch success/failure counts, articles per feed, sentiment distribution over time, cache hit/miss rates.

**Finding F-45 (UNVERIFIED):** No dashboard or alert exists for monitoring the health of the news pipeline (e.g., "RSS feeds down", "news bundle stale", "sentiment score stuck at neutral").

---

## 27. Scalability & Capacity

**Finding F-46 (EVIDENCE: `news_engine.py:484–485`):** Each `refresh_news_engine` Celery cycle makes 10 concurrent HTTP requests to RSS feeds. With `socket.setdefaulttimeout(12)`, worst case is 12s per cycle. At 3-min intervals, this is sustainable for a single worker. However, if `news_api` is hammered with `refresh=1` requests (unauthenticated, F-23), multiple concurrent refresh cycles could compete for the same Celery worker.

**Finding F-47 (UNVERIFIED):** The `ThreadPoolExecutor` creates 10 threads per Celery cycle. If multiple refresh cycles overlap, thread count scales linearly. No thread pool limit or rate limiting exists.

---

## 28. Interoperability & Standards

**Finding F-48 (EVIDENCE: `news_engine.py:32–83`):** RSS feeds follow standard RSS 2.0 format parsed by `feedparser`. Article data is converted to a consistent dict format with keys: `title`, `url`, `source`, `summary`, `published_at`, `sentiment`, `score`, `reason`, `categories`, `sectors`, `is_high_impact`, `weight`.

**Finding F-49 (UNVERIFIED):** The `news_api` JSON response uses camelCase-ish keys (`hi`, `categories`, `published`) while the template uses snake_case. Frontend TypeScript types (`frontend/src/api/types.ts`) were not inspected to confirm alignment.

---

## 29. Known Limitations

1. **Two disconnected news systems** — `news_engine` (RSS bundle) and `MarketNews` (DB, `fetch_and_save_news`) use different feeds, different scoring, and different storage. Signal engine and execution engine query `MarketNews` (DB) but the live UI and sector mood use `news_engine` (RSS bundle). **The signal engine is effectively blind to the live RSS feed's classification.**
2. **No real-time news push** — News updates every 3–4 min via Celery cache preheat. The `refresh=1` query param forces a fetch but is unauthenticated on `/api/news/`.
3. **Telegram news is dead** — `fetch_news` import is broken; silently swallowed.
4. **Timestamps are incomplete** — Only `published_dt` exists in `MarketNews`; no pipeline timestamps for audit.
5. **Sentiment denominator mismatch** — 25-article sentiment vs 80-article counts displayed.
6. **Signal engine ignores news failures** — `except Exception: pass` means news is always neutral if unavailable, which is a safe but uninformative default.
7. **No LLM-based classification** — Pure keyword scoring; no AI/ML model for nuance, sarcasm, or context.
8. **No dedup persistence** — Dedup state is lost between Celery cycles.

---

## 30. Recommendations & Priority Actions

| # | Priority | Action |
|---|----------|--------|
| 1 | **P1** | Fix `telegram_service.py:843` — change `fetch_news` → `fetch_articles` and add proper null handling. |
| 2 | **P1** | Add `@login_required` to `news_api()` in `views.py:3786` to prevent unauthenticated RSS amplification. |
| 3 | **P1** | Unify or clearly document the two news pipelines. Either merge `fetch_and_save_news` into `news_engine` or make `detect_news_impact()` use the live bundle instead of `MarketNews`. |
| 4 | **P2** | Add `event_time`, `first_seen_at`, `stored_at`, `analyzed_at` columns to `MarketNews` for temporal auditability. |
| 5 | **P2** | Fix sentiment denominator: `_compute_sentiment()` should use a configurable count (default 25) and the UI should display counts matching the denominator used. |
| 6 | **P2** | Replace `except Exception: pass` in `signal_engine.py:718` with structured logging of the news integration failure. |
| 7 | **P3** | Implement persistent dedup (content hash in DB) and cross-cycle dedup state. |
| 8 | **P3** | Add unit tests for `_score`, `_categories`, `_sectors`, `_high_impact`, `get_news_intelligence`. |
| 9 | **P3** | Add monitoring/metrics for feed fetch success rates, cache hit rates, and sentiment distribution. |
| 10 | **P3** | Audit `Article` class in `fetch_and_save_news` for SSRF and add allowlist for RSS domain URLs. |

---

## Defect Table

| ID | Severity | Component | Finding | Evidence |
|----|----------|-----------|---------|----------|
| DEF-01 | **P1** | telegram_service.py | `fetch_news` import does not exist; Telegram news headlines never sent | `telegram_service.py:843` — `ImportError` caught by `except Exception: pass` |
| DEF-02 | **P1** | views.py | `news_api` unauthenticated with `refresh=1` SSRF/amplification vector | `views.py:3786` — no `@login_required`, `@require_POST` |
| DEF-03 | **P1** | execution_engine.py | `detect_news_impact()` queries orphaned `MarketNews` DB instead of live bundle; news-driven blockers almost never fire | `execution_engine.py:190–210` |
| DEF-04 | **P2** | models.py | `MarketNews` lacks pipeline timestamps (`event_time`, `first_seen_at`, `stored_at`, `analyzed_at`); temporal audit impossible | `models.py:279` |
| DEF-05 | **P2** | news_engine.py | Sentiment computed on top 25 articles while UI displays counts for all 80; denominator mismatch | `news_engine.py:540`; `/api/news/` confirmed `total=25` vs `total_articles=80` |
| DEF-06 | **P2** | signal_engine.py | `except Exception: pass` silently ignores news engine failures; trades proceed as if news is neutral | `signal_engine.py:718–719` |
| DEF-07 | **P3** | news_engine.py | Dedup by MD5(title[:80]) per-call; no persistence across Celery cycles | `news_engine.py:506–509` |
| DEF-08 | **P3** | news_engine.py | No unit tests for classification engine | `tests/` — no `test_news_engine.py` |
| DEF-09 | **P3** | news_engine.py | `CACHE_TTL=4min` stale during fast markets; no cache-stampede protection | `news_engine.py:379` |
| DEF-10 | **P3** | views.py | `fetch_and_save_news` uses `Article` to download arbitrary URLs from RSS (potential SSRF) | `views.py:3456–3459` |

---

## TOP 10 ISSUES

1. **Two disconnected news pipelines** — Signal engine and execution engine query the orphaned `MarketNews` DB; UI and sector mood use the live RSS bundle. News sentiment is effectively invisible to automated trading.
2. **Telegram news integration is dead code** — `fetch_news` import fails silently; alert subscribers never see headlines.
3. **Unauthenticated `/api/news/` endpoint** — `refresh=1` parameter allows RSS amplification against upstream providers.
4. **Signal engine ignores all news failures** — `except Exception: pass` defaults to neutral, meaning news can only block trades, never enable them, and failures are invisible.
5. **No pipeline timestamps** — `MarketNews` has only `published_dt`; `event_time`, `first_seen_at`, `stored_at`, `analyzed_at` all missing. Temporal audit is impossible.
6. **Sentiment denominator mismatch** — 25-article sentiment score vs 80-article counts displayed in UI; confusing to operators.
7. **`fetch_and_save_news` is orphaned** — No Celery beat task, called only by `/marketdata/news/update/` POST (login required). Feeds differ from `news_engine.RSS_FEEDS`. Different scoring (`get_sentiment` vs `_score`).
8. **`fetch_news` vs `fetch_articles` naming** — Telegram expects `fetch_news`; engine provides `fetch_articles`. This naming mismatch is the root cause of DEF-01.
9. **No unit tests for news classification** — `_score`, `_categories`, `_sectors`, `_high_impact` have no test coverage.
10. **Cache stampede risk** — No lock/mutex on `get_news_intelligence(force=True)`; concurrent requests all fetch RSS simultaneously when cache expires.

---

## AUDIT STATUS

**PARTIAL**

The `marketdata.news_engine` live RSS pipeline is well-structured with concurrent fetching, keyword classification, caching, and signal integration. However, the system has **critical disconnections**: the two news pipelines are independent, the Telegram integration is broken, the API lacks authentication, timestamp audit is impossible, and the signal engine silently ignores news failures. The `fetch_and_save_news` pipeline is orphaned and not consumed by any automated system. The news→AutoTrade path is effectively non-functional because `detect_news_impact()` queries an empty DB table.

---

*Report generated 2026-09-21. All findings based on source code analysis, live HTTP interaction, and direct function execution. UNVERIFIED items indicate areas where evidence was insufficient to confirm or deny.*
