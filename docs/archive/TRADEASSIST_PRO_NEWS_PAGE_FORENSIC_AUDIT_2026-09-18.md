# TradeAssist Pro News Page Forensic Audit

**Session:** 2026-09-18, Asia/Kolkata  
**Scope:** Read-only discovery of `/marketdata/news/` and its connected news paths  
**Repository:** `/home/venkat/trade`  
**Runtime inspection:** No application service was running; no page GET, provider fetch, Celery task, AI call, broker call, migration, or test suite was executed.

## 1. Executive Summary

The current News page is a Django server-rendered page at `/marketdata/news/`. It does not inherit the normal `base_trading.html`; the current `news_page.html` is a standalone HTML document with its own shell, inline CSS, and inline JavaScript.

The primary displayed feed is not read from the database. `news_page()` calls `marketdata.news_engine.get_news_intelligence()`, which reads an eight-minute Django/Redis bundle when available and otherwise fetches ten public RSS feeds, keeps articles published within the last 36 hours, de-duplicates by an MD5 of the first 80 title characters, classifies each article with weighted keyword rules, computes aggregate sentiment from the newest 25 items, and caches the bundle. The page then filters, sorts, paginates, and renders that in-memory bundle.

Database persistence is a secondary path. The scheduled `marketdata.tasks.fetch_market_news` task force-fetches the RSS bundle and saves new articles to `MarketNews` by exact title existence check. `refresh_news_engine` force-refreshes cache and sector cache but does not persist articles. If every RSS feed yields no articles, `get_news_intelligence()` falls back to at most 30 `MarketNews` rows from the last 24 hours.

The page itself does not poll for news. Its Refresh control is a normal query-string navigation, so it reloads the server-rendered page. The only page JavaScript interval is a one-second clock; AI buttons make on-demand authenticated POST requests to `/marketdata/news/ai/analyze-news/`.

There is an actual News-to-trading dependency outside the page: the deprecated `accounts.signal_engine` reads the cached News score, adjusts confidence by up to eight points, and blocks strongly contradictory CE/PE signals. A separate `marketdata.execution_engine.detect_news_impact()` reads persisted `MarketNews` and can apply a 20-point phase-2 penalty/blocking path. Therefore `NEWS_TO_TRADING_DECISION` is not NONE; it is **DIRECT in legacy signal/phase-2 paths**, although the News page itself does not submit orders.

## 2. Phase 0 — Project Safety / Baseline

### Repository and Git baseline

The repository root is `/home/venkat/trade`. Initial status was branch `SD1` with extensive pre-existing modified and untracked files. The News-related pre-existing modifications included:

- `marketdata/news_engine.py`
- `marketdata/views.py`
- `marketdata/templates/marketdata/news_page.html`
- `marketdata/context_processors.py`
- `marketdata/tasks.py`
- `trading_assistant/settings.py`
- `marketdata/services/ai_provider.py`
- several unrelated application files and prior audit documents

The complete initial status was preserved in the session output; no existing file was reverted, staged, or committed. The only file created by this audit is this report.

### Active settings/database/environment evidence

| Item | Evidence | Current result |
|---|---|---|
| Django settings module | `manage.py:6`, `trading_assistant/asgi.py:24`, `trading_assistant/wsgi.py:4` | `trading_assistant.settings` |
| Database configuration | `trading_assistant/settings.py:375-399` | SQLite fallback when `dj_database_url`/`DATABASE_URL` is unavailable |
| Local database file | `db.sqlite3` filesystem read | Present, 70,737,920 bytes at inspection; not written |
| News table read | SQLite read-only SQL query | 692 rows; min `published_dt` `2026-09-16 19:25:15`; max `2026-09-18 02:52:30` |
| Redis setting | `settings.py:99-119` | Default cache target `redis://localhost:6379/2`, key prefix `ta`, cache exceptions ignored |
| Redis runtime | `redis-cli -n 2 ping` | Could not connect; no Redis process/listener observed |
| Django/Daphne | process/listener probe | Not running/observed |
| Celery worker/Beat | process probe | Not running/observed |
| FastAPI/Vite | process/listener probe | Not running/observed |

The `.env` file contains provider/API credential variables. This report intentionally does not reproduce their values. No credential was used during the audit.

## 3. URL / Route Map

### Primary URL

| URL | Route | Namespace | View | Authentication |
|---|---|---|---|---|
| `/marketdata/news/` | `marketdata/urls.py:22` | No app namespace; included at project root under `marketdata/` | `marketdata.views.news_page` | No `@login_required` on `news_page`; public route according to the route/view code |

Project inclusion is `trading_assistant/urls.py:13`: `path("marketdata/", include("marketdata.urls"))`.

### Related routes

| URL | Route/view | Behavior |
|---|---|---|
| `/marketdata/api/news/` | `marketdata/urls.py:27` → `news_api` | JSON bundle; optional `?refresh=1` forces RSS/cache refresh; no auth decorator |
| `/marketdata/news/update/` | `marketdata/urls.py:25` → `update_news` | Force-fetches RSS and persists articles, then redirects; no auth decorator or `require_POST` |
| `/marketdata/news/sector-sentiment/` | `marketdata/urls.py:23` → `sector_sentiment_view` | Server-rendered sector view; `?refresh=1` forces sector/news refresh |
| `/marketdata/news/ai/analyze-news/` | `marketdata/urls.py:26` → `ai_analyze_news` | POST-only, `login_required`, rate-limited to 120/hour/user-or-IP, AI/rule fallback |

### Exact primary request flow

```text
Browser GET /marketdata/news/?filters
    ↓
trading_assistant.urls
    ↓
marketdata.urls:22
    ↓
marketdata.views.news_page(request)
    ├─ get_news_intelligence()
    │   ├─ Redis bundle hit, or ten RSS feeds
    │   └─ DB fallback only when RSS produces no articles
    ├─ filters/sorts/Paginator(12)
    ├─ calendar and option-cache reads
    ├─ compute_sector_sentiment() / Redis sector cache
    ├─ two MarketNews count queries
    └─ render("marketdata/news_page.html", context)
        ↓
    standalone HTML + inline CSS/JS
```

