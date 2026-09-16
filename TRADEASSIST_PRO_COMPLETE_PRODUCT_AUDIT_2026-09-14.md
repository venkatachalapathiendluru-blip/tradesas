# TradeAssist Pro Complete Product / Performance Audit

Audit date: 2026-09-14
Repository: /home/venkat/trade/trading_assistant
Scope: Read-only product, architecture, data-integrity, performance, safety, and option-buyer review.

## 1. Executive Summary

TradeAssist Pro is a Django-centered Indian F&O platform with a secondary FastAPI/React surface, multiple directional signal engines, live/cached option-chain paths, trap intelligence, historical analysis, automated execution, paper trading, and experimental AI/MBIE components.

The strongest intended buyer workflow is War Room -> Option Chain -> evidence and readiness checks -> guarded execution -> Open Trades/P&L -> review. The current product is capable but fragmented. Multiple signal, intelligence, cache, background-task, and presentation paths make canonical ownership and live provenance difficult to prove.

The running history page was populated and its one-year chart matched the selected one-year filter. The platform data check returned UPSTOX_AUTH=False, so genuine live option-data proof was unavailable during this audit. The history page is appropriate for historical context, not live entry confirmation.

Final verdict: NEEDS_MORE_INVESTIGATION

No production code, templates, database data, signal logic, execution, AI, Redis, Celery, or APIs were modified for this audit. The only file created is this report.

## 2. Product Identity and Core

Actual identity: professional Indian F&O option-buyer signal and execution platform, with advanced automation and research surfaces.

Core option-buyer features:

- War Room directional context, signals, traps, and readiness.
- Option Chain with OI/PCR/max-pain/Greeks paths.
- Signal Log and signal outcome tracking.
- Paper-first guarded execution.
- Open Trades, monitoring, T1/SL, reconciliation, and P&L paths.
- Historical records, backtesting, and trade review.

Supporting features: Dashboard, Sniper, Reversals, Events, News, Risk Dashboard, Journal, Smart Alerts, Broker Setup.

Advanced/admin/experimental features: AutoTrade, Algo Vault, Active Bots, Algo Forge, Fund Manager, Backtest Terminal, Strategy Lab, AI Analyst, MBIE, RAG, LangGraph, and trade-memory bridges.

Features that may look live but are not proven live: any page whose upstream connection is unavailable or whose source/freshness badge is not backed by a verified current quote. The observed UPSTOX_AUTH=False state is direct evidence for this environment.

## 3. Current Architecture

### Web and frontend

- Django 4.2 templates serve the main trading pages.
- Daphne and Channels provide ASGI and WebSocket support.
- FastAPI exists as a high-performance API layer.
- React/Vite exists under frontend with TradingCockpit, widgets, Zustand state, and trading components.

### Market data

- Upstox integration: optionchain/upstox.py and related services.
- Angel One/SmartAPI fallback: optionchain/angelone.py.
- yfinance fallback/history: marketdata views and backtest code.
- Redis: cache, token state, job status, and realtime coordination.
- Daily MarketRecord history and HistoricalOptionSnapshot persistence.

### Intelligence

- Directional and secondary signals in marketdata, accounts, traps, and option_reversal.
- Trap intelligence includes order flow, CVD, GEX, order blocks, and smart-money composition.
- MBIE contains AI gateway, temporal, historical-memory, traps, LangGraph, and realtime-AI code.
- Knowledge/RAG code exists under knowledge.

### Execution

- AutoTrade models/tasks/order services/execution-state/fill/reconciliation/trailing paths exist.
- CopyTrade code exists; navigation comments identify it as structurally dormant.
- Paper mode and execution guard paths exist.
- No real broker order was placed during this audit.

### Background and database

- Celery tasks exist across accounts, autotrade, marketdata, traps, copytrade, and execution.
- Long Django migration histories exist across installed apps.
- Development uses SQLite; production configuration lists PostgreSQL.

## 4. Runtime Evidence

Read-only database counts:

