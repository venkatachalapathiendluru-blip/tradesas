# TradeAssist Pro News System — Forensic Audit and Redesign Proposal

**Date:** 2026-09-24  
**Repository:** /home/venkat/trade  
**Status:** Discovery/design complete; implementation not started.

## Executive summary

The working tree contains a live RSS classifier and a separate legacy database news path. They use different sources, persistence, and formulas. The RSS path calculates keyword sentiment, relevance, numeric article impact, a market-wide mood score, and a six-hour option verdict. Trading consumers do not all read this same path: accounts.signal_engine reads the cached aggregate, while execution_engine.detect_news_impact reads MarketNews rows. News visible in the page may therefore differ from news considered by those consumers.

Recent working-tree changes add negation and cost-spike rules, a relevance gate, article impact, AJAX refresh and authenticated /marketdata/api/news/. These are deterministic heuristics but not validated/calibrated. Same-event duplicates count separately; feed weights act as sentiment weights without reliability evidence; the page displays a fabricated confidence percentage and fixed NIFTY premium setup; index-specific impact and market-reaction validation are absent.

The target should be an auditable article → event → per-index evidence pipeline. Preserve separate dimensions and show conflicts and uncertainty. Do not route a replacement into trading consumers before validation and approval.

## 1. Scope and working-tree safety

The checkout already has substantial dirty WIP, including news_engine.py, views.py, models.py, tasks.py, the News template, URLs, settings, AI-provider code, and many unrelated files. This audit did not modify or revert them. Findings describe the current working tree, not necessarily HEAD. Prior reports from Sep 18–21 were consulted and checked against live code where possible.

Inspected code: marketdata/news_engine.py, news_predict_engine.py, views.py, models.py, tasks.py, ai_studio_views.py, execution_engine.py, master_signal_engine.py, accounts/signal_engine.py, accounts/market_events.py, URLs, settings, templates, and news consumers. A read-only SQLite lookup supplied the example. No tests, feed fetches, provider calls, migrations, API requests or broker operations were run.

## 2. Architecture and data flow

    Ten RSS feeds
      → _fetch_feed / feedparser / ThreadPoolExecutor
      → fetch_articles: normalize title/link/summary/date, drop >36h,
        dedup MD5(title[:80]), max 25/feed and 80 total
      → _score + _categories + _sectors + _relevance + _impact_article
      → article dictionaries; no canonical event identity
      → _compute_sentiment
      → cache news_engine:bundle_v3 (240s)
      → news_page / news_board_ajax / authenticated news_api
      → sentiment gauge, article list, high-impact filter, option verdict

    Celery refresh_news_engine → force refresh + sector cache
    Celery fetch_market_news → force refresh + persist via save_articles_to_db

    Separate legacy path:
      views.fetch_and_save_news → different RSS URLs + optional newspaper scrape
      → get_sentiment → MarketNews
      → calculate_impact uses a separate keyword formula

    Consumers:
      accounts.signal_engine → cached aggregate score; ±8 adjustment and hard blocks
      master_signal_engine._build_macro_news_signal → bundle score/categories
      news_predict_engine → verdict + US futures + Gift Nifty
      execution_engine.detect_news_impact → MarketNews DB + VIX jump
      accounts.market_events → scheduled event calendar, not article causality
      AI endpoint → user-supplied headline → LLM or independent keyword fallback
      Telegram imports nonexistent news_engine.fetch_news; caught silently

Current URLs include /marketdata/news/, /news/board/, /news/predict/api/, /news/ai/analyze-news/, /news/ai/sentiment-stats/, /news/ai/latest-alert/, /api/news/, and /news/update/. news_api is login_required in this working tree; update_news is POST-only and login-required. Two Celery jobs can independently force-fetch overlapping feeds. There is no canonical event identity or event clustering.

## 3. Current formulas and calculations

### A. Sentiment: news_engine._score(title, summary)