The configured `news_counts` context processor (`settings.py:338-350`, `context_processors.py:116-136`) also calls `get_news_intelligence()` on every `RequestContext` render. On a normal cache hit this is a second cache read. If Redis is unavailable, the first page call and the context processor can each perform a feed fetch because cache writes are ignored.

## 4. Page Architecture

### Template inheritance and assets

`marketdata/templates/marketdata/news_page.html:1-14` loads Django `static` and `humanize`, then begins a complete `<!DOCTYPE html>`. It does **not** contain `{% extends "marketdata/base_trading.html" %}` and therefore does not inherit the base template's CSS/JS. It includes:

- inline CSS covering the News page shell and responsive layout;
- Google Fonts `Plus Jakarta Sans` and `JetBrains Mono` at lines 10-12;
- Bootstrap Icons from jsDelivr at lines 13-14;
- inline JavaScript at lines 1129-1314.

The page duplicates navigation/sidebar markup and includes server-provided context-dependent links. It renders articles, sentiment gauge, high-impact banner, filters, category chips, pagination, sector mood, upcoming events, and an option-chain context strip when the in-memory option cache has NIFTY data.

### Data context supplied by `news_page`

`marketdata/views.py:3652-3674` supplies:

`articles`, `page_obj`, `all_articles`, `sentiment`, `high_impact_alert`, `last_updated`, `ai_commentary`, four filter values, `upcoming_events`, `opt_snapshot`, `sector_news`, `top_categories`, sentiment counts, and `total_articles`.

The article list is the current RSS/cache/fallback bundle after filtering and sorting, not a queryset. The only database count queries in the page view are the seven-day Positive and Negative counts at `views.py:3608-3613`; those values are normally superseded by `sentiment_data.bull_count` and `.bear_count` at `views.py:3669-3671`.

## 5. Static / Dynamic Determination

**Verdict: `NEWS_PAGE_MODE = HYBRID`, specifically server-dynamic with on-demand AI POST; not WebSocket-driven and not news-polling-driven.**

Reasons backed by code:

- Server dynamic: `views.py:3499-3505` calls `get_news_intelligence()` during the request.
- Server-side filtering/pagination: `views.py:3519-3549` filters Python dictionaries and uses Django `Paginator`.
- No News API request on page load: `news_page.html` contains no `fetch('/marketdata/api/news/')`.
- No WebSocket: no `WebSocket` string or connection exists in the page template.
- No news polling: the only `setInterval` in `news_page.html` is the clock at lines 1133-1143.
- Refresh control: `news_page.html:793-796` is an `<a href="?...">`; it navigates/reloads and preserves some filters.
- AI-only browser requests: lines 1226-1240 and 1291-1308 POST to `/marketdata/news/ai/analyze-news/` after the user opens a bias/intel drawer.

### Refresh distinctions

| Layer | Mechanism | Frequency/current behavior |
|---|---|---|
| UI clock | Browser `setInterval` | Every 1 second; does not refresh articles |
| UI news refresh | Link navigation | User initiated; full HTTP request |
| Page data | `get_news_intelligence()` | Cache read; cold/expired cache fetches RSS synchronously |
| Provider refresh | Celery `refresh_news_engine` | Every 7 minutes, all times represented by `crontab(minute="*/7")` |
| Persistence fetch | Celery `marketdata.tasks.fetch_market_news` | Every 5 minutes, weekday 08:00-16:00; every 30 minutes 16:00-20:00 |
| Sentiment recalculation | During every bundle construction | Recalculated from the fetched/fallback article list; cached with bundle |
| AI article analysis | User button POST | On demand; not part of page-load sentiment |

An old/ordinary browser page can remain visually unchanged indefinitely if the user does not reload, even while Celery refreshes the server cache.

## 6. News Source Inventory

### Active primary RSS sources

All ten entries are declared in `marketdata/news_engine.py:32-83` and consumed by `fetch_articles()` at lines 478-537. They are public RSS URLs; there is no API-key lookup in this path.

| Source | Provider URL | Code | Frequency | Storage | Status | Failure handling |
|---|---|---|---|---|---|---|
| Economic Times Markets | `https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms` | `news_engine.py:34-37` | On cache miss/force; scheduled prewarm and fetch task | Redis bundle; optionally `MarketNews` via task | ACTIVE | Per-feed exception/drop |
| MoneyControl | `https://www.moneycontrol.com/rss/MCtopnews.xml` | `news_engine.py:39-42` | Same | Same | ACTIVE | Same |
| LiveMint | `https://www.livemint.com/rss/markets` | `news_engine.py:44-47` | Same | Same | ACTIVE | Same |
| Business Standard | `https://www.business-standard.com/rss/markets-106.rss` | `news_engine.py:49-52` | Same | Same | ACTIVE | Same |
| Financial Express | `https://www.financialexpress.com/market/feed/` | `news_engine.py:54-57` | Same | Same | ACTIVE | Same |
| NDTV Profit | `https://feeds.feedburner.com/ndtvprofit-latest` | `news_engine.py:59-62` | Same | Same | ACTIVE | Same |
| The Hindu Business | `https://www.thehindu.com/business/feeder/default.rss` | `news_engine.py:64-67` | Same | Same | ACTIVE | Same |
| The Hindu | `https://www.thehindu.com/feeder/default.rss` | `news_engine.py:69-72` | Same | Same | ACTIVE | Same |
| CNBC TV18 Markets | `https://www.cnbctv18.com/rss/market/` | `news_engine.py:74-77` | Same | Same | ACTIVE | Same |
| CNBC TV18 Economy | `https://www.cnbctv18.com/rss/economy/` | `news_engine.py:79-82` | Same | Same | ACTIVE | Same |

Each feed is parsed with `feedparser.parse()` in `_fetch_feed()` at `news_engine.py:461-475`. `fetch_articles()` uses `ThreadPoolExecutor(max_workers=len(RSS_FEEDS))` at lines 480-487 and sets a process-wide socket default timeout of 12 seconds at line 480.

