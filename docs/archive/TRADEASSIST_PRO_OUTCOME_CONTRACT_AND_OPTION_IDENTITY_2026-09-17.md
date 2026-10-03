# TradeAssist Pro — Outcome Contract + Historical Option Identity
**Decision-Sensitive Implementation Phase**

- **Date**: 2026-09-17 (executed 2026-09-18 early IST)
- **Scope**: (1) audit and formalise outcome semantics (`WIN_T1`/`WIN_T2`/`LOSS`/`EXPIRED`, planned vs observed vs actual, P&L provenance); (2) implement capture-time immutable contract identity on the intraday option tape (`OrderFlowBar`, `OISnapshot`).
- **NOT in scope**: SLI, strategy/signal-generation changes, execution changes, threshold/formula/slot changes, historical fabrication, SQLite repair, production-DB changes, autonomous trading.
- **Method**: read-only source/DB inspection for outcomes; minimal capture-path edits for identity; Postgres used as the only schema-validation target. Zero broker calls, zero AI calls, zero real orders, zero git mutation.

---

## 1. Executive Summary

Both authorised areas are addressed without changing any trading behaviour:

1. **Outcome semantics are already authoritative and were preserved unchanged.** A read-only audit of `accounts/models.py`, `accounts/tasks.py`, the 30-day stats queries in `marketdata/views.py`, and the two governing design documents (`TRADEASSIST_PRO_SIGNAL_LOG_PERFORMANCE_SEMANTICS_2026-09-15.md`, `TRADEASSIST_PRO_CANONICAL_IMPLEMENTATION_2026-09-14.md`) shows a single, explicit, consistent contract: `TradeSignal` outcomes are **market-observation** outcomes computed against **planned** levels; broker fills / realized P&L are owned elsewhere (`AutoTrade`, broker, reconciliation, `TradeMemory`). No contradictory or undefined definition was found, so the Phase-2 decision gate resolves to *preserve and document* — no `BLOCKED_NEEDS_DECISION`.

2. **Historical contract identity is now captured.** The two tape producers now persist the exact expiry + instrument key supplied by the canonical cache:
   - `OrderFlowBar` (per side): `expiry` + `instrument_key` (`CE → call_instrument_key`, `PE → put_instrument_key`).
   - `OISnapshot` (dual-sided strike row): `expiry` + newly-added `call_instrument_key` + `put_instrument_key` (owner-approved schema change), because one strike row carries two contracts and a single key would falsely assert identity.
   - Missing provider identity is stored **absent** (`expiry = NULL`, keys = `''`), never derived or fabricated.

Schema change `traps/migrations/0006_oisnapshot_call_put_instrument_keys.py` was generated and validated on PostgreSQL only. Six new identity tests pass on both SQLite and PostgreSQL. The full-suite failure count is unchanged (52), and SQLite remains un-migrated and un-repaired.

---

## 2. Objective & Scope

- **Outcome contract**: establish whether the project already defines, unambiguously, what `WIN_T1`, `WIN_T2`, `LOSS`, `EXPIRED`, and `PENDING` mean; whether planned entry/SL/targets are distinguished from observed quotes and actual fills; and where P&L provenance lives. Implement nothing new unless a gap required it.
- **Option identity**: ensure future `OrderFlowBar` / `OISnapshot` rows carry the exact contract identity (expiry + instrument key) so that captured level crossings (T1/SL evidence) can later be proven same-contract as the signals they are matched to.
- **Hard constraint**: do not alter OI/volume/CVD semantics, source, or values; do not rewrite any historical row; do not migrate or repair SQLite.

---

## 3. Safety Envelope / Method

| Guard | Result |
|---|---|
| REAL_BROKER_CALLS | 0 |
| AI_CALLS | 0 |
| Real orders / cancels / modifies | 0 |
| Strategy / signal-generation changes | NO |
| CE/PE selection, thresholds, formulas, slots | NO |
| Outcome semantics changed | NO (preserved) |
| Historical rows rewritten / recalculated | NO |
| SQLite migrated / repaired | NO |
| Production DB changed | NO |
| Git reset/restore/checkout/clean/stash/revert | NO |
| Git staged / committed | NO |
| Files modified outside authorised scope | NO |

