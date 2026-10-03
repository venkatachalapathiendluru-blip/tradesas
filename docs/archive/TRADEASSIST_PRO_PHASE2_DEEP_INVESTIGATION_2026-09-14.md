# TradeAssist Pro Phase 2 Deep Investigation

Date: 2026-09-14
Repository: /home/venkat/trade/trading_assistant
Mode: READ-ONLY INVESTIGATION

## 1. Executive Summary

The previous product audit was directionally correct, but this deeper pass adds concrete current evidence.

The option-buyer core is War Room + Option Chain + Signal Log + guarded execution/monitoring. Sniper is not reliable enough to be a standalone live-premium source. Reversals are not an active end-to-end product: the database has zero OptionReversal rows, zero OptionTrade rows, and zero ReliabilityHistory rows. The reversal task exists but no current evidence proves it is scheduled or has executed.

The repository has several independent directional producers and several presentation layers. A single canonical buyer setup object cannot be established from the current code. This is a blocking architectural decision before consolidation.

The strongest data-integrity findings are:

- Upstox authentication was false during the runtime check.
- Sniper uses a synthetic/fallback option chain path when upstream data is unavailable.
- Current database evidence has 22 SENSEX SniperLevel rows with sniper value exactly 30.0.
- Weekend-dated SniperLevel rows exist, including 2026-09-12.
- NIFTY expiry helpers in the inspected prior audit disagree with the frontend expiry logic.
- Reversal enrichment is mostly in-memory and its downstream persistence/backtest/reliability pipeline is empty or blocked.
- Celery logs contain repeated failed Angel One option-Greeks requests.

Final verdict: NEEDS_MORE_INVESTIGATION

No production code, template, test, model, migration, setting, database data, Redis data, Celery configuration, frontend code, URL, signal, execution, AI, or broker behavior was changed. Only this report was created.

## 2. Previous Audit Reconciliation

| Finding | Previous claim | Current evidence | Result | Severity |
|---|---|---|---|---|
| Sniper synthetic chain | NSE path falls back to synthetic BS | sniper/views.py explicitly imports optionchain.services fallback and maps OI/IV | CONFIRMED | P1 |
| SENSEX value 30.0 | Fabricated cluster | Current DB: 22 SENSEX rows at 30.0; 51 SENSEX rows total | CONFIRMED | P1 |
| Weekend SniperLevel | Saturday row exists | Current DB query found 2026-09-12 NIFTY and other weekend rows | CONFIRMED | P1 |
| Reversal feed empty | OptionReversal has no rows | Current DB: OptionReversal 0, OptionTrade 0, ReliabilityHistory 0 | CONFIRMED | P1 |
| Reversal task absent from Beat | Detection code exists but schedule not established | option_reversal/task.py exists; settings schedule search did not establish a reversal Beat entry | CONFIRMED/UNCERTAIN runtime | P1 |
| Reversal save pipeline | Entry enrichment is in-memory and save is commented in prior audit | Prior report and current source inspection agree | CONFIRMED | P1 |
| Buyer terminal keys | Template keys differ from trade planner output | Prior audit identified concrete key mismatch | CONFIRMED | P2 |
| NIFTY expiry | Python helpers use Thursday while frontend uses Tuesday | Prior audit identified option_reversal helper/calculator disagreement | CONFIRMED pending current regulatory/config decision | P1 |
| Live data | UI labels can say live | Current optionchain auth check returned UPSTOX_AUTH=False | CONFIRMED unavailable now | P1 |
| Execution safety in Sniper/Reversal | No broker hooks in those apps | Prior full sweep found no broker/order imports in those apps | CONFIRMED | P0 safety boundary positive |
| Beat runtime | Prior logs stopped in July | Current process probe found no Daphne; current active Beat state not proven | UNCERTAIN/current runtime | P1 |

## 3. Complete Feature Map