Lowercases title + summary. Each occurrence in BULLISH_KW adds its configured weight; each BEARISH_KW subtracts it. Single terms use word boundaries; phrases use literal substring search. _is_negated checks up to 40 preceding characters and the last four alphanumeric tokens. Negated bullish weight contributes -0.9×weight; negated bearish contributes +0.9×weight. A cost-spike regex detects fuel/crude/etc followed within 40 characters by rising-price words and subtracts at least 2 (nominally 3), unless one of several mitigation phrases exists. Editorial/recap titles clamp net to [-1.5,+1.5]. Net >=2 is BULLISH, <=-2 BEARISH, otherwise NEUTRAL. Returns sentiment, raw net and up to three matched reason tokens.

Constants are in BULLISH_KW, BEARISH_KW, NEGATORS, NEGATOR_WINDOW=4 and the inline cost-spike/editorial rules. Overlapping phrases can all count. Ambiguous words such as higher, lower, growth, buy and fall do not prove market impact. This measures headline tone with a manually encoded subject correction, not index reaction.

### B. Relevance: _relevance

A match in a sports/crime/entertainment/weather/religion/politics noise regex, without the limited _NOISE_MARKET_GUARD, returns irrelevant and zero. Otherwise MARKET_KW weights are summed; phrases use substrings and single terms word boundaries. If score <2 and no categories/sectors match, irrelevant. Else relevance=min(95, 30 + 5×market keyword sum + 4×category count + 4×sector count). These thresholds/constants are not configurable or empirically validated. A category/sector match can pass an article with weak index linkage.

### C. Categories/sectors

_categories and _sectors apply nonexclusive regex lists over title + summary. They are topic labels, not directional mappings. Broad sector terms such as digital, AI, power, gas and drug may cause false attribution. No per-index mapping exists. INDEX_NAMES checks phrases but does not create a per-index impact object.

### D. High impact

_high_impact returns true if any HIGH_IMPACT_KW is a substring of title + summary. It ignores source, direction, novelty and event cluster. Active fetch sets is_high_impact using impact >= IMPACT_HIGH_THRESHOLD (60), so helper semantics and current flag semantics differ.

### E. Article impact: _impact_article

Returns 0 for irrelevant items. Otherwise:

    catw = max(CATEGORY_IMPACT[categories], default=1.2)
    if no index phrase and no MACRO_CATS: catw *= .5
    if NEUTRAL and no index phrase and no macro category: catw *= .35
    sent = min(abs(raw sentiment score), 12)
    raw = (catw*6 + sent*4 + relevance*.15 + (7 if index phrase else 0))
          * (.85 + .1*feed_weight)
    stock-tip cap=30; non-index IPO cap=45
    age multiplier: 1.0 <3h; .88 <8h; .72 <20h; .55 otherwise;
      .9 when date missing
    impact = int(clamp(raw*age_multiplier, 0, 100))
    is_high_impact = impact >=60

CATEGORY_IMPACT ranges from RBI/FED=9 and FII=8 down to gold=1.5. Feed weights 1.2–2.0 act as source influence. The code comments state intent, but numeric evidence/calibration is not supplied. Beyond 20h the multiplier remains .55 until the 36h fetch cutoff. _parse_dt substitutes now for missing/unparseable dates, making unknown appear fresh. Future dates also receive the maximum-age bucket.

### F. Aggregate mood: _compute_sentiment

The scoring band is first 60 items, market-relevant only, then first 25. Bullish/bearish raw scores are weighted by feed weight; neutral contributes zero to numerator but its weight remains in denominator. score=int(clamp(50 + weighted_mean*5,0,100)). Labels: >=70 Bullish, >=57 Mildly bullish, >=43 Neutral, >=30 Mildly bearish, else Bearish. Counts cover all relevant articles while score covers at most 25. There is no event dedup, impact weighting or age decay within that band. The code comments intentionally split score/count samples, but the UI can imply they match.

