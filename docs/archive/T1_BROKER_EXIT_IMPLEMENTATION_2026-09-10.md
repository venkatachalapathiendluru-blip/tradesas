# T1 BROKER EXIT IMPLEMENTATION

**Date:** 2026-09-10 · **Mode:** implementation + tests · **Companion:** `T1_BROKER_EXIT_INVESTIGATION_2026-09-09.md`
**Scope:** real broker-confirmed T1 partial exit for live AutoTrade positions (P0 execution-integrity fix)
**Verification state:** `manage.py test autotrade` 64 passed · zero real broker orders · no production code modified during report creation

---

## 1. ROOT CAUSE OF THE ORIGINAL T1 BUG

The pre-fix T1 block in the `_check_trade` monitor path performed **database bookkeeping only** when a live trade crossed `LTP >= t1_price`:

```
half_exited = True                     # DB flag
trailing_sl_price = entry × 1.05       # DB field
pnl += (ltp - entry) × floor(Q/2)      # simulated credit
notes += "| T1 HIT ... booked {half_qty} lots ..."
save(update_fields=[...])
```

**No broker SELL was submitted for the first half.** Consequences (proven in the investigation):

1. **The broker kept the full Q** after T1 — the half was never actually sold.
2. Every subsequent exit sold only the *remaining* half (`Q - floor(Q/2)`), so once the DB marked the trade `CLOSED` the **broker still held Q/2** — a naked long the platform believed was flat.
3. The passive broker SL was **prematurely reduced from Q to Q/2** (via `remaining_open_qty()` SL promotion) *after* T1 but *without* any T1 sell having occurred → the real full-Q position was under-protected by Q/2.
4. On the FastExec fast path a **full-Q target bracket was left standing** at T1; when T2 was reached the broker sold Q and the software also sold Q/2 → **net-short Q/2 double-sell** risk.
5. For **NRML** positions the residual Q/2 carried overnight with no stop and was invisible to the reconciler (DB-`OPEN` only, MIS-only parse).

The T1 "profit" booked in `trade.pnl` was **not broker-realized** — the T1 half was never sold.

---

## 2. EXACT PRODUCTION / TEST FILES CHANGED

| File | Change | Status |
|---|---|---|
| `autotrade/tasks.py` | T1 life-cycle machine: `_handle_live_t1_exit`, `_confirm_t1_fill`, `_verify_pending_t1_exits`, `_book_second_half`, `_cancel_fast_target_bracket`, `_resize_sl_after_t1`, `_t1_gate_ltp`, `_t1_note`, `_t1_record`, `_T1_TERMINAL`/`_T1_PENDING`; real-broker T1 branch in `_check_trade` (live) while paper keeps the exact legacy simulated booking; `_close_trade`/`_execute_live_market_exit` use `remaining_open_qty()` | committed (repo baseline) |
| `autotrade/models.py` | `AutoTrade` T1 exit-order fields (`t1_exit_state`, `t1_exit_order_id`, `t1_exit_fill_qty_actual`, `t1_exit_fill_price_actual`, `t1_exit_verified`, `t1_exit_is_partial`, `t1_exit_submitted_at`, `t1_idempotency_key` unique) + `remaining_open_qty()` as the single source of truth for SL quantity (authoritative real fill, then floor-half, then full) | committed (repo baseline) |
| `autotrade/api_views.py` | `_close_trade_locally` (manual / War Room / cockpit close) books P&L on `remaining_open_qty()` — never the full Q after a T1 fill | committed (repo baseline) |
| `autotrade/services/position_reconciler.py` | **Requirement 14:** `_reconcile_closed_residuals` — never skip DB-`CLOSED`/`FAILED` trades that still hold broker quantity; same-day residuals auto-squared, prior-day alerted only | **modified by this task** (+94/-1) |
| `autotrade/tests.py` | `T1LiveBrokerExitTests` (16 tests) + `ReconcilerResidualTests` (4 tests) + accounting tests | **modified by this task** (+231) |

20 new tests in `autotrade/tests.py` cover the fixed behavior. No migrations were required (model fields pre-existed).

---

## 3. REAL BROKER-CONFIRMED T1 LIFE-CYCLE

The model's `T1_EXIT_STATES` enforces the full state space. `_T1_TERMINAL = {FILLED, REJECTED, PARTIALLY_FILLED}` never resubmits; `_T1_PENDING = {SUBMITTING, ACCEPTED, UNKNOWN}` re-poll the **same** order id.

