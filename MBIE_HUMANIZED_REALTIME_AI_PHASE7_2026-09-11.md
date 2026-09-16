# MBIE_HUMANIZED_REALTIME_AI_PHASE7_2026-09-11.md
# Humanized Realtime AI — Phase 7

## 1. Purpose

Phase 7 turns the Phase 6 LangGraph orchestration into a **realtime, ever-present, yet
cost-bounded** humanized insight layer that runs inside the live trading day without
touching the fast market-data plane or the execution plane.

The core problem solved: an AI-generated market insight is expensive and must never run
once per tick. Phase 7 runs it **only when something material changed** in the canonical
`MarketState` (orderflow block trades / absorptions, market structure flips, data-quality
freshness degradation). Every other movement — price, LTP, PCR, max pain — is
informational and is rendered from deterministic, groundings-laden templates with **zero
AI calls**.

Three planes remain strictly separated:

| Plane | Owner | Live traffic | AI? |
|---|---|---|---|
| FAST MARKET-DATA | `optionchain/`, `fastapi_app` price/chain endpoints | per-tick WebSockets / Redis | NO (never entered) |
| INTELLIGENCE | `mbie/realtime_ai/` (this phase) | best-effort, triggered | YES (AI-only path below) |
| EXECUTION | `autotrade/`, broker order services | orders | NO (never entered) |

There is **no second WebSocket, no second AI gateway, no duplicate MarketState, no new
signal engine, and no strategy/SL/target/quantity changes**. Existing material-change
thresholds in `mbie/temporal/` are reused verbatim.

## 2. Files Delivered

### Backend — `mbie/realtime_ai/`
| File | Responsibility |
|---|---|
| `contracts.py` | `InsightItem` (frozen, kind-validated, text≤260), `InsightMetadata`, `HumanizedInsight` dataclass with `to_dict`/`from_dict`/`to_json` and section bounding (`SECTION_MAX_ITEMS=8`). |
| `trigger.py` | `evaluate_transition` (state deltas + temporal events + material-change assessment), `trigger_signature` (sha256 over sorted material deltas), `should_trigger` (dedup cooldown 300s), `trigger_metadata`, `is_no_high_quality_state` (freshness == MISSING), `is_synthetic_only`. |
| `storage.py` | Django-cache backed insight / last-trigger / distributed lock. Keys namespace `optchain:{idx}:insight`, `optchain:{idx}:insight:lock`, `optchain:{idx}:insight:lasttrigger`. `acquire_lock` uses `cache.add` (SET-if-not-exists) with owner-token; release is owner-only. |
| `monitor.py` | `run_insight_cycle(index, now=None)` orchestration (never raises), `realtime_ai_sweep(now=None)` for all supported indices, deterministic content builders (`_live_facts`, `_risk_facts`, `_limitation_facts`, `_evidence_provenance`). |
| `__init__.py` | Public re-exports. |

### Wiring
- `mbie/tasks.py` — adds `realtime_ai_sweep_task` (a `@shared_task(name="mbie.realtime_ai_sweep")`) that self-gates on `market_open` (Mon–Fri 09:15–15:30 IST) and returns `SKIPPED`/`DONE`.
- `trading_assistant/settings.py` — Celery beat entry `mbie-realtime-ai-sweep` → `mbie.realtime_ai_sweep`, `crontab(minute="*", hour="9-15", day_of_week="1-5")`.
- `fastapi_app/routers/insight.py` — `GET /api/v2/realtime/{index}/insight` (registered in `fastapi_app/main.py`), a **pure cache read**; returns `available`, `insight`, `stale_seconds`, and the exact degraded message when nothing is cached.

### Frontend
- `frontend/src/api/insight.ts` — `useInsight(index)` hook polling every 10s and merging index spot into the payload.
- `frontend/src/components/widgets/HumanizedInsightWidget.tsx` — widget rendering header KPI (spot, freshness, grade), headline/why, evidence-tagged section cards (F/C/E/I kind badges), degraded state with the exact string, and zero trading-guidance chrome.
- Registered in `frontend/src/components/widgets/index.ts`, `frontend/src/store/widgetStore.ts` (default widget id `humanized-insight`), and `TradingCockpit.tsx` `WIDGET_MAP`.

## 3. Insight Cycle

`run_insight_cycle(index, now)` (in `monitor.py`) executes, always returning a dict, never raising:

1. **Validate index** — unsupported → `UNAVAILABLE`.
2. **Snapshot** — `build_snapshot(idx, now=now)` from the fast plane's live cache.
3. **Persist baseline** — `_safe_persist` writes the canonical snapshot into `HistoricalMarketState` (`skip_if_exists=True`). `persist_market_state` was previously never called in production; this phase establishes the memory baseline the graph's temporal/historical evidence depends on.
4. **Previous state** — `_previous_state` reads the second-latest row (`get_latest_n(idx, n=2)`). None on the very first run → **WARMING** + store a live-facts-anchored insight so the UI degrades gracefully.
5. **Evaluate transition** — `evaluate_transition(previous, current)` → deltas + temporal events + `MaterialChangeAssessment`.
6. **Non-material** → **UNCHANGED** (nothing written).
7. **No high quality** (`freshness == MISSING`) → **NO_HIGH_QUALITY_SETUP** (stored note, no AI call).
8. **Dedup** — `should_trigger(assessment, last_trigger)` within `DEDUP_COOLDOWN_SECONDS=300` → **UNCHANGED**.
9. **Coalesce** — `acquire_lock` (60s TTL). On contention → **UNCHANGED** (re-read cache).
10. **Generate + store** — `_generate_and_store` invokes the **only AI path** `request_market_intelligence(...)` (imported locally from `mbie.langgraph_orchestration.consumer`), which rides the Phase 1 AI Gateway. Gateway response, request-id, provider/model, and timing are recorded in the last-trigger record for provenance.
11. **Normalize** — `build_insight` maps the graph's structured response into the humanized flat contract: evidence-tagged sections, clamped `setup_status`/`confidence`, freshness flags, bounded counts, and provenance.
12. **Store** — insight cached under `optchain:{idx}:insight` with TTL 600.

