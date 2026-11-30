# WAR ROOM COMPLETE AUDIT — 2026-09-10

- **Scope**: `/marketdata/war-room/` → `marketdata.views.unified_daily_setup`
- **Engine scale**: view spans **~3,400 lines** (10219–13609); final context dict ~related keys
- **Endpoint**: `marketdata/urls.py:65` → `name="daily_trade_setup"`
- **Serving**: Daphne :8002 · Redis cache :6379 · Celery worker+beat
- **Verdict tags**: `[VERIFIED]` `[BUG]` `[FIXED]` `[DESIGN DECISION]` `[RECOMMENDATION]` `[NOT REQUIRED]` `[UNKNOWN]`

---

## 1. Scope & Methodology

`unified_daily_setup` was traced from `views.py:10219` to `13609` against four
secondary sources: the option-chain live cache (`optionchain.data_cache`),
the master signal engine (`marketdata.master_signal_engine`), the signal guard
(`marketdata.signal_guard`), and the `TradeSignal` persistence layer
(`accounts.models`). Four asynchronous exploration agents audited (A) the
signal engine + guards, (B) the live-data/realtime pipeline, (C) history /
persistence / celery beat, and (D) AI/ML + index isolation. Suspicious paths
found by agents were **directly re-verified line-by-line** before any fix was
made. Only three defects were proven end-to-end; each was fixed with the
smallest possible diff and covered by a focused regression test.

---

## 2. Page Structure & Data Sources

Every rendered region maps to a producer:

| Region | Producer | Source of truth |
|---|---|---|
| Header / session phase / countdown | `_market_status()` + IST clock | time |
| KPI grid (spot, VIX, PCR, max pain, straddle) | live cache payload + `VIXIndicator`/`MarketRecord` | `data_cache` fidelity |
| Hero trade card | `v2_signal` (master engine `/` fallback) + guard | this audit (sections 3-6) |
| Market structure S1/S2/R1/R2 | `market_structure` computation | `MarketRecord` |
| AI bull/bear bars | `decision.bull_score/bear_score` (score/10) | master engine counts |
| Global context | `global_markets` (yfinance) + FII/DII | yfinance / cache |
| Signal history + stats | `TradeSignal` rows | `accounts.models` |
| Post-market analysis | resolved `TradeSignal` + BS option value | resolution engine |
| Trap / SMC / CVD / GEX | `traps` app + smart-money levels | `capture_orderflow` + views |
| Similar past signals | `accounts.TradeSignal` history | cache `ds_simsig:*` |
| FRVP volume profile | `frvp_engine.frvp_context` | cache `ds_frvp:*` |

`[VERIFIED]` All page data flows through one of these producers; no orphan
value was found that references a non-existent variable at render time.

---

## 3. Quality & Confidence Signal

**Producer**: `marketdata.master_signal_engine.compute_master_signal` via
`generate_trade_signal_for_index` (call site `signal_engine.py:1383-1385`),
stale-while-revalidate cached at `ds_mse:{index}` (90s) / `ds_mse_stale:{index}`
(3d). `[VERIFIED]`

- Thread + 10s timeout around the engine call (`views.py:10554-10593`) so
  slow yfinance fetches never freeze the page.
- `_ms.quality_grade` A+/A/B/C/D drives the risk meter.
- Three distinct bull/bear scales exist: master-engine **counts**, legacy
  `signal` entry **±direction_score** (data_cache:629-630), and
  `signal_engine_v2` **0-100 percentages**. Kept separate — see §13.

---

## 4. Signal Guard (FIX1–FIX10)

`marketdata/signal_guard.apply_signal_guard` runs on `v2_signal` at
`views.py:10689`. Constants verified at `signal_guard.py:50-84`:

| Const | Value | Purpose |
|---|---|---|
| `CONF_NO_EDGE` | 20 | hard block below 20% |
| `SCORE_DEAD_ZONE` | 1 | block when `\|bull-bear\| < 1` (gap == 0) |
| `EXPIRY_MIN_CONF` | 60 | DTE=0 pre-market gate |
| `MAX_PAIN_PIN_THRESHOLD` / `PENALTY` | 50 / 12 | max-pain proximity degrade |
| `RELIABILITY_MIN_CONF` / `MIN_DATA` | 40 / 60 | reliability gate (FIX10) |
| `CACHE_FRESH_TTL` / `CACHE_STALE_TTL` | 90 / 300 | cache health (FIX7) |

`[BUG][FIXED]` **FIX4 dead-zone false-blocked every fallback BUY.** The
fallback path (`views.py:10648-10658`) fabricated `bull_score`/`bear_score: 0`
from `signal_unified`, which carries **no directional tally** (payload shape
`data_cache.py:712-729`). The guard then computed `gap = abs(0-0) = 0 < 1` →
`NO_DIRECTIONAL_EDGE` → trade force-set to `WAIT/NEUTRAL`. So whenever the
master engine was unavailable, every BUY_CE/BUY_PE from the fallback was
silently converted to WAIT.