### Legacy or unused source paths

| Source/path | Status | Evidence |
|---|---|---|
| Legacy RSS map in `views.fetch_and_save_news()` | LEGACY/UNREFERENCED in repository search | `views.py:3426-3474`; includes different URLs including Reuters and non-market feeds; no caller found by repository search |
| `newspaper.Article` article scraping | LEGACY/UNREFERENCED with the legacy fetcher | `views.py:3454-3461`; only called inside `fetch_and_save_news()` |
| `NEWS_API_KEY` setting | CONFIGURED BUT UNUSED by News page path | `settings.py:311`; repository search found no News API request using it |
| Telegram `fetch_news()` import | BROKEN/UNKNOWN legacy path | `accounts/telegram_service.py:841-854` imports `marketdata.news_engine.fetch_news`; no `def fetch_news` exists in the current `news_engine.py` repository file. The surrounding `try/except` suppresses the failure. |
| Reuters in legacy map | LEGACY, not in current active `RSS_FEEDS` | `views.py:3434`; no current-engine equivalent |

Multiple active RSS feeds can publish the same event. The only active de-duplication is title-based within one `fetch_articles()` result; there is no event identity or canonical story grouping.

## 7. Ingestion Pipeline

```text
RSS URL
  ↓ feedparser.parse() in _fetch_feed()
feed object / entries
  ↓ title, link, summary/description, published_parsed or updated_parsed
normalization in fetch_articles()
  ↓ 36-hour cutoff + title[:80] MD5 in-memory de-dup
_score(), _categories(), _sectors(), _high_impact()
  ↓ article dictionaries
sort newest-first, cap 80
  ↓ _compute_sentiment(), _get_alert()
bundle with last_updated and score
  ↓ Redis cache key news_engine:bundle_v2, TTL 480 seconds
  ├─ page/API display
  └─ scheduled fetch task → save_articles_to_db() → MarketNews
```

### Normalization and filtering

- `title`, `link`, summary/description truncated to 400 characters: `news_engine.py:493-500`.
- Publication time: `_parse_dt()` uses `published_parsed`, then `updated_parsed`, converts to UTC, otherwise uses `timezone.now()`: lines 445-455.
- Articles older than 36 hours are dropped: lines 480-505.
- Entries without a title are dropped: lines 493-500.
- At most 25 entries are inspected per feed, and the final result is capped at 80: lines 493 and 536-537.
- De-duplication key is MD5 of `title[:80]`; link, source, publication time, and content are not included: lines 506-509.

### Scheduled jobs and overlap

`marketdata/tasks.py:48-62` defines `refresh_news_engine`, scheduled by `settings.py:471-474` every seven minutes. It force-fetches and force-recomputes both the bundle and sector cache.

`accounts/tasks.py:1278-1303` defines the task name `marketdata.tasks.fetch_market_news`, scheduled twice in `settings.py:714-721`: every five minutes on weekdays from 08:00 through 16:00 and every 30 minutes from 16:00 through 20:00. It force-fetches, saves articles to the database, and logs the result.

There is no news-specific distributed lock, task singleton, provider lock, or overlap guard in these functions. The seven-minute prewarm and five-minute persistence task can fetch the same ten providers independently and concurrently.

### Persistence

`save_articles_to_db()` at `news_engine.py:667-700`:

1. imports `MarketNews`;
2. truncates title to 500 characters;
3. checks `MarketNews.objects.filter(title=title).exists()`;
4. maps `BULLISH/BEARISH/NEUTRAL` to `Positive/Negative/Neutral`;
5. creates the row with RSS summary, source, publication date, link, impact score `score/10` clamped to `[-1, 1]`, categories in the `sectors` field, and keyword reason in `summary`.

There is no deletion/retention task, no unique constraint on title/link, and no transaction or lock around the existence check. Concurrent workers can race and store duplicates.

## 8. Database / Storage

### `marketdata.MarketNews`

**File:** `marketdata/models.py`  
**Class:** `MarketNews`  
**Lines:** 279-328  
**Table:** Django default `marketdata_marketnews` (confirmed by read-only SQLite query)

| Field | Type/behavior | Used by current News page/pipeline |
|---|---|---|
| `title` | `CharField(500)` | Primary display and dedup key |
| `content` | nullable text | Stored by active task as RSS summary; legacy fetcher may store scraped article text |
| `source` | nullable `CharField(200)` | Display/provenance |
| `published_dt` | nullable `DateTimeField` | Display age/time; fallback and phase-2 recency query |
| `link` | nullable `URLField(500)` | Article link |
| `sentiment` | choices `Positive`, `Negative`, `Neutral`; default Neutral | Persistence representation; fallback maps it back to uppercase labels |
| `impact_score` | `FloatField`, default 0.0, documented -1 to +1 | Phase-2 news impact and DB fallback; active task stores normalized keyword score |
| `summary` | nullable text | Active task stores keyword reason; legacy path stores humanized summary |
| `sectors` | JSON list | Active task stores category labels here; DB fallback exposes them as `categories` |
| translation fields | `title_te/hi/ta/kn/ml`, `content_te/hi/ta/kn/ml` | Legacy translation path; not used by current News page |

Model ordering is `-published_dt`; indexes exist on `published_dt`, `sentiment`, and `impact_score`: `models.py:319-325`, created in `migrations/0001_initial.py:440-452`. There are no `created_at`, `updated_at`, `fetched_at`, provider-entry-id, canonical URL, hash, event ID, or freshness/deletion fields.

### Persisted versus calculated

```text
RSS title/summary/link/published time
    ↓
sentiment, raw article score, categories, high-impact flag calculated in memory
    ↓
bundle cached in Redis

Scheduled persistence:
    sentiment mapped to Positive/Negative/Neutral
    impact_score persisted as score/10
    categories persisted in MarketNews.sectors
    is_high_impact is NOT persisted as a boolean

Page display:
    uses bundle values; does not query MarketNews for its article list
```