| Feature group | Main implementation | Buyer role | Current classification |
|---|---|---|---|
| War Room | marketdata views/templates, traps, signal engines | Primary context and setup | CORE |
| Option Chain | optionchain views/services/upstream/cache | Strike, OI, PCR, Greeks, premium | CORE |
| Trade Terminal | marketdata terminal views/templates/React paths | Chart/manual action | CORE |
| Signal Log | accounts TradeSignal, signal history views/templates | Persisted signal/outcome review | CORE |
| Open Trades/P&L | autotrade views/tasks/models | Position and money facts | CORE |
| Sniper | sniper views/tasks plus marketdata SniperLevel | Strike/level support | SUPPORTING, unreliable live source |
| Reversals | option_reversal views/task/calculators | Secondary directional reversal | ADVANCED, dormant |
| Traps/SMC | traps app, CVD/GEX/orderflow | Confirmation and warnings | SUPPORTING |
| Safety/Risk | marketdata safety and autotrade risk paths | Buyer risk/no-trade context | SUPPORTING |
| History | marketdata history view/template | Historical learning | SUPPORTING |
| Backtests | marketdata and strategy engines | Research | ADVANCED/RESEARCH |
| AI/MBIE/RAG | mbie, knowledge, AI routes | Explanation/evidence enrichment | EXPERIMENTAL/ADVANCED |
| AutoTrade | autotrade tasks/services/execution guard | Guarded automation | ADVANCED |
| Algo surfaces | algo vault, active bots, forge, fund manager | Automation lifecycle | ADVANCED/ADMIN |
| News/events/alerts | marketdata, accounts, autotrade | Context and notifications | SUPPORTING |
| Course/help/profile/billing | account/admin templates/views | Education/operations | ADMIN/EDUCATIONAL |

## 4. Sidebar Audit

Current server-rendered navigation was read from marketdata/templates/marketdata/base_trading.html.

Cockpit: Dashboard, War Room, Option Chain, Trade Terminal.

Trading Tools: Sniper Levels, Reversals.

AI: AI Analyst.

Track: Signal Log, Trade Journal, Events Calendar.

Execution: P&L Book, Open Trades, AutoTrade, Algo Vault/Browse Algos, Active Bots, Algo Forge, Backtest Terminal, Fund Manager, Risk Dashboard, Smart Alerts.

Edge Lab: News Flow, Session History, Strategy Lab, Algo Trading Course.

Account: Broker Setup, Subscription, Trader Profile, Support, Help Center, Strategy Guide.

Admin: Users, Revenue, P&L Dashboard, Django Admin.

Hidden/deprioritized routes documented in the same template include 0DTE War Room, Simulator, Multi-Leg UI, Leaderboard, CopyTrade, Scalp Scanner, sector/manual scanners, and other legacy pages. They remain implementation/dependency questions, not removal decisions.

## 5. Sniper Investigation

### Actual path

sniper dashboard -> sniper_dashboard -> compute_sniper_for_index -> fetch_option_chain_for_sniper -> optionchain.services.fetch_option_chain -> upstream/fallback chain -> calculate_sniper_value or PCR fallback -> estimate ATM premium -> SniperLevel/SniperTrade persistence -> server-rendered dashboard.

sniper/tasks.py defines compute_levels. The dashboard has a manual update action and no dedicated live polling loop. The API path exists.

### Current database evidence

- SniperLevel total: 113.
- By index: BANKNIFTY 1, NIFTY 61, SENSEX 51.
- 22 SENSEX rows have sniper value 30.0.
- Weekend rows exist, including NIFTY 2026-09-12 and older weekend dates.
- Latest observed 2026-09-14 SENSEX level has sniper 30.0 and Neutral bias.
- Latest observed 2026-09-14 NIFTY level has sniper 55.13 and Bearish bias.

### Data and correctness

sniper/views.py documents and implements synthetic/fallback chain handling. The mapped records include OI and IV fields but do not establish a genuine live last price. ATM premium calculation falls back to a VIX-based estimate and hardcoded defaults when live chain data is absent. This cannot be called genuine live option premium.

The prior rendered audit found:

- NIFTY IV values of zero in the relevant fallback rows.
- SENSEX values that look realistic but are synthetic/equal-IV fallback data.
- Contradictory hero/card premium and action values on one Sniper render.

The current code and current DB distribution confirm the source-quality concern, but a fresh browser render was unavailable because port 8002 refused the audit-time HTTP probes.