**Fix (2-file minimal diff)**:
1. `signal_guard.py:461-470` — dead-zone now fires only when
   `_has_scores = "bull_score" in signal and "bear_score" in signal`.
2. `views.py:10648-10658` — fallback no longer fabricates bull/bear keys; it
   passes them through only when the engine actually produced them.

Real master-engine stalemates (both keys present, equal counts) still block.
`[VERIFIED][FIXED]`

---

## 5. Stability & Predictive Horizons

- `optionchain.data_cache._stabilize_signal` (`data_cache.py:335-389`) applies
  hysteresis so `signal_unified`/`signal` don't flicker between sides.
- `valid_until` on `TradeSignal` bounds each signal's horizon.
- The hero card's `conditions` checklist (VIX, PCR, Global, DTE, Grade, FII)
  is rebuilt every render from live values — `[VERIFIED]` live, not cached.

`[DESIGN DECISION]` Grades/conditions may differ briefly between the cached
90s `ds_mse` and live inputs; this is the intended stale-while-revalidate
tradeoff, not a defect.

---

## 6. History & Persistence

`accounts.models.TradeSignal` (`accounts/models.py:331-453`): fields `index`,
`direction`, `confidence`, `confidence_score`, `spot`, `atm`, `strike`,
`entry_lo/hi`, `target1/2`, `stop_loss`, `pcr`, `vix`, `is_premium`,
`valid_until`, `signal_type` (MAIN/SCALP), `strategy_source`
(`TREND/SCALP/VOLPROFILE/SMARTMONEY/NIGHTPLAN/HARMONICS`), `outcome` (`WIN_T1/
WIN_T2/LOSS/EXPIRED/PENDING`), plus `trap_type`, `failure_reason`,
`event_risk`, resolution fields. `[VERIFIED]`

- `STRATEGY_LABELS` keys all match `STRATEGY_SOURCE_CHOICES` — no orphan label.
- Signal-history rows: page writers autosave MAIN (`:11579`), SMARTMONEY
  (`:12243`), NIGHTPLAN (`:12313`), HARMONICS (`:12385`), VOLPROFILE
  (`:12832`), SCALP (`:12962`). `[VERIFIED]`

`[BUG][FIXED]` **Outcome resolution always used Black-Scholes.** The forward
lookup `accounts.tasks._live_strike_ltp` (`tasks.py:192-211`) read
`cached.get("options", [])`, but the live-cache payload stores a **`chain`
dict keyed by int strike** (`data_cache.py:537-558, 758`). The wrong key meant
the loop always found 0 rows → returned `None` → `resolve_signal_outcomes`
fell back to BS even when a real LTP existed (BS mispriced monthly BANKNIFTY /
0DTE, creating fake losses in the 30-day stats). **Fixed** to iterate the
`chain` dict (`tasks.py:205-209`).

`[DESIGN DECISION]` No unique constraint on `TradeSignal` — concurrent page
renders can double-save the same signal (MAIN autosave + engine save racing).
Acceptable for display stats; flagged in §15.

---

## 7. Live Data Pipeline & Real-Time

**Producer**: `optionchain.data_cache._refresh_one` + single daemon
`_refresh_loop` (`optionchain/apps.py:ready()`), round-robin over 3 indices,
~21s apart, interval 15s.

- Two levels: in-process L1 (≤30s) + Redis `optchain:{IDX}` (60s TTL) +
  `optchain:{IDX}:ts` (70s). `[VERIFIED]` (`data_cache.py:207-286, 915-943`)
- Source priority: **Upstox → Angel One → synthetic**. `data_source` /
  `source` field explicit in payload (`data_cache.py:769-770`).

`[BUG][FIXED]` (indirect) — see §6 `_live_strike_ltp` chain-key defect; the
live LTP path now actually reaches chain rows instead of always missing them.

`[RECOMMENDATION]` `data_source_label` is defined but unused in the template;
staleness is hidden by stale-while-revalidate. Consider surfacing a small
"live / stale / synthetic" badge on the War Room header. `[RECOMMENDATION]`

---

## 8. WebSocket / Channels

- `data_cache._store` publishes payloads to the Channels group
  (`optionchain` consumers) — `[VERIFIED]` data_cache.py:210-263.
- The War Room page **itself does not use WebSocket**: `unified_setup.html`
  polls `pollQ` (5s), `pollSig` (15s), `pollLtp` (3s) over HTTP.
  `[VERIFIED]` — WebSockets serve the option-chain page, not daily-setup.

`[DESIGN DECISION]` Polling is correct for this page (full-render data, not
tick-stream). No change required.

