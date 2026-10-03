# Phase 4A — Final Report: Close P1-b CopyTrade Live-Exit Safety

**Date:** 2026-09-08
**Scope:** Single finding P1-b from the master audit — the copytrade **live exit** path submitted a real-money market SELL and booked simulated output (P&L from signal targets / SL / entry_lo) with **no** execution-safety stack.
**Outcome:** Live exits now run the full fail-closed gate stack; fill facts and P&L are booked only from broker-confirmed data. 13 new tests added; full suite passes.

---

## A. Execution path before

`copytrade/tasks.py` `resolve_copied_trades()` (pre-change):

1. Query open `CopiedTrade` rows; join matching resolved `TradeSignal`.
2. Compute an `exit_price` from the **signal outcome** (`WIN_T1 → target1`, `WIN_T2 → target2`, `LOSS → stop_loss`, `EXPIRED → exit_price or entry_lo`).
3. **Directly** `get_broker_adapter(follower_profile)` → `adapter.place_market_sell(instrument_key, qty)` — no auth re-check, no execution guard, no live-readiness, no context validation, no fresh-quote check, no idempotency.
4. Book `ct.exit_price = <simulated>`, `ct.pnl/pnl_pct` from that price, `ct.status`, `ct.closed_at`; add pnl to `subscription.realised_pnl`.
5. **Paper and live trades were treated identically** — live exited at a fabricated price regardless of actual broker fill, and a submission failure still "resolved" the row.

P1-b consequence: real-money order + fabricated P&L + no safety gates on the exit side.

## B. Execution path after

`resolve_copied_trades()` now branches on `ct.paper_trade`:

- **LIVE** (`not ct.paper_trade`):
  1. If `exit_execution_state == "FILLED"` from a prior run and broker facts intact → finalise from **actuals** (fill price × actual qty), status → closed/stopped_out/expired, `realised_pnl` updated. If FILLED but facts missing → downgraded to `UNKNOWN`, stays open.
  2. If `PARTIALLY_FILLED` → stays open; note appended; remainder eligible later.
  3. Otherwise → `_submit_live_copytrade_exit(ct)` (see D). On a returned order id → compute `qty = ct.lots × get_index_config(index)["lot_size"]` → `_confirm_live_copytrade_exit(ct, qty)`.
  4. **Only** when confirmation returns `FILLED` is the row resolved with actual P&L. `PARTIALLY_FILLED`/`REJECTED`/`UNKNOWN`/`FAILED` leave the row **open** with an observable `resolution_note` — never falsely resolved, never simulated P&L.
- **PAPER** (unchanged simulated semantics): `exit_price` from signal map, P&L booked, status set — but now explicitly labelled `exit_execution_state="FILLED"` with `exit_fill_verified=False` and note `"paper simulated exit (no broker)"` so provenance is unambiguous.

## C. Safety gates now enforced (live exits)

`_submit_live_copytrade_exit` runs in order; every failure is fail-closed (`return ""` + observable state):

1. **Auth** — follower `autotrade_profile` exists + `is_connected`.
2. **Execution guard** — `execution_guard.pre_trade_gate(index, paper_trade=False)`: WS/chain freshness, circuit breakers, synthetic-chain rejection.
3. **Live readiness** — `live_readiness(user, profile)` + `notify_not_ready`: subscription, risk agreement, broker token, kill-switch.
4. **Context sanity** — `quote_gate.validate_execution_context(instrument_key, index, strike, direction)`.
5. **Trusted fresh quote** — `quote_gate.get_live_quote(instrument_key, index)`: rejects synthetic/stale(>120s)/missing/untrusted-provenance/wrong-index quotes.
6. **Idempotency** — `claim_idempotency(str(follower.id), "COPYEXIT:{ct.id}:filled{exit_fill_qty_actual or 0}")`: the filled-qty suffix allows a partial-fill **remainder** to exit later while blocking duplicate submission of the same leg (repeated Celery run, duplicate signal resolve, worker restart, duplicate broker event).
7. **Broker submission** — `get_broker_adapter(profile).place_market_sell(instrument_key, qty)`.
8. **Fill confirmation** — `order_fill_verifier.verify_fill` via `UpstoxOrderService.get_order_status` (Upstox only; other brokers → `UNKNOWN`, never fabricated).

## D. Order-state lifecycle behavior

New `CopiedTrade.exit_execution_state` (default `VALIDATING`):

- `VALIDATING → SUBMITTING → ACCEPTED` (broker ACK — **ACCEPTED ≠ FILLED**).
- `ACCEPTED` + broker `FOO` → `FILLED` (full, authoritative) or `PARTIALLY_FILLED` (`exit_is_partial=True`, actuals recorded, no P&L, row stays open).
- Broker rejects → `REJECTED`; timeout/verification error → `UNKNOWN`; gate/auth/exception → `FAILED`.
- Duplicate claim → existing state preserved + duplicate note; submission with no order-id → `UNKNOWN` (ambiguous).
- Rows in failure/unknown/partial states remain `status="open"` — a later run can retry (partial remainder) or will re-attempt the gate sequence.

