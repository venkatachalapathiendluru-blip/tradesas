# TradeAssist Pro — SLI Implementation & Validation Report
**Date:** 2026-09-17
**Task:** Stop-Liquidity Intelligence (SLI) — Safe Feasibility → Validation → Implementation → Shadow Integration
**Rule compliance:** No destructive Git commands · nothing staged/committed · REAL_BROKER_CALLS = 0 ·
no execution changes · no database writes · no migrations · PostgreSQL WIP untouched · existing WIP preserved.

---

## 1. Executive Summary

SLI was evaluated as an **evidence / intelligence layer** positioned between live market state and the
canonical signal engine (`LIVE MARKET → MARKET STATE → SLI → LIQUIDITY EVIDENCE → CANONICAL SIGNAL
ENGINE → buyer_setup → EXISTING EXECUTION GATES`). The target: detect *observable* behaviour around
probable liquidity zones (approach → penetration → rejection OR acceptance → supporting evidence →
historical outcome), while **never** acting on or authorizing broker orders.

Repository-wide discovery confirmed a mature, provenance-enforced realtime intelligence stack
(OrderFlowBar/OISnapshot/CVD/OI-flow, CaptureSession ledger, HistoricalMarketState, TradeMemory, Trap
Intelligence, AI Gateway, LangGraph). **Phase 1 (Data Feasibility)** shows a decisive data-depth
asymmetry: everything that makes SLI novel and additive — intraday order-flow, option-OI/volume
history, intraday price microstructure — exists **for today's session only**. The only deep historical
dataset (NIFTY daily OHLC, 2011–2026) can support only daily-frequency, price-structure-only zone/sweep
analysis, which (a) Trap Intelligence already performs and (b) a read-only validation prototype shows to
carry **no measurable information value** beyond baseline drift.

**Decision gate outcome: CASE A → SLI_NOT_JUSTIFIED_BY_CURRENT_DATA.**
No SLI engine, no shadow mode, no code changes were warranted. The honest capability today is a
**data-collection + validation gap**, not an intelligence gap that the current data can demonstrate.

---

## 2. Repository Architecture Discovered

Django 4.2 / Daphne ASGI (port 8002) + FastAPI (8003) + React/Vite + Redis + Celery.

- **apps**: `accounts` (TradeSignal, signal engine v2, SaaS), `autotrade` (AutoTrade, Upstox orders,
  quote gate, trailing SL), `marketdata` (MarketRecord, HistoricalOptionSnapshot, safety, backtest,
  `buyer_setup`, `master_signal_engine`, `signal_guard`), `optionchain` (Upstox v2, data_cache),
  `traps` (OrderFlowBar, OISnapshot, CaptureSession, cvd_engine, oi_flow, detector, signal_composer),
  `mbie` (MarketState, HistoricalMarketState, TradeMemory, AI Gateway, LangGraph orchestration), plus
  `sniper`, `option_reversal`, `trade_plans`, `dashboard`, `fastapi_app`, `frontend`.

**Canonical authority chain (unchanged):**
`accounts.generate_trade_signals` → `master_signal_engine.compute_master_signal` (23 weighted
sub-signals) → `TradeSignal` → `buyer_setup.build_buyer_setup` → guarded execution (signal_guard,
execution gates, quote gate, risk controls).

---

## 3. Existing Intelligence Modules

- **CVD / order flow** — `traps/cvd_engine.py`; delta is a heuristic (LTP-vs-bid/ask + cumulative-volume
  diff), not aggressor-tagged tape.
- **OI-flow** — `traps/oi_flow.py`; 5-min snapshots, per-strike deltas, institutional buildup/unwind.
- **PCR** — canonical `mbie/pcr.py` on live path (2dp); backtest engine intentionally separate.
- **IV/Greeks/GEX** — `get_gex` in cvd_engine; `ImpliedVolatilityData` effectively 1 row (no IV history).
- **Trap Intelligence** — 12+ trap types incl. `LIQUIDITY_SWEEP_HIGH/LOW` (daily-candle semantics),
  5-condition Option Buyer Cockpit (VWAP, CVD, Footprint, OI, POC), TrapEpisodes lifecycle.
- **Historical Market Memory** — `HistoricalMarketState` (full MarketState JSON + FieldMeta provenance;
  idempotent `create_or_skip_if_exists`). Today only.
- **TradeMemory** — deterministic broker-confirmed trade records (idempotent trade_id). 23 rows today.
- **AI Gateway + LangGraph** — advisory-only orchestration with circuit breaker and fail-open; not
  HTTP-exposed; never feeds net_score (AI shadow boundary).
