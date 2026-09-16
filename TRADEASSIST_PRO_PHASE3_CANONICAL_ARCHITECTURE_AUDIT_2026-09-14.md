# TradeAssist Pro Phase 3 Canonical Architecture Audit

Date: 2026-09-14  
Repository: `/home/venkat/trade/trading_assistant`  
Mode: READ-ONLY reconciliation; no implementation started.

## 1. Executive Summary

TradeAssist Pro is an Indian index-options platform centered on an intended buyer workflow of War Room -> Option Chain -> guarded execution -> monitoring/P&L -> review. The repository contains substantial working code, but it does not currently provide enough consistent evidence to establish one canonical expiry implementation, one canonical directional signal authority, or one complete buyer-setup object.

The strongest existing ownership candidate for live option facts is `optionchain.data_cache`, fed by the option-chain/live-tick paths and consumed by MBIE, execution checks, views, and React/FastAPI surfaces. This is a recommended architectural owner, not an established universal contract: Upstox, Angel One, NSE, yfinance, Redis, Django cache, `marketdata.OptionChain`, and `HistoricalOptionSnapshot` all remain present in the repository.

The canonical expiry decision is blocked. `marketdata.expiry_calendar` and `optionchain.services` agree on NIFTY Tuesday, SENSEX Thursday, and BANKNIFTY monthly last Tuesday, while `marketdata.market_utils`, `accounts.backtest`, and legacy/reversal code contain contradictory rules or separate-domain rules. The repository comments document the conflict but do not prove that every consumer delegates to one implementation.

The canonical signal decision is blocked. `TradeSignal` is the durable shared record, but master, secondary, Smart Money/trap, volume-profile, scalp, night-plan, Sniper, Reversal, and legacy producers coexist. War Room assembles and stores some of these values, but no demonstrated precedence contract answers which signal wins when producers disagree.

Final verdict: **BLOCKED_NEEDS_DECISION**.

## 2. Product Identity

**Established:** A Django-centered Indian F&O index-options platform for option-buyer market context, directional signals, option-chain inspection, paper/live guarded execution, monitoring, P&L, research, and advanced automation.

**Established core surfaces:** War Room, Option Chain, Trade Terminal, Signal Log, Open Trades, P&L, and guarded execution.

**Recommended product identity:** an evidence-labelled option-buyer decision cockpit with advanced automation and research kept secondary. This is a recommendation, not a current product contract.

## 3. Core Buyer Workflow

The minimum workflow requested by this audit is:

`MARKET -> REGIME -> DIRECTION -> CALL/PUT -> EXPIRY -> STRIKE -> OPTION QUOTE -> LIQUIDITY -> ENTRY -> SL -> T1 -> T2 -> R:R -> TRAP/CONFIRMATION -> INVALIDATION -> BUY/WAIT/AVOID -> EXECUTION -> MONITOR -> EXIT -> P&L -> REVIEW`

| Stage | Current source/owner | Alternate or conflict | Status |
|---|---|---|---|
| Market/spot | `optionchain.data_cache`, Upstox/Angel/NSE/yfinance fallbacks | `MarketRecord`, cache layers | PARTIAL |
| Regime/direction | accounts and marketdata signal engines, War Room | traps, Smart Money, Sniper, Reversal | BLOCKED |
| CE/PE | `TradeSignal`, War Room context | independent engine outputs | BLOCKED |
| Expiry/DTE | `marketdata.expiry_calendar` candidate | reversal, backtest, market-utils copies | BLOCKED |
| Strike | War Room/master signal, Sniper, option chain | multiple calculators | PARTIAL |
| Option quote | live/cache chain when available | synthetic BS, yfinance, historical rows | PARTIAL |
| Liquidity | option-chain OI/volume/bid-ask paths | often missing in derived setup | PARTIAL |
| Entry/SL/T1/T2/R:R | `TradeSignal`, War Room calculations, AutoTrade | Sniper/Reversal/scalp calculators | PARTIAL |
| Trap/confirmation | `traps`, MBIE trap evidence, cockpit conditions | signal reason text | PARTIAL |
| Invalidation | signal guards and execution checks | engine-specific conditions | PARTIAL |
| BUY/WAIT/AVOID | War Room and signal engines | UI labels can differ by surface | BLOCKED |
| Execution/monitor/exit | `autotrade` guard, order, fill, reconciliation, trailing paths | CopyTrade/futures paths | PARTIAL, safety-critical |
| P&L/review | AutoTrade/reconciliation, Signal outcome, journal/MBIE memory | derived displays | PARTIAL |

