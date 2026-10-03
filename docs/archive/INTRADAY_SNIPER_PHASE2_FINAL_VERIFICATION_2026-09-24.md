# Intraday Sniper — Phase 2 Final Verification (2026-09-24)

**Task:** apply the three Phase-2 documentation corrections, then final read-only
verification of the Intraday Sniper implementation and documentation.

> Determined by evidence, not by passing tests. Trigger/exit/expiry/strike rules
> remain unsupported by the workbook and therefore **block production strategy
> validation and execution**.

---

## 1. Scope

Documentation correction + verification only. No implementation behavior changed in
this task (the single `age_s=0` engine fix predates this task; it was applied and
tested during the Phase-2 audit). No commits, no migration, no git destructive ops.
All pre-existing WIP (large `git status --short` surface, incl.
`fastapi_app/main.py` and `frontend/src/pages/SniperPage.tsx`) preserved untouched.

## 2. Files Inspected

| File | Relevance |
|---|---|
| `INTRADAY_SNIPER_IMPLEMENTATION_REPORT_2026-09-24.md` | Phase-1 report — 3 corrections applied |
| `INTRADAY_SNIPER_STRATEGY_SPEC_2026-09-24.md` | spec — already source-correct (no edits needed) |
| `INTRADAY_SNIPER_PHASE2_RULE_AUDIT_2026-09-24.md` | Phase-2 audit — §15 corrections queue updated to APPLIED |
| `sniper/intraday/engine.py` | orchestrator + freshness + focus |
| `sniper/intraday/calculator.py` | formulas + IV gates + strikes |
| `sniper/intraday/candle.py` | first-5m candle |
| `sniper/intraday/spec.py` | constants + unresolved registry + provisional config |
| `sniper/intraday/state_machine.py` | states, RULE_UNRESOLVED default |
| `sniper/intraday/replay.py` | deterministic, no-look-ahead replay |
| `sniper/views.py`, `sniper/urls.py`, `sniper/tasks.py` | wiring (incl. legacy dashboard separation) |
| `fastapi_app/main.py`, `fastapi_app/routers/sniper.py` | FastAPI endpoint registration |
| `frontend/src/pages/SniperPage.tsx` | React card + UI quirk |
| `traps/intraday_data.py` | live 1-minute candle source (Upstox) |
| `tests/test_intraday_sniper.py` | test suite (30) |

## 3. Documentation Corrections Applied

All three mandated corrections applied to `INTRADAY_SNIPER_IMPLEMENTATION_REPORT_2026-09-24.md`:

- **CORRECTION #1 (base formula).** §1 "Locked formulas" now reads
  `CE base = average + CE_intrinsic` and `PE base = average + PE_intrinsic`
  (was `CE_premium + CE_intrinsic` / `PE_premium + PE_intrinsic`). Workbook cells
  cited: `L18 = L15+L16` (155), `L23 = L21+L15` (195). No base is described as
  individual premium ± intrinsic.
- **CORRECTION #2 (entry rule).** The unsourced
  "Entry: first valid intraday level below the CE/PE base (enter at that level)" line
  was removed and replaced with
  `Entry/trigger timing/operator: UNRESOLVED — NO AUTHORITATIVE SOURCE`,
  with explicit wording that the workbook does not establish `<` vs `<=`, evaluation
  timing, cross/touch/close-through, first-qualifying-level mandatory, or
  focus-vs-level priority. No operator was chosen.
- **CORRECTION #3 (correction note).** A Phase-2 documentation correction note was
  added to the report header stating that the forensic audit identified (1) the
  incorrect base-formula description and (2) the unsupported entry-rule description,
  and that the Phase-2 audit supersedes them. Historical results were not rewritten.

Additional doc-consistency fixes in the same report (all flagged/labelled, no code):
- Focus-rule tie-break ("both → PE wins") explicitly labelled **provisional ONLY**,
  OFF-by-default, `UNRESOLVED — NO AUTHORITATIVE SOURCE` (both/neither).