The fallback path at `news_engine.py:611-639` reconstructs a bundle from DB rows and treats `abs(impact_score) > 0.5` as high impact. This is not the same rule as the active RSS `_high_impact()` keyword test.

## 9. Redis / Cache

**File:** `marketdata/news_engine.py:377-379, 599-653, 709-785`  
**Backend:** `settings.py:105-120`

| Key | Value | TTL |
|---|---|---:|
| `news_engine:bundle_v2` | articles, sentiment, alert, score, last-updated, total | 480 seconds |
| `news_engine:sector_sentiment` | per-sector scores and composite | 480 seconds |

Django's configured Redis key prefix is `ta`, so the backend may physically prefix keys. The audit did not inspect or mutate Redis because Redis was unavailable and cache inspection was not necessary to trace the code.

`IGNORE_EXCEPTIONS=True` means Redis failures are intended to return `None`/continue rather than fail views. The News engine itself catches many downstream exceptions. The consequence is graceful but potentially expensive degradation: a cache miss plus unavailable Redis causes synchronous RSS fetches on page requests, and the context processor can repeat that fetch.

No News-specific stale cache key, stale-while-revalidate key, last-success timestamp, or maximum stale age exists. A successful cache entry expires after eight minutes; a failed refresh does not extend it through a separate stale-data policy.

## 10. Sentiment Logic

### Per-article sentiment

**File:** `marketdata/news_engine.py`  
**Function:** `_score(title, summary)`  
**Lines:** 385-427

The function lowercases `title + " " + summary`, adds weighted matches from `BULLISH_KW` and `BEARISH_KW`, computes `net = bull - bear`, and returns:

- `BULLISH` if `net >= 2`;
- `BEARISH` if `net <= -2`;
- `NEUTRAL` otherwise.

Single-word terms use word-boundary regex. Multi-word terms use direct substring membership. The output is `(sentiment, round(net, 1), top-three high-weight reasons)`.

### Aggregate Market Mood

**Function:** `_compute_sentiment(articles)`  
**Lines:** 540-578

Only `articles[:25]` are used for headline counts and aggregate scoring. Each article's configured feed weight contributes to `total_weight`. Bullish and bearish scores contribute `article.score * weight`; neutral articles increment a count but add no score. The formula is:

```text
avg = weighted_sum / max(total_weight, 1)
score = int(clamp(50 + avg * 5, 0, 100))
```

Labels:

| Score | Label |
|---:|---|
| 70+ | BULLISH |
| 57-69 | MILDLY BULLISH |
| 43-56 | NEUTRAL |
| 30-42 | MILDLY BEARISH |
| below 30 | BEARISH |

The returned aggregate includes `bull_count`, `bear_count`, `neutral_count`, and `total=len(recent)`. Therefore the UI counts are counts of the newest 25 classified bundle articles, while `total_articles` is the full bundle length, capped at 80. A displayed total such as 80 is not a count of unique events and does not necessarily equal the sum of the three displayed mood counts.

### Stored DB sentiment

The current active task maps the in-memory labels to title-case model choices at `news_engine.py:680-695`. The legacy `views.get_sentiment()` path is separate and is only used by the unreferenced legacy fetcher. The current News page does not dynamically recalculate sentiment from database rows unless the RSS-wide fallback is activated.

## 11. Impact / High Impact Logic

### Active page high-impact rule

**Function:** `_high_impact(title, summary)`  
**File/lines:** `marketdata/news_engine.py:440-443`

It lowercases title and summary and returns true if any string in `HIGH_IMPACT_KW` occurs as a substring. Keywords include RBI, monetary policy, Fed/FOMC, inflation, GDP, budget, crude oil, USD/dollar, geopolitical/war/sanctions, FII/FPI, circuit breaker/trading halt, NIFTY/SENSEX, rates, rupee, flows, monsoon, PMI, IPO, and related macro terms. It is deterministic and independent of feed source, article age beyond the 36-hour filter, score magnitude, or category count.

`_get_alert()` selects the first high-impact article newer than two hours from the already sorted article list: `news_engine.py:581-593`. The page's banner is therefore deterministic for the current bundle and article order.

### Persisted/fallback impact

The active persistence path does not store `is_high_impact`; it stores normalized numeric `impact_score`. The DB fallback at `news_engine.py:631-634` uses `abs(impact_score) > 0.5` as a substitute high-impact rule.

The legacy `views.calculate_impact()` at `views.py:3863-3920` computes a different score: stored sentiment base `+1/-1/0` plus `0.4` per positive/negative keyword, clamped to `[-1,1]`; detects sectors using `SECTOR_KEYWORDS`; writes a humanized summary and optionally appends next-day NIFTY close. No repository caller to this function was found in the News page pipeline.

## 12. Category Logic

### Active categories

**Function:** `_categories(title, summary)`  
**File/lines:** `marketdata/news_engine.py:298-342, 430-432`

Categories are a fixed code list of regex patterns, not a database enum or dynamic provider field. Current labels include `US_MARKETS`, `FED_POLICY`, `RBI_POLICY`, `CRUDE_OIL`, `USD_INR`, `GEOPOLITICAL`, `TRADE_WAR`, `FII_FLOW`, `EARNINGS`, `BUDGET`, `MONSOON`, `DOMESTIC_MACRO`, `BANKING`, `GOLD`, `GLOBAL_CUES`, and `LIQUIDITY`. An article can receive multiple labels.

The current active task stores these category strings in `MarketNews.sectors` (`news_engine.py:693`), a field originally described as sector tagging. When DB fallback reconstructs articles, it exposes `list(n.sectors)` as `categories` (`news_engine.py:633`). There is no separate category column.

### Filter flow

```text
UI chip/search form
  ↓ query string sentiment/category/keyword/impact/page
news_page(request)
  ↓ Python list filters at views.py:3519-3534
  ↓ high-impact + absolute-score sort at views.py:3536-3541
  ↓ Paginator(filtered, 12) at views.py:3543-3549
  ↓ template HTML
```