Missing from the current established contract is a single, source-labelled setup containing all fields and an explicit precedence/no-trade rule.

## 4. Market Data Ownership

### Observed architecture

- Upstox primary integration: `optionchain/upstox.py`.
- Angel One/SmartAPI path: `optionchain/angelone.py`.
- NSE and yfinance fallback paths: `optionchain/services.py` and marketdata/backtest/history code.
- In-process plus Redis-backed option cache: `optionchain/data_cache.py`.
- Redis tick/pub-sub and FastAPI stream: `optionchain/live_ticks.py`, `fastapi_app/routers/stream.py`.
- Django-rendered pages: `marketdata/views.py`, `optionchain/views.py`.
- React stream/store: `frontend/src/api/realtime.ts`, `frontend/src/store`, and trading pages.
- Historical persistence: `marketdata.MarketRecord`, `MarketSnapshot`, `HistoricalOptionSnapshot`, and MBIE `HistoricalMarketState`.

### Candidate ownership

`optionchain.data_cache` is the best current candidate for fresh option/spot facts because `optionchain/services.py` first reads the cache, `autotrade/services/execution_guard.py` validates it, MBIE state reads it, and live stream code publishes related data. However, cache source and freshness can be synthetic, stale, or missing; therefore it cannot be called the established authoritative market-data contract without an explicit policy decision.

## 5. Option Data Ownership

| Value | Current implementations | Reconciliation |
|---|---|---|
| Spot/LTP | Upstox, Angel, NSE allIndices, yfinance, `data_cache`, `liveprice:*` | No single proven owner |
| Bid/ask/spread | broker/option-chain paths; not guaranteed in every derived setup | Partial |
| Volume/OI/OI change | option-chain adapters, cache, historical snapshots, trap/orderflow | Multiple owners |
| IV/Greeks | Upstox/Angel/NSE-derived/theoretical Black-Scholes | Live versus theoretical is mixed |
| PCR/max pain | chain calculations, cached summaries, historical snapshots | Multiple calculations |
| Strike universe | chain service, Sniper, signal calculators, reversal utilities | Duplicated |
| Freshness/source | cache payloads and MBIE provenance metadata in some paths | Not uniform in UI |

`marketdata.OptionChain` is a persisted model with CE/PE LTP, OI, IV, expiry, strike, and timestamp, but current runtime evidence does not establish it as the live source. `HistoricalOptionSnapshot` is historical and must not be used as current quote authority.

## 6. Expiry/DTE Ownership

| File/function | Current rule | Consumers | Conflict |
|---|---|---|---|
| `marketdata/expiry_calendar.py:next_expiry` | NIFTY weekly Tuesday; SENSEX weekly Thursday; BANKNIFTY monthly last Tuesday; previous-trading-day holiday adjustment | Canonical candidate and delegated live paths | Candidate, not globally proven |
| `optionchain/services.py:_next_expiry` | Same current rules and holiday set; local implementation | option-chain and many signal/outcome paths | Duplicated implementation |
| `option_reversal/option_utils.py` | Claims canonical calendar through `get_next_n_expiries` | reversal calculations | Helper stack still requires reconciliation |
| `option_reversal/expiry_helper.py` | Legacy comments/defaults retain pre-2024 assumptions in parts | reversal | Conflicting/uncertain |
| `marketdata/market_utils.py:get_next_weekly_expiry` | NIFTY Tuesday, SENSEX Thursday, separate holiday list/roll behavior; comments mention BANKNIFTY monthly last Thursday | banner/traps | Separate and partly stale |
| `accounts/backtest.py:_next_expiry_from` | Docstring says NIFTY Thursday and SENSEX Tuesday | backtest | Direct contradiction |
| `marketdata/backtest_engine.py` | Offline historical calendar and DTE floor semantics | backtest | Separate historical semantics |
| `autotrade/futures_config.py` | Futures expiry domain, not option domain | futures execution | Should remain separate |
| `base_trading.html` client JS | Prior audit found NIFTY Tuesday/SENSEX Thursday client calculation | sidebar display | Client/server duplication |

