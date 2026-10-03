# TradeAssist Pro — SLI Feasibility Audit
**Date:** 2026-09-17
**Scope:** Read-only repository + data feasibility audit for Stop-Liquidity Intelligence (SLI)
**Method:** Source discovery, model inspection, live data-volume/provenance queries (read-only), read-only historical validation prototype.
**Safety status:** No files modified except this report. No DB writes. No broker calls. No migrations.

---

## 1. Executive Summary

TradeAssist Pro already contains a mature, provenance-enforced realtime intelligence stack
(OrderFlowBar, OISnapshot, CVD engine, OI-flow, CaptureSession ledger, HistoricalMarketState,
TradeMemory, Trap Intelligence, AI Gateway). For **today's** session (2026-09-17) there is a
complete `REAL_LIVE`-tagged 1-minute option tape, five-minute OI snapshots, and minute MarketState.

However, the audit establishes a decisive data-depth asymmetry:

| Dataset class | Depth | Relevance to SLI |
|---|---|---|
| NIFTY **daily** OHLC (MarketRecord) | 2011-09-12 → 2026-09-17 (3,684 rows, full volume) | Deep; allows only **daily-frequency** price-structure zones/sweeps |
| BANKNIFTY / SENSEX **daily** | 2026-09-02 → today (10-11 rows) | Negligible |
| Intraday price 2m/5m/30m/1h (all indices) | 2026-09-09 → today (~1 week), **zero volume** on intraday | Insufficient for intraday session/zone validation |
| OrderFlowBar (order flow) | 2026-09-17 only (41,752 rows) | One session only; no historical order-flow |
| OISnapshot (option OI/volume) | 2026-09-17 only (32,658 rows) | One session only; no historical option OI |
| HistoricalOptionSnapshot (BHAV) | 2026-09-16 only (2,621 rows, NIFTY/BANKNIFTY) | BHAV pipeline not historically populated |
| HistoricalMarketState | 2026-09-17 only (1,128 rows) | One session only |
| TradeSignal / TradeMemory | 2026-09-17 only | One session; supporting engines dominate |

**Verdict (Phase 1 outcome):** The novel, additive SLI capability — *intraday* sweep detection,
rejection/acceptance classification backed by order-flow and option-OI evidence that can be
**historically validated** — is **not supportable by current data**. The only deep historical dataset
(daily price structure) supports only the daily-frequency sweep semantics that Trap Intelligence
already implements, and a read-only validation prototype on that dataset shows **no measurable
information value** beyond long-run baseline drift.

**Final SLI gate: SLI_NOT_JUSTIFIED_BY_CURRENT_DATA.** See final report for full detail.

---

## 2. Repository Discovery (Phase 0) — Components Identified

All numbered items from the prompt were located. Nothing was modified.