Schema work was performed against the dedicated PostgreSQL validation container (`tradeassist-pg-test`, DB `tradeassist_validation`) only. The `drishi-pg` instance (port 5434) was never touched.

---

## 4. Source Documents & Authoritative Contracts

- `TRADEASSIST_PRO_SIGNAL_LOG_PERFORMANCE_SEMANTICS_2026-09-15.md` — population/denominator contract; `PENDING` excluded; `EXPIRED` retained and not converted to `LOSS`; `NULL`/unknown source is `UNKNOWN_SIGNAL`.
- `TRADEASSIST_PRO_CANONICAL_IMPLEMENTATION_2026-09-14.md` (lines 45–47) — *“Entry, SL, T1, T2, T3, R:R, planned quantity, and planned risk remain planned values. Broker order state, fills, exits, and realized P&L remain owned by AutoTrade, the broker, reconciliation, and TradeMemory.”*
- `TRADEASSIST_PRO_HISTORICAL_DATA_FOUNDATION_2026-09-17.md` — authorises populating `expiry` + `instrument_key` in `cvd_engine.capture_orderflow` and `oi_flow.take_snapshot` (cache already supplies both); measures 100 % of tape rows with absent identity.

---

## 5. Outcome Semantics Audit (Phase 1) — Definitions Found

**Terminal outcome vocabulary** — `accounts/models.py:434-443` (`OUTCOME_CHOICES`): `PENDING` (default), `WIN_T1`, `WIN_T2`, `LOSS`, `EXPIRED`.

**EOD resolver** — `accounts/tasks.py:282-419` (`resolve_signal_outcomes`), using closing spot / B-S price / last cached LTP:
- `WIN_T2` if `close_val >= sig.target2` (`:394-395`)
- `WIN_T1` if `close_val >= sig.target1` (`:396-397`)
- `LOSS` if `close_val <= sig.stop_loss` **or** (`entry_mid > 0` and `close_val < sig.entry_lo`) (`:398-401`), plus the intraday stop-hunt path (`:382-391`)
- `EXPIRED` otherwise — “did not reach T1 and did not trigger the loss boundary within the resolution window” (`:402-403`)
- For `LOSS`, exit is capped at the planned SL: `exit_val = max(close_val, stop_loss)` (`:410-411`); P&L is `(exit_val − entry_mid)/entry_mid` (`:415-419`).

**Intraday resolver** — `accounts/tasks.py:484-619` (`track_live_signal_outcomes`): resolves from live cache LTP vs planned targets (`:555-584`), with an opening-range LOSS suppression (`:568-577`).

**Conclusion**: the outcome contract is **market-observation** — the classification is driven by observed/model premium relative to **planned** entry/SL/targets, and never by a broker fill.

---

## 6. Planned vs Observed vs Actual (Phase 3)

Following what the code actually does (the authoritative contract), not aspirational field names:

| Concept | TradeSignal | AutoTrade | TradeMemory |
|---|---|---|---|
| Planned | `entry_lo/entry_hi`, `stop_loss`, `target1/target2`, planned strike/direction | — | `*_requested` |
| Observed (quote telemetry) | `quote_observed_at`, `quote_age_s`, `quote_source`; `exit_price` is observed/model close or live LTP | `entry_quote_observed_at`, `entry_quote_age_s`, `entry_quote_source`, `entry_quote_provenance` | — |
| Actual execution | **none** (not owned here) | `entry_price`, `exit_price`, `pnl`/`net_pnl`, `status`, `exit_reason`, `paper_trade` | `*_actual`, `exit_price_actual`, `exit_fill_verified`, `net_pnl`/`gross_pnl` |