**Canonical expiry: BLOCKED_NEEDS_DECISION.** The repository has a strong candidate in `marketdata.expiry_calendar`, but source inspection demonstrates contradictory consumers and separate historical/futures domains. No expiry change was made.

## 7. Signal Ownership

| Producer | Purpose/inputs | Output/persistence/consumers | Classification |
|---|---|---|---|
| `accounts/signal_engine.py` | Multi-component directional engine using market, PCR/VIX, patterns, Sniper/Reversal context and guards | Creates/updates `TradeSignal`; accounts tasks, War Room, Signal Log, AutoTrade | PRIMARY CANDIDATE, not formally established |
| `marketdata/master_signal_engine.py` | Master directional scoring/decision | Shared signal/context paths | PRIMARY CANDIDATE, duplicate path |
| `marketdata/secondary_signal_tasks.py` | Secondary/quality-gated signal persistence | `TradeSignal` with strategy source | SECONDARY |
| `traps/signal_composer.py` and traps engines | Smart-money/orderflow/trap confirmation | trap data and signal composition | SUPPORTING/SECONDARY |
| volume profile/PdVP | POC/volume-profile setup | War Room cache and `TradeSignal` rows | SUPPORTING |
| scalp engine | short-duration setup | cached result and SCALP `TradeSignal` | SECONDARY |
| night plan | next-session plan | `NightPlanLog`, UI | RESEARCH/SECONDARY |
| Sniper | levels and derived trade rows | `SniperLevel`/`SniperTrade`, dashboard and some views | SUPPORTING, data-quality risk |
| Reversal | reversal detection | `OptionReversal` task/view path; current DB empty | ADVANCED/DORMANT |
| legacy/other engines | historical or specialized signal paths | route-specific outputs | LEGACY/UNKNOWN |

There is no established repository-wide precedence for BUY CE versus BUY PE versus WAIT. `TradeSignal` is the common durable record, but different writers and `strategy_source` values coexist. **Canonical signal: BLOCKED_NEEDS_DECISION.**

## 8. Buyer Setup Investigation

No current object contains the complete requested setup as one authoritative record.

- `accounts.TradeSignal` contains index, direction, spot, ATM, strike, entry range, SL, T1/T2, PCR, VIX, outcome, and strategy metadata, but not complete quote/liquidity/provenance/freshness/Greeks/invalidation fields.
- MBIE `MarketState` and its serializer provide structured market/evidence domains and provenance, but do not represent the complete executable buyer setup.
- `SniperLevel`/`SniperTrade` contain levels and trade fields but are separate from full chain facts and have synthetic/history concerns.
- `OptionReversal` is separate and currently has no populated rows in the audited database.
- `OptionChain` stores a partial persisted chain shape, not the complete setup decision.
- `AutoTrade` owns execution facts and states, not signal authority.
- War Room context assembles partial dictionaries from multiple engines and caches.

Result: **ONE CANONICAL OBJECT = BLOCKED_NEEDS_DECISION.** Do not create one during this audit.

## 9. War Room

**Established current role:** a presentation-oriented decision cockpit and aggregator with some server-side calculations. It reads market/cache data, master/secondary/scalp/volume-profile/trap/historical/reversal context, computes or enriches display fields, and persists selected `TradeSignal` records. It is not proven to be the sole signal authority or sole option-instrument authority.

Recommended future role: aggregate authoritative facts and evidence into one labelled buyer decision view; keep calculation ownership in domain services. This remains a recommendation.

## 10. Option Chain

**Established current role:** option-instrument inspection layer for expiry, strikes, CE/PE, premiums, OI, IV, Greeks, PCR, max pain, and related liquidity where upstream data supplies it. It is the strongest candidate to own option facts, but live Upstox authentication was false in the prior runtime audit and fallback/synthetic paths exist.