- **Signal guards** — `signal_quality_gate` (LLM veto, advisory) and `signal_guard` (10 FIX rule gates,
  view path only).

---

## 4. Data Sources

| Source | Purpose | Depth |
|---|---|---|
| OrderFlowBar (41,752) | 1-min per-strike tape, aggression/delta/block | 2026-09-17 only |
| OISnapshot (32,658) | ~5-min full-chain OI/IV/volume | 2026-09-17 only |
| HistoricalOptionSnapshot (2,621) | NSE BHAV chain | 2026-09-16 only (NIFTY/BANKNIFTY) |
| MarketRecord | Index OHLC + volume | NIFTY 1d 2011-2026 (deep); intraday ~1 week, **volume NULL intraday** |
| HistoricalMarketState (1,128) | MarketState + FieldMeta | 2026-09-17 only |
| CaptureSession (3) | tape coverage ledger | 2026-09-17 only, all PARTIAL |
| TradeSignal (33) / TradeMemory (23) | signals / executions | 2026-09-17 only |

---

## 5. Data Provenance

9-value closed set (`REAL_LIVE, FRESH_CACHE, STALE_CACHE, HISTORICAL, THEORETICAL, ESTIMATED, SYNTHETIC,
PLACEHOLDER, UNKNOWN`) enforced at model level (`choices`), at capture (explicit `REAL_LIVE`), and via
write-time rejection of synthetic chains. Provenance is respected by every capture path. The historical
price dataset (MarketRecord) carries **no** provenance field, so its rows are `HISTORICAL`-class by
semantics, not tag.

---

## 6. Data Freshness

- Today's tape: feed-relative freshness only. "REAL_LIVE" = provider-sourced cache **accepted by capture**
  at write time, **not** a broker tick timestamp (forensic audit §14). Producer freshness ceiling =
  `OPTION_TAPE_MAX_FEED_AGE_SECONDS` (180s); feed was 999s stale at 09:48-09:49 and 10:08-10:12 and capture
  was skipped accordingly; 376 WS heartbeat failures logged across the session.
- Capture ledger coverage: NIFTY 357/375 (95.2%), SENSEX 358/375 (95.47%), BANKNIFTY 357/375 (95.2%);
  all sessions PARTIAL. Ledger has a timezone defect (+05:53 vs +05:30) and 376-vs-375 label mismatch
  (forensic §15).

---

## 7. Contract Identity Availability (Phase 10)

- OrderFlowBar / OISnapshot now carry `expiry` + `instrument_key` (post-forensic-audit reconstruction).
- Captured "level" observations in today's resolution chain still show **partial identity**.
- `autotrade` services carry `entry_quote_provenance` / `exit_trigger_provenance` and a fail-closed quote
  gate for real-money execution.
- Today, identity is as complete as the source provides; historically, option-level identity across days
  is **not reconstructable** (no historical chain data).

---

## 8. Liquidity-Zone Feasibility (Phase 2)