| State | Meaning | Produced by |
|---|---|---|
| `SUBMITTING` | Submitting (defined / accepted in the pending set for legacy paths) | model/choice set; current submission path records `ACCEPTED` directly |
| `ACCEPTED` | Broker returned an **order id** — the SELL was received, **not filled** | `_handle_live_t1_exit` after `adapter.place_market_sell` succeeds; order id + `t1_idempotency_key` persisted atomically |
| `PARTIALLY_FILLED` | Broker fill verifier reports partial fill with a **confirmed quantity** | `_confirm_t1_fill` PARTIAL branch |
| `FILLED` | Broker fill verifier confirms the full intended half | `_confirm_t1_fill` FILLED branch |
| `REJECTED` | Terminal broker rejection — **never auto-resubmitted** | `_confirm_t1_fill` REJECTED branch |
| `UNKNOWN` | Ambiguous: submission exception, empty order id, fill TIMEOUT/ERROR, or DB unique-key collision | `_handle_live_t1_exit` / `_confirm_t1_fill`; reconciled later by the backstop |

Normal path: `ACCEPTED → verify_fill → FILLED | PARTIALLY_FILLED | REJECTED | UNKNOWN`. The backstop `_verify_pending_t1_exits` re-polls any pending order id so a fill is reconciled even if a worker died between submit and confirm or the price dropped back below T1.

---

## 4. ACCEPTED IS NOT TREATED AS FILLED

- After the broker returns an order id the code persists `ACCEPTED` **and then polls the broker** (`verify_fill` via `OrderFillVerifier`) before booking anything.
- No `half_exited`, no P&L, no SL resize is derived from `ACCEPTED` alone — only from a confirmed `FILLED`/`PARTIAL` fill report that includes a broker `filled_quantity` (and `average_price`, falling back to a gate-validated genuine quote only when the broker omits it).
- `test_t1_accepted_is_not_filled` asserts the ACCEPTED row is not booked and is reconciled on a later cycle.
- `test_t1_worker_restart_reconciles_unknown` proves a worker restart between submit and confirm re-verifies the **same order id** rather than re-submitting.

---

## 5. IDEMPOTENCY & CONCURRENT-EXECUTION BEHAVIOR

Guarantee: **one T1 SELL per trade, ever.**

1. **Order-id guard (DB):** once `t1_exit_order_id` is non-empty the code never submits a second SELL — terminal states return immediately, pending states re-verify the same order id (`_handle_live_t1_exit`, line 1318-1321).
2. **Redis claim (gate 6):** `claim_idempotency(user_id, "AUTOTRADET1:{trade.id}:filled{t1_exit_fill_qty_actual or 0}")` — a duplicate/parallel caller is `SKIPPED` (`test_t1_duplicate_is_idempotent`).
3. **DB unique key:** `t1_idempotency_key` is `unique=True`. On a concurrent-save `IntegrityError` the losing worker **withdraws to `UNKNOWN`** — it never resubmits, and the surviving order id is verified later by the backstop (`test_t1_db_unique_key_collision_does_not_double_sell` asserts exactly 1 broker sell).
4. **Terminal-state latch:** `REJECTED`/`FILLED`/`PARTIALLY_FILLED` never re-enter submission.

---

## 6. PARTIAL-FILL BEHAVIOR — ACTUAL BROKER-CONFIRMED QUANTITY

The PARTIAL branch of `_confirm_t1_fill` reads the broker's `filled_quantity`/`average_price` and derives everything from it:

- `t1_exit_state = PARTIALLY_FILLED`, `t1_exit_is_partial = True`, `t1_exit_fill_qty_actual = filled` (e.g. 40 of the intended 50).
- P&L booked ONLY on `filled × (fill_price − entry)` — never on the assumed floor-half.
- `remaining_open_qty()` returns `quantity − t1_exit_fill_qty_actual` (authoritative) so the passive SL is resized to the **real** remainder (60), not the floor-half (50).
- `half_exited` stays `False` on a partial fill — the second half is **not** marked risk-free until a full T1 fill.

Tests: `test_t1_partial_fill_uses_actual_quantity`, `test_t1_pnl_uses_actual_fill` (Q=100, 40 filled → pnl = 400.0, not 500), `test_t1_sl_uses_actual_remaining_quantity` (SL recreated at 60).

---

## 7. half_exited IS SET ONLY AFTER A CONFIRMED FULL FILL

- The live path sets `half_exited = True` **only** inside `_book_second_half`, which runs **only** when `_handle_live_t1_exit(...) == "FILLED"` (`_check_trade`) **or** when the backstop `_verify_pending_t1_exits` sees a confirmed `FILLED`. `_book_second_half` also guards `half_qty = quantity // 2 > 0`.
- `REJECTED`, `PARTIALLY_FILLED`, `UNKNOWN`, gate-deferral and `SKIPPED` all leave `half_exited = False` and the position fully protected.
- Tests proving the negative: `test_t1_rejection_does_not_mark_half_exited`, `test_t1_unknown_does_not_shrink_position`, `test_t1_partial_fill_uses_actual_quantity`, `test_t1_gate_failure_no_broker_call`, `test_t1_synthetic_quote_blocked`, `test_t1_stale_quote_blocked`.