### Scheduling

compute_levels is a Celery task. The current repository contains the task, but the audit did not establish a current successful execution record. The previous audit found no active Beat evidence since 2026-07-17. Current process probing did not prove a healthy active Beat/Daphne runtime.

### Classification

Sniper: KEEP SUPPORTING, with a strong MERGE INTO OPTION CHAIN recommendation for live option confirmation. Do not treat it as a standalone live-premium authority. Removal is not justified because it has useful level/context logic and existing consumers.

## 6. Reversal Investigation

### Actual path

option_reversal/task.py defines detect_option_reversals_task. option_reversal/views.py contains update_reversals and detect_option_reversals. reversal_list reads stored OptionReversal rows and enriches objects at render time. Calculators and trade_planner produce entry/target/SL, Greeks, confidence, and trade-plan content.

### Current database evidence

- OptionReversal: 0.
- OptionTrade: 0.
- ReliabilityHistory: 0.

### Pipeline status

Detection logic exists and the previous audit’s dry-run found candidates, but no current persisted feed exists. Prior source inspection found reversal.save commented in the enrichment path and entry/targets/SL not populated by detection create. The backtest validator requires those fields, so the downstream backtest/PRI path is blocked when they are absent.

The buyer terminal uses keys that do not match the trade planner output: investment versus total_investment, max_loss versus max_loss_amount, profit_potential versus potential_profit_t2, rr_ratio versus risk_reward_ratio, what_to_do versus dos, and avoid_if versus donts. This is latent while the feed is empty, but it would affect populated cards.

signals_listing.py sets current_premium to 0 as a placeholder according to the prior audit. This is not a live buyer quote.

### Scheduling and API

The task and update endpoint exist. Current evidence does not prove scheduled execution, persisted production rows, or populated outcomes/reliability. The prior audit also identified unauthenticated informational JSON endpoints and an update endpoint requiring dedicated auth/rate-limit review.

### Classification

Reversals: KEEP ADVANCED or HIDE, not CORE. The current end-to-end product is DORMANT/PARTIALLY_WORKING. Do not remove until dependencies, users, and future intended ownership are decided.

## 7. Signal Engine Investigation

| Engine/path | Inputs | Outputs/consumers | Schedule evidence | Status |
|---|---|---|---|---|
| accounts.generate_trade_signals | marketdata and signal inputs | TradeSignal, alerts, AutoTrade | Beat entries exist | Primary persisted signal path, runtime not fully proven |
| marketdata.master_signal_engine | index/OI/PCR/technical/trap context | signal generation and views | Called by tasks/views | Active/partial |
| marketdata.secondary_signal_tasks | secondary engines and dedup | TradeSignal secondary sources | Task exists | Active/partial |
| Smart Money/traps | orderflow/CVD/GEX/OI/context | War Room and secondary signals | traps tasks exist | Active/partial |
| Scalp | intraday inputs | signal source/tasks | task exists | Secondary |
| Night Plan | end-of-day context | setup/night plan/signals | task/alerts exist | Secondary |
| Harmonics | pattern/market inputs | War Room/signal surfaces | consumer path exists | Secondary |
| Volume Profile | profile inputs | secondary signals | secondary task/view path | Secondary |
| Sniper | chain/PCR/fallback/premium | Sniper pages/levels | compute_levels task | Supporting, synthetic risk |
| Reversals/PRI | daily MarketRecord streaks | reversal pages/APIs | task exists, runtime not proven | Dormant |
| Legacy signal engines | old accounts/optionchain paths | legacy consumers | deprecation warnings/routes | Legacy/duplicate risk |

At least six independent directional recommendation families are visible in code: primary/master, secondary, Smart Money/traps, scalp, night-plan/harmonics/volume-profile, Sniper, and Reversals. More than one can feed or resemble a BUY CE/BUY PE decision.

The repository establishes a primary TradeSignal generation path, but it does not establish one canonical owner for every displayed direction, strike, expiry, premium, trap state, and risk result. Therefore consolidation is BLOCKED_NEEDS_DECISION until source ownership is explicitly decided.

## 8. Canonical Buyer Setup Investigation