### G. Sector mood

For each detected sector, average article raw score; score=int(clamp(50 + average*5,0,100)), same label thresholds. Composite weights use SECTOR_WEIGHTS (Financial Services 35, IT 15, Oil/Gas 14, etc.). Each duplicate can count and article can count in multiple sectors. Comments call these NIFTY sector weights; source/date provenance is not attached.

### H. Option verdict: compute_option_verdict

Uses relevant articles among first 80 with publication within NEWS_VERDICT_WINDOW=6h; missing date is treated as now. Index-phrase or macro category gets vote weight 1.0; other article gets .5. edge=bull_weight-bear_weight; ratio=bull/max(bear,1).

- total<3: WAIT and conf=30.
- Else if score>=57 OR edge>=2, and bulls>=bears: BUY_CE, conf=min(90,55+4×max(edge,bulls)).
- Else if score<=43 OR edge<=-2, and bears>=bulls: BUY_PE, conf=min(90,55+4×max(-edge,bears)).
- Else edge>=2: BUY_CE, conf=55+3×edge.
- Else edge<=-2: BUY_PE, conf=55+3×(-edge).
- Else WAIT, conf=45.
- Severity: STRONG >=80, MODERATE >=60, else WEAK.
- Returns fixed NIFTY ATM setup text: SL -30%, target +35%, exit 2:30; WAIT text includes a 2+ headline edge and event-day straddle.

These percentages are arithmetic constants, not calibrated probabilities. total counts articles, not events; opposing drivers are reduced to a net; no index, price confirmation, option IV/theta, session or expiry. This is an unsupported BUY label and unsupported confidence/setup for the stated product.

### I. News/futures prediction: news_predict_engine

News contribution = clamp(edge×1.5,-16,16), futures = clamp(global_bias_pct×6,-18,18), Gift = clamp(gift_pct×8,-10,10), missing Gift contributes zero. Aggregate score = clamp(50 + contributions,0,100). _pick_option maps >=58 to BUY_CE, <=42 to BUY_PE, during market with absolute predicted move >=1 to STRADDLE, else WAIT. Direction thresholds are ±0.25%. Coefficients/thresholds are hardcoded; no historical calibration appears. Its index argument does not cause news mapping by index.

### J. Legacy database impact and trading consumers

views.calculate_impact uses sentiment base +0/-1/+1, then adds .4 per matching positive keyword and subtracts .4 per matching negative keyword, clamps to [-1,+1], then broad substring sector matches. This differs from _score and _impact_article.

accounts.signal_engine uses aggregate score 0..100: CE adjustment=int((score-50)/7); PE inverse; clamp [-8,8]; blocks CE below 25 and PE above 75; exceptions silently preserve neutral default. Do not change this trading logic as part of news service work without separate authorization.

master_signal_engine._build_macro_news_signal reads top-level bundle categories/score; the current builder returns sentiment, not those top-level keys, so it may see empty categories and default 50. Its exception is swallowed; runtime confirmation needed.

execution_engine.detect_news_impact queries MarketNews within 2h, ordered by absolute impact_score then time, not filtered to index. is_news_driven is (row and abs(impact_score)>=.5) OR VIX jump>=2.0; penalty=20. This is an existing risk consumer and is outside proposed news-only rollout.

## 4. LLM audit

ai_analyze_news calls analyze_with_fallback with requested score, sentiment, bias, keyTakeaway, affectedSectors. JSON parser accepts fenced/prose JSON. Validation only checks sentiment key existence; sentiment is uppercased but enum not validated, score is converted but not clamped, sectors are arbitrary strings, and free-form strategy/bias is passed through. No evidence spans, model/version, fact/opinion status, index map or calibrated confidence is returned. On malformed/provider error it uses _rule_analyze_news, a separate substring classifier and separate terms/thresholds. RSS scoring does not use an LLM. News page commentary is rule-based. The fallback field distinguishes LLM vs rules, but provider/model provenance is not surfaced.