**Outcome statuses**: `WARMING`, `UNCHANGED`, `NO_HIGH_QUALITY_SETUP`, `READY`
(normalized or `STORED_WITH_NORMALIZATION`), `DEGRADED` (AI failure, failed validation,
absent metadata — non-fatal), `IN_PROGRESS` (racing beat ticks, retained to avoid stampede),
`UNAVAILABLE` (unsupported index / cycle exception).

## 4. Dedup & Coalescing Behaviour

- `DEDUP_COOLDOWN_SECONDS = 300` — the same material signature can only trigger once per cooldown via `should_trigger`.
- Distributed lock via `cache.add` under `optchain:{idx}:insight:lock`, `LOCK_TTL_SECONDS=60`, owner-token verified on release.
- **Stale-overwrite guard** in `write_insight`: a cached insight with a *newer* `market_state_timestamp` wins; a stale caller cannot clobber a fresher insight.
- Terrority note: beat runs roughly every minute, but the 300s dedup + lock keeps steady-state AI calls to a handful per index per hour on a material day, and **zero** on a non-material day.

## 5. Evidence Grounding & Provenance

Every section item carries a kind from `EvidenceKind` (`FACT`, `EVIDENCE`, `INTERPRETATION`, `UNKNOWN`). Live facts are **computed from the current `MarketState`, never invented**:

- `_live_facts`: spot, change %, trend/structure label, PCR, max pain, market state version — each tagged FACT or UNKNOWN when a field is absent.
- `_risk_facts`: data-quality freshness (UNKNOWN when degraded), quality grade (FACT when present), missing PCR (UNKNOWN).
- `_limitation_facts`: source freshness STALE/MISSING, low SNR disclaimer, AI-model disclosure.
- Contradictions, trap evidence, historical evidence, and knowledge evidence from the graph response are bridged verbatim with provenance.
- `metadata.evidence_provenance` lists which canonical domains fed the insight (`identity`, `price`, `market_structure`, `vwap_profile`, `options`, `orderflow`, `traps`, `institutional`, `signal_context`), plus `temporal` whenever deltas or events were present, and `ai` when the graph ran.

## 6. Safety & Isolation Guarantees (test-verified)

- `realtime_ai` imports **no** execution/broker/signal module and no provider SDK (`openai`, `nvidia`, `anthropic`, `vertexai`). The single AI entry point is `mbie.langgraph_orchestration.consumer.request_market_intelligence`; no other langgraph module is imported.
- The plane never writes into `liveprice:*` / `live-ticks:*` paths; its only keyspace is `optchain:{idx}:insight*`.
- No generated text contains entry/strike/SL/target/quantity guidance; `setup_status` is an evidence-readiness label, not a signal.
- The cycle never mutates the input `MarketState`; the fast plane (`optionchain/data_cache.py`, `optionchain/live_ticks.py`) never imports `mbie/realtime_ai`.
- AI failures degrade the insight but never raise out of the cycle and never affect the fast plane.

## 7. Tests

`tests/test_humanized_realtime_ai.py` — **94 tests, all passing**; fully offline (FakeCache, MagicMock rows, mocked consumer). Coverage: contracts & bounding, trigger/dedup/signature, storage keyspace + lock owner semantics + garbage-read safety, full cycle statuses incl. degraded paths, normalization of every section + provenance, end-to-end endpoint responses (view-function level via `asyncio.run`), beat task gating, state non-mutation, and plane-isolation scans (AST import/identifier-level, docstring-false-positive free).

Verified after the change:
- `pytest tests/test_humanized_realtime_ai.py` → **94 passed**.
- `pytest mbie/ knowledge/ tests/test_langgraph_orchestration.py` → **85 passed**.
- Full `pytest -q` → **1201 passed / 31 failed** — identical 31-failure baseline as before (7 known WIP suites), i.e. no regression.
- `manage.py check` → no issues; `makemigrations --check --dry-run` → "No changes detected" (no schema change).
- Frontend `tsc -b` → clean.

## 8. Configuration & Constants

| Constant | Value | Where |
|---|---|---|
| `SECTION_MAX_ITEMS` | 8 | `contracts.py` |
| `TEXT_MAX_LEN` | 260 | `contracts.py` |
| `DEDUP_COOLDOWN_SECONDS` | 300 | `trigger.py` |
| `LOCK_TTL_SECONDS` | 60 | `storage.py` |
| `INSIGHT_TTL_SECONDS` | 600 | `storage.py` |
| `AI_UNAVAILABLE_MSG` | "AI analysis temporarily unavailable. Live market data remains active." | `monitor.py` (exact string mirrored by the widget) |