---

## 9. Redis / Cache Usage

- Keys verified: `oc:{idx}` (data_cache), `optchain:{IDX}` + `:ts`, `ds_mse:*`,
  `ds_mse_stale:*`, `ds_simsig:*`, `ds_frvp:*`, `upstox_access_token`,
  `prev_vix:{idx}`, plus `optionchain.data_cache.get` (separate in-memory L1).
- TTL discipline: 90s fresh / 300s stale / 3d protected. `[VERIFIED]`

`[RECOMMENDATION]` WS-inbound ticks update L1 but are not re-persisted to the
Redis L2 blob, so Redis may serve data older than L1 for up to 60s. Polled
paths read L1-first so impact is minimal; document rather than change.

---

## 10. AI / ML / Ollama

`[VERIFIED]` AI hierarchy (all in-process, no Ollama/ML-service dependency):

| Call | Model | Trigger | Path |
|---|---|---|---|
| `_build_ai_signal` | Claude Opus `claude-opus-4-8` | master engine, 20-min in-proc cache | `master_signal_engine.py:1421-1434` |
| `_build_gemini_signal` | Gemini 2.5 flash — **dead** (import missing) | — | `master_signal_engine.py:1506-1522` |
| `confirm_signal_quality` | Claude Haiku, timeout 8s, **fail-open APPROVE** | SMARTMONEY/NIGHTPLAN/etc. saves | `signal_quality_gate.py:73-91` + `secondary_signal_tasks.py:147` |
| `market_analyst_engine._call_llm` | Claude Haiku | background, 10-min cache | `market_analyst_engine.py:217-224` |
| `claude_analysis_api` | Claude Sonnet | user-triggered, throttled | `views.py:13826-13924` |
| `ai_coach` | **hardcoded string**, not LLM | — | view context |

`[DESIGN DECISION]` `signal_state_api` (`views.py:7112-7148`) recomputes the
master signal synchronously on a 15s poll during market hours; the source
comment explicitly acknowledges this invokes the AI-consensus engine. It is
mitigated by the engine's 20-min in-process AI cache, so LLM calls are at most
every 20 min regardless of poll frequency. **Not a defect**; see §15
recommendation for making it cache-first outside fresh windows.

`[RECOMMENDATION]` `_build_gemini_signal` refers to a dead provider; either
install/activate `google-genai` or remove the dead branch. Do NOT leave a
silent no-op in the "two-AI independent consensus" claim.

---

## 11. Index Isolation (NIFTY / SENSEX / BANKNIFTY)

`[VERIFIED]` Isolation is partial and mostly correct:

- **Lot sizes / steps** single-sourced from DB `marketdata.IndexConfig` via
  `get_index_config(index)`; fallback hardcodes in `get_index_config` keep the
  system alive; `seed_index_config` management command re-seeds. `[VERIFIED]`
- View-level spot fallbacks: SENSEX `75000.0`, NIFTY `23650.0`
  (`[VERIFIED]` views.py ~10251-10281) — static constants, **not index-aware
  dates**. `[UNKNOWN]` whether NIFTY's constant is intended as BANKNIFTY's
  too (values are NIFTY-scale); flagged.
- Signal engine gates cross-index (NIFTY+SENSEX) corroboration
  (`views.py:10702+`) — `[VERIFIED]`; BANKNIFTY intentionally excluded
  (different drift driver). `[DESIGN DECISION]`
- Legacy spot-fixing remnants (`get_next_expiry` NIFTY Thu / SENSEX Fri,
  `market_utils` BANKNIFTY weekly) exist outside the War Room render path and
  are **not** consumed by `unified_daily_setup` — `[VERIFIED]` report-only.
- `strategy/algo_engine.py:153` BANKNIFTY step hardcode — outside War Room
  scope, `[REPORT][RECOMMENDATION]` switch to `get_index_config`.

---

## 12. Defects Found & Fixed (this session)

| # | Module | Defect | Evidence | Fix |
|---|---|---|---|---|
| 1 | `accounts.tasks` | `_live_strike_ltp` read `"options"` list; payload has `"chain"` dict → always `None` → always BS | `tasks.py:205` vs `data_cache.py:758` | read `chain` dict by int strike |
| 2 | `marketdata.signal_guard` + `views` | FIX4 dead-zone blocked every fallback BUY (fabricated 0/0 tally) | `signal_guard.py:463`, `views.py:10654-55`, `data_cache.py:712-729` | dead-zone only when scores present; no fabricated keys |
| 3 | `marketdata.views` | NameError `_sim_total` when today's side is not CE/PE → silent except → Similar-signals always None | `views.py:12712` | `_sim_total = 0` else-branch |

Each `[BUG][FIXED]` is backed by a focused test (see §14).

---

## 13. Scale-Mismatch Register (not fixed — evidence only)