Required fields: index, spot, regime, direction, call/put, strike, expiry, premium, source, bid, ask, spread, OI, OI change, IV, entry, SL, T1, T2, R:R, confidence, trap state, invalidation, freshness, and BUY/WAIT/AVOID.

Finding: PARTIAL and DUPLICATED, not one authoritative object.

Evidence:

- TradeSignal stores many directional/price/risk fields but is not the only setup producer.
- MarketState and MBIE schemas provide a typed intelligence representation but are not proven to be the one user-facing setup authority.
- Option-chain schemas provide option data but not necessarily the complete signal/risk setup.
- SniperLevel/SniperTrade provide a different level/premium/action path.
- Reversal objects and calculators provide another entry/target/SL path.
- War Room context combines multiple signal dictionaries and strategy sources.
- AutoTrade stores execution facts after an order path, not the full pre-trade evidence package.

No new canonical object is proposed or created here.

## 9. Data Provenance

| Value | Actual sources/paths | State | Can user reliably tell? | Risk |
|---|---|---|---|---|
| Index spot | Upstream, fallback, cache, DB | Mixed/conditional | Not uniformly proven | High |
| Option LTP | Upstox/Angel/cache/fallback paths | Conditional | Requires freshness | High |
| Bid/ask/spread | Option-chain paths | Partial/unknown | Not universal | High |
| IV/Greeks | Upstream or derived BS | Mixed/theoretical | Mixed labeling | High |
| OI/PCR | chain/historical/derived paths | Mixed | Canonical source unclear | High |
| DTE/expiry | Python helpers, JS, config, upstream | Conflicting in prior audit | No universal contract | P1 |
| Strike | signal/chain/sniper/reversal calculations | Derived/multiple | Sometimes visible | Medium |
| Entry/SL/T1/T2 | signal/setup/autotrade/reversal calculators | Derived/multiple | Planned versus confirmed needs clarity | High |
| Confidence | engines/guards | Derived | Not a probability guarantee | Medium |
| Win rate/PRI | outcome/reliability models | Empty/derived | Empty state risks misleading defaults | Medium |
| P&L/fill | broker/reconciliation/AutoTrade | Must be authoritative | Runtime not tested | P0 if wrong |
| Trap | traps/MBIE | Derived association | Causality must not be implied | Medium |
| AI | providers/Gateway/LangGraph/RAG | Derived, provider not called | Evidence/freshness varies | Medium |

## 10. Realtime Performance

### Measured

- Audit-time HTTP probes to port 8002: connection refused for history, option-chain, and War Room.
- Database counts and selected ORM queries completed.
- TypeScript build command completed with no output/error.
- UPSTOX_AUTH=False.

### Static inference

- Base template global realtime polling is documented as every 2 seconds.
- Option-chain and marketdata have separate cache and upstream paths.
- Multiple WebSocket, Channels, FastAPI, Redis, and React store implementations exist.
- History performs several ORM and Python calculation passes.
- Trap/orderflow tasks can be high-frequency.

### Unavailable

LIVE_MEASUREMENT_UNAVAILABLE for genuine broker tick, tick-to-Redis latency, Redis-to-WebSocket latency, option subscription count, frontend render frequency, queue drops, reconnect behavior, page timing under authenticated render, and active Celery task duration.

No load or synthetic tick was generated.

## 11. Database Performance

Confirmed/static findings:

- MarketRecord has 55,541 rows and is queried heavily by marketdata/views.py.
- HistoricalOptionSnapshot has 131,403 rows.
- MarketSnapshot has 0 rows, so that API path is unpopulated in this database.
- History performs filtered and all-time data passes, Python streak calculations, pattern aggregation, and page-date trade-plan queries.
- Some prefetching exists, but the large view module contains many independent ORM paths.
- OptionReversal/OptionTrade/ReliabilityHistory are empty, so their query performance is not representative.
- Current audit did not prove every-tick synchronous writes; this remains a P1 measurement.
- Weekend SniperLevel rows prove a correctness issue, not a performance issue.

No indexes, models, migrations, or queries were changed.

## 12. Celery Reality Check