- Line claiming constants `FOCUS_CE_RULE_LABEL`,`FOCUS_PE_RULE_LABEL`,`FOCUS_TIEBREAK_LABEL`
  mirror workbook text corrected — `FOCUS_TIEBREAK_LABEL` does not exist; the tie-break
  is an inline provisional string in `engine._provisional_focus`.
- Architecture line claiming a "wheel window (23100±200)" in `spec.py` corrected — no
  such window exists; only the workbook's golden-row manual strikes show ±200.
- §3 `TRIGGER_OPERATOR "currently <="` corrected to `provisional config currently "<"`
  (matches `spec.PROVISIONAL_TRIGGER_CONFIG["comparison"] = "<"`).
- Test-count references updated 28 → 30 (2 legitimately added regression tests).

`INTRADAY_SNIPER_PHASE2_RULE_AUDIT_2026-09-24.md` §15 corrections queue: items 1–2
marked **APPLIED 2026-09-24**; item 3 (spec.py provisional `5m_candle_close` object
conflict) left open — code deliberately not altered (no unapproved implementation
change).

## 4. Workbook Formula Verification

`calculate_sniper_levels(23130, 23100, 23200, 152, 98, 50)` reproduces exactly:

| Value | Expected | Actual |
|---|---|---|
| CE intrinsic | 30 | 30 |
| PE intrinsic | 70 | 70 |
| combined | 250 | 250 |
| average | 125 | 125.0 |
| CE base / levels | 155 → [105,155,205] | 155.0 [105.0,155.0,205.0] |
| PE base / levels | 195 → [145,195,245] | 195.0 [145.0,195.0,245.0] |
| IV gates | CE pass, PE fail | ce_iv_ok=True, pe_iv_ok=False |

**VERIFIED — SOURCE-BACKED** (workbook cells: S5 `=R4-R5`, T5 `=R6-R4`, L14 `=L13+M13`,
L15 `=L14/2`, L18 `=L15+L16`, L17/L19 `=L18∓50`, L23 `=L21+L15`, L22/L24 `=L23∓50`).

## 5. Calculator Verification

```python
average  = (ce_premium + pe_premium) / 2        # calculator.py:120, workbook L14/2
ce_base  = average + ce_intrinsic               # calculator.py:121, workbook L15+L16
pe_base  = average + pe_intrinsic               # calculator.py:122, workbook L21+L15
ce_levels/pe_levels = base ± strike_step        # calculator.py:125-134, workbook ∓50
```
**VERIFIED — IMPLEMENTATION BEHAVIOR** (and it matches the workbook; no code changed).

## 6. Freshness / Stale-Data Verification

- `engine.py:198-204` explicit `None`-check: `_age_s` obtained via
  `live_cached.get("_age_s")`, `float(_age_s) if _age_s is not None else 999.0`;
  `0.0` freshness is accepted, missing → refused as stale. Same in the live-display
  path (`engine.py:268-273`).
- Regression tests `test_zero_age_is_fresh_not_stale`, `test_missing_age_treated_stale`
  pass (`-k "age or stale"` → 3 passed).
**VERIFIED — IMPLEMENTATION BEHAVIOR** (age_s=0 fix intact).

## 7. Historical Replay Verification

Re-ran `/tmp/opencode/sniper_replay_historical.py` (real `MarketRecord` 5m bar +
real `OISnapshot` LTP series, 5 NIFTY sessions):

- Real market data only; no synthetic prices; no future information leakage
  (each evaluation reads only its own timestamp's snapshot; reference locked at the
  first finalised 09:20 IST evaluation).
- First-5-minute-candle handling deterministic (5m-bar splat adapter re-aggregates to
  the identical OHLC; declared engineering adapter, not committed).