- Master engine bull/bear = **counts** (`master_signal_engine.py:2715-16, 3134-35`).
- `data_cache.py:629-630` legacy `signal` bull/bear = **±direction_score**.
- `signal_engine_v2.py:793-794, 1154-55` = **0-100 percentages**.
- Smart-money conf displayed as `confidence_score * 20` (views ~12247)
  `[UNKNOWN]` unless the SM score range is confirmed as 0-5 — verify before touching.

`[RECOMMENDATION]` Centralize one bull/bear scale; do not blend.

---

## 14. Tests

**New**: `tests/test_warroom_defect_fixes.py` (7 tests, all passing):

- `TestLiveStrikeLtp` — real LTP read from `chain`; absent strike → `None`;
  zero/negative LTP → `None`.
- `TestGuardDeadZoneFallback` — fallback BUY with no score keys passes guard;
  real equal-count (4/4) entity still `BLOCKED`; `SCORE_DEAD_ZONE == 1`.
- `TestSimilarSignalsNoNameError` — logged-in War Room render 200 with a
  WAIT-direction signal (`ds_mse` seeded, no network engine spawn).

**Verification**: `manage.py check` clean; `makemigrations --check --dry-run`
"no changes detected"; new suite 7/7 pass; full suite **851 passed, 4 failed**.
The 4 failures are `test_phase2_schema.py` DTE/expiry-fallback expectations
(`autotrade.execution_engine._dte_from_expiry`) against a date-sensitive
canonical-weekday assumption — **pre-existing**, in a file untouched by this
session (`git status` confirms no modification to those files).

---

## 15. Recommendations (not fixed — no collateral cleanup)

1. `signal_state_api` live-hours sync MSE recompute: restore `ds_mse` cache-
   first behavior outside fresh windows so polls never pay a cold engine cost.
2. TradeSignal uniqueness: dedupe MAIN autosave vs engine save (composite
   unique on index+strategy_source+signal_type+date) when a migration is next
   approved.
3. Remove the dead Gemini branch or activate `google-genai`; `ai_coach` should
   be labelled "static template", not implied AI.
4. `data_source_label` → real "live/stale/synthetic" badge on War Room header.
5. Replace hardcoded SENSEX/NIFTY spot fallbacks with last-known-DB close.
6. One canonical bull/bear scale (see §13).
7. Scope out: `strategy/algo_engine.py:153` BANKNIFTY step, `models.py`
   weekday remnants, `market_utils` — move to `get_index_config`.
8. `_sim_grade` filter in similar-signals block queries only by confidence,
   not by grade map (computed `_sim_grades` was dead) — either use it or drop
   it. **Left as-is** to avoid changing displayed behaviour.

---

## 16. Safe Implementation Protocol Compliance

- Read before touching: every targeted file re-read immediately before edit. ✔
- Smallest change: 3 one-path edits + 1 new test file; no collateral edits. ✔
- No scope creep: report-only for bank-step / expiry-weekday / scales. ✔
- Verify after change: `manage.py check`, migration check, focused suite,
  full suite, Daphne restart + HTTP 200 smoke. ✔
- Schema gate: no new models/migrations. ✔
- No rule/formula invention: every fix restores documented intent. ✔
- No production-API change: public signatures untouched (only internals:
  `_live_strike_ltp` body, `apply_signal_guard` dead-zone condition, fallback
  dict construction). ✔
- Backward compatibility: `_live_strike_ltp` returns the same
  float-or-None contract; guard output shape unchanged (`score_gap` still
  emitted, now reflecting real data). ✔
- WIP preserved: login.html CSS fix, frontend badge, design-system.css,
  base_trading.html, record_list.html, unified_setup.html remain untouched
  by these fixes. `git status` verified. ✔

---

## 17. Verdict Summary

| Area | Status |
|---|---|
| Page render / every value traced | `[VERIFIED]` |
| Master signal path | `[VERIFIED]` (stale-while-revalidate, 10s cap) |
| Guard FIX1-FIX10 | `[VERIFIED]` one false-block `[FIXED]` |
| Outcome resolution LTP | `[BUG][FIXED]` (chain-key defect) |
| Similar-signals block | `[BUG][FIXED]` (NameError) |
| WebSocket / Redis | `[VERIFIED]` polling-not-WS is intended |
| AI hierarchy | `[VERIFIED]` no Ollama; one dead Gemini branch |
| Index isolation | `[VERIFIED]` IndexConfig single-source; remnant code out-of-scope |
| Production API stability | unchanged — internal-only diffs |
| Schema | unchanged — no migrations |
| Full test suite | 851 passed / 4 failed (pre-existing, DTE-date-dependent) |
| Server | Daphne restarted, War Room returns HTTP 200 |

**No further War Room code changes are warranted without new evidence.**