- `TradeSignal` deliberately holds **no** `actual_fill_*` fields; actual execution is owned by the execution stack (confirmed by the canonical implementation contract).
- The single explicit gap vs the task’s illustrative field names is that `TradeSignal` records quote *telemetry* (`quote_*`) rather than named `observed_entry_quote` / `observed_ltp` fields. That is a naming gap, not a semantic contradiction; no schema change was warranted or approved for it, so it is recorded here as a documented gap.

---

## 7. Population & Denominator Contract (Phase 4) — Unchanged

- Resolved denominator = `WIN_T1 + WIN_T2 + LOSS + EXPIRED`; `PENDING` excluded. Implemented at `marketdata/views.py:4790-4830`, `accounts/decorators.py:102`, `accounts/views.py:1939-1944`, `marketdata/views.py:7379-7386`, `:9895-9899`.
- Win rate = `(WIN_T1 + WIN_T2) / resolved_denominator × 100` (`marketdata/views.py:4830`).
- `EXPIRED` remains in the denominator and is never converted to `LOSS`.
- Population classes (semantics doc): `TREND → CANONICAL_TRADING`; `SCALP`/`VOLPROFILE`/`SMARTMONEY`/`NIGHTPLAN → SUPPORTING_SIGNAL`; `HARMONICS → RESEARCH`; `NULL`/empty/unknown → `UNKNOWN_SIGNAL` (never promoted to `TREND`).
- No code in this phase touches any of the above.

---

## 8. Decision Gate Result (Phase 2)

**Outcome semantics: CLEAR — preserve and document. No `BLOCKED_NEEDS_DECISION`.**

Rationale: both narrative documents and the resolver code agree, with no competing definition found. Per the task rules, when source-of-truth already defines semantics unambiguously, they must be preserved and documented rather than re-implemented — which is what was done. No Signal-Log statistic, WIN/LOSS count, or historical record was modified.

---

## 9. Historical Contract Identity — Design (Phase 5)

- Identity values are read **only** from the canonical cache row produced by `optionchain/upstox.py:419-424` and normalised in `optionchain/data_cache.py:581-605` (`expiry`, `call_instrument_key`, `put_instrument_key`).
- Expiry is converted with the purpose-built canonical helper `optionchain/data_cache.py:275` (`cache_expiry_date`), which reuses `_normalise_expiry` and returns `None` for missing/garbage input → NULL, never fabricated.
- **Side mapping**: `CE → call_instrument_key`, `PE → put_instrument_key`.
- **Dual-sided-row decision**: `OISnapshot` carries both contracts in one row but had a single `instrument_key`. With owner approval, two explicit columns were added (`call_instrument_key`, `put_instrument_key`); the legacy singular `instrument_key` remains for schema backward-compatibility but is left unpopulated by capture.
- No instrument key is constructed, no expiry inferred, no strike mapping guessed, no fallback identifier created.

---

## 10. Implementation — `OrderFlowBar` (`traps/cvd_engine.py`)

- Added `expiry_date = data_cache.cache_expiry_date(row.get("expiry"))` before the per-side loop.
- The side loop now also selects the side's key field (`call_instrument_key` / `put_instrument_key`), and each bar persists `expiry=expiry_date` and `instrument_key=<side key or "">`.
- Guards, dedup, aggression/delta/block logic, provenance `REAL_LIVE`, and synthetic rejection are untouched. Order of writes and values is otherwise identical.

## 11. Implementation — `OISnapshot` (`traps/oi_flow.py`)

- Each `OISnapshot` now persists `expiry=data_cache.cache_expiry_date(row.get("expiry"))`, `call_instrument_key=row.get("call_instrument_key") or ""`, `put_instrument_key=row.get("put_instrument_key") or ""`.
- Legacy `instrument_key` is intentionally not populated (dual-sided row).
- The pre-existing WIP LTP fix (`ce`/`pe` fallback) is preserved. Guards, dedup, provenance, and all OI/volume/IV values are unchanged.

---