Category chip counts are computed from the current bundle only at `views.py:3617-3622`, then only the top eight categories are shown. They are not database counts and not counts over all retained historical rows. The UI labels come directly from backend category strings; there is no separate frontend enum.

## 13. Market Mood Logic

The gauge score/label/counts come from `_compute_sentiment()` as described above and are passed as `sentiment` at `views.py:3657`.

The explanatory text is not AI-generated. `views.py:3624-3650` applies fixed rules:

- score `>= 60`: “Bullish breadth dominates the tape…”;
- score `<= 40`: “Bearish pressure prevails…”;
- otherwise: “Sentiment is balanced and slightly bullish/slightly defensive…” depending on whether bullish count is at least bearish count;
- exception: fixed neutral fallback text.

The template renders the score and label around `news_page.html:873-905` and the commentary in the mood section. The `_m_label` variable is read at `views.py:3627` but does not affect the commentary branches; the branches use numeric score and bullish/bearish counts.

## 14. News Page Refresh Mechanism

### Page-load behavior

`news_page()` calls `get_news_intelligence()` with `force=False` at `views.py:3497-3505`. A valid Redis bundle prevents a provider request. An expired/missing bundle causes a synchronous fetch of all configured RSS feeds.

### User refresh behavior

The visible Refresh link at `news_page.html:793-796` performs a normal navigation. It does not add `refresh=1`, so it does not force bypassing a valid eight-minute bundle. Its URL construction preserves sentiment/category/keyword values but does not preserve the `impact` filter in that specific top Refresh link.

### API refresh behavior

`news_api()` recognizes `?refresh=1` at `views.py:3771-3804` and passes `force=True`. This endpoint returns at most 20 articles and does not persist them.

### Manual database refresh behavior

`update_news()` at `views.py:3807-3816` force-fetches the bundle, calls `save_articles_to_db()`, swallows all exceptions, and redirects. It can be reached with a GET because the route/view has no method or authentication decorator.

## 15. Freshness / Latency Evidence

```text
Provider RSS entry published/updated time
    ↓ _parse_dt(); fallback to current timezone.now() if absent
fetch_articles() filters older than 36 hours
    ↓ bundle.last_updated = current server time formatted "%H:%M IST"
Redis bundle TTL = 480 seconds
    ↓ news_page request
browser renders article published_at as timesince + "d M, h:i A"
```

Known time fields:

- Article time: `published_at` from RSS published/updated metadata, or current time if the feed lacks both (`news_engine.py:445-455`).
- Bundle/system update time: `last_updated` is set to `timezone.now().strftime("%H:%M IST")` at `news_engine.py:644-650`; it is not provider-fetch time and has minute precision.
- Persistent row time: `MarketNews.published_dt` is source publication time or current time if absent; there is no `fetched_at`.
- Page rendering: article publication time is displayed at `news_page.html:967-970`.

The code provides no measured provider-to-DB, DB-to-cache, cache-to-page, or browser latency. It provides a 12-second socket default timeout and a 480-second cache TTL, but feedparser behavior and scheduler execution time are not otherwise measured.

The maximum age of active RSS items is 36 hours. The DB fallback reads 24 hours. The page does not mark an article stale beyond its displayed age, and there is no explicit stale warning. Persisted rows are retained indefinitely because no deletion path was found.

## 16. Failure Handling / Resilience

| Failure | Actual code behavior |
|---|---|
| One RSS provider raises | `_fetch_feed()` returns `(None, None)` and logs at debug; other feeds continue (`news_engine.py:461-475`) |
| Feed is malformed/bozo with no entries | Feed dropped (`news_engine.py:470-472`) |
| Entry-level exception | The feed's loop is inside one `try`; exception is logged at debug and the remaining entries of that feed may be skipped (`news_engine.py:491-535`) |
| All feeds return no usable articles | Query up to 30 DB rows from the last 24 hours (`news_engine.py:611-639`) |
| DB fallback query fails | Exception swallowed; sentiment is computed on empty list |
| Redis unavailable | Django cache `IGNORE_EXCEPTIONS=True`; cache miss/write is tolerated; page can synchronously refetch RSS |
| News engine/view exception | `news_page()` renders empty articles, neutral score 50, zero counts, no alert, and `last_updated="—"` (`views.py:3506-3517`) |
| Scheduled fetch task exception | Task catches and returns/logs `News fetch error` (`accounts/tasks.py:1301-1303`) |
| Prewarm task exception | Task catches and returns `news warm failed` (`marketdata/tasks.py:61-62`) |
| Provider returns zero stories while DB has no recent rows | Empty state in template (`news_page.html:1005-1010`) |
| Duplicate RSS stories | In-memory title-prefix dedup only; database exact-title existence check; no event-level dedup or unique constraint |
| Celery worker unavailable | No scheduled cache refresh or persistence occurs; page can still fetch synchronously on cache miss if Django is running |
| Celery Beat unavailable | Same scheduled refresh/persistence jobs do not run; no page-side fallback scheduler |
| AI provider fails | AI endpoint falls back to deterministic rule analysis (`ai_studio_views.py:231-238`); page displays fallback/error state in the drawer |
| One provider fails while another works | Partial feed continues; no provider health status is exposed in page context |

## 17. News → Trading Dependency Audit

### Legacy signal engine path

**FILE:** `accounts/signal_engine.py`  
**FUNCTION:** signal-generation scoring path  
**LINES:** 688-717, 772-777, 880-903, 950-951

The code imports `get_news_sentiment_score()` and `get_news_intelligence()`, defaulting to score 50. For CE, it calculates `int((news_score - 50) / 7)`; for PE, `int((50 - news_score) / 7)`; clamps the adjustment to `[-8,8]`. It returns no signal for CE when score `<25` and no PE signal when score `>75`. The adjustment is included in final confidence and the label/score is included in the returned signal payload and reason text. Exceptions are swallowed.

This module declares itself deprecated at `accounts/signal_engine.py:2-17`, but `accounts/tasks.py:12-22` still calls `generate_signals_now()`, which enters the master signal path at `accounts/signal_engine.py:1396-1402`. The exact active production caller relationship beyond this code path is therefore partly transitional/duplicated, but the News read and adjustment are present in the current source.