Reconstructable *now* and *historically*: **NIFTY daily** PDH/PDL, swing highs/lows, equal highs/lows,
repeated-rejection levels (all price-structure only).
Reconstructable *now* only: session high/low, opening range (from ~1 week of intraday data; OI/volume
concentration from today's tape).
Not reconstructable, not invented: VWAP-as-authoritative, multi-timeframe historical structure, historical
option OI/volume concentration.
Terminology: `PROBABLE_LIQUIDITY_ZONE` only; no claim of institutional stops.

---

## 9. Sweep Feasibility (Phase 3)

**Authoritative daily semantics already exist** in `traps/detector.py` (`LIQUIDITY_SWEEP_HIGH/LOW`):
tolerance = 15% of rolling avg daily range; ≥2 equal touches in last 5 sessions; close-return-inside
confirmation. These are reusable and must not be reinvented.
**Intraday sweep thresholds do not exist anywhere** → any intraday threshold is a `NEEDS_VALIDATED_RULE`,
and no historical intraday data exists to validate it. No such rule was invented.

---

## 10. Rejection / Acceptance Feasibility (Phase 4)

Identical structure to §9: `traps/detector.py` defines daily rejection/acceptance at the close (return
inside vs beyond the level). Intraday confirmation windows/percentages do not exist → `NEEDS_VALIDATED_RULE`
→ not invented.

---

## 11. Look-Ahead Audit (Phase 7)

- Detection prototype used only information ≤ day-t close; outcomes observed t+1 and t+3. Information
  available at detection time = prior 5 daily OHLC + today's OHLC. **No look-ahead.**
- Retroactive intraday reconstruction would be impossible/leaky (no intraday history). Not attempted.

---

## 12. Historical Validation Methodology (Phase 6)

Only the deep NIFTY daily dataset qualified. Read-only prototype, 3,673 usable days, 9,271 zones, 4,277
sweeps. Formulation mirrored existing `traps.detector` semantics (no invented thresholds): zones = PDH,
PDL, EQ_HIGH, EQ_LOW (≥2 touches, 15% avg-range tolerance); sweep = close-pierce; rejected = close
returned inside; accepted = closed beyond.

---

## 13. Results

| Population | n | fwd3 mean | fwd3 pos% |
|---|---|---|---|
| REJECTED sweeps | 1,812 | +0.106% | 54.0% |
| ACCEPTED sweeps | 2,465 | +0.140% | 55.2% |
| **Baseline (all days)** | 3,674 | **+0.140%** | **55.3%** |

Accepted ≈ baseline exactly; rejected below baseline. No measurable independent edge at the only depth
validatable.

---

## 14. False Positives

Not applicable as an engine (none built). At prototype level, accepted/rejected both ≈ 55% positive ≈
baseline, i.e. classification adds no discriminating power — the entire signal is "false positive" in the
sense of carrying no new information.

---

## 15. Missing Data

- Historical order flow (CVD/delta/absorption): **absent** beyond today.
- Historical option OI/volume/IV: **absent** (BHAV not populated; `ImpliedVolatilityData` = 1 row).
- Intraday index volume: **NULL** on all MarketRecord intraday rows.
- Historical bid/ask/spread: **absent** beyond today.
- BANKNIFTY/SENSEX history: ~1-2 weeks daily only.
- Intraday session structure across days: ~1 week maximum.

---

## 16. Limitations

- Daily-close validation cannot prove intraday sweep behaviour (intraday is the *relevant* horizon for
  option buyers).
- A single formulation, single index, single regime (mostly-rising NIFTY 2011-2026) — no claim of
  generality; per prompt, we do not tune sub-buckets to chase apparent edges (e.g., EQ_LOW-rejected n=88).
- The tape freshness/CVD-estimate/broken-OI-LTP/timezone defects (forensic 2026-09-17) preclude trustworthy
  *historical* intraday measurement today; they were not repaired here (out of scope, SQLite corruption also
  unrepaired by constraint).

---

## 17. Relationship with Existing Trap Intelligence

`traps.detector` already implements daily liquidity sweep detection and feeds the master engine
(`_build_trap_detection_signal`, `_W["trap"] = 6`). Any daily-level SLI would be a **duplicate**. Per
prompt: reuse/Extend the existing engine, never create a second one. SLI did **not** duplicate it.
A future *intraday* SLI layer should live inside `traps/` and extend this architecture once validated.

---

## 18. Relationship with TREND

TREND authority (`accounts.generate_trade_signals` → `master_signal_engine` → `TradeSignal` → buyer_setup
→ guarded execution) is **unchanged**. No SLI sub-signal was added; `_W` weights, categories, and signal
count are untouched.

---

## 19. Relationship with AI Gateway / LangGraph

Advisory boundary unchanged. Neither was invoked by SLI. If SLI is later justified, evidence would flow
`SLI → Evidence → AI Gateway/LangGraph → Advisory interpretation` only; AI never touches orders.

---

## 20. Relationship with TradeMemory

Unchanged. TradeMemory remains the deterministic broker-confirmed execution record. In a future phase it
could serve as the outcome-observation store for SLI event resolution (`LiquidityEvent.outcome`), but no
model was created now.

---

## 21. Realtime Performance Impact

None. No new producers, no new Celery tasks, no new polling loops, no Redis/DB/LLM work on any tick. The
hot path is byte-for-byte unchanged.

---

## 22. Tests

No SLI tests written — there is nothing implemented to test, and inventing tests around a hypothetical
engine would assert un-validated behaviour. Existing suite is untouched (baseline had 9 pre-existing
AI-mock failures; classified pre-existing, not SLI-caused, not fixed per prompt).

---

## 23. Broker Safety Verification

- `REAL_BROKER_CALLS = 0` (audit + prototype were read-only; no broker modules imported/executed).
- No order place/modify/cancel code path executed or changed.
- Autotrade not enabled/touched by this task.
- No credentials exposed; `.env` untouched.

---

## 24. Files Changed

1. `TRADEASSIST_PRO_SLI_FEASIBILITY_AUDIT_2026-09-17.md` (new report)
2. `TRADEASSIST_PRO_SLI_IMPLEMENTATION_AND_VALIDATION_2026-09-17.md` (new report)

No application code, templates, models, migrations, tests, or infrastructure files changed.

---

## 25. Files Deliberately NOT Changed

All application code. Specifically: `traps/*`, `mbie/*`, `marketdata/master_signal_engine.py`,
`marketdata/buyer_setup.py`, `marketdata/signal_guard.py`, `accounts/signal_engine_v2.py`,
`accounts/models.py`, `autotrade/*`, `optionchain/*`, `tests/*`, migrations, settings, Celery beat,
Daphne/FastAPI config, `db.sqlite3`.

---

## 26. Existing WIP Preserved

LangGraph orchestration WIP, TradeMemory Phase 8, PCR canonical migration state, temporal intelligence,
CaptureSession reconstruction, and all in-progress audit fixes remain exactly as found. No `git` staging,
commit, reset, restore, checkout, clean, stash, or revert used.

---

## 27. PostgreSQL Migration Interaction

No models added/removed/altered; no migrations created. If a separate PostgreSQL migration task is active,
it is unaffected. `db.sqlite3` treated as read-only testing/development evidence only (per prompt §17);
known corruption not repaired (per prompt §16).

---

## 28. Remaining Blockers

1. **No historical intraday data** (price volume, order flow, option OI/volume, bid/ask) — the core enabler
   for intraday SLI validation is missing.
2. **No authoritative intraday sweep/rejection thresholds** — `NEEDS_VALIDATED_RULE`; cannot be invented.
3. **Data-quality prerequisites** (carryover, unrepaired by constraint): tape freshness semantics across
   the session (999s stalls), CVD-as-estimate rather than aggressor tape, broken OISnapshot CE/PE LTP,
   capture-ledger timezone (+05:53) and 375/376 mismatch, `database is locked` incidents.
4. **BHAV Tier-1 backfill** not populated — historical option-chain evidence (OI walls, really) absent.

---

## 29. Recommended Next Phase

**Data-collection enablement phase (not SLI implementation):**
1. Persist intraday price/volume microstructure per session into a history table (2m/5m bars with volume;
   currently volume is NULL) so that future SLI has a multi-session corpus.
2. Backfill and keep the `HistoricalOptionSnapshot` BHAV pipeline populated (OI walls + Max Pain history).
3. Repair the capture-ledger timezone and label-count defects so session completeness is trustworthy.
4. Fix OISnapshot CE/PE LTP columns (contract-consistent premium history).
5. Decide authoritative intraday sweep/rejection semantics (tolerance, confirmation window) from the
   repaired data — a `NEEDS_VALIDATED_RULE` owner decision.
6. Only after ≥N sessions of clean, validated history: re-open SLI feasibility (this analysis is fully
   reusable) and, if justified, extend `traps/` with intraday sweep detection in **shadow mode** feeding
   advisory evidence only.

No portion of the next phase is started automatically (per prompt).

---

## Final Status

**SLI_NOT_JUSTIFIED_BY_CURRENT_DATA**

SLI USEFUL: NO (not proven; concept blocked by missing history + measured no-edge at daily level)

IMPLEMENTED: none (feasibility + validation reports only)

SHADOW MODE: NOT ENABLED

TREND CHANGED: NO

EXECUTION CHANGED: NO

BROKER CALLS: 0

DATABASE WRITES: 0

TESTS: not applicable (no code implemented; existing suite untouched)

FULL SUITE: not run (no changes; not required)

FILES CHANGED: `TRADEASSIST_PRO_SLI_FEASIBILITY_AUDIT_2026-09-17.md`, `TRADEASSIST_PRO_SLI_IMPLEMENTATION_AND_VALIDATION_2026-09-17.md`

BLOCKERS:
- no historical intraday/orderflow/option-OI data (today-only tape)
- no authoritative intraday sweep thresholds (NEEDS_VALIDATED_RULE)
- tape freshness gaps, CVD-as-estimate, broken OI LTP, ledger timezone defect, `database is locked`
- BHAV Tier-1 not populated

IMPORTANT DISCOVERIES:
- All realtime tape + MarketState + TradeMemory + TradeSignal data covers **only today**; the only deep set
  is NIFTY daily OHLC (2011-2026).
- Daily-frequency sweep classification shows **no measurable edge** over baseline on 15 years of NIFTY
  (accepted 55.2% vs baseline 55.3% pos; rejected 54.0% below baseline).
- Trap Intelligence **already implements** daily liquidity-sweep semantics, so that capability is not additive.
- The system's CVD/delta is a heuristic estimate, not aggressor-tagged tape; "REAL_LIVE" is capture-accepted
  cache freshness, not broker tick time.
- A future intraday SLI can only be validated after multi-session history collection + repaired data quality.

NEXT PHASE: data-collection enablement (intraday volume history, BHAV backfill, ledger/premium-field repairs,
owner decision on intraday sweep semantics), then re-open SLI feasibility. **Not started automatically.**