**Recommended future role:** authoritative option-instrument layer with every value labelled REAL_LIVE/FRESH_CACHE/STALE_CACHE/HISTORICAL/THEORETICAL/ESTIMATED/SYNTHETIC/PLACEHOLDER/UNKNOWN. No implementation was performed.

## 11. Sniper

Current evidence: `sniper/views.py` calls option-chain services, maps partial chain fields, and can fall back to Black-Scholes/estimated premiums. Prior database audit found 22 SENSEX rows with sniper value exactly 30.0 and weekend-dated rows, and prior UI evidence showed inconsistent premium/action presentation.

Decision: **KEEP SUPPORTING**, confidence **medium**. Sniper has distinct level/entry-support value, but should not be a standalone live-premium or signal authority until provenance, persistence, and duplicate strike/premium/action ownership are resolved. Do not remove or fix it in Phase 3.

## 12. Reversals

Current database evidence: `OptionReversal`, `OptionTrade`, and `ReliabilityHistory` were all empty in the prior audit. Detection and update paths exist, but scheduling, persistence, backtest, reliability, and template contracts are not established end to end. Prior inspection found enrichment/save and buyer-terminal key mismatches.

Decision: **KEEP ADVANCED / DORMANT**, confidence **high**. Do not present as active production intelligence. Removal is not justified without the dependency and owner process in Section 19.

## 13. Research

| Surface | Primary purpose | Buyer/advanced value | Decision |
|---|---|---|---|
| Session History | historical market sessions and context | moderate buyer learning | KEEP SUPPORTING |
| Strategy Lab | strategy exploration/backtest UI | advanced | MERGE CONCEPTUALLY with Backtest Terminal |
| Backtest Terminal | replay/evaluate historical conditions | advanced | MERGE CONCEPTUALLY with Strategy Lab |
| Signal Log | stored signal facts/outcomes | high buyer value | KEEP CORE |
| Trade Journal | private notes/tags | moderate buyer value | KEEP SUPPORTING |
| Trade Memory | post-trade learning/evidence | advanced/supporting | KEEP SUPPORTING, fact separation required |
| Events/News | context and risk events | supporting | KEEP SUPPORTING |
| AI Analyst | explanation/query surface | advanced, uncertain data quality | HIDE BY DEFAULT |

Conceptual merge does not authorize navigation or code changes.

## 14. Automation

| Surface | Current role | Classification |
|---|---|---|
| AutoTrade | guarded paper/live execution configuration and runtime | KEEP ADVANCED |
| Algo Vault | strategy catalog | KEEP ADVANCED |
| Active Bots | deployed/running strategy view | KEEP ADVANCED |
| Algo Forge | strategy authoring | KEEP ADVANCED |
| Fund Manager | capital/allocation administration | ADMIN |
| CopyTrade | execution/copy paths with separate safety concerns | ADVANCED, runtime requires verification |

The execution layer remains separate from signal/UI ownership. No execution behavior was changed.

## 15. AI/MBIE

**Established role:** evidence-based advisory and explanation. MBIE state reads existing cache/DB-derived state, temporal/historical/trap/knowledge evidence and AI gateway paths. Phase 6/7/8 code and reports do not establish AI as a market-fact authority.

AI must not authoritatively create or overwrite LTP, fills, P&L, quantity, SL, target, risk, order status, broker status, or execution decisions. It must not bypass authentication, readiness, idempotency, fill verification, reconciliation, or tenant isolation. No real AI provider call was made for this audit.

## 16. Provenance Contract

Proposed classification only:

| Value | Intended classification candidates from current code | Current UI clarity |
|---|---|---|
| Spot/LTP | REAL_LIVE or FRESH_CACHE; fallback may be ESTIMATED/SYNTHETIC/UNKNOWN | inconsistent |
| Premium | REAL_LIVE/FRESH_CACHE or THEORETICAL/ESTIMATED/SYNTHETIC | inconsistent |
| Bid/ask/spread | REAL_LIVE/FRESH_CACHE or UNKNOWN | often absent |
| OI/volume/OI change | REAL_LIVE/FRESH_CACHE/HISTORICAL | mixed |
| IV/Greeks | REAL_LIVE or THEORETICAL/ESTIMATED | mixed |
| PCR/max pain | FRESH_CACHE/HISTORICAL/ESTIMATED | mixed |
| Expiry/DTE | ESTABLISHED only after calendar decision; otherwise UNKNOWN | conflicting consumers |
| Strike | FRESH_CACHE/ESTIMATED depending on source | mixed |
| Entry/SL/T1/T2 | THEORETICAL/PLANNED until execution facts exist | planned/live distinction varies |
| Confidence | MODEL_DERIVED/UNKNOWN; not a probability without calibration | can look definitive |
| P&L/fill | broker-confirmed authoritative facts or UNKNOWN | execution surface owns this |
| Trap | DETECTED evidence, never causal fact by itself | causal wording risk |
| AI | ADVISORY | should be explicitly labelled |

The current UI does not uniformly expose source, observation time, freshness, and fallback status for every value.

## 17. Performance Architecture

Priority for future measurement, not optimization in this task:

1. Broker tick ingestion: **PROVEN to exist; live correctness unproven**.
2. Redis cache and Pub/Sub: **STATICALLY_INFERRED**.
3. FastAPI WebSocket: **STATICALLY_INFERRED**, queue/backpressure unmeasured.
4. React rendering/store updates: **STATICALLY_INFERRED**, render cost unmeasured.
5. Django polling/server-rendered pages: **STATICALLY_INFERRED**.
6. Option-chain processing: **STATICALLY_INFERRED**, fallback/network cost observed in code.
7. Trap/orderflow processing: **STATICALLY_INFERRED**, high-frequency task path exists.
8. Database writes: **UNKNOWN whether every realtime tick is synchronously persisted**; `MarketSnapshot` was empty in prior runtime evidence.
9. Celery: **PROVEN to exist; current schedule/runtime health not fully proven**.
10. Historical calculations: **STATICALLY_INFERRED** as ORM/Python-heavy in large views.
11. AI/RAG: **STATICALLY_INFERRED**, should remain off tick hot paths; no live latency measurement.

No latency numbers are invented.

## 18. Feature Value Matrix

Scores use 0 none, 1 low, 2 moderate, 3 high, 4 very high, 5 critical. They are evidence-based architectural assessments, not user analytics.

| Feature | Buyer value | Data quality | Reliability | Unique value | Perf cost | Maintenance cost | Overlap |
|---|---:|---:|---:|---:|---:|---:|---:|
| War Room | 5 | 2 | 3 | 3 | 4 | 4 | 4 |
| Option Chain | 5 | 2 | 3 | 4 | 4 | 4 | 3 |
| Signal Log | 5 | 4 | 4 | 3 | 2 | 3 | 2 |
| Open Trades/P&L | 5 | 3 | 3 | 4 | 2 | 4 | 3 |
| Traps/SMC | 3 | 2 | 2 | 4 | 4 | 4 | 3 |
| Sniper | 3 | 1 | 2 | 3 | 2 | 3 | 3 |
| Reversals | 2 | 1 | 1 | 3 | 2 | 3 | 3 |
| History | 3 | 3 | 3 | 2 | 3 | 3 | 2 |
| Strategy Lab/Backtest | 2 | 2 | 2 | 2 | 4 | 4 | 4 |
| AutoTrade | 4 | 3 | 3 | 4 | 4 | 5 | 2 |
| AI Analyst/MBIE | 2 | 2 | 2 | 2 | 3 | 4 | 4 |

## 19. Feature Removal Rules

No feature may be removed merely because it is old, advanced, hidden, empty, or duplicated. Before removal require dependency search, URL consumer search, model consumer search, task consumer search, frontend consumer search, user-value assessment, migration/deprecation assessment, and explicit owner approval. This audit performed inspection only and authorizes no removal.

## 20. Proposed Information Architecture

Conceptual only:

- CORE: War Room, Option Chain, Trade Terminal, Signal Log, Open Trades, P&L.
- INTELLIGENCE: Traps/SMC, Safety/Risk, Events, News, Alerts.
- RESEARCH: Session History, Strategy Lab + Backtest Terminal as one conceptual area.
- ADVANCED: AutoTrade, AI Analyst, Sniper, Reversals, Algo Vault, Active Bots, Algo Forge.
- ACCOUNT: Broker, Subscription, Profile, Support.
- ADMIN: Users, Revenue, P&L administration, Django Admin.

No navigation was modified.

## 21. Safety Invariants

Freeze these during all future consolidation:

- execution guard, authentication, readiness gates, and idempotency;
- broker BUY atomicity and accepted-versus-filled distinction;
- fill confirmation, T1 broker exit, passive-SL quantity safety, and reconciliation;
- authoritative P&L, live/paper separation, and EOD safety;
- OAuth security, tenant isolation, account deletion behavior;
- AI execution boundary and no broker access from advisory intelligence.

## 22. Decision Table

| Feature | Current status | Buyer value | Unique value | Overlap | Data quality | Perf cost | Recommendation | Confidence | Decision required? |
|---|---|---:|---:|---:|---:|---:|---|---|---|
| War Room | active aggregator | 5 | 3 | 4 | 2 | 4 | KEEP CORE | high | Yes |
| Option Chain | active instrument view | 5 | 4 | 3 | 2 | 4 | KEEP CORE; candidate authority | high | Yes |
| Signal Log | durable signal/outcome view | 5 | 3 | 2 | 4 | 2 | KEEP CORE | high | No |
| Traps/SMC | supporting evidence | 3 | 4 | 3 | 2 | 4 | KEEP SUPPORTING | medium | Yes |
| Sniper | populated but mixed-quality | 3 | 3 | 3 | 1 | 2 | KEEP SUPPORTING | medium | Yes |
| Reversals | empty/dormant pipeline | 2 | 3 | 3 | 1 | 2 | KEEP ADVANCED/DORMANT | high | Yes |
| Strategy Lab + Backtest | overlapping research | 2 | 2 | 4 | 2 | 4 | MERGE CONCEPTUALLY | high | No code decision yet |
| AI Analyst/MBIE | advisory/experimental | 2 | 2 | 4 | 2 | 3 | HIDE BY DEFAULT | medium | Yes |
| AutoTrade | safety-critical advanced | 4 | 4 | 2 | 3 | 4 | KEEP ADVANCED | high | Yes |

## 23. Confirmed Facts

- The repository is Django/Daphne/Channels centered with FastAPI/React surfaces.
- `optionchain.services` has live/NSE/yfinance/default fallback logic.
- `optionchain.data_cache` has in-process and Redis-backed reads.
- `marketdata.expiry_calendar` exists and is intended as a canonical candidate.
- Multiple expiry and signal implementations remain in the repository.
- `TradeSignal`, `OptionChain`, `SniperLevel`, `SniperTrade`, `OptionReversal`, `AutoTrade`, and MBIE models/modules exist.
- Prior runtime audit found `UPSTOX_AUTH=False`, `MarketSnapshot` count 0, and `OptionReversal`/`OptionTrade`/`ReliabilityHistory` counts 0.
- Prior runtime audit found synthetic/fallback Sniper evidence and weekend/SENSEX anomalous rows.
- No code, navigation, execution logic, expiry logic, or signals were modified for this Phase 3 audit.

## 24. Unknowns

- A complete live broker tick and option quote cannot be proven while Upstox authentication is unavailable.
- Current Celery/Beat execution coverage and schedule health are not established by static code alone.
- Every-tick database write behavior is not established.
- Complete tenant isolation across every cache/WebSocket/AI path requires runtime service/API tests.
- No calibrated precedence contract establishes which directional engine wins.
- No single complete buyer setup object is established.

## 25. BLOCKED_NEEDS_DECISION

1. Approve one option-data authority and provenance policy, with `optionchain.data_cache` as the leading candidate.
2. Approve `marketdata.expiry_calendar` or another explicit owner for options, while keeping futures and offline-backtest calendars separate where justified.
3. Approve signal precedence: master versus secondary versus Smart Money/traps versus scalp/volume profile versus Sniper/Reversal, including the definitive NO TRADE rule.
4. Approve whether War Room is only an aggregator or also the setup authority.
5. Approve the canonical buyer-setup contract and which fields remain planned versus broker-authoritative.