### Phase-2 execution/alert path

**FILE:** `marketdata/execution_engine.py`  
**FUNCTION:** `detect_news_impact()`  
**LINES:** 187-253

It queries `MarketNews` for rows from the last two hours, orders by descending `impact_score` then publication time, and selects one row. It also compares current VIX with a cached/in-memory prior value. `is_news_driven` is true if the latest absolute persisted impact is at least `0.5` or VIX jumped at least `2.0`; it returns a confidence penalty of `20` and action “Avoid new entries temporarily”. With persistence enabled, it creates `NewsMarketImpact` and possibly `VolatilityEvent` rows.

This function is used in entry validation at `execution_engine.py:340-347`, FastAPI realtime/option-chain routes with `persist=False`, and the alert engine at `alert_engine.py:249-295`. `alert_engine.py:263-279` subtracts the returned penalty and can suppress an alert. Therefore the News system can influence alert/entry eligibility and confidence through persisted DB impact and VIX-jump logic.

### AutoTrade and broker boundary

No News page code directly calls broker APIs or AutoTrade. The dependency is indirect: News can affect signal/alert generation; downstream AutoTrade may act on accepted signals according to its own task/profile paths. This audit did not trigger or simulate any order path.

**Current verdict:** `NEWS_TO_TRADING_DECISION = DIRECT` for code paths that calculate signal/phase-2 confidence/blocking; **News page UI → broker call = NONE**.

## 18. Performance / Database Query Audit

### Primary page request

The code path includes:

1. one Redis bundle read, or ten RSS fetches in parallel on a cold/forced fetch;
2. one Redis sector-cache read, or reuse of the bundle and in-memory sector calculations;
3. `get_upcoming_events(days=14)` call, implementation outside the News engine;
4. one in-memory NIFTY option-cache read;
5. two `MarketNews.count()` queries over seven days;
6. one template render.

The context processor `news_counts` adds another bundle cache read and can add a second full RSS fetch if cache is unavailable. The page does not issue an article query for the main list.

### Query shape and indexes

- Main DB fallback: `published_dt__gte`, order by `-published_dt`, limit 30; `published_dt` index exists.
- DB counts: `sentiment=...` plus `published_dt__gte`; separate `sentiment` and `published_dt` indexes exist, but no composite index is declared.
- Persistence dedup: one `exists()` query per fetched article by exact title; up to 80 individual checks per task, followed by individual inserts.
- Phase-2 news impact: recent `published_dt` filter, order by `-impact_score, -published_dt`, first row; separate indexes exist, no composite index.

There is no database N+1 in the page article list because articles are dictionaries. The scheduled persistence path has an intentional per-article query loop. There is no page-side API request or polling request count.

## 19. Security / External Dependency Audit

### External dependencies

- Ten public RSS providers, no API key in `news_engine.py`.
- Google Fonts and jsDelivr Bootstrap Icons are browser-side external assets (`news_page.html:10-14`).
- AI provider abstraction can call configured Claude, Gemini, OpenAI, DeepSeek, or NVIDIA endpoints through `marketdata/services/ai_provider.py`; the News AI endpoint invokes it only after a user action (`ai_studio_views.py:176-205`).
- `NEWS_API_KEY` exists in settings but is not used by the current News engine.

### Endpoint/auth observations

- `news_page`, `news_api`, and `update_news` have no `login_required` decorator in the current source.
- `update_news` performs external RSS requests and database inserts on a route reachable without a method restriction; this is an externally triggerable mutation path and can be abused for repeated provider requests/DB dedup checks. It is classified P1 below because the evidence is direct code behavior.
- The AI endpoint is protected by `login_required`, `@ratelimit(..., rate="120/h", method="POST")`, and `@require_POST` at `ai_studio_views.py:176-179`.
- Article URLs are rendered as external links with `target="_blank" rel="noopener"`; the page does not server-fetch arbitrary user-supplied article URLs in the active path.
- Search/category/sentiment values are used as filters, not interpolated into SQL; Django ORM/in-memory comparisons are used.
- A local `.env` contains credential variables. The exact values were not disclosed in this report. Secret-management posture should be investigated separately; no secret was sent externally by this audit.

## 20. Existing Tests

Repository search found no dedicated News page/News engine test file covering RSS parsing, `MarketNews` persistence, page rendering, cache TTL, category filters, mood counts, or scheduled News tasks.

Related but indirect tests:

| Test | What it covers | What it does not prove |
|---|---|---|
| `tests/test_phase2_schema.py:84-108` | Uses a mocked `detect_news_impact()` payload in FastAPI phase-2 schema tests | Does not test real `MarketNews`, RSS, News page, or persistence |
| `tests/test_phase2_schema.py:120+` | Phase-2 API failure markers and mocked engine behavior | Does not test News ingestion/freshness/failure providers |
| `tests/test_ai_boundary_broker_mock.py:1-9, 75-103` | Mocks AI and broker boundary scenarios | Does not test News page AI endpoint or real AI provider behavior |
| `tests/test_market_analyst.py` | Other sentiment/analyst fixtures | Does not test `news_engine._score()` or page mood |
| `tests/test_institutional_data.py:423+` | Institutional scoring labels | Not News sentiment |

No tests were run during this audit because the task was read-only and the available test fixtures include cache-clearing behavior (`test_phase2_schema.py:23-28`), which would violate the requested no-Redis-change constraint if executed against the configured environment.

## 21. Bugs / Risks Classification

These are findings only; none was fixed.

### P1 — Unauthenticated GET can force external fetch and DB writes

**FILE:** `marketdata/urls.py`, `marketdata/views.py`  
**FUNCTION:** `update_news()`  
**LINE:** route 25; function 3807-3816  
**EVIDENCE:** No auth or method decorator; function calls `get_news_intelligence(force=True)` and `save_articles_to_db()` before redirect.  
**CURRENT BEHAVIOR:** Any caller able to reach the route can trigger ten RSS fetches and attempt up to 80 title checks/inserts using a GET.  
**IMPACT:** External-provider request amplification and an unauthenticated database mutation path.