| Dataset | Count |
| --- | ---: |
| MarketRecord | 55,541 |
| MarketSnapshot | 0 |
| HistoricalOptionSnapshot | 131,403 |
| TradeSignal | 77 |
| AutoTrade | 12 |

Live authentication check: UPSTOX_AUTH=False.

Observed NIFTY history page:

- 246 sessions for filter=1year.
- Last record: 11 Sep 2026.
- Chart period: 1Y.
- Chart source label: db.
- Historical bias is visibly separate from option-entry confirmation.
- Option-chain confirmation link is present.

## 5. Complete Sidebar Inventory

Cockpit: Dashboard, War Room, Option Chain, Trade Terminal.

Trading Tools: Sniper Levels, Reversals.

AI: AI Analyst.

Track: Signal Log, Trade Journal, Events Calendar.

Execution: P&L Book, Open Trades, AutoTrade, Algo Vault/Browse Algos, Active Bots, Algo Forge, Backtest Terminal, Fund Manager, Risk Dashboard, Smart Alerts.

Edge Lab: News Flow, Session History, Strategy Lab, Algo Trading Course.

Account: Broker Setup, Subscription, Trader Profile, Support, Help Center, Strategy Guide.

Admin: Users, Revenue, P&L Dashboard, Django Admin.

The navigation template also documents hidden or deprioritized 0DTE, Simulator, Multi-Leg UI, Leaderboard, CopyTrade, Scalp Scanner, sector/manual scanners, and other legacy routes. URLs may remain reachable even when absent from navigation.

## 6. Feature Audit

| Feature | Buyer value | Health | Data quality | Cost | Recommendation |
| --- | ---: | --- | --- | --- | --- |
| War Room | 5 | Working, broad | Mixed/conditional | High | KEEP - CORE |
| Option Chain | 5 | Working when authenticated | Live/cache/fallback | High | KEEP - CORE |
| Trade Terminal | 4 | Partial verification | Conditional live | High | KEEP - CORE |
| Signal Log | 5 | Working | Stored/derived | Medium | KEEP - CORE |
| Open Trades | 5 | Partial verification | Broker confirmation required | Medium/high | KEEP - CORE |
| P&L Book | 4 | Partial verification | Authoritative facts required | Medium | KEEP - CORE |
| Sniper Levels | 4 | Partial verification | Derived/history/live mix | Medium | KEEP - SUPPORTING |
| Reversals | 3 | Partial verification | Derived | Medium | KEEP - ADVANCED |
| Risk Dashboard | 4 | Partial verification | Derived risk metrics | Medium/high | KEEP - SUPPORTING |
| Journal | 4 | Partial verification | User-private | Low/medium | KEEP - SUPPORTING |
| Events/News | 3-4 | Partial verification | External freshness required | Medium | KEEP - SUPPORTING |
| Session History | 3 | Working | Historical plus fallback chart | Medium/high | KEEP - SUPPORTING |
| AutoTrade | 4 | Safety-critical partial | Paper/live distinction required | High | KEEP - ADVANCED |
| AI Analyst | 2 | Beta/partial | AI-derived | High | HIDE BY DEFAULT |
| Algo Vault/Bots/Forge | 2 | Partial | Runtime/performance unproven | Medium/high | HIDE BY DEFAULT |
| Strategy Lab/Backtest Terminal | 2-3 | Partial | Historical/theoretical tiers | High | MERGE CONCEPTUALLY |
| Fund Manager | 2 | Partial | Capital/risk state | High | KEEP - ADMIN |
| Course/Guide/Help | 0-1 | Partial/unknown | Static/docs | Low | HIDE BY DEFAULT |

## 7. Option-Buyer Capability Matrix