| # | Component | Location | Status |
|---|---|---|---|
| 1 | MarketState producers/consumers | `mbie/models.py:HistoricalMarketState`; `mbie/schemas.py:MarketState`; `mbie/services.py` | Implemented; 1,128 rows (today only) |
| 2 | OrderFlowBar producers/consumers | `traps/models.py:OrderFlowBar` (41,752 rows); producer `traps/cvd_engine.py:capture_orderflow` | Implemented; today only |
| 3 | OISnapshot producers/consumers | `traps/models.py:OISnapshot` (32,658 rows); producer `traps/oi_flow.py:take_snapshot` | Implemented; today only |
| 4 | optionchain.data_cache | `optionchain/data_cache.py`; get via `optionchain.data_cache.get(index)` | Implemented |
| 5 | Live tick pipeline | Upstox WS v3 (`optionchain/upstox.py`), cache keys `liveprice:*`; FastAPI stream `/ws/stream/{index}` | Implemented; WS repeated stall events logged 2026-09-17 |
| 6 | Redis live state | Django `cache`; redis host 6379 | Functional |
| 7 | CVD implementation | `traps/cvd_engine.py` (`get_cvd`, `get_orderflow_dashboard`) | Implemented; delta/CVD is **heuristic estimate** (LTP-vs-bid/ask + cumulative-volume diff), **not** exchange aggressor tape |
| 8 | OI-flow implementation | `traps/oi_flow.py:get_oi_flow` (per-strike deltas, institutional signals, -100..+100) | Implemented; 5-min snapshots |
| 9 | PCR implementation | canonical `mbie/pcr.py:compute_pcr`; upstox.py/angelone.py/services.py callers | Canonical wired for live path (2dp); backtest engine intentionally separate |
| 10 | IV / Greeks data | OISnapshot `call_iv/put_iv`; `ImpliedVolatilityData` (1 row); GEX in `traps/cvd_engine.py:get_gex` | Today only; IV history absent |
| 11 | Volume sources | OISnapshot `call_volume/put_volume`; OrderFlowBar `volume`; **MarketRecord intraday volume = NULL** | Option volume today-only; index intraday volume absent |
| 12 | Bid/ask sources | OrderFlowBar `bid/ask/spread`; OISnapshot `call_bid/.../put_ask` | Today only; OI LTP columns broken (forensic) |
| 13 | Futures data | `autotrade/futures_*` are order records only | **No futures market data** |
| 14 | MarketRecord | `marketdata/models.py:MarketRecord` OHLC+FII+DII/PCR/volume | NIFTY daily 2011-2026 deep; intraday ~1 week; DII/FII/PCR columns largely defaults |
| 15 | HistoricalOptionSnapshot | `marketdata/models.py:HistoricalOptionSnapshot` | 2026-09-16 only; BHAV download not historically populated |
| 16 | TradeMemory | `mbie/trade_memory/models.py:TradeMemory` | 23 rows; today only; deterministic broker-confirmed trades |
| 17 | TradeSignal | `accounts/models.py:TradeSignal` | 33 rows; today only; outcomes EXPIRED/LOSS/WIN_T1/WIN_T2/PENDING; strategy_source TREND/SCALP/SMARTMONEY/VOLPROFILE/NIGHTPLAN |
| 18 | buyer_setup | `marketdata/buyer_setup.py:build_buyer_setup` | Canonical adaptor; identity + provenance preserved |
| 19 | Master signal engine | `marketdata/master_signal_engine.py:compute_master_signal` (23 weighted sub-signals); `accounts/signal_engine_v2.py` (Celery) | Canonical TREND authority |
| 20 | Trap Intelligence | `traps/detector.py` (12+ trap types incl. LIQUIDITY_SWEEP_HIGH/LOW), `traps/signal_composer.py`, `traps/big_move_scanner.py`, `mbie/traps/{models,services}.py` (TrapEpisode) | Daily-candle sweep detection exists (see §5) |
| 21 | Historical Market Memory | `mbie/models.py:HistoricalMarketState` (+temporal detectors) | Today only |
| 22 | AI Gateway | `mbie/ai/gateway.py:AIGateway` (circuit breaker, timeout, structured output, fail-open) | Implemented; advisory-only |
| 23 | LangGraph | `mbie/langgraph_orchestration/graph.py` (1,053 lines), not HTTP-exposed | WIP, internal only |
| 24 | Existing tests | `tests/` (42 files, ~1,630/1,639 passing; 9 pre-existing AI-mock failures) | No SLI/liquidity-sweep tests exist; `traps/tests.py` has 7 capture-flow tests |
| 25 | Signal-quality gates | `marketdata/signal_quality_gate.py` (LLM veto), `marketdata/signal_guard.py` (10 FIXes) | View path only; not on Celery/autotrade path |
| 26 | Provenance/data-quality | `traps/models.py:PROVENANCE_VALUES` (9-value closed set); write-time synthetic rejection; producer freshness ceiling `OPTION_TAPE_MAX_FEED_AGE_SECONDS`; autoquote safety gate | Strong; enforced at capture + model |

---

## 3. Data Provenance / Freshness Inventory (Phase 1D)

For each SLI-relevant source, classification and today's measured volume:

| Source | Provenance (stored) | Freshness semantics | Historical availability |
|---|---|---|---|
| OrderFlowBar | `REAL_LIVE` (all 41,752 rows) | "REAL_LIVE" = provider-cache accepted by capture; **not** broker tick timestamp (forensic §14) | Today only |
| OISnapshot | `REAL_LIVE` (all 32,658 rows) | Same as above; **CE/PE LTP fields broken** and excluded from premium analysis (forensic §14) | Today only |
| HistoricalMarketState | FieldMeta in `state_json` | `persisted_at` granularity; freshness semantics were an audit P-item | Today only |
| MarketRecord 1d | no provenance field | `date`-based | NIFTY 2011-2026 (deep, full volume), others shallow |
| MarketRecord intraday | no provenance field | `hour`-based | ~1 week; **volume NULL on all intraday rows** |
| HistoricalOptionSnapshot | `HISTORICAL` implied (BHAV) | date-based | 2026-09-16 only |
| CaptureSession ledger | status COMPLETE/PARTIAL/MISSING | expected-vs-observed from canonical calendar | Today only; all 3 PARTIAL; **timezone bug** (+05:53 vs +05:30 in ledger labels; forensic §15) |
| TradeSignal/TradeMemory | provenance-aware | generated_at/created_at | Today only |
| CVD / delta / GEX | derived (ESTIMATED-class) | from live tape lags | Not historical |

**Data-quality defects that materially affect SLI measurement (from forensic audit 2026-09-17):**
1. **Quote freshness defects** — feed repeatedly 999s stale (>180s ceiling) 09:48-09:49, 10:08-10:12; capture skipped accordingly. WS heartbeat failures all session (376 logged). Intraday SLI measurement on today's tape is therefore partially gapped.
2. **Incomplete contract identity** — pre-forensic OrderFlowBar/OISnapshot lacked `expiry`/`instrument_key`; the forensic audit rebuilt these. Signal log entries still show "partial identity" for captured levels.
3. **OISnapshot CE/PE LTP field mismatch** — OI LTP columns broken; excluded from premium analysis.
4. **Timestamp/coverage defects** — capture ledger declares 375 expected vs 376 actual labels; shifted +05:53 timezone offset.
5. **Stale resolver behaviour**, **feed/WS reliability**, **CVD=estimate** (LTP-vs-bid/ask heuristic), **SQLite `database is locked`** (37 logged incidents), **prior SQLite corruption** (unrepaired by design).

Per the prompt: these do not get repaired in this task; any one of freshness/tape-gap/CVD-estimate semantics materially invalidates *intraday* sweep measurement, which is why intraday SLI is **not measured** here rather than being measured on invalid data.

---

## 4. Zone-Feasibility Matrix (Phase 2)

| Candidate zone | Source | Reconstructable now? | Historical avail. | Limitations |
|---|---|---|---|---|
| Previous day high/low | MarketRecord 1d | Yes (all indices, NIFTY deep) | Yes (NIFTY) | Daily resolution only |
| Session high/low / opening range | MarketRecord 2m/5m | Yes intraday @ ~1 week | **No** | Cannot validate historically |
| Swing high/low | NIFTY 1d | Yes | Yes | Daily only |
| Equal highs / equal lows | NIFTY 1d (tolerance method exists) | Yes | Yes | Semantics already used by traps.detector |
| Repeated rejection levels | NIFTY 1d | Yes | Yes | Daily close-based |
| Option OI concentration | OISnapshot today; HistoricalOptionSnapshot BHAV | Today only | **No** (BHAV empty) | Chg-in-OI present 2026-09-16 only |
| Option volume concentration | OISnapshot today | Today only | **No** | — |
| VWAP | not stored as authoritative | No (would be derived) | — | Not authoritative in repo today |
| Multi-TF structure | MarketRecord 1d+intraday | Partial | No for intraday | — |

Only **NIFTY daily price-structure zones** (PDH/PDL, equal-high/low, swing levels) are genuinely
reconstructable and historically available. No zone is called an "institutional stop"; the documented
term is **PROBABLE_LIQUIDITY_ZONE** and only when supported.

---

## 5. Sweep & Rejection Semantics (Phases 3-4)

**Authoritative daily semantics EXIST in the repo and must be reused, not reinvented** —
`traps/detector.py` (LIQUIDITY_SWEEP_HIGH/LOW):
- tolerance = `avg_range * 0.15` (15% of rolling average daily range)
- ≥ 2 equal highs/lows within last 5 sessions
- confirmation: today's high pierces level AND today's close returns inside → sweep registered
- fixed score 68; feeds master engine via `_build_trap_detection_signal`.