### P1 — Active News persistence has no atomic uniqueness guarantee

**FILE:** `marketdata/news_engine.py`, `marketdata/models.py`  
**FUNCTION:** `save_articles_to_db()`  
**LINE:** 667-700; model 279-325  
**EVIDENCE:** `exists()` then `create()` by title; no `UniqueConstraint`, provider ID, link hash, or lock.  
**CURRENT BEHAVIOR:** Concurrent beat/manual refreshes can both pass the existence test; same events with changed titles are also stored separately.  
**IMPACT:** Historical/news counts and future event studies can contain duplicates.

### P2 — Page counts mix a 25-item mood population with an up-to-80-item total

**FILE:** `marketdata/news_engine.py`, `marketdata/views.py`, `news_page.html`  
**FUNCTION:** `_compute_sentiment()` / `news_page()`  
**LINE:** engine 540-578; view 3669-3672; template 895-907  
**EVIDENCE:** sentiment counts use `articles[:25]`; `total_articles=len(articles)`; template displays them side by side.  
**CURRENT BEHAVIOR:** Bullish+Bearish+Neutral may sum to 25 while Total displays 80.  
**IMPACT:** A reader can interpret total as the same population as the mood counts, although the code uses different populations.

### P2 — Category persistence is semantically overloaded

**FILE:** `marketdata/news_engine.py`, `marketdata/models.py`  
**FUNCTION:** `save_articles_to_db()` and DB fallback  
**LINE:** engine 633, 685-695; model 302-304  
**EVIDENCE:** Regex category labels are written to `MarketNews.sectors`, then read back as categories.  
**CURRENT BEHAVIOR:** The same JSON field represents category labels in the active path and sector tagging in its model documentation.  
**IMPACT:** Category/sector historical analysis cannot distinguish the two concepts.

### P2 — Cache failure can cause synchronous provider fan-out on page requests

**FILE:** `trading_assistant/settings.py`, `marketdata/news_engine.py`, `marketdata/context_processors.py`  
**FUNCTION:** cache configuration, `get_news_intelligence()`, `news_counts()`  
**LINE:** settings 105-119; engine 604-653; processor 116-136  
**EVIDENCE:** Redis exceptions are ignored; a missing cache causes `fetch_articles()`; both page view and context processor call the engine.  
**CURRENT BEHAVIOR:** With Redis down/cold, one page request may execute the provider fetch twice.  
**IMPACT:** Higher page latency and provider load during cache outages.

### P2 — Two scheduled force-fetch paths overlap without a lock

**FILE:** `trading_assistant/settings.py`, `marketdata/tasks.py`, `accounts/tasks.py`  
**FUNCTION:** `refresh_news_engine()`, `fetch_market_news()`  
**LINE:** settings 468-474, 712-721; tasks 48-62 and 1278-1303  
**EVIDENCE:** Seven-minute and five-minute schedules both call force-fetch logic; no lock is present.  
**CURRENT BEHAVIOR:** Both jobs can fetch all ten RSS feeds independently and may overlap.  
**IMPACT:** Redundant external requests and persistence races.

### P2 — Current persisted fallback can disagree with active high-impact classification

**FILE:** `marketdata/news_engine.py`  
**FUNCTION:** `_high_impact()` versus DB fallback reconstruction  
**LINE:** 440-443, 611-639  
**EVIDENCE:** Active rule is any macro keyword substring; DB fallback rule is `abs(impact_score)>0.5`.  
**CURRENT BEHAVIOR:** The same stored article can be high-impact or not depending on whether RSS or DB fallback supplied it.  
**IMPACT:** Alert/filter results are not stable across provider/cache failure modes.

### P3 — Legacy/dead paths create ambiguity and one broken Telegram lookup

**FILE:** `marketdata/views.py`, `accounts/telegram_service.py`, `marketdata/news_engine.py`  
**FUNCTION:** `fetch_and_save_news()`, Telegram news section  
**LINE:** views 3426-3474; telegram 841-854  
**EVIDENCE:** A separate RSS/scraping pipeline remains unreferenced; Telegram imports nonexistent `fetch_news`.  
**CURRENT BEHAVIOR:** There are multiple incompatible historical News implementations and the Telegram block silently suppresses the missing function failure.  
**IMPACT:** Maintenance/observability risk; Telegram latest-news behavior is not demonstrably functional.

### INFO — Page-level freshness is not push-based

**FILE:** `news_page.html`, `settings.py`  
**EVIDENCE:** Browser only clocks every second; provider cache prewarm is server-side.  
**CURRENT BEHAVIOR:** A loaded browser tab does not update until navigation/reload.  
**IMPACT:** Expected behavior for current implementation; future UX work would need an explicit refresh design.

## 22. Architecture Diagram

```text
Ten public RSS feeds
  ├─ Economic Times Markets
  ├─ MoneyControl
  ├─ LiveMint
  ├─ Business Standard
  ├─ Financial Express
  ├─ NDTV Profit
  ├─ The Hindu Business
  ├─ The Hindu
  └─ CNBC TV18 Market/Economy
        ↓ feedparser.parse() in news_engine._fetch_feed()
Concurrent fetch + 12s socket default + per-feed error handling
        ↓
News engine normalizer: title/link/summary/time
        ↓
36-hour filter + title[:80] MD5 in-memory dedup + max 80
        ↓
Weighted keyword sentiment + fixed regex categories/sectors
        ↓
Keyword high-impact flag + newest-25 weighted aggregate mood
        ↓
Redis bundle `news_engine:bundle_v2` (480s)
        ├─ news_page() → Python filters/sort/Paginator(12) → standalone HTML
        ├─ news_api() → JSON (up to 20 articles)
        ├─ context_processors.news_counts() → header context
        └─ get_news_sentiment_score() → legacy signal engine

Scheduled fetch_market_news()
        ↓
save_articles_to_db()
        ↓
SQLite/PostgreSQL-compatible MarketNews table
        ├─ DB fallback when RSS produces zero items
        └─ execution_engine.detect_news_impact() → phase-2 penalty/blocking

Browser user action on article AI button
        ↓ POST /marketdata/news/ai/analyze-news/
        ↓ login + 120/hour rate limit + AI provider chain
        ↓ provider response or deterministic rule fallback
        ↓ article drawer only; no persistence and no direct broker call
```