---

## 8. PASSIVE SL BEFORE / AFTER A CONFIRMED T1 FILL

- **Before the T1 fill is confirmed:** the passive SL is never touched. Gate fail, `SKIPPED`, `REJECTED`, `UNKNOWN` → `svc.sl_placed == []` (asserted in `test_t1_rejection_does_not_mark_half_exited`). No SL shrink on unconfirmed facts.
- **After a confirmed full fill:** `_confirm_t1_fill` sets `trailing_sl_price = entry × 1.05` (risk-free second half) first, then `_resize_sl_after_t1` recreates the broker SL at `remaining_open_qty()` (= `Q − confirmed_fill`) at the trailing level.
- **After a confirmed partial fill:** SL is recreated at the **actual** remainder (`remaining_open_qty()` = 60 for 100−40) at the original level — no trail.
- **Fail-soft:** if the immediate resize errors, `recreate_sl_order` is backed up by the 2-minute `protect_sl_orders` loop; `remaining_open_qty()` is exactly the quantity the SL must protect in every case.
- The `SlQuantityAfterT1Tests` suite (15 tests) constrains `remaining_open_qty()` semantics (floor-half, odd quantities, idempotence, never exceeding current open, copy-trade helpers).

---

## 9. FASTEXEC STANDING TARGET / BRACKET HANDLING

The FastExec path places a **full-Q target SELL** alongside BUY + SL (order id kept only in `trade.notes` as `tgt=<id>`). If it were left standing at T1, the broker's full-Q target sell plus the software's T1 half would short the account.

`_cancel_fast_target_bracket` (gate 5, before any T1 SELL) **fail-closes**:

- Target id parsed from notes; none → legacy path OK.
- Already-proven cancelled (`TGT-CANCELLED` marker in notes) → OK (idempotent across retries).
- Otherwise the adapter must **prove** the cancel (`adapter.cancel_order(tid)` returns `True`); any exception or `False` → T1 is `SKIPPED` — the SELL never goes out.
- On success, appends `TGT-CANCELLED <id>` to notes.

`test_t1_target_bracket_cannot_double_sell`: with a cancelable bracket → exactly one software sell of 50 (target cancelled first); with an un-cancelable bracket → `SKIPPED`, zero sells, no order id recorded. The T2 downstream path therefore cannot double-sell.

---

## 10. MANUAL / WAR-ROOM T1 P&L & QUANTITY BEHAVIOR

- `_close_trade_locally` (`autotrade/api_views.py:96`, used by manual exit + War Room / cockpit close) and `_close_trade` (`autotrade/tasks.py:1725`, used by the monitor) both book the close P&L on `remaining_open_qty()`:
  ```
  remaining_qty = trade.remaining_open_qty()          # confirmed-fill aware
  pnl = trade.pnl + (exit_price − entry) × remaining_qty
  ```
  The already-booked T1-half P&L stays in `trade.pnl` — never re-booked, never full-Q.
- `test_manual_close_pnl_uses_actual_remaining_after_partial_t1`: Q=100 with a 40-qty confirmed T1 fill at 110 → manual close at LTP 120 books 400 (T1) + (120−100)×60 = **1600**, not 2000.

---

## 11. UNKNOWN / RECONCILIATION BEHAVIOR

`UNKNOWN` means "broker outcome unclear" — the code **never books, never shrinks the SL, and never blindly resubmits**:

| Source | Prosecution |
|---|---|
| Submission exception / empty order id from broker | `UNKNOWN`; backstop reconciles |
| Fill verification TIMEOUT / ERROR | `UNKNOWN`; position & SL untouched |
| DB unique-key collision (concurrent worker) | `UNKNOWN` (withdraw); surviving order verified later |

The backstop `_verify_pending_t1_exits` (invoked via `autotrade.verify_pending_fills`) re-polls any `SUBMITTING` / `ACCEPTED` / `UNKNOWN` live T1 order **by its stored order id**, and on a confirmed `FILLED` books the risk-free second half (`_book_second_half`) — reconciling a worker death between submit and confirm or a price drop back below T1. `test_t1_worker_restart_reconciles_unknown` covers this.

---

## 12. POSITION RECONCILER — DB-CLOSED TRADES WITH BROKER RESIDUALS

`_reconcile_closed_residuals` (added to `position_reconciler.py`) closes the P0 gap where DB-`CLOSED`/`FAILED` trades still held broker quantity:

- For every broker position token **not covered by an OPEN trade**, the latest same-user live `CLOSED`/`FAILED` trade on that token is located.
- Every residual raises an `[Reconciler] Residual position: …` alert.
- **Same-day (IST)** residuals are auto-squared via `adapter.place_market_sell(token, qty, product="MIS")` and annotated `Reconciler squared residual` (result `corrected += 1`).
- **Prior-day** residuals are **alerted only** — they may be a deliberate manual re-entry on the same instrument and are never auto-touched.