Rejection v acceptance at **daily** close is thereby authoritatively defined.
**Intraday** sweep/confirmation thresholds do NOT exist anywhere → any intraday version would be a
**NEEDS_VALIDATED_RULE** (cannot be invented per prompt). Since no intraday history exists to validate such a rule, intraday SLI stops at a requirement, not an implementation.

---

## 6. Read-Only Historical Validation Prototype (Phase 6, mandatory)

Run on the **only** deep dataset (NIFTY daily 2011-2026, 3,673 usable days). Detection used only
information available at day-t close; outcomes observed day t+1 and t+3 (no look-ahead; detection and
outcome time separated).

Method (mirrors existing traps.detector semantics; no invented thresholds):
- zones = PDH, PDL, EQ_HIGH (≥2 touches within 15% of avg 5-day range), EQ_LOW
- sweep = today's high > zone (high-side) or low < zone (low-side)
- rejected = price closed back inside; accepted = closed beyond zone

**Measured results (n = 9,271 zones, 4,277 sweeps):**

| Population | n | fwd3 mean | fwd3 pos% |
|---|---|---|---|
| REJECTED sweeps | 1,812 | +0.106% | 54.0% |
| ACCEPTED sweeps | 2,465 | +0.140% | 55.2% |
| **Baseline (all days)** | 3,674 | **+0.140%** | **55.3%** |

**Derived measurement / observed fact:** At daily frequency, accepted-sweep forward returns are
statistically indistinguishable from the all-day baseline (55.2% vs 55.3%; means equal). Rejected
sweeps are *below* baseline. The simple daily sweep/rejection classification carries **no measurable
independent information** beyond long-run drift over 15 years of NIFTY data.

Caveat: this is a single formulation on one index; the goal is not to tune it. Per the prompt, a
single bucketed sub-result (e.g., EQ_LOW rejected, n=88, +0.359%) is **not pursued** to avoid optimizing
to historical noise. And critically: the daily-level sweep is **already implemented** in Trap
Intelligence, so even an edge there would be redundant — not an additive SLI layer.

---

## 7. Look-Ahead Audit (Phase 7)

- Prototype uses only bars ≤ day t for zone definition and sweep detection; outcome uses t+1..t+3. No
  future candles/highs/lows/OI used. ✔
- **Blocked path:** retroactive *intraday* "session high/low" reconstruction is impossible — intraday
  data exists for only ~1 week, so any attempt at intraday historical SLI would either fabricate data
  or leak. Not attempted.

---

## 8. Relationship to Existing Systems (Phases 8, 15)

- **Trap Intelligence already covers daily liquidity sweep** (LIQUIDITY_SWEEP_HIGH/LOW) and feeds the
  master engine (`_W["trap"] = 6`, `_build_trap_detection_signal`). Building daily-level SLI would
  create a second competing engine = explicitly forbidden. ✔ No duplication created.
- **TREND authority** (accounts signal engine → TradeSignal → buyer_setup → guarded execution) is
  preserved. SLI was not wired anywhere. ✔
- **AI Gateway / LangGraph** are advisory-only; SLI (had it been justified) would feed advisory
  evidence only, never orders. No boundary changed. ✔
- **TradeMemory** is the deterministic execution record; per prompt, unmodified. ✔

---

## 9. Feasibility Decision

| Criterion | Result |
|---|---|
| Intraday order-flow / option-OI historical validation | **Impossible** (no history) |
| Daily price-structure validation | Performed; **no information value** measured |
| Existing coverage of daily sweeps | Already in Trap Intelligence (reuse, don't duplicate) |
| Data-quality defects relevant to intraday SLI | Present (freshness, CVD estimate, broken OI LTP, timezone) |

→ **CASE A — SLI_NOT_JUSTIFIED_BY_CURRENT_DATA.**
No production SLI, no shadow engine, no DB writes, no code changes made.

---

## 10. Files Modified

- `TRADEASSIST_PRO_SLI_FEASIBILITY_AUDIT_2026-09-17.md` (this report, new documentation only)

All application code untouched. Existing WIP preserved. PostgreSQL migration WIP untouched.
REAL_BROKER_CALLS = 0. Database writes = 0. No destructive Git commands; nothing staged; nothing committed.