## 23. Current-State Verdict

```text
NEWS_PAGE_MODE = HYBRID
  (server-rendered dynamic page + on-demand AI POST; no WebSocket/news polling)

NEWS_INGESTION_MODE = HYBRID
  (scheduled Celery fetch/prewarm + synchronous fetch on cache miss/forced refresh)

NEWS_TO_TRADING_DECISION = DIRECT
  (legacy signal score adjustment/blocking and phase-2 news impact penalty/blocking)
```

### Direct answers

1. **Where does news come from?** Ten public RSS feeds in `marketdata/news_engine.py:32-83`; legacy alternate RSS/scraping code also exists but is not shown as called.
2. **How often is new news fetched?** Scheduled prewarm every seven minutes; persistence fetch every five minutes from 08:00-16:00 weekdays and every 30 minutes from 16:00-20:00 weekdays. Cache misses and forced API/manual refreshes fetch immediately.
3. **Where is it stored?** Primary page bundle in Django Redis cache; scheduled persistence in `marketdata_marketnews`; active page list is not read from DB unless all RSS sources yield no articles.
4. **How is sentiment determined?** Weighted keyword scoring over title+summary; thresholds net `>=2`, `<=-2`, else neutral.
5. **How is Market Mood determined?** Weighted aggregate over newest 25 articles, `50 + avg*5`, clamped 0-100, with five score bands.
6. **How is High Impact determined?** Active page: any configured high-impact keyword substring in title+summary; banner also requires publication within two hours. DB fallback uses absolute persisted impact over 0.5.
7. **How does the page refresh?** User navigates/reloads through a link; no article polling or WebSocket. Server Celery jobs refresh cache independently.
8. **What is current versus cached/stale?** RSS publication timestamps are source-provided; bundle is cached for 480 seconds; page can be up to cache age plus provider/scheduler delay; browser can remain indefinitely stale until reload. No explicit stale marker exists.
9. **What happens when providers fail?** Failed feeds are dropped; all-feed failure falls back to up to 30 DB rows from 24 hours; if that fails/empty, page renders neutral empty state. Redis failure is tolerated but may cause synchronous refetch.
10. **Are there duplicate/legacy providers?** Yes: active ten-feed engine, legacy eight-feed/scraper function, unused `NEWS_API_KEY`, and a broken/missing Telegram `fetch_news` import.
11. **Are there existing bugs?** Yes, code-backed risks listed in Section 21, notably unauthenticated mutating `update_news`, non-atomic dedup, mismatched populations, cache-outage refetch, overlapping schedules, and inconsistent impact rules.
12. **What should be improved later?** First establish one canonical ingestion path, authenticated/method-safe refresh semantics, canonical article/event identity, durable provenance/fetch timestamps, lock/idempotency, explicit stale/error state, and tests. These are recommendations only.
13. **What should not be changed in this phase?** No provider, sentiment, impact, market, signal, execution, model, cache, or SLI behavior was changed; those remain current-state behavior until separately approved.
14. **Is it suitable for future historical research?** Partially, but not yet as a clean event-study dataset: there is publication time and some source metadata, but no fetched time, provider entry ID, canonical URL/hash, event identity, immutable classification version, or comprehensive failure/provenance record; duplicates are possible and retention is indefinite.
15. **What additional data is needed before News is trading evidence?** At minimum: provider/entry ID, canonical URL and content hash, fetched/observed timestamps, timezone-normalized publication timestamp, source response status, raw payload/versioned normalized text, immutable sentiment/impact/category rule version, event clustering identity, duplicate/retraction/update status, per-index/sector relevance, market-session alignment, and auditable linkage to subsequent market/option observations. No such data collection was implemented here.

## 24. Recommended Future Investigation

This section is intentionally investigative, not an implementation plan:

- Verify which `accounts.signal_engine` versus master signal paths are active in the deployed Celery process after services are restored.
- Capture a controlled read-only runtime trace of one page request with a warm cache and one with a test-isolated cache, without using production provider/API credentials.
- Reconcile actual deployed database row counts against the local SQLite observation and determine whether production uses PostgreSQL through `DATABASE_URL`.
- Decide whether the active RSS bundle or persisted `MarketNews` should be the research canonical source before collecting historical labels.
- Add test coverage only in a later approved phase for parser failures, duplicate races, task overlap, cache outages, query filters, mood population semantics, and endpoint authorization.
- Review local secret storage independently; do not include credentials in future audit artifacts.

## 25. Explicit NOT IMPLEMENTED IN THIS PHASE

- No application code changed.
- No template, CSS, JavaScript, route, provider, sentiment, impact, category, market, signal, execution, AutoTrade, TradeSignal, or TradeMemory behavior changed.
- No database row was created, updated, or deleted.
- No schema migration was run or changed.
- No Redis key was cleared, written, or altered by this audit.
- No Celery task was triggered manually.
- No RSS/news provider was called by this audit.
- No AI provider was called.
- No broker API was called.
- No SLI was implemented or changed.
- No Git staging, commit, reset, restore, checkout, clean, stash, or revert was performed.
- No recommendation was automatically implemented.

## Final Safety Accounting

```text
CODE_CHANGED = NO
DATABASE_CHANGED = NO
MIGRATIONS_RUN = NO
REDIS_CHANGED = NO
REAL_BROKER_CALLS = 0
AI_CALLS = 0
STRATEGY_CHANGED = NO
SIGNAL_GENERATION_CHANGED = NO
EXECUTION_CHANGED = NO
OUTCOME_SEMANTICS_CHANGED = NO
SLI_CHANGED = NO
GIT_STAGED = NO
GIT_COMMITTED = NO
```