## 26. Final Decision Block

PRODUCT_IDENTITY: ESTABLISHED  
CORE_WORKFLOW: RECOMMENDED  
CANONICAL_MARKET_DATA: BLOCKED_NEEDS_DECISION  
CANONICAL_OPTION_DATA: BLOCKED_NEEDS_DECISION  
CANONICAL_EXPIRY: BLOCKED_NEEDS_DECISION  
CANONICAL_SIGNAL: BLOCKED_NEEDS_DECISION  
CANONICAL_BUYER_SETUP: BLOCKED_NEEDS_DECISION  
WAR_ROOM_ROLE: ESTABLISHED  
OPTION_CHAIN_ROLE: RECOMMENDED  
SNIPER_DECISION: RECOMMENDED  
REVERSAL_DECISION: RECOMMENDED  
RESEARCH_DECISION: RECOMMENDED  
AI_ROLE: ESTABLISHED  
PERFORMANCE_PRIORITY: RECOMMENDED  
FEATURES_TO_HIDE: RECOMMENDED  
FEATURES_TO_MERGE: RECOMMENDED  
FEATURES_TO_DEPRECATE: BLOCKED_NEEDS_DECISION  
BLOCKED_NEEDS_DECISION: ESTABLISHED

## 27. Files Inspected

Key files inspected include:

- `optionchain/services.py`, `optionchain/upstox.py`, `optionchain/angelone.py`, `optionchain/data_cache.py`, `optionchain/views.py`;
- `optionchain/live_ticks.py`, `fastapi_app/routers/stream.py`, `frontend/src/api/realtime.ts`, `frontend/src/store`, trading pages;
- `marketdata/expiry_calendar.py`, `marketdata/market_utils.py`, `marketdata/models.py`, `marketdata/views.py`, `marketdata/master_signal_engine.py`, `marketdata/secondary_signal_tasks.py`;
- `accounts/models.py`, `accounts/signal_engine.py`, `accounts/backtest.py`, `accounts/tasks.py`;
- `traps/detector.py`, `traps/smart_money.py`, `traps/signal_composer.py`, `traps/tasks.py`;
- `sniper/views.py`, `option_reversal/option_utils.py`, `option_reversal/expiry_helper.py`, `option_reversal/views.py`;
- `autotrade/models.py`, `autotrade/tasks.py`, `autotrade/services/execution_guard.py`, broker/order/fill/reconciliation services;
- `mbie/state.py`, `mbie/schemas.py`, `mbie/langgraph_orchestration/graph.py`, MBIE temporal/history/trap/AI modules, `knowledge/`;
- `marketdata/templates/marketdata/base_trading.html`, War Room/history/option-chain templates, `frontend/src`;
- existing product, Phase 2, Sniper/Reversal, MBIE, War Room, safety, execution, and remediation reports listed in the repository root.

## 28. Files Changed

Only this report was created:

`TRADEASSIST_PRO_PHASE3_CANONICAL_ARCHITECTURE_AUDIT_2026-09-14.md`

No production code, test, template, frontend, backend, model, migration, settings, Redis, Celery, signal, execution, AI, or navigation file was modified for this audit. No files were staged or committed.

## 29. Git Status

The worktree was already heavily modified before this audit, including tracked changes across accounts, autotrade, FastAPI, frontend, marketdata, optionchain, option_reversal, settings, traps, startup, and tests, plus many untracked reports, MBIE/knowledge modules, and tests. Those changes were preserved. The full status was inspected before report creation; no cleanup or rollback was performed.

The only audit-created path is the report named above. Verify the final status with `git status --short`; no staging or commit was performed.

## 30. Final Verdict

**BLOCKED_NEEDS_DECISION**

The product direction is understandable and the core surfaces exist, but canonical ownership decisions required before consolidation are not established by the current repository. In particular, expiry/DTE and signal precedence have direct code conflicts, and no complete buyer setup authority is proven. Stop here pending explicit product/architecture decisions. No next phase was started.