| Capability | Status |
| --- | --- |
| Market direction | EXISTS |
| CALL/PUT selection | EXISTS, multiple engines |
| Strike and expiry | EXISTS/PARTIAL |
| Premium, spread, liquidity | PARTIAL |
| Entry, SL, T1, T2, R:R | EXISTS/PARTIAL |
| OI, PCR, max pain | EXISTS/PARTIAL |
| CVD and GEX | EXISTS/PARTIAL |
| IV and Greeks | PARTIAL |
| IV rank and complete theta workflow | UNKNOWN/PARTIAL |
| Trap confirmation | EXISTS/PARTIAL |
| Risk/no-trade state | EXISTS |
| Monitoring and exit | EXISTS/PARTIAL |
| Historical learning | EXISTS |
| Post-trade review/trade memory | PARTIAL |

The missing product-level contract is one canonical buyer setup containing direction, strike, expiry, premium quality, freshness, invalidation, risk, evidence, and BUY/WAIT/AVOID state.

## 8. Feature Overlap Matrix

| A | B | Overlap | Finding | Recommendation |
| --- | --- | ---: | --- | --- |
| Dashboard | War Room | 45% | Overview versus decision cockpit | Keep roles distinct |
| War Room | Option Chain | 40% | Direction and option selection | Share canonical data |
| War Room | Trade Terminal | 35% | Context versus manual chart/action | Keep, cross-link |
| Signal Log | Journal | 35% | System facts versus user notes | Keep separate |
| Signal Log | Session History | 30% | Signals versus index sessions | Keep separate |
| Sniper | Option Chain | 35% | Strike/entry support | Consume common chain facts |
| Reversals | War Room | 30% | Competing directional views | Label secondary |
| AI Analyst | War Room AI | 50% | Explanations of same context | One evidence package |
| Backtest Terminal | Strategy Lab | 70% | Historical strategy evaluation | Strong merge candidate |
| AutoTrade | Open Trades | 50% | Configuration versus position state | Keep linked |
| P&L | Journal/Trade Memory | 35-40% | Money facts versus learning | Separate authority/commentary |
| Algo Vault | Active Bots/Forge | 40-45% | Catalog, deployment, authoring | Advanced lifecycle group |

Percentages are architectural estimates, not user analytics.

## 9. Ideal Option-Buyer Workflow

Present: open app, market status, index, direction, CE/PE, strike, expiry, risk, signals, traps, execution, monitoring, exit, history.

Partial: live source/freshness, premium quality, spread/slippage, IV/IV-rank, unified setup, trade-memory fact separation, mobile workflow.

Overcomplicated: multiple signal pages, multiple research pages, separate AI/intelligence surfaces, and large automation navigation for a manual buyer.

Recommended primary path:

1. War Room establishes regime, direction, no-trade state, and evidence.
2. Option Chain confirms expiry, strike, premium, spread, OI, volume, IV, and liquidity.
3. Signal Log records the canonical signal and outcome state.
4. Execution remains paper-first and guarded.
5. Open Trades/P&L show broker-confirmed facts.
6. Journal/Trade Memory separates facts from commentary.

## 10. Primary Screen Audit

War Room appears intended to answer market status, live state, index, spot, direction, CE/PE, strike, premium, entry, SL, targets, R:R, confidence, reasons, traps, and execution state. The exact live answer is conditional because current Upstox authentication was false.

Cognitive load is high: users likely need scrolling and navigation between War Room, Option Chain, and execution/monitoring. The product is information-rich but not yet a single compact decision cockpit.

## 11. Data Provenance Matrix

| Value | Sources | Main risk |
| --- | --- | --- |
| Spot/LTP | Upstox, Angel, yfinance, cache, DB | Stale/fallback value presented as live |
| Bid/ask | Option-chain upstream paths | Missing spread can misstate fillability |
| IV/Greeks | Chain/derived calculations | Theoretical versus broker-provided confusion |
| OI/PCR | Chain and historical snapshots; multiple code paths | Stale or non-canonical value |
| Max pain | Chain calculation | Incomplete contract universe |
| DTE/expiry | Helpers, config, upstream | Calendar/config divergence |
| Signal/confidence | Multiple engines and TradeSignal | Conflicting source and false probability impression |
| SL/T1/T2 | Signal/setup/autotrade | Planned values versus broker facts |
| P&L/fills | AutoTrade/reconciliation/broker | Quote-derived value can corrupt money facts |
| History | MarketRecord/yfinance/DB | Different data tiers |
| Trap episode | traps/MBIE | Detection is not causality |
| Trade memory | MBIE/bridges/journal | Facts and commentary can mix |
| AI response | Gateway/providers/LangGraph | Stale context/hallucination/privacy |

Every buyer-facing tile should expose source, timestamp, freshness, and fallback/theoretical status where applicable.

## 12. Realtime Performance Audit

Expected flow is broker WebSocket -> normalizer -> Redis -> Pub/Sub -> FastAPI/Channels WebSocket -> React/store/UI. Related code exists in optionchain, fastapi_app, autotrade websocket-trigger code, and frontend state.

P1 concerns:

- Upstream live proof unavailable.
- Multiple WebSocket-related implementations.
- Django cache and separate option-chain in-memory cache.
- Potential sync ORM work inside async boundaries.
- Unknown queue drops/backpressure/reconnect-storm behavior.
- Unknown realtime tick database write behavior.
- High-frequency trap/orderflow capture may amplify writes.

P2 concerns:

- Dense server-rendered DOM and large option-chain tables.
- Full page reload after some sync/backfill operations.
- Multiple frontend/server-rendered state surfaces.
- Unmeasured subscription cardinality and polling cost.

No live tick was faked.

## 13. Database Performance Audit

MarketRecord has 55,541 rows and is queried heavily by the large marketdata view module. History performs filtered and all-time passes, Python streak calculations, pattern queries, and trade-plan lookups. Some prefetching is present, but the overall view module contains many independent ORM paths.

MarketSnapshot has zero rows, so its API path is currently unpopulated in this database.

Required measurement, not established here:

- Every-tick synchronous writes.
- Option-chain snapshot write frequency.
- Query counts and latency for War Room, Option Chain, Signal Log, and Open Trades.
- Coverage of user/tenant/time/instrument indexes.
- Retention behavior for historical and orderflow tables.

No models or indexes were modified.

## 14. Celery / Background Job Audit

Task families found: signal generation, outcome resolution, AutoTrade execution, position monitoring, EOD close, instrument refresh, trap capture, history sync/backfill, backtests, smart alerts, trade-memory bridges, and AI/realtime insights.

Code and task names exist, but this audit did not prove exact active Beat state, task duration, overlap, retry outcomes, or one-and-only-one scheduler behavior. The start script’s refusal to start a second Celery Beat is a useful operational safeguard.

P1: reconcile configured schedules against active worker/beat processes and task execution history before production reliance.

## 15. AI Performance and Safety

MBIE AI Gateway, providers, controlled LangGraph, temporal/history/trap evidence, RAG/knowledge, realtime contracts, and trade-review-related code exist.

The provider was not retried because it had been rate-limited. No real AI provider call was made.

Unresolved:

- Calls per tick/signal/minute.
- Duplicate AI paths and cache/debounce budget.
- Runtime integration of every MBIE component into War Room.
- Complete tenant isolation of private knowledge, memory, and cached responses.
- Evidence freshness and response-validation behavior in production.

AI must remain outside the execution plane and must not authoritatively provide LTP, fills, P&L, quantity, risk, or order status.

## 16. Security and Safety

Authentication decorators, CSRF patterns, execution guard, paper mode, fill/reconciliation code, and security-focused tests exist.

P1 areas requiring dedicated proof:

- Tenant isolation across MBIE, knowledge, trade-memory, AI-cache, FastAPI, and WebSocket routes.
- Uniform authorization on newer endpoints.
- Webhook authentication, rate limits, token redaction, security headers, and OAuth state/IDOR behavior at runtime.
- Universal live/paper display state.
- Identical guard/idempotency/fill contract on every execution route.

Recommended access boundaries are authenticated user-scoped trading pages, user-scoped execution and memory, admin-only capital/revenue/user pages, and rate-limited authenticated AI.

No broker call was made.

## 17. Mobile and Responsive Audit

Responsive CSS, mobile navigation, KPI layouts, and scrollable history components exist. The history table is necessarily horizontally dense. War Room and Option Chain need explicit validation at 375x812, 390x844, 412x915, 768, 1024, 1280, 1366, 1440, 1600, and 1920.

Exact viewport screenshots, overflow measurements, and touch testing were not performed. Status: PARTIAL / NEEDS_MORE_INVESTIGATION.

## 18. Navigation and Information Architecture Recommendations

Core visible: War Room, Option Chain, Trade Terminal, Signal Log, Open Trades, P&L.

Signals: Signal Log, Sniper, Reversals, Smart Alerts.

Analyze: Risk, News, Session History, AI Analyst.

Research: Strategy Lab, Backtest Terminal, Events, Journal.

Automation: AutoTrade, Algo Vault, Active Bots, Algo Forge, Fund Manager.

Account/Admin: Broker Setup, Subscription, Profile, Support, Help, admin.

These are recommendations only. Navigation was not changed.

## 19. Ten Core Features

1. War Room evidence package.
2. Live option chain with freshness.
3. Signal Log outcome tracking.
4. Guarded paper-first execution.
5. Broker-confirmed Open Trades.
6. Position monitoring and T1/SL handling.
7. Buyer safety/readiness gates.
8. Trap/smart-money context with provenance.
9. Historical learning and backtest data tiers.
10. P&L, journal, and post-trade review.

## 20. Remove/Deprecate Candidates

No feature is recommended for immediate removal. Candidates for hide-by-default or grouping are Algo Trading Course, Strategy Guide, AI Analyst, Algo Vault, Active Bots, Algo Forge, Fund Manager, Strategy Lab, Backtest Terminal, Reversals, and Session History. They have legitimate advanced, research, or educational users, but they do not all belong in the primary manual option-buyer navigation.

Backtest Terminal and Strategy Lab are the strongest conceptual merge candidate. Hidden legacy URLs should not be deleted without dependency and migration review.

## 21. Top Product Problems

1. Fragmented primary workflow.
2. Multiple competing signal surfaces.
3. Inconsistent live/fallback/stale provenance.
4. Upstream live-data proof unavailable.
5. Incomplete option-specific premium/spread/IV/liquidity flow.
6. No single canonical buyer setup object proven.
7. Historical pattern bias can be mistaken for live entry.
8. AI surface broader than verified runtime need.
9. Trade facts/commentary paths require stronger separation.
10. Live and paper status should be universal.
11. News/event freshness and citation are not uniformly proven.
12. Dense mobile workflow not fully validated.
13. Algo surfaces dilute core navigation.
14. Research surfaces overlap.
15. Legacy routes remain reachable.

## 22. Top Performance Problems

1. Potential realtime tick-to-SQL writes.
2. Multiple realtime implementations.
3. Multiple cache layers.
4. Sync ORM at async boundaries.
5. High-frequency orderflow capture cost.
6. Large historical Python calculations.
7. Large option-chain DOM.
8. Multiple signal engines and schedules.
9. External API retries and overlap.
10. AI calls without measured budget.
11. Full reload after sync/backfill.
12. Repeated history/pattern queries.
13. Unmeasured WebSocket queue drops.
14. Unmeasured reconnect storms.
15. Unmeasured subscription cardinality.
16. Large server-rendered pages.
17. Backfill concurrency pressure.
18. Duplicate frontend/server state.
19. No central latency baseline.
20. No production-scale capacity evidence.

These are risk-ranked findings, not benchmark claims.

## 23. Technical Debt

P1: canonical live-data and provenance contract, canonical signal/PCR/DTE/expiry/option/P&L ownership, realtime performance baseline, tenant-isolation proof, scheduler reconciliation, and execution-state invariants.

P2: monolithic marketdata views, duplicate signal engines/routes, duplicate calculations, overlapping research surfaces, fallback inconsistency, large templates, trade-memory/commentary bridges, and incomplete mobile/performance tests.

P3: documentation drift, deprecated imports/warnings, legacy routes, naming inconsistency, and large WIP/report inventory.

## 24. P0/P1/P2/P3 Roadmap

P0: no new P0 was proven by this audit. Execution remains safety-critical and must not be declared production-safe from UI evidence alone.

P1: prove live data and freshness; reconcile canonical sources; measure realtime/DB/task behavior; finish private-path tenant tests; verify execution invariants; consolidate the buyer workflow.

P2: unify research surfaces; reduce duplicate calculations; complete option-premium quality display; improve mobile validation; add AI/RAG budgets and evidence observability.

P3: documentation, legacy inventory, deprecation planning, warning cleanup.

## 25. What Must Not Change Without Separate Approval

Broker order semantics, execution guard, idempotency, fill verification, reconciliation, strategy rules, signal formulas, thresholds, SL, targets, quantity, risk parameters, live/paper defaults, timestamps, outcome semantics, tenant isolation, and the AI boundary.

## 26. Existing Checks

Command: .venv/bin/python manage.py check
Result: System check identified no issues (0 silenced).

Command: .venv/bin/python manage.py makemigrations --check --dry-run
Result: No changes detected.

Command: git diff --check
Result: Passed with no output.

Command: .venv/bin/python -m pytest -q
Result from the same workspace immediately before this report-only audit continuation: 1446 passed, 159 warnings in 261.13 seconds.

Warnings include existing Django/library deprecations, holiday warnings, naive datetime warnings in tests, deprecated signal-engine imports, and a deprecated Channels close path. No failures were fixed for this audit.

## 27. Files Inspected

marketdata/templates/marketdata/base_trading.html
marketdata/templates/marketdata/history.html
marketdata/templates/marketdata/unified_setup.html
marketdata/templates/marketdata/signal_history.html
marketdata/views.py
marketdata/urls.py
marketdata/models.py
marketdata/tasks.py
marketdata/signal_guard.py
marketdata/master_signal_engine.py
marketdata/secondary_signal_tasks.py
marketdata/execution_engine.py
marketdata/safety_engine.py
optionchain/upstox.py
optionchain/angelone.py
optionchain/services.py
optionchain/data_cache.py
autotrade/models.py
autotrade/tasks.py
autotrade/execution_tasks.py
autotrade/services/
copytrade/tasks.py
traps/
mbie/
knowledge/
fastapi_app/
frontend/src/
accounts/
trading_assistant/urls.py
trading_assistant/settings.py
requirements.txt
installed-app migration directories
existing tests and audit reports

## 28. Files Changed

Created: /home/venkat/trade/trading_assistant/TRADEASSIST_PRO_COMPLETE_PRODUCT_AUDIT_2026-09-14.md

Production code changed for this audit: none.
Templates changed for this audit: none.
Tests changed for this audit: none.
Database data changed for this audit: none.
Signals, execution, AI, Redis, Celery, and APIs changed for this audit: none.

The working tree already contained extensive unrelated and prior WIP modifications. They were preserved.

## 29. Git Status

The working tree was dirty before and remains dirty. No staging, commit, reset, restore, clean, checkout, revert, or stash command was used.

Tracked modifications include accounts, autotrade, copytrade, FastAPI, frontend, marketdata, option_reversal, optionchain, requirements, start_trading.sh, strategy, tests, settings, and traps files.

Pre-existing untracked items include AGENTS.md, audit/phase reports, knowledge, mbie, helper/service modules, and numerous tests including tests/test_execution_guard.py.backup.

Exact status was captured with: rtk proxy git status --short

## 30. Final Verdict

# NEEDS_MORE_INVESTIGATION

Reasons: live Upstox authentication was false; genuine live tick proof is unavailable; realtime, queue, DB-write, scheduler, mobile, and production-latency behavior were not fully measured; canonical-source and tenant-isolation questions remain across newer intelligence paths.

STOP: audit complete. No recommendations were implemented.