## 12. Schema & Migration (`traps/migrations/`)

- `traps/models.py`: added `OISnapshot.call_instrument_key` and `OISnapshot.put_instrument_key` (`CharField(max_length=64, blank=True, default="", db_index=True)`), with a comment documenting the dual-contract rationale.
- Generated `traps/migrations/0006_oisnapshot_call_put_instrument_keys.py` (depends on `0005`), containing exactly the two `AddField` operations.
- `manage.py makemigrations --check --dry-run traps` → *“No changes detected in app 'traps'”* (no drift).
- **SQLite was not migrated**: `showmigrations traps` still reports `0005` and `0006` unapplied. Migration was applied only to the PostgreSQL validation database.

---

## 13. PostgreSQL Validation

- Target: `tradeassist-pg-test` (postgres:14), DB `tradeassist_validation` (the `drishi-pg` instance was untouched).
- `migrate traps` applied `traps.0006_oisnapshot_call_put_instrument_keys` → **OK** (`0005` was already applied there).
- `information_schema.columns` verification:
  - `traps_oisnapshot`: `call_instrument_key` (varchar, NOT NULL), `put_instrument_key` (varchar, NOT NULL), `expiry` (date, nullable), `instrument_key` (varchar, NOT NULL).
  - `traps_orderflowbar`: `expiry` (date), `instrument_key` (varchar).
- The six identity tests were re-run against PostgreSQL and all pass (see §14).

---

## 14. Tests (Phase 8)

New file `tests/test_traps_contract_identity.py` (provider calls patched; no network):

| # | Test | Asserts |
|---|---|---|
| 1 | `test_orderflow_capture_persists_per_side_identity` | `CE→call_instrument_key`, `PE→put_instrument_key`, both carry the expiry |
| 2 | `test_oisnapshot_capture_persists_both_side_keys` | both new key columns + expiry; legacy `instrument_key` stays `''` |
| 3 | `test_capture_parses_canonical_ddmonyyyy_expiry` | `22-SEP-2026` parses correctly |
| 4 | `test_missing_identity_is_stored_absent_not_fabricated` | no provider identity → `expiry=NULL`, keys `''` |
| 5 | `test_synthetic_source_is_rejected_without_identity_rows` | synthetic chain writes nothing (guard intact) |
| 6 | `test_same_minute_dedup_survives_identity_capture` | second same-minute capture writes 0 rows (dedup intact) |

Result: **6 passed on SQLite**, **6 passed on PostgreSQL**.

---

## 15. Regression (Phase 10)

- `manage.py check` → *“System check identified no issues (0 silenced).”*
- `makemigrations --check` → no changes.
- Focused set (`test_traps_contract_identity`, `test_forensic_collection_fixes`, `test_cai_data_collection_foundation`, `test_buyer_setup_contract`, `traps/tests.py`) → 62 passed, 3 failed (see below).
- Full suite (`pytest --ignore=tests/test_upstox_ws_v3_tick_path.py`): **52 failed, 1658 passed** — identical failure count to the prior 52-failure baseline. Failure composition: `test_signal_log_contract` 42, `test_security_phase0` 4, `test_signal_authority_fixes` 2, `test_optionchain_producer_watchdog` 2, warroom 2. **No failure is in a file touched by this task.**
- The 3 focused `traps/tests.py` failures (`OrderflowCaptureTest`) are **pre-existing guard staleness, not regressions**: those tests patch only `data_cache.get` and not the feed-freshness `get_age`, so the guard returns `999 s` (no live cache) and capture is skipped before any identity code runs. They pass inside the full-suite run (ordering populates the freshness cache) and their logic is orthogonal to the new identity fields. Per the task rule, pre-existing failures were not edited to green the suite.

---

## 16. No-Rewrite / Read-Only Verification (Phase 9)