## 5. End-to-end real database trace

Read-only SQLite row:

    Title: Tehran will not surrender in war with U.S., but believes in diplomacy:
      Iran President tells UN
    Source: The Hindu
    published_dt: 2026-09-23 14:54:34 (naive UTC stored value)
    sentiment: Neutral
    impact_score: 0.0
    sectors: ["GEOPOLITICAL"]
    summary: empty

This is a persisted MarketNews fallback example, not claimed as the live RSS result for the same story.

If RSS returns no articles, get_news_intelligence maps this row to sentiment NEUTRAL, score=impact_score×5=0, categories=["GEOPOLITICAL"], sectors=[], relevance=60, weight=1.0, relevant=True. Naive DB time is attached UTC. At audit time its age was about 18h; current article impact is:

    category weight=7.5; macro category=true; no index mention
    raw=(7.5×6 + 0×4 + 60×.15 + 0)×(.85+.1×1)
       =(45+9)×.95=51.3
    recency=.72 (18h)
    impact=int(51.3×.72)=36
    high impact=(36>=60)=false
    mood numerator contribution=0; neutral count contribution=1

If the same row is explicitly sent through legacy calculate_impact, neutral sentiment base is zero and its keyword lists do not include war, so impact can remain zero and a generic neutral summary is stored. RSS _score includes war/conflict bearish terms. This shows the two paths disagree.

With this one neutral article, compute_option_verdict sees total=1 (<3), returns WAIT, confidence=30, severity=WEAK and fixed WAIT copy. The 30 is a branch constant, not a probability.

The authenticated /api/news response returns up to 20 articles with title, URL, source, sentiment, raw score, high-impact boolean, categories and time formatted only as HH:MM. It omits impact components, relevance, index mapping and market confirmation. The News card shows aggregate mood and a separate verdict card with action, confidence, bull/bear count, reason and fixed setup.

## 6. Formula and logic audit

- Positive article tone is not positive index impact: broad terms ignore subject, exposure, surprise and market response.
- Substring/overlap matching can produce false positives and double counting; high-impact and legacy formulas use substring matching.
- Importance is not independent of sentiment: absolute sentiment score contributes to article impact.
- Duplicate articles and same event: only title-prefix dedup within fetch; differing titles/sources survive and inflate aggregates.
- Old news gets a .55 floor before 36h cutoff; unknown timestamps become now; future timestamps are accepted.
- Source weight is treated as credibility without a measurement basis.
- Global news and sector news lack explicit NIFTY/SENSEX/BANKNIFTY mapping.
- Oil/USD/yields/Fed categories exist, but no explicit India transmission/exposure model or observed INR/market evidence.
- Conflicts collapse into weighted net; drivers/counterdrivers disappear.
- No surprise-vs-expected, fact-vs-opinion, event duration, expiry-day sensitivity or market regime in verdict.
- Market/futures/Gift values are additive prediction inputs, not event-linked post-news reaction; no already-priced classification.
- Cache: bundle and sector TTL 240s, predictor prefix nxf_pred:v1 TTL 90s. No scoring version/as-of freshness marker in bundle.
- DB timestamps can be naive; API serializes time-only. Broad exceptions can turn service failure into neutral.
- LLM only extracts a separate heuristic verdict; no strict schema validation or evidence binding.

## 7. Proposed model and formulas (not deployed)

Keep distinct: article tone/evidence/method; event category/status and event timestamp quality; importance independent of direction; per-index relevance and direction with mapping evidence/version; source provenance class without invented numeric reliability; canonical event cluster and article membership; freshness/duration; confidence basis; market regime/reaction; and option support labels (CALL_SUPPORTIVE, PUT_SUPPORTIVE, NEUTRAL, HIGH_UNCERTAINTY, NO_ACTIONABLE_IMPACT).