## E. Fill & P&L provenance guarantee

- P&L is booked **only** from broker-confirmed fill facts: `exit_price = exit_fill_price_actual`, `pnl = (actual_exit − entry) / entry × 100`, `pnl_rs = (actual_exit − entry) × exit_fill_qty_actual`, `subscription.realised_pnl += pnl_pct`.
- Partial fill ⇒ **no P&L booked** (it is not a close).
- Simulated/paper prices are **never** recorded as broker fill facts for live rows; live rows never receive the signal-derived `exit_map` price.
- Paper rows are explicitly marked `exit_fill_verified=False` + "paper simulated exit".

## F. Files modified (my changes only)

| File | Change |
|---|---|
| `copytrade/models.py` | `CopiedTrade.EXIT_EXECUTION_STATES` + 7 fields: `exit_execution_state` (db_indexed, default `VALIDATING`), `exit_order_id`, `exit_fill_verified`, `exit_fill_price_actual`, `exit_fill_qty_actual`, `exit_is_partial`, `resolution_note` (+44 lines; clean before my edit — no WIP overlap) |
| `copytrade/tasks.py` | Rewrote exit path: `_exit_execution_state_note`, `_submit_live_copytrade_exit`, `_confirm_live_copytrade_exit`, gated `resolve_copied_trades` (+403/−25; entry-path WIP in `copy_trade_signal` untouched) |
| `copytrade/migrations/0004_copiedtrade_exit_execution_state_and_more.py` | New migration, 7 `AddField` ops |
| `tests/test_copytrade_live_exit_safety.py` | New — 13 tests, 7 test classes |

## G. Tests added (mapping to the 14 required scenarios)

| # | Requirement | Test |
|---|---|---|
| 1 | live exit requires execution gate | `test_gate_block_prevents_broker_submission` |
| 2·4 | stale / missing quote blocks | `test_stale_and_missing_quotes_block_exit` |
| 3 | synthetic quote blocks | `test_synthetic_quote_blocks_exit` |
| 5 | guard failure (fail-closed) blocks | `test_pre_trade_gate_error_fails_closed` |
| 6 | idempotency duplicate blocks 2nd order | `test_duplicate_claim_blocks_second_broker_order` |
| 7 | broker ACK ≠ FILLED | `test_ack_is_not_filled` |
| 8 | partial stays PARTIALLY_FILLED, no P&L | `test_partial_fill_stays_partial` |
| 9·10·11 | full fill → FILLED, actual qty+price used | `test_full_broker_fill_becomes_filled` |
| 12 | signal pnl never booked as broker fill | `test_signal_pnl_never_recorded_as_broker_fill` |
| 13 | broker failure → observable state | `test_broker_exception_leaves_observable_failure`, `test_empty_order_id_leaves_unknown` |
| 14 | paper behavior still works | `test_paper_exit_resolves_with_simulated_pnl`, `test_paper_loss_marks_stopped_out` |

## H. Full test / validation result

```
.venv/bin/python -m pytest tests/test_copytrade_live_exit_safety.py -q
  → 13 passed, 2 warnings (60.71s)
.venv/bin/python -m pytest tests/
  → 816 passed, 12 warnings (97.61s)   [803 pre-existing + 13 new]
.venv/bin/python manage.py check
  → System check identified no issues (0 silenced).
.venv/bin/python manage.py makemigrations --check --dry-run
  → No changes detected
```

Frontend: **not affected** — `frontend/src/` has zero references to copytrade (`grep -rln copytrade frontend/src` empty), so `npm run build` was not required by the task's conditional.

## I. Remaining P1/P2 issues discovered (NOT fixed — out of scope)

- **P1-a (unchanged, deferred):** `autotrade/services/fast_orders.py` lines 524/530/535 — entry fills assumed without broker fill confirmation. Do not start without separate approval.
- **P2:** `autotrade/services/sl_protector.py` — `recreate_sl_order` (line ~152) and the CopiedTrade SL-recreation loop (line ~363) cancel+re-`place_sl_sell` orders **without** the quote/readiness/idempotency stack. This places live orders on CopiedTrade rows and remains a live-order path without gates. (Phase-3 audit finding; carried forward, untouched.)

## J. git diff ownership

- **My changes (this phase):** `copytrade/models.py`, `copytrade/tasks.py` (exit-path only), `copytrade/migrations/0004_*` (new), `tests/test_copytrade_live_exit_safety.py` (new).
- **Pre-existing WIP (untouched, present before this phase):** everything else in `git status` — the `copy_trade_signal` (entry) gate in `copytrade/tasks.py`, plus modifications across `accounts/`, `autotrade/`, `marketdata/`, `fastapi_app/`, `frontend/`, `traps/`, `optionchain/`, `scripts/`, and untracked audit/plan/report markdown files.
- **Nothing staged, nothing committed, no destructive git operations used.**