- No data migration, backfill, management command, or ORM write was executed against any historical row.
- No `OISnapshot` / `OrderFlowBar` / `TradeSignal` / `AutoTrade` / `TradeMemory` row was updated or recalculated.
- No Signal-Log statistic, WIN/LOSS count, or resolving outcome was recomputed.
- No historical LTP, fill, or identity value was fabricated.
- The only database write of any kind was the DDL application of migration `0006` to the disposable PostgreSQL validation DB.

---

## 17. Gaps, Decisions, Files Changed, Final Status

**Decisions taken**
- **D1 (owner-approved)**: add `OISnapshot.call_instrument_key` + `put_instrument_key` rather than forcing a dual-sided row into one key. Legacy `instrument_key` retained but not populated by capture.
- **D2**: outcome semantics require no change — they are already authoritative; documented and preserved.

**Documented gaps (no action taken)**
- `TradeSignal` exposes quote *telemetry* (`quote_*`) rather than explicitly named `observed_*` fields; this is the only divergence from the task’s illustrative Phase-3 naming and is not a semantic contradiction.
- `traps/migrations/0005` remains unapplied on the dev SQLite (pre-existing schema drift); reconciliation belongs to the PostgreSQL migration track and was not performed against SQLite here.
- Three stale `traps/tests.py` tests do not patch `get_age`; they fail in isolation under the (pre-existing) freshness guard. Left unmodified per the “fix only regressions” rule.

**Files changed**
- `traps/models.py` (2 new `OISnapshot` fields + rationale comment)
- `traps/cvd_engine.py` (OrderFlowBar identity capture)
- `traps/oi_flow.py` (OISnapshot identity capture)
- `traps/migrations/0006_oisnapshot_call_put_instrument_keys.py` (new)
- `tests/test_traps_contract_identity.py` (new)
- `TRADEASSIST_PRO_OUTCOME_CONTRACT_AND_OPTION_IDENTITY_2026-09-17.md` (this report)

All pre-existing uncommitted WIP in these and all other files was preserved verbatim; nothing was staged or committed.

```
STATUS: OUTCOME_CONTRACT_AND_IDENTITY_COMPLETE
OUTCOME_SEMANTICS: AUTHORITATIVE_PRESERVED (market-observation; planned vs actual ownership documented)
PLANNED_VS_OBSERVED_VS_ACTUAL: DOCUMENTED (TradeSignal=planned+observed telemetry; AutoTrade/TradeMemory=actual)
POPULATION_CONTRACT: UNCHANGED (PENDING excluded; EXPIRED retained; TREND canonical)
DECISION_GATE: CLEAR — no BLOCKED_NEEDS_DECISION
ORDERFLOWBAR_IDENTITY: IMPLEMENTED (expiry + per-side instrument_key)
OISNAPSHOT_IDENTITY: IMPLEMENTED (expiry + call/put instrument_key via migration 0006)
ABSENT_IDENTITY_POLICY: NULL/empty — never fabricated
POSTGRESQL_VALIDATION: PASSED (0006 applied to tradeassist_validation; columns verified; 6/6 tests)
SQLITE_MIGRATED: NO (0005/0006 still unapplied)
HISTORICAL_ROWS_REWRITTEN: NO
SIGNAL_LOG_STATS_RECALCULATED: NO
REAL_BROKER_CALLS: 0
AI_CALLS: 0
STRATEGY_CHANGED: NO
EXECUTION_CHANGED: NO
SLI_IMPLEMENTED: NO
NEW_TESTS: 6 PASSED (SQLite + PostgreSQL)
FULL_SUITE: 52 failed / 1658 passed (failure count unchanged from baseline; no failure in touched files)
FILES_CHANGED: 6 (5 code/test/migration + this report)
GIT_STAGED: NO
GIT_COMMITTED: NO
BLOCKERS: none
NEEDS_DECISION: none
NEXT_PHASE: restart capture producers with the identity fix active; verify live rows carry expiry + per-side keys
            on the next trading session; then re-run multi-session research-dataset readiness
```

> STOP — outcome contract preserved/documented and option identity implemented + Postgres-validated. No further autonomous changes.