Calculate independent components and show drivers/counterdrivers. Aggregate once per event cluster and per index. Any composite coefficients, source reliability, mapping values, decay curves, confidence calibration and actionability thresholds remain configurable/TBD pending owner-approved evidence and labeled validation. Keep current mood formula as a shadow comparator until replacement validation exists.

### Target data flow

    immutable provider record + source/publish/fetch timestamps
      → normalized article + exact URL/content hashes
      → exact dedup and auditable candidate event links
      → structured extraction with evidence spans/method/version
      → versioned event and sector/index mappings
      → event-level impact components + freshness/provenance/uncertainty
      → per-index bullish and bearish drivers + conflicts
      → timestamp-aligned market response and option context
      → versioned API + News UI

Near-duplicate/event-cluster similarity thresholds require labeled-pair validation; SHA-256 is exact identity only, not similarity. LLM extracts fields only. Deterministic code validates schema and computes mappings/aggregation. Provider failure or malformed LLM result is explicitly unavailable/rules-only, not fabricated neutral confidence.

### API shape (additive/versioned)

Return as_of UTC, scoring_version, status AVAILABLE/STALE/UNAVAILABLE, indices {NIFTY,SENSEX,BANKNIFTY} with direction, option_support, confidence basis, drivers, counterdrivers and market_reaction; events with event_id, headline, category, article tone, importance+basis, affected indices, freshness, duration+basis, sources, evidence and analysis_method. Retain existing fields during compatibility. Do not return strike/premium recommendation or unsupported win probability.

## 8. Frontend and migration plan

Current page: market mood gauge, sentiment counts/chips, category and impact filters, article rows, pagination, sector board, high-impact alert, AJAX refresh, option verdict card and on-demand AI panel. Missing: per-index bias, event clusters, source evidence quality, market reaction, confidence basis, duration, explicit stale/unavailable status per card.

Target page order: as-of/status; three index cards; high-importance event clusters; bullish drivers; bearish drivers; conflicts/counterdrivers; articles nested under event with source/time/evidence. Make article tone distinct from index impact and LLM extraction distinct from deterministic output.

Additive phases:
1. Preserve baseline and write numeric contract tests for current formulas.
2. Add pure, versioned explainability service in shadow mode; do not wire it to signal/trade consumers.
3. Add approved models: immutable NewsArticle provenance/timestamps/hashes, NewsEvent cluster, versioned NewsAnalysis, explicit index mapping and impact evidence/config version, optional market reaction observations. Keep MarketNews during migration.
4. Validate clustering/mappings against labeled data; no accuracy/profit claim without measured results.
5. Add versioned/authenticated API with ISO timestamps, as-of/status and per-index explanation; preserve current response.
6. Update News UI and remove fabricated probability/setup after compatibility review.
7. Review signal/chat/briefing/Telegram consumers separately; preserve existing trading adjustments and broker integration.
8. Retire duplicate paths only after dependency/data-retention review.

Tests needed: numeric legacy contracts; bullish/bearish/neutral/negation/substring; stale/breaking/missing/future/timezone; duplicate and same-event clustering; conflicts; source classes; malformed LLM; missing mappings; NIFTY/SENSEX/BANKNIFTY, oil/USD/Fed/RBI/geopolitics; expiry/session; market-confirmed/contradicted/priced-in; cache hit/miss/stale; API auth/compatibility; historical calibration.

## 9. Implementation boundary

AGENTS.md requires explicit user approval before running makemigrations for any new model/migration. Event clusters, source provenance, independent timestamps and mapping versions cannot be faithfully represented by the current MarketNews model. Source reliability, mapping, decay, confidence calibration and option-support eligibility values are not present or validated. This turn completes forensic discovery/design, but does not activate new scores or alter trading behavior. The next concrete gate is review/approval of additive schema and configuration ownership, then migration generation and review. No code files changed; no tests were run.