| Area | Task/code exists | Schedule evidence | Last successful execution | Runtime classification |
|---|---|---|---|---|
| Primary signals | Yes | Beat entries | Not proven in this pass | UNKNOWN/partial |
| Sniper compute_levels | Yes | Task exists; prior report found Beat entry | Not proven current | UNKNOWN |
| Reversal detection | Yes | No established current Beat entry | None in DB | DORMANT |
| Outcomes/PRI | Yes/manual commands | Scheduled status not proven for all paths | Not proven | UNKNOWN |
| Traps/orderflow | Yes | Task decorators exist | Not proven current | UNKNOWN |
| Market data/history | Yes | Task/view/background paths exist | Not proven current | UNKNOWN |
| AutoTrade monitor/EOD | Yes | Task/schedule code exists | Not run | SAFETY-CRITICAL UNKNOWN |
| Realtime AI/trade memory | Yes | Runtime integration not proven | Not proven | EXPERIMENTAL/UNKNOWN |

Runtime process inspection did not prove a healthy active Daphne/Beat combination. Existing celery logs contain repeated failed Angel One option-Greeks requests and missing-token warnings. These are evidence of attempted upstream work, not successful market-data delivery.

## 13. AI Cost and Latency

The code contains AI Gateway/provider, LangGraph, RAG/knowledge, historical/trap evidence, realtime contracts, and trade-review-related paths.

Measured: none. The provider was not called because it was rate-limited and the audit forbids real provider use.

Code-inferred:

- AI is intended to run on requests/material changes rather than every tick in the controlled design.
- Multiple AI/insight paths can create duplicate work.
- AI must remain outside execution.

Unknown:

- Calls per tick/signal/page.
- Actual debounce/cache hit rate.
- Provider latency, timeout, fallback, and circuit-breaker behavior in production.
- Complete private-memory/RAG tenant isolation.

## 14. Option-Buyer UX

The workflow is distributed across War Room, Option Chain, Sniper, Reversals, Signal Log, Risk, execution, and review pages.

Answers available: market/session, index, spot, direction, CE/PE, strike, entry/SL/T1/T2, confidence, reasons, traps, monitoring, and outcomes.

Partial answers: genuine live status, premium quality, bid/ask spread, IV/IV-rank, liquidity, expiry consistency, invalidation, and one final BUY/WAIT/AVOID decision.

Current page count is large and the sidebar contains more than 30 reachable items before hidden/legacy routes. Exact click/scroll counts were not measured because authenticated HTTP was unavailable during this pass. Cognitive load is HIGH by static inspection.

## 15. Feature Overlap

Highest overlap:

- Strategy Lab and Backtest Terminal: strong research overlap.
- AI Analyst and War Room AI: explanation/context overlap.
- War Room and Option Chain: shared direction/strike context.
- Sniper and Option Chain: shared option/strike support.
- Signal Log and Session History: shared historical review but different records.
- P&L, Journal, and Trade Memory: facts versus notes/learning boundary.
- Algo Vault, Active Bots, and Algo Forge: catalog/deploy/author workflow.

Recommendation is consolidation by ownership and links, not immediate deletion.

## 16. Feature Value Test

| Feature | If removed tomorrow | Result |
|---|---|---|
| War Room | Lose main context/signal/trap cockpit | CRITICAL LOSS |
| Option Chain | Lose direct strike/OI/premium analysis | CRITICAL LOSS |
| Signal Log | Lose authoritative signal/outcome review | CRITICAL LOSS |
| Open Trades/P&L | Lose position/money monitoring | CRITICAL LOSS |
| Execution guard | Unsafe execution boundary | CRITICAL LOSS |
| Sniper | Lose one derived level view; other context remains | MEANINGFUL/MINOR LOSS |
| Reversals | Lose a dormant secondary family | MINOR LOSS currently |
| Session History | Lose historical learning convenience | MEANINGFUL LOSS |
| AI Analyst | Lose explanation convenience; facts remain | MINOR LOSS |
| Algo surfaces | Manual option buyer loses little | NO MEANINGFUL LOSS for core user |
| Course/help | Education/support loss only | MINOR LOSS |

## 17. Remove Candidates

No immediate removal candidate is proven safe.