- Stale/missing LTP → `DATA_UNAVAILABLE` (09-17: real missing LTP → refused, no guess).
- All sessions: `LEVELS_CALCULATED`, `signal=None`, `RULE_UNRESOLVED`;
  unresolved trigger rules did not magically resolve.
**VERIFIED — IMPLEMENTATION BEHAVIOR.**

**REPLAY LIMITATION (required statement):**
Formula/level calculation can be validated, but actual production trigger behavior
cannot be validated until authoritative trigger semantics (operator, timing, object,
confirmation, reversal, both/neither) are supplied by the strategy owner.

## 8. Signal-Card Verification

Server card (`sniper/templates/sniper/intraday_sniper_card.html`): reference candle,
current state, provisional focus chips, IV chips (strict `>` matching "more that"),
levels, trigger reason, signal + explicit `signal_status`, freshness chip, unresolved
rules block. No actionable BUY rendered; default pill `WAIT · RULE UNRESOLVED` /
`✕ DATA UNAVAILABLE`. **VERIFIED — IMPLEMENTATION BEHAVIOR.**

## 9. React UI Quirk Status

`frontend/src/pages/SniperPage.tsx:26` — `const sig = data?.signal` from global
`useRealtime()`. The two top cards **"Entry Zones" (lines 55–68)** and
**"Safety Filters" (lines 70–86)** consume that global signal (`sig.entry_lo`,
`sig.entry_hi`, `sig.entry_window`, `sig.entry_state`, `sig.safety_blockers`);
the **Intraday Sniper card (lines 89–150)** correctly consumes the sniper-specific
`isp` payload.

**UI QUIRK — VERIFIED (still present).** Not fixed in this task (per instructions).
The affected cards show the global realtime signal rather than the sniper-specific
signal payload, which can read differing content on `RULE_UNRESOLVED` days.

## 10. Resolved Rules

Only the workbook can resolve rules. Confirmed sourced (already implemented):

- **Underlying = NIFTY** (`H3` label); `documented_underlying_only` for others.
- **Reference candle = first 5-minute NIFTY candle, 09:15–09:20 IST** (`H3` + bars).
- **Strike example (single row)** — CE = floor(spot/step); PE = ceil(spot/step)+step
  (pins the golden row only; generality UNRESOLVED).
- **Intrinsic / combined / average** (`S5`,`T5`,`L14`,`L15`).
- **CE/PE base = average + intrinsic** (`L18`,`L23`) — corrected in docs.
- **Levels = base ± 50** (`L17/L19/L22/L24`; step 50 = NIFTY).
- **IV gates CE > 20 / PE > 100** (`S3`,`T3` labels; values as written).
- **Focus-CE rule**: PE LTP < average (`R13`+"IF PE ITM close below", `R14 =L15`).
- **Focus-PE rule**: CE LTP < first-5m CE premium (`R17`,`R18 =L13`).
- **Freshness/stale, no-synthetic, reference idempotence, state machine** (engineering).

## 11. Unresolved Rules (12 — all remain expressly unresolved)

All six mandated questions: **UNRESOLVED — NO AUTHORITATIVE SOURCE**

1. **Trigger operator** (`TRIGGER_OPERATOR`) — `<` vs `<=`; workbook has no operator cell.
2. **Trigger timing** (`TRIGGER_OBJECT`, `TRIGGER_TIMEFRAME`) — tick/LTP-touch/bar close;
   the "close below" text is ambiguous; provisional config compares LTP, not the 5m close.
3. **Exit logic** (`EXIT_SL_TARGET`) — SL/T1/T2/exit timing; "PE Targets"/"CE Targets"
   labels carry no values or formulas.
4. **Expiry policy** (`EXPIRY_RESTRICTION`) — expiry-day vs any day; no expiry cells.
5. **Strike-distance generality** (`STRIKE_DISTANCE`) — whether the golden ±200 / 50-step
   relationship is universal, or "first strike above spot"; only one manual-entry example.