Tests (`ReconcilerResidualTests`): same-day residual squared (qty 50 sold, note appended), residual covered by an open trade ignored, prior-day residual alerted but not auto-squared, no-residual ⇒ no broker call.

---

## 13. TEST RESULTS

### 13.1 Focused T1 tests (this task, `autotrade/tests.py`)
All **20** new tests pass:
- `T1LiveBrokerExitTests` (16): live broker SELL submitted (qty 50), ACCEPTED≠FILLED, idempotent duplicate, DB unique-key collision no-double-sell, full fill marks `half_exited`, gate failure ⇒ zero broker calls, partial fill uses actual qty, P&L from actual fill, SL from actual remaining qty, rejection does not mark, UNKNOWN does not shrink, stale/synthetic quote blocked, target bracket cannot double-sell, worker-restart reconstitute, manual-close P&L after partial T1.
- `ReconcilerResidualTests` (4): same-day residual squared, covered-by-open ignored, prior-day alerted-only, no-residual no-call.

### 13.2 Full autotrade suite (run 2026-09-10)
```
.venv/bin/python -m pytest autotrade/tests.py -v
64 passed, 3 warnings in 24.03s
```
3 warnings are pre-existing Django deprecation / channels-redis `close()` notices — not failures.

### 13.3 Full-suite result already obtained
From the investigation (2026-09-09): `pytest tests/` **844 passed + 4 known DTE failures** · `manage.py test autotrade` 44 passed (the autotrade count is now 64 with the 20 new tests). The full `tests/` suite was **not** re-run today; the 4 DTE (expiry-date) failures are **unrelated, pre-existing** and were identified in the investigation. No test work outside autotrade was touched.

### 13.4 Unrelated pre-existing failures (if any)
- 4 known DTE (expiry-date related) failures in `tests/` — pre-existing, unrelated to T1.
- Pre-existing unrelated WIP modules (MBIE `marketdata/master_signal_engine.py`, `marketdata/*` templates/views, `accounts/*`, `start_trading.sh`, `frontend/*`) were not modified by this task.

---

## 14. EXPLICIT CONFIRMATIONS

- **Zero real broker orders placed.** No live API endpoint was called; all broker interactions were mocked (`_FakeT1OrderService`, `_FakeT1BrokerAdapter`, `FakeBroker`, `FakeAsyncClient`, patched `verify_fill` / `UpstoxOrderService` / `get_broker_adapter`).
- **All broker interactions mocked** in the 20 new tests via `patch`/`ExitStack` at module import sites.
- **No AI/LLM execution influence** — order submission and fill confirmation are deterministic gate-driven flows; no model output is a gate.
- **No strategy / formula / threshold changes.** Entry, T1/T2, SL percentages, R:R, and timing math are untouched; paper trades retain the exact legacy simulated booking.
- **No MBIE serializer changes.** `marketdata/master_signal_engine.py` and all `marketdata/*` WIP are untouched by this task.
- **No staging / committing** performed; `git status` after the report reflects the same pre-existing WIP plus the two T1 files.

---

## 15. REMAINING LIMITATIONS

1. **`SUBMITTING` is defined but not emitted** by the current submission path (ACCEPTED is recorded directly). It remains a valid model/pending state for legacy or other paths.
2. **Avg-price fallback:** if the broker confirms a fill but omits `average_price`, P&L uses a gate-validated genuine quote; if no genuine quote exists the leg stays `UNKNOWN` (no fabricated P&L) until the backstop / reconciler resolves it.
3. **EOD** (`eod_close_all`) still relies on the broker's MIS auto-square for the actual flatten; for **NRML**, the residual reconciler now alerts (and same-day auto-squares) instead of silently carrying.
4. **Prior-day residuals are never auto-touched** by design (manual re-entry risk) — alert-only.
5. **FastExec bracket cancellation is fail-closed:** if the target order cannot be *proven* cancelled, T1 is deferred (`SKIPPED`) and retried on the next monitor cycle.
6. **Small/odd quantities:** T1 targets `max(quantity // 2, 1)`; `remaining_open_qty()` uses `max(…, 1)` so a 1-qty position never computes a 0 remainder.
7. **SL resize is fail-soft:** an immediate `recreate_sl_order` error is backed up by the 2-minute `protect_sl_orders` loop (up to a ~2 min window at the original quantity).

---

### FINAL STATUS

> The P0 T1 execution-integrity bug is fixed: live T1 now issues a gate-stacked, idempotent broker SELL whose booking (`half_exited` / P&L / SL resize) is derived **only** from broker-confirmed fill facts. All 64 autotrade tests pass, including the 20 new tests. Zero real broker orders were placed; nothing was staged or committed; no production code was modified during report creation.