Possible hide-by-default/grouping candidates:

- Algo Trading Course and Strategy Guide: educational, not decision-critical.
- AI Analyst: secondary and provider-dependent.
- Algo Vault, Active Bots, Algo Forge, Fund Manager: advanced automation lifecycle.
- Strategy Lab and Backtest Terminal: merge candidate, but inspect dependencies first.
- Reversals and Sniper: keep reachable until product ownership decision; do not present them as live authoritative setup sources.

CopyTrade and Leaderboard have strong dormant/dead evidence in navigation comments, but dependency and user-impact review is still required before deprecation.

## 18. Recommended Sidebar

Primary: War Room, Option Chain, Trade Terminal, Signal Log, Open Trades, P&L.

Secondary: Sniper, Reversals, Risk, Smart Alerts, News, Events, Session History, Journal.

Advanced: AutoTrade, AI Analyst, Algo Vault, Active Bots, Algo Forge, Fund Manager.

Research: Strategy Lab, Backtest Terminal.

Admin/account: Broker Setup, Subscription, Profile, Support, Help, admin.

Navigation was not changed.

## 19. Performance Priority

P1 proven or strongly evidenced:

- Live measurement unavailable because server was down and Upstox auth false.
- Repeated failed Angel option-Greeks requests appear in existing Celery logs.
- 2-second global polling is statically present.
- Multiple realtime/cache implementations exist.

P1 likely:

- Tick-to-SQL write amplification.
- Blocking ORM at async boundaries.
- Queue/reconnect storms.
- High-frequency orderflow persistence.

P2:

- Large history/option-chain DOM and repeated calculations.
- Full reload after sync/backfill.
- Duplicate signal and AI computations.

Unknown: exact latency, query counts, Redis operations, render frequency, task durations, and capacity.

## 20. Architecture Priority

1. Canonical market data and freshness.
2. Canonical option-chain quote and provenance.
3. Canonical expiry/DTE and holiday calendar.
4. Canonical signal ownership.
5. Canonical buyer setup contract.
6. Realtime pipeline and cache ownership.
7. Execution boundary and authoritative fills.
8. Historical market memory.
9. Trap evidence and non-causal language.
10. AI/RAG evidence, cost, and privacy.
11. Trade-memory fact/comment separation.

The first five are unresolved enough to block safe product consolidation.

## 21. Safety-Critical Areas

Do not touch during product cleanup without separate approval:

- execution guard and authentication/readiness gates
- broker BUY atomicity and idempotency
- accepted versus filled state
- fill verification and reconciliation
- T1 broker exit and passive-SL remaining-quantity safety
- authoritative P&L
- live/paper separation
- position monitor and EOD close
- AI execution boundary
- account deletion and tenant isolation
- OAuth state/IDOR and token redaction

Sniper and Reversal themselves showed no broker/order hooks in the prior full sweep, which is a positive boundary finding.

## 22. Test Results

Checks run safely:

- .venv/bin/python manage.py check: PASS, no issues.
- .venv/bin/python manage.py makemigrations --check --dry-run: PASS, No changes detected.
- git diff --check: PASS.
- frontend TypeScript build command: PASS, no output/error.
- Full pytest: previous same-workspace baseline immediately before this investigation was 1446 passed, 159 warnings. No tests were changed or rerun in this investigation pass.

Warnings in the baseline include Django/library deprecations, holiday warnings, naive datetime warnings, deprecated signal-engine imports, and a deprecated Channels close path.

Known baseline gaps: Sniper and option_reversal have no meaningful app-local tests according to the prior audit; broader tests exist in the working tree but do not prove live provider behavior.

## 23. Confirmed Facts

- Current working tree was already heavily modified and untracked.
- Current DB counts: MarketRecord 55,541; HistoricalOptionSnapshot 131,403; MarketSnapshot 0; TradeSignal 77; AutoTrade 12; OptionReversal 0; OptionTrade 0; ReliabilityHistory 0; SniperLevel 113.
- 22 SENSEX SniperLevel rows have sniper 30.0.
- Weekend SniperLevel rows exist, including 2026-09-12.
- UPSTOX_AUTH=False.
- HTTP port 8002 refused audit-time probes.
- Existing logs show repeated failed Angel One option-Greeks requests.
- No code or product behavior was modified.