6. **Historical 1-minute data** — no 1m `MarketRecord` bars exist; replay uses a declared
   5m-splat adapter; trustworthy replay of the actual trigger behavior is not possible yet.

Also preserved (unchanged registry): `TRIGGER_CONFIRMATION`, `TRIGGER_VALIDITY_AFTER_CROSS`,
`TRIGGER_REVERSAL`, `TRIGGER_BOTH` (both→PE-wins is **provisional, OFF, arbitrary** — not
resolved), `TRIGGER_NEITHER`, `IV_CHECK_GATE_ROLE` (thresholds pinned; gating role
unresolved).

The 20/100 and focus thresholds clarify: values are **explicit in the labels** but remain
**example-row** in provenance (audit §6 warning) — do not over-generalise.

## 12. Tests Executed / Results

| Check | Result |
|---|---|
| `venv/bin/python manage.py check` | no issues (clean) |
| `venv/bin/python -m pytest tests/test_intraday_sniper.py -q` | **30 passed** (28 Phase-1 + 2 legit audit regression tests) |
| `-k "age or stale"` | 3 passed (freshness regression) |
| `venv/bin/python -m pytest tests/test_strike_calculator.py tests/test_expiry_calendar.py -q` | 41 passed (no regressions) |
| Golden calc script | all 13 values exact |
| `/tmp/opencode/sniper_replay_historical.py` | 5 sessions, no-look-ahead intact, no fabrication |

Actual count is reported (30), not forced "30/30".

## 13. Unrelated Failures

- Known pre-existing: `tests/test_upstox_ws_v3_tick_path.py` fails collection with
  `ModuleNotFoundError: No module named 'upstox_client'` — present before and unrelated
  to this task. Classified **OUT OF SCOPE**, not fixed.

## 14. Safety / Execution Isolation Verification

- Signal-only: no order placement, no broker/autotrade/execution code reached.
- `fastapi_app/main.py` registers only read-only `sniper.router`
  (`GET /api/v2/sniper/intraday/{index}` → `compute_intraday_sniper`, no execution path).
- `sniper/tasks.py::intraday_refresh` computes + persists reference snapshots only.
- **Boundary note:** `sniper/views.py` `compute_sniper_for_index` /
  `fetch_option_chain_for_sniper` (synthetic Black-Scholes) and its
  `SniperTrade` SL/T1/T2 rows are the **legacy** sniper dashboard — a separate feature,
  not the Intraday Sniper strategy. The Intraday Sniper engine never calls them.
- No `accounts/signal_engine.py`, autotrade, broker, or order API modified. No commits.
**VERIFIED — implementation stays signal-only.**

## 15. Final Implementation Status

**READY FOR LIMITED USE AS A READ-ONLY LEVEL/DISPLAY TOOL — NOT READY FOR STRATEGY
VALIDATION OR EXECUTION.**

- Level mathematics, IV gates, focus thresholds: source-faithful and verified.
- Signal output: `None` / `RULE_UNRESOLVED` by default; honest `DATA_UNAVAILABLE`.
- Documentation: corrected and consistent with the Phase-2 audit.
- Tests: 30/30 + Django checks green.

## 16. Exact Next Blocker

The **source-authority quorum** for trigger semantics is unmet. Before strategy
validation or any execution wiring can proceed, the strategy owner must supply
authoritative answers to the six §11 questions — at minimum the focus-trigger operator
and timing (1–2), exit/SL/target rules (3), and expiry policy (4). Until then:
`REPLAY LIMITATION` applies to production trigger behavior, and the engine correctly
refuses to emit a signal or claim profitability. The legacy-vs-intraday `sniper/views.py`
boundary and the React "Entry Zones"/"Safety Filters" UI quirk should also be addressed
in a follow-up (UI quirk is documentation-only for now — **UI QUIRK — VERIFIED**).