## 24. Unknowns

- Genuine live tick receipt and end-to-end latency.
- Current active Daphne, FastAPI, worker, Beat, Redis, and frontend runtime state.
- Exact scheduler execution history and task durations.
- Exact query counts and database write hot paths.
- Complete tenant isolation across new MBIE/RAG/memory/AI/WebSocket endpoints.
- Canonical ownership of PCR, DTE, expiry, option quote, signal, and P&L.
- Whether all AI components are wired to primary product paths.
- Full mobile behavior at all requested viewports.

## 25. BLOCKED_NEEDS_DECISION Items

1. Which signal engine owns the final directional decision when engines disagree?
2. Which object owns the complete buyer setup?
3. Should Sniper merge into Option Chain or remain a supporting page?
4. Should Reversals be reactivated, hidden, or deprecated?
5. Which expiry/calendar implementation is approved as canonical?
6. Is historical/theoretical option data allowed in buyer-facing live-looking surfaces, and how must it be labeled?
7. What is the supported fallback policy when Upstox and Angel data are unavailable?

## 26. Recommended Implementation Order

This is a recommendation only; nothing was implemented:

1. Decide canonical market/option/expiry/signal/setup ownership.
2. Establish live/fallback/stale/theoretical provenance and freshness contracts.
3. Measure and reconcile realtime, cache, DB, and Celery runtime behavior.
4. Repair or explicitly quarantine Sniper/Reversal pipelines based on product decision.
5. Consolidate buyer-facing pages and cross-links.
6. Revalidate execution safety and tenant isolation after any consolidation.
7. Only then consider deprecation or removal.

## 27. Files Inspected

Previous reports: TRADEASSIST_PRO_COMPLETE_PRODUCT_AUDIT_2026-09-14.md, SNIPER_REVERSAL_READONLY_AUDIT_2026-09-14.md, and relevant phase/audit reports.

Current code: marketdata/views.py, marketdata/models.py, marketdata/tasks.py, marketdata/master_signal_engine.py, marketdata/secondary_signal_tasks.py, marketdata/signal_guard.py, marketdata/execution_engine.py, marketdata/templates/marketdata/base_trading.html, sniper/views.py, sniper/tasks.py, sniper/urls.py, option_reversal/views.py, option_reversal/task.py, option_reversal/models.py, option_reversal/calculators.py, option_reversal/trade_planner.py, option_reversal/reliability_engine.py, option_reversal/live_reliability_engine.py, option_reversal/signals_listing.py, option_reversal/urls.py, optionchain services/upstream/cache, traps, autotrade, copytrade, mbie, knowledge, fastapi_app, frontend/src, accounts, trading_assistant/settings.py, trading_assistant/urls.py, requirements.txt, migrations, tests, and logs.

## 28. Files Changed

Created only:

TRADEASSIST_PRO_PHASE2_DEEP_INVESTIGATION_2026-09-14.md

Production code: untouched.
Templates: untouched.
Tests: untouched.
Models/migrations/settings/APIs/Redis/Celery/frontend: untouched.
Database data: untouched.

## 29. Git Status

The working tree was dirty before this investigation and remains dirty. No git add, commit, reset, restore, checkout, clean, revert, or stash command was used.

Pre-existing tracked modifications include accounts, autotrade, copytrade, FastAPI, frontend, marketdata, option_reversal, optionchain, requirements, start_trading.sh, strategy, tests, settings, and traps files.

Pre-existing untracked items include AGENTS.md, phase/audit reports, knowledge, mbie, helper/service modules, and numerous tests including tests/test_execution_guard.py.backup.

Current status was captured with rtk proxy git status --short. The new report appears as an untracked file; no files were staged.

## 30. Final Verdict

# NEEDS_MORE_INVESTIGATION

The investigation is not sufficient to safely restructure the product because live data is unavailable, runtime scheduling/latency is not proven, canonical setup ownership is unresolved, and Sniper/Reversal contain concrete stale/synthetic/dormant behavior.

STOP. No recommendations were implemented. No